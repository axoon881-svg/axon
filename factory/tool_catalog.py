"""The tools a generated agent may use. The designer can only pick from this list."""

TOOLS: dict[str, str] = {
    "web_search": "Search the web for companies, people, news, trends and competitor offers.",
    "web_read": "Open a web page and read its text (company sites, articles, directories).",
    "email_draft": "Write an email or message DRAFT. Drafts go to a human approval queue; nothing is ever sent automatically.",
    "spreadsheet_export": "Save rows of results (e.g. leads) to a CSV/XLSX file.",
    "telegram_notify": "Send a short alert to the business owner's own Telegram chat.",
    "read_files": "Read files in this business's folder, e.g. another agent's leads.xlsx or report (read-only).",
    "inbox": "List and read incoming client messages waiting for a reply, and mark them done.",
    "save_document": "Save a Markdown document (proposal, weekly report) to the agent's output folder.",
}


def catalog_text() -> str:
    return "\n".join(f"- {name}: {desc}" for name, desc in TOOLS.items())
