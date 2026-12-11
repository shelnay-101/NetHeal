NetHeal is a Python-based network monitoring and self-healing automation system featuring device monitoring, fault detection, automated recovery, email notifications, and a Flask web dashboard. Currently under active development.

## 🚧 Project Status

**Status: In Development**

NetHeal is an ongoing personal network engineering project. The current implementation includes:

- Network device monitoring using ICMP and SSH.
- Automated network fault detection.
- Rule-based self-healing and recovery verification.
- Network automation using Python and Netmiko.
- Flask-based network monitoring dashboard.
- Email notifications for network failures and recovery events.
- GNS3 integration for network lab testing.

Additional improvements, testing, and features are still in progress.


# NetHeal – self-healing network automation & monitoring (Python · Netmiko · Flask · MySQL · GNS3)

Implements Chapter 3 of the IT Project 1 report: monitor → detect → recover → verify, six DB tables,
rules from Table 3.6, email alerts, Flask dashboard – plus network automation, live topology and admin login.

## Quick start (no GNS3 needed – simulator)
    pip install -r requirements.txt
    export NETHEAL_SIMULATE=1 NETHEAL_SECRET_KEY=$(python -c "import secrets;print(secrets.token_hex(32))")
    python manage.py create-admin          # prompts for a password (min 12 chars)
    python run.py                          # http://127.0.0.1:5000
In simulation mode the topology panel has buttons to inject faults (admin-down, link-down, device down, SSH fail,
slow, block recovery) – these reproduce report tests T2–T6.

## Real GNS3 lab
1. Build the lab from Fig 3.2 / Table 3.4; enable SSH on R1, R2, SW1, SW2 (same admin account).
2. Edit `inventory.yaml` (interface names, PC IPs, VPCS console ports). `python manage.py seed --force` re-loads it.
3. `export NET_USER=... NET_PASS=... [NET_SECRET=...]`, optionally `NETHEAL_DB=mysql` + MYSQL_* and SMTP_* / ADMIN_EMAIL.
4. `python run.py`. Run it on the monitoring host (192.168.99.100) so ping/SSH reach the management network.
   PCs: GNS3 VPCS has no SSH, so they are configured via their telnet console (`console_host` + `port`).

## What is where
| File | Role |
|---|---|
| `netheal/rules.py` | Predefined error rules (ADMIN_DOWN heal; LINK_DOWN, DEVICE_UNREACHABLE, SSH_FAILURE, HIGH_LATENCY alert-only) |
| `netheal/engine.py` | Monitoring loop, failure tracking, self-healing with verify, one email per event |
| `netheal/drivers.py` | Ping + Netmiko SSH + VPCS console (real) and an in-memory simulator |
| `netheal/automation.py` | Validated builders: router IPs, static routes, OSPF, VLANs, access/trunk ports, SVI, end-host IP; preview/apply; intended-state push |
| `netheal/app.py`, `templates/`, `static/` | Dashboard, login, live topology (SVG, 3 s refresh, draggable), automation UI, SSH console, audit |
| `netheal/db.py` | Six report tables + links, users, audit_log, automation_jobs (MySQL or SQLite) |

## Safety / security
- Admin login: hashed passwords, no default account, 5-try lockout per IP, CSRF token, HttpOnly/Strict cookies, CSP.
  Serve over HTTPS (reverse proxy) and set `NETHEAL_COOKIE_SECURE=1` beyond localhost. Default bind is 127.0.0.1.
- SSH console: read-only commands only (`show …`, `ping`, `traceroute`); everything is audited.
- Healing/automation never touch `role: mgmt` interfaces; no free-form CLI; inputs validated with `ipaddress`/regex.
- Shutting an interface via automation sets *maintenance* so the healer doesn't undo it.
- Credentials live in environment variables only.

## Tests
    pytest        # 42 tests: report cases T1–T6, rules, validation, console allow-list, auth/CSRF, topology
