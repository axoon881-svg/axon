"""Ask a running agent to stop after its current step (same as the dashboard's Stop button).

    .\\.venv\\Scripts\\python.exe scripts\\stop_agent.py lead-finder
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from factory import db  # noqa: E402

slug = sys.argv[1]
conn = db.connect()
row = conn.execute(
    "SELECT a.id FROM agents a JOIN runs r ON r.agent_id = a.id WHERE a.slug = ? AND r.status IN ('running', 'failed') "
    "ORDER BY r.id DESC LIMIT 1", (slug,)).fetchone()
if row is None:
    raise SystemExit(f"No agent called {slug}.")
conn.execute("UPDATE agents SET status = 'stopping' WHERE id = ?", (row["id"],))
conn.commit()
db.log_action(conn, "user", "agent_stop_requested", {"agent": slug})
print(f"Asked {slug} to stop after its current step.")
