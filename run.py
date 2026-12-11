#!/usr/bin/env python3
"""Start the monitoring/self-healing engine and the web dashboard."""
import logging

from netheal.app import create_app
from netheal.config import Config
from netheal.db import DB
from netheal.drivers import build_driver
from netheal.engine import Engine
from netheal.inventory import seed
from netheal.notifier import Notifier
from netheal.repo import Repo


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = Config()
    db = DB(cfg)
    db.init_schema()
    repo = Repo(db)
    n = seed(repo, cfg.INVENTORY)
    if n:
        logging.info("Seeded %d devices from %s", n, cfg.INVENTORY)
    if not db.one("SELECT user_id FROM users LIMIT 1"):
        logging.warning("No admin user yet - run:  python manage.py create-admin")
    if cfg.SECRET_KEY_IS_RANDOM:
        logging.warning("NETHEAL_SECRET_KEY not set: sessions reset on every restart.")
    if cfg.SIMULATE:
        logging.warning("SIMULATION MODE: no real devices are contacted.")

    driver = build_driver(cfg, repo)
    engine = Engine(cfg, repo, driver, Notifier(cfg, repo))
    engine.start()
    app = create_app(cfg, repo, driver, engine)
    app.run(host=cfg.HOST, port=cfg.PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
