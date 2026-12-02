"""Prepare to redo an agent's run: retire its still-pending drafts as 'superseded' and archive its outputs,
so the next run starts fresh. Inbox messages it handled go back to the inbox.

    .\\.venv\\Scripts\\python.exe scripts\\redo_run.py <run_id> "reason"
"""
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from factory import db  # noqa: E402
from factory.config import BUSINESSES_DIR  # noqa: E402

run_id = int(sys.argv[1])
reason = sys.argv[2] if len(sys.argv) > 2 else "redone"
conn = db.connect()
row = conn.execute("""SELECT a.slug AS agent, b.slug AS business FROM runs r JOIN agents a ON a.id = r.agent_id
                      JOIN businesses b ON b.id = a.business_id WHERE r.id = ?""", (run_id,)).fetchone()
n = db.supersede_approvals(conn, run_id, reason)
out = BUSINESSES_DIR / row["business"] / "outputs" / row["agent"]
archive = out / "archive" / f"run-{run_id}"
moved = 0
for sub in ("documents", "drafts"):
    src = out / sub
    if src.exists():
        archive.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(archive / sub))
        moved += 1
returned = 0
if row["agent"] == "inbox-assistant":
    inbox = BUSINESSES_DIR / row["business"] / "inbox"
    for f in (inbox / "done").glob("*"):
        f.replace(inbox / f.name)
        returned += 1
print(f"Run #{run_id} ({row['agent']}): {n} drafts superseded, {moved} folders archived, {returned} inbox messages returned.")
