"""Command-line flow: describe a business -> answer questions -> review and approve proposed agents.

    python -m factory.cli new       # any business, you type the description
    python -m factory.cli nexora    # Nexora, pre-filled from the project brief
    python -m factory.cli template nexora   # ready-made Nexora team (no Claude call needed)
    python -m factory.cli generate nexora   # (re)generate the approved agents' files
    python -m factory.cli xray nexora       # Money X-Ray: customers and money lost to slow/missing replies
    python -m factory.cli network nexora    # Axon Network: find referrals for other members in its chats
"""
from __future__ import annotations

import sys

from . import db, designer, generator, intake, llm, templates

NEXORA = {
    "name": "Nexora",
    "description": "Global consulting company helping small and medium businesses grow "
    "(strategy, operations, market entry, digital transformation).",
    "goals": "Find SMB clients who need consulting, reach them with personalised outreach, "
    "answer client questions quickly in English, Russian, Turkish and Uzbek, and track market trends.",
    "requested": [
        "Lead Finder: finds potential SMB clients needing consulting; saves name, website, contact, reason they fit",
        "Proposal Writer: drafts a personalised outreach message and a short service proposal per lead",
        "Inbox Assistant: drafts replies to incoming client questions in English, Russian, Turkish and Uzbek",
        "Market Researcher: weekly summary of consulting trends and competitor offers",
    ],
}


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def _print_agents(agents: list[dict]) -> None:
    for i, a in enumerate(agents, 1):
        print(f"\n[{i}] {a['name']}  ({a['slug']}, schedule: {a['schedule']})")
        print(f"    Role:    {a['role']}")
        print(f"    Tools:   {', '.join(a['tools']) or '-'}")
        print(f"    Outputs: {a['outputs']}")


def run(preset: dict | None) -> int:
    conn = db.connect()
    if preset:
        name, description, goals = preset["name"], preset["description"], preset["goals"]
        requested = preset.get("requested")
        print(f"Business: {name}\n{description}\nGoals: {goals}")
    else:
        name = _ask("Business name: ")
        description = _ask("What does the business do? ")
        goals = _ask("What should the agents help with? ")
        requested = None

    print("\nThinking of clarifying questions...")
    questions = intake.clarifying_questions(name, description, goals)
    answers = []
    for i, q in enumerate(questions, 1):
        a = _ask(f"\nQ{i}. {q}\n> ")
        answers.append({"question": q, "answer": a or "(no answer)"})

    profile = intake.save_business(conn, name, description, goals, answers)
    print(f"\nSaved businesses/{profile['slug']}/business.yaml\nDesigning the agent team...")
    agents = designer.propose_agents(profile, requested=requested)
    return review_and_generate(conn, profile["slug"], agents)


def run_template(name: str) -> int:
    """Load a ready-made team (no Claude call needed), then review, approve and generate as usual."""
    conn = db.connect()
    tpl = templates.load(name)
    biz = tpl["business"]
    existing = conn.execute("SELECT 1 FROM businesses WHERE slug = ?", (intake.slugify(biz["name"]),)).fetchone()
    answers = []
    if existing:
        try:
            answers = intake.load_business(intake.slugify(biz["name"])).get("clarifications") or []
        except FileNotFoundError:
            pass
    profile = intake.save_business(conn, biz["name"], biz["description"], biz["goals"], answers)
    print(f"Business: {biz['name']}\nSaved businesses/{profile['slug']}/business.yaml")
    if not answers:
        print("Tip: add your target regions, industries and tone under 'clarifications' in that file;\n"
              "every agent reads them. Then run:  python -m factory.cli generate " + profile["slug"])
    agents = templates.agents(tpl)
    return review_and_generate(conn, profile["slug"], agents)


def review_and_generate(conn, slug: str, agents: list[dict]) -> int:
    designer.save_proposal(conn, slug, agents)
    _print_agents(agents)

    choice = _ask("\nApprove which agents? Numbers separated by commas, 'all', or Enter for none: ").lower()
    if choice == "all":
        chosen = [a["slug"] for a in agents]
    else:
        nums = [c.strip() for c in choice.split(",") if c.strip().isdigit()]
        chosen = [agents[int(n) - 1]["slug"] for n in nums if 1 <= int(n) <= len(agents)]
    approved = designer.approve(conn, slug, chosen)
    print(f"Proposal saved in businesses/{slug}/proposal.yaml")
    if not approved:
        print("\nNothing approved. You can re-run this any time.")
        return 0
    print(f"\nApproved: {', '.join(a['name'] for a in approved)}")
    return generate(conn, slug)


def generate(conn, slug: str) -> int:
    for path in generator.generate(conn, slug):
        print(f"Generated {path.parent.relative_to(path.parents[4])}")
    return 0


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    cmd = argv[1] if len(argv) > 1 else ""
    try:
        if cmd == "generate" and len(argv) > 2:
            return generate(db.connect(), argv[2])
        if cmd == "xray" and len(argv) > 2:
            from . import xray
            rep, path = xray.run(db.connect(), argv[2])
            print(xray.markdown(rep))
            print(f"Saved {path}")
            return 0
        if cmd == "network" and len(argv) > 2:
            from . import network
            made = network.scan(db.connect(), argv[2])
            print(f"{len(made)} new referral(s). Review them in the dashboard: Approvals and Network.")
            return 0
        if cmd == "template" and len(argv) > 2:
            return run_template(argv[2])
        if cmd in ("new", "nexora"):
            return run(NEXORA if cmd == "nexora" else None)
    except (llm.LLMError, ValueError, FileNotFoundError) as e:
        print(f"\nError: {e}")
        return 2
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
