"""Re-apply a template's agent settings to an existing business, KEEPING the owner's current approvals.

    .\\.venv\\Scripts\\python.exe scripts\\refresh_template.py nexora

Only agents that were already approved stay approved; nothing new gets approved by this script.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from factory import db, designer, generator, intake, templates  # noqa: E402

name = sys.argv[1] if len(sys.argv) > 1 else "nexora"
slug = intake.slugify(templates.load(name)["business"]["name"])
conn = db.connect()
approved = {a["slug"] for a in designer.load_proposal(slug) if a.get("approved")}
agents = templates.agents(templates.load(name))
for a in agents:
    a["approved"] = a["slug"] in approved
designer.save_proposal(conn, slug, agents)
for p in generator.generate(conn, slug):
    print("Regenerated", p.parent.name)
print("Kept approvals:", ", ".join(sorted(approved)) or "none")
