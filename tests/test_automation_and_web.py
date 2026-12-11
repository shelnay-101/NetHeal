import re

import pytest
from werkzeug.security import generate_password_hash

from netheal.app import create_app, valid_console_command
from netheal.automation import Automation, ValidationError
from netheal.drivers import parse_ip_int_brief


def dev(env, name):
    return env.repo.device(hostname=name)


# ------------------------------------------------------------- automation ----
def test_router_interface_and_route_and_ospf(env):
    a = Automation(env.repo, env.drv)
    r1 = dev(env, "R1")
    assert a.build(r1, "router_interface", {"interface": "GigabitEthernet0/2", "ip": "192.168.10.1/24", "description": "LAN1"}) == [
        "interface GigabitEthernet0/2", "ip address 192.168.10.1 255.255.255.0", "description LAN1", "no shutdown"]
    assert a.build(r1, "static_route", {"prefix": "192.168.20.0/24", "next_hop": "10.0.12.2"}) == ["ip route 192.168.20.0 255.255.255.0 10.0.12.2"]
    assert a.build(r1, "static_route", {"prefix": "192.168.20.0/24", "next_hop": "10.0.12.2", "remove": "true"})[0].startswith("no ip route")
    assert a.build(r1, "ospf", {"process": 1, "router_id": "1.1.1.1", "prefix": "10.0.12.0/30", "area": 0}) == [
        "router ospf 1", "router-id 1.1.1.1", "network 10.0.12.0 0.0.0.3 area 0"]


def test_switch_and_host(env):
    a = Automation(env.repo, env.drv)
    sw = dev(env, "SW1")
    assert a.build(sw, "vlan", {"vlan_id": 10, "name": "LAN1"}) == ["vlan 10", "name LAN1"]
    assert "switchport access vlan 10" in a.build(sw, "access_port", {"interface": "GigabitEthernet0/2", "vlan_id": 10})
    assert "switchport trunk allowed vlan 10,99" in a.build(sw, "trunk_port", {"interface": "GigabitEthernet0/1", "allowed_vlans": "10, 99"})
    assert a.build(dev(env, "PC1"), "host_ip", {"ip": "192.168.10.10/24", "gateway": "192.168.10.1"}) == ["ip 192.168.10.10/24 192.168.10.1"]


@pytest.mark.parametrize("action,params,host", [
    ("router_interface", {"interface": "Gi0/1; reload", "ip": "10.0.0.1/24"}, "R1"),
    ("router_interface", {"interface": "GigabitEthernet0/1", "ip": "10.0.0.1"}, "R1"),
    ("router_interface", {"interface": "GigabitEthernet0/1", "ip": "10.0.0.1/24", "description": "x\nreload"}, "R1"),
    ("static_route", {"prefix": "10.0.0.5/24", "next_hop": "1.1.1.1"}, "R1"),
    ("vlan", {"vlan_id": 5000, "name": "x"}, "SW1"),
    ("vlan", {"vlan_id": 10, "name": "bad name!"}, "SW1"),
    ("vlan", {"vlan_id": 10, "name": "ok"}, "R1"),                      # wrong device type
    ("host_ip", {"ip": "192.168.10.10/24", "gateway": "172.16.0.1"}, "PC1"),
    ("interface_admin", {"interface": "GigabitEthernet0/0", "enabled": "false"}, "R1"),   # mgmt protected
    ("nuke", {}, "R1"),
])
def test_bad_input_rejected(env, action, params, host):
    with pytest.raises(ValidationError):
        Automation(env.repo, env.drv).build(dev(env, host), action, params)


def test_shutdown_via_automation_sets_maintenance_so_healer_leaves_it(env):
    a = Automation(env.repo, env.drv)
    r1 = dev(env, "R1")
    res = a.run(r1, "interface_admin", {"interface": "GigabitEthernet0/2", "enabled": "false"}, "admin", dry_run=False)
    assert res["status"] == "success"
    env.eng.run_cycle()
    assert env.repo.recent_failures() == []
    assert env.drv.if_state[("R1", "GigabitEthernet0/2")] == "admin_down"


def test_desired_state_skips_mgmt_interfaces(env):
    a = Automation(env.repo, env.drv)
    res = {r["device"]: r for r in a.desired(env.repo.devices(monitored_only=True), "admin", dry_run=True)}
    r1 = "\n".join(res["R1"]["commands"])
    assert "GigabitEthernet0/0" not in r1 and "router ospf 1" in r1 and "ip address 10.0.12.1 255.255.255.252" in r1
    assert "vlan 10" in "\n".join(res["SW1"]["commands"])
    assert res["PC2"]["commands"] == ["ip 192.168.20.10/24 192.168.20.1"]


def test_parse_ip_int_brief():
    txt = """Interface              IP-Address      OK? Method Status                Protocol
GigabitEthernet0/0     192.168.99.1    YES manual up                    up
GigabitEthernet0/1     10.0.12.1       YES manual administratively down down
GigabitEthernet0/2     unassigned      YES unset  down                  down
GigabitEthernet0/3     unassigned      YES unset  up                    down"""
    assert [(i["name"], i["status"]) for i in parse_ip_int_brief(txt)] == [
        ("GigabitEthernet0/0", "up"), ("GigabitEthernet0/1", "admin_down"), ("GigabitEthernet0/2", "down"), ("GigabitEthernet0/3", "down")]


@pytest.mark.parametrize("cmd,ok", [
    ("show ip interface brief", True), ("show ip route | include 10.0", True), ("ping 10.0.12.2", True),
    ("traceroute 192.168.20.10", True), ("show run | redirect flash:x", False), ("configure terminal", False),
    ("reload", False), ("show ip route; reload", False), ("show version | include a | include b", False),
    ("ping 10.0.12.2 repeat 100000", False), ("ping 999.1.1.1", False), ("show\nreload", False)])
def test_console_allowlist(cmd, ok):
    assert valid_console_command(cmd) is ok


# ------------------------------------------------------------------- web ----
@pytest.fixture
def client(env):
    env.repo.create_user("admin", generate_password_hash("correct horse battery"))
    app = create_app(env.cfg, env.repo, env.drv, env.eng)
    app.testing = True
    return app.test_client()


def login(c, pw="correct horse battery"):
    return c.post("/login", data={"username": "admin", "password": pw})


def csrf(c):
    html = c.get("/").get_data(as_text=True)
    return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)


def test_auth_required(client):
    assert client.get("/").status_code == 302
    assert client.get("/api/state").status_code == 401
    assert client.post("/api/console", json={}).status_code in (401, 403)


def test_login_wrong_password_and_lockout(client):
    for _ in range(5):
        assert login(client, "wrong").status_code == 401
    assert login(client).status_code == 429          # even the right password is blocked for a while


def test_state_console_and_csrf(client, env):
    assert login(client).status_code == 302
    env.eng.run_cycle()
    tok = csrf(client)
    st = client.get("/api/state").get_json()
    assert st["summary"]["devices_total"] == 6 and len(st["topology"]["links"]) == 10
    assert client.post("/api/console", json={"device": "R1", "command": "show ip interface brief"}).status_code == 403   # no token
    h = {"X-CSRF-Token": tok}
    r = client.post("/api/console", json={"device": "R1", "command": "show ip interface brief"}, headers=h).get_json()
    assert r["ok"] and "GigabitEthernet0/1" in r["output"]
    assert client.post("/api/console", json={"device": "R1", "command": "reload"}, headers=h).status_code == 422
    assert client.post("/api/console", json={"device": "PC1", "command": "show ip"}, headers=h).status_code == 400
    audit = [a["action"] for a in env.repo.recent_audit()]
    assert "console" in audit and "console_rejected" in audit and "login" in audit


def test_topology_reflects_failure_live(client, env):
    login(client)
    h = {"X-CSRF-Token": csrf(client)}
    client.post("/api/sim/inject", json={"device": "R1", "kind": "device_down"}, headers=h)
    env.eng.run_cycle()
    topo = client.get("/api/state").get_json()["topology"]
    r1 = next(n for n in topo["nodes"] if n["hostname"] == "R1")
    assert r1["status"] == "down" and r1["open_failures"] == 1
    assert {l["status"] for l in topo["links"] if r1["id"] in (l["a"], l["b"])} == {"down"}


def test_automation_endpoint_preview_then_apply(client, env):
    login(client)
    h = {"X-CSRF-Token": csrf(client)}
    body = {"device": "R1", "action": "static_route", "params": {"prefix": "192.168.20.0/24", "next_hop": "10.0.12.2"}}
    p = client.post("/api/automation/run", json=body, headers=h).get_json()["results"][0]
    assert p["status"] == "preview" and env.drv.applied == {}
    a = client.post("/api/automation/run", json={**body, "apply": True}, headers=h).get_json()["results"][0]
    assert a["status"] == "success" and env.drv.applied["R1"] == p["commands"]
    bad = client.post("/api/automation/run", json={**body, "params": {"prefix": "x", "next_hop": "y"}}, headers=h)
    assert bad.status_code == 422
