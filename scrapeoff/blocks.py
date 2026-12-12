"""Block, login and error pages saved as data. Two kinds of hits (docs/measures.md, "Fake row"):

- strong: a block sentence inside a longer text ("Please enable JS and disable any ad blocker", "Access Denied You don't
  have permission to access ..."). Real text rarely says this; a block page always does.
- weak: a whole short value, or one piece of a title split on " | ", " - ", " – ", that is a block label ("Access Denied",
  "Blocked - Indeed.com"). Real apps, films and games carry such names, so a weak hit counts only when the row has no
  real long text elsewhere.

Long texts (> SCAN_ALL chars) are searched only in their first SCAN_HEAD chars: a real description that mentions
"you have been blocked" in its middle is not a block page; a block page starts with its message.
For the same reason a text of >= RICH_TEXT chars that names one block phrase once, past its first MENTION_AFTER chars
("... Rewards members only. Ends 1/10/27 ..." deep in an ad's text), is real text that mentions it: no hit.
"""
from __future__ import annotations

import html
import json
import re

SCAN_ALL = 1000
SCAN_HEAD = 400
STRONG_EXTRA = 10            # a phrase hit is strong when the string holds >= this many other letters
RICH_TEXT = 200              # a string this long, with no hit, is real content: weak hits in the row are ignored
MENTION_AFTER = 100          # one phrase starting this far into a long text is a mention, not a block message

# Sentences that only block, login-wall, rate-limit and not-found pages say. Searched inside text, case ignored.
PHRASES = [
    # English: blocks and challenges
    r"access denied", r"access to this page has been denied", r"you don'?t have permission to access",
    r"permission denied", r"(?:you have|you've|has) been blocked", r"request (?:has been )?blocked",
    r"been identified as coming from a bot", r"request unsuccessful\. incapsula", r"incapsula incident",
    r"verify (?:that )?you(?:'re| are) (?:a )?(?:human|real (?:user|person|shopper)|not a (?:ro)?bot)",
    r"confirm (?:that )?you(?:'re| are) (?:a )?(?:human|real (?:user|person)|not a (?:ro)?bot)",
    r"(?:let us know|prove) (?:that )?you(?:'re| are) not a (?:ro)?bot", r"are you a (?:robot|human|bot)\b",
    r"robot or human", r"bot or not", r"human or a bot", r"press (?:&|and) hold", r"not robots\b",
    r"unusual (?:traffic|activity) from your (?:computer|network|device)", r"unusual traffic detected",
    r"checking (?:your browser|if the site connection is secure)", r"review the security of your connection",
    r"security service to protect itself", r"complete the security check", r"why have i been blocked",
    r"too many requests", r"rate limit(?:ed| exceeded| reached)", r"you are being rate limited",
    r"sent too many requests", r"error (?:1006|1010|1012|1015|1020)\b", r"ddos[- ]guard",
    r"enable (?:js|javascript) and (?:disable any ad blocker|cookies)", r"please enable cookies",
    r"the request could not be satisfied", r"pardon our interruption", r"bot detected",
    r"(?:complete|solve|completa|resuelve|complétez|résolvez) (?:the |el |la |le )?captcha",
    r"taking longer than usual\.? please refresh",
    # English: login walls
    r"(?:sign|log) ?in to (?:continue|see|view|read|access)", r"(?:please|must be) (?:sign(?:ed)? ?in|log(?:ged)? ?in)",
    r"log in or sign up to", r"create an account to (?:continue|see|view)", r"join linkedin to see",
    r"members only", r"login required",
    # English: not-found pages
    r"(?:page|product|item|listing) (?:was )?not found", r"we removed the page", r"page (?:is )?(?:unavailable|no longer available)",
    r"(?:is|isn'?t) not a (?:functioning|valid) page", r"web address you entered is not",
    r"(?:job|ad|offer|article|property|content|vehicle|profile|post) (?:was )?not found",
    r"(?:page|product|item|listing|job|content|offer) (?:you(?:'re| are) looking for )?(?:is )?no longer (?:available|exists?)",
    r"(?:requested|this) (?:page|content|product) (?:does not|doesn'?t) exist", r"the page you(?:'re| are) looking for",
    r"something went wrong", r"trouble loading the page", r"site (?:is )?(?:currently |temporarily )?unavailable",
    r"(?:under|scheduled) maintenance", r"security verification",
    # geo blocks: the page refuses the visitor's country
    r"not available (?:to (?:customers|users|visitors)|in your (?:country|region|location))",
    r"(?:located|browsing|accessing) (?:from )?outside (?:of )?the (?:united states|u\.?s\.?|eu|uk)",
    r"unable to provide .{0,40} for this country", r"not available in your (?:country|region)",
    r"pas disponible", r"nicht verfügbar", r"no (?:está|esta) disponible", r"non è disponibile",
    # other languages: blocked, are you a robot, security check, not found
    r"zugriff verweigert", r"zugang gesperrt", r"kein roboter", r"sicherheitsüberprüfung", r"seite (?:wurde )?nicht gefunden",
    r"accès (?:refusé|bloqué|interdit)", r"(?:n'?)?êtes[- ]vous (?:pas )?un robot", r"pas un robot", r"vérification de sécurité",
    r"page introuvable",
    r"acceso (?:denegado|bloqueado)", r"eres un robot", r"verificación de seguridad", r"página no encontrada",
    r"error accediendo",
    r"accesso negato", r"sei un robot", r"verifica di sicurezza", r"pagina non trovata",
    r"acesso (?:negado|bloqueado)", r"você é um robô", r"não é um robô", r"página não encontrada",
    r"toegang geweigerd", r"ben je een robot", r"geen robot", r"verifi\w+ dat .{0,40}(?:echte mensen|geen robot)",
    r"dostęp (?:zabroniony|zablokowany)", r"odmowa dostępu", r"jesteś robotem", r"nie jesteś robotem",
    r"acces (?:interzis|refuzat|blocat)", r"ești robot", r"nu ești robot", r"verificare de securitate",
    r"pagina nu (?:a fost găsită|există)",
    r"доступ (?:запрещ|ограничен|заблокирован|заборонено|обмежено)", r"вы робот", r"не робот", r"страница не найдена",
    r"erişim (?:engellendi|reddedildi)", r"güvenlik doğrulaması", r"robot değilim",
    r"アクセスが(?:拒否|制限|ブロック)", r"ロボットではない", r"ページが見つかりません",
    r"访问被拒绝", r"拒绝访问", r"安全验证", r"访问受限", r"页面未找到", r"人机验证",
    r"접근이 (?:거부|차단)", r"보안 확인", r"로봇이 아닙니다",
    r"åtkomst nekad", r"přístup odepřen", r"hozzáférés megtagadva", r"πρόσβαση απορρίφθηκε", r"رفض الوصول",
]
PHRASES_RX = re.compile("|".join(f"(?:{p})" for p in PHRASES), re.I)

# Whole short values (or title pieces) that are block labels. Weak: real names use them too.
WHOLE = {
    "access denied", "403", "403 forbidden", "forbidden", "error 403", "http 403", "403 error", "http error 403",
    "404", "404 not found", "page not found", "error 404", "http 404", "404 page not found", "not found",
    "this page could not be found", "product not found", "page unavailable", "permission denied",
    "429", "too many requests", "429 too many requests", "rate limit exceeded", "rate limited",
    "503", "503 service unavailable", "service unavailable", "502 bad gateway", "bad gateway", "504 gateway timeout",
    "captcha", "recaptcha", "are you a robot", "are you a human", "verify you are human", "verify you are a human",
    "please verify you are a human", "i am not a robot", "security check", "human verification", "robot check",
    "pardon our interruption", "request blocked", "blocked", "block", "you have been blocked", "attention required",
    "just a moment", "checking your browser", "one more step", "unusual traffic", "bot detected", "error",
    "sign in", "log in", "login", "sign in to continue", "log in to continue", "please log in", "login required",
    "session expired", "verify your identity", "maintenance", "error page", "site unavailable", "unavailable",
}
# Status codes as a whole value: "429", "HTTP 429", "Error 503", "403 ERROR".
CODE_RX = re.compile(r"(?:(?:http|error|http error|status|code) )?(?:40[0-9]|429|5\d\d)(?: error)?")
_PIECES = re.compile(r"\s+[|\-–—:]\s+|:\s+")
STRONG_WORDS = 5             # a phrase this many words long is a sentence, not a name: strong on its own
_TAGS = re.compile(r"<[^>]+>")
_NON_WORD_RE = re.compile(r"\W")
_WS_UNDER_RE = re.compile(r"[\s_]+")
_STRIP_CHARS = " \t\n.!?:;-|*\"'()[]¡¿"
_REGEX_META = frozenset(r"\.^$[]()|*+?{")


def _safe_prefix_len(pat: str) -> int:
    """Length of a leading literal prefix safe to factor into a trie (no top-level '|', no following quantifier)."""
    depth = 0
    in_cc = False
    i = 0
    n = len(pat)
    while i < n:
        c = pat[i]
        if c == "\\" and i + 1 < n:
            i += 2
            continue
        if in_cc:
            if c == "]":
                in_cc = False
        elif c == "[":
            in_cc = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "|" and depth == 0:
            return 0
        i += 1
    k = 0
    while k < n:
        c = pat[k]
        if c in _REGEX_META or not (c.isascii() and (c.isalnum() or c == " ")):
            break
        if k + 1 < n and pat[k + 1] in "?*+{":
            break
        k += 1
    return k


def _build_trie_pattern(patterns: list[str]) -> str:
    """Factor common literal ASCII prefixes into a prefix-trie alternation for fast CPython regex matching."""
    node: dict = {}
    other: list[str] = []
    for p in patterns:
        k = _safe_prefix_len(p)
        if k >= 2:
            cur = node
            for ch in p[:k]:
                cur = cur.setdefault(ch, {})
            cur.setdefault("", []).append(p[k:])
        else:
            other.append(p)

    def emit(d: dict) -> str:
        alts: list[str] = []
        for ch, sub in d.items():
            if ch == "":
                for tail in sub:
                    alts.append(f"(?:{tail})" if tail else "")
            else:
                # Compress single-child chains
                prefix = ch
                while len(sub) == 1 and "" not in sub:
                    nxt_ch, nxt_sub = next(iter(sub.items()))
                    prefix += nxt_ch
                    sub = nxt_sub
                body = emit(sub)
                alts.append(prefix + body)
        if len(alts) == 1:
            return alts[0]
        # Put non-empty alternatives before empty alternative if present
        non_empty = [a for a in alts if a]
        has_empty = len(non_empty) < len(alts)
        joined = "|".join(non_empty)
        if has_empty:
            return f"(?:{joined})?"
        return f"(?:{joined})"

    parts = []
    if node:
        parts.append(emit(node))
    parts.extend(f"(?:{p})" for p in other)
    return "|".join(parts)


_PHRASES_TRIE_PAT = _build_trie_pattern(PHRASES)
_PHRASES_TRIE_CS = re.compile(_PHRASES_TRIE_PAT)
_PREFILTER_CACHE: dict[str, tuple[re.Pattern, bool]] = {}


def _fold_extra_for_prefilter(pat: str) -> str | None:
    """Convert an IGNORECASE pattern into an unanchored lowercase prefilter pattern, or None if unsafe."""
    if "[^" in pat:
        return None
    out: list[str] = []
    i = 0
    n = len(pat)
    in_cc = False
    while i < n:
        c = pat[i]
        if c == "\\" and i + 1 < n:
            nxt = pat[i + 1]
            if nxt in "AZWDSB":
                out.append(c + nxt)
            else:
                out.append(c + (nxt.lower() if nxt.isascii() else nxt.casefold()))
            i += 2
            continue
        if not in_cc and c == "(" and i + 1 < n and pat[i + 1] == "?":
            if not pat.startswith("(?:", i):
                return None
        if c == "[" and not in_cc:
            in_cc = True
            out.append(c)
        elif c == "]" and in_cc:
            in_cc = False
            out.append(c)
        elif not in_cc and c in "^$":
            pass
        else:
            out.append(c.lower() if c.isascii() else c.casefold())
        i += 1
    return "".join(out)


def _get_prefilter(extra_rx) -> tuple[re.Pattern, bool]:
    if extra_rx is None:
        return _PHRASES_TRIE_CS, True
    pat = extra_rx.pattern
    cached = _PREFILTER_CACHE.get(pat)
    if cached is not None:
        return cached
    folded = _fold_extra_for_prefilter(pat)
    if folded is not None:
        try:
            rx = re.compile(_PHRASES_TRIE_PAT + "|" + folded)
            res = (rx, True)
            _PREFILTER_CACHE[pat] = res
            return res
        except re.error:
            pass
    res = (_PHRASES_TRIE_CS, False)
    _PREFILTER_CACHE[pat] = res
    return res


_MAX_WHOLE_LEN = max(len(w) for w in WHOLE)
_MAX_SINGLE_WHOLE_LEN = max(len(w) for w in WHOLE if " " not in w)


def _norm(s: str) -> str:
    if "_" in s or "  " in s or "\t" in s or "\n" in s or "\r" in s:
        s = _WS_UNDER_RE.sub(" ", s)
    s = s.strip(_STRIP_CHARS)
    return s.lower() if s.isascii() else s.casefold()


def unwrap(s: str) -> str:
    """Text inside a JSON object/array or an HTML snippet stored as a value; the value itself otherwise."""
    if not s:
        return s
    c0 = s[0]
    if c0 not in " \t\r\n{[<":
        return s
    t = s.strip()
    if not t:
        return s
    t0 = t[0]
    if t0 in "{[":
        try:
            obj = json.loads(t)
        except ValueError:
            return s
        parts = []

        def walk(o, depth=0):
            if depth > 4:
                return
            if isinstance(o, str):
                parts.append(o)
            elif isinstance(o, dict):
                for v in o.values():
                    walk(v, depth + 1)
            elif isinstance(o, list):
                for v in o:
                    walk(v, depth + 1)
        walk(obj)
        return " | ".join(parts)
    if t0 == "<" and _TAGS.search(t):
        return html.unescape(" | ".join(x.strip() for x in _TAGS.split(t) if x.strip()))
    return s


_JSON_ERROR_KEYS = frozenset((
    "error", "errors", "errormessage", "error_message", "status", "statuscode", "status_code",
    "response", "blocked", "captcha", "code", "reason",
))


def is_markup(s: str) -> bool:
    """A whole JSON object/array or HTML document where a text value should be."""
    if len(s) < 2:
        return False
    if s[0] not in " \t\r\n{[<":
        return False
    t = s.strip()
    if len(t) < 2:
        return False
    t0 = t[0]
    if t0 in "{[" and t[-1] in "}]":
        try:
            return isinstance(json.loads(t), (dict, list))
        except ValueError:
            return False
    if t0 == "<":
        low = t[:15].lower()
        return low.startswith("<!doctype") or low.startswith("<html")
    return False


def is_fake_markup(s: str, *, is_title: bool = False, check_block=None) -> bool:
    """True when a text field holds an HTML document or an error/block JSON payload (or any JSON in a title field).

    Schema 2: benign JSON code snippets in non-title text fields (e.g. body/description) are not flagged fake.
    """
    if len(s) < 2 or s[0] not in " \t\r\n{[<":
        return False
    t = s.strip()
    if len(t) < 2:
        return False
    t0 = t[0]
    if t0 == "<":
        low = t[:15].lower()
        return low.startswith("<!doctype") or low.startswith("<html")
    if t0 in "{[" and t[-1] in "}]":
        try:
            obj = json.loads(t)
        except ValueError:
            return False
        if not isinstance(obj, (dict, list)):
            return False
        if is_title:
            return True
        if check_block is not None and check_block(s) is not None:
            return True
        if isinstance(obj, dict):
            for k in obj:
                if isinstance(k, str) and k.lower() in _JSON_ERROR_KEYS:
                    return True
        return False
    return False


def _one_late_phrase(window: str, extra_rx) -> bool:
    """True when the window holds exactly one block phrase (overlapping matches count once) starting past MENTION_AFTER."""
    spans = sorted(m.span() for rx in (PHRASES_RX, extra_rx) if rx is not None for m in rx.finditer(window))
    if not spans:
        return False
    first_start, end = spans[0]
    for a, b in spans[1:]:
        if a >= end:
            return False
        end = max(end, b)
    return first_start >= MENTION_AFTER


def _hit_uncached(s: str, extra_rx, prefilter_rx: re.Pattern, extra_in_pre: bool) -> tuple[str, str] | None:
    if len(s) < 3:
        return None
    if s[0] not in " \t\r\n{[<":
        if s.isdigit():
            return None
        t = s
    else:
        if not s.strip():
            return None
        t = unwrap(s)
        if len(t) < 3:
            return None
        if t.isdigit():
            return None
    window = t if len(t) <= SCAN_ALL else t[:SCAN_HEAD]
    need_phrase_scan = True
    if window.isascii():
        wlow = window.lower()
        if prefilter_rx.search(wlow) is None:
            if extra_in_pre or extra_rx is None or extra_rx.search(window) is None:
                need_phrase_scan = False
    if need_phrase_scan and len(window) >= RICH_TEXT and _one_late_phrase(window, extra_rx):
        need_phrase_scan = False
    if need_phrase_scan:
        found = None
        for piece in _PIECES.split(window):
            letters = -1
            for rx in (PHRASES_RX, extra_rx):
                m = rx.search(piece) if rx is not None else None
                if m:
                    if letters < 0:
                        letters = len(_NON_WORD_RE.sub("", piece))
                    g = m.group(0)
                    other = letters - len(_NON_WORD_RE.sub("", g))
                    if other >= STRONG_EXTRA or len(g.split()) >= STRONG_WORDS:
                        return "strong", g
                    found = found or g
        if found:
            return "weak", found
    if len(t) <= 120:
        has_sp = " " in t or ":" in t
        if not has_sp:
            if len(t) <= (_MAX_WHOLE_LEN + 8 if "_" in t else _MAX_SINGLE_WHOLE_LEN + 8):
                n = _norm(t)
                if (n in WHOLE and not n.isdigit()) or (len(n) <= 20 and ("4" in n or "5" in n) and not n.isdigit() and CODE_RX.fullmatch(n)):
                    return "weak", t.strip()
        else:
            n = _norm(t)
            if (n in WHOLE and not n.isdigit()) or (len(n) <= 20 and ("4" in n or "5" in n) and not n.isdigit() and CODE_RX.fullmatch(n)):
                return "weak", t.strip()
            pieces = _PIECES.split(t)
            if len(pieces) > 1:
                for piece in pieces:
                    n = _norm(piece)
                    if (n in WHOLE and not n.isdigit()) or (len(n) <= 20 and ("4" in n or "5" in n) and not n.isdigit() and CODE_RX.fullmatch(n)):
                        return "weak", piece.strip()
    return None


def make_checker(extra_rx=None, cache_limit: int = 256_000):
    """Return a fast memoized `hit(s)` function bound to `extra_rx`."""
    prefilter_rx, extra_in_pre = _get_prefilter(extra_rx)
    cache: dict = {}
    _MISSING = object()

    def check_hit(s: str) -> tuple[str, str] | None:
        if type(s) is not str and not isinstance(s, str):
            return None
        ls = len(s)
        if ls < 3:
            return None
        c0 = s[0]
        if c0 not in " \t\r\n{[<":
            if s.isdigit():   # a bare number (a car model 530, a year) is data, not an error page: needs words like "HTTP 503"
                return None
            key = s if ls <= SCAN_ALL else (True, s[:SCAN_HEAD])
        else:
            key = s
        res = cache.get(key, _MISSING)
        if res is not _MISSING:
            return res
        res = _hit_uncached(s, extra_rx, prefilter_rx, extra_in_pre)
        if len(cache) >= cache_limit:
            cache.clear()
        cache[key] = res
        return res

    check_hit.cache = cache
    check_hit.cache_limit = cache_limit
    check_hit.uncached = lambda s: _hit_uncached(s, extra_rx, prefilter_rx, extra_in_pre)
    return check_hit


def hit(s: str, extra_rx=None) -> tuple[str, str] | None:
    """('strong'|'weak', matched text) or None for one string value."""
    if type(s) is not str and not isinstance(s, str):
        return None
    prefilter_rx, extra_in_pre = _get_prefilter(extra_rx)
    return _hit_uncached(s, extra_rx, prefilter_rx, extra_in_pre)
