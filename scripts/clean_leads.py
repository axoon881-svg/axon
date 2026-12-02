"""Re-check an existing leads.xlsx with the Lead Finder's current filters and remove rows that fail.
Removed rows are kept in leads-removed.xlsx, and the cleanup is written to the action log.

    .\\.venv\\Scripts\\python.exe scripts\\clean_leads.py nexora
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from openpyxl import Workbook, load_workbook  # noqa: E402

from factory import db, workflows  # noqa: E402
from factory.config import BUSINESSES_DIR  # noqa: E402

slug = sys.argv[1] if len(sys.argv) > 1 else "nexora"
folder = BUSINESSES_DIR / slug / "outputs" / "lead-finder"
path = folder / "leads.xlsx"
ws = load_workbook(path).active
rows = list(ws.iter_rows(values_only=True))
header, body = list(rows[0]), rows[1:]
keep, removed = [], []
for r in body:
    lead = dict(zip(header, r))
    v = {"company_name": lead.get("name") or "", "industry": lead.get("industry") or "", "reason_fit": lead.get("reason_fit") or ""}
    bad = workflows._is_directory(v) or workflows._is_competitor(v) or not workflows._is_candidate(lead.get("website") or "", "")
    (removed if bad else keep).append(r)

for target, data in ((path, keep), (folder / "leads-removed.xlsx", removed)):
    wb = Workbook()
    out = wb.active
    out.title = "leads"
    out.append(header)
    for r in data:
        out.append(list(r))
    wb.save(target)
db.log_action(db.connect(), "user", "leads_cleaned", {"business": slug, "kept": len(keep),
              "removed": [r[0] for r in removed]})
print(f"Kept {len(keep)}, removed {len(removed)}: {', '.join(str(r[0]) for r in removed)}")
