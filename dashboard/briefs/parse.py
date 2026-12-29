from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse, urlsplit

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


_SAFE_SCHEMES = ("http", "https", "mailto")

def _default_gmail_account() -> str | None:
    """Default mailbox for canonical email links; from BRIEFS_TODO_REVIEW_ACCOUNT (host TOML/env)."""
    acct = os.environ.get("BRIEFS_TODO_REVIEW_ACCOUNT", "user@example.com").strip()
    if acct and _EMAIL_RE.match(acct):
        return acct
    return None
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_HEX16_RE = re.compile(r"^[0-9a-fA-F]{16}$")
_DODOSEND_SCHEME_RE = re.compile(
    r"^dodosend://thread/([0-9a-fA-F]{16})(?:\?account=([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}))?$"
)
_CANONICAL_DODOSEND_RE = re.compile(
    r"^https://dodosend\.com/t/([0-9a-fA-F]{16})(?:\?account=([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}))?$"
)
_GMAIL_THREAD_FRAG_RE = re.compile(
    r"^(all|inbox|sent|drafts|trash|spam|starred|imp|snoozed|scheduled|category/[^/]+|label/[^/]+)/([0-9a-fA-F]{16})$"
)
_DODOSEND_MD_RE = re.compile(
    r"dodosend://thread/[0-9a-fA-F]{16}(?:\?account=[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})?"
)



def _account_from_query(query: str) -> Optional[str]:
    vals = (parse_qs(query, keep_blank_values=True).get("account") or [])
    if vals and _EMAIL_RE.match(vals[0]):
        return vals[0]
    return None


def _account_from_gmail_path(path: str) -> Optional[str]:
    """Legacy /mail/u/<email>/ form (2026-12-23: returns Gmail 404 code 6446)."""
    m = re.search(r"/mail/u/([^/]+)/", path or "")
    if m and _EMAIL_RE.match(m.group(1)):
        return m.group(1)
    return None


def _account_from_gmail_authuser(query: str) -> Optional[str]:
    """Current ?authuser=<email> form (2026-12-23)."""
    vals = parse_qs(query or "", keep_blank_values=True).get("authuser") or []
    if vals and _EMAIL_RE.match(vals[0]):
        return vals[0]
    return None


def _resolved_account(account: Optional[str] = None) -> Optional[str]:
    if account and _EMAIL_RE.match(account):
        return account
    return _default_gmail_account()


def parse_gmail_thread_ref(url: Any) -> Optional[tuple[str, Optional[str]]]:
    """Extract (thread_id, account_or_None) from accepted Gmail/Dodosend URL forms.

    Inputs: https://dodosend.com/t/<16hex>?account=..., legacy
    https://dodo-link.pages.dev/t/<16hex>, dodosend://thread/<16hex>, and
    mail.google.com thread URLs (account taken from ?authuser=<email>, or legacy
    /mail/u/<email>/, when present).
    Search URLs are not thread refs.
    """
    if not isinstance(url, str):
        return None
    u = url.strip()
    if not u:
        return None
    m = _DODOSEND_SCHEME_RE.match(u)
    if m:
        return m.group(1).lower(), m.group(2)
    parsed = urlsplit(u)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() == "https" and host in PICKER_HOSTS:
        fe = parse_fairemail_link(u)
        if fe and fe[0]:
            return fe[0], fe[2]
        return None
    if parsed.scheme.lower() == "https" and host in {"dodosend.com", "dodo-link.pages.dev"}:
        pm = re.fullmatch(r"/t/([0-9a-fA-F]{16})", parsed.path)
        if pm:
            return pm.group(1).lower(), _account_from_query(parsed.query)
        return None
    if "mail.google.com" in host:
        acct = _account_from_gmail_authuser(parsed.query) or _account_from_gmail_path(parsed.path)
        gm = _GMAIL_THREAD_FRAG_RE.match(parsed.fragment)
        if gm:
            return gm.group(2).lower(), acct
        if is_gmail_mobile_path(parsed.path):
            # Mobile Gmail web (2026-12-23): /mail/mu/mp/<n>/?authuser=<email>#cv/All%20Mail/<16hex>
            from urllib.parse import unquote
            mm = _GMAIL_MOBILE_FRAG_RE.match(unquote(parsed.fragment))
            if mm:
                return mm.group(1).lower(), acct
            return None
        tf = re.search(r"thread-f:(\d+)", u)
        if tf:
            return format(int(tf.group(1)), "x"), acct
    return None


FAIREMAIL_HOST = "fairemail-link.pages.dev"  # legacy picker host (still live for older links)
# 2026-12-25: new picker links use multiemail-link.pages.dev; both hosts are recognized.
MULTIEMAIL_HOST = "multiemail-link.pages.dev"
PICKER_HOSTS = frozenset({FAIREMAIL_HOST, MULTIEMAIL_HOST})
_GMAIL_MOBILE_FRAG_RE = re.compile(r"^cv/[^/]*/([0-9a-fA-F]{16})$")
_MID_RE = re.compile(r"^[\x21-\x7e]+$")


def is_gmail_mobile_path(path: Any) -> bool:
    return isinstance(path, str) and path.lower().startswith("/mail/mu/")


def is_gmail_mobile_url(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    p = urlsplit(url.strip())
    return "mail.google.com" in (p.hostname or "").lower() and is_gmail_mobile_path(p.path)


def clean_message_id(raw: Any) -> Optional[str]:
    """RFC 822 Message-ID without <> and whitespace, or None if missing/invalid (mirrors fairemail-link mid.js)."""
    from urllib.parse import unquote
    if not isinstance(raw, str):
        return None
    cur = raw.strip()
    for _ in range(3):
        nxt = unquote(cur)
        if nxt == cur:
            break
        cur = nxt
    for _ in range(5):
        nxt = cur.strip().lstrip("<").rstrip(">").strip()
        if nxt == cur:
            break
        cur = nxt
    if not cur or len(cur) > 998 or not _MID_RE.match(cur) or "<" in cur or ">" in cur:
        return None
    at = cur.find("@")
    if at <= 0 or at == len(cur) - 1 or cur.find("@", at + 1) != -1:
        return None
    return cur


def parse_fairemail_link(url: Any) -> Optional[tuple[Optional[str], str, Optional[str]]]:
    """(thread_id_or_None, message_id, account_or_None) for a valid multiemail-link.pages.dev or legacy
    fairemail-link.pages.dev link, else None.

    Forms: /m/<urlencoded-msgid>, /?mid=..., /m/?mid=...; optional ?th=<16hex>&account=<email>.
    A link whose Message-ID is missing or invalid is not a usable FairEmail link (returns None).
    """
    if not isinstance(url, str):
        return None
    p = urlsplit(url.strip())
    if p.scheme.lower() != "https" or (p.hostname or "").lower() not in PICKER_HOSTS:
        return None
    q = parse_qs(p.query, keep_blank_values=True)
    picker = p.path.rstrip("/") == "/e"
    raw = None
    m = re.fullmatch(r"/m/(.+?)/?", p.path)
    if m:
        raw = m.group(1)
    elif (q.get("mid") or [""])[0]:
        raw = q["mid"][0]
    mid = clean_message_id(raw)
    th = (q.get("th") or [""])[0].strip().lower()
    tid = th if _HEX16_RE.match(th) else None
    if picker:
        # 2026-12-23 (later) single email link: /e/?th=<16hex>&account=<email>[&mid=<msgid>].
        # Needs a valid thread id; mid is optional (omitted when the RFC 822 Message-ID is unknown).
        if not tid:
            return None
        return tid, (mid or ""), _account_from_query(p.query)
    if not mid:
        return None
    return tid, mid, _account_from_query(p.query)


def is_email_picker_url(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    p = urlsplit(url.strip())
    return p.scheme.lower() == "https" and (p.hostname or "").lower() in PICKER_HOSTS and p.path.rstrip("/") == "/e"


def email_picker_url(tid: str, account: Optional[str] = None, message_id: Optional[str] = None) -> str:
    """Canonical single email link (2026-12-23 later): the 4-button picker
    https://multiemail-link.pages.dev/e/?th=<16hex>&account=<email>[&mid=<urlencoded-msgid>]
    (2026-12-25: multiemail-link.pages.dev replaced fairemail-link.pages.dev for new links)."""
    from urllib.parse import quote
    t = tid.strip().lower()
    if not _HEX16_RE.match(t):
        raise ValueError(f"invalid Gmail thread id: {tid!r}")
    acct = _resolved_account(account)
    url = f"https://{MULTIEMAIL_HOST}/e/?th={t}" + (f"&account={acct}" if acct else "")
    mid = clean_message_id(message_id) if message_id else None
    if mid:
        # Canonical format: Message-ID without < > before URL-encoding (no %3C/%3E).
        url += "&mid=" + quote(mid, safe="")
    return url


def fairemail_url(message_id: str, tid: Optional[str] = None, account: Optional[str] = None) -> str:
    """Canonical FairEmail link: https://fairemail-link.pages.dev/m/<%40-encoded msgid>?th=<16hex>&account=<email>."""
    from urllib.parse import quote
    mid = clean_message_id(message_id)
    if not mid:
        raise ValueError(f"invalid RFC 822 Message-ID: {message_id!r}")
    url = f"https://{FAIREMAIL_HOST}/m/{quote('<' + mid + '>', safe='')}"
    params = []
    if tid and _HEX16_RE.match(tid.strip()):
        params.append(f"th={tid.strip().lower()}")
    _acct = _resolved_account(account)
    if _acct:
        params.append(f"account={_acct}")
    return url + ("?" + "&".join(params) if params else "")


def gmail_mobile_url(tid: str, account: Optional[str] = None) -> str:
    """Canonical mobile Gmail web thread link (opens the full thread in Android Chrome)."""
    t = tid.strip().lower()
    if not _HEX16_RE.match(t):
        raise ValueError(f"invalid Gmail thread id: {tid!r}")
    acct = _resolved_account(account)
    q = f"?authuser={acct}" if acct else ""
    return f"https://mail.google.com/mail/mu/mp/111/{q}#cv/All%20Mail/{t}"


def dodosend_thread_url(tid: str, account: Optional[str] = None) -> str:
    """Canonical Dodosend thread link: https://dodosend.com/t/<16hex>?account=<email>."""
    t = tid.strip().lower()
    if not _HEX16_RE.match(t):
        raise ValueError(f"invalid Gmail thread id: {tid!r}")
    acct = _resolved_account(account)
    if acct:
        return f"https://dodosend.com/t/{t}?account={acct}"
    return f"https://dodosend.com/t/{t}"


def gmail_web_url(tid: str, account: Optional[str] = None) -> str:
    """Canonical Gmail web thread link: https://mail.google.com/mail/?authuser=<email>#all/<16hex>.

    2026-12-23: /mail/u/<email>/ returns Gmail Temporary Error 404 (code 6446).
    """
    t = tid.strip().lower()
    if not _HEX16_RE.match(t):
        raise ValueError(f"invalid Gmail thread id: {tid!r}")
    acct = _resolved_account(account)
    if acct:
        return f"https://mail.google.com/mail/?authuser={acct}#all/{t}"
    return f"https://mail.google.com/mail/u/0/#all/{t}"


def is_canonical_dodosend_url(url: Any) -> bool:
    """True only for https://dodosend.com/t/<exactly 16 hex> with optional account=email."""
    if not isinstance(url, str):
        return False
    return bool(_CANONICAL_DODOSEND_RE.match(url.strip()))


def rewrite_gmail_link_for_display(url: Any) -> str:
    """Keep Gmail web thread links as Gmail web; rewrite legacy dodo-link / dodosend:// to Dodosend https.

    Gmail thread links (legacy /mail/u/0/, /mail/u/<email>/, or ?authuser=) are emitted as
    https://mail.google.com/mail/?authuser=<email>#all/<tid> (2026-12-23). Other Gmail links
    (search, drafts, ...) in /mail/u/<email>/ or /mail/u/<n>/ form are rewritten to ?authuser= too.
    """
    if not isinstance(url, str):
        return url
    u = url.strip()
    ref = parse_gmail_thread_ref(u)
    if not ref:
        return _rewrite_legacy_gmail_u_path(u)
    tid, acct = ref
    if is_email_picker_url(u):
        fe = parse_fairemail_link(u)
        return email_picker_url(fe[0], fe[2], fe[1]) if fe else u
    fe = parse_fairemail_link(u)
    if fe:
        return fairemail_url(fe[1], fe[0], fe[2])
    if is_gmail_mobile_url(u):
        return gmail_mobile_url(tid, acct)
    if "mail.google.com" in u:
        return gmail_web_url(tid, acct)
    return dodosend_thread_url(tid, acct)


_LEGACY_GMAIL_U_EMAIL_RE = re.compile(r"^(https://mail\.google\.com)/mail/u/([^/?#]+)/?(.*)$", re.I)


def _rewrite_legacy_gmail_u_path(u: str) -> str:
    """Rewrite non-thread Gmail links using /mail/u/<email>/ to /mail/?authuser=<email> (2026-12-23)."""
    m = _LEGACY_GMAIL_U_EMAIL_RE.match(u)
    if not m:
        return u
    from urllib.parse import unquote
    acct = unquote(m.group(2))
    if not _EMAIL_RE.match(acct):
        if not acct.isdigit():
            return u
        acct = _default_gmail_account()  # /mail/u/0/: folder link; use the default mailbox via ?authuser=
    rest = m.group(3)
    frag = ""
    if "#" in rest:
        rest, frag = rest.split("#", 1)
        frag = "#" + frag
    query = rest[1:] if rest.startswith("?") else ""
    parts = [p for p in query.split("&") if p and not p.startswith("authuser=")]
    q = "&".join(([f"authuser={acct}"] if acct else []) + parts)
    return f"{m.group(1)}/mail/" + (f"?{q}" if q else "") + frag


def is_safe_url(url: Any) -> bool:
    """True for http(s)/mailto URLs and same-site relative paths; False for javascript:, data:, etc. (M-5)."""
    if not isinstance(url, str):
        return False
    u = url.strip()
    if not u:
        return False
    # Browsers ignore ASCII control chars/whitespace inside the scheme ("java\tscript:").
    compact = re.sub(r"[\x00-\x20\x7f]", "", u).lower()
    m = re.match(r"^([a-z][a-z0-9+.\-]*):", compact)
    if m:
        return m.group(1) in _SAFE_SCHEMES
    if compact.startswith("//") or compact.startswith("\\") or compact.startswith("/\\"):
        return False  # protocol-relative: treat as off-site, not allowed
    return True  # scheme-less = relative to the dashboard (e.g. "/i/3", or a bare label stored as url)


def safe_url(url: Any, fallback: str = "#") -> str:
    if not isinstance(url, str):
        return fallback
    rewritten = rewrite_gmail_link_for_display(url.strip())
    return rewritten if is_safe_url(rewritten) else fallback


def filter_safe_links(links: Any) -> list[dict[str, str]]:
    """Drop unsafe hrefs and rewrite legacy thread URLs; keep Gmail web thread links as Gmail web."""
    out: list[dict[str, str]] = []
    for l in links or []:
        if not isinstance(l, dict) or not isinstance(l.get("url"), str):
            continue
        rewritten = rewrite_gmail_link_for_display(l["url"].strip())
        if is_safe_url(rewritten):
            item = dict(l)
            item["url"] = rewritten
            out.append(item)
    return out


# Email-link rule (2026-11-15): in chat/markdown each email link is two links whose link
# text is a single regular space, Dodosend first then Gmail web. The web dashboard
# shows the vendored Dodosend and Gmail favicons instead (see email_link_kind).
EMAIL_LINK_LABEL = " "
# 2026-12-25: the single picker link is shown as [📬](...).
EMAIL_PICKER_LABEL = "📬"
# Older pair labels (2026-11-14 emoji pair, · fallback); accepted and rewritten to a space.
EMAIL_LEGACY_PAIR_LABELS = frozenset({"🍎", "🤖", "·"})
# 2026-12-23 4-link format: the mobile Gmail link text is 📱.
EMAIL_MOBILE_LINK_LABEL = "📱"
# Word labels we never emit for a thread pair; incoming ones are rewritten.
EMAIL_PAIR_WORD_LABELS = frozenset({
    "gmail", "dodosend", "dodo", "email", "thread", "mail", "e-mail",
    "macos", "mac", "android", "gmail web", "web",
    "fairemail", "fair email", "mobile", "mobile gmail", "gmail mobile", "desktop", "desktop gmail",
})
# 2026-12-23: compact 4-link email format, in this order:
#   1 Dodosend, 2 Desktop Gmail, 3 FairEmail (only when the RFC 822 Message-ID is known), 4 Mobile Gmail.
EMAIL_LINK_ORDER = ("dodosend", "gmail", "fairemail", "gmail_mobile")
EMAIL_LINK_KINDS = {
    "dodosend": {"name": "Dodosend", "icon": "favicon-dodosend.png"},
    "gmail": {"name": "Gmail (desktop)", "icon": "favicon-gmail.png"},
    "fairemail": {"name": "FairEmail", "icon": "favicon-fairemail.png"},
    "picker": {"name": "Email (choose app)", "icon": "favicon-fairemail.png"},
    "gmail_mobile": {"name": "Gmail (mobile)", "icon": "favicon-gmail-mobile.svg"},
}


def is_email_pair_label(label: object) -> bool:
    """True for thread-pair link texts that are not title words: a space (or empty), 🍎, 🤖, or ·."""
    if not isinstance(label, str):
        return False
    lab = label.strip()
    return lab == "" or lab in EMAIL_LEGACY_PAIR_LABELS or lab == EMAIL_MOBILE_LINK_LABEL or lab == EMAIL_PICKER_LABEL


def is_email_pair_word_label(label: object) -> bool:
    """True for word labels (Gmail, Dodosend, macOS, Android, ...) that the pair rule replaces."""
    return isinstance(label, str) and label.strip().lower() in EMAIL_PAIR_WORD_LABELS


def email_link_kind(url: Any) -> Optional[str]:
    """'dodosend', 'gmail' (desktop), 'fairemail' or 'gmail_mobile' for an email thread link, else None."""
    if not isinstance(url, str):
        return None
    u = url.strip()
    host = (urlsplit(u).hostname or "").lower()
    if host in PICKER_HOSTS:
        if not parse_fairemail_link(u):
            return None
        return "picker" if is_email_picker_url(u) else "fairemail"
    if not parse_gmail_thread_ref(u):
        return None
    if "mail.google.com" in host:
        return "gmail_mobile" if is_gmail_mobile_url(u) else "gmail"
    return "dodosend"


# Truncated decimal thread-f ids: 16 decimal digits starting with 18 (real Gmail hex ids from that era contain a-f).
_TRUNCATED_DECIMAL_RE = re.compile(r"18[0-9]{14}")


def _thread_id_from_item_key(item_key: Any) -> Optional[str]:
    if not isinstance(item_key, str):
        return None
    m = re.fullmatch(r"gmail:([0-9a-fA-F]{16})", item_key.strip())
    return m.group(1).lower() if m else None


def ensure_email_link_pair(links: Any, item_key: Any = None) -> list[dict[str, str]]:
    """Ensure each known Gmail thread is ONE compact email link (2026-12-23 later choice):

    the 4-button picker https://multiemail-link.pages.dev/e/?th=<16hex>&account=<email>[&mid=<msgid>],
    label "📬". Buttons on the picker page, in order: Dodosend, Desktop Gmail, FairEmail, Mobile Gmail.
    &mid= is included only when a valid RFC 822 Message-ID is known for that thread (from a stored
    picker link or a legacy FairEmail /m/ link); otherwise it is omitted.
    Legacy Dodosend / Gmail (desktop or mobile) / FairEmail links in older briefs are recognized and
    folded into the single picker link. Legacy dodo-link / dodosend:// URLs are accepted.
    Gmail #search/ links are kept only when no thread id is known.
    A gmail:<16hex> item_key synthesizes the picker link even when no links are stored.
    Broken fairemail-link URLs (no valid thread id / Message-ID) are dropped, never emitted.
    Other (non-thread) links are preserved after the email links.
    (Name kept for callers; it used to emit the Dodosend + Gmail pair.)
    """
    raw = [l for l in (links or []) if isinstance(l, dict) and isinstance(l.get("url"), str)]
    tids: list[str] = []
    accts: dict[str, Optional[str]] = {}
    mids: dict[str, str] = {}
    loose_mids: list[tuple[str, Optional[str]]] = []  # legacy FairEmail /m/ links without th=
    decimal_prefixes: set[str] = set()  # first 16 digits of any thread-f:<decimal> ids in the links
    others: list[dict[str, str]] = []
    searches: list[dict[str, str]] = []

    def _add_tid(tid: str, acct: Optional[str]) -> None:
        t = tid.strip().lower()
        if not _HEX16_RE.match(t):
            return
        if t not in accts:
            tids.append(t)
            accts[t] = acct if (acct and _EMAIL_RE.match(acct)) else None
        elif not accts[t] and acct and _EMAIL_RE.match(acct):
            accts[t] = acct

    for l in raw:
        u = l["url"].strip()
        for _tf in re.findall(r"thread-f:(\d{17,})", u):
            decimal_prefixes.add(_tf[:16])
        fe = parse_fairemail_link(u)
        if fe:
            if fe[0]:
                _add_tid(fe[0], fe[2])
                if fe[1]:
                    mids.setdefault(fe[0], fe[1])
            elif fe[1]:
                loose_mids.append((fe[1], fe[2]))
            continue
        if (urlsplit(u).hostname or "").lower() in PICKER_HOSTS:
            continue  # broken picker URL: drop
        ref = parse_gmail_thread_ref(u)
        if ref:
            _add_tid(ref[0], ref[1])
            continue
        rewritten = rewrite_gmail_link_for_display(u)
        if not is_safe_url(rewritten):
            continue
        item = dict(l)
        item["url"] = rewritten
        parsed = urlsplit(rewritten)
        host = (parsed.hostname or "").lower()
        if "mail.google.com" in host and parsed.fragment.startswith("search/"):
            searches.append(item)
        else:
            others.append(item)

    key_tid = _thread_id_from_item_key(item_key)
    if key_tid:
        _add_tid(key_tid, None)

    # Old briefs stored truncated decimal Gmail thread-f:<decimal> ids (first 16 digits,
    # e.g. gmail:1873137137417478) as item keys; those render an extra broken picker link
    # next to the real hex thread. Drop such all-decimal 18... ids when another thread is known.
    decimal_candidates = {
        t for t in tids
        if _TRUNCATED_DECIMAL_RE.fullmatch(t) and (t == key_tid or t in decimal_prefixes)
    }
    if decimal_candidates and any(t not in decimal_candidates for t in tids):
        tids = [t for t in tids if t not in decimal_candidates]

    if loose_mids and len(tids) == 1:
        mids.setdefault(tids[0], loose_mids[0][0])
        if not accts[tids[0]] and loose_mids[0][1]:
            accts[tids[0]] = loose_mids[0][1]

    out: list[dict[str, str]] = []
    for tid in tids:
        out.append({"label": EMAIL_PICKER_LABEL, "url": email_picker_url(tid, accts.get(tid), mids.get(tid))})
    if not tids:
        out.extend(searches)
    out.extend(others)
    return out


def extract_links(text: str) -> list[dict[str, str]]:
    """Extract markdown [label](url) links and bare http(s) URLs."""
    links: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    # Markdown links: [label](url) — http(s) and dodosend://thread/...
    md_matches = re.findall(r"\[([^\]]+)\]\((https?://[^\)]+|dodosend://thread/[0-9a-fA-F]{16}(?:\?account=[^\)\s]+)?)\)", text)
    for label, url in md_matches:
        u = url.strip()
        if u not in seen_urls:
            links.append({"label": label.strip(), "url": u})
            seen_urls.add(u)

    # Bare URLs
    # Strip markdown link targets to avoid double-counting
    stripped = re.sub(r"\[([^\]]+)\]\((https?://[^\)]+|dodosend://thread/[0-9a-fA-F]{16}(?:\?account=[^\)\s]+)?)\)", "", text)
    bare_matches = re.findall(r"https?://[^\s\)\"',;]+", stripped)
    for u in bare_matches:
        u_clean = u.rstrip(".,;:!?'\")")
        if u_clean and u_clean not in seen_urls:
            links.append({"label": u_clean, "url": u_clean})
            seen_urls.add(u_clean)
    for u in _DODOSEND_MD_RE.findall(stripped):
        if u not in seen_urls:
            links.append({"label": u, "url": u})
            seen_urls.add(u)

    return links


def normalize_url(url: str) -> str:
    """Normalize a URL to produce a canonical representation for item keys."""
    ref = parse_gmail_thread_ref(url)
    if ref:
        return f"gmail:{ref[0]}"

    parsed = urlparse(url)

    # mail.google.com -> extract 16-hex thread id if present (legacy / odd shapes)
    if "mail.google.com" in parsed.netloc:
        m = re.search(r"([0-9a-fA-F]{16})", url)
        if m:
            return f"gmail:{m.group(1).lower()}"

    # gerrit review urls -> keep change number (e.g. /#/c/17048/ -> /c/17048)
    if "gerrit" in parsed.netloc:
        m = re.search(r"/c/(\d+)", url)
        if m:
            return f"https://{parsed.netloc}/c/{m.group(1)}"

    # Standard URL: strip query, fragment, and trailing slash
    clean = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
    return clean


def extract_flags(line: str) -> set[str]:
    """Extract NEW, updated, or resolved flags from an item line."""
    flags: set[str] = set()
    lower = line.lower()

    # NEW:
    # \bNEW\b (case-sensitive or whole word uppercase) or (new) or new: at start
    if re.search(r"\bNEW\b", line) or "(new)" in lower or re.match(r"^\s*new\s*:", lower):
        flags.add("NEW")

    # updated:
    if "(updated)" in lower or re.match(r"^\s*updated\s*:", lower):
        flags.add("updated")

    # resolved:
    # (resolved) or resolved / ✅ / done at line start or (done)
    if (
        "(resolved)" in lower
        or "(done)" in lower
        or "✅" in line
        or re.match(r"^\s*(?:resolved|done)\b", lower)
    ):
        flags.add("resolved")

    return flags


# Markdown link with any label, including the empty/space labels of email links ([ ](...) , [](...)).
_EMAIL_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\(([^\)]+)\)")


def _strip_link_separators(t: str) -> str:
    """Drop the ' · ' separators of the 2026-12-23 4-link email format once the links are gone."""
    t = re.sub(r"(?:\s*·\s*)+(?=\s|$)", " ", t)
    t = re.sub(r"^\s*·\s*", "", t)
    return t


def clean_title(text: str) -> str:
    """Extract a clean, plain text title from an item's first sentence or clause (<=160 chars)."""
    # Replace markdown links [label](url) with label; email-pair labels (space, 🍎/🤖/·,
    # or a word like Gmail/Dodosend on a thread URL) are not title text
    def _md_link_label(m: re.Match[str]) -> str:
        label = m.group(1)
        if is_email_pair_label(label):
            return ""
        if is_email_pair_word_label(label) and parse_gmail_thread_ref(m.group(2)):
            return ""
        return label

    t = _EMAIL_MD_LINK_RE.sub(_md_link_label, text)
    t = _strip_link_separators(t)
    # Remove markdown styling
    t = t.replace("**", "").replace("*", "").replace("`", "")
    # Remove flag tags like (new), (updated), (resolved), NEW:
    t = re.sub(r"(?i)\((?:new|updated|resolved|done)\)", "", t)
    t = re.sub(r"(?i)^\s*(?:new|updated|resolved|done)\s*:\s*", "", t)
    t = re.sub(r"^\s*✅\s*", "", t)
    # Strip leading display numbers or bullets if present
    t = re.sub(r"^\s*(?:[-*]\s+)?(?:\d+(?:\.\d+[a-z]?)?\.?)\s+", "", t)
    # Collapse whitespace
    t = " ".join(t.split())

    # Get first sentence or clause
    # Split on period, question mark, or exclamation mark followed by space or end
    m = re.search(r"^(.*?)(?:[\.!\?](?:\s|$)|$)", t)
    first_sent = m.group(1).strip() if m else t
    if not first_sent:
        first_sent = t

    if len(first_sent) > 160:
        first_sent = first_sent[:157] + "..."
    return first_sent


def compute_item_key(item_text: str, title: str) -> str:
    """
    Generate stable item_key:
    1) Preferred source URL or first non-sheet URL
    2) Gmail thread id in text
    3) Else 'h:' + sha1(normalized title)[:12]
    """
    links = extract_links(item_text)
    source_links = [l["url"] for l in links if "docs.google.com/spreadsheets" not in l["url"]]

    # 1) Any recognized Gmail/Dodosend thread URL -> gmail:<id>
    for u in source_links:
        ref = parse_gmail_thread_ref(u)
        if ref:
            return f"gmail:{ref[0]}"

    # 1b) Preferred hosts
    preferred_hosts = [
        "mail.google.com", "dodosend.com", "dodo-link.pages.dev",
        "github.com", "forgejo", "atlassian.net", "gerrit",
    ]
    chosen_url = None
    for host in preferred_hosts:
        for u in source_links:
            if host in u:
                chosen_url = u
                break
        if chosen_url:
            break

    if not chosen_url and source_links:
        chosen_url = source_links[0]

    if chosen_url:
        return normalize_url(chosen_url)

    # 2) Gmail thread id in text
    gm = re.search(r"\b(?:thread|threadId)[ \t:=#]+([0-9a-fA-F]{16})\b", item_text, re.I)
    if gm:
        return f"gmail:{gm.group(1).lower()}"

    # 3) Hash of normalized title
    t = title.lower()
    # Strip flags words: new, updated, resolved, still, now
    t = re.sub(r"\b(new|updated|resolved|still|now|done)\b", " ", t)
    # Strip dates / times / numbers
    t = re.sub(r"\b\d+([:.]\d+)?\s*(am|pm|et)?\b", " ", t, flags=re.I)
    t = re.sub(
        r"\b(mon|tue|wed|thu|fri|sat|sun|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        " ",
        t,
    )
    t = re.sub(
        r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|january|february|march|april|june|july|august|september|october|november|december)\b",
        " ",
        t,
    )
    t = re.sub(r"\b\d+\b", " ", t)
    # Strip punctuation
    t = re.sub(r"[^\w\s]", " ", t)
    # Collapse spaces and take first 12 words
    words = [w for w in t.split() if w][:12]
    norm_str = " ".join(words)
    if not norm_str:
        # Title was only dates/numbers/flag words (e.g. a "Sunday Oct 25" section header).
        # Don't let all of these collapse onto sha1(""); key on the raw title + text instead.
        raw = " ".join(f"{title} {item_text}".lower().split())
        norm_str = "raw:" + raw[:200]
    h = hashlib.sha1(norm_str.encode("utf-8")).hexdigest()[:12]
    return f"h:{h}"


def parse_date_hint(
    title: str,
    sheet_name: str = "",
    body: str = "",
    fallback: Optional[str] = None,
) -> Optional[str]:
    """Detect report date (YYYY-MM-DD) from sheet name, title, or body."""
    # 1. From sheet name (e.g. 'Radar weekly 2026-10-23')
    if sheet_name:
        m = re.search(r"\b(20\d\d-\d\d-\d\d)\b", sheet_name)
        if m:
            return m.group(1)

    # 2. Explicit YYYY-MM-DD in title or first lines of body
    for t in [title, body[:500]]:
        m = re.search(r"\b(20\d\d-\d\d-\d\d)\b", t)
        if m:
            return m.group(1)

    # 3. Month + Day in title (e.g. 'Fri Oct 23')
    m = re.search(
        r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b",
        title,
        re.I,
    )
    if m:
        mon_str = m.group(1).lower()[:3]
        month = MONTHS.get(mon_str, 10)
        day = int(m.group(2))
        year = 2026  # default year
        return f"{year:04d}-{month:02d}-{day:02d}"

    return fallback


def parse_kind_hint(title: str, sheet_name: str = "") -> str:
    """Detect report kind ('weekly' or 'daily')."""
    text = f"{title} {sheet_name}".lower()
    if "weekly" in text or "review" in text and "weekly" in text:
        return "weekly"
    return "daily"


def parse_sheet_info(md: str) -> tuple[Optional[str], Optional[str]]:
    """Extract reply sheet URL and sheet label/name from markdown."""
    # Markdown link to docs.google.com/spreadsheets
    m = re.search(
        r"\[([^\]]+)\]\((https://docs\.google\.com/spreadsheets[^\)]+)\)",
        md,
    )
    if m:
        return m.group(2).strip(), m.group(1).strip()

    # Bare spreadsheet URL
    m_bare = re.search(r"(https://docs\.google\.com/spreadsheets[^\s\)\"',;]+)", md)
    if m_bare:
        return m_bare.group(1).strip(), None

    # Format like "Sheet: Radar replies 2026-10-22 1DfO6oO-..."
    m_id = re.search(
        r"Sheet:\s*([^\n\r]+?)\s+([a-zA-Z0-9_-]{30,})",
        md,
    )
    if m_id:
        label = m_id.group(1).strip()
        sheet_id = m_id.group(2).strip()
        return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit", label

    return None, None


def parse_brief(md: str, default_date: Optional[str] = None) -> dict[str, Any]:
    """
    Parse a markdown brief into structured report metadata and items.
    Returns:
    {
        title: str,
        sheet_url: str | None,
        sheet_name: str | None,
        date_hint: str | None,
        kind_hint: str,
        items: list[dict]
    }
    """
    lines = md.splitlines()

    # Title detection: first bold line, or heading (#), or first non-empty line
    title = ""
    title_explicit = False
    for line in lines:
        s = line.strip()
        if not s:
            continue
        # Bold line alone or starting line e.g. **Radar weekly review...**
        bold_m = re.match(r"^\*\*([^*]+)\*\*", s)
        if bold_m:
            title = s.replace("**", "").strip()
            title_explicit = True
            break
        if s.startswith("#"):
            title = s.lstrip("#").strip()
            title_explicit = True
            break
        if not title:
            title = s
            # A plain first line still counts as a title when it names the brief.
            if re.search(r"\b(daily|weekly|review|roundup|brief|update)\b", s[:80], re.I) and re.search(
                r"\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b",
                s[:80],
                re.I,
            ):
                title_explicit = True
            break

    sheet_url, sheet_name = parse_sheet_info(md)
    date_hint = parse_date_hint(title if title_explicit else "", sheet_name or "", "", fallback=default_date)
    kind_hint = parse_kind_hint(title, sheet_name or "")

    # Item parsing
    items: list[dict[str, Any]] = []
    current_section: Optional[str] = None
    current_item: Optional[dict[str, Any]] = None
    pos = 0

    for line in lines:
        stripped = line.strip()

        # Section heading: bold alone on a line, e.g. **Needs you (ranked)**
        sec_m = re.match(r"^\*\*([^*]+)\*\*\s*$", stripped)
        if sec_m:
            current_section = sec_m.group(1).strip()
            current_item = None
            continue

        # Sub-item line: e.g. "   - 1.1 text" or "   1.1. text" or "   1.2a text"
        sub_m = re.match(r"^\s{2,}(?:[-*]\s+)?(\d+\.\d+[a-z]?)\.?\s+(.*)", line)
        if sub_m:
            disp_id = sub_m.group(1)
            rest = sub_m.group(2)
            # Parent display ID is the part before the dot
            parent_disp_id = disp_id.rsplit(".", 1)[0]
            pos += 1
            current_item = {
                "display_id": disp_id,
                "parent_display_id": parent_disp_id,
                "position": pos,
                "section": current_section,
                "lines": [rest],
                "flags": extract_flags(rest),
            }
            items.append(current_item)
            continue

        # Top-level item line: e.g. "1. text" or " 1. text"
        top_m = re.match(r"^\s{0,1}(\d+)\.\s+(.*)", line)
        if top_m:
            disp_id = top_m.group(1)
            rest = top_m.group(2)
            pos += 1
            current_item = {
                "display_id": disp_id,
                "parent_display_id": None,
                "position": pos,
                "section": current_section,
                "lines": [rest],
                "flags": extract_flags(rest),
            }
            items.append(current_item)
            continue

        # Blank line does not end an item, but don't append to lines
        if not stripped:
            continue

        # Non-indented heading or paragraph ends the current item
        if line.startswith("#") or (not line.startswith(" ") and not line.startswith("\t")):
            current_item = None
            continue

        # Indented continuation line
        if current_item is not None:
            current_item["lines"].append(stripped)
            # Also check flags on continuation lines
            current_item["flags"].update(extract_flags(stripped))

    if not items:
        for line in lines:
            m_inl = re.match(r"^\s*(?:Open needing operator|Needs operator|Needs you)[^:]{0,40}:\s*(.+)$", line, re.I)
            if not m_inl:
                continue
            for part in re.split(r";\s*(?=\d+\s)", m_inl.group(1)):
                m_p = re.match(r"^(\d+)\s+(.*)", part.strip())
                if not m_p:
                    continue
                pos += 1
                items.append({
                    "display_id": m_p.group(1),
                    "parent_display_id": None,
                    "position": pos,
                    "section": "Needs you",
                    "lines": [m_p.group(2).strip().rstrip(".")],
                    "flags": extract_flags(m_p.group(2)),
                })
            break

    # Finalize items
    final_items: list[dict[str, Any]] = []
    for it in items:
        text_md = "\n".join(it["lines"]).strip()
        first_line = it["lines"][0] if it["lines"] else ""
        it_title = clean_title(first_line)
        links = extract_links(text_md)
        flags = it["flags"]
        item_key = compute_item_key(text_md, it_title)

        final_items.append({
            "display_id": it["display_id"],
            "parent_display_id": it["parent_display_id"],
            "position": it["position"],
            "section": it["section"],
            "text_md": text_md,
            "title": it_title,
            "links": links,
            "flags": flags,
            "item_key": item_key,
        })

    return {
        "title": title,
        "title_explicit": title_explicit,
        "sheet_url": sheet_url,
        "sheet_name": sheet_name,
        "date_hint": date_hint,
        "kind_hint": kind_hint,
        "items": final_items,
    }


def parse_cos_reqs(reqs_list: list[dict[str, Any]], default_date: str) -> dict[str, Any]:
    """
    Parse Chief of Staff batchUpdate requests list into a structured report.
    Returns:
    {
        title: "Chief of Staff",
        date: str,
        kind: "cos",
        sheet_url: str | None,
        items: list[dict],
        body_md: str
    }
    """
    rows: list[Any] = []
    for req in reqs_list:
        if "updateCells" in req:
            rows = req["updateCells"].get("rows", [])
            break

    items: list[dict[str, Any]] = []
    md_lines: list[str] = ["# Chief of Staff\n"]
    pos = 0

    for idx, row in enumerate(rows):
        if idx == 0:
            continue  # Skip header row

        vals = row.get("values", [])
        col_vals: list[str] = []
        for c in vals:
            u = c.get("userEnteredValue", {})
            if "stringValue" in u:
                col_vals.append(u["stringValue"])
            elif "formulaValue" in u:
                col_vals.append(u["formulaValue"])
            elif "numberValue" in u:
                col_vals.append(str(u["numberValue"]))
            else:
                col_vals.append("")

        while len(col_vals) < 5:
            col_vals.append("")

        disp_id = col_vals[0].strip()
        item_title = col_vals[1].strip()
        status_details = col_vals[2].strip()
        reply_cell = col_vals[3].strip()
        links_cell = col_vals[4].strip()

        if not disp_id and not item_title:
            continue

        parent_disp_id = disp_id.rsplit(".", 1)[0] if "." in disp_id else None

        # Extract links from links_cell
        links: list[dict[str, str]] = []
        # parse =HYPERLINK("url","label")
        for m in re.finditer(r'=HYPERLINK\("([^"]+)",\s*"([^"]+)"\)', links_cell):
            if is_safe_url(m.group(1)):
                links.append({"url": m.group(1).strip(), "label": m.group(2).strip()})
        # parse plain URLs
        for m in re.finditer(r"https?://[^\s\)\"',;]+", links_cell):
            u = m.group(0).rstrip(".,;:!?'\")")
            if not any(l["url"] == u for l in links):
                links.append({"url": u, "label": u})

        # Also extract links from status/details
        links.extend([l for l in extract_links(status_details) if not any(x["url"] == l["url"] for x in links)])

        # Construct markdown representation
        body_parts = []
        if status_details:
            body_parts.append(status_details)
        if links:
            links_md = " ".join([f"[{l['label']}]({l['url']})" for l in links])
            body_parts.append(links_md)
        text_md = "\n".join(body_parts)

        # Append to synthesized markdown
        indent = "   - " if parent_disp_id else ""
        if parent_disp_id:
            md_lines.append(f"{indent}{disp_id} **{item_title}**: {text_md}")
        else:
            md_lines.append(f"\n{disp_id}. **{item_title}**\n   {text_md}")

        pos += 1
        flags = extract_flags(f"{item_title} {status_details}")
        item_key = compute_item_key(text_md, clean_title(item_title))

        items.append({
            "display_id": disp_id,
            "parent_display_id": parent_disp_id,
            "position": pos,
            "section": None,
            "text_md": text_md,
            "title": clean_title(item_title),
            "links": links,
            "flags": flags,
            "item_key": item_key,
        })

    return {
        "title": "Chief of Staff",
        "date": default_date,
        "kind": "cos",
        "sheet_url": None,
        "items": items,
        "body_md": "\n".join(md_lines).strip(),
    }
