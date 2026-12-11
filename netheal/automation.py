"""Network automation: configure routers, switches, routes and end hosts.

Safety model
------------
* Admins never type raw CLI. Each action is a builder that validates every parameter
  (ipaddress module / strict regexes) and emits a fixed command template.
* Interfaces with role "mgmt" are protected: they can't be changed or shut down here.
* Every action can be previewed (dry run) before it is applied; every apply is stored
  in automation_jobs and the audit log.
* Shutting an interface through automation puts it in *maintenance* so the self-healing
  engine does not "repair" an intentional change.
"""
from __future__ import annotations

import ipaddress
import re

from .drivers import DriverError

IFACE = re.compile(r"^[A-Za-z][A-Za-z\-]*\d+(?:/\d+){0,3}(?:\.\d+)?$")
NAME = re.compile(r"^[A-Za-z0-9_\-]{1,32}$")
DESC = re.compile(r"^[A-Za-z0-9 _\-\.]{0,64}$")
HOSTIF = re.compile(r"^[A-Za-z][A-Za-z0-9\-]{0,14}$")


class ValidationError(ValueError):
    pass


# --------------------------------------------------------------- validators ----
def _iface(v):
    v = str(v or "").strip()
    if not IFACE.match(v):
        raise ValidationError(f"invalid interface name: {v!r}")
    return v


def _ipif(v):
    try:
        i = ipaddress.IPv4Interface(str(v).strip())
    except ValueError:
        raise ValidationError(f"invalid IPv4 address/prefix: {v!r} (use a.b.c.d/nn)")
    if "/" not in str(v):
        raise ValidationError("prefix length required (a.b.c.d/nn)")
    return i


def _ip(v):
    try:
        return ipaddress.IPv4Address(str(v).strip())
    except ValueError:
        raise ValidationError(f"invalid IPv4 address: {v!r}")


def _net(v):
    try:
        return ipaddress.IPv4Network(str(v).strip(), strict=True)
    except ValueError:
        raise ValidationError(f"invalid IPv4 network: {v!r} (e.g. 192.168.20.0/24)")


def _int(v, lo, hi, what):
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValidationError(f"{what} must be a number")
    if not lo <= n <= hi:
        raise ValidationError(f"{what} must be {lo}-{hi}")
    return n


def _name(v, what="name"):
    v = str(v or "").strip()
    if not NAME.match(v):
        raise ValidationError(f"invalid {what}: letters, digits, _ and - only (max 32)")
    return v


def _bool(v):
    return v is True or str(v).lower() in ("1", "true", "yes", "on")


# ----------------------------------------------------------------- builders ----
def router_interface(p):
    i, ip = _iface(p.get("interface")), _ipif(p.get("ip"))
    cmds = [f"interface {i}", f"ip address {ip.ip} {ip.netmask}"]
    desc = str(p.get("description") or "").strip()
    if desc:
        if not DESC.match(desc):
            raise ValidationError("description: letters, digits, space, _ - . only")
        cmds.append(f"description {desc}")
    cmds.append("no shutdown")
    return cmds


def interface_admin(p):
    return [f"interface {_iface(p.get('interface'))}", "no shutdown" if _bool(p.get("enabled")) else "shutdown"]


def static_route(p):
    net, nh = _net(p.get("prefix")), _ip(p.get("next_hop"))
    pre = "no " if _bool(p.get("remove")) else ""
    return [f"{pre}ip route {net.network_address} {net.netmask} {nh}"]


def ospf(p):
    pid = _int(p.get("process", 1), 1, 65535, "OSPF process id")
    cmds = [f"router ospf {pid}"]
    if p.get("router_id"):
        cmds.append(f"router-id {_ip(p['router_id'])}")
    nets = p.get("networks") or []
    if not nets:
        raise ValidationError("at least one OSPF network is required")
    for n in nets:
        net, area = _net(n.get("prefix")), _int(n.get("area", 0), 0, 4294967295, "OSPF area")
        cmds.append(f"network {net.network_address} {net.hostmask} area {area}")
    return cmds


def vlan(p):
    return [f"vlan {_int(p.get('vlan_id'), 2, 4094, 'VLAN id')}", f"name {_name(p.get('name'), 'VLAN name')}"]


def access_port(p):
    return [f"interface {_iface(p.get('interface'))}", "switchport mode access",
            f"switchport access vlan {_int(p.get('vlan_id'), 1, 4094, 'VLAN id')}", "no shutdown"]


def trunk_port(p):
    raw = p.get("allowed_vlans")
    vlans = [str(_int(x, 1, 4094, "VLAN id")) for x in (raw if isinstance(raw, list) else str(raw or "").replace(" ", "").split(",")) if str(x).strip()]
    if not vlans:
        raise ValidationError("allowed_vlans is required, e.g. 10,20,99")
    return [f"interface {_iface(p.get('interface'))}", "switchport trunk encapsulation dot1q",
            "switchport mode trunk", f"switchport trunk allowed vlan {','.join(vlans)}", "no shutdown"]


def svi(p):
    ip = _ipif(p.get("ip"))
    return [f"interface vlan {_int(p.get('vlan_id'), 1, 4094, 'VLAN id')}", f"ip address {ip.ip} {ip.netmask}", "no shutdown"]


def host_ip(p, device=None):
    ip, gw = _ipif(p.get("ip")), _ip(p.get("gateway"))
    if gw not in ip.network:
        raise ValidationError("gateway is not inside the host's subnet")
    plat = (device or {}).get("platform", "vpcs")
    if plat == "vpcs":
        return [f"ip {ip.ip}/{ip.network.prefixlen} {gw}"]
    ifn = str(p.get("interface") or "eth0")
    if not HOSTIF.match(ifn):
        raise ValidationError("invalid host interface name")
    return [f"sudo ip addr replace {ip.ip}/{ip.network.prefixlen} dev {ifn}", f"sudo ip route replace default via {gw}"]


# action name -> (allowed device types, builder, needs_device_arg)
ACTIONS = {
    "router_interface": (("router",), router_interface, False),
    "static_route":     (("router",), static_route, False),
    "ospf":             (("router",), ospf, False),
    "interface_admin":  (("router", "switch"), interface_admin, False),
    "vlan":             (("switch",), vlan, False),
    "access_port":      (("switch",), access_port, False),
    "trunk_port":       (("switch",), trunk_port, False),
    "svi":              (("switch",), svi, False),
    "host_ip":          (("host",), host_ip, True),
}

# Field catalogue for the dashboard form
ACTION_FORMS = {
    "router_interface": {"label": "Router: set interface IP", "fields": [
        ["interface", "Interface", "GigabitEthernet0/2"], ["ip", "IP / prefix", "192.168.10.1/24"], ["description", "Description (optional)", "LAN1"]]},
    "static_route": {"label": "Router: static route", "fields": [
        ["prefix", "Destination network", "192.168.20.0/24"], ["next_hop", "Next hop", "10.0.12.2"], ["remove", "Remove route? (true/false)", "false"]]},
    "ospf": {"label": "Router: OSPF network", "fields": [
        ["process", "Process id", "1"], ["router_id", "Router id (optional)", "1.1.1.1"], ["prefix", "Network", "192.168.10.0/24"], ["area", "Area", "0"]]},
    "interface_admin": {"label": "Router/Switch: enable or disable interface", "fields": [
        ["interface", "Interface", "GigabitEthernet0/2"], ["enabled", "Enabled? (true/false)", "true"]]},
    "vlan": {"label": "Switch: create VLAN", "fields": [["vlan_id", "VLAN id", "10"], ["name", "Name", "LAN1"]]},
    "access_port": {"label": "Switch: access port", "fields": [["interface", "Interface", "GigabitEthernet0/2"], ["vlan_id", "VLAN id", "10"]]},
    "trunk_port": {"label": "Switch: trunk port", "fields": [["interface", "Interface", "GigabitEthernet0/1"], ["allowed_vlans", "Allowed VLANs", "10,99"]]},
    "svi": {"label": "Switch: VLAN interface (SVI) IP", "fields": [["vlan_id", "VLAN id", "10"], ["ip", "IP / prefix", "192.168.10.2/24"]]},
    "host_ip": {"label": "End host: IP and gateway", "fields": [
        ["ip", "IP / prefix", "192.168.10.10/24"], ["gateway", "Gateway", "192.168.10.1"], ["interface", "Linux iface (optional)", "eth0"]]},
}


def _normalise(action, params):
    """The form posts a single OSPF network as prefix/area; the builder wants a list."""
    p = dict(params or {})
    if action == "ospf" and "networks" not in p and p.get("prefix"):
        p["networks"] = [{"prefix": p["prefix"], "area": p.get("area", 0)}]
    return p


class Automation:
    def __init__(self, repo, driver):
        self.repo, self.driver = repo, driver

    # ---- single task -------------------------------------------------------
    def build(self, device, action, params):
        if action not in ACTIONS:
            raise ValidationError(f"unknown action {action!r}")
        types, builder, needs_dev = ACTIONS[action]
        if device["device_type"] not in types:
            raise ValidationError(f"'{action}' does not apply to a {device['device_type']}")
        p = _normalise(action, params)
        if "interface" in p and device["device_type"] != "host":
            iface = self.repo.interface(device["device_id"], _iface(p["interface"]))
            if iface and iface["role"] == "mgmt":
                raise ValidationError(f"{p['interface']} is the management interface and is protected")
        cmds = builder(p, device) if needs_dev else builder(p)
        return cmds

    def run(self, device, action, params, user, dry_run=True, save=False):
        cmds = self.build(device, action, params)
        if dry_run:
            return {"device": device["hostname"], "action": action, "commands": cmds, "status": "preview", "output": ""}
        return self._execute(device, action, cmds, user, save, params)

    def _execute(self, device, action, cmds, user, save, params=None):
        try:
            out = self.driver.config(device, cmds, save=save)
            status = "success"
        except DriverError as e:
            out, status = str(e), "failed"
        self.repo.add_job(device["device_id"], action, cmds, status, out, user)
        if status == "success" and action == "interface_admin" and params:
            iface = self.repo.interface(device["device_id"], _iface(params.get("interface")))
            if iface:  # intentional shutdown => maintenance, so self-healing leaves it alone
                self.repo.set_maintenance(iface["interface_id"], not _bool(params.get("enabled")))
        return {"device": device["hostname"], "action": action, "commands": cmds, "status": status, "output": out}

    # ---- desired state (from inventory 'intended') ---------------------------
    def desired_tasks(self, device):
        want = self.repo.intended(device)
        tasks = []
        prot = {i["interface_name"] for i in self.repo.interfaces(device["device_id"]) if i["role"] == "mgmt"}
        t = device["device_type"]
        if t == "router":
            for i in want.get("interfaces", []):
                if i["name"] not in prot and i.get("ip"):
                    tasks.append(("router_interface", {"interface": i["name"], "ip": i["ip"], "description": i.get("description", "")}))
            for r in want.get("routes", []):
                tasks.append(("static_route", {"prefix": r["prefix"], "next_hop": r["next_hop"]}))
            if want.get("ospf"):
                o = want["ospf"]
                tasks.append(("ospf", {"process": o.get("process", 1), "router_id": o.get("router_id"), "networks": o["networks"]}))
        elif t == "switch":
            for v in want.get("vlans", []):
                tasks.append(("vlan", {"vlan_id": v["id"], "name": v["name"]}))
            for pt in want.get("ports", []):
                if pt["name"] in prot:
                    continue
                if pt.get("mode") == "trunk":
                    tasks.append(("trunk_port", {"interface": pt["name"], "allowed_vlans": pt.get("allowed", [])}))
                else:
                    tasks.append(("access_port", {"interface": pt["name"], "vlan_id": pt["vlan"]}))
        elif t == "host" and want.get("host"):
            tasks.append(("host_ip", dict(want["host"])))
        return tasks

    def desired(self, devices, user, dry_run=True, save=False):
        """Preview or apply every device's intended config. One combined command list per device."""
        results = []
        for d in devices:
            try:
                cmds, per = [], self.desired_tasks(d)
                for action, params in per:
                    cmds += self.build(d, action, params)
                if not cmds:
                    results.append({"device": d["hostname"], "action": "desired_state", "commands": [], "status": "nothing to do", "output": ""})
                elif dry_run:
                    results.append({"device": d["hostname"], "action": "desired_state", "commands": cmds, "status": "preview", "output": ""})
                else:
                    results.append(self._execute(d, "desired_state", cmds, user, save))
            except ValidationError as e:
                results.append({"device": d["hostname"], "action": "desired_state", "commands": [], "status": "invalid", "output": str(e)})
        return results
