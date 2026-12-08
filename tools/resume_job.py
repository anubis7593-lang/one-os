import sys, os
sys.path.insert(0, os.environ.get("ONE_OS_ROOT", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from src import db, dispatch
rid=int(sys.argv[1])
with db.db() as c:
    dispatch.resume_dispatch(c, rid, budget_tokens=int(sys.argv[2]))
dispatch.run_dispatch(rid)
with db.db() as c:
    print(dict(c.execute("select status,error,used_tokens from dispatch_runs where id=?", (rid,)).fetchone()))
    for s in c.execute("select step,status,tokens,substr(detail,1,700) d from dispatch_steps where run_id=? order by id", (rid,)):
        print(dict(s))
