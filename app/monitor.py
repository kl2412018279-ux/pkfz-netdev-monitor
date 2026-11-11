"""Background monitor: runs every device's checks on a timer."""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import alerts, authguard, checks, config, db, demo, repo, switchdata
from .diagnosis import NetworkContext, diagnose, is_reachable, overall_status
from .vault import vault

log = logging.getLogger(__name__)


def get_interval() -> int:
    try:
        value = int(db.get_setting("check_interval", str(config.DEFAULT_CHECK_INTERVAL)))
    except ValueError:
        value = config.DEFAULT_CHECK_INTERVAL
    return max(config.MIN_CHECK_INTERVAL, value)


def run_device_checks(device: dict, facts=None) -> list[dict]:
    """Run the enabled checks for one device (simulated for demo devices)."""
    if device["device_type"] == "analog_camera":
        from .recorder_rules import channel_check
        return [channel_check(device, facts)]
    if device.get("demo_scenario"):
        return demo.simulate(device)

    host = device["ip"].strip()
    out = []
    if device["check_ping"]:
        out.append(checks.ping(host))
    if device["check_ssh"]:
        out.append(_ssh_check(device, host))
    if device["check_http"]:
        out.append(checks.http_check(host, device["http_port"], device["http_scheme"]))
    if device["check_rtsp"]:
        out.append(checks.rtsp_check(host, device["rtsp_port"]))
    return out


def _ssh_check(device: dict, host: str) -> dict:
    cred = repo.get_credential(device["credential_id"]) if device.get("credential_id") else None
    if not cred or not vault.unlocked:
        return checks.ssh_check(host, device["ssh_port"])  # port/banner only, no login
    left = authguard.paused(device, cred)
    if left:
        return checks.result("ssh", "SSH login", checks.FAIL, authguard.message(left), "login paused",
                             login_tested=False, auth_failed=True)
    r = checks.ssh_check(host, device["ssh_port"], cred["username"], vault.decrypt(cred["secret"]))
    if r["data"].get("auth_failed"):
        authguard.record_failure(device, cred)
    elif r["data"].get("login_ok"):
        authguard.clear(device)
    return r


def _safe_checks(device: dict, facts=None) -> list[dict]:
    try:
        return run_device_checks(device, facts)
    except Exception as exc:  # never let one device stop the whole round
        log.exception("checks failed for %s", device["name"])
        return [checks.result("internal", "Monitor", checks.ERROR, "The check itself crashed.", repr(exc))]


def _store(device: dict, results: list[dict], ctx: NetworkContext) -> None:
    findings = diagnose(device, results, ctx)
    repo.store_result(device["id"], overall_status(findings), findings[0]["title"], results, findings)


class Monitor:
    def __init__(self) -> None:
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._round_lock = threading.Lock()
        self.running_round = False
        self.last_round: str | None = None
        self._next_switch_read = 0.0
        self._switch_read_now = threading.Event()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def trigger(self, read_switches: bool = False) -> None:
        """Run a full round now instead of waiting for the timer."""
        if read_switches:
            self._switch_read_now.set()
        self._wake.set()

    def _maybe_read_switches(self) -> None:
        if self._switch_read_now.is_set() or time.monotonic() >= self._next_switch_read:
            self._switch_read_now.clear()
            self._next_switch_read = time.monotonic() + switchdata.get_switch_interval()
            try:
                switchdata.collect_all(repo.list_devices())
            except Exception:
                log.exception("reading switches failed")

    def _loop(self) -> None:
        while not self._stop.is_set():
            if vault.unlocked:
                self._maybe_read_switches()
                try:
                    self.run_round()
                except Exception:
                    log.exception("monitor round failed")
            try:
                interval = get_interval()
            except Exception:  # e.g. database briefly locked: never let the monitor thread die
                log.exception("could not read the check interval")
                interval = config.DEFAULT_CHECK_INTERVAL
            self._wake.wait(interval)
            self._wake.clear()

    def run_round(self) -> int:
        with self._round_lock:
            self.running_round = True
            try:
                inventory = repo.list_devices()
                try:
                    switchdata.collect_recorders(inventory)  # cheap: one web request per recorder
                except Exception:
                    log.exception("reading recorders failed")
                facts = switchdata.build_facts(inventory)
                devices = [d for d in inventory if d["enabled"]]
                with ThreadPoolExecutor(max_workers=config.MAX_PARALLEL_CHECKS) as pool:
                    all_results = list(pool.map(lambda d: _safe_checks(d, facts), devices))
                ctx = NetworkContext(
                    reachable={d["name"]: is_reachable(r) for d, r in zip(devices, all_results)},
                    uplink={d["name"]: d["uplink_switch"] for d in inventory},
                    facts=facts,
                    types={d["name"]: d["device_type"] for d in inventory},
                )
                for device, results in zip(devices, all_results):
                    _store(device, results, ctx)
                self.last_round = db.now()
            finally:
                self.running_round = False
        try:
            alerts.after_round(repo.list_devices())
        except Exception:
            log.exception("alerting failed")
        return len(devices)

    def check_one(self, device_id: int) -> None:
        device = repo.get_device(device_id)
        if not device:
            return
        # Use the latest known state of every other device for the neighbour rules.
        others = repo.list_devices()
        facts = switchdata.build_facts(others)
        results = _safe_checks(device, facts)
        ctx = NetworkContext(
            reachable={d["name"]: d["status"] != "down" for d in others if d["status"] in ("up", "warning", "down")},
            uplink={d["name"]: d["uplink_switch"] for d in others},
            facts=facts,
            types={d["name"]: d["device_type"] for d in others},
        )
        ctx.reachable[device["name"]] = is_reachable(results)
        _store(device, results, ctx)


monitor = Monitor()
