"""Apply the current draft clean-up rules (control tokens, invented contacts, repeats) to PENDING drafts.

    .\\.venv\\Scripts\\python.exe scripts\\tidy_drafts.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from factory import db, workflows  # noqa: E402
from factory.config import BUSINESSES_DIR  # noqa: E402

conn = db.connect()
changed = 0
for row in conn.execute("SELECT id, payload FROM approvals WHERE status = 'pending'").fetchall():
    p = json.loads(row["payload"])
    clean = workflows.tidy_reply(p["body"], p.get("context", "") + " " + p.get("to", ""))
    if clean != p["body"]:
        p["body"] = clean
        conn.execute("UPDATE approvals SET payload = ? WHERE id = ?", (json.dumps(p, ensure_ascii=False), row["id"]))
        for f in BUSINESSES_DIR.glob(f"*/outputs/*/drafts/{row['id']:04d}_*.md"):
            head, sep, _ = f.read_text(encoding="utf-8").partition("\n---\n\n")
            f.write_text(f"{head}{sep}{clean}\n", encoding="utf-8")
        changed += 1
conn.commit()
db.log_action(conn, "factory", "drafts_tidied", {"changed": changed})
print(f"Tidied {changed} pending drafts.")
