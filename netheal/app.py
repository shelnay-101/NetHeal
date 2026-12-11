"""Flask dashboard: admin login, live topology, automation, device SSH console."""
from __future__ import annotations

import hmac
import re
import secrets
import time
from datetime import timedelta
from functools import wraps

from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from . import rules as R
from . import topology
from .automation import ACTION_FORMS, ACTIONS, Automation, ValidationError
from .drivers import DriverError

DUMMY_HASH = generate_password_hash("not-a-real-password")
# Plain spaces only (never \s): a newline in a command would be a second command on the device.
SHOW_RE = re.compile(r"show +[A-Za-z0-9 \-_./:,]{1,100}", re.I)
PIPE_RE = re.compile(r" *(include|exclude|begin|section) +[A-Za-z0-9 \-_./:,]{1,60}", re.I)
PING_RE = re.compile(r"(ping|traceroute) +\d{1,3}(\.\d{1,3}){3}", re.I)


def valid_console_command(cmd: str):
    """Read-only commands only: 'show ...' (+ output filters), 'ping A.B.C.D', 'traceroute A.B.C.D'."""
    cmd = (cmd or "").strip()
    if len(cmd) > 160 or not cmd.isascii() or not cmd.isprintable():
        return False
    if PING_RE.fullmatch(cmd):
        return all(0 <= int(o) <= 255 for o in cmd.split()[1].split("."))
    head, *pipes = cmd.split("|")
    return bool(SHOW_RE.fullmatch(head.strip())) and len(pipes) <= 1 and all(PIPE_RE.fullmatch(p) for p in pipes)


def create_app(cfg, repo, driver, engine, notifier=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=cfg.SECRET_KEY, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=cfg.COOKIE_SECURE, PERMANENT_SESSION_LIFETIME=timedelta(hours=cfg.SESSION_HOURS),
        MAX_CONTENT_LENGTH=64 * 1024)
    auto = Automation(repo, driver)
    fails: dict[str, list[float]] = {}

    # ------------------------------------------------------------- security
    @app.after_request
    def headers(resp):
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.before_request
    def csrf_protect():
        if request.method in ("POST", "PUT", "DELETE") and request.endpoint != "login":
            sent = request.headers.get("X-CSRF-Token", "")
            if not session.get("csrf") or not hmac.compare_digest(sent, session["csrf"]):
                abort(403)

    def who():
        return session.get("user", "-")

    def ip():
        return request.remote_addr or ""

    def login_required(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if not session.get("user"):
                if request.path.startswith("/api/"):
                    return jsonify(error="not authenticated"), 401
                return redirect(url_for("login"))
            return fn(*a, **kw)
        return wrapper

    def bad(msg, code=400):
        return jsonify(error=msg), code

    # ---------------------------------------------------------------- auth
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            return render_template("login.html", error=None)
        now = time.time()
        key = ip()
        fails[key] = [t for t in fails.get(key, []) if now - t < 300]
        if len(fails[key]) >= 5:
            repo.audit(request.form.get("username"), "login_blocked", "", "too many attempts", ip())
            return render_template("login.html", error="Too many attempts. Wait 5 minutes."), 429
        username = (request.form.get("username") or "").strip()[:64]
        user = repo.user(username)
        ok = check_password_hash(user["password_hash"] if user else DUMMY_HASH, request.form.get("password") or "")
        if not (user and ok):
            fails[key].append(now)
            repo.audit(username, "login_failed", "", "", ip())
            return render_template("login.html", error="Invalid username or password."), 401
        session.clear()
        session.permanent = True
        session["user"] = username
        session["csrf"] = secrets.token_urlsafe(32)
        fails.pop(key, None)
        repo.touch_login(username)
        repo.audit(username, "login", "", "", ip())
        return redirect(url_for("index"))

    @app.post("/logout")
    @login_required
    def logout():
        repo.audit(who(), "logout", "", "", ip())
        session.clear()
        return redirect(url_for("login"))

    # ----------------------------------------------------------------- pages
    @app.get("/")
    @login_required
    def index():
        forms = {k: {**v, "types": list(ACTIONS[k][0])} for k, v in ACTION_FORMS.items()}
        return render_template("dashboard.html", user=who(), csrf=session["csrf"], simulate=cfg.SIMULATE, forms=forms)

    @app.get("/healthz")
    def healthz():
        return jsonify(ok=True)

    # ------------------------------------------------------------------ state
    @app.get("/api/state")
    @login_required
    def state():
        topo = topology.build(repo)
        nodes = [n for n in topo["nodes"] if n["monitored"]]
        ifs = [i for n in nodes for i in n["interfaces"]]
        failures = repo.recent_failures(60)
        day_ago = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 86400))
        return jsonify(
            topology=topo,
            summary={
                "devices_total": len(nodes), "devices_up": sum(n["status"] == "up" for n in nodes),
                "devices_down": sum(n["status"] == "down" for n in nodes),
                "interfaces_total": len(ifs), "interfaces_up": sum(i["status"] == "up" for i in ifs),
                "open_failures": sum(f["status"] != "resolved" for f in failures),
                "healed_24h": sum(f["status"] == "resolved" and f["detected_at"] >= day_ago and
                                  f["failure_type"] == "ADMIN_DOWN" for f in failures),
            },
            failures=failures, recoveries=repo.recent_recoveries(60), emails=repo.recent_emails(60),
            jobs=repo.recent_jobs(30), audit=repo.recent_audit(60),
            rules=[{"id": r.id, "failure_type": r.failure_type, "title": r.title, "severity": r.severity,
                    "action": r.action, "commands": list(r.commands), "max_attempts": r.max_attempts,
                    "applies_to": list(r.device_types), "explanation": r.explanation} for r in R.RULES],
            engine=engine.status if engine else {}, simulate=cfg.SIMULATE,
            server_time=time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()))

    @app.post("/api/check-now")
    @login_required
    def check_now():
        if engine:
            engine.check_now()
        repo.audit(who(), "check_now", "", "", ip())
        return jsonify(ok=True)

    @app.post("/api/devices/<int:device_id>/position")
    @login_required
    def position(device_id):
        d = request.get_json(silent=True) or {}
        try:
            x, y = float(d["x"]), float(d["y"])
        except (KeyError, TypeError, ValueError):
            return bad("x and y required")
        if not (0 <= x <= 2000 and 0 <= y <= 2000) or not repo.device(device_id):
            return bad("invalid position")
        repo.set_position(device_id, x, y)
        return jsonify(ok=True)

    @app.post("/api/interfaces/<int:interface_id>/maintenance")
    @login_required
    def maintenance(interface_id):
        row = repo.interface_by_id(interface_id)
        if not row:
            return bad("unknown interface", 404)
        enabled = bool((request.get_json(silent=True) or {}).get("enabled"))
        repo.set_maintenance(interface_id, enabled)
        repo.audit(who(), "maintenance", f"{interface_id}", "on" if enabled else "off", ip())
        return jsonify(ok=True)

    # ------------------------------------------------------------- automation
    def _devices_for(d):
        if d.get("all"):
            return [x for x in repo.devices(monitored_only=True)]
        dev = repo.device(hostname=str(d.get("device", "")))
        return [dev] if dev else []

    @app.post("/api/automation/run")
    @login_required
    def automation_run():
        d = request.get_json(silent=True) or {}
        dev = repo.device(hostname=str(d.get("device", "")))
        if not dev:
            return bad("unknown device")
        dry = not bool(d.get("apply"))
        try:
            res = auto.run(dev, str(d.get("action", "")), d.get("params") or {}, who(), dry_run=dry, save=bool(d.get("save")))
        except ValidationError as e:
            return bad(str(e), 422)
        if not dry:
            repo.audit(who(), "automation_apply", dev["hostname"], f"{res['action']} -> {res['status']}\n" + "\n".join(res["commands"]), ip())
            if engine:
                engine.check_now()
        return jsonify(results=[res])

    @app.post("/api/automation/desired")
    @login_required
    def automation_desired():
        d = request.get_json(silent=True) or {}
        devs = _devices_for(d)
        if not devs:
            return bad("no devices selected")
        dry = not bool(d.get("apply"))
        res = auto.desired(devs, who(), dry_run=dry, save=bool(d.get("save")))
        if not dry:
            repo.audit(who(), "desired_apply", "all" if d.get("all") else devs[0]["hostname"],
                       "; ".join(f"{r['device']}={r['status']}" for r in res), ip())
            if engine:
                engine.check_now()
        return jsonify(results=res)

    # ---------------------------------------------------------- SSH console
    @app.post("/api/console")
    @login_required
    def console():
        d = request.get_json(silent=True) or {}
        dev = repo.device(hostname=str(d.get("device", "")))
        cmd = str(d.get("command", "")).strip()
        if not dev or dev["device_type"] not in ("router", "switch") or dev["platform"] not in R.SSH_PLATFORMS:
            return bad("device does not support the SSH console")
        if not valid_console_command(cmd):
            repo.audit(who(), "console_rejected", dev["hostname"], cmd, ip())
            return bad("Only read-only commands are allowed: 'show ...' (optionally '| include|exclude|begin|section text'), "
                       "'ping A.B.C.D', 'traceroute A.B.C.D'.", 422)
        repo.audit(who(), "console", dev["hostname"], cmd, ip())
        try:
            out = driver.show(dev, cmd)
        except DriverError as e:
            return jsonify(output=f"ERROR: {e}", ok=False)
        return jsonify(output=out, ok=True)

    # ------------------------------------------------------ simulator controls
    @app.post("/api/sim/inject")
    @login_required
    def sim_inject():
        if not cfg.SIMULATE:
            return bad("simulation mode is off", 404)
        d = request.get_json(silent=True) or {}
        dev = repo.device(hostname=str(d.get("device", "")))
        iface = d.get("interface")
        if not dev or (iface and not repo.interface(dev["device_id"], str(iface))):
            return bad("unknown device/interface")
        try:
            driver.inject(str(d.get("kind")), dev["hostname"], iface)
        except ValueError as e:
            return bad(str(e))
        repo.audit(who(), "sim_inject", dev["hostname"], f"{d.get('kind')} {iface or ''}", ip())
        if engine:
            engine.check_now()
        return jsonify(ok=True)

    @app.post("/api/sim/clear")
    @login_required
    def sim_clear():
        if not cfg.SIMULATE:
            return bad("simulation mode is off", 404)
        driver.clear()
        repo.audit(who(), "sim_clear", "", "", ip())
        if engine:
            engine.check_now()
        return jsonify(ok=True)

    return app
