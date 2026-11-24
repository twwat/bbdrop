"""Multi-host scan coordinator.

Orchestrates concurrent per-host checking for a set of galleries.
Groups galleries by host, creates the appropriate checker, runs all host
checks concurrently, collects results, and writes them to the database.

IMX galleries are checked via the RenameWorker's /user/moderate endpoint
(single POST, near-instantaneous). Other image hosts (Turbo, etc.) use
ThumbnailChecker (HEAD requests + ETag matching).
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Any, Optional, Callable, Set, Tuple

from src.network.thumbnail_checker import ThumbnailChecker
from src.network.k2s_file_checker import K2SFileChecker
from src.network.rapidgator_file_checker import RapidgatorFileChecker
from src.network.connection_limiter import ConnectionLimiter
from src.network.hosts import adapter_host_ids, get_adapter
from src.network.hosts.base import NeedsPremium
from src.network.hosts.onefichier import ListingNotAllowedYet
from src.network.inventory_check import check_gallery_from_inventory
from src.network.service_client import build_service_client
from src.utils.logger import log

if TYPE_CHECKING:
    from src.network.file_host_client import FileHostClient


# File hosts that use the K2S API (getFilesInfo)
K2S_FAMILY_HOSTS = frozenset({'keep2share', 'fileboom', 'tezfiles'})

# K2S API base URLs by host_id
K2S_API_BASES = {
    'keep2share': 'https://k2s.cc/api/v2',
    'fileboom': 'https://fboom.me/api/v2',
    'tezfiles': 'https://tezfiles.com/api/v2',
}

# File hosts that share the XFS web-panel scraping path (no JSON API).
XFS_WEB_FAMILY_HOSTS = frozenset({'filedot', 'filespace', 'filejoker'})

# File hosts with no checker implementation yet
UNSUPPORTED_FILE_HOSTS = frozenset()


@dataclass
class HostScanJob:
    """Describes a scan job for one host across multiple galleries."""
    host_type: str  # 'image' or 'file'
    host_id: str
    galleries: List[Dict[str, Any]]
    # For image hosts: each gallery has 'db_id', 'path', 'thumb_urls'
    # For K2S-family: each gallery has 'db_id', 'file_ids' (dict of file_id -> url)
    # For RapidGator: each gallery has 'db_id', 'download_urls' (list)


def _adapter_scan_hosts() -> Set[str]:
    """Hosts whose adapter lists the whole account for the link scan."""
    return {h for h in adapter_host_ids() if get_adapter(h).has_inventory_scan}


def _host_label(host_id: str) -> str:
    """Display name used as the 'Host: message' log prefix."""
    from src.core.host_registry import get_display_name
    return get_display_name(host_id)


def _load_file_host_credentials(
    host_ids: Set[str],
) -> "tuple[Dict[str, FileHostClient], Dict[str, FileHostClient]]":
    """Build the file-host clients for the given hosts only — hosts not being
    scanned are never logged in to.

    Every client comes from ``build_service_client``: credentials from the
    keyring, the host's proxy, and the app's shared bandwidth counter.

    Returns:
        (api_clients, xfs_clients):
        - api_clients: host_id -> client holding an API key / token
          (K2S family + RapidGator + adapter hosts with an inventory scan)
        - xfs_clients: host_id -> live client with a session login
          (Filedot/Filespace/FileJoker; required because XFS-web mgrs
          delegate HTTP through the live client)
    """
    api_clients: Dict[str, "FileHostClient"] = {}
    xfs_clients: Dict[str, "FileHostClient"] = {}

    api_hosts = K2S_FAMILY_HOSTS | {'rapidgator'} | _adapter_scan_hosts()
    for host_id in sorted(host_ids & api_hosts):
        try:
            client = build_service_client(host_id)
        except Exception as e:
            log(f"{_host_label(host_id)}: Failed to load credentials: {e}",
                level="warning", category="file_manager")
            continue
        if client.auth_token:
            api_clients[host_id] = client

    # XFS-web hosts: session-based — build a live client and stash it
    for host_id in sorted(host_ids & XFS_WEB_FAMILY_HOSTS):
        label = _host_label(host_id)
        try:
            client = build_service_client(host_id)
            # Login is performed in __init__ when requires_auth + credentials
            # are present; verify the cookie jar is populated as a sanity check.
            if not client.cookie_jar:
                log(f"{label}: Login did not yield session cookies — skipping",
                    level="warning", category="scanner")
                continue
            xfs_clients[host_id] = client
        except Exception as e:
            log(f"{label}: Failed to build client: {e}",
                level="warning", category="scanner")

    return api_clients, xfs_clients


class ScanCoordinator:
    """Orchestrates concurrent per-host link scanning.

    Usage:
        coord = ScanCoordinator(store=queue_store, connection_limiter=limiter)
        coord.start_scan(gallery_data, file_upload_data)
        # ... progress via callback ...
        # results written to host_scan_results table on completion
    """

    def __init__(
        self,
        store: Any,
        connection_limiter: ConnectionLimiter,
        api_clients: Optional[Dict[str, "FileHostClient"]] = None,
        rename_worker: Any = None,
        progress_callback: Optional[Callable[[str, str, int, int, int, int], None]] = None,
        completion_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self._store = store
        self._connection_limiter = connection_limiter
        self._api_clients: Dict[str, "FileHostClient"] = api_clients or {}
        # Injected clients are used as-is; otherwise each file host's client
        # is built the first time a scan covers that host (the dashboard
        # reuses one coordinator for many scans).
        self._clients_injected = bool(api_clients)
        self._credential_hosts_loaded: Set[str] = set()
        self._rename_worker = rename_worker
        self._progress_callback = progress_callback
        self._completion_callback = completion_callback
        self._cancelled = threading.Event()
        self._scan_thread: Optional[threading.Thread] = None
        # K2S family per-host inventory cache. keep2share/fileboom/tezfiles are
        # three separate services with three distinct file trees, so each needs
        # its own inventory; they are NOT one shared account.
        self._k2s_inventory_by_host: Dict[str, Dict[str, dict]] = {}
        self._k2s_storage_by_host: Dict[str, int] = {}
        self._k2s_lock = threading.Lock()
        # XFS-web (filedot/filespace) per-host inventory cache. Each host is a
        # separate account, so we cache per host_id behind one lock.
        self._xfs_inventory_by_host: Dict[str, Dict[str, Any]] = {}
        self._xfs_storage_by_host: Dict[str, int] = {}
        self._xfs_clients: Dict[str, "FileHostClient"] = {}  # host_id -> live client
        self._xfs_lock = threading.Lock()

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled.is_set()

    @property
    def is_scanning(self) -> bool:
        """Return True if a scan thread is currently running."""
        t = self._scan_thread
        return t is not None and t.is_alive()

    def wait(self, timeout: float | None = None) -> bool:
        """Join the scan thread; returns True if it finished within timeout.

        Args:
            timeout: Maximum seconds to wait. None waits indefinitely.

        Returns:
            True if thread is None or finished, False if still alive after timeout.
        """
        t = self._scan_thread
        if t is None:
            return True
        t.join(timeout)
        return not t.is_alive()

    def set_rename_worker(self, rename_worker: Any) -> None:
        """Replace the RenameWorker used for IMX checks.

        The app can replace its upload worker (and so its RenameWorker) between
        scans; a coordinator that outlives a scan takes the current one here.
        """
        self._rename_worker = rename_worker

    def forget_inventories(self) -> None:
        """Drop the cached account listings so the next scan reads fresh ones.

        Keeps the logins (API clients, XFS session clients and the set of hosts
        whose credentials are loaded). Without this, a file uploaded after the
        first scan would be judged against an old listing.
        """
        with self._k2s_lock:
            self._k2s_inventory_by_host.clear()
            self._k2s_storage_by_host.clear()
        with self._xfs_lock:
            self._xfs_inventory_by_host.clear()
            self._xfs_storage_by_host.clear()

    def cancel(self) -> None:
        self._cancelled.set()
        log("Scan cancelled by user", level="info", category="scanner")

    def start_scan(
        self,
        image_galleries: List[Dict[str, Any]],
        file_uploads: List[Dict[str, Any]],
    ) -> None:
        # NOTE: credential loading and per-host session logins
        # (_load_file_host_credentials) are deliberately NOT done here —
        # they perform blocking network logins (rapidgator/filedot/filespace)
        # and this method runs on the GUI thread. Loading is deferred to
        # _run_scan on the worker thread so the UI never blocks on a slow or
        # unreachable host. See _run_scan.
        self._cancelled.clear()
        self._scan_thread = threading.Thread(
            target=self._run_scan,
            args=(image_galleries, file_uploads),
            daemon=True,
            name="ScanCoordinator",
        )
        self._scan_thread.start()

    def _run_scan(
        self,
        image_galleries: List[Dict[str, Any]],
        file_uploads: List[Dict[str, Any]],
    ) -> None:
        start_time = time.time()
        all_results: List[Tuple[int, str, str, str, int, int, int, Optional[str]]] = []

        # The dashboard only resets its "scanning" UI state when the completion
        # callback fires. Guarantee it fires exactly once on every exit path
        # (success, no-jobs, cancel, or exception) so the UI can never get
        # stuck — including when credential loading below raises.
        completion_sent = False

        def _send_completion(summary: Dict[str, Any]) -> None:
            nonlocal completion_sent
            if completion_sent:
                return
            completion_sent = True
            if self._completion_callback:
                self._completion_callback(summary)

        try:
            imx_job = self._build_imx_job(image_galleries)
            image_jobs = self._build_image_host_jobs(image_galleries)
            file_jobs = self._build_file_host_jobs(file_uploads)
            all_jobs = ([imx_job] if imx_job else []) + image_jobs + file_jobs

            if not all_jobs:
                log("No scan jobs to run", level="info", category="scanner")
                _send_completion({'total_hosts': 0, 'total_galleries': 0, 'elapsed': 0})
                return

            # Build the file-host clients on the worker thread (these perform
            # blocking network logins; must never run on the GUI thread), and
            # only for file hosts this scan covers that earlier scans haven't
            # loaded. Skipped if clients were injected.
            if not self._clients_injected:
                to_load = ({job.host_id for job in file_jobs}
                           - self._credential_hosts_loaded)
                if to_load:
                    api, xfs = _load_file_host_credentials(to_load)
                    self._api_clients.update(api)
                    self._xfs_clients.update(xfs)
                    self._credential_hosts_loaded |= to_load

            if self._cancelled.is_set():
                return

            for job in all_jobs:
                log(f"{_host_label(job.host_id)}: Scanning {len(job.galleries)} galleries",
                    level="info", category="scanner")

            with ThreadPoolExecutor(max_workers=len(all_jobs), thread_name_prefix="scan") as executor:
                future_to_job = {}
                for job in all_jobs:
                    future = executor.submit(self._run_job, job)
                    future_to_job[future] = job

                for future in as_completed(future_to_job):
                    if self._cancelled.is_set():
                        break
                    job = future_to_job[future]
                    try:
                        results = future.result()
                        all_results.extend(results)
                    except Exception as e:
                        log(f"{_host_label(job.host_id)}: Scan job failed: {e}", level="error", category="scanner")

            if all_results and not self._cancelled.is_set():
                self._store.bulk_upsert_scan_results(all_results)
                written: Dict[str, int] = {}
                for result in all_results:
                    written[result[2]] = written.get(result[2], 0) + 1
                for host_id, count in written.items():
                    log(f"{_host_label(host_id)}: Wrote {count} scan results to database",
                        level="info", category="scanner")

            elapsed = time.time() - start_time
            k2s_total = (sum(self._k2s_storage_by_host.values())
                         if self._k2s_storage_by_host else None)
            summary = {
                'total_hosts': len(all_jobs),
                'total_galleries': len(all_results),
                'elapsed': elapsed,
                'k2s_storage_used': k2s_total,
            }
            for host_id, used in self._xfs_storage_by_host.items():
                summary[f'{host_id}_storage_used'] = used
            _send_completion(summary)

        except Exception as e:
            log(f"Scan coordinator error: {e}", level="error", category="scanner")
        finally:
            # Cancel and exception paths fall through here without a summary;
            # emit a minimal one so the dashboard always leaves "scanning".
            if not completion_sent:
                _send_completion({
                    'total_hosts': 0,
                    'total_galleries': len(all_results),
                    'elapsed': time.time() - start_time,
                })

    def _run_job(self, job: HostScanJob) -> List[Tuple]:
        if self._cancelled.is_set():
            return []

        if job.host_id == 'imx':
            return self._run_imx_job(job)
        elif job.host_type == 'image':
            return self._run_image_host_job(job)

        adapter = get_adapter(job.host_id)
        if adapter is not None and adapter.has_inventory_scan:
            return self._run_adapter_inventory_job(job, adapter)

        if job.host_id in K2S_FAMILY_HOSTS:
            return self._run_k2s_job(job)
        elif job.host_id == 'rapidgator':
            return self._run_rapidgator_job(job)
        elif job.host_id in XFS_WEB_FAMILY_HOSTS:
            return self._run_xfs_web_job(job)
        elif job.host_id in UNSUPPORTED_FILE_HOSTS:
            log(f"{_host_label(job.host_id)}: No checker implemented yet", level="info", category="scanner")
            return []
        else:
            log(f"{_host_label(job.host_id)}: No checker for this host, skipping", level="warning", category="scanner")
            return []

    def _run_image_host_job(self, job: HostScanJob) -> List[Tuple]:
        checker = ThumbnailChecker(max_workers=2)
        results = []
        now = int(time.time())

        # Calculate cumulative total for meaningful progress reporting
        total_for_host = sum(len(g.get('thumb_urls', [])) for g in job.galleries)
        cumulative_checked = 0
        cumulative_online = 0
        cumulative_items = 0

        for gallery in job.galleries:
            if self._cancelled.is_set():
                break

            thumb_urls = gallery.get('thumb_urls', [])
            db_id = gallery['db_id']
            gallery_base = cumulative_checked

            _cum_online = cumulative_online
            _cum_items = cumulative_items
            def on_progress(checked, total, _base=gallery_base, _host_total=total_for_host,
                            _online=_cum_online, _items=_cum_items):
                if self._progress_callback:
                    self._progress_callback(job.host_type, job.host_id, _base + checked, _host_total,
                                            _online, _items)

            check_result = checker.check_gallery(
                thumb_urls,
                cancel_event=self._cancelled,
                progress_callback=on_progress,
            )

            cumulative_checked += len(thumb_urls)
            cumulative_online += check_result.get('online', 0)
            cumulative_items += check_result.get('online', 0) + check_result.get('offline', 0) + check_result.get('errors', 0)

            detail = None
            if check_result.get('offline_urls'):
                detail = json.dumps({'offline_urls': check_result['offline_urls']})

            results.append((
                db_id,
                job.host_type,
                job.host_id,
                check_result['status'],
                check_result['online'],
                check_result.get('online', 0) + check_result.get('offline', 0) + check_result.get('errors', 0),
                now,
                detail,
            ))

        return results

    def _run_k2s_job(self, job: HostScanJob) -> List[Tuple]:
        api_base = K2S_API_BASES.get(job.host_id, '')
        client = self._api_clients.get(job.host_id)
        if not api_base or client is None:
            log(f"{_host_label(job.host_id)}: Missing API config or credentials",
                level="warning", category="scanner")
            return []

        checker = K2SFileChecker(api_base, client)

        # Each K2S-family host (keep2share/fileboom/tezfiles) has its own file
        # tree, so walk each host's account once and cache it separately.
        with self._k2s_lock:
            inventory = self._k2s_inventory_by_host.get(job.host_id)
            if inventory is None:
                log(f"{_host_label(job.host_id)}: Walking account folders",
                    level="info", category="scanner")
                all_files = checker.get_all_files()
                inventory = {f['id']: f for f in all_files}
                self._k2s_inventory_by_host[job.host_id] = inventory
                self._k2s_storage_by_host[job.host_id] = checker.calc_storage_used(all_files)
                log(f"{_host_label(job.host_id)}: Folder walk complete: {len(all_files)} files, "
                    f"{self._k2s_storage_by_host[job.host_id]} bytes used",
                    level="info", category="scanner")

        return self._check_galleries(job, inventory, checker.check_gallery_from_inventory)

    def _check_galleries(
        self,
        job: HostScanJob,
        inventory: Any,
        check: Callable[[Dict[str, str], Any], Dict[str, Any]],
    ) -> List[Tuple]:
        """Check each gallery's files against an already-fetched inventory.

        ``check(file_ids, inventory)`` is the host's matcher. Reports progress
        after every gallery and returns one result tuple per gallery:
        (db_id, host_type, host_id, status, online, total, checked_at, detail).
        """
        results: List[Tuple] = []
        now = int(time.time())
        gallery_count = len(job.galleries)
        cumulative_online = 0
        cumulative_items = 0

        for i, gallery in enumerate(job.galleries):
            if self._cancelled.is_set():
                break

            file_ids = gallery.get('file_ids', {})
            db_id = gallery['db_id']

            check_result = check(file_ids, inventory)

            cumulative_online += check_result.get('online', 0)
            cumulative_items += check_result.get('total', 0)
            if self._progress_callback:
                self._progress_callback(job.host_type, job.host_id, i + 1,
                                        gallery_count, cumulative_online,
                                        cumulative_items)

            detail = None
            if check_result.get('offline_urls'):
                detail = json.dumps({'offline_urls': check_result['offline_urls']})

            results.append((
                db_id,
                job.host_type,
                job.host_id,
                check_result['status'],
                check_result['online'],
                check_result['total'],
                now,
                detail,
            ))

        return results

    def _run_adapter_inventory_job(self, job: HostScanJob, adapter: Any) -> List[Tuple]:
        """Check galleries of an adapter host against its account listing.

        A host that limits full listings (1fichier: one an hour) may answer
        "not yet" or fail; either way no gallery is marked, because a missing
        list must never read as "every file is offline".
        """
        label = _host_label(job.host_id)
        client = self._api_clients.get(job.host_id)
        if client is None:
            log(f"{label}: No credentials — skipping", level="warning", category="scanner")
            return []

        try:
            inventory, _age = adapter.get_inventory(client)
        except ListingNotAllowedYet as e:
            log(f"{label}: {e}", level="info", category="scanner")
            return []
        except NeedsPremium as e:
            log(f"{label}: {e} — link scan skipped", level="info", category="scanner")
            return []
        except Exception as e:
            log(f"{label}: File list failed: {e}", level="error", category="scanner")
            return []

        return self._check_galleries(job, inventory, check_gallery_from_inventory)

    def _run_rapidgator_job(self, job: HostScanJob) -> List[Tuple]:
        client = self._api_clients.get('rapidgator')
        if client is None:
            log("Rapidgator: Missing credentials", level="warning", category="scanner")
            return []

        checker = RapidgatorFileChecker(client)
        results = []
        now = int(time.time())
        gallery_count = len(job.galleries)
        cumulative_online = 0
        cumulative_items = 0

        for i, gallery in enumerate(job.galleries):
            if self._cancelled.is_set():
                break

            download_urls = gallery.get('download_urls', [])
            db_id = gallery['db_id']

            check_result = checker.check_gallery(download_urls)

            # Report per-gallery progress
            cumulative_online += check_result.get('online', 0)
            cumulative_items += check_result.get('total', 0)
            if self._progress_callback:
                self._progress_callback(job.host_type, job.host_id, i + 1, gallery_count,
                                        cumulative_online, cumulative_items)

            detail = None
            if check_result.get('offline_urls'):
                detail = json.dumps({'offline_urls': check_result['offline_urls']})

            results.append((
                db_id,
                job.host_type,
                job.host_id,
                check_result['status'],
                check_result['online'],
                check_result['total'],
                now,
                detail,
            ))

        return results

    def _run_xfs_web_job(self, job: HostScanJob) -> List[Tuple]:
        """Check filedot/filespace galleries via authenticated folder walk."""
        fhc = self._xfs_clients.get(job.host_id)
        if fhc is None:
            log(f"{_host_label(job.host_id)}: No authenticated client — skipping",
                level="warning", category="scanner")
            return []

        # Build the file-manager subclass for this host (the factory knows them)
        from src.network.file_manager.factory import create_file_manager_client
        try:
            fm = create_file_manager_client(job.host_id, file_host_client=fhc)
        except ValueError:
            log(f"{_host_label(job.host_id)}: Unknown XFS-web host",
                level="error", category="scanner")
            return []

        from src.network.xfs_web_file_checker import XFSWebFileChecker
        checker = XFSWebFileChecker(fm)

        with self._xfs_lock:
            inventory = self._xfs_inventory_by_host.get(job.host_id)
            if inventory is None:
                log(f"{_host_label(job.host_id)}: Walking account folders",
                    level="info", category="scanner")
                try:
                    inventory = checker.walk_account(cancel_event=self._cancelled)
                except Exception as e:
                    log(f"{_host_label(job.host_id)}: Folder walk failed: {e}",
                        level="error", category="scanner")
                    return []
                if self._cancelled.is_set():
                    return []
                self._xfs_inventory_by_host[job.host_id] = inventory
                self._xfs_storage_by_host[job.host_id] = (
                    checker.calc_storage_used(inventory)
                )
                log(
                    f"{_host_label(job.host_id)}: Folder walk complete: {len(inventory)} files, "
                    f"{self._xfs_storage_by_host[job.host_id]} bytes used",
                    level="info", category="scanner",
                )

        return self._check_galleries(job, inventory, checker.check_gallery_from_inventory)

    def _build_imx_job(self, galleries: List[Dict[str, Any]]) -> Optional[HostScanJob]:
        """Build a single IMX job if there are IMX galleries to scan."""
        imx_galleries = [g for g in galleries if g.get('image_host_id', 'imx') == 'imx']
        if not imx_galleries:
            return None
        return HostScanJob(host_type='image', host_id='imx', galleries=imx_galleries)

    def _run_imx_job(self, job: HostScanJob) -> List[Tuple]:
        """Check IMX galleries via the RenameWorker's /user/moderate endpoint.

        This is a single POST with all image URLs — near-instantaneous compared
        to per-thumbnail HEAD requests.
        """
        if not self._rename_worker:
            log("IMX.to: No RenameWorker available — skipping scan", level="warning", category="scanner")
            return []

        rw = self._rename_worker
        if not getattr(rw, 'login_successful', False):
            log("IMX.to: RenameWorker not authenticated — skipping scan", level="warning", category="scanner")
            return []

        # Build galleries_data in the format _perform_status_check expects
        galleries_data = []
        for gal in job.galleries:
            image_urls = gal.get('image_urls', [])
            if not image_urls:
                continue
            galleries_data.append({
                'db_id': gal['db_id'],
                'path': f"__scan__{gal['db_id']}",  # synthetic path as key
                'name': gal.get('name', ''),
                'image_urls': image_urls,
            })

        if not galleries_data:
            return []

        total_galleries = len(galleries_data)
        if self._progress_callback:
            self._progress_callback('image', 'imx', 0, total_galleries, 0, 0)

        try:
            raw_results = rw._perform_status_check(galleries_data)
        except Exception as e:
            log(f"IMX.to: Moderate check failed: {e}", level="error", category="scanner")
            return []

        imx_online = sum(1 for r in raw_results.values() if r.get('online', 0) > 0
                         and r.get('offline', 0) == 0)
        imx_total_items = sum(r.get('total', 0) for r in raw_results.values())
        imx_online_items = sum(r.get('online', 0) for r in raw_results.values())
        if self._progress_callback:
            self._progress_callback('image', 'imx', total_galleries, total_galleries,
                                    imx_online_items, imx_total_items)

        # Convert RenameWorker result format to scan_coordinator tuple format
        results = []
        now = int(time.time())
        for gal in galleries_data:
            path = gal['path']
            db_id = gal['db_id']
            r = raw_results.get(path, {})
            online = r.get('online', 0)
            total = r.get('total', 0)
            offline = r.get('offline', 0)

            if total == 0:
                status = 'unknown'
            elif offline == 0:
                status = 'online'
            elif online == 0:
                status = 'offline'
            else:
                status = 'partial'

            detail = None
            if r.get('offline_urls'):
                detail = json.dumps({'offline_urls': r['offline_urls']})

            results.append((db_id, 'image', 'imx', status, online, total, now, detail))

        return results

    def _build_image_host_jobs(
        self, galleries: List[Dict[str, Any]]
    ) -> List[HostScanJob]:
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for gal in galleries:
            host_id = gal.get('image_host_id', 'imx')
            if host_id == 'imx':
                continue  # IMX handled separately via _run_imx_job
            if host_id not in groups:
                groups[host_id] = []
            groups[host_id].append(gal)

        return [
            HostScanJob(host_type='image', host_id=hid, galleries=gals)
            for hid, gals in groups.items()
        ]

    def _build_file_host_jobs(
        self, file_uploads: List[Dict[str, Any]]
    ) -> List[HostScanJob]:
        host_gallery_map: Dict[str, Dict[int, Dict[str, Any]]] = {}

        for upload in file_uploads:
            host_name = upload.get('host_name', '')
            gallery_fk = upload.get('gallery_fk')
            file_id = upload.get('file_id', '')
            download_url = upload.get('download_url', '')

            if not host_name or not gallery_fk:
                continue

            if host_name not in host_gallery_map:
                host_gallery_map[host_name] = {}
            if gallery_fk not in host_gallery_map[host_name]:
                host_gallery_map[host_name][gallery_fk] = {
                    'db_id': gallery_fk,
                    'file_ids': {},
                    'download_urls': [],
                }

            gal_data = host_gallery_map[host_name][gallery_fk]
            if file_id:
                gal_data['file_ids'][file_id] = download_url
            if download_url:
                gal_data['download_urls'].append(download_url)

        jobs = []
        for host_name, gal_map in host_gallery_map.items():
            jobs.append(HostScanJob(
                host_type='file',
                host_id=host_name,
                galleries=list(gal_map.values()),
            ))

        return jobs
