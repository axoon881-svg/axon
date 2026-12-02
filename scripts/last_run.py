"""Show the latest run of an agent with every step it took.

    .\\.venv\\Scripts\\python.exe scripts\\last_run.py lead-finder
"""
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
from factory import db  # noqa: E402

slug = sys.argv[1] if len(sys.argv) > 1 else "lead-finder"
conn = db.connect()
run = conn.execute(
    "SELECT r.* FROM runs r JOIN agents a ON a.id = r.agent_id WHERE a.slug = ? ORDER BY r.id DESC LIMIT 1", (slug,)
).fetchone()
if run is None:
    print(f"No runs for {slug}.")
    raise SystemExit(0)
print(f"Run #{run['id']} {run['status']}  {run['started_at']} -> {run['finished_at']}")
print(f"Summary:\n{run['summary']}\n")
for s in conn.execute("SELECT * FROM action_log WHERE json_extract(detail, '$.run_id') = ? ORDER BY id", (run["id"],)):
    print(s["ts"][11:19], s["action"], s["detail"][:220])
for o in conn.execute("SELECT kind, path FROM outputs WHERE run_id = ?", (run["id"],)):
    print("output:", o["kind"], o["path"])
