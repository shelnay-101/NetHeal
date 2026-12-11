"""Device drivers: real (ICMP + Netmiko SSH + VPCS console) and simulated (no GNS3 needed)."""
from __future__ import annotations

import ipaddress
import platform
import random
import re
import shutil
import socket
import subprocess
import threading
import time

from .rules import SSH_PLATFORMS


class DriverError(Exception):
    pass


# ---------------------------------------------------------------- parsing ----
_IF_RE = re.compile(
    r"^(?P<name>\S+)\s+(?P<ip>\S+)\s+\S+\s+\S+\s+"
    r"(?P<status>administratively down|up|down|deleted)\s+(?P<proto>up|down)\s*$", re.I)


def parse_ip_int_brief(text: str) -> list[dict]:
    """Parse 'show ip interface brief' into [{name, ip, status}] with status up|down|admin_down."""
    out = []
    for line in text.splitlines():
        m = _IF_RE.match(line.strip())
        if not m:
            continue
        st, proto = m["status"].lower(), m["proto"].lower()
        if st == "administratively down":
            status = "admin_down"
        elif st == "up" and proto == "up":
            status = "up"
        else:
            status = "down"
        out.append({"name": m["name"], "ip": None if m["ip"] == "unassigned" else m["ip"], "status": status})
    return out


def _check_ip(ip):
    try:
        return str(ipaddress.ip_address(ip))
    except (ValueError, TypeError):
        raise DriverError(f"invalid IP address: {ip!r}")


def config_has_error(output: str) -> bool:
    return bool(re.search(r"^%\s*(Invalid|Incomplete|Ambiguous|Unrecognized)|% Invalid input", output or "", re.I | re.M))


# ------------------------------------------------------------- real driver ----
class RealDriver:
    def __init__(self, cfg):
        self.cfg = cfg

    def ping(self, device):
        ip = _check_ip(device["ip_address"])
        if not shutil.which("ping"):
            return False, None
        if platform.system().lower().startswith("win"):
            cmd = ["ping", "-n", "1", "-w", "2000", ip]
        else:
            cmd = ["ping", "-c", "1", "-W", "2", ip]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=6)
        except subprocess.TimeoutExpired:
            return False, None
        if p.returncode != 0:
            return False, None
        m = re.search(r"time[=<]\s*([\d.]+)", p.stdout)
        return True, float(m.group(1)) if m else None

    def _connect(self, device):
        try:
            from netmiko import ConnectHandler
            from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException
        except ImportError as e:  # pragma: no cover
            raise DriverError("netmiko is not installed (pip install netmiko)") from e
        if not self.cfg.NET_USER:
            raise DriverError("NET_USER / NET_PASS are not set")
        try:
            conn = ConnectHandler(
                device_type=device["platform"], host=_check_ip(device["ip_address"]),
                port=int(device.get("port") or 22), username=self.cfg.NET_USER, password=self.cfg.NET_PASS,
                secret=self.cfg.NET_SECRET, timeout=self.cfg.SSH_TIMEOUT, conn_timeout=self.cfg.SSH_TIMEOUT,
                auth_timeout=self.cfg.SSH_TIMEOUT, banner_timeout=self.cfg.SSH_TIMEOUT)
            if self.cfg.NET_SECRET:
                conn.enable()
            return conn
        except NetmikoAuthenticationException as e:
            raise DriverError(f"authentication failed: {e}") from e
        except NetmikoTimeoutException as e:
            raise DriverError(f"SSH timeout: {e}") from e
        except Exception as e:
            raise DriverError(f"SSH error: {e}") from e

    def interfaces(self, device):
        conn = self._connect(device)
        try:
            return parse_ip_int_brief(conn.send_command("show ip interface brief"))
        except Exception as e:
            raise DriverError(f"read failed: {e}") from e
        finally:
            conn.disconnect()

    def show(self, device, command):
        conn = self._connect(device)
        try:
            return conn.send_command(command, read_timeout=30)
        except Exception as e:
            raise DriverError(f"command failed: {e}") from e
        finally:
            conn.disconnect()

    def config(self, device, commands, save=False):
        plat = device["platform"]
        if plat == "vpcs":
            return self._vpcs(device, commands, save)
        conn = self._connect(device)
        try:
            if plat in SSH_PLATFORMS:
                out = conn.send_config_set(list(commands))
                if config_has_error(out):
                    raise DriverError(f"device rejected a command:\n{out}")
                if save:
                    out += "\n" + conn.save_config()
                return out
            return "\n".join(conn.send_command(c, read_timeout=20) for c in commands)  # linux etc.
        except DriverError:
            raise
        except Exception as e:
            raise DriverError(f"config failed: {e}") from e
        finally:
            conn.disconnect()

    def _vpcs(self, device, commands, save):
        """GNS3 VPCS has no SSH: talk to its telnet console (host=GNS3 server, port=console port)."""
        host = device.get("console_host") or "127.0.0.1"
        port = int(device.get("port") or 0)
        lines = list(commands) + (["save"] if save else [])
        buf = b""
        try:
            with socket.create_connection((host, port), timeout=5) as s:
                s.settimeout(1.5)
                s.sendall(b"\r\n")
                for line in lines:
                    s.sendall(line.encode() + b"\r\n")
                    time.sleep(0.6)
                    try:
                        buf += s.recv(4096)
                    except socket.timeout:
                        pass
        except OSError as e:
            raise DriverError(f"VPCS console {host}:{port} unreachable: {e}") from e
        text = re.sub(rb"\xff[\xfb-\xfe].", b"", buf).decode(errors="replace")
        return text.strip()


# --------------------------------------------------------- simulated driver ----
class SimDriver:
    """In-memory network so the whole system (engine, healing, dashboard) runs without GNS3."""

    def __init__(self, repo, cfg):
        self.repo, self.cfg = repo, cfg
        self.lock = threading.RLock()
        self.if_state: dict[tuple[str, str], str] = {}
        self.dev_down: set[str] = set()
        self.ssh_broken: set[str] = set()
        self.slow: set[str] = set()
        self.blocked: set[str] = set()          # hosts that reject 'no shutdown'
        self.applied: dict[str, list[str]] = {}

    # -- fault injection ------------------------------------------------
    def inject(self, kind, hostname, interface=None):
        with self.lock:
            if kind == "admin_down":
                self.if_state[(hostname, interface)] = "admin_down"
            elif kind == "link_down":
                self.if_state[(hostname, interface)] = "down"
                for l in self.repo.links():
                    a, b = self.repo.device(l["a_device_id"]), self.repo.device(l["b_device_id"])
                    if (a["hostname"], l["a_interface"]) == (hostname, interface) and l["b_interface"]:
                        self.if_state[(b["hostname"], l["b_interface"])] = "down"
                    if (b["hostname"], l["b_interface"]) == (hostname, interface) and l["a_interface"]:
                        self.if_state[(a["hostname"], l["a_interface"])] = "down"
            elif kind == "device_down":
                self.dev_down.add(hostname)
            elif kind == "ssh_fail":
                self.ssh_broken.add(hostname)
            elif kind == "slow":
                self.slow.add(hostname)
            elif kind == "block_recovery":
                self.blocked.add(hostname)
            else:
                raise ValueError(f"unknown fault kind {kind!r}")

    def clear(self):
        with self.lock:
            self.if_state.clear()
            self.dev_down.clear()
            self.ssh_broken.clear()
            self.slow.clear()
            self.blocked.clear()

    # -- driver interface -----------------------------------------------
    def ping(self, device):
        h = device["hostname"]
        if h in self.dev_down:
            return False, None
        return True, (900.0 if h in self.slow else round(random.uniform(0.8, 6.0), 1))

    def _rows(self, device):
        rows = []
        for i in self.repo.interfaces(device["device_id"]):
            rows.append({"name": i["interface_name"], "ip": None,
                         "status": self.if_state.get((device["hostname"], i["interface_name"]), "up")})
        return rows

    def interfaces(self, device):
        h = device["hostname"]
        if h in self.dev_down:
            raise DriverError("timeout")
        if h in self.ssh_broken:
            raise DriverError("authentication failed: simulated")
        with self.lock:
            return self._rows(device)

    def show(self, device, command):
        h = device["hostname"]
        if h in self.dev_down or h in self.ssh_broken:
            raise DriverError("SSH error: simulated failure")
        c = command.strip().lower()
        if c.startswith("show ip int") and "brief" in c:
            lines = ["Interface              IP-Address      OK? Method Status                Protocol"]
            for r in self._rows(device):
                st = {"up": ("up", "up"), "down": ("down", "down"),
                      "admin_down": ("administratively down", "down")}[r["status"]]
                lines.append(f"{r['name']:<22} {'unassigned':<15} YES manual {st[0]:<21} {st[1]}")
            return "\n".join(lines)
        if c.startswith("show ip route"):
            routes = self.repo.intended(device).get("routes", [])
            body = "\n".join(f"S        {r['prefix']} [1/0] via {r['next_hop']}" for r in routes) or "(no static routes)"
            return "Codes: C - connected, S - static, O - OSPF\n" + body
        if c.startswith("show version"):
            return "Simulated IOSv Software, Version 15.9(3)M6 (NetHeal simulator)"
        return f"% (simulator) no canned output for: {command}"

    def config(self, device, commands, save=False):
        h = device["hostname"]
        if h in self.dev_down or h in self.ssh_broken:
            raise DriverError("SSH error: simulated failure")
        cur, out = None, []
        with self.lock:
            for cmd in commands:
                m = re.match(r"^interface\s+(\S+)$", cmd)
                if m:
                    cur = m[1]
                elif cmd == "no shutdown" and cur:
                    if h in self.blocked:
                        out.append(f"% simulated: command blocked on {h}")
                    elif self.if_state.get((h, cur)) == "admin_down":
                        self.if_state[(h, cur)] = "up"
                elif cmd == "shutdown" and cur:
                    self.if_state[(h, cur)] = "admin_down"
            self.applied.setdefault(h, []).extend(commands)
        return "\n".join(out + [f"[sim] {len(commands)} command(s) accepted by {h}"])


def build_driver(cfg, repo):
    return SimDriver(repo, cfg) if cfg.SIMULATE else RealDriver(cfg)
