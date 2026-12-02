# Agent Factory: 3-minute investor demo

**One line:** describe any business in plain words, and the factory builds it a team of AI agents
that find clients, write proposals, answer customers in four languages and track the market.
Every outbound message waits for a human, and everything is logged.

---

## Before the demo (5 minutes, once)

1. Open PowerShell in the project folder and start the dashboard:

   ```powershell
   cd $HOME\agent-factory
   ```

   ```powershell
   .\.venv\Scripts\python.exe -m factory.main
   ```

2. Open **http://127.0.0.1:8000** in a full-screen browser window.
3. Make sure the Ollama app is running (the header pill should say **Local · llama3.2**).
4. Have these ready from earlier runs, so you never wait on a model live:
   - Nexora's **Lead Finder** run (10 leads), **Proposal Writer** run (5 drafts + 5 proposals),
     **Inbox Assistant** run (4 replies in EN/RU/TR/UZ) and **Market Researcher** report.
   - To show the creation flow live without waiting, the **Nukus Coffee** business was created
     earlier; you can also start a fresh one live (takes ~1-2 minutes on a laptop).
5. Optional: Telegram open on your phone, to show the "run finished" alert.

---

## The script (about 3 minutes)

### 0:00 – 0:20 · The problem
> "Small businesses in Central Asia and the Gulf can't afford a sales team, a researcher and a
> multilingual support person. We built a factory that creates those roles as AI agents, in minutes,
> for any business."

**Show:** the home page. Point at the tiles: businesses, agents, completed runs, files produced, drafts to approve.

### 0:20 – 0:50 · One business, a whole team
**Click:** **Nexora** (our global consulting firm).
> "Nexora told the factory: 'consulting for SMEs, education and real estate, in Türkiye, Uzbekistan,
> Kazakhstan and the UAE, professional but friendly'. The factory designed four agents."

**Show:** the four agent cards (Lead Finder, Proposal Writer, Inbox Assistant, Market Researcher),
their tools (web search, read page, spreadsheet, email draft) and schedules (daily / weekly).

### 0:50 – 1:20 · Real leads, found by itself
**Click:** the Lead Finder's last run → **leads.xlsx**.
> "This agent searched the web, opened each company's own website, rejected directories, competitors
> and companies outside our countries, and saved 10 real leads, with the published contact email and one
> sentence on why each one needs us."

**Show:** the run's **Steps** list: every search, every page read, every accept/reject is logged.

### 1:20 – 1:50 · Personal outreach, but a human decides
**Click:** **Approvals** (red badge).
> "The Proposal Writer read each lead's website and wrote a personal email, in Russian for Uzbek and
> Kazakh clients and in Turkish for Turkish ones, plus a one-page proposal. Nothing is ever sent
> automatically. I approve or reject."

**Click:** **Approve** on one draft. Show it turn green.

### 1:50 – 2:15 · Four languages in the inbox
**Scroll** to the Inbox Assistant drafts.
> "A client wrote in Turkish, another in Russian, another in Uzbek. Each reply is drafted in the
> client's own language, and when they ask about prices it doesn't invent any. It proposes a call."

### 2:15 – 2:35 · The weekly market brief
**Click:** Market Researcher run → **weekly-report-….md**.
> "Every week: trends, competitor offers and three opportunities, with every claim linked to its source."

### 2:35 – 2:55 · Any business, in a minute
**Click:** **+ New business** → type *"Coffee shop in Nukus"* → **Next** → answer two questions → **Next**.
(Or open the **Nukus Coffee** business created earlier.)
> "Same factory, completely different business: it proposes a social-media agent, a review responder,
> a promotions planner. I tick what I want, and they're created."

### 2:55 – 3:00 · Close
> "It runs on a laptop with a free local model today, and switches to Claude for higher quality with one
> setting. Every action is logged, and every message waits for a human. Next: connect real mailboxes,
> scheduling, and templates for more industries."

---

## If something goes wrong live

| Problem | What to do |
|---|---|
| A model step is slow | Say "it runs on this laptop's CPU, a server GPU makes it 10x faster" and show the earlier run instead. |
| Dashboard says port 8000 is in use | It's already running: just open http://127.0.0.1:8000. |
| Header pill doesn't say "Local" | Check `PROVIDER=ollama` in `.env` and that the Ollama app is running. |
| A lead looks wrong | "Small local model: it's a first pass, and a human reviews before anything goes out." |

## Talking points (if asked)

- **Safety by design:** agents can only *draft*. Sending, paying and committing are impossible in code, not just in the prompt.
- **Audit trail:** the **Action log** shows every search, page, model step and approval with a timestamp.
- **Cost:** local model = free; Claude = pennies per run; one `.env` setting switches.
- **Speed today:** ~30 s per lead on a laptop CPU; a GPU server is far faster.
