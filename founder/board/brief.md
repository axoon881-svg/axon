# Board brief: AI Factory

## The idea
AI Factory is a website plus client portal for small businesses in Central Asia (Uzbekistan incl. Karakalpakstan, Kazakhstan). The site is in English, Russian, Kazakh and Uzbek.

How it works for a customer:
1. Signs up (14-day free trial, no card) or picks a paid plan.
2. Describes the business and what help is needed, in plain words.
3. Answers 3-5 clarifying questions.
4. The factory recommends agents from a fixed library, each with a reason: Lead Finder (finds businesses online with published contacts), Outreach Writer (personal first messages for Gmail/Instagram), AI Operator (reply drafts to customers in English, Russian, Turkish, Uzbek), SMM Planner (7-day Instagram/Telegram post plan), Market Researcher (weekly brief with sources). A CRM table and action log are built in.
5. Owner ticks and approves; agents are created and run on demand.
6. Agents only write drafts. The owner approves, copies, and sends from their own Gmail/Instagram. Nothing is sent automatically.

## Technology
Runs on free local AI models (Ollama, 4-billion-parameter models gemma3 and llama3.2) on an ordinary laptop CPU, so there are no per-use AI bills and customer data stays on the machine. Claude can be switched on for higher quality. A run takes roughly 1-5 minutes on CPU.

## Pricing
- Free trial: 14 days, 1 business, 2 agents.
- Starter: $29/month, 1 business, 3 agents.
- Business: $79/month, 3 businesses, 6 agents (most popular).
- Pro: $199/month, 10 businesses, unlimited agents.

## Landing page today
Hero ("Your business, run by an AI team. Built in minutes."), mock chat of the onboarding, six services, a table comparing four roles to hiring people (SMM manager $400, sales researcher $450, operator $350, CRM admin $300 = $1,500/month as example salaries, vs $79 Business plan), how it works in 4 steps, "works offline" and "nothing goes out without you" blocks, one case study, pricing, FAQ, final call to action. Dark, minimal design; few animations; buttons are plain.

## Evidence so far
First client: Nexora, an international consulting firm targeting SMEs in Türkiye, Uzbekistan, Kazakhstan and the UAE. Results: 10 verified leads in about 6 minutes, reply drafts in 4 languages, 9 drafts waiting for human approval, 0 messages sent without approval. An end-to-end test produced a 7-day post plan for a café in about 4.5 minutes.

## Known weaknesses (stated by the founder)
- Local 4B models write weak Uzbek and Kazakh text (Russian and English are much better).
- Runs are slow on CPU (1-5 minutes).
- No real card payments yet: "Pay now" is test mode; Payme, Click or Stripe to be connected.
- No direct sending to Gmail/Instagram yet; the owner copies and pastes.
- The founder is a solo builder in Nukus, Karakalpakstan. Agents run on the founder's machine.

## What the owner wants from the board
A verdict; the risks that would kill it; specifically what the landing page is missing to attract and convert visitors (persuasion, trust, offer); and what to fix before launch.

## Open numbers nobody has yet
Market size, cost to acquire a customer, conversion rate, churn, competitor prices in the region.
