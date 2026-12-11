"""Tiny database layer. Same SQL runs on MySQL (production, per report) and SQLite (quick start / tests)."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

PK_SQLITE = "INTEGER PRIMARY KEY AUTOINCREMENT"
PK_MYSQL = "INT AUTO_INCREMENT PRIMARY KEY"

# Six tables from Chapter 3 (Figure 3.3) + links, users, audit_log, automation_jobs.
SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
  device_id {PK},
  hostname VARCHAR(64) NOT NULL UNIQUE,
  ip_address VARCHAR(45) NULL,
  device_type VARCHAR(16) NOT NULL,
  platform VARCHAR(32) NOT NULL,
  port INT NOT NULL DEFAULT 22,
  console_host VARCHAR(64) NULL,
  monitored TINYINT NOT NULL DEFAULT 1,
  status VARCHAR(16) NOT NULL DEFAULT 'unknown',
  last_checked DATETIME NULL,
  pos_x FLOAT NOT NULL DEFAULT 0,
  pos_y FLOAT NOT NULL DEFAULT 0,
  intended TEXT NULL
);
CREATE TABLE IF NOT EXISTS interfaces (
  interface_id {PK},
  device_id INT NOT NULL,
  interface_name VARCHAR(64) NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'unknown',
  auto_recovery TINYINT NOT NULL DEFAULT 0,
  role VARCHAR(8) NOT NULL DEFAULT 'data',
  maintenance TINYINT NOT NULL DEFAULT 0,
  last_checked DATETIME NULL,
  UNIQUE (device_id, interface_name),
  FOREIGN KEY (device_id) REFERENCES devices(device_id)
);
CREATE TABLE IF NOT EXISTS links (
  link_id {PK},
  a_device_id INT NOT NULL,
  a_interface VARCHAR(64) NULL,
  b_device_id INT NOT NULL,
  b_interface VARCHAR(64) NULL,
  kind VARCHAR(8) NOT NULL DEFAULT 'data',
  FOREIGN KEY (a_device_id) REFERENCES devices(device_id),
  FOREIGN KEY (b_device_id) REFERENCES devices(device_id)
);
CREATE TABLE IF NOT EXISTS monitoring_logs (
  log_id {PK},
  device_id INT NOT NULL,
  device_status VARCHAR(16) NOT NULL,
  response_time FLOAT NULL,
  checked_at DATETIME NOT NULL,
  FOREIGN KEY (device_id) REFERENCES devices(device_id)
);
CREATE TABLE IF NOT EXISTS failure_events (
  failure_id {PK},
  device_id INT NOT NULL,
  interface_id INT NULL,
  failure_type VARCHAR(32) NOT NULL,
  description TEXT NULL,
  status VARCHAR(24) NOT NULL DEFAULT 'open',
  detected_at DATETIME NOT NULL,
  resolved_at DATETIME NULL,
  FOREIGN KEY (device_id) REFERENCES devices(device_id),
  FOREIGN KEY (interface_id) REFERENCES interfaces(interface_id)
);
CREATE TABLE IF NOT EXISTS recovery_logs (
  recovery_id {PK},
  failure_id INT NOT NULL,
  recovery_action VARCHAR(255) NOT NULL,
  attempt_no INT NOT NULL,
  result VARCHAR(255) NOT NULL,
  executed_at DATETIME NOT NULL,
  FOREIGN KEY (failure_id) REFERENCES failure_events(failure_id)
);
CREATE TABLE IF NOT EXISTS email_logs (
  email_id {PK},
  failure_id INT NOT NULL,
  email_type VARCHAR(32) NOT NULL,
  recipient VARCHAR(255) NOT NULL,
  delivery_status VARCHAR(255) NOT NULL,
  sent_at DATETIME NOT NULL,
  FOREIGN KEY (failure_id) REFERENCES failure_events(failure_id)
);
CREATE TABLE IF NOT EXISTS users (
  user_id {PK},
  username VARCHAR(64) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,
  created_at DATETIME NOT NULL,
  last_login DATETIME NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
  audit_id {PK},
  username VARCHAR(64) NOT NULL,
  action VARCHAR(48) NOT NULL,
  target VARCHAR(128) NULL,
  detail TEXT NULL,
  source_ip VARCHAR(45) NULL,
  created_at DATETIME NOT NULL
);
CREATE TABLE IF NOT EXISTS automation_jobs (
  job_id {PK},
  device_id INT NOT NULL,
  job_type VARCHAR(48) NOT NULL,
  commands TEXT NOT NULL,
  status VARCHAR(16) NOT NULL,
  output TEXT NULL,
  created_by VARCHAR(64) NOT NULL,
  created_at DATETIME NOT NULL,
  FOREIGN KEY (device_id) REFERENCES devices(device_id)
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _norm(v):
    return v.strftime("%Y-%m-%d %H:%M:%S") if isinstance(v, datetime) else v


class DB:
    def __init__(self, cfg):
        self.cfg = cfg
        self.mysql = cfg.DB_BACKEND == "mysql"

    # -- connection ----------------------------------------------------------
    def _connect(self):
        if self.mysql:
            import mysql.connector  # lazy: only needed in MySQL mode
            return mysql.connector.connect(
                host=self.cfg.MYSQL_HOST, port=self.cfg.MYSQL_PORT,
                user=self.cfg.MYSQL_USER, password=self.cfg.MYSQL_PASSWORD,
                database=self.cfg.MYSQL_DATABASE, connection_timeout=10)
        conn = sqlite3.connect(self.cfg.SQLITE_PATH, timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @contextmanager
    def _cursor(self):
        conn = self._connect()
        try:
            cur = conn.cursor(dictionary=True) if self.mysql else conn.cursor()
            yield cur
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _fmt(self, sql):
        return sql if self.mysql else sql.replace("%s", "?")

    # -- API -----------------------------------------------------------------
    def execute(self, sql, params=()):
        with self._cursor() as cur:
            cur.execute(self._fmt(sql), tuple(params))
            return cur.lastrowid

    def query(self, sql, params=()):
        with self._cursor() as cur:
            cur.execute(self._fmt(sql), tuple(params))
            rows = cur.fetchall()
        return [{k: _norm(v) for k, v in dict(r).items()} for r in rows]

    def one(self, sql, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def init_schema(self):
        pk = PK_MYSQL if self.mysql else PK_SQLITE
        for stmt in SCHEMA.replace("{PK}", pk).split(";"):
            if stmt.strip():
                self.execute(stmt)
