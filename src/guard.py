"""Protected files (2026-12-08). Independent of engine.py on purpose.

These files enforce the owner's locks (budget, keys, core permissions, top
control, e-stop, independent release gate) or decide what gets released.
A self-improvement job may not change them; release.stage() refuses any patch
that touches one, using THIS list (which a patch cannot change, because this
file is itself protected). engine.py is NOT in the list: 1号 must be able to
repair its own engine; the staging test suite, the lock-value rules in
evolution.py, and the independent reviewer still gate every such change.

Changing a protected file needs an operator release
(`python -m src.release <patch> --operator-override-locks "<reason>"`),
which records the reason in data/releases.jsonl.
"""

LOCKED_PATHS = (
    "fused/room4_enforce.py",   # budget file, reservations, audit
    "fused/fused_gates.py",     # permission gate
    ".env",                     # keys
    "src/guard.py",             # this list
    "src/release.py",           # independent release gate
    "src/autonomy.py",          # decides releases and automatic rollback
    "src/gateway.py",           # budget + e-stop pre-check before every model call
    "src/evolution.py",         # lock-value rules (check_repair_locks)
)


def is_locked(path):
    p = (path or "").strip()
    while p.startswith("./"):
        p = p[2:]
    return any(p == lp or p.startswith(lp.rstrip("/") + "/") for lp in LOCKED_PATHS)
