# RateWatch AI — Run & Demo Guide

Proactive Currency Rate Agent with AI Analyst (Telegram Bot)
Team: Muhammad Muneeb Ur Rehman (INFT-231102050) & Muhammad Naseer (INFT-231102014)
Course: Virtual Systems & Services-Lab (INFT-4223) — Project, due Thu 10 Dec 2026

## How each project requirement is fulfilled

| Requirement (Moodle brief) | Our implementation |
|---|---|
| Telegram bot via webhooks or polling | Telegram Bot API with long polling (pyTelegramBotAPI) — @ratewatch_ai_bot |
| AI backend: LLM for user queries, contextual responses | Google Gemini API (`gemini-flash-lite-latest`) receives the user's question together with the live rates as context; works via `/ask` and via plain-text messages |
| Containerization: Docker + multi-stage builds | `Dockerfile` with two stages — builder (venv with dependencies) and slim runtime; final image runs as non-root user `appuser` |
| Cloud deployment: AWS EC2 | Docker container running 24/7 on an AWS EC2 instance (Sydney, ap-southeast-2) with `--restart unless-stopped` |
| Git | Project kept in a Git repository; secrets stay out of Git via `.gitignore` |
| Proactive agent (Sir's rule) | Background thread checks rates every 60 seconds and sends alerts itself when a target is hit — the user never has to ask |
| User portfolio (Sir's addition) | `/buy USD 100 280` records a purchase with its price, `/sell` sells at the live rate with FIFO realized profit/loss, `/portfolio` values all holdings against live rates; the background thread also sends a proactive Portfolio Alert when total profit/loss crosses ±5% |
| Proactive news (Sir's addition) | `/news` shows the latest rate headlines (Google News RSS — dollar rate, petrol price, gold price queries, no API key needed); a second background thread checks every 30 minutes and pushes new headlines to all users by itself |
| Full rate coverage | Currencies via open.er-api.com cross-rates: USD (Dollar), SAR (Riyal), AED (Dirham), KWD (Dinar) — all usable in `/rate`, `/target` and the portfolio. Gold & silver via gold-api.com international spot (USD/troy oz) converted to PKR per tola at the live dollar rate. Petrol & diesel via the latest OGRA-notified prices read from a public price-tracking page |

Note: Telegram's Bot API (api.telegram.org) is unreachable from local networks in
Pakistan (connection timeouts on home ISP and mobile hotspot alike), which is why
the bot runs on EC2 — the cloud deployment is functionally necessary, not just a
requirement checkbox.

## Files

- `bot.py` — the whole bot (commands, proactive checker, Gemini analyst)
- `requirements.txt` — pyTelegramBotAPI, requests (Gemini is called over REST, no extra SDK)
- `Dockerfile` — multi-stage build
- `.env` — secrets, NEVER committed: `BOT_TOKEN=...` and `GEMINI_API_KEY=...`

## Run locally (Python)

```bash
pip install -r requirements.txt
# create .env with BOT_TOKEN and GEMINI_API_KEY
python bot.py
```

## Run with Docker

```bash
docker build -t muneeb9015/ratewatch-ai:v1 .
docker run -d --restart unless-stopped --name ratewatch-ai --env-file .env muneeb9015/ratewatch-ai:v1
docker logs -f ratewatch-ai
```

## Deploy on AWS EC2 (Ubuntu)

```bash
sudo apt-get update && sudo apt-get install -y docker.io
sudo systemctl enable --now docker
sudo usermod -aG docker ubuntu   # then log out and back in
# copy bot.py, Dockerfile and requirements.txt to the server (scp), then build there:
docker build -t muneeb9015/ratewatch-ai:v1 .
nano .env                        # paste BOT_TOKEN and GEMINI_API_KEY here
docker run -d --restart unless-stopped --name ratewatch-ai --env-file .env muneeb9015/ratewatch-ai:v1
docker logs ratewatch-ai         # expect: RateWatch AI is running.
```

## Demo flow (Telegram)

1. Open @ratewatch_ai_bot → Start → welcome message with command list.
2. `/rates` → live USD / SAR / AED / KWD rates from open.er-api.com.
3. `/gold` → about Rs 392,944 per tola and `/petrol` → Rs 313.00 per litre (values as verified on 5 Dec 2026 — they move, the bot always fetches live).
4. Ask in plain words: "Should I buy dollars now?" → Gemini answers using the live rates (AI backend proof).
5. `/target USD <1-2 rupees below the live rate>` → within 60 seconds the bot sends a **Rate Alert!** by itself (proactive agent proof — hands off the keyboard).
6. `/buy USD 100 <rate about 6% below live>` then `/portfolio` → holdings valued live with profit %; within a minute the bot also sends a **Portfolio Alert!** by itself (P/L crossed +5%).
7. `/sell USD 50` → sold at the live rate with realized profit/loss.
8. `/news` → latest dollar / petrol / gold headlines; new headlines are also pushed automatically every 30 minutes.
9. `/mytargets` → shows the saved target.

## Viva one-liners

- **Agent vs assistant:** an assistant answers when asked; our agent watches rates itself and initiates the alert — proactive, not reactive.
- **Architecture:** Telegram (frontend, polling) → Python service (business logic) → Gemini LLM (AI answers) + exchange-rate API (live data) — all inside one Docker container on EC2.
- **Cross rate:** SAR/PKR = (PKR per USD) / (SAR per USD), from a single USD-base API response.
- **Multi-stage build:** stage 1 installs dependencies into a venv; stage 2 copies only the venv + code into a slim image — smaller, no build tools inside, runs as non-root.
- **Secrets:** tokens live only in `.env` on the server — excluded from Git and from the Docker image by `.gitignore` / `.dockerignore`, injected at runtime with `--env-file`.
- **Why EC2:** the agent must run 24/7, and Telegram's API is blocked on local Pakistani networks — the cloud instance keeps it reachable and always on.
- **Future scope:** a web dashboard for the portfolio, more currencies, and a scheduled daily rate summary message.