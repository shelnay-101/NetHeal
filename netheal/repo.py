"""All SQL used by the app, in one place."""
import json

from .db import utcnow


class Repo:
    def __init__(self, db):
        self.db = db

    # ---- devices / interfaces / links -------------------------------------
    def devices(self, monitored_only=False):
        sql = "SELECT * FROM devices"
        if monitored_only:
            sql += " WHERE monitored = 1"
        return self.db.query(sql + " ORDER BY device_id")

    def device(self, device_id=None, hostname=None):
        if device_id is not None:
            return self.db.one("SELECT * FROM devices WHERE device_id=%s", (device_id,))
        return self.db.one("SELECT * FROM devices WHERE hostname=%s", (hostname,))

    def interfaces(self, device_id=None):
        if device_id is None:
            return self.db.query("SELECT * FROM interfaces ORDER BY device_id, interface_id")
        return self.db.query("SELECT * FROM interfaces WHERE device_id=%s ORDER BY interface_id", (device_id,))

    def interface(self, device_id, name):
        return self.db.one("SELECT * FROM interfaces WHERE device_id=%s AND interface_name=%s", (device_id, name))

    def interface_by_id(self, interface_id):
        return self.db.one("SELECT * FROM interfaces WHERE interface_id=%s", (interface_id,))

    def links(self):
        return self.db.query("SELECT * FROM links ORDER BY link_id")

    def set_device_status(self, device_id, status):
        self.db.execute("UPDATE devices SET status=%s, last_checked=%s WHERE device_id=%s",
                        (status, utcnow(), device_id))

    def set_interface_status(self, interface_id, status):
        self.db.execute("UPDATE interfaces SET status=%s, last_checked=%s WHERE interface_id=%s",
                        (status, utcnow(), interface_id))

    def set_maintenance(self, interface_id, enabled):
        self.db.execute("UPDATE interfaces SET maintenance=%s WHERE interface_id=%s",
                        (1 if enabled else 0, interface_id))

    def set_position(self, device_id, x, y):
        self.db.execute("UPDATE devices SET pos_x=%s, pos_y=%s WHERE device_id=%s", (x, y, device_id))

    def intended(self, device):
        try:
            return json.loads(device.get("intended") or "{}")
        except ValueError:
            return {}

    # ---- monitoring ------------------------------------------------------
    def add_monitoring_log(self, device_id, status, rtt):
        self.db.execute(
            "INSERT INTO monitoring_logs (device_id, device_status, response_time, checked_at) VALUES (%s,%s,%s,%s)",
            (device_id, status, rtt, utcnow()))

    def prune(self, days):
        from datetime import datetime, timedelta, timezone
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        self.db.execute("DELETE FROM monitoring_logs WHERE checked_at < %s", (cutoff,))

    # ---- failures --------------------------------------------------------
    _FAIL_SELECT = (
        "SELECT f.*, d.hostname, i.interface_name FROM failure_events f "
        "JOIN devices d ON d.device_id=f.device_id "
        "LEFT JOIN interfaces i ON i.interface_id=f.interface_id ")

    def unresolved_failures(self, device_id):
        return self.db.query(self._FAIL_SELECT + "WHERE f.device_id=%s AND f.status <> 'resolved'", (device_id,))

    def recent_failures(self, limit=50):
        return self.db.query(self._FAIL_SELECT + "ORDER BY f.failure_id DESC LIMIT %s", (limit,))

    def create_failure(self, device_id, interface_id, ftype, description, status="open"):
        return self.db.execute(
            "INSERT INTO failure_events (device_id, interface_id, failure_type, description, status, detected_at) "
            "VALUES (%s,%s,%s,%s,%s,%s)", (device_id, interface_id, ftype, description, status, utcnow()))

    def set_failure_status(self, failure_id, status):
        resolved = utcnow() if status == "resolved" else None
        self.db.execute("UPDATE failure_events SET status=%s, resolved_at=%s WHERE failure_id=%s",
                        (status, resolved, failure_id))

    def failure(self, failure_id):
        return self.db.one(self._FAIL_SELECT + "WHERE f.failure_id=%s", (failure_id,))

    # ---- recovery / email -------------------------------------------------
    def add_recovery_log(self, failure_id, action, attempt, result):
        self.db.execute(
            "INSERT INTO recovery_logs (failure_id, recovery_action, attempt_no, result, executed_at) "
            "VALUES (%s,%s,%s,%s,%s)", (failure_id, action[:255], attempt, result[:255], utcnow()))

    def recent_recoveries(self, limit=50):
        return self.db.query(
            "SELECT r.*, d.hostname, f.failure_type, i.interface_name FROM recovery_logs r "
            "JOIN failure_events f ON f.failure_id=r.failure_id JOIN devices d ON d.device_id=f.device_id "
            "LEFT JOIN interfaces i ON i.interface_id=f.interface_id ORDER BY r.recovery_id DESC LIMIT %s", (limit,))

    def add_email_log(self, failure_id, email_type, recipient, status):
        self.db.execute(
            "INSERT INTO email_logs (failure_id, email_type, recipient, delivery_status, sent_at) "
            "VALUES (%s,%s,%s,%s,%s)", (failure_id, email_type, recipient, status[:255], utcnow()))

    def email_sent(self, failure_id, email_type):
        return self.db.one("SELECT email_id FROM email_logs WHERE failure_id=%s AND email_type=%s",
                           (failure_id, email_type)) is not None

    def recent_emails(self, limit=50):
        return self.db.query(
            "SELECT e.*, f.failure_type, d.hostname FROM email_logs e "
            "JOIN failure_events f ON f.failure_id=e.failure_id JOIN devices d ON d.device_id=f.device_id "
            "ORDER BY e.email_id DESC LIMIT %s", (limit,))

    # ---- users / audit / jobs -------------------------------------------
    def user(self, username):
        return self.db.one("SELECT * FROM users WHERE username=%s", (username,))

    def create_user(self, username, password_hash):
        self.db.execute("INSERT INTO users (username, password_hash, created_at) VALUES (%s,%s,%s)",
                        (username, password_hash, utcnow()))

    def set_password(self, username, password_hash):
        self.db.execute("UPDATE users SET password_hash=%s WHERE username=%s", (password_hash, username))

    def touch_login(self, username):
        self.db.execute("UPDATE users SET last_login=%s WHERE username=%s", (utcnow(), username))

    def audit(self, user, action, target="", detail="", ip=""):
        self.db.execute(
            "INSERT INTO audit_log (username, action, target, detail, source_ip, created_at) VALUES (%s,%s,%s,%s,%s,%s)",
            (user or "-", action, (target or "")[:128], (detail or "")[:2000], ip or "", utcnow()))

    def recent_audit(self, limit=100):
        return self.db.query("SELECT * FROM audit_log ORDER BY audit_id DESC LIMIT %s", (limit,))

    def add_job(self, device_id, job_type, commands, status, output, user):
        return self.db.execute(
            "INSERT INTO automation_jobs (device_id, job_type, commands, status, output, created_by, created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (device_id, job_type, "\n".join(commands), status, (output or "")[:8000], user, utcnow()))

    def recent_jobs(self, limit=30):
        return self.db.query(
            "SELECT j.*, d.hostname FROM automation_jobs j JOIN devices d ON d.device_id=j.device_id "
            "ORDER BY j.job_id DESC LIMIT %s", (limit,))
