import sys, os, sqlite3
sys.path.insert(0, os.environ.get("ONE_OS_ROOT", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from src import db, dispatch
db.init()   # production migrates at startup; do the same here
instr = open(sys.argv[1]).read()
with db.db() as c:
    rid, pid, tpl = dispatch.create_dispatch(c, instr, template="自主执行", budget_tokens=int(sys.argv[2]))
print("run", rid, "project", pid, flush=True)
dispatch.run_dispatch(rid)
with db.db() as c:
    r = c.execute("select status,error,used_tokens from dispatch_runs where id=?", (rid,)).fetchone()
    print(dict(r))
    for s in c.execute("select step,status,tokens,substr(detail,1,300) d from dispatch_steps where run_id=? order by id", (rid,)):
        print(dict(s))
