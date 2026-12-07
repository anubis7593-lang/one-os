"""Pytest collection guard: bind the test DB before any test module import.

Root cause (2026-12-06, v92 deploy accident): src/db.py binds ONE_DB at
import time, so whichever test module pytest imports first decides the
DB for the whole process. Most modules import src without setting
ONE_DB, so a full-suite run on the service host silently bound the
live data/one.db and wrote test fixtures into production (deleted the
real iteration record 234, created fake record 238).

This conftest is imported before any test module in this directory, so
it wins the binding race:
  - ONE_DB unset -> point it at a fresh temp DB (never the live one).
  - ONE_DB set to the production service DB -> refuse loudly, run nothing.
  - ONE_DB set to anything else (e.g. an isolation instance) -> leave it.
No src import happens here, so nothing binds before the env is fixed.
The budget file is derived from the DB path (db.py: DB.parent), so
fixing ONE_DB fixes the budget binding too.
"""
import os
import tempfile
from pathlib import Path

_PROD_DB = "/root/one-os/data/one.db"


def _resolve(p):
    try:
        return str(Path(p).expanduser().resolve())
    except Exception:
        return str(p)


if not os.environ.get("ONE_DB"):
    _tmp = Path(tempfile.mkdtemp(prefix="oneos-test-db-"))
    os.environ["ONE_DB"] = str(_tmp / "one.db")
    # Remove the temp DB dir when the test process exits. Before this every
    # run left ~70 MB behind; 53 leftovers filled the disk to 97% (2026-12-07).
    import atexit, shutil
    atexit.register(shutil.rmtree, str(_tmp), True)
    # fused/room4_enforce derives its budget file, changelog and history
    # from ONE_DB's directory, so the temp DB isolates those too.
elif _resolve(os.environ["ONE_DB"]) == _resolve(_PROD_DB):
    raise RuntimeError(
        "refusing to run tests against the live service DB: ONE_DB=%s. "
        "Unset ONE_DB for a temp DB, or point it at an isolation instance."
        % os.environ["ONE_DB"])
