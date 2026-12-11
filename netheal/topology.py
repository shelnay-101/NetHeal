"""Build the live topology graph (nodes + links with status) from the database."""


def _end_state(dev, iface_name, iface_by_key):
    """Status of one end of a link: 'up' | 'down' | 'admin_down' | None (unknown / unmanaged)."""
    if dev["status"] == "down":
        return "down"
    if iface_name:
        row = iface_by_key.get((dev["device_id"], iface_name))
        if row and row["status"] in ("up", "down", "admin_down"):
            return row["status"]
        return None
    return "up" if dev["status"] == "up" else None


def build(repo):
    devices = repo.devices()
    by_id = {d["device_id"]: d for d in devices}
    ifaces = repo.interfaces()
    by_key = {(i["device_id"], i["interface_name"]): i for i in ifaces}
    open_f = {}
    for f in repo.db.query("SELECT device_id, COUNT(*) AS n FROM failure_events WHERE status <> 'resolved' GROUP BY device_id"):
        open_f[f["device_id"]] = f["n"]

    nodes = []
    for d in devices:
        nodes.append({
            "id": d["device_id"], "hostname": d["hostname"], "ip": d["ip_address"], "type": d["device_type"],
            "status": "up" if d["platform"] == "local" else d["status"], "x": d["pos_x"], "y": d["pos_y"],
            "open_failures": open_f.get(d["device_id"], 0), "monitored": bool(d["monitored"]),
            "interfaces": [{"id": i["interface_id"], "name": i["interface_name"], "status": i["status"],
                            "auto_recovery": bool(i["auto_recovery"]), "role": i["role"],
                            "maintenance": bool(i["maintenance"])} for i in ifaces if i["device_id"] == d["device_id"]],
        })

    links = []
    for l in repo.links():
        a, b = by_id[l["a_device_id"]], by_id[l["b_device_id"]]
        states = [s for s in (_end_state(a, l["a_interface"], by_key), _end_state(b, l["b_interface"], by_key)) if s]
        if "down" in states:
            st = "down"
        elif "admin_down" in states:
            st = "admin_down"
        elif states:
            st = "up"
        else:
            st = "unknown"
        links.append({"id": l["link_id"], "a": a["device_id"], "a_if": l["a_interface"],
                      "b": b["device_id"], "b_if": l["b_interface"], "kind": l["kind"], "status": st})
    return {"nodes": nodes, "links": links}
