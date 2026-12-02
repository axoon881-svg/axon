"""Print a short status of the factory: businesses, agents, last runs, pending drafts, files.

    .\\.venv\\Scripts\\python.exe scripts\\status.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from factory import db  # noqa: E402

c = db.connect()
for b in c.execute("SELECT * FROM businesses"):
    print(f"Business: {b['name']}")
    for a in c.execute("SELECT * FROM agents WHERE business_id = ?", (b["id"],)):
        r = c.execute("SELECT id, status, summary FROM runs WHERE agent_id = ? ORDER BY id DESC LIMIT 1", (a["id"],)).fetchone()
        last = f"#{r['id']} {r['status']}: {r['summary'].splitlines()[0][:90] if r['summary'] else ''}" if r else "never run"
        print(f"  {a['name']:<18} [{a['status']}]  last run {last}")
print("Approvals:", dict(c.execute("SELECT status, COUNT(*) FROM approvals GROUP BY status").fetchall()))
print("Runs:", dict(c.execute("SELECT status, COUNT(*) FROM runs GROUP BY status").fetchall()))
print("Outputs:", c.execute("SELECT COUNT(*) FROM outputs").fetchone()[0])
