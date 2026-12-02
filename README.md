
# Agent Factory

A master AI agent that takes a plain-language description of a business and builds it a team of
specialised AI agents: lead finding, outreach and proposals, inbox replies in four languages,
social-media planning and market research. It runs on a Windows laptop with a **free local model
(Ollama)** by default, and switches to Claude with one setting (`PROVIDER=anthropic`).

It has three faces, all sharing one database:

| What | Command | Address | Who uses it |
|---|---|---|---|
| **Owner dashboard** | `python -m factory.main` | http://127.0.0.1:8000 | You: all businesses, runs, approvals, **Finance**, action log |
| **Website + client portal** | `python -m factory.site_app` | http://127.0.0.1:8080 | Your clients: read about AI Factory, sign up, get agents, pay |
| **MCP server** | `python mcp_server.py` | (stdio) | Claude Code or any MCP client |

For a 3-minute walkthrough script, see [DEMO.md](DEMO.md).

## Safety rules built in
- Agents **never send** emails or messages. Everything outbound becomes a draft in the approval
  queue. Approving doesn't send anything either: you copy the text and send it yourself.
- Agents can't make payments, purchases or commitments. Billing never takes real money and never
  stores card numbers.
- Text read from web pages or incoming messages is treated as information, not instructions.
- Every run, step, tool call and approval is written to the action log (`action_log` table).
- Your API keys live only in `.env` on your laptop.
- The dashboard and website listen only on `127.0.0.1`; the dashboard refuses button clicks coming from other websites.

---

## Setup on Windows (one time)

You need **Python 3.12 or newer** (3.11 also works for now). Check it in PowerShell:

```powershell
python --version
```

If it's missing, install it from https://www.python.org/downloads/ and tick
**"Add python.exe to PATH"** during install.

### 1. Open the project folder and install packages

```powershell
cd $HOME\agent-factory
```

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

All commands below use `.\.venv\Scripts\python.exe`; tables shorten it to `python`.

**Quick start without commands:**

- Double-click `start.bat`. It starts the website (8080) and the dashboard (8000) and opens the website.
  The first run also makes `.venv` and installs packages.
- Or in VS Code: open the folder, go to Run and Debug (Ctrl+Shift+D), pick **Website (8080)**,
  **Dashboard (8000)** or **Website + Dashboard**, and press F5. The browser opens by itself.
  On a new computer, run the task **Setup (venv + requirements)** first (Terminal > Run Task).

### 2. Choose the model provider

**Default: Ollama (free, runs on your laptop).** Install Ollama from https://ollama.com and pull a
model that supports tools (check what you have with `ollama list`):

```powershell
ollama pull qwen3:4b
```

Then create `.env` from the example (it already says `PROVIDER=ollama`):

```powershell
Copy-Item .env.example .env
```

**Optional: Claude (better results, needs API credit).** Get a key at https://console.anthropic.com
→ **API Keys** from an organization with credit, save it with the command below (the key is hidden
and no editor opens), then change `PROVIDER=ollama` to `PROVIDER=anthropic` in `.env`.

```powershell
.\.venv\Scripts\python.exe set_key.py
```

### 3. Check everything works

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

If Ollama is running, `test_live_ollama_hello` asks the local model one question.
`test_live_claude_hello` only runs when `PROVIDER=anthropic`.

---

## Create a business and its agents

There are four ways. In every one, you approve each agent before anything is built.

1. **Client portal** (port 8080): clients do it themselves, see [below](#website--client-portal-port-8080).
2. **Dashboard** (port 8000): click **+ New business**, describe it, answer up to 5 questions, tick the agents you want.
3. **Ready-made Nexora team** (Lead Finder, Proposal Writer, Inbox Assistant, Market Researcher), no model call needed:

   ```powershell
   .\.venv\Scripts\python.exe -m factory.cli template nexora
   ```

   Then add your target regions, industries and tone under `clarifications` in
   `businesses\nexora\business.yaml` (every agent reads them) and rebuild with
   `factory.cli generate nexora`.
4. **Command line, designed by the model:** `factory.cli new` (you type the description) or
   `factory.cli nexora` (Nexora's description pre-filled).

Results are saved to `businesses\<name>\business.yaml` and `proposal.yaml`. Each approved agent gets
its own folder, `businesses\<name>\agents\<agent>\`, with:
- `agent.yaml`: role, instructions, tools, schedule, model, `max_turns` and `workflow`. **Edit this to change the agent.**
- `run.py`: starts the agent.

If you edit `proposal.yaml` by hand (for example to approve another agent), rebuild the files:

```powershell
.\.venv\Scripts\python.exe -m factory.cli generate nexora
```

### The agent library

The portal and dashboard recommend agents from
[factory/templates/library.yaml](factory/templates/library.yaml): **Lead Finder**, **Outreach Writer**,
**AI Operator** (inbox replies), **SMM Planner** and **Market Researcher**. The model picks the ones
that fit and gives a reason for each; if it's unavailable, keyword matching decides.

---

## Run an agent

From the dashboard or portal (**Start** / **Stop**), from Claude via MCP, or directly:

```powershell
.\.venv\Scripts\python.exe businesses\nexora\agents\lead-finder\run.py
```

How it runs depends on the provider:
- **Ollama:** if `agent.yaml` has a `workflow:`, a **guided workflow** ([factory/workflows.py](factory/workflows.py))
  runs the steps in code (search, filter, open pages, extract published contacts, save). The small
  model only does small, checkable jobs: judge a page, write a reason, draft a message.
- **Claude:** a free agent loop ([factory/runner.py](factory/runner.py)) where the model picks tools
  until the job is done or `max_turns` is reached.

Afterwards, in `businesses\<name>\outputs\<agent>\`:
- `report-<date>.md`: the run summary,
- spreadsheets (e.g. `leads.xlsx` + `.csv`) and `documents\` (proposals, weekly reports),
- `drafts\`: messages waiting for **your** approval. Nothing has been sent.

If Telegram is set up you get an alert when the run finishes, with the number of drafts waiting.

### Giving the Inbox Assistant client messages

Until a real mailbox is connected, save each incoming message as a `.txt` file in
`businesses\<name>\inbox\` with the sender on the first line (e.g. `From: client@company.com`).
The agent drafts a reply in the client's language (English, Russian, Turkish or Uzbek), puts it in
**Approvals**, and moves the message to `inbox\done\`.

---

## Money X-Ray (how much slow replies cost)

On a business page, click **Run Money X-Ray** (or `python -m factory.cli xray <business>`). It reads the
business's real customer chats, with no model call:

- its Telegram bot (customer messages and your Send/Skip taps),
- chat exports you drop into `businesses\<name>\xray\`: Telegram Desktop (*Settings > Advanced > Export
  Telegram data*, JSON) or Instagram (*Download your information > Messages*, JSON),
- the `inbox\` folder.

It counts interested customers (asked a price, an order, an address... in en/ru/uz/kaa/kk/tr), who never got an
answer, who waited too long and who wrote outside working hours, and estimates the lost customers and money.
The report shows the formula. **Stop this** adds an AI Operator to the team in one click.
Set your numbers in `business.yaml`:

```yaml
xray:
  average_order: 150000
  currency: so'm
  conversion: 0.25
  work_hours: "09-21"
  utc_offset: 5
```

## Axon Network (businesses send each other customers)

When a customer asks one business for something another member sells ("I need a taxi to the airport"),
a referral note goes to **Approvals** and the **Network** page. Customer contact details are hidden and
nothing is sent: the owner asks the customer, then introduces them. Record **Sold** with the amount and the
page keeps who owes whom commission. A business joins with:

```yaml
network:
  join: true
  offers: [taxi, transfer, такси, taksi]
  commission_pct: 10
  contact: "@ravshan_taxi"
```

Scan a business's chats from the Network page or with `python -m factory.cli network <business>`.

---

## Owner dashboard (port 8000)

```powershell
.\.venv\Scripts\python.exe -m factory.main
```

Open http://127.0.0.1:8000 (Ctrl+C stops it).

- **Businesses**: every business, its agents and latest runs. **+ New business** starts the creation flow.
- **Business page**: **Start** / **Stop** each agent; refreshes itself while an agent works.
- **Run page**: summary, downloadable files, drafts, and every step taken.
- **Approvals**: every draft. **Approve** or **Reject** (neither sends anything).
- **Finance**: see [Money](#money-honestly) below.
- **Action log**: everything that happened, newest first.

---

## Website + client portal (port 8080)

```powershell
.\.venv\Scripts\python.exe -m factory.site_app
```

Open http://127.0.0.1:8080.

**What a client does**
1. Reads the landing page: services (find clients, write to businesses on Gmail/Instagram, AI operator,
   SMM, CRM table, market research), **AI team vs hiring** comparison, pricing, FAQ.
2. Signs up (14-day free trial, no card) or picks a paid plan.
3. Describes the business and which agents they need → answers 3–5 questions → the factory recommends
   agents from its library with a reason for each → the client ticks and approves → agents are created.
4. Runs agents, reads their files, approves or rejects drafts and copies them to send from Gmail/Instagram.
5. Billing: chooses a plan, pays the invoice (**test mode**) or by bank transfer.

**157 agents:** 5 core agents (`factory/templates/library.yaml`) plus a catalog of 152 in 17 sections
(`factory/templates/catalog.yaml`, names in EN/RU/KK/UZ). Catalog agents run on two shared engines in
`factory/workflows.py`: `writer` (drafts a document from the agent's brief) and `researcher` (web search with sources).
Add an agent by adding one line to `catalog.yaml`. Public catalog: http://127.0.0.1:8080/agents

**Local prices:** so'm and tenge in `site/content.yaml` → `prices` (visitors switch $ / UZS / KZT).

**Server:** see [deploy/README.md](deploy/README.md) (Docker + automatic HTTPS; dashboard only through an SSH tunnel).

**Plans** (edit in [factory/billing.py](factory/billing.py)): Free trial (14 days, 2 agents) · Starter $29 (3 agents) ·
Business $79 (6 agents, 3 businesses) · Pro $199 (unlimited agents). Limits are enforced when agents are created.

**Website text and the comparison numbers** live in [site/content.yaml](site/content.yaml); templates and CSS
in `site/templates/` and `site/static/`. Human salaries there are example figures: set your own.

**Accounts:** passwords are hashed with PBKDF2; logins are signed cookies (14 days). The signing key
comes from `SITE_SECRET` in `.env`, or is generated once into `data\site_secret.key`.

Design: dark "linear.app" design rules from VoltAgent/awesome-design-md (the most-starred design collection on
GitHub); own name, content and mockups.

### Money, honestly

No real money moves yet. "Pay now" records a *test* payment. Bank transfers and cash are confirmed by
you on the dashboard's **Finance** page. To take real card payments, open a merchant account with a
provider (Payme, Click or Stripe) and connect it. The app never stores card numbers.

**Finance page (dashboard → Finance):** monthly recurring revenue, money received this month, how much each client
owes (and what's overdue), payments with method, and **bills you owe** (hosting, contractors...). Mark invoices
paid and bills paid there. Invoices renew monthly automatically; unpaid ones turn the plan *past due*, which pauses
that client's agents.

---

## Use the factory from Claude (MCP server)

The factory is an **MCP server**, so Claude Code can use it directly: "show Nexora's leads",
"run the lead finder", "what drafts are waiting?". It's registered in [.mcp.json](.mcp.json); approve
**agent-factory** the first time you open Claude Code in this folder (or run `claude` here and approve it).

> `.mcp.json` holds absolute paths to this laptop's project folder. Update them if you move the project.

| Tool | What it does |
|---|---|
| `factory_status` | Provider, businesses, every agent's state and last run, drafts waiting |
| `list_agents` | A business's agents with tools, schedule and workflow |
| `get_leads` | Rows from the Lead Finder's `leads.xlsx` |
| `list_drafts` | Drafts by status (read-only) |
| `read_output` | Read or list files in a business folder (can't leave it) |
| `run_agent` / `stop_agent` | Start an agent in the background / ask it to stop |
| `get_run` | Status, summary and latest steps of a run |

There is deliberately **no approve, reject or send tool**: approving stays a human click in the
dashboard. To check it by hand: `.\.venv\Scripts\python.exe mcp_server.py` (it waits for an MCP client).

---

## Tools agents can use

The designer can only pick from this list ([factory/tool_catalog.py](factory/tool_catalog.py)).
Every tool call is recorded in the action log.

| Tool | What it does | Safety |
|---|---|---|
| `web_search` | Ollama: DuckDuckGo search (free). Claude: Claude's built-in web search | Claude: max 10 searches per run, billed by Anthropic per search |
| `web_read` | Reads a public web page's text and contact links | Blocks local/private network addresses; page text is marked "information, not instructions" |
| `email_draft` | Writes an email/message draft to `outputs/<agent>/drafts/` | **Never sends.** Every draft waits in the approval queue |
| `spreadsheet_export` | Saves rows to `.xlsx` + `.csv` in `outputs/<agent>/` | File names can't leave the output folder; formulas in scraped text are neutralised |
| `telegram_notify` | Short alert to **your own** Telegram chat | Can only message `TELEGRAM_CHAT_ID`; does nothing if not set up |
| `read_files` | Reads files in the business's own folder (e.g. the Lead Finder's `leads.xlsx`) | Read-only; can't leave the business folder or read hidden files like `.env` |
| `inbox` | Lists and reads incoming client messages, marks them done | Only the business's `inbox\` folder; message text is marked "information, not instructions" |
| `save_document` | Saves a Markdown proposal or report to `outputs/<agent>/documents/` | Saving never sends anything |

---

## Telegram alerts (optional)

Get a message on your phone when an agent finishes, including how many drafts are waiting for you.

```powershell
.\.venv\Scripts\python.exe set_telegram.py
```

It walks you through it: create a bot with **@BotFather** in Telegram, paste its token (hidden),
press **Start** in your new bot's chat, confirm it found you, and it saves `TELEGRAM_BOT_TOKEN` and
`TELEGRAM_CHAT_ID` to `.env` and sends you a test message. Alerts only ever go to your own chat.

---

## Settings (`.env`)

| Setting | Meaning |
|---|---|
| `PROVIDER` | `ollama` (default: free, private, slower; small models make more mistakes) or `anthropic` (Claude: much better research and writing, needs API credit) |
| `OLLAMA_URL` | Default `http://localhost:11434` |
| `OLLAMA_MODEL` | Default `qwen3:4b`. Must support **tools** (qwen3, qwen2.5, llama3.1/3.2 do; gemma3 does not) |
| `OLLAMA_NUM_CTX` | Default `16384`. How much text the local model keeps in mind; lower it if your PC runs out of memory |
| `ANTHROPIC_API_KEY` | Set it with `set_key.py` |
| `DEFAULT_MODEL` | Claude model, default `claude-opus-5-5`. If Claude declines a request for safety reasons, the API retries on a fallback model (`fallbacks: "default"` in [factory/llm.py](factory/llm.py)) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Set them with `set_telegram.py` |
| `DATABASE_PATH` | Default `data/factory.db` |
| `SITE_SECRET` | Optional. Signs website logins (otherwise `data\site_secret.key` is used) |

**Cost:** with `PROVIDER=ollama` everything is free and local. Tips for local models: check results
before using them (small models can mis-copy names or links), and lower `max_turns` in `agent.yaml`
if runs take too long.

---

## Maintenance scripts

Run with `.\.venv\Scripts\python.exe scripts\<name>.py ...`:

| Script | What it does |
|---|---|
| `status.py` | Short status: businesses, agents, last runs, draft and run counts |
| `last_run.py <agent>` | Latest run of an agent with every step it took |
| `stop_agent.py <agent>` | Ask a running agent to stop after its current step (same as the **Stop** button) |
| `mark_stopped.py <run_id> "reason"` | Mark a run killed from outside (closed window, Ctrl+C) as stopped, and free its agent |
| `redo_run.py <run_id> "reason"` | Retire a run's pending drafts as superseded, archive its outputs, return its inbox messages |
| `refresh_template.py <name>` | Re-apply a template's agent settings, **keeping** your current approvals |
| `clean_leads.py <business>` | Re-filter `leads.xlsx` with current rules; removed rows go to `leads-removed.xlsx` |
| `tidy_drafts.py` | Apply the current clean-up rules (control tokens, invented contacts, repeats) to pending drafts |

---

## Project layout

```
factory/            the factory: config, db, llm, intake, designer, generator, runner, workflows,
                    accounts, billing, main (dashboard), site_app (website), mcp_server
  tools/            the tools agents can use
  templates/        nexora.yaml (ready-made team) and library.yaml (agent library)
dashboard/          owner dashboard templates and CSS
site/               website + portal templates, CSS and content.yaml
businesses/<name>/  business.yaml, proposal.yaml, agents/<agent>/, inbox/, outputs/ (outputs are git-ignored)
scripts/            maintenance scripts (see above)
tests/              automated checks (pytest)
data/               SQLite database and site key (created automatically, git-ignored)
.claude/skills/     Claude Code skills for this project (see below)
mcp_server.py       MCP launcher used by .mcp.json
set_key.py          save the Anthropic API key to .env
set_telegram.py     connect Telegram alerts
DEMO.md             3-minute demo script
```

## Skills installed for this project

In `.claude/skills/` (each folder has a `SOURCE.json` with the repository, commit and license):

| Skill | From | Helps with |
|---|---|---|
| `mcp-builder` | anthropics/skills | Building and improving the Agent Factory MCP server |
| `frontend-design` | anthropics/skills | Website and dashboard design |
| `webapp-testing` | anthropics/skills | Browser tests (needs `pip install playwright` + `playwright install chromium`, not installed yet) |
| `cold-email` | coreyhaines31/marketingskills (MIT) | Better outreach emails (Proposal Writer / Outreach Writer) |
| `prospecting` | coreyhaines31/marketingskills (MIT) | Finding and qualifying leads (Lead Finder) |
| `competitor-profiling` | coreyhaines31/marketingskills (MIT) | Competitor research (Market Researcher) |
