"""Block, login and error pages saved as data. Two kinds of hits (docs/measures.md, "Fake row"):

- strong: a block sentence inside a longer text ("Please enable JS and disable any ad blocker", "Access Denied You don't
  have permission to access ..."). Real text rarely says this; a block page always does.
- weak: a whole short value, or one piece of a title split on " | ", " - ", " – ", that is a block label ("Access Denied",
  "Blocked - Indeed.com"). Real apps, films and games carry such names, so a weak hit counts only when the row has no
  real long text elsewhere.

Long texts (> SCAN_ALL chars) are searched only in their first SCAN_HEAD chars: a real description that mentions
"you have been blocked" in its middle is not a block page; a block page starts with its message.
"""
from __future__ import annotations

import html
import json
import re

SCAN_ALL = 1000
SCAN_HEAD = 400
STRONG_EXTRA = 10            # a phrase hit is strong when the string holds >= this many other letters
RICH_TEXT = 200              # a string this long, with no hit, is real content: weak hits in the row are ignored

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


def _norm(s: str) -> str:
    return re.sub(r"[\s_]+", " ", s).strip(" \t\n.!?:;-|*\"'()[]¡¿").casefold()


def unwrap(s: str) -> str:
    """Text inside a JSON object/array or an HTML snippet stored as a value; the value itself otherwise."""
    t = s.strip()
    if t[:1] in "{[":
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
    if t[:1] == "<" and _TAGS.search(t):
        return html.unescape(" | ".join(x.strip() for x in _TAGS.split(t) if x.strip()))
    return s


def is_markup(s: str) -> bool:
    """A whole JSON object/array or HTML document where a text value should be."""
    t = s.strip()
    if t[:1] in "{[" and t[-1:] in "}]":
        try:
            return isinstance(json.loads(t), (dict, list))
        except ValueError:
            return False
    low = t[:15].casefold()
    return low.startswith("<!doctype") or low.startswith("<html")


def hit(s: str, extra_rx=None) -> tuple[str, str] | None:
    """('strong'|'weak', matched text) or None for one string value."""
    if not isinstance(s, str) or not s.strip():
        return None
    t = unwrap(s)
    window = t if len(t) <= SCAN_ALL else t[:SCAN_HEAD]
    found = None
    for piece in _PIECES.split(window):
        letters = len(re.sub(r"\W", "", piece))
        for rx in (PHRASES_RX, extra_rx):
            m = rx.search(piece) if rx is not None else None
            if m:
                other = letters - len(re.sub(r"\W", "", m.group(0)))
                if other >= STRONG_EXTRA or len(m.group(0).split()) >= STRONG_WORDS:
                    return "strong", m.group(0)
                found = found or m.group(0)
    if found:
        return "weak", found
    if len(t) <= 120:
        for piece in [t, *_PIECES.split(t)]:
            n = _norm(piece)
            if n in WHOLE or CODE_RX.fullmatch(n):
                return "weak", piece.strip()
    return None
