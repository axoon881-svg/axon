"""Spreadsheet export: save rows to an .xlsx file (plus a .csv copy) in the agent's output folder."""
from __future__ import annotations

import csv
import json
import re
from typing import Any

from openpyxl import Workbook, load_workbook

NAME = "spreadsheet_export"
MAX_ROWS = 1000

DEFINITION = {
    "name": "spreadsheet_export",
    "description": "Save rows of results to a spreadsheet (.xlsx, plus a .csv copy) in your output folder. "
    "With mode 'append', rows are added to an existing file with the same columns.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "filename": {"type": "string", "description": "File name without folder, e.g. 'leads'"},
            "columns": {"type": "array", "items": {"type": "string"}},
            "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
            "mode": {"type": "string", "enum": ["append", "overwrite"]},
        },
        "required": ["filename", "columns", "rows", "mode"],
        "additionalProperties": False,
    },
}


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    # Stop spreadsheet formula injection from scraped text (e.g. "=HYPERLINK(...)").
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text


def _as_list(value: Any) -> list:
    """Small local models sometimes send lists as JSON text; accept both."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return [value]
    return list(value) if isinstance(value, (list, tuple)) else [value]


def handle(tool_input: dict[str, Any], ctx: Any) -> str:
    from . import ToolError

    name = re.sub(r"[^\w-]+", "_", str(tool_input.get("filename", "")).removesuffix(".xlsx")).strip("_")
    columns = [str(c) for c in _as_list(tool_input.get("columns", []))]
    rows = [_as_list(r) if not isinstance(r, dict) else [r.get(c, "") for c in columns]
            for r in _as_list(tool_input.get("rows", []))]
    if not name or not columns:
        raise ToolError("filename and columns are required.")
    if len(rows) > MAX_ROWS:
        raise ToolError(f"Too many rows (max {MAX_ROWS} per call).")
    clean = [[_cell(v) for v in (list(r) + [""] * len(columns))[: len(columns)]] for r in rows]

    ctx.output_dir.mkdir(parents=True, exist_ok=True)
    xlsx = ctx.output_dir / f"{name}.xlsx"
    if tool_input.get("mode") == "append" and xlsx.exists():
        wb = load_workbook(xlsx)
        ws = wb.active
        existing = [c.value for c in ws[1]]
        if existing != columns:
            raise ToolError(f"Columns differ from existing {xlsx.name}: {existing}. Use the same columns or mode 'overwrite'.")
    else:
        wb = Workbook()
        ws = wb.active
        ws.title = name[:31]
        ws.append(columns)
    for r in clean:
        ws.append(r)
    wb.save(xlsx)

    with open(xlsx.with_suffix(".csv"), "w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f).writerows(ws.iter_rows(values_only=True))
    total = ws.max_row - 1
    return f"Saved {len(clean)} rows to {xlsx.name} ({total} rows in file)."
