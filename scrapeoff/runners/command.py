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
        res = RunResult(scraper=scraper.name, repeat=repeat, input_index=input_index)
        res.cost = ({"basis": "declared", "declared_per_1k": scraper.declared_per_1k}
                    if scraper.declared_per_1k is not None else {"basis": None})
        t0 = time.monotonic()
        res.started_at = _utc()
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
        out = bytearray()
        err = bytearray()
        over = threading.Event()

        def pump(stream, buf, cap, flag):
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    return
                if flag is not None and len(buf) + len(chunk) > cap:
                    flag.set()
                    return
                buf.extend(chunk)
                if flag is None and len(buf) > cap * 2:
                    del buf[:-cap]

        t_out = threading.Thread(target=pump, args=(proc.stdout, out, self.max_output, over), daemon=True)
        t_err = threading.Thread(target=pump, args=(proc.stderr, err, STDERR_TAIL, None), daemon=True)
        t_out.start()
        t_err.start()
        deadline = t0 + timeout_s
        try:
            while proc.poll() is None:
                if over.is_set():
                    _kill(proc)
                    res.status, res.error = "failed", f"output over {self.max_output // (1024 * 1024)} MB; stopped"
                    break
                if time.monotonic() > deadline:
                    _kill(proc)
                    res.status, res.error = "timeout", f"no end after {timeout_s:.0f} s; process group stopped"
                    break
                time.sleep(0.05)
        except KeyboardInterrupt:
            _kill(proc)
            raise
        _kill_stragglers(proc)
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
        if res.error:
            return res
        code = proc.returncode
        out_file = getattr(scraper, "output_file", None)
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


def _utc() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()
