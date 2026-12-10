"""Run a local program as a scraper: argument list (never a shell), timeout that kills the whole process group,
capped output, rows read as JSON or JSONL from stdout or from a file."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from ..link import extract_rows
from .apify import RunResult

MAX_OUTPUT = 256 * 1024 * 1024
STDERR_TAIL = 4000


def parse_output(text: str) -> tuple[object, str | None]:
    """Whole JSON first, then JSONL. Returns (data, error)."""
    s = text.strip()
    if not s:
        return [], "no output"
    fix = _no_lone_surrogates if "\\ud" in s.lower() else (lambda x: x)
    try:   # ValueError: bad JSON or an integer too long to read; RecursionError: nesting too deep
        return fix(json.loads(s)), None
    except (ValueError, RecursionError):
        pass
    rows, bad = [], 0
    for line in s.split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except (ValueError, RecursionError):
            bad += 1
    if not rows:
        return [], "output is neither JSON nor JSONL"
    return fix(rows), (f"{bad} line(s) were not JSON and were skipped" if bad else None)


def _no_lone_surrogates(data):
    """A `\\ud800` escape with no pair is not Unicode and cannot be written as UTF-8: replace it with `?`."""
    try:
        json.dumps(data, ensure_ascii=False).encode("utf-8")
        return data
    except UnicodeEncodeError:
        return json.loads(json.dumps(data, ensure_ascii=False).encode("utf-8", "replace").decode("utf-8"))


def _kill(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _kill_stragglers(proc: subprocess.Popen) -> None:
    """The scraper is done: kill what it left behind in its process group (children holding stdout open)."""
    if os.name == "nt":
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


class CommandRunner:
    def __init__(self, cwd: Path, max_output: int = MAX_OUTPUT):
        self.cwd = Path(cwd)
        self.max_output = max_output
        self._lock = threading.Lock()
        self._active: set[subprocess.Popen] = set()
        self._wakes: set[threading.Event] = set()
        self._stop = threading.Event()
        self._file_locks: dict[Path, threading.Lock] = {}

    def cancel(self) -> None:
        """Stop all active child processes immediately (e.g. on Ctrl-C during parallel runs)."""
        self._stop.set()
        with self._lock:
            procs = list(self._active)
            wakes = list(self._wakes)
        for w in wakes:
            w.set()
        for p in procs:
            _kill(p)

    def _file_lock(self, path: Path) -> threading.Lock:
        resolved = path.resolve()
        with self._lock:
            lk = self._file_locks.get(resolved)
            if lk is None:
                lk = threading.Lock()
                self._file_locks[resolved] = lk
            return lk

    def run(self, scraper, args: list[str], timeout_s: float, repeat: int, input_index: int | None = None,
            inputs: list | None = None) -> RunResult:
        """Run once. When an argument is `{inputs:file}`, `inputs` is written one per line to a temp file for the run."""
        if inputs is not None and "{inputs:file}" in args:
            with tempfile.TemporaryDirectory(prefix="scrapeoff-") as d:
                f = Path(d) / "inputs.txt"
                with open(f, "w", encoding="utf-8", newline="\n") as fh:
                    fh.writelines(i.value + "\n" for i in inputs)
                return self._run([str(f) if a == "{inputs:file}" else a for a in args], scraper, timeout_s, repeat, input_index)
        return self._run(args, scraper, timeout_s, repeat, input_index)

    def _run(self, args: list[str], scraper, timeout_s: float, repeat: int, input_index: int | None) -> RunResult:
        out_file = getattr(scraper, "output_file", None)
        if out_file:
            with self._file_lock(self.cwd / out_file):
                return self._run_inner(args, scraper, timeout_s, repeat, input_index, out_file)
        return self._run_inner(args, scraper, timeout_s, repeat, input_index, None)

    def _run_inner(self, args: list[str], scraper, timeout_s: float, repeat: int, input_index: int | None,
                   out_file: str | None) -> RunResult:
        res = RunResult(scraper=scraper.name, repeat=repeat, input_index=input_index)
        res.cost = ({"basis": "declared", "declared_per_1k": scraper.declared_per_1k}
                    if scraper.declared_per_1k is not None else {"basis": None})
        t0 = time.monotonic()
        res.started_at = _utc()
        if self._stop.is_set():
            res.status, res.error = "aborted", "interrupted"
            res.finished_at = _utc()
            res.duration_s = 0.0
            return res
        if out_file:
            try:
                (self.cwd / out_file).unlink(missing_ok=True)
            except OSError:
                pass
        # typed placeholders: {inputs:list} becomes one argument per input, {inputs:count} the number as text
        args = [str(y) for x in args for y in (x if isinstance(x, list) else [x])]
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        try:
            proc = subprocess.Popen(args, cwd=self.cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, **kw)
        except (OSError, ValueError) as e:
            res.status, res.error = "failed", f"could not start {args[0]!r}: {e}"
            res.duration_s = round(time.monotonic() - t0, 3)
            return res
        wake = threading.Event()
        exited = threading.Event()
        with self._lock:
            self._active.add(proc)
            self._wakes.add(wake)
        out = bytearray()
        err = bytearray()
        over = threading.Event()
        cap_label = (f"{self.max_output // (1024 * 1024)} MB" if self.max_output >= 1024 * 1024
                     else f"{self.max_output} bytes")

        def pump(stream, buf, cap, flag, notify):
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    return
                if flag is not None and len(buf) + len(chunk) > cap:
                    flag.set()
                    if notify is not None:
                        notify.set()
                    return
                buf.extend(chunk)
                if flag is None and len(buf) > cap * 2:
                    del buf[:-cap]

        def waiter():
            try:
                proc.wait()
            finally:
                exited.set()
                wake.set()

        t_out = threading.Thread(target=pump, args=(proc.stdout, out, self.max_output, over, wake), daemon=True)
        t_err = threading.Thread(target=pump, args=(proc.stderr, err, STDERR_TAIL, None, None), daemon=True)
        t_wait = threading.Thread(target=waiter, daemon=True)
        t_out.start()
        t_err.start()
        t_wait.start()
        deadline = t0 + timeout_s
        try:
            while not exited.is_set():
                if self._stop.is_set():
                    _kill(proc)
                    res.status, res.error = "aborted", "interrupted"
                    break
                if over.is_set():
                    _kill(proc)
                    res.status, res.error = "failed", f"output over {cap_label}; stopped"
                    break
                rem = deadline - time.monotonic()
                if rem <= 0:
                    _kill(proc)
                    res.status, res.error = "timeout", f"no end after {timeout_s:.0f} s; process group stopped"
                    break
                wake.wait(timeout=rem)
                wake.clear()
        except KeyboardInterrupt:
            _kill(proc)
            raise
        finally:
            with self._lock:
                self._active.discard(proc)
                self._wakes.discard(wake)
        _kill_stragglers(proc)
        t_wait.join(5)
        t_out.join(5)
        t_err.join(5)
        for stream, t in ((proc.stdout, t_out), (proc.stderr, t_err)):
            if t.is_alive():   # a child that left the process group still holds the pipe: closing it would block
                continue
            try:
                stream.close()
            except OSError:
                pass
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            pass
        res.finished_at = _utc()
        res.duration_s = round(time.monotonic() - t0, 3)
        if not res.error and over.is_set():
            res.status, res.error = "failed", f"output over {cap_label}; stopped"
        if res.error:
            return res
        code = proc.returncode
        if out_file:
            try:
                text = (self.cwd / out_file).read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                res.status, res.error = "failed", f"output file: {e.strerror}"
                return res
        else:
            text = out.decode("utf-8", errors="replace")
        data, perr = parse_output(text)
        res.rows = extract_rows(data, scraper.rows)
        res.rows_truncated = False
        tail = err.decode("utf-8", errors="replace")[-500:].strip()
        if code != 0:
            res.status = "failed"
            lines = err.decode("utf-8", errors="replace").strip().splitlines()
            last = lines[-1].strip()[:300] if lines else ""
            # the last stderr line says what went wrong (a Python traceback ends with it); reports cut long errors
            res.error = f"exit code {code}" + (f": {last}" if last else "") + (f" (stderr: {tail[-300:]})" if len(lines) > 1 else "")
        elif perr and not res.rows:
            res.status, res.error = "failed", perr + (f" (stderr: {tail[-200:]})" if tail else "")
        else:
            res.status = "ok"
            res.error = perr
        return res

    def run_stream(self, scraper, inputs: list, timeout_s: float, repeat: int, *, breaker=None) -> RunResult:
        """Persistent `protocol = "jsonl-stream"` worker: started once, receives JSONL inputs on stdin,
        emits one JSON line per input on stdout with per-input latency tracking."""
        res = RunResult(scraper=scraper.name, repeat=repeat, input_index=None)
        res.cost = ({"basis": "declared", "declared_per_1k": scraper.declared_per_1k}
                    if scraper.declared_per_1k is not None else {"basis": None})
        t0 = time.monotonic()
        res.started_at = _utc()
        if self._stop.is_set():
            res.status, res.error = "aborted", "interrupted"
            res.finished_at = _utc()
            res.duration_s = 0.0
            return res
        args = [str(a) for a in (scraper.command or [])]
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        try:
            proc = subprocess.Popen(
                args, cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                bufsize=0, **kw,
            )
        except (OSError, ValueError) as e:
            res.status, res.error = "failed", f"could not start {args[0]!r}: {e}"
            res.duration_s = round(time.monotonic() - t0, 3)
            return res

        err = bytearray()
        def pump_err():
            while True:
                ch = proc.stderr.read(65536)
                if not ch:
                    return
                err.extend(ch)
                if len(err) > STDERR_TAIL * 2:
                    del err[:-STDERR_TAIL]

        t_err = threading.Thread(target=pump_err, daemon=True)
        t_err.start()
        with self._lock:
            self._active.add(proc)

        deadline = t0 + timeout_s
        rows_out: list[dict] = []
        total_worker_cost = 0.0
        has_worker_cost = False
        loads = json.loads
        dumps = json.dumps
        stdin_w = proc.stdin.write
        stdin_f = proc.stdin.flush
        stdout_rl = proc.stdout.readline
        mono = time.monotonic
        inp_field = scraper.input_field or "input"
        tripped = False
        timed_out = False

        try:
            for idx, inp in enumerate(inputs):
                if self._stop.is_set():
                    res.status, res.error = "aborted", "interrupted"
                    break
                if mono() > deadline:
                    timed_out = True
                    res.status, res.error = "timeout", f"no end after {timeout_s:.0f} s; worker stopped"
                    break
                req_t0 = mono()
                payload = dumps({"input": inp.value, "index": idx}, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
                try:
                    stdin_w(payload)
                    stdin_f()
                except BrokenPipeError:
                    break
                raw_line = stdout_rl()
                if not raw_line:
                    break
                elapsed_ms = round((mono() - req_t0) * 1000.0, 3)
                try:
                    obj = loads(raw_line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if "cost_usd" in obj and isinstance(obj["cost_usd"], (int, float)):
                    total_worker_cost += float(obj["cost_usd"])
                    has_worker_cost = True
                if "rows" in obj and isinstance(obj["rows"], list):
                    batch = [r for r in obj["rows"] if isinstance(r, dict)]
                elif "row" in obj and isinstance(obj["row"], dict):
                    r_item = dict(obj["row"])
                    for meta_k in ("status", "headers", "final_url", "latency_ms", "seconds", "error"):
                        if meta_k in obj and meta_k not in r_item:
                            r_item[meta_k] = obj[meta_k]
                    batch = [r_item]
                else:
                    batch = [obj]
                for r_item in batch:
                    if "latency_ms" not in r_item and "seconds" not in r_item:
                        r_item["latency_ms"] = elapsed_ms
                    if inp_field not in r_item:
                        r_item[inp_field] = inp.value
                    rows_out.append(r_item)
                if breaker is not None:
                    if breaker.record(status=obj.get("status"), error=obj.get("error"), url=inp.value, rows=batch):
                        tripped = True
                        break
        except KeyboardInterrupt:
            _kill(proc)
            raise
        finally:
            with self._lock:
                self._active.discard(proc)
            try:
                proc.stdin.close()
            except OSError:
                pass
            if timed_out or self._stop.is_set() or tripped:
                _kill(proc)
            else:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    _kill(proc)
            _kill_stragglers(proc)
            t_err.join(2)
            for s in (proc.stdout, proc.stderr):
                try:
                    s.close()
                except OSError:
                    pass

        res.rows = rows_out
        res.rows_truncated = False
        res.finished_at = _utc()
        res.duration_s = round(time.monotonic() - t0, 3)
        if has_worker_cost:
            res.cost = {"basis": "http_meter", "usd": round(total_worker_cost, 6)}
        if res.error:
            return res
        if tripped and breaker is not None:
            res.status, res.error = "rate_limited", breaker.summary()["message"]
        elif proc.returncode not in (0, None) and not rows_out:
            tail = err.decode("utf-8", errors="replace")[-300:].strip()
            res.status, res.error = "failed", f"exit code {proc.returncode}" + (f": {tail}" if tail else "")
        else:
            res.status = "ok"
        return res


def _utc() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()
