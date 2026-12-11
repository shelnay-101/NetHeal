#!/usr/bin/env python3
"""Admin utilities:  python manage.py create-admin | set-password | seed [--force] | init-db"""
import argparse
import getpass
import sys

from werkzeug.security import generate_password_hash

from netheal.config import Config
from netheal.db import DB
from netheal.inventory import seed
from netheal.repo import Repo


def _password():
    pw = getpass.getpass("Password (min 12 chars): ")
    if len(pw) < 12:
        sys.exit("Password too short (minimum 12 characters).")
    if pw != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match.")
    return pw


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db")
    s = sub.add_parser("seed")
    s.add_argument("--force", action="store_true", help="upsert inventory even if devices already exist")
    for name in ("create-admin", "set-password"):
        p = sub.add_parser(name)
        p.add_argument("--username", default="admin")
    a = ap.parse_args()

    cfg = Config()
    db = DB(cfg)
    db.init_schema()
    repo = Repo(db)
    if a.cmd == "init-db":
        print("Database ready.")
    elif a.cmd == "seed":
        print(f"Seeded {seed(repo, cfg.INVENTORY, force=a.force)} device(s) from {cfg.INVENTORY}")
    elif a.cmd == "create-admin":
        if repo.user(a.username):
            sys.exit(f"User {a.username!r} already exists (use set-password).")
        repo.create_user(a.username, generate_password_hash(_password()))
        print(f"Admin {a.username!r} created.")
    elif a.cmd == "set-password":
        if not repo.user(a.username):
            sys.exit("No such user.")
        repo.set_password(a.username, generate_password_hash(_password()))
        print("Password updated.")


if __name__ == "__main__":
    main()
