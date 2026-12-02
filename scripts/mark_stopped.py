"""Mark a run that was killed from outside (closed window, Ctrl+C) as stopped, and free its agent.

    .\\.venv\\Scripts\\python.exe scripts\\mark_stopped.py <run_id> "reason"
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from factory import db  # noqa: E402

run_id = int(sys.argv[1])
reason = sys.argv[2] if len(sys.argv) > 2 else "Stopped manually."
conn = db.connect()
row = conn.execute("SELECT agent_id, status FROM runs WHERE id = ?", (run_id,)).fetchone()
if row is None:
    raise SystemExit(f"No run #{run_id}")
if row["status"] == "running":
    conn.execute("UPDATE runs SET status = 'stopped', finished_at = ?, summary = ? WHERE id = ?", (db.now(), reason, run_id))
conn.execute("UPDATE agents SET status = 'stopped' WHERE id = ?", (row["agent_id"],))
conn.commit()
db.log_action(conn, "user", "run_stopped_manually", {"run_id": run_id, "reason": reason})
print(f"Run #{run_id} marked stopped.")
