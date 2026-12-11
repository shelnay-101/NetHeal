"""Monitoring + self-healing loop (report Figure 3.4): monitor -> detect -> recover -> verify."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import rules as R
from .drivers import DriverError
from .rules import Observation

log = logging.getLogger("netheal.engine")


class Engine(threading.Thread):
    def __init__(self, cfg, repo, driver, notifier):
        super().__init__(daemon=True, name="netheal-engine")
        self.cfg, self.repo, self.driver, self.notifier = cfg, repo, driver, notifier
        self.wake, self.stop_flag = threading.Event(), threading.Event()
        self.cycle_lock = threading.Lock()
        self.status = {"cycles": 0, "last_start": None, "last_duration": None, "last_error": None,
                       "interval": cfg.INTERVAL, "running": False}

    # ---- thread ---------------------------------------------------------
    def run(self):
        while not self.stop_flag.is_set():
            try:
                self.run_cycle()
            except Exception as e:  # keep the loop alive no matter what
                log.exception("cycle failed")
                self.status["last_error"] = str(e)
            self.wake.wait(self.cfg.INTERVAL)
            self.wake.clear()

    def stop(self):
        self.stop_flag.set()
        self.wake.set()

    def check_now(self):
        self.wake.set()

    # ---- one cycle --------------------------------------------------------
    def run_cycle(self):
        with self.cycle_lock:
            t0 = time.time()
            self.status.update(running=True, last_start=time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t0)))
            devices = self.repo.devices(monitored_only=True)
            with ThreadPoolExecutor(max_workers=max(1, self.cfg.WORKERS)) as ex:
                observations = list(ex.map(self._observe, devices))
            for obs in observations:
                try:
                    self._process(obs)
                except Exception:
                    log.exception("processing %s failed", obs.device["hostname"])
            self.status["cycles"] += 1
            if self.status["cycles"] % 100 == 0:
                self.repo.prune(self.cfg.RETENTION_DAYS)
            self.status.update(running=False, last_duration=round(time.time() - t0, 2), last_error=None)

    def _observe(self, device) -> Observation:
        obs = Observation(device=device)
        try:
            obs.reachable, obs.rtt = self.driver.ping(device)
        except DriverError as e:
            obs.reachable, obs.ssh_error = False, str(e)
        if obs.reachable and device["device_type"] in ("router", "switch") and device["platform"] in R.SSH_PLATFORMS | {"sim"}:
            obs.ssh_attempted = True
            try:
                obs.interfaces = {i["name"]: i["status"] for i in self.driver.interfaces(device)}
                obs.ssh_ok = True
            except DriverError as e:
                obs.ssh_error = str(e)
        return obs

    def _process(self, obs: Observation):
        dev = obs.device
        did = dev["device_id"]
        self.repo.set_device_status(did, "up" if obs.reachable else "down")
        self.repo.add_monitoring_log(did, "up" if obs.reachable else "down", obs.rtt)

        registered = {i["interface_name"]: i for i in self.repo.interfaces(did)}
        obs.registered = registered
        for name, status in obs.interfaces.items():
            if name in registered:
                self.repo.set_interface_status(registered[name]["interface_id"], status)

        if not obs.reachable:
            for row in registered.values():
                self.repo.set_interface_status(row["interface_id"], "unknown")

        detections, evaluated = R.evaluate(obs, self.cfg.HIGH_LATENCY_MS)
        detected = {d.key for d in detections}
        open_by_key = {(f["failure_type"], f["interface_name"]): f for f in self.repo.unresolved_failures(did)}

        for det in detections:
            if det.key in open_by_key:
                continue  # same failure still open -> no new event, no new email (test T6)
            iface = registered.get(det.interface) if det.interface else None
            fid = self.repo.create_failure(did, iface["interface_id"] if iface else None,
                                           det.rule.failure_type, det.description)
            self.notifier.send("failure", self.repo.failure(fid))
            if det.rule.action == "recover":
                self._heal(fid, det, dev, iface)

        for key, f in open_by_key.items():
            if key in evaluated and key not in detected:
                self.repo.set_failure_status(f["failure_id"], "resolved")
                self.notifier.send("resolved", self.repo.failure(f["failure_id"]),
                                   "condition cleared by itself or by an administrator")

    # ---- self-healing --------------------------------------------------------
    def _heal(self, fid, det, dev, iface):
        rule = det.rule
        refusal = None
        if iface is None:
            refusal = "interface is not registered"
        elif not iface["auto_recovery"]:
            refusal = "auto_recovery is not allowed on this interface"
        elif iface["role"] == "mgmt":
            refusal = "management interface is never changed"
        elif iface["maintenance"]:
            refusal = "interface is in maintenance mode"
        elif not R.SAFE_IFACE.match(iface["interface_name"]):
            refusal = "interface name failed safety check"
        if refusal:
            self.repo.add_recovery_log(fid, "(none)", 0, f"skipped: {refusal}")
            self.repo.set_failure_status(fid, "manual_action_needed")
            self.notifier.send("recovery_failed", self.repo.failure(fid), f"not attempted: {refusal}")
            return

        self.repo.set_failure_status(fid, "recovering")
        cmds = [c.format(interface=iface["interface_name"]) for c in rule.commands]
        label = "; ".join(cmds)
        for attempt in range(1, rule.max_attempts + 1):
            ok, result = False, ""
            try:
                self.driver.config(dev, cmds, save=self.cfg.SAVE_AFTER_HEAL)
                for _ in range(3):  # give the line protocol a moment to come up
                    time.sleep(self.cfg.RECOVERY_WAIT)
                    now = {i["name"]: i["status"] for i in self.driver.interfaces(dev)}.get(iface["interface_name"])
                    if now == rule.verify_status:
                        ok = True
                        break
                result = "success: interface verified UP" if ok else f"failed: interface still {now}"
            except DriverError as e:
                result = f"error: {e}"[:250]
            self.repo.add_recovery_log(fid, label, attempt, result)
            if ok:
                self.repo.set_interface_status(iface["interface_id"], "up")
                self.repo.set_failure_status(fid, "resolved")
                self.notifier.send("recovery_success", self.repo.failure(fid),
                                   f"'{label}' succeeded on attempt {attempt}")
                return
            if attempt < rule.max_attempts:
                time.sleep(self.cfg.RECOVERY_WAIT)
        self.repo.set_failure_status(fid, "manual_action_needed")
        self.notifier.send("recovery_failed", self.repo.failure(fid),
                           f"{rule.max_attempts} attempts failed; manual action needed")
