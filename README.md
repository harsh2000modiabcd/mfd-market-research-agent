# MFD Market Research & Content Agent

A daily agent for an AMFI-registered Mutual Fund Distributor. Each run it:

1. **Ingests** Indian financial news (ET, Mint, Business Standard, Moneycontrol RSS), SEBI updates, the full AMFI NAV file and, optionally, competitor YouTube channels.
2. **Enriches and indexes** each article with the cheap model (about 15 articles per request): summary, fund categories, sentiment and investor relevance. Articles go into a hybrid (meaning + keyword) Qdrant search store, recent news ranks higher, and news older than 90 days is archived automatically.
3. **Scout agent** picks today's 3 topics, with trending keywords, hook formats and AUM-growth triggers. Every fact is tied to a source id.
4. **Content agent** writes a 45–60 s reel script, an 8-slide carousel (plus LinkedIn post) and a 600–800 word SEO blog for the top topic.
5. **Compliance agent** runs three checks:
   - a deterministic rules engine (banned phrases, verbatim risk warning, ARN, no "advisor", past-performance line, scheme names, tax sources, consent text);
   - a model checking every claim against the evidence;
   - a tone score.

   Failed assets are rewritten, at most twice.
6. Writes a **review sheet** (`outputs/<date>/REVIEW.md`). Nothing counts as approved until a person runs `approve`.

**Models.** Google Gemini is the default (`LLM_PROVIDER=gemini`): scout and writer `gemini-3.5-flash`, compliance and enrichment `gemini-3.5-flash-lite`. On a free key `gemini-3.5-flash` allows about 20 requests a day, so one full run (up to 10 of them) fits but repeated runs may not; every successful response is cached, so a re-run after a quota error only pays for the calls that failed. (Gemini 2.5 is closed to new API keys, and Pro models have no free-tier quota; with a paid key you can set `MODEL_WRITER=gemini-3.1-pro-preview`.) Set `LLM_PROVIDER=anthropic` to use Claude instead (Opus 5.5 / Sonnet 5.5 / Haiku 5.5). Override any role with `MODEL_*` in `.env`.

Design blueprint: [MFD_Market_Research_Agent_Architecture.md](MFD_Market_Research_Agent_Architecture.md)

## Web dashboard (easiest)

Double-click `start_app.bat`, or run:

```powershell
.venv\Scripts\python app.py
```

It installs any missing packages, starts the server at http://localhost:8000 (this computer only) and opens your browser. The dashboard has four tabs:

- **Live Control Center:** the *Run Live Market Scan* button, a live progress log, and when data was last fetched.
- **Market & Competitor Radar:** today's tagged news ranked by investor relevance, the scout's three topic picks, trending keywords and competitor hooks.
- **AI Content Studio:** the 60-second Hinglish reel, the carousel (Instagram/LinkedIn) and the SEO blog.
  - Each has *1-Click Copy*, *.md / .txt* download, its compliance verdict and an Approve / Reject step.
  - The *SEBI/AMFI Compliance Verified* badge means it passed the automated checks; a person still has to approve it.
- **RAG Knowledge Base:** what's indexed, a box to add an article URL or pasted text, and which `.env` keys are set (values are never shown).

If `.env` has no API key for the chosen provider, the app starts in **demo mode**. News and AMFI data are still fetched live, but the AI steps return built-in samples, stored in a separate sandbox. Use `python app.py --demo` to force it. API docs: http://localhost:8000/api/docs.

Only one process can open the local vector store at a time, so don't run the CLI commands below while the dashboard is running.

## Setup (Windows, PowerShell)

```powershell
python -m venv .venv
```
```powershell
.venv\Scripts\python -m pip install -r requirements.txt
```
```powershell
Copy-Item .env.example .env
```

Edit `.env`: set `GEMINI_API_KEY` (from https://aistudio.google.com/apikey), `DISTRIBUTOR_NAME`, `ARN`, `WEBSITE` and `CALCULATOR_URL`. Check which models your key can use:

```powershell
.venv\Scripts\python -m mfd_agent models
```

On the Gemini free tier, set `MAX_PARALLEL_CALLS=1` if you see 429 (rate limit) errors. The client already retries them with backoff.

Load your approved explainers and the compliance playbook (edit the files in `knowledge/` first):

```powershell
.venv\Scripts\python -m mfd_agent index-knowledge
```

## Daily use

```powershell
.venv\Scripts\python -m mfd_agent run
```
```powershell
.venv\Scripts\python -m mfd_agent review
```
```powershell
.venv\Scripts\python -m mfd_agent approve 2026-12-08_t1_blog --by "Your Name"
```

| Command | What it does |
|---|---|
| `run` | Full pipeline. `--skip-ingest` reuses today's data; `--date YYYY-MM-DD` sets the run date |
| `run --dry-run` | Offline test: real feeds, fixture outputs instead of the model, separate sandbox store. Costs nothing |
| `models` | List the Gemini models your key can use |
| `ingest` | Fetch only |
| `review` / `approve` / `reject` | Human approval queue (assets that failed compliance can't be approved) |
| `costs` | Token usage and estimated USD per day (Gemini prices are approximate paid-tier rates) |

**Schedule it** (07:00 daily) with Windows Task Scheduler:

```powershell
schtasks /Create /SC DAILY /ST 07:00 /TN "MFD Content Agent" /TR "\"$PWD\.venv\Scripts\python.exe\" -m mfd_agent run" /F
```

## Where things live

| Path | Contents |
|---|---|
| `mfd_agent/` | Code: `ingest`, `enrich`, `rag`, `market_data`, `agents`, `compliance_rules`, `prompts`, `pipeline` (LangGraph), `render` |
| `knowledge/evergreen/*.md` | Your approved explainers (split on `## ` headings) |
| `knowledge/compliance/playbook.md` | Compliance playbook, also given to the agents as context |
| `knowledge/swipe_file.csv` | Manually saved LinkedIn/Instagram hooks (LinkedIn has no API for others' posts) |
| `outputs/<date>/` | `REVIEW.md`, scout report and one JSON per asset (asset + compliance report) |
| `%LOCALAPPDATA%\mfd_agent\` | SQLite store and Qdrant index. Kept outside OneDrive because sync locks break Qdrant writes |

## Tests

```powershell
.venv\Scripts\python -m pytest -q tests
```

## Not built yet (blueprint Weeks 3–4)

- Auto-publishing (Instagram Graph API, WordPress REST, YouTube upload). Assets stop at human approval.
- Instagram Business Discovery listening and DataForSEO search-volume data. The scout infers trends from news plus the YouTube/swipe-file hooks.
- WhatsApp opt-in flow, CRM sync and the performance feedback loop.
- Index closes from a licensed market-data feed. Market numbers currently come from AMFI NAVs only (category-level day-on-day change once two NAV dates are stored).

The compliance rules are a first filter, not legal sign-off. Have your compliance lead review `compliance_rules.py` and `knowledge/compliance/playbook.md` against current SEBI/AMFI guidance.
