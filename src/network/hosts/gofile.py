"""gofile.io adapter: every call to api.gofile.io goes through api_call().

Gofile's API token is the only secret. These rules keep it from leaking and
keep BBDrop from hammering a host that has told it to stop:

- the token goes only in an Authorization header. It is never in a URL, a log
  line, an exception message, a cache key or raw_response; guards and caches
  are keyed by sha256(token);
- calls to api.gofile.io are made one at a time, at least 1 s apart, and each
  one checks the token's state just before it is sent;
- a refused token (401, or one of Gofile's token-refusal statuses) is remembered in
  memory only and is not sent again until the user saves it in the settings
  (on_credentials_saved);
- a rate-limit answer, or a 403 that is not Gofile's JSON (an edge block such
  as Cloudflare's), stops every request to Gofile, with any token, for 300 s;
- Gofile's errors are never retried, so the worker never repeats an upload
  that Gofile refused, or one that may already have created a folder.
"""

from __future__ import annotations

import copy
import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, Optional, Set, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit

from src.network.file_host_client import UploadRejectedError
from src.network.hosts.base import FileHostAdapter, NeedsPremium
from src.network.hosts.guard import RequestSpacer, key_digest
from src.utils.format_utils import format_host_storage_size

if TYPE_CHECKING:
    from src.network.file_host_client import FileHostClient
    from src.network.file_manager.client import FileInfo, FileManagerClient

HOST_ID = "gofile"
API = "https://api.gofile.io/"
UPLOAD_URL = "https://upload.gofile.io/uploadfile"

# User-facing strings
NO_TOKEN = "No Gofile token set — add it in Gofile's settings, or use Create account…"
TOKEN_REJECTED = "Gofile refused the token"
TOKEN_REJECTED_TEST = "Token refused — copy it again from gofile.io/myprofile"
RATE_LIMITED = "Gofile is limiting requests — BBDrop won't ask Gofile again before {hhmm}"
NOT_CHECKED = ("Token not checked — Gofile asked BBDrop to slow down "
               "(next check after {hhmm})")
NEEDS_PREMIUM = "Needs Gofile Premium"
LIMITS = ("Gofile refused the upload: the account is at its limit (free accounts hold "
          "10,000 items) — delete some on Gofile or go Premium")
NO_LINK = ("Gofile finished the upload but returned no usable link — check your Gofile "
           "files before uploading again")
REFUSED = "Gofile refused the request: {status}"
BAD_ID = "Not a Gofile folder id: {id}"
PARTIAL_FOLDER = "Gofile returned part of a folder's contents — not marking anything offline"
TOO_MANY_PAGES = "Gofile's file list is longer than BBDrop reads — not marking anything offline"
UNREADABLE_LISTING = "Gofile sent an unreadable file list — not marking anything offline"
DELETE_NOTE = "deleted (in Gofile's recycle bin if it's switched on)"
TEST_OK_FREE = "Token accepted — {tier} account, {used} in {items:,} of 10,000 items"
TEST_OK_PREMIUM = "Token accepted — {tier} account, {used} used"
UNREADABLE_ACCOUNT = "Gofile sent an unreadable account answer"
UNREADABLE_AFTER_UPLOAD = ("Gofile answered {http} after the upload — check your Gofile "
                           "files before uploading again")
# Sign-up
BAD_EMAIL = "That doesn't look like an email address"
SIGNUP_REFUSED = ("Gofile refused the sign-up ({status}). If this email already has a Gofile "
                  "account, open the sign-in link Gofile emails you, or paste your token from "
                  "gofile.io/myprofile")
CHECK_EMAIL = ("Gofile sent a sign-in link to {email}. Open that email, copy the link "
               "(right-click → Copy link) and paste it here.")
BAD_LINK = "That isn't a Gofile sign-in link or token — copy the whole link from Gofile's email"
LINK_REFUSED = "Gofile didn't accept the token in that link — request a new link and try again"

_MIN_GAP = 1.0            # seconds between api.gofile.io calls
COOLDOWN = 300            # no request to Gofile for this long after a rate limit
ACCOUNT_TTL = 60          # seconds an account answer is reused
_TIMEOUT = 30
INVENTORY_TTL = 600       # seconds a whole-account listing is reused
INVENTORY_MAX_PAGES = 200
LISTING_PAGE_SIZE = 1000  # the most items per page the file manager asks for
INVENTORY_DEPTH = 16      # the deepest nesting contents/<id> returns
_STATUS_MAX = 100         # longest Gofile status text shown

_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
_PAGE_RE = re.compile(r"https://gofile\.io/d/[A-Za-z0-9]+")
_EMAIL_RE = re.compile(r"\S+@\S+")
_SIGNUP_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_TOKEN_RE = re.compile(r"[A-Za-z0-9._-]{20,}")
# Query keys that most likely hold the token in a sign-in link, in order
_LINK_TOKEN_KEYS = ("token", "t", "accessToken", "access_token")
# Keys of Gofile's data that hold a secret or the account email
_SECRET_KEYS = frozenset({"token", "guestToken", "email"})
# Gofile statuses that mean the token itself was refused (exact, lower-case); a
# per-item status such as error-notAuthorizedForThisItem is not one of them
_TOKEN_REFUSED_STATUSES = frozenset({
    "error-token", "error-auth", "error-wrongtoken", "error-notauthenticated",
    "error-unauthorized"})
_TIER_NAMES = {"premium": "Premium", "standard": "Free", "free": "Free", "guest": "Guest"}

# ---------------------------------------------------------------- module state
# All guarded by _state_lock. clear_state() empties every piece (for tests).
_state_lock = threading.Lock()
# Held across each api.gofile.io request: one request at a time, spaced.
_spacer = RequestSpacer(_MIN_GAP, lambda: time)
_rejected: Set[str] = set()                         # digests Gofile refused
_at_limit: Set[str] = set()                         # digests whose account Gofile says is full
_cooldown_until = 0.0                               # time.time(); any token
_id_cache: Dict[str, Tuple[str, str]] = {}          # digest -> (account id, tier from getid)
_account_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}  # digest -> (time.time(), info)
# digest -> (time.time() of the listing, files by folder id). Filled by the inventory scan.
_inventory: Dict[str, Tuple[float, Dict[str, "FileInfo"]]] = {}
# digest -> {folder id -> FileInfo} for the folders this process's uploads made
_session_uploads: Dict[str, Dict[str, "FileInfo"]] = {}
# digest -> {folder id -> (name, parent id)} that the file manager's listings have
# shown, in the file manager's ids ("/" is the root). For the breadcrumb.
_known_folders: Dict[str, Dict[str, Tuple[str, Optional[str]]]] = {}
# digest -> ids forgotten (deleted) since that digest's current walk began. Only
# present while a walk runs; the walk drops them from its listing, which was
# fetched before the delete.
_walk_forgotten: Dict[str, Set[str]] = {}
# Held across a whole-account walk: one walk at a time, so a second scan finds the list
_inventory_lock = threading.Lock()


def clear_state() -> None:
    """Forget every refused token, the cool-down and every cache."""
    global _cooldown_until
    with _state_lock:
        _rejected.clear()
        _at_limit.clear()
        _cooldown_until = 0.0
        _id_cache.clear()
        _account_cache.clear()
        _inventory.clear()
        _session_uploads.clear()
        _known_folders.clear()
        _walk_forgotten.clear()
    _spacer.reset()


class GofileError(UploadRejectedError):
    """Gofile refused the request, or the answer can't be trusted. Never retried.

    ``status`` is Gofile's own status text (scrubbed, cut) when Gofile named
    one as the reason, else None."""

    status: Optional[str] = None


class GofileRateLimited(GofileError):
    """Gofile is (or would be) limiting requests. ``retry_at`` is the wall
    clock time the next attempt is allowed."""

    def __init__(self, message: str, retry_at: float):
        super().__init__(message)
        self.retry_at = retry_at


class GofileNotFound(GofileError):
    """Gofile has no such content."""


def _log(client: "FileHostClient", msg: str, level: str = "debug") -> None:
    callback = getattr(client, "_log_callback", None)
    if callback:
        callback(msg, level)


def _hhmm(when: float) -> str:
    return time.strftime("%H:%M", time.localtime(when))


def _token(client: "FileHostClient", token: Optional[str] = None) -> str:
    value = (token if token is not None else getattr(client, "auth_token", None) or "").strip()
    if not value:
        raise GofileError(NO_TOKEN)
    return value


def _scrub(text: Any, token: Optional[str] = None) -> str:
    """Text safe to show: the token and email-shaped strings replaced. Not cut."""
    value = str(text or "")
    if token:
        value = value.replace(token, "[token]")
    return _EMAIL_RE.sub("[email]", value)


def _safe(text: Any, token: Optional[str] = None) -> str:
    """Gofile's own text (a status), safe to show: scrubbed and cut to 100
    characters. Never use it on a message BBDrop wrote."""
    return _scrub(text, token)[:_STATUS_MAX]


def _rate_limited(until: float) -> GofileRateLimited:
    return GofileRateLimited(RATE_LIMITED.format(hhmm=_hhmm(until)), until)


def _refused(status: Any, token: Optional[str] = None, cls: type = GofileError) -> GofileError:
    """A GofileError for a status Gofile gave as its reason (kept in ``.status``)."""
    shown = _safe(status, token)
    error = cls(REFUSED.format(status=shown))
    error.status = shown
    return error


def _check_allowed(digest: Optional[str]) -> None:
    """Raise when no request may be made with this token (None: no token) right now."""
    with _state_lock:
        rejected = digest is not None and digest in _rejected
        until = _cooldown_until
    if rejected:
        raise GofileError(TOKEN_REJECTED)
    if time.time() < until:
        raise _rate_limited(until)


def _start_cooldown(client: "FileHostClient") -> GofileRateLimited:
    """Stop every request to Gofile for COOLDOWN seconds."""
    global _cooldown_until
    with _state_lock:
        _cooldown_until = max(_cooldown_until, time.time() + COOLDOWN)
        until = _cooldown_until
    _log(client, f"Gofile is rate limiting; no requests to Gofile for {COOLDOWN} s", "warning")
    return _rate_limited(until)


def _read_answer(client: "FileHostClient", what: str, digest: Optional[str],
                 token: Optional[str], http: int, body: bytes, *,
                 after_upload: bool = False,
                 meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Map Gofile's answer to its ``data`` or an error, recording refused
    tokens and cool-downs. ``after_upload``: the file has been sent, so an
    answer that can't be read is a GofileError (a retry could make a
    second folder). ``meta``, when given, receives the answer's ``metadata``
    (the paging figures of a listing)."""
    _log(client, f"Gofile {what}: HTTP {http}")
    try:
        parsed = json.loads(body.decode("utf-8")) if body else None
    except (ValueError, UnicodeDecodeError):
        parsed = None
    if not isinstance(parsed, dict):
        parsed = None
    status = parsed.get("status") if parsed else None
    status = status if isinstance(status, str) else ""
    s = status.lower()

    if http == 429 or "ratelimit" in s or (http == 403 and parsed is None):
        raise _start_cooldown(client)
    if s == "error-notpremium":
        raise NeedsPremium(NEEDS_PREMIUM)
    if http == 401 or s in _TOKEN_REFUSED_STATUSES:
        if digest is None:
            raise _refused(status or http, token)
        with _state_lock:
            _rejected.add(digest)
        _log(client, "Gofile refused the token; no more requests with it", "warning")
        raise GofileError(TOKEN_REJECTED)
    if s == "ok":
        if meta is not None and isinstance(parsed.get("metadata"), dict):
            meta.update(parsed["metadata"])
        data = parsed.get("data")
        return data if isinstance(data, dict) else {}
    if s == "error-limits":
        if digest is not None:
            with _state_lock:
                _at_limit.add(digest)
        raise GofileError(LIMITS)
    if s == "error-notfound":
        raise _refused(status, token, GofileNotFound)
    if s.startswith("error-"):
        raise _refused(status, token)
    if after_upload:
        raise GofileError(UNREADABLE_AFTER_UPLOAD.format(http=http))
    raise Exception(f"Gofile answered {http}")


def api_call(client: "FileHostClient", method: str, path: str, *,
             body: Optional[Dict[str, Any]] = None, query: Optional[Dict[str, Any]] = None,
             token: Optional[str] = None, auth: bool = True,
             meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Call api.gofile.io/<path> under every guard; returns the answer's ``data``.

    ``token`` overrides the client's. With ``auth=False`` no token is sent or
    needed (account creation). ``meta`` is a dict that receives the answer's
    ``metadata`` (paging figures) when it has one.

    Raises:
        GofileError: no token; token refused; Gofile refused the request.
        GofileRateLimited: inside a cool-down, or a rate-limit answer.
        NeedsPremium: the account's tier lacks the feature.
        Exception: an answer that isn't Gofile's JSON (retryable).
    """
    value = _token(client, token) if auth else None
    digest = key_digest(value) if value is not None else None
    _check_allowed(digest)

    url = API + path
    if query:
        url += "?" + urlencode(query)
    headers: Dict[str, str] = {}
    if value is not None:
        headers["Authorization"] = f"Bearer {value}"
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    # Held until the answer has been classified, so a request queued behind
    # this one sees a refusal or cool-down this answer starts.
    with _spacer.slot():
        # Again right before sending: another thread's answer may have refused
        # the token or started a cool-down while this one waited.
        _check_allowed(digest)
        http, _headers, answer = client.request(
            method, url, headers=headers, body=data,
            follow_redirects=False, reauth=False, timeout=_TIMEOUT)
        return _read_answer(client, path, digest, value, http, answer, meta=meta)


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _tier_name(tier: Any) -> str:
    text = tier.strip().lower() if isinstance(tier, str) else ""
    return _TIER_NAMES.get(text) or text.title() or "Unknown"


def account(client: "FileHostClient", token: Optional[str] = None) -> Dict[str, Any]:
    """The account behind the token: id, tier, root folder, storage used (bytes),
    item count and is_premium. Never holds the token or the email.

    The account id is looked up once per token per process; the account answer
    is reused for ACCOUNT_TTL seconds. Returns a copy.
    """
    value = _token(client, token)
    digest = key_digest(value)
    _check_allowed(digest)
    with _state_lock:
        cached = _account_cache.get(digest)
        known = _id_cache.get(digest)
    if cached and 0 <= time.time() - cached[0] < ACCOUNT_TTL:
        return copy.deepcopy(cached[1])

    if known is None:
        got = api_call(client, "GET", "accounts/getid", token=value)
        ident = got.get("id")
        # The id goes into a URL path below
        if not isinstance(ident, str) or not _UUID_RE.fullmatch(ident):
            raise GofileError(UNREADABLE_ACCOUNT)
        known = (ident, got.get("tier") if isinstance(got.get("tier"), str) else "")
        with _state_lock:
            _id_cache[digest] = known
    ident, getid_tier = known

    data = api_call(client, "GET", f"accounts/{ident}", token=value)
    root = data.get("rootFolder")
    stats = data.get("statsCurrent")
    if not isinstance(root, str) or not _UUID_RE.fullmatch(root) or not isinstance(stats, dict):
        raise GofileError(UNREADABLE_ACCOUNT)
    # The account answer's own tier follows an upgrade; the one getid gave
    # was read once per process.
    tier = data.get("tier") if isinstance(data.get("tier"), str) else getid_tier
    info: Dict[str, Any] = {
        "id": ident,
        "tier": _tier_name(tier),
        "root_folder": root,
        "storage_used": _as_int(stats.get("storage")),
        "items": _as_int(stats.get("fileCount")) + _as_int(stats.get("folderCount")),
        "is_premium": _tier_name(tier) == "Premium",
    }
    with _state_lock:
        _account_cache[digest] = (time.time(), copy.deepcopy(info))
    return info


def user_info(client: "FileHostClient") -> Dict[str, Any]:
    """The account in the shape the settings dialog and file manager show."""
    info = account(client)
    return {
        "storage_used": info["storage_used"],
        "is_premium": info["is_premium"],
        "tier": info["tier"],
        "items": info["items"],
        "raw_response": info,
    }


def require_premium(client: "FileHostClient") -> Dict[str, Any]:
    """The account, once it is a Premium one. Listing an account is Premium-only
    on Gofile, so a free account is stopped here with a plain message instead of
    Gofile's ``error-notPremium``. Makes a request (cached for ACCOUNT_TTL), so
    never call it on the GUI thread.

    Raises:
        NeedsPremium: the account is not Premium.
    """
    info = account(client)
    if not info["is_premium"]:
        raise NeedsPremium(NEEDS_PREMIUM)
    return info


def check_id(content_id: Any) -> str:
    """The id, when it is a UUID. Ids go into request paths and bodies, so
    anything else is refused before a request is made."""
    if not isinstance(content_id, str) or not _UUID_RE.fullmatch(content_id):
        raise GofileError(BAD_ID.format(id=_scrub(content_id)))
    return content_id


def node_info(node: Dict[str, Any], ident: Optional[str] = None,
              parent_id: Optional[str] = None) -> "FileInfo":
    """A FileInfo for a node of a ``contents`` answer (a folder or a file).

    Raises:
        GofileError: the node has no usable id.
    """
    from src.network.file_manager.client import FileInfo

    own = node.get("id") if isinstance(node.get("id"), str) else ident
    if not isinstance(own, str) or not own:
        raise GofileError(UNREADABLE_LISTING)
    created = None
    stamp = node.get("createTime")
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        try:
            created = datetime.fromtimestamp(stamp)
        except (OverflowError, OSError, ValueError):
            created = None
    is_folder = node.get("type") == "folder"
    mime = node.get("mimetype")
    return FileInfo(
        id=own, name=str(node.get("name") or ""), is_folder=is_folder,
        size=0 if is_folder else _as_int(node.get("size")), created=created,
        content_type=mime if isinstance(mime, str) and mime else None,
        parent_id=parent_id)


def _drop_tree(table: Dict[str, "FileInfo"], ids: Set[str]) -> None:
    """Remove ids, and everything inside a removed folder, from ``table``."""
    removed = set(ids)
    grew = True
    while grew:
        inside = {i for i, f in table.items()
                  if f.parent_id in removed and i not in removed}
        grew = bool(inside)
        removed |= inside
    for ident in removed:
        table.pop(ident, None)


def forget(client: "FileHostClient", ids: Iterable[str]) -> None:
    """Remove ids, and everything that was inside a removed folder, from the
    held inventory and this run's uploads, as Gofile removes them with the
    folder. Moves need nothing: a move keeps ids."""
    gone = set(ids)
    digest = key_digest(_token(client))
    with _state_lock:
        _at_limit.discard(digest)   # a delete frees room
        if digest in _walk_forgotten:
            _walk_forgotten[digest] |= gone
        held = _inventory.get(digest)
        for table in (_session_uploads.get(digest), held[1] if held else None):
            if not table:
                continue
            _drop_tree(table, gone)


def reparent(client: "FileHostClient", ids: Iterable[str], folder_id: str) -> None:
    """Note that these ids now sit in ``folder_id`` (a move keeps ids), so
    deleting their old folder later doesn't forget them."""
    digest = key_digest(_token(client))
    with _state_lock:
        held = _inventory.get(digest)
        for table in (_session_uploads.get(digest), held[1] if held else None):
            for ident in ids:
                if table and ident in table:
                    table[ident].parent_id = folder_id


def _walk(children: Dict[str, Any], parent_id: str, out: Dict[str, "FileInfo"]) -> None:
    """Add every node under ``children`` (at any depth) to ``out``.

    Raises:
        GofileError: a node can't be read, or a folder holds fewer children than
            it says it has (its list was cut short).
    """
    stack = [(children, parent_id)]
    while stack:
        level, parent = stack.pop()
        for key, node in level.items():
            if not isinstance(node, dict):
                raise GofileError(UNREADABLE_LISTING)
            info = node_info(node, key, parent)
            out[info.id] = info
            if not info.is_folder:
                continue
            below = node.get("children")
            if below is not None and not isinstance(below, dict):
                raise GofileError(UNREADABLE_LISTING)
            if "childrenCount" in node:
                count = node["childrenCount"]
                if (not isinstance(count, int) or isinstance(count, bool)
                        or count != len(below or {})):
                    raise GofileError(PARTIAL_FOLDER)
            if below:
                stack.append((below, info.id))


def account_inventory(client: "FileHostClient", root: str) -> Dict[str, "FileInfo"]:
    """Every folder and file under the account's root, by id, read page by page.

    Raises:
        GofileError: more than INVENTORY_MAX_PAGES pages, a folder cut short, or
            an answer that can't be read. Nothing partial is ever returned.
    """
    found: Dict[str, "FileInfo"] = {}
    for number in range(1, INVENTORY_MAX_PAGES + 1):
        meta: Dict[str, Any] = {}
        data = api_call(client, "GET", f"contents/{root}", meta=meta, query={
            "maxdepth": INVENTORY_DEPTH, "page": number, "pageSize": LISTING_PAGE_SIZE})
        children = data.get("children")
        more = meta.get("hasNextPage")
        # The root's own childrenCount is exempt from the count check (its children
        # are paged), but an empty root is only believed when it says so itself:
        # no list and childrenCount == 0. Any other missing list, or a missing
        # paging figure, would read as "nothing more", so it is refused.
        if children is None and data.get("childrenCount") == 0:
            children = {}
        if not isinstance(children, dict) or not isinstance(more, bool):
            raise GofileError(UNREADABLE_LISTING)
        _walk(children, root, found)
        if not more:
            return found
    raise GofileError(TOO_MANY_PAGES)


def token_from_link(text: str) -> Optional[str]:
    """The account token in what the user pasted: a bare token, or a Gofile
    sign-in link that carries one. None when it holds none, or the link is
    not on gofile.io (a link elsewhere must never be mined for a token)."""
    value = (text or "").strip()
    for left, right in (("<", ">"), ('"', '"'), ("'", "'")):
        if len(value) >= 2 and value[0] == left and value[-1] == right:
            value = value[1:-1].strip()
            break
    if not value:
        return None
    if "://" not in value:
        return value if _TOKEN_RE.fullmatch(value) else None

    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        query = parse_qsl(parts.query)
    except ValueError:
        return None
    if host != "gofile.io" and not host.endswith(".gofile.io"):
        return None

    candidates = []
    for key in _LINK_TOKEN_KEYS:
        candidates += [v for k, v in query if k == key]
    candidates += [v for k, v in query if k not in _LINK_TOKEN_KEYS]
    candidates += re.split(r"[&=/]", parts.fragment)
    candidates += sorted(parts.path.split("/"), key=len, reverse=True)
    for candidate in candidates:
        if _TOKEN_RE.fullmatch(candidate):
            return candidate
    return None


class GofileAdapter(FileHostAdapter):
    host_id = HOST_ID
    api_url = API
    panel_url = "https://gofile.io/myfiles"
    has_user_info = True
    can_delete = True
    can_sign_up = True
    sign_up_check_email = CHECK_EMAIL
    has_file_manager = True
    has_inventory_scan = True

    def file_url(self, file_id: str) -> str:
        # Gofile's API takes a UUID wherever it takes a code; the website is
        # assumed to as well (not verified). Only the file manager's "Open in
        # Browser" uses this.
        return f"https://gofile.io/d/{file_id}"

    def get_user_info(self, client: "FileHostClient") -> Dict[str, Any]:
        return user_info(client)

    def test_credentials(self, client: "FileHostClient") -> Dict[str, Any]:
        """One account check; never raises."""
        try:
            info = self.get_user_info(client)
        except GofileRateLimited as e:
            return {"success": True, "unverified": True,
                    "message": NOT_CHECKED.format(hhmm=_hhmm(e.retry_at))}
        except Exception as e:
            held = (getattr(client, "auth_token", None) or "").strip()
            message = TOKEN_REJECTED_TEST if str(e) == TOKEN_REJECTED else _scrub(e, held)
            return {"success": False, "message": message, "error": message}

        used = format_host_storage_size(HOST_ID, info["storage_used"])
        if info["is_premium"]:
            message = TEST_OK_PREMIUM.format(tier=info["tier"], used=used)
        else:
            message = TEST_OK_FREE.format(tier=info["tier"], used=used, items=info["items"])
        return {"success": True, "message": message, "user_info": info}

    def upload(self, client: "FileHostClient", file_path: Path) -> Dict[str, Any]:
        """Send the file to Gofile's upload address; Gofile makes a new public
        folder for it, and the folder's page is the link.

        Only a failure of the send itself can be retried by the worker. Once
        the file has gone, every failure is a GofileError, because a retry
        could make a second folder.
        """
        from src.network.file_manager.client import FileInfo

        token = _token(client)
        digest = key_digest(token)
        _check_allowed(digest)
        with _state_lock:
            full = digest in _at_limit
        if full:
            # Gofile already said this account is full: don't stream another archive.
            raise GofileError(LIMITS)
        response = client.send_file(
            UPLOAD_URL, file_path, file_field="file",
            headers=[f"Authorization: Bearer {token}"], follow_redirects=False)
        data = _read_answer(client, "upload", digest, token, response.status,
                            response.body or b"", after_upload=True)

        page = data.get("downloadPage")
        folder = data.get("parentFolder")
        if (not isinstance(page, str) or not _PAGE_RE.fullmatch(page)
                or not isinstance(folder, str) or not _UUID_RE.fullmatch(folder)):
            raise GofileError(NO_LINK)

        info = FileInfo(id=folder, name=str(data.get("name") or ""), is_folder=True)
        with _state_lock:
            _session_uploads.setdefault(digest, {})[folder] = info
            if digest in _inventory:
                _inventory[digest][1][folder] = info
        raw = {k: v for k, v in data.items() if k not in _SECRET_KEYS}
        return {"status": "success", "url": page, "upload_id": folder,
                "file_id": folder, "raw_response": raw}

    def delete(self, client: "FileHostClient", file_id: str) -> Dict[str, Any]:
        """Delete a folder (and what is in it). Only a UUID is sent: the id
        goes into Gofile's request, so anything else is refused here."""
        check_id(file_id)
        data = api_call(client, "DELETE", "contents", body={"contentsId": file_id})
        forget(client, [file_id])
        _log(client, f"{file_id} {DELETE_NOTE}", "info")
        return {"status": "success", "file_id": file_id, "message": DELETE_NOTE,
                "raw_response": data}

    def get_inventory(self, client: "FileHostClient") -> Tuple[Dict[str, "FileInfo"], float]:
        """Every folder and file on the account by id, and how old that list is
        (seconds). Premium only.

        Walks the whole account in a few paged requests instead of asking
        about each gallery's folder in turn: one request a second per gallery
        is the repeated-request pattern Gofile bans for. The list is kept for
        INVENTORY_TTL seconds. This run's uploads count as present even when
        the list lacks them. Folders nested deeper than INVENTORY_DEPTH levels
        are not seen.

        Raises:
            NeedsPremium: the account is a free one; no listing is requested.
            GofileError: the list is cut short or unreadable; nothing is kept.
            Exception: a request failed; nothing is kept.
        """
        info = require_premium(client)
        digest = key_digest(_token(client))
        # One walk at a time: a second scan waits here, then finds the list
        with _inventory_lock:
            now = time.time()
            with _state_lock:
                held = _inventory.get(digest)
                if held and 0 <= now - held[0] < INVENTORY_TTL:
                    merged = dict(_session_uploads.get(digest, {}))
                    merged.update(held[1])
                    age = now - held[0]
                else:
                    merged = None
            if merged is not None:
                _log(client, f"Reusing the file list from {int(age // 60)} min ago", "info")
                return merged, age

            with _state_lock:
                _walk_forgotten[digest] = set()
            try:
                listed = account_inventory(client, info["root_folder"])
            except BaseException:
                with _state_lock:
                    _walk_forgotten.pop(digest, None)
                raise
            with _state_lock:
                # Deleted while the walk ran: that page was read before the delete
                _drop_tree(listed, _walk_forgotten.pop(digest, set()))
                merged = dict(_session_uploads.get(digest, {}))
                merged.update(listed)
                _inventory[digest] = (now, dict(merged))
            return merged, 0.0

    def create_file_manager(self, client: "FileHostClient") -> Optional["FileManagerClient"]:
        """Makes no request: the dialog calls this on the GUI thread. The
        tier is checked by each listing, on the worker's thread."""
        # Imported here: the file manager imports this module.
        from src.network.file_manager.gofile_client import GofileFileManagerClient

        return GofileFileManagerClient(client)

    def start_sign_up(self, client: "FileHostClient", email: str) -> Optional[str]:
        """Ask Gofile to make an account for ``email``. Gofile emails a
        sign-in link that carries the token. If Gofile's answer already holds
        a token and Gofile accepts it, that token is returned; otherwise None
        (the user finishes from the email).

        Raises:
            ValueError: the address is malformed, or Gofile named a reason for
                refusing (the text is BBDrop's; Gofile's status is scrubbed).
            GofileError: Gofile is limiting requests, or the call failed.
        """
        email = (email or "").strip()
        if not _SIGNUP_EMAIL_RE.fullmatch(email):
            raise ValueError(BAD_EMAIL)
        try:
            data = api_call(client, "POST", "accounts", body={"email": email}, auth=False)
        except GofileRateLimited:
            raise
        except GofileError as e:
            if e.status:
                raise ValueError(SIGNUP_REFUSED.format(status=e.status)) from None
            raise

        token = data.get("token")
        if isinstance(token, str) and token.strip():
            token = token.strip()
            try:
                account(client, token=token)
            except Exception as e:
                # The account exists and the email is on its way: not a failure.
                _log(client, f"Gofile sign-up: token not usable yet ({_scrub(e, token)})",
                     "warning")
                return None
            return token
        return None

    def finish_sign_up(self, client: "FileHostClient", pasted: str) -> str:
        """The token in the pasted link or token, once Gofile accepts it.
        One account() call: getid, then accounts/<id>, on a token's first use;
        just accounts/<id> after that.

        Raises:
            ValueError: nothing token-like was pasted, or Gofile refused it.
            GofileError: Gofile is limiting requests, or the call failed.
        """
        token = token_from_link(pasted)
        if token is None:
            raise ValueError(BAD_LINK)
        try:
            account(client, token=token)
        except GofileError as e:
            if str(e) == TOKEN_REJECTED:
                raise ValueError(LINK_REFUSED) from None
            raise
        return token

    def on_credentials_saved(self) -> None:
        """The user saved the token, possibly the same one, on purpose: forget
        the refused tokens and full accounts, so the next request tries once more.
        One deliberate action, so never a loop of 401s."""
        with _state_lock:
            _rejected.clear()
            _at_limit.clear()
