"""1fichier.com adapter: every call to api.1fichier.com goes through api_call().

1fichier bans the IP and the account after repeated 401/403/404/410 answers,
allows 3 API requests a second, and allows user/info.cgi once a minute per IP
and once every 5 minutes per account. All of those guards live here, are
process-wide, and are keyed by sha256(API key) -- never the key itself:

- calls to api.1fichier.com are made one at a time, at least 1/3 s apart, and
  each one checks the key's state just before it is sent, so a request queued
  behind a 401/403 or a rate-limit answer is never sent;
- after a 401/403 that isn't a rate limit, the key is remembered as rejected
  (in memory and, as its digest, in the INI's rejected_key_digest, so a
  restart doesn't try it again) and no further request is made with it until
  the key changes or the user saves it again in the settings
  (on_credentials_saved);
- after a rate-limit answer, no request with that key for 300 s on
  user/info.cgi and 60 s on other paths;
- user/info.cgi answers are cached 300 s, one fetch at a time per key, and the
  time of the last call (and the digest of its key) is saved in the INI before
  it is sent, so a restart doesn't call again inside 5 minutes; a different
  key waits only the per-IP minute;
- a 404/410 is never retried: from the upload node or its report (end.pl) it
  ends the upload and stops every later upload, and on a path that carries no
  id (get_upload_server, user/info, file/ls) it stops that path; both are
  remembered per key until restart, so queued galleries don't each get one more.

The API key and the account email never reach a log line, an exception
message, the cache keys or raw_response.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional, Sequence, Set, Tuple

from src.core.file_host_config import get_file_host_setting, save_file_host_setting
from src.network.file_host_client import UploadRejectedError
from src.network.hosts.base import FileHostAdapter

if TYPE_CHECKING:
    from src.network.file_host_client import FileHostClient
    from src.network.file_manager.client import FileInfo, FileManagerClient

HOST_ID = "1fichier"

# User-facing strings
KEY_REJECTED = "1fichier rejected the API key"
KEY_REJECTED_TEST = "API key rejected — check it in 1fichier's Account Parameters"
NO_KEY = "No 1fichier API key set — add it in 1fichier's settings"
RATE_LIMITED_ACCOUNT = "1fichier limits account checks to one every 5 minutes — try again shortly"
RATE_LIMITED = "1fichier is limiting requests — try again shortly"
NOT_RECHECKED = "Key not re-checked — 1fichier allows one account check every 5 minutes (next at {hhmm})"
STOPPED_STATUS = "1fichier answered {status} — stopped so repeated errors don't lock the account"
DELETE_REFUSED = (
    "1fichier refused the delete. If \"Confirm Deletion of Multiple Files\" is on in your "
    "1fichier account settings, switch it off and try again. 1fichier said: {message}"
)
TRASH_NOTE = "moved to 1fichier's Trash (restorable on 1fichier's site for 30 days)"
NO_LINK = ("1fichier finished the upload but returned no link — check your 1fichier files "
           "before uploading again")
BAD_NODE = "1fichier gave an upload server outside 1fichier.com ({site}) — not uploading"
SCAN_WAIT = "1fichier allows one full listing per hour — next scan possible at {hhmm}"
PARTIAL_LISTING = "1fichier returned {n} of {m} files — not marking anything offline"
ACCOUNT_REFUSED = "1fichier refused the account check: {message}"
NO_REASON = "no reason given"
TEST_OK = "API key accepted — {tier} account"
TEST_OK_CACHED = " (checked {n} min ago)"
FOLDER_WAIT = "1fichier allows one listing per folder every 30 seconds — try again shortly"
BAD_FILE_ID = "Not a 1fichier file id: {file_id}"

API = "https://api.1fichier.com/v1/"
_MIN_GAP = 1 / 3          # seconds between api.1fichier.com calls (3 per second)
ACCOUNT_TTL = 300         # user/info.cgi: once per 5 minutes per account
ACCOUNT_IP_TTL = 60       # user/info.cgi: once a minute per IP (any key)
INVENTORY_TTL = 3600      # file/ls.cgi {"folder_id": -1}: once per hour per account
COOLDOWN_ACCOUNT = 300    # after a rate-limit answer on user/info.cgi
COOLDOWN_OTHER = 60       # after a rate-limit answer on any other path
FOLDER_TTL = 30            # folder/ls.cgi: once per 30 s per folder
_TIMEOUT = 30

TIERS = {
    0: "Free",
    1: "Premium",
    2: "Access",
    3: "Premium GOLD",
    4: "Premium Light 500G",
    5: "Premium Light 1000G",
}

_RATE_LIMIT_RE = re.compile(r"flood|too many|rate limit", re.IGNORECASE)
_LINK_ID_RE = re.compile(r"[a-z0-9]{5,20}")
_NODE_RE = re.compile(r"[a-z0-9-]+\.1fichier\.com")
_UPLOAD_ID_RE = re.compile(r"[A-Za-z0-9]{1,64}")
_TAG_RE = re.compile(r"<[^>]*>")
_SITE_MAX = 100
_END_READS = 5            # end.pl reads before giving up
_END_GAP = 2              # seconds between end.pl reads
_EMAIL_RE = re.compile(r"\S+@\S+")
_SCRUB_MAX = 200

# ---------------------------------------------------------------- module state
# All guarded by _state_lock, except _last_call (guarded by _gap_lock).
_state_lock = threading.Lock()
# Held across each api.1fichier.com request: one request at a time, spaced.
_gap_lock = threading.Lock()
_last_call = 0.0                                    # time.monotonic() of the last send
_rejected: Set[str] = set()                         # digests 1fichier answered 401/403 for
_cooldown_until: Dict[Tuple[str, str], float] = {}  # (digest, "account"|"other") -> time.time()
_account_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}  # digest -> (time.time(), info)
_account_locks: Dict[str, threading.Lock] = {}      # digest -> one user/info fetch at a time
_listing_locks: Dict[str, threading.Lock] = {}      # digest -> one full listing at a time
# digest -> (time.time() of the listing, files by id). Filled by the inventory scan.
_inventory: Dict[str, Tuple[float, Dict[str, "FileInfo"]]] = {}
# digest -> files uploaded by this process, by id
_session_uploads: Dict[str, Dict[str, "FileInfo"]] = {}
# (digest, folder id) -> (time.time() of the attempt, the folder/ls.cgi answer,
# or None when that attempt failed). Edited in place by the file manager's own
# actions, so a rename or move shows without another listing.
_folder_cache: Dict[Tuple[str, int], Tuple[float, Optional[Dict[str, Any]]]] = {}
# digest -> {folder id -> (name, parent id)}, in the file manager's ids ("/" is the root)
_known_folders: Dict[str, Dict[str, Tuple[str, Optional[str]]]] = {}
_folder_locks: Dict[str, threading.Lock] = {}       # digest -> one folder listing at a time
# (digest, "file"|"folder", id) -> the message of the 404/410 answer that made it gone
_gone: Dict[Tuple[str, str, str], str] = {}
# (digest, path) -> the message of the 404/410 answer an id-less path gave. Such a
# path has nothing in it that can be gone but the endpoint itself, so it is not
# asked again until the app restarts. _UPLOAD_PATH stands for the upload node
# and its report (end.pl): a 404/410 from either stops every later upload.
_gone_paths: Dict[Tuple[str, str], str] = {}
# The paths that carry no file or folder id
_ID_LESS_PATHS = frozenset({"upload/get_upload_server.cgi", "user/info.cgi", "file/ls.cgi"})
_UPLOAD_PATH = "upload"


class OneFichierError(UploadRejectedError):
    """1fichier refused the request. Never retried: a repeat is what gets the
    account locked."""


class ListingNotAllowedYet(Exception):
    """The full listing was made less than an hour ago (possibly before a
    restart) and its result isn't held in memory. ``next_allowed`` is the wall
    clock time the next listing may be requested."""

    def __init__(self, next_allowed: float):
        super().__init__(SCAN_WAIT.format(
            hhmm=time.strftime("%H:%M", time.localtime(next_allowed))))
        self.next_allowed = next_allowed


class OneFichierRateLimited(OneFichierError):
    """1fichier is (or would be) limiting requests. ``retry_at`` is the wall
    clock time the next attempt is allowed."""

    def __init__(self, message: str, retry_at: Optional[float] = None):
        super().__init__(message)
        self.retry_at = retry_at


class OneFichierGone(OneFichierError):
    """1fichier answered 404 or 410 for a request. The id it was about is
    remembered as gone (see mark_gone) and nothing more is sent for it."""


def key_digest(key: str) -> str:
    """The name the guards and the cache use for an API key."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _key(client: "FileHostClient") -> str:
    key = (getattr(client, "auth_token", None) or "").strip()
    if not key:
        raise OneFichierError(NO_KEY)
    return key


def _scrub(text: str) -> str:
    """1fichier's own text, safe to show: email-shaped strings replaced by
    [email], cut to 200 characters."""
    return _EMAIL_RE.sub("[email]", text or "")[:_SCRUB_MAX]


def _reason(text: Any) -> str:
    """1fichier's reason made safe to show (see _scrub), or NO_REASON when it
    gave none, so a message never ends in a bare colon."""
    return _scrub(str(text or "")).strip() or NO_REASON


def _saved_rejection() -> str:
    return get_file_host_setting(HOST_ID, "rejected_key_digest") or ""


def _record_rejection(client: "FileHostClient", digest: str) -> None:
    """Remember a rejected key in memory and in the INI (for restarts)."""
    with _state_lock:
        _rejected.add(digest)
    try:
        save_file_host_setting(HOST_ID, "rejected_key_digest", digest)
    except Exception as e:  # the in-memory record still stops further requests
        _log(client, f"Could not save 1fichier's key rejection: {type(e).__name__}", "warning")


def _check_allowed(digest: str, account: bool, path: Optional[str] = None) -> None:
    """Raise when no request may be made with this key (to ``path``) right now."""
    bucket = "account" if account else "other"
    with _state_lock:
        rejected = digest in _rejected
    if not rejected and _saved_rejection() == digest:
        # Rejected before a restart
        with _state_lock:
            _rejected.add(digest)
        rejected = True
    if rejected:
        raise OneFichierError(KEY_REJECTED)
    with _state_lock:
        gone = _gone_paths.get((digest, path)) if path else None
        until = _cooldown_until.get((digest, bucket), 0.0)
    if gone is not None:
        raise OneFichierGone(gone)
    if time.time() < until:
        raise OneFichierRateLimited(RATE_LIMITED_ACCOUNT if account else RATE_LIMITED, until)


def _json_message(body: bytes) -> Tuple[Optional[Any], str]:
    """The parsed answer (None when not JSON) and its "message" text."""
    try:
        parsed = json.loads(body.decode("utf-8")) if body else None
    except (ValueError, UnicodeDecodeError):
        return None, ""
    message = parsed.get("message") if isinstance(parsed, dict) else None
    return parsed, message if isinstance(message, str) else ""


def _log(client: "FileHostClient", msg: str, level: str = "debug") -> None:
    callback = getattr(client, "_log_callback", None)
    if callback:
        callback(msg, level)


def api_call(client: "FileHostClient", path: str, payload: Dict[str, Any], *,
             account: bool = False) -> Dict[str, Any]:
    """POST a JSON payload to api.1fichier.com/v1/<path> under every guard.

    ``account`` marks user/info.cgi, which has its own cool-down.

    Raises:
        OneFichierError: no key; key rejected (401/403); 404/410 (on an
            id-less path, remembered until restart).
        OneFichierRateLimited: inside a cool-down, or a rate-limit answer.
        Exception: any other status or an unreadable answer (retryable).
    """
    global _last_call
    key = _key(client)
    digest = key_digest(key)
    _check_allowed(digest, account, path)

    body = json.dumps(payload).encode("utf-8")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    # Held until the answer has been classified, so a request queued behind
    # this one sees a rejection or cool-down this answer starts.
    with _gap_lock:
        wait = _last_call + _MIN_GAP - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        # Checked again right before sending: another thread's answer may
        # have rejected the key or started a cool-down while this one waited.
        _check_allowed(digest, account, path)
        _last_call = time.monotonic()
        status, _headers, answer = client.request(
            "POST", API + path, headers=headers, body=body,
            follow_redirects=False, reauth=False, timeout=_TIMEOUT,
        )
        return _read_answer(client, path, digest, account, status, answer)


def _stop_path(client: "FileHostClient", digest: str, path: str, status: int, what: str) -> str:
    """Remember a 404/410 on ``path`` for this key until restart; returns the
    message later calls fail with (see _check_allowed)."""
    message = STOPPED_STATUS.format(status=status)
    with _state_lock:
        _gone_paths[(digest, path)] = message
    _log(client, f"{what} answered {status}; not asked again until restart", "warning")
    return message


def _read_answer(client: "FileHostClient", path: str, digest: str, account: bool,
                 status: int, answer: bytes) -> Dict[str, Any]:
    """Map 1fichier's answer to a result or an error, recording rejections
    and cool-downs."""
    _log(client, f"1fichier {path}: HTTP {status}")
    parsed, message = _json_message(answer)

    if status == 429 or (message and _RATE_LIMIT_RE.search(message)):
        seconds = COOLDOWN_ACCOUNT if account else COOLDOWN_OTHER
        until = time.time() + seconds
        with _state_lock:
            bucket = (digest, "account" if account else "other")
            _cooldown_until[bucket] = max(_cooldown_until.get(bucket, 0.0), until)
        _log(client, f"1fichier is rate limiting; no requests on this path for {seconds} s",
             "warning")
        raise OneFichierRateLimited(RATE_LIMITED_ACCOUNT if account else RATE_LIMITED, until)
    if status in (401, 403):
        _record_rejection(client, digest)
        _log(client, "1fichier rejected the API key; no more requests with it", "warning")
        raise OneFichierError(KEY_REJECTED)
    if status in (404, 410):
        if path in _ID_LESS_PATHS:
            # The endpoint itself is gone: asking again, once per queued
            # gallery, is the repeated-404 pattern 1fichier bans for.
            raise OneFichierGone(_stop_path(client, digest, path, status, f"1fichier {path}"))
        raise OneFichierGone(STOPPED_STATUS.format(status=status))
    if status != 200:
        raise Exception(f"1fichier API answered {status}")
    if not isinstance(parsed, dict):
        raise Exception("1fichier sent an unreadable answer")
    return parsed


def _as_int(value: Any, default: Optional[int] = 0) -> Optional[int]:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _account_lock(digest: str) -> threading.Lock:
    with _state_lock:
        lock = _account_locks.get(digest)
        if lock is None:
            lock = _account_locks[digest] = threading.Lock()
        return lock


def _map_account(answer: Dict[str, Any]) -> Dict[str, Any]:
    used = _as_int(answer.get("hot_storage")) + _as_int(answer.get("cold_storage"))
    offer = _as_int(answer.get("offer"))
    info: Dict[str, Any] = {
        "storage_used": used,
        "is_premium": offer != 0,
        "tier": TIERS.get(offer, f"offer {offer}"),
        "raw_response": {k: v for k, v in answer.items() if k != "email"},
    }
    available = _as_int(answer.get("available_storage"), None)
    if available is not None and available > 0:
        info["storage_left"] = available
        info["storage_total"] = used + available
    return info


def _last_account_check(now: float) -> int:
    saved = _as_int(get_file_host_setting(HOST_ID, "last_account_check", "int"))
    if saved > now:      # a clock that went backwards: treat as never
        return 0
    return saved


def _account_check_gap(digest: str) -> int:
    """How long this key waits after the last account check: 5 minutes when
    that check was made with this key (1fichier's per-account limit), one
    minute when it was another key (its per-IP limit). A check saved without
    a key digest (by an older version) counts as this key's."""
    saved = get_file_host_setting(HOST_ID, "last_account_check_key") or ""
    return ACCOUNT_TTL if saved in ("", digest) else ACCOUNT_IP_TTL


def _account_info(client: "FileHostClient") -> Tuple[Dict[str, Any], Optional[float]]:
    """Account info and, when it came from the cache, the time it was fetched."""
    digest = key_digest(_key(client))
    with _account_lock(digest):
        _check_allowed(digest, account=True, path="user/info.cgi")
        now = time.time()
        with _state_lock:
            cached = _account_cache.get(digest)
        if cached and 0 <= now - cached[0] < ACCOUNT_TTL:
            return copy.deepcopy(cached[1]), cached[0]

        last = _last_account_check(now)
        if last:
            gap = _account_check_gap(digest)
            if now - last < gap:
                raise OneFichierRateLimited(RATE_LIMITED_ACCOUNT, last + gap)

        # Saved before the request, so a crash or restart mid-call still counts it.
        save_file_host_setting(HOST_ID, "last_account_check_key", digest)
        save_file_host_setting(HOST_ID, "last_account_check", int(now))
        answer = api_call(client, "user/info.cgi", {}, account=True)
        if str(answer.get("status", "")).upper() == "KO":
            raise OneFichierError(ACCOUNT_REFUSED.format(message=_reason(answer.get("message"))))
        info = _map_account(answer)
        with _state_lock:
            _account_cache[digest] = (now, copy.deepcopy(info))
        return info, None


def link_id(url: Any) -> Optional[str]:
    """The file id in a 1fichier link on any of its domains (the part after
    ``?``, up to the first ``&``), or None when it isn't a valid id."""
    if not isinstance(url, str) or "?" not in url:
        return None
    candidate = url.split("?", 1)[1].split("&", 1)[0]
    return candidate if _LINK_ID_RE.fullmatch(candidate) else None


def check_file_id(file_id: Any) -> str:
    """The file id, or OneFichierError when it isn't a valid link id: a
    malformed id is refused here instead of being sent to 1fichier."""
    if not isinstance(file_id, str) or not _LINK_ID_RE.fullmatch(file_id):
        raise OneFichierError(BAD_FILE_ID.format(file_id=_scrub(str(file_id))))
    return file_id


def link_ids(urls: Any, field: Optional[str] = "url") -> Set[str]:
    """The file ids a list of links names, on any link domain. An entry is a
    link or a dict holding one under ``field`` (with ``field=None`` dict entries
    are skipped). The one "which files did 1fichier act on" match."""
    found = {link_id(u if not isinstance(u, dict) else (u.get(field) if field else None))
             for u in (urls if isinstance(urls, list) else [])}
    found.discard(None)
    return found


def listed_file_id(item: Any) -> Optional[str]:
    """The file id of a folder listing's ``items`` entry."""
    return link_id(item.get("url")) if isinstance(item, dict) else None


def listed_folder_id(sub: Any) -> Optional[int]:
    """The folder number of a folder listing's ``sub_folders`` entry."""
    return _as_int(sub.get("id"), None) if isinstance(sub, dict) else None


def drop_file(listings: Dict[int, Dict[str, Any]], file_id: str) -> None:
    """Remove a file from every cached listing."""
    for answer in listings.values():
        if isinstance(answer.get("items"), list):
            answer["items"] = [i for i in answer["items"] if listed_file_id(i) != file_id]


def drop_folder(listings: Dict[int, Dict[str, Any]], number: int) -> None:
    """Remove a folder from every cached listing."""
    for answer in listings.values():
        if isinstance(answer.get("sub_folders"), list):
            answer["sub_folders"] = [s for s in answer["sub_folders"] if listed_folder_id(s) != number]


def gone_message(client: "FileHostClient", kind: str, ident: str) -> Optional[str]:
    """1fichier's earlier 404/410 text for this file or folder id, or None."""
    with _state_lock:
        return _gone.get((key_digest(_key(client)), kind, ident))


def mark_gone(client: "FileHostClient", kind: str, ids: Sequence[str], message: str) -> None:
    """Remember ids ("file" or "folder") that 1fichier answered 404/410 for:
    nothing more is sent for them, and they leave the cached listings and the
    known folders."""
    digest = key_digest(_key(client))
    with _state_lock:
        listings = {number: entry[1] for (d, number), entry in _folder_cache.items()
                    if d == digest and entry[1] is not None}
        known = _known_folders.setdefault(digest, {})
        for ident in ids:
            _gone[(digest, kind, ident)] = message
            if kind == "folder":
                drop_folder(listings, int(ident))
                known.pop(ident, None)
            else:
                drop_file(listings, ident)


def _last_sunday(year: int, month: int) -> date:
    """The last Sunday of a 31-day month (March or October)."""
    last = date(year, month, 31)
    return last - timedelta(days=(last.weekday() + 1) % 7)


def paris_to_utc(text: Optional[str]) -> Optional[datetime]:
    """1fichier's dates ("YYYY-MM-DD HH:MM:SS", French time) as an aware UTC
    datetime, or None when missing or unreadable.

    French time is CEST (UTC+2) from 01:00 UTC on the last Sunday of March to
    01:00 UTC on the last Sunday of October, and CET (UTC+1) otherwise. The
    October hour that happens twice reads as CEST (the first one). Done here
    because the venv has no time zone database.
    """
    if not isinstance(text, str):
        return None
    try:
        wall = datetime.strptime(text.strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    start = datetime(wall.year, 3, _last_sunday(wall.year, 3).day, 1)
    end = datetime(wall.year, 10, _last_sunday(wall.year, 10).day, 1)
    try:
        as_cest = wall - timedelta(hours=2)
        utc = as_cest if start <= as_cest < end else wall - timedelta(hours=1)
    except OverflowError:   # e.g. 0001-01-01 00:30:00: the UTC time falls before year 1
        return None
    return utc.replace(tzinfo=timezone.utc)


def paris_time(text: Optional[str]) -> Optional[datetime]:
    """The same moment as ``paris_to_utc``, as a naive datetime in this
    machine's local time (what FileInfo.created holds for 1fichier)."""
    utc = paris_to_utc(text)
    if utc is None:
        return None
    try:
        return utc.astimezone().replace(tzinfo=None)
    except (OSError, OverflowError, ValueError):
        return None


def _listing_lock(digest: str) -> threading.Lock:
    with _state_lock:
        lock = _listing_locks.get(digest)
        if lock is None:
            lock = _listing_locks[digest] = threading.Lock()
        return lock


def _last_full_listing(now: float) -> int:
    saved = _as_int(get_file_host_setting(HOST_ID, "last_full_listing", "int"))
    if saved > now:      # a clock that went backwards: treat as never
        return 0
    return saved


def _file_info_from_item(item: Any) -> Optional[Tuple[str, "FileInfo"]]:
    from src.network.file_manager.client import FileInfo

    if not isinstance(item, dict):
        return None
    fid = link_id(item.get("url"))
    if fid is None:
        return None
    return fid, FileInfo(id=fid, name=str(item.get("filename") or ""), is_folder=False,
                         size=_as_int(item.get("size")), created=paris_time(item.get("date")))


def remove_files(client: "FileHostClient",
                 file_ids: Sequence[str]) -> Tuple[Set[str], Dict[str, Any]]:
    """Ask 1fichier to remove files (it moves them to its Trash).

    1fichier may answer status "KO" and still have removed files, so what was
    removed is read from the answer's ``urls`` (matched by id, on any link
    domain), not from ``status``. With a single id, ``removed >= 1`` is enough.
    Returns (ids removed, the answer). Removed ids leave the in-process
    inventory and the session's uploads. No ids, no request; a malformed id
    raises OneFichierError before anything is sent.
    """
    ids = [check_file_id(fid) for fid in file_ids]
    if not ids:
        return set(), {}
    answer = api_call(client, "file/rm.cgi",
                      {"files": [{"url": f"https://1fichier.com/?{fid}"} for fid in ids]})
    listed = link_ids(answer.get("urls"), None)   # plain links only
    removed = {fid for fid in ids if fid in listed}
    if len(ids) == 1 and _as_int(answer.get("removed")) >= 1:
        removed.add(ids[0])
    if removed:
        digest = key_digest(_key(client))
        with _state_lock:
            listing = _inventory.get(digest)
            uploads = _session_uploads.get(digest)
            for fid in removed:
                if listing:
                    listing[1].pop(fid, None)
                if uploads:
                    uploads.pop(fid, None)
    return removed, answer


def _folder_lock(digest: str) -> threading.Lock:
    with _state_lock:
        lock = _folder_locks.get(digest)
        if lock is None:
            lock = _folder_locks[digest] = threading.Lock()
        return lock


def _client_folder_id(number: int) -> str:
    """The file manager's id for a folder number ("/" is the root)."""
    return "/" if number == 0 else str(number)


def _remember_folders(digest: str, number: int, answer: Dict[str, Any]) -> None:
    """Note the names and parents a listing shows, for the breadcrumb."""
    here = _client_folder_id(number)
    with _state_lock:
        known = _known_folders.setdefault(digest, {})
        name = answer.get("name")
        if number != 0 and isinstance(name, str):
            known[here] = (name, known.get(here, (name, None))[1])
        for sub in answer.get("sub_folders") or []:
            sub_id = _as_int(sub.get("id"), None) if isinstance(sub, dict) else None
            if sub_id is not None:
                known[str(sub_id)] = (str(sub.get("name") or ""), here)


def folder_listing(client: "FileHostClient", folder_id: int) -> Dict[str, Any]:
    """One folder's folder/ls.cgi answer (sub-folders and files), 0 for the root.

    1fichier allows one listing of a folder every 30 seconds, so an answer
    younger than that is returned without a request, whoever asks. A listing
    that failed counts too: asking again inside 30 s raises without a request.
    A listing refused here before sending (rejected key, cool-down) does not
    count. Returns a copy; the file manager edits the cached one in place.
    """
    digest = key_digest(_key(client))
    key = (digest, folder_id)
    gone = gone_message(client, "folder", str(folder_id))
    if gone is not None:
        raise OneFichierGone(gone)
    with _folder_lock(digest):
        now = time.time()
        with _state_lock:
            entry = _folder_cache.get(key)
            if entry and 0 <= now - entry[0] < FOLDER_TTL:
                if entry[1] is None:
                    raise OneFichierError(FOLDER_WAIT)
                return copy.deepcopy(entry[1])
        _check_allowed(digest, account=False)
        try:
            answer = api_call(client, "folder/ls.cgi", {"folder_id": folder_id, "files": 1})
            if str(answer.get("status", "")).upper() == "KO":
                raise OneFichierError(
                    "1fichier refused the folder listing: " + _scrub(str(answer.get("message") or "")))
            if "folder_id" not in answer and not any(
                    isinstance(answer.get(k), list) for k in ("sub_folders", "items")):
                # Never read a bad answer as "an empty folder".
                raise OneFichierError("1fichier sent an unreadable folder list")
        except Exception as e:
            with _state_lock:
                _folder_cache[key] = (time.time(), None)
            if isinstance(e, OneFichierGone):
                mark_gone(client, "folder", [str(folder_id)], str(e))
            raise
        with _state_lock:
            _folder_cache[key] = (time.time(), answer)
        _remember_folders(digest, folder_id, answer)
        with _state_lock:
            return copy.deepcopy(answer)


@contextmanager
def cache_edit(client: "FileHostClient"):
    """Edit the cached folder listings in place, under the state lock.

    Yields ({folder number: listing answer}, {folder id: (name, parent id)})
    for this key. Edits keep each listing's fetch time, so a rename, move or
    delete shows in the next listing without asking 1fichier again. Nothing
    inside the block may take the state lock.
    """
    digest = key_digest(_key(client))
    with _state_lock:
        listings = {number: entry[1] for (d, number), entry in _folder_cache.items()
                    if d == digest and entry[1] is not None}
        yield listings, _known_folders.setdefault(digest, {})


def _page_text(body: bytes, key: str) -> str:
    """An upload node's HTML page as one safe line of text."""
    text = _TAG_RE.sub(" ", body.decode("utf-8", errors="replace"))
    text = " ".join(text.split()).replace(key, "[key]")
    return _scrub(text)


def _read_end_page(client: "FileHostClient", node: str, upload_id: str,
                   tries: int, digest: str) -> Optional[Dict[str, Any]]:
    """Read the upload report (end.pl) up to ``tries`` times, 2 s apart, until
    its first link has a valid id. Returns that report, or None.

    A failed read counts as an empty one: the file is already on its way to
    1fichier, so nothing here may raise something the worker would retry (which
    would send the file again). A 404/410 ends the reading at once and stops
    every later upload with this key until restart.
    """
    for attempt in range(tries):
        if attempt:
            time.sleep(_END_GAP)
        try:
            status, _headers, body = client.request(
                "GET", f"https://{node}/end.pl?xid={upload_id}", headers={"JSON": "1"},
                follow_redirects=False, reauth=False, timeout=_TIMEOUT)
            if status in (404, 410):
                # Asking again, here or for the next gallery, would repeat the
                # error 1fichier bans for
                _stop_path(client, digest, _UPLOAD_PATH, status, "1fichier upload report")
                return None
            data = json.loads(body.decode("utf-8")) if status == 200 and body else None
            links = data.get("links") if isinstance(data, dict) else None
            first = links[0] if isinstance(links, list) and links else None
            if isinstance(first, dict) and link_id(first.get("download")):
                return data
        except Exception as e:
            _log(client, f"1fichier upload report not readable: {type(e).__name__}", "debug")
    return None


class OneFichierAdapter(FileHostAdapter):
    host_id = HOST_ID
    api_url = "https://api.1fichier.com/"
    panel_url = "https://1fichier.com/console/index.pl"
    has_user_info = True
    can_delete = True
    has_file_manager = True
    has_inventory_scan = True

    def file_url(self, file_id: str) -> str:
        return f"https://1fichier.com/?{file_id}"

    def get_user_info(self, client: "FileHostClient") -> Dict[str, Any]:
        info, _cached_at = _account_info(client)
        return info

    def test_credentials(self, client: "FileHostClient") -> Dict[str, Any]:
        """One account check, never retried."""
        try:
            info, cached_at = _account_info(client)
        except OneFichierRateLimited as e:
            retry_at = e.retry_at if e.retry_at is not None else time.time() + ACCOUNT_TTL
            hhmm = time.strftime("%H:%M", time.localtime(retry_at))
            return {"success": True, "message": NOT_RECHECKED.format(hhmm=hhmm), "unverified": True}
        except Exception as e:
            message = KEY_REJECTED_TEST if str(e) == KEY_REJECTED else str(e)
            return {"success": False, "message": message, "error": message}

        message = TEST_OK.format(tier=info["tier"])
        if cached_at is not None:
            message += TEST_OK_CACHED.format(n=int((time.time() - cached_at) // 60))
        return {"success": True, "message": message, "user_info": info}

    def upload(self, client: "FileHostClient", file_path: Path) -> Dict[str, Any]:
        """Ask for an upload node, send the file to it, read the link.

        Only a failure before the file is sent (or by the send itself) can be
        retried by the worker. Once the node has taken the file, every failure
        is a OneFichierError, because a retry would send the file again.
        """
        from src.network.file_manager.client import FileInfo

        key = _key(client)
        digest = key_digest(key)

        # 1. the upload node. Nothing is asked once a node or its report has
        # answered 404/410 for this key (until restart).
        _check_allowed(digest, account=False, path=_UPLOAD_PATH)
        answer = api_call(client, "upload/get_upload_server.cgi", {})
        if str(answer.get("status", "")).upper() == "KO":
            raise OneFichierError("1fichier refused the upload: " + _reason(answer.get("message")))
        site = answer.get("url")
        node = site.lower() if isinstance(site, str) else ""
        upload_id = answer.get("id")
        if not _NODE_RE.fullmatch(node) or not (
                isinstance(upload_id, str) and _UPLOAD_ID_RE.fullmatch(upload_id)):
            raise OneFichierError(
                BAD_NODE.format(site=str(site if site is not None else "")[:_SITE_MAX]))

        # 2. the file. The key goes only to the node checked above, and not
        # at all if it was rejected while this call waited.
        _check_allowed(digest, account=False)
        response = client.send_file(
            f"https://{node}/upload.cgi?id={upload_id}", file_path,
            file_field="file[]", headers=[f"Authorization: Bearer {key}"],
            follow_redirects=False, http11=True)
        status = response.status
        if status in (401, 403):
            _record_rejection(client, digest)
            _log(client, "1fichier rejected the API key; no more requests with it", "warning")
            raise OneFichierError(KEY_REJECTED)
        if status in (404, 410):
            # Not retried, and no later upload is sent: 1fichier bans for
            # repeated 404/410, from the node too
            raise OneFichierGone(_stop_path(client, digest, _UPLOAD_PATH, status,
                                            "1fichier upload server"))
        if status not in (200, 302):
            raise Exception(f"1fichier upload answered {status}")

        # 3. the link. A 302 sends us to end.pl; a 200 is a page that normally
        # says why the upload was refused, so end.pl is tried once.
        data = _read_end_page(client, node, upload_id, _END_READS if status == 302 else 1, digest)
        if data is None:
            if status == 200:
                raise OneFichierError(
                    "1fichier refused the upload: "
                    + (_page_text(response.body or b"", key) or NO_REASON))
            raise OneFichierError(NO_LINK)

        first = data["links"][0]
        download = first["download"]
        file_id = link_id(download)
        info = FileInfo(id=file_id, name=str(first.get("filename") or ""), is_folder=False,
                        size=_as_int(first.get("size")))
        with _state_lock:
            _session_uploads.setdefault(digest, {})[file_id] = info
            if digest in _inventory:
                _inventory[digest][1][file_id] = info
        return {"status": "success", "url": download, "upload_id": file_id,
                "file_id": file_id, "raw_response": data}

    def delete(self, client: "FileHostClient", file_id: str) -> Dict[str, Any]:
        removed, answer = remove_files(client, [file_id])
        if file_id not in removed:
            message = _scrub(str(answer.get("message") or ""))
            raise OneFichierError(DELETE_REFUSED.format(message=message))
        _log(client, f"{file_id} {TRASH_NOTE}", "info")
        return {"status": "success", "file_id": file_id, "message": TRASH_NOTE,
                "raw_response": answer}

    def get_inventory(self, client: "FileHostClient") -> Tuple[Dict[str, "FileInfo"], float]:
        """Every file on the account by file id, and how old that list is (seconds).

        1fichier allows one full listing an hour. The list is kept in memory
        for that hour and its time is saved in the INI before the request, so
        a failure or a restart doesn't ask again. Files uploaded by this
        process count as present even when the list doesn't have them yet.

        Raises:
            ListingNotAllowedYet: listed less than an hour ago and the list
                isn't held in memory; no request is made.
            OneFichierError: the answer holds fewer files than its ``count``.
            Exception: the listing request or its answer failed.
        """
        digest = key_digest(_key(client))
        # One listing at a time per key: a second thread or scan waits here and
        # then finds the list in memory (or the saved time, after a failure).
        with _listing_lock(digest):
            now = time.time()
            with _state_lock:
                held = _inventory.get(digest)
                if held and 0 <= now - held[0] < INVENTORY_TTL:
                    age = now - held[0]
                    merged = dict(_session_uploads.get(digest, {}))
                    merged.update(held[1])
                    reuse = True
                else:
                    reuse = False
            if reuse:
                _log(client, f"Reusing the file list from {int(age // 60)} min ago", "info")
                return merged, age

            last = _last_full_listing(now)
            if last and now - last < INVENTORY_TTL:
                raise ListingNotAllowedYet(last + INVENTORY_TTL)

            # A listing refused here (rejected key, cool-down, gone endpoint)
            # must not use up the hour.
            _check_allowed(digest, account=False, path="file/ls.cgi")
            # Saved before the request, so a crash or restart mid-call still counts it.
            save_file_host_setting(HOST_ID, "last_full_listing", int(now))
            answer = api_call(client, "file/ls.cgi", {"folder_id": -1})
            items = answer.get("items")
            if not isinstance(items, list):
                # Never read a bad answer as "no files": every gallery would go offline.
                raise OneFichierError(
                    "1fichier sent an unreadable file list: "
                    + _scrub(str(answer.get("message") or answer.get("status") or "")))
            count = answer.get("count")
            if isinstance(count, int) and not isinstance(count, bool) and count > len(items):
                # A capped list: the files left out would read as offline.
                # Nothing is kept, and the saved time still stands.
                raise OneFichierError(PARTIAL_LISTING.format(n=len(items), m=count))
            listed: Dict[str, "FileInfo"] = {}
            for item in items:
                entry = _file_info_from_item(item)
                if entry is not None:
                    listed[entry[0]] = entry[1]

            with _state_lock:
                merged = dict(_session_uploads.get(digest, {}))
                merged.update(listed)
                _inventory[digest] = (now, dict(merged))
            return merged, 0.0

    def on_credentials_saved(self) -> None:
        """The user saved the key, possibly the same one, on purpose: forget
        the remembered rejection (memory and INI), so the next request tries
        it once more. One deliberate action, so never a loop of 401s.

        The INI goes first: with memory cleared and the digest still saved,
        another thread's _check_allowed would read it back in."""
        if _saved_rejection():
            save_file_host_setting(HOST_ID, "rejected_key_digest", "")
        with _state_lock:
            _rejected.clear()

    def create_file_manager(self, client: "FileHostClient") -> Optional["FileManagerClient"]:
        # Imported here: the file manager imports this module.
        from src.network.file_manager.onefichier_client import OneFichierFileManagerClient

        return OneFichierFileManagerClient(client)
