"""gofile.io adapter: every call to api.gofile.io goes through api_call().

Gofile's API token is the only secret. These rules keep it from leaking and
keep BBDrop from hammering a host that has told it to stop:

- the token goes only in an Authorization header. It is never in a URL, a log
  line, an exception message, a cache key or raw_response; guards and caches
  are keyed by sha256(token);
- calls to api.gofile.io are made one at a time, at least 1 s apart, and each
  one checks the token's state just before it is sent;
- a refused token (401, or a status naming the token or auth) is remembered in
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
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional, Set, Tuple
from urllib.parse import urlencode

from src.network.file_host_client import UploadRejectedError
from src.network.hosts.base import FileHostAdapter, NeedsPremium
from src.network.hosts.guard import RequestSpacer, key_digest
from src.utils.format_utils import format_host_storage_size

if TYPE_CHECKING:
    from src.network.file_host_client import FileHostClient
    from src.network.file_manager.client import FileInfo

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
DELETE_NOTE = "deleted (in Gofile's recycle bin if it's switched on)"
TEST_OK_FREE = "Token accepted — {tier} account, {used} in {items:,} of 10,000 items"
TEST_OK_PREMIUM = "Token accepted — {tier} account, {used} used"
UNREADABLE_ACCOUNT = "Gofile sent an unreadable account answer"
UNREADABLE_AFTER_UPLOAD = ("Gofile answered {http} after the upload — check your Gofile "
                           "files before uploading again")

_MIN_GAP = 1.0            # seconds between api.gofile.io calls
COOLDOWN = 300            # no request to Gofile for this long after a rate limit
ACCOUNT_TTL = 60          # seconds an account answer is reused
_TIMEOUT = 30
_STATUS_MAX = 100         # longest Gofile status text shown

_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
_PAGE_RE = re.compile(r"https://gofile\.io/d/[A-Za-z0-9]+")
_EMAIL_RE = re.compile(r"\S+@\S+")
# Keys of Gofile's data that hold a secret or the account email
_SECRET_KEYS = frozenset({"token", "guestToken", "email"})
_TIER_NAMES = {"premium": "Premium", "standard": "Free", "free": "Free", "guest": "Guest"}

# ---------------------------------------------------------------- module state
# All guarded by _state_lock. clear_state() empties every piece (for tests).
_state_lock = threading.Lock()
# Held across each api.gofile.io request: one request at a time, spaced.
_spacer = RequestSpacer(_MIN_GAP, lambda: time)
_rejected: Set[str] = set()                         # digests Gofile refused
_cooldown_until = 0.0                               # time.time(); any token
_id_cache: Dict[str, Tuple[str, str]] = {}          # digest -> (account id, tier from getid)
_account_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}  # digest -> (time.time(), info)
# digest -> (time.time() of the listing, files by folder id). Filled by the inventory scan.
_inventory: Dict[str, Tuple[float, Dict[str, "FileInfo"]]] = {}
# digest -> {folder id -> FileInfo} for the folders this process's uploads made
_session_uploads: Dict[str, Dict[str, "FileInfo"]] = {}


def clear_state() -> None:
    """Forget every refused token, the cool-down and every cache."""
    global _cooldown_until
    with _state_lock:
        _rejected.clear()
        _cooldown_until = 0.0
        _id_cache.clear()
        _account_cache.clear()
        _inventory.clear()
        _session_uploads.clear()
    _spacer.reset()


class GofileError(UploadRejectedError):
    """Gofile refused the request, or the answer can't be trusted. Never retried."""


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
                 after_upload: bool = False) -> Dict[str, Any]:
    """Map Gofile's answer to its ``data`` or an error, recording refused
    tokens and cool-downs. ``after_upload``: the file has been sent, so an
    answer that can't be read is a GofileError (a retry could make a
    second folder)."""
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
    if http == 401 or "token" in s or "auth" in s:
        if digest is None:
            raise GofileError(REFUSED.format(status=_safe(status or http, token)))
        with _state_lock:
            _rejected.add(digest)
        _log(client, "Gofile refused the token; no more requests with it", "warning")
        raise GofileError(TOKEN_REJECTED)
    if s == "ok":
        data = parsed.get("data")
        return data if isinstance(data, dict) else {}
    if s == "error-limits":
        raise GofileError(LIMITS)
    if s == "error-notfound":
        raise GofileNotFound(REFUSED.format(status=_safe(status, token)))
    if s.startswith("error-"):
        raise GofileError(REFUSED.format(status=_safe(status, token)))
    if after_upload:
        raise GofileError(UNREADABLE_AFTER_UPLOAD.format(http=http))
    raise Exception(f"Gofile answered {http}")


def api_call(client: "FileHostClient", method: str, path: str, *,
             body: Optional[Dict[str, Any]] = None, query: Optional[Dict[str, Any]] = None,
             token: Optional[str] = None, auth: bool = True) -> Dict[str, Any]:
    """Call api.gofile.io/<path> under every guard; returns the answer's ``data``.

    ``token`` overrides the client's. With ``auth=False`` no token is sent or
    needed (account creation).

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
        return _read_answer(client, path, digest, value, http, answer)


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


class GofileAdapter(FileHostAdapter):
    host_id = HOST_ID
    api_url = API
    panel_url = "https://gofile.io/myfiles"
    has_user_info = True
    can_delete = True

    def file_url(self, file_id: str) -> str:
        # Gofile's API takes a UUID wherever it takes a code; the website is
        # assumed to as well (not verified). Only the file manager's "Open in
        # Browser" uses this.
        return f"https://gofile.io/d/{file_id}"

    def get_user_info(self, client: "FileHostClient") -> Dict[str, Any]:
        info = account(client)
        return {
            "storage_used": info["storage_used"],
            "is_premium": info["is_premium"],
            "tier": info["tier"],
            "items": info["items"],
            "raw_response": info,
        }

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
        if not isinstance(file_id, str) or not _UUID_RE.fullmatch(file_id):
            raise GofileError(BAD_ID.format(id=file_id))
        data = api_call(client, "DELETE", "contents", body={"contentsId": file_id})
        digest = key_digest(_token(client))
        with _state_lock:
            uploads = _session_uploads.get(digest)
            if uploads:
                uploads.pop(file_id, None)
            listing = _inventory.get(digest)
            if listing:
                listing[1].pop(file_id, None)
        _log(client, f"{file_id} {DELETE_NOTE}", "info")
        return {"status": "success", "file_id": file_id, "message": DELETE_NOTE,
                "raw_response": data}

    def on_credentials_saved(self) -> None:
        """The user saved the token, possibly the same one, on purpose: forget
        the refused tokens, so the next request tries once more. One deliberate
        action, so never a loop of 401s."""
        with _state_lock:
            _rejected.clear()
