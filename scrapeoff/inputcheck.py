"""Before a run: is each URL input still alive? Dead = 404/410, a name that does not resolve, or a timeout twice.
A site that answers 403/500 is alive (it blocks); that is the scraper's problem, not the input's."""
from __future__ import annotations

import socket
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = "Mozilla/5.0 (compatible; scrapeoff-input-check)"
TIMEOUT_S = 10.0
CONCURRENCY = 4          # polite: a few requests at a time
GET_CAP_BYTES = 2048     # the fallback GET reads only this much of the page


def is_url(value: str) -> bool:
    """True for an input that is a web address (http or https)."""
    v = value.strip().lower()
    return v.startswith(("http://", "https://"))


def _once(url: str, method: str, timeout: float) -> tuple[str, int | None]:
    """One request: ('ok'|'dead'|'timeout'|'unknown', http status or None)."""
    req = urllib.request.Request(url, method=method, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if method == "GET":
                r.read(GET_CAP_BYTES)
            return "ok", r.status
    except urllib.error.HTTPError as e:
        return ("dead" if e.code in (404, 410) else "ok"), e.code
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, socket.gaierror):
            return "dead", None
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return "timeout", None
        return "unknown", None
    except (socket.timeout, TimeoutError):
        return "timeout", None
    except Exception:
        return "unknown", None


def check_one(url: str, timeout: float = TIMEOUT_S, once=_once) -> str | None:
    """None when the address answers (any status but 404/410); else the reason it counts as dead."""
    for attempt in range(2):
        state, code = once(url, "HEAD", timeout)
        if state == "ok" and code in (405, 501):      # HEAD refused: ask for the first bytes instead
            state, code = once(url, "GET", timeout)
        if state == "dead":
            return f"HTTP {code}" if code else "the name does not resolve"
        if state != "timeout":
            return None
    return "timeout twice"


def check_inputs(values: list[str], *, timeout: float = TIMEOUT_S, concurrency: int = CONCURRENCY,
                 once=_once) -> dict[int, str]:
    """Index -> reason for every URL input that is dead. Inputs that are not URLs are left alone."""
    idx = [i for i, v in enumerate(values) if is_url(v)]
    if not idx:
        return {}
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
        results = list(ex.map(lambda i: check_one(values[i].strip(), timeout, once), idx))
    return {i: r for i, r in zip(idx, results) if r}
