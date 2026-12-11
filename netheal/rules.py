"""Predefined error rules (report Table 3.6, extended).

A Rule is plain data: what to look for (`trigger`), where it applies, and what the
system is allowed to do about it. Recovery commands are fixed templates; the only
value substituted is an interface name that has already been registered in the
database and validated - never free user input (report 3.11).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

SAFE_IFACE = re.compile(r"^[A-Za-z][A-Za-z\-]*\d+(?:/\d+){0,3}(?:\.\d+)?$")
SSH_PLATFORMS = {"cisco_ios", "cisco_xe", "cisco_nxos"}


@dataclass(frozen=True)
class Rule:
    id: str
    failure_type: str
    title: str
    trigger: str                    # key into TRIGGERS below
    scope: str                      # "device" | "interface"
    severity: str                   # critical | major | minor
    action: str                     # "recover" | "alert"
    device_types: tuple = ("router", "switch", "host")
    commands: tuple = ()            # recovery templates, only {interface} allowed
    verify_status: str = "up"
    max_attempts: int = 2
    explanation: str = ""


RULES: tuple[Rule, ...] = (
    Rule("R1", "ADMIN_DOWN", "Interface administratively down",
         trigger="if_admin_down", scope="interface", severity="major", action="recover",
         device_types=("router", "switch"),
         commands=("interface {interface}", "no shutdown"),
         explanation="Run 'no shutdown' on allowed interfaces (max 2 attempts), then re-read status."),
    Rule("R2", "LINK_DOWN", "Interface down (not admin-down)",
         trigger="if_down", scope="interface", severity="major", action="alert",
         device_types=("router", "switch"),
         explanation="Needs a physical or remote-side fix. Alert only."),
    Rule("R3", "DEVICE_UNREACHABLE", "Device does not answer ping",
         trigger="ping_failed", scope="device", severity="critical", action="alert",
         explanation="SSH cannot reach the device. Alert only."),
    Rule("R4", "SSH_FAILURE", "Pingable but SSH/Netmiko fails",
         trigger="ssh_failed", scope="device", severity="major", action="alert",
         device_types=("router", "switch"),
         explanation="Check credentials, SSH config or VTY ACL. Alert only."),
    Rule("R5", "HIGH_LATENCY", "Ping latency above threshold",
         trigger="latency_high", scope="device", severity="minor", action="alert",
         explanation="Latency above NETHEAL_HIGH_LATENCY_MS. Alert only."),
)

RULES_BY_TYPE = {r.failure_type: r for r in RULES}


@dataclass
class Observation:
    device: dict
    reachable: bool = False
    rtt: float | None = None
    ssh_attempted: bool = False
    ssh_ok: bool = False
    ssh_error: str = ""
    interfaces: dict = field(default_factory=dict)   # name -> status from the device
    registered: dict = field(default_factory=dict)   # name -> DB row (registered interfaces)


@dataclass
class Detection:
    rule: Rule
    interface: str | None
    description: str

    @property
    def key(self):
        return (self.rule.failure_type, self.interface)


def evaluate(obs: Observation, high_latency_ms: float):
    """Return (detections, evaluated_keys). Keys evaluated but not detected are healthy."""
    dev = obs.device
    detections, evaluated = [], set()
    for rule in RULES:
        if dev["device_type"] not in rule.device_types:
            continue
        t = rule.trigger
        if t == "ping_failed":
            evaluated.add((rule.failure_type, None))
            if not obs.reachable:
                detections.append(Detection(rule, None, f"{dev['hostname']} ({dev['ip_address']}) does not answer ICMP ping."))
        elif t == "latency_high":
            if obs.reachable and obs.rtt is not None:
                evaluated.add((rule.failure_type, None))
                if obs.rtt > high_latency_ms:
                    detections.append(Detection(rule, None, f"Ping RTT {obs.rtt:.0f} ms exceeds {high_latency_ms:.0f} ms."))
        elif t == "ssh_failed":
            if obs.reachable and obs.ssh_attempted:
                evaluated.add((rule.failure_type, None))
                if not obs.ssh_ok:
                    detections.append(Detection(rule, None, f"SSH failed: {obs.ssh_error or 'unknown error'}"))
        elif t in ("if_admin_down", "if_down"):
            if not (obs.reachable and obs.ssh_ok):
                continue
            for name, row in obs.registered.items():
                if name not in obs.interfaces:
                    continue
                evaluated.add((rule.failure_type, name))
                if row.get("maintenance"):
                    continue
                status = obs.interfaces[name]
                if t == "if_admin_down" and status == "admin_down":
                    detections.append(Detection(rule, name, f"{name} is administratively down."))
                if t == "if_down" and status == "down":
                    detections.append(Detection(rule, name, f"{name} is down (link/protocol)."))
    return detections, evaluated
