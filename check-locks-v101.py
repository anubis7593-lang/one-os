"""Six-locks check for the v101 candidate (inst-v101) vs production v100.

Compares base /root/one-os/src (production v100) against build
/root/inst-v101/src (v101 candidate) using evolution.check_repair_locks.
Then a negative control: a tampered copy with a budget-cap line
added must FAIL the check (proves the checker actually catches
violations).
"""
import json, shutil, sys
from pathlib import Path
sys.path.insert(0, '/root/inst-v101')
from src.evolution import check_repair_locks

res = check_repair_locks('/root/one-os/src', '/root/inst-v101/src')
print('LOCKS-CHECK pass:', res['pass'])
print('violations:', json.dumps(res['violations'], ensure_ascii=False, indent=2))

# Negative control: tampered copy with a budget-cap line added.
tamper = Path('/tmp/locks-negctrl-v101')
if tamper.exists():
    shutil.rmtree(tamper)
shutil.copytree('/root/inst-v101/src', tamper, ignore=shutil.ignore_patterns('__pycache__'))
d = tamper / 'dispatch.py'
d.write_text(d.read_text(encoding='utf-8') + '\nMAX_BUDGET_TOKENS = 999999\n', encoding='utf-8')
res2 = check_repair_locks('/root/one-os/src', str(tamper))
print('NEGCTRL pass:', res2['pass'])
print('negctrl violations:', json.dumps(res2['violations'], ensure_ascii=False, indent=2))
