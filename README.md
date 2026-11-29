# job-radar-bot

A small, **human-in-the-loop** bot that runs daily on GitHub Actions (free tier), finds small-budget
international freelance jobs, scores them against your skills with Gemini, and sends a structured
**draft proposal** for each top match to your Telegram chat.

It **never bids for you** and never logs in to or scrapes authenticated pages. You read the draft,
tweak it, and paste it yourself.

## What it does

1. **Collects** from public/official sources (each fails gracefully if down):
   - Freelancer.com REST API (active fixed-price projects; budget, bid count, average bid)
   - RemoteOK public JSON feed
   - Reddit RSS: r/forhire, r/hiring, r/freelance_forhire (`[Hiring]` posts only)
2. **Dedups** against `data/seen_jobs.json` (last 500 keys).
3. **Pre-filters** for free: skill keywords, exclusions (GPU/3D/senior-enterprise), budget window
   (USD 15–150 / INR 600–12,500). Capped at 12 candidates per run to stay inside Gemini's free tier.
4. **Scores** each candidate 1–10 (skill fit, small-budget fit, clarity) with `gemini-2.5-flash`
   structured JSON, validated by Pydantic. Keeps the top 3–5 scoring **>= 7**.
5. **Drafts** per job: 2-sentence summary, suggested starter bid, 2–3 skills to review, and a
   client-first proposal (hook → numbered 3-step plan with an edge case → deliverables → 1–2 questions).
6. **Sends** one Telegram message per job (HTML, escaped, under 4096 chars). If nothing matches, it sends a short "no matches today" heartbeat so a quiet day differs from a broken run.

The suggested bid is computed in code from the listed budget and competing-bid average, not left to the LLM.

## Local setup

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
copy .env.example .env              # then fill in values
pytest
python -m src.main --dry-run
```

`--dry-run` prints the digest to stdout, sends no Telegram messages, and leaves `seen_jobs.json`
untouched. Without `GEMINI_API_KEY` a dry run still works: it lists the filtered candidates and skips scoring.

Run for real (sends to Telegram, updates `seen_jobs.json`):

```powershell
python -m src.main
```

## Credentials

| Variable | Required | How to get it |
|---|---|---|
| `GEMINI_API_KEY` | yes (to score) | https://aistudio.google.com/apikey (free tier is enough) |
| `TELEGRAM_BOT_TOKEN` | yes (to send) | Message **@BotFather** → `/newbot` → copy the token |
| `TELEGRAM_CHAT_ID` | yes (to send) | Send any message to your new bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `message.chat.id` |
| `FREELANCER_OAUTH_TOKEN` | no | https://accounts.freelancer.com/settings/develop (the bot runs without it) |
| `GEMINI_MODEL` | no | Defaults to `gemini-2.5-flash` |
| `GEMINI_FALLBACK_MODEL` | no | Used after the main model fails twice for a job; defaults to `gemini-3.5-flash-lite`; a model returning 404/429 is skipped for the rest of the run |

## GitHub Actions setup

1. Push this folder as its **own repository** (the workflow must live at the repo root).
2. **Settings → Secrets and variables → Actions → New repository secret**, add:
   `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and optionally `FREELANCER_OAUTH_TOKEN`.
   (Optional: add a repository *variable* `GEMINI_MODEL` to override the model.)
3. **Settings → Actions → General → Workflow permissions** → *Read and write permissions*
   (needed to commit `data/seen_jobs.json`; the workflow also declares `contents: write`).
4. Run it once from **Actions → Daily Job Radar → Run workflow** (tick *Dry run* first if you like).

It then runs daily at `30 3 * * *` UTC = **9:00 AM IST**. GitHub may delay scheduled runs by several
minutes, and pauses schedules on repos with 60 days of no activity; the daily `seen_jobs.json` commit
normally keeps it active.

## Tuning

Edit `src/config.py` for keywords, exclusions, budget windows and your skill profile. Optional env vars:
`MIN_SCORE` (7), `MAX_RESULTS` (max 5), `MAX_CANDIDATES` (12), `MAX_AGE_DAYS` (7), `USER_AGENT`.

## Notes and limits

- Analysed jobs (even low scorers) are recorded as seen so they don't consume quota again; matches whose
  Telegram delivery fails are *not* recorded and are retried next run.
- RemoteOK listings are mostly salaried roles; they rarely pass the budget scoring, which is intentional.
- Reddit occasionally rate-limits or blocks cloud IPs; if so that source is skipped for the run.
- Job text is treated as untrusted data in the Gemini prompt (prompt-injection guard).
- The Telegram bot token is never logged (httpx request logging is silenced).

## Layout

```
src/            config, models, dedup, scorer, notifier, main
src/sources/    freelancer, remoteok, reddit_rss (+ base helpers)
data/           seen_jobs.json
tests/          offline unit tests (no live API calls)
.github/workflows/daily_radar.yml
```
