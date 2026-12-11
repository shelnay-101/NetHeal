import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from netheal.config import Config  # noqa: E402
from netheal.db import DB  # noqa: E402
from netheal.drivers import SimDriver  # noqa: E402
from netheal.engine import Engine  # noqa: E402
from netheal.inventory import seed  # noqa: E402
from netheal.notifier import Notifier  # noqa: E402
from netheal.repo import Repo  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("NETHEAL_SQLITE_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("NETHEAL_SIMULATE", "1")
    monkeypatch.setenv("NETHEAL_RECOVERY_WAIT", "0")
    cfg = Config()
    db = DB(cfg)
    db.init_schema()
    repo = Repo(db)
    seed(repo, cfg.INVENTORY)
    drv = SimDriver(repo, cfg)
    eng = Engine(cfg, repo, drv, Notifier(cfg, repo))
    return type("Env", (), dict(cfg=cfg, db=db, repo=repo, drv=drv, eng=eng))
