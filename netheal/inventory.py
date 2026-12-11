"""Load devices / interfaces / links / intended config from inventory.yaml into the database."""
import json

import yaml

from .db import utcnow


def seed(repo, path, force=False):
    """Insert inventory into an empty DB (or upsert with force=True). Returns number of devices."""
    db = repo.db
    with open(path, encoding="utf-8") as fh:
        inv = yaml.safe_load(fh) or {}
    if db.one("SELECT device_id FROM devices LIMIT 1") and not force:
        return 0
    ids = {}
    for d in inv.get("devices", []):
        existing = repo.device(hostname=d["hostname"])
        vals = (d.get("ip"), d["type"], d.get("platform", "cisco_ios"), int(d.get("port", 22)),
                d.get("console_host"), 1 if d.get("monitored", True) else 0,
                float(d.get("pos", [0, 0])[0]), float(d.get("pos", [0, 0])[1]),
                json.dumps(d.get("intended") or {}))
        if existing:
            db.execute("UPDATE devices SET ip_address=%s, device_type=%s, platform=%s, port=%s, console_host=%s, "
                       "monitored=%s, pos_x=%s, pos_y=%s, intended=%s WHERE device_id=%s", vals + (existing["device_id"],))
            ids[d["hostname"]] = existing["device_id"]
        else:
            ids[d["hostname"]] = db.execute(
                "INSERT INTO devices (hostname, ip_address, device_type, platform, port, console_host, monitored, "
                "pos_x, pos_y, intended, status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (d["hostname"],) + vals + ("unmanaged" if not d.get("monitored", True) else "unknown",))
        for i in d.get("interfaces", []):
            role = i.get("role", "data")
            auto = 0 if role == "mgmt" else (1 if i.get("auto_recovery", False) else 0)
            if repo.interface(ids[d["hostname"]], i["name"]):
                db.execute("UPDATE interfaces SET auto_recovery=%s, role=%s WHERE device_id=%s AND interface_name=%s",
                           (auto, role, ids[d["hostname"]], i["name"]))
            else:
                db.execute("INSERT INTO interfaces (device_id, interface_name, status, auto_recovery, role) "
                           "VALUES (%s,%s,'unknown',%s,%s)", (ids[d["hostname"]], i["name"], auto, role))
    if force:
        db.execute("DELETE FROM links")
    for l in inv.get("links", []):
        db.execute("INSERT INTO links (a_device_id, a_interface, b_device_id, b_interface, kind) VALUES (%s,%s,%s,%s,%s)",
                   (ids[l["a"]], l.get("a_if"), ids[l["b"]], l.get("b_if"), l.get("kind", "data")))
    return len(ids)
