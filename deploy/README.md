# Putting Axon on a server

On a server the agents keep working when your laptop is off, and clients reach the site through your own domain
with HTTPS. Everything is ready in this folder; you only need to rent a server and a domain.

## 1. Which server

| Option | Server size | Monthly cost drivers | Quality of Uzbek/Kazakh text |
|---|---|---|---|
| **A. Small server + Claude** (recommended to start) | 2 vCPU, 4 GB RAM, 40 GB disk | cheap server + pay per use for Claude (`PROVIDER=anthropic`) | **good**, fast (seconds) |
| **B. Bigger server + free local models** | 8 vCPU, 16 GB RAM (8 GB minimum), 60 GB disk | bigger server, no AI bills (`PROVIDER=ollama`) | weak (same as on your laptop), runs take minutes |

**Your choice: A.** In `.env` on the server: `PROVIDER=anthropic`, your `ANTHROPIC_API_KEY`, and
`DEFAULT_MODEL=claude-opus-5-5` (the most capable, $4 input / $20 output per million tokens). One agent run is a few
thousand tokens, roughly **5-10 US cents** on Opus 5.5. If that is too much later, `DEFAULT_MODEL=claude-sonnet-5-5`
costs half ($2 / $10). Watch real spend in console.anthropic.com → Usage, and set a monthly spend limit there.
The Claude account needs prepaid credit (console.anthropic.com → Billing) or every call fails with "no credit".
With option A, delete the `ollama` service from `docker-compose.yml` (not needed).

The board's biggest worry was weak Uzbek/Kazakh drafts and slow runs; option A fixes both. You can start with A and
switch to B later by changing one line in `.env`.

**Where:** clients' personal data (names, phones, messages) of Uzbekistan and Kazakhstan citizens generally has to be
stored on servers inside that country (personal data localisation laws). A data centre in Uzbekistan (for example
UZCLOUD by Uzinfocom, AHOST or another local VPS host) avoids that problem. Compare their current prices yourself,
and check the exact rules with a lawyer. A foreign host (Hetzner, DigitalOcean) is cheaper but may not be allowed for
client data. Pick **Ubuntu 24.04** when you order.

You also need a **domain** (for example from a `.uz` registrar) pointed to the server's IP address (an `A` record).

## 2. Install (about 15 minutes)

On the server, as a user with sudo:

```bash
curl -fsSL https://get.docker.com | sh          # installs Docker
git clone <your copy of agent-factory> agent-factory   # or copy the folder with scp/WinSCP
cd agent-factory
cp .env.example .env && nano .env                # PROVIDER, ANTHROPIC_API_KEY or OLLAMA_MODEL
echo "DOMAIN=yourdomain.uz" > deploy/.env
cd deploy && docker compose up -d --build
```

Option B only, once: `docker compose exec ollama ollama pull gemma3:4b`

Open `https://yourdomain.uz`. Caddy gets the HTTPS certificate by itself within a minute.

## 3. Owner dashboard (Finance, approvals, logs)

It has no login, so it is **never** published. From your laptop:

```powershell
ssh -L 8000:127.0.0.1:8000 user@SERVER_IP
```

then open http://127.0.0.1:8000 while that window is open.

## 4. Updates, backups, logs

- Update after changes: `git pull && docker compose up -d --build` (in `deploy/`).
- Logs: `docker compose logs -f site`
- Backup (database, agents, files): `docker run --rm -v deploy_factory-data:/d -v deploy_factory-businesses:/b -v $PWD:/out alpine tar czf /out/backup.tgz /d /b`
  and copy `backup.tgz` somewhere safe every week.

## Security checklist

- Use an SSH key, not a password, and turn off password login.
- Only ports 22, 80 and 443 open (`ufw allow 22,80,443/tcp && ufw enable`).
- `.env` holds your API keys: never commit or share it.
