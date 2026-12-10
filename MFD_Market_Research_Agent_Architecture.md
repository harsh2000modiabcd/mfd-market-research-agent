# Market Research & Content Generation Agent (RAG) — Architecture Blueprint
### For a newly launched AMFI-registered Mutual Fund Distributor (MFD) · Target: ₹1,000 Cr AUM

> **Scope note.** This is a system design, not legal advice. Every compliance rule below should be checked against the current SEBI MF advertising code, AMFI's Code of Conduct / MFD advertisement guidelines and your empanelled AMCs' requirements before go-live. Model prices are Anthropic list prices (Dec 2026); all other prices are approximate and should be re-checked. FX assumption: **₹88 = $1**.

---

## 0. Design Principles

| Principle | What it means in the system |
|---|---|
| **Compliance is a gate, not a style** | Nothing publishes without (a) deterministic rule checks, (b) a grounded-claims check against RAG sources, (c) a human approval click. |
| **Numbers come from tables, not embeddings** | NAVs, AUM, SIP inflows, index levels live in Postgres and are fetched by tool calls. The vector store holds *narrative* (news, circulars, explainers). This kills most hallucinated-number risk. |
| **Freshness without retraining** | Daily incremental ingestion + recency-weighted retrieval + TTL archiving. The LLM is never fine-tuned. |
| **Education, not advice** | An MFD distributes; it does not give personalised investment advice. Public content stays generic and educational ("what SIPs do in a falling market"), never "buy scheme X". |
| **Cheap model for volume, strong model for judgment** | Claude Haiku 5.5 for tagging/summarising hundreds of articles; Claude Opus 5.5 for scouting synthesis and writing; Claude Sonnet 5.5 as the compliance judge. |

---

## 1. End-to-End Agent & RAG Architecture

### 1.1 Text-based flow diagram

```
┌──────────────────────────── LAYER 1: INGESTION (daily, 05:30–06:30 IST) ────────────────────────────┐
│                                                                                                      │
│  NEWS (RSS + permitted fetch)      OFFICIAL DATA (structured)        SOCIAL LISTENING                │
│  • ET Markets / ET Wealth RSS      • AMFI NAVAll.txt (daily NAV)     • YouTube Data API v3           │
│  • Mint Markets / Money RSS        • AMFI monthly AUM & flows        •   (search + videos.list)      │
│  • Moneycontrol MF/Markets RSS     • mfapi.in (NAV history)          • Instagram Graph API           │
│  • Business Standard PF RSS        • SEBI circulars RSS              •   Business Discovery          │
│  • Value Research (manual/licensed)• RBI press releases RSS          • LinkedIn: manual swipe file   │
│                                    • Index closes (licensed feed)    • Google Trends / DataForSEO    │
│        │                                   │                                 │                       │
│        ▼                                   ▼                                 ▼                       │
│  [n8n Cron] → [Fetcher workers (Python, httpx + trafilatura)] → raw_documents (Postgres + S3/R2)    │
└──────────────────────────────────────────────┬───────────────────────────────────────────────────────┘
                                               ▼
┌──────────────────────────── LAYER 2: PROCESSING & ENRICHMENT ───────────────────────────────────────┐
│  1. Clean & normalise (boilerplate removal, language detect: en / hi / hinglish)                    │
│  2. De-duplicate (URL canonicalisation + MinHash near-dup on wire stories)                           │
│  3. Enrich with Claude Haiku 5.5 (structured output):                                                │
│       summary · fund_categories · entities · sentiment · event_type · investor_relevance (0–1)      │
│  4. Chunk (see 1.3) → embed (dense + sparse) → upsert to Qdrant                                     │
│  5. Numeric facts → Postgres tables (nav_daily, amfi_flows_monthly, index_close_daily)             │
└──────────────────────────────────────────────┬───────────────────────────────────────────────────────┘
                                               ▼
┌──────────────────────────── LAYER 3: KNOWLEDGE STORE ───────────────────────────────────────────────┐
│  Qdrant collections:                                                                                 │
│    • news_live        (≤ 90 days, recency-boosted)                                                   │
│    • news_archive     (> 90 days, searched only on demand)                                           │
│    • regulatory       (SEBI/AMFI circulars, ad code, internal compliance playbook) — never expires   │
│    • evergreen_edu    (your own approved explainers: SIP, STP, asset allocation, taxation basics)    │
│    • competitor_hooks (hook text, format, engagement stats from social listening)                    │
│  Postgres: structured market data · content registry · approvals log · leads (CRM)                   │
└──────────────────────────────────────────────┬───────────────────────────────────────────────────────┘
                                               ▼
┌──────────────────────────── LAYER 4: MULTI-AGENT ORCHESTRATION (LangGraph, 07:00 IST) ──────────────┐
│                                                                                                      │
│   ┌─────────────────────────┐     ScoutReport.json     ┌─────────────────────────────┐               │
│   │ AGENT 1                 │ ───────────────────────▶ │ AGENT 3                     │               │
│   │ Market & Competitor     │                          │ Content & Lead-Gen Engine   │               │
│   │ Scout (Opus 5.5)        │                          │ (Opus 5.5)                  │               │
│   │ tools: rag_search,      │                          │ tools: rag_search, sql_query│               │
│   │ sql_query, trends_api   │                          │ → Reel · Carousel · Blog    │               │
│   └─────────────────────────┘                          └──────────────┬──────────────┘               │
│                                                                       │ drafts                      │
│                                                                       ▼                             │
│                                   ┌───────────────────────────────────────────────┐                 │
│                                   │ AGENT 2  Compliance & Trust Filter            │                 │
│                                   │  2a. Deterministic rules engine (regex/lists) │                 │
│                                   │  2b. Claim extraction + source verification   │                 │
│                                   │      (Sonnet 5.5 vs. RAG chunks + SQL facts)  │                 │
│                                   │  2c. Tone/risk-framing judge                  │                 │
│                                   └──────┬─────────────────────────┬──────────────┘                 │
│                              FAIL (≤2 revision loops)          PASS │                                │
│                                   │ back to Agent 3                 ▼                                │
│                                   └──────────────▶     HUMAN APPROVAL (n8n → Slack/Telegram card)    │
└──────────────────────────────────────────────────────────────────────┬───────────────────────────────┘
                                                                       ▼
┌──────────────────────────── LAYER 5: DISTRIBUTION & FEEDBACK ───────────────────────────────────────┐
│  Publish: Instagram Graph API (content publishing) · YouTube upload API · LinkedIn (manual / API     │
│           for org pages) · WordPress REST API (blog)                                                 │
│  Lead capture: SIP calculator / goal planner landing page → WhatsApp Business API opt-in → CRM     │
│  Feedback: 24h/72h engagement pulled back → content_performance table → next day's Scout ranking   │
│  Archive: every published asset + sources + approver + timestamp (audit trail)                       │
└──────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

### 1.2 Data Ingestion Layer — source matrix

| Source | Method | Frequency | What is stored | Legal / ToS note |
|---|---|---|---|---|
| ET Markets, Mint, Moneycontrol, Business Standard | Publisher **RSS feeds**; full-text fetch only where ToS permits | Every 2h, 05:00–22:00 | Headline, RSS summary, URL, timestamp; full text only if permitted | Never republish article text. Content is *derived insight + attribution link*. |
| Value Research | No public API — licensed data or manual review | Weekly | Category-level notes only | Don't scrape. |
| AMFI NAV | `https://www.amfiindia.com/spages/NAVAll.txt` | Daily 23:00 | `nav_daily` table | Public data. |
| AMFI industry data | Monthly AUM / net-flows / SIP data releases | Monthly (~10th) | `amfi_flows_monthly` | Public; cite "Source: AMFI, <month>". |
| mfapi.in | REST (`/mf/{scheme_code}`) | On demand | NAV history for category-level charts | Community API — cache, don't hammer. |
| SEBI / RBI | Circulars & press-release RSS | Daily | Full text → `regulatory` collection | Public. |
| Index closes (Nifty 50, Sensex, etc.) | Licensed market-data vendor (or broker API you're entitled to) | Daily EOD | `index_close_daily` | Exchange data has licensing terms; avoid unofficial scrapers in production. |
| YouTube (competitors) | YouTube Data API v3 `search.list` + `videos.list` | Daily | Title, description, publish date, views, likes, comments, duration | Official API; 10,000 units/day default quota (`search.list` = 100 units). |
| Instagram (competitors) | Graph API **Business Discovery** (needs your own IG Business account) | Daily | Captions, media type, like/comment counts of public Business/Creator accounts | Official route; avoid scraping logged-in pages. |
| LinkedIn | No API for others' posts → team saves 5 posts/day into an Airtable/Notion "swipe file" which n8n ingests | Daily | Hook text, format, reactions | Third-party scrapers violate LinkedIn ToS — don't. |
| Search demand | Google Trends (via DataForSEO Trends endpoint) + DataForSEO keyword volume | Daily / weekly | Rising queries for "SIP", "mutual fund", "ELSS", "NFO", Hindi variants | Paid API, pay-as-you-go. |

**Competitor watch-list:** 15–25 accounts (large MFD/RIA-adjacent creators, AMC handles, fintech apps). Store per-post engagement rate = (likes + comments) / followers, so a hook is scored against the account's own baseline, not raw counts.

### 1.3 RAG & Knowledge Store

**Chunking strategy**

| Doc type | Chunker | Size / overlap | Header prepended to every chunk |
|---|---|---|---|
| News article | Paragraph-aware recursive splitter | 400–500 tokens / 60 tokens | `"{source} · {published_at} · {title}"` |
| SEBI/AMFI circular | Section/heading-aware (split on numbered clauses) | 300–800 tokens, no overlap across clauses | `"{issuer} circular {ref_no} dated {date} · Clause {n}"` |
| Evergreen explainers (your own) | Heading-aware | 300–500 / 50 | `"Evergreen · {topic} · approved {date}"` |
| Social hooks | One post = one chunk | — | `"{platform} · @{handle} · ER {engagement_rate}"` |

**Embeddings & retrieval**

| Component | Recommendation | Why |
|---|---|---|
| Dense embedding | **BGE-M3** (open-source, self-hosted on the VPS) — or Voyage `voyage-3.5-lite` if you prefer managed | Multilingual (English + Hindi + Hinglish), long context; ~300 docs/day is light enough for CPU. |
| Sparse | BGE-M3 sparse output or Qdrant's BM25/`bm42` | Exact matches on fund names, tickers, "ELSS", "SIP stoppage ratio". |
| Vector DB | **Qdrant** (self-hosted Docker, or Qdrant Cloud free tier to start) | Native hybrid search, payload filtering, cheap. |
| Reranker | `bge-reranker-v2-m3` (self-hosted) | Lifts precision of the top-8 sent to the LLM. |
| Recency | Score = `0.7 · hybrid_score + 0.3 · exp(-age_days / 7)` on `news_live` | Today's news wins ties; evergreen collections have no decay. |
| Lifecycle | Nightly job moves `news_live` points older than 90 days → `news_archive` | Keeps the hot index small and fresh. |

**Metadata (Qdrant payload) schema**

```json
{
  "chunk_id": "news_2026-12-07_et_8f3a2c_03",
  "doc_id": "et_8f3a2c",
  "collection": "news_live",
  "source": "Economic Times",
  "source_url": "https://economictimes.indiatimes.com/...",
  "published_at": "2026-12-07T06:15:00+05:30",
  "ingested_at": "2026-12-07T06:22:41+05:30",
  "language": "en",
  "doc_type": "news",
  "event_type": "market_move | fund_flow | regulatory | rate_decision | nfo | tax | macro | earnings",
  "fund_categories": ["large_cap", "flexi_cap", "elss", "liquid", "gilt", "hybrid_balanced_advantage"],
  "asset_class": ["equity", "debt", "gold", "hybrid"],
  "entities": {"indices": ["NIFTY 50"], "amcs": [], "regulators": ["SEBI"], "people": []},
  "sentiment": {"label": "negative", "score": -0.42},
  "investor_relevance": 0.81,
  "audience": ["retail", "hni", "nri"],
  "compliance_sensitivity": "high | medium | low",
  "dedup_cluster_id": "mh_77120",
  "ttl_bucket": "live_90d"
}
```

**Structured tables (Postgres) used via `sql_query` tool**

```sql
nav_daily(scheme_code, scheme_name, amc, category, nav, nav_date)
amfi_flows_monthly(month, category, gross_inflow_cr, net_inflow_cr, aum_cr, sip_inflow_cr, sip_accounts)
index_close_daily(index_name, close, change_pct, trade_date)
content_registry(asset_id, type, topic, status, sources jsonb, compliance_report jsonb, approved_by, approved_at, published_urls jsonb)
content_performance(asset_id, platform, hours_since_publish, reach, saves, shares, comments, link_clicks, leads)
leads(lead_id, source_asset_id, channel, consent_ts, consent_text_version, goal, ticket_band, stage)
```

### 1.4 Multi-Agent Orchestration

**Orchestrator choice:** **LangGraph** for the agent graph (typed state, conditional edges for the compliance revision loop, checkpointing) + **n8n** (self-hosted) for cron, fetchers, approval cards, publishing and CRM webhooks. CrewAI is fine for prototyping, but the compliance loop needs explicit, auditable control flow; LangGraph is better there.

```
State = {date, scout_report, drafts[], compliance_reports[], revision_count, approved_assets[]}

START → scout → generate_assets → compliance_check
compliance_check --(all PASS)--> human_approval_queue → END
compliance_check --(any FAIL & revision_count < 2)--> revise_assets → compliance_check
compliance_check --(FAIL & revision_count ≥ 2)--> escalate_to_human (asset dropped for the day) → END
```

#### Agent 1 — Market & Competitor Scout

| | |
|---|---|
| Model | Claude Opus 5.5 (`claude-opus-5-5`), effort `medium` |
| Inputs | Last 24h `news_live` (filtered `investor_relevance ≥ 0.6`), last 30d `competitor_hooks`, Trends deltas, yesterday's `content_performance` |
| Tools | `rag_search(query, filters)`, `sql_query(sql)` (read-only role), `trends_lookup(keywords)` |
| Output | `ScoutReport` (structured output) |

**System prompt (abridged)**
```
You are the market research scout for an AMFI-registered Mutual Fund Distributor in India.
Goal: pick the 3 topics today that (1) Indian retail/HNI investors are actively worried or curious
about, (2) we can explain educationally and accurately, (3) map to an investor action that
naturally leads to a conversation with a distributor (start/continue SIP, rebalance, goal plan,
tax-saving, emergency fund).
Rules:
- Every factual claim must carry a source chunk_id or a SQL query you ran.
- Prefer topics with rising search demand AND news coverage. Penalise topics that only work as
  return-chasing ("which fund gave 60%").
- Never pick a topic whose natural framing is a specific scheme recommendation or a return promise.
- Use competitor hooks for FORMAT inspiration only; never copy wording.
Return JSON matching the ScoutReport schema.
```

**`ScoutReport` schema**
```json
{
  "report_date": "2026-12-07",
  "market_snapshot": {
    "facts": [
      {"fact": "Nifty 50 closed {x}% lower on {date}", "source": "sql:index_close_daily", "query_id": "q_01"}
    ],
    "mood": "risk_off | neutral | risk_on"
  },
  "trending_keywords": [
    {"keyword": "sip stop or continue", "lang": "en", "trend_delta_7d_pct": 140, "search_volume_band": "10k-100k"},
    {"keyword": "sip band kare ya nahi", "lang": "hinglish", "trend_delta_7d_pct": 95, "search_volume_band": "1k-10k"}
  ],
  "competitor_patterns": [
    {"format": "reel_talking_head_with_text_overlay", "hook_archetype": "myth_vs_fact",
     "median_engagement_rate": 0.047, "example_chunk_ids": ["hook_ig_1182"]}
  ],
  "aum_growth_triggers": [
    {"trigger": "volatility-driven SIP pause anxiety", "investor_action": "continue_sip",
     "lead_magnet": "SIP-in-falling-markets calculator", "est_intent": "high"}
  ],
  "selected_topics": [
    {
      "topic_id": "t1",
      "title": "Should you pause your SIP when markets fall?",
      "angle": "rupee-cost averaging explained with neutral, illustrative numbers",
      "audience": ["retail"],
      "evidence": ["news_2026-12-07_et_8f3a2c_03", "sql:amfi_flows_monthly:q_02"],
      "risk_flags": ["avoid implying future recovery is certain"],
      "priority_score": 0.88
    }
  ]
}
```

#### Agent 2 — Compliance & Trust Filter

Three layers, in this order (cheapest first):

**2a. Deterministic rules engine (Python, no LLM)**

| Rule ID | Check | Action |
|---|---|---|
| R01 | Banned phrases: *guaranteed, assured returns, risk-free, safe returns, sure-shot, double your money, best fund, no loss, fixed returns* (+ Hindi/Hinglish variants: *pakka return, guaranteed munafa, zero risk*) | Hard FAIL |
| R02 | Standard warning present verbatim: *"Mutual Fund investments are subject to market risks, read all scheme related documents carefully."* | Hard FAIL if missing |
| R03 | Distributor identity present: name, "AMFI-registered Mutual Fund Distributor", ARN | Hard FAIL if missing |
| R04 | Prohibited self-description: *advisor, adviser, wealth manager, financial planner, IFA* (MFD is not a SEBI-registered Investment Adviser) | Hard FAIL |
| R05 | Any return / performance figure → must have source + as-of date, and the *"Past performance may or may not be sustained in future"* line | FAIL if missing |
| R06 | Specific scheme name mentioned in public content | Route to human (default: disallow in daily content) |
| R07 | Third-party logos/brands (AMC logos, "Mutual Fund Sahi Hai") | Route to human |
| R08 | Video: disclaimer on screen ≥ the duration your compliance team sets AND voiced at normal pace | FAIL if `disclaimer_voiced=false` |
| R09 | Tax statements → must cite current-FY rule source chunk from `regulatory` | FAIL if uncited |
| R10 | Lead form copy contains consent text + privacy-policy link (DPDP Act) | FAIL if missing |

**2b. Grounded-claims verification (Claude Sonnet 5.5, `claude-sonnet-5-5`)**
1. Extract every factual/numeric claim from the draft into a list.
2. For each claim, look up the cited `chunk_id` / SQL result; judge `SUPPORTED | PARTIAL | UNSUPPORTED | CONTRADICTED`.
3. Any `UNSUPPORTED/CONTRADICTED` → FAIL with a fix instruction.

**2c. Tone & framing judge** — scores 1–5 on: fear-mongering, FOMO/return-chasing, implied certainty about markets, balanced risk framing, educational value.  PASS requires every score ≥ 4.

**`ComplianceReport` schema**
```json
{
  "asset_id": "2026-12-07_t1_reel",
  "verdict": "PASS | FAIL | NEEDS_HUMAN",
  "rule_results": [
    {"rule_id": "R02", "status": "PASS"},
    {"rule_id": "R05", "status": "FAIL", "detail": "'SIP inflows hit a record' has no as-of month"}
  ],
  "claims": [
    {"claim": "Monthly SIP inflows were ₹{x} Cr in {month}", "cited": "sql:amfi_flows_monthly:q_02",
     "status": "SUPPORTED"},
    {"claim": "Markets always recover within a year", "cited": null, "status": "UNSUPPORTED",
     "fix": "Remove; replace with 'historically, markets have been volatile in the short term; past
             performance may or may not be sustained'"}
  ],
  "tone_scores": {"fear": 5, "fomo": 4, "certainty": 2, "balance": 4, "educational": 5},
  "revision_instructions": ["Remove certainty language in scene 3", "Add as-of date to SIP figure"],
  "model": "claude-sonnet-5-5",
  "checked_at": "2026-12-07T07:42:10+05:30"
}
```

#### Agent 3 — Content & Lead-Gen Engine
| | |
|---|---|
| Model | Claude Opus 5.5, effort `medium` (raise to `high` for blogs if quality lags) |
| Inputs | One `selected_topic` + its evidence chunks + brand voice guide + approved CTA library |
| Output | `ReelScript`, `Carousel`, `BlogPost` (structured outputs, schemas in §2) |
| Revision | Receives `revision_instructions` from Agent 2 and returns the full corrected asset |

---

## 2. Automated Daily Content Generation Pipeline

### 2.1 Daily schedule (IST)

| Time | Step | Owner |
|---|---|---|
| 05:30 | Ingest news, social, trends | n8n + fetchers |
| 06:30 | Enrich, chunk, embed, upsert | Haiku 5.5 + Qdrant |
| 07:00 | Scout → ScoutReport | Agent 1 |
| 07:15 | Generate 1 Reel + 1 Carousel + 1 Blog (top topic; topics 2–3 held as backups) | Agent 3 |
| 07:30 | Compliance loop (max 2 revisions) | Agent 2 |
| 08:00 | Approval card to Slack/Telegram: Approve / Edit / Reject | Human (MFD principal) |
| 09:00 | Blog live (WordPress); carousel scheduled 12:30; reel recorded and posted 19:30 | n8n + creator |
| +24h / +72h | Pull metrics → `content_performance` | n8n |

### 2.2 Shared prompt preamble (cached system prompt for all three assets)

```
ROLE: You write educational content for {DISTRIBUTOR_NAME}, an AMFI-registered Mutual Fund
Distributor (ARN-{ARN}). Audience: Indian retail and HNI investors, mostly first/second-
generation investors, aged 25–50.

VOICE: Calm, clear, trustworthy, slightly warm. Plain English (or Hinglish if LANGUAGE=hinglish).
Explain, never hype. Short sentences.

NON-NEGOTIABLE RULES
1. Never promise, imply or estimate future returns. No "guaranteed", "assured", "safe", "risk-free",
   "best fund", "double your money".
2. Never recommend a specific scheme. Talk about categories and behaviours (SIP discipline,
   asset allocation, goal planning).
3. Never call {DISTRIBUTOR_NAME} an advisor/adviser/planner. Use "Mutual Fund Distributor".
4. Every number must come from EVIDENCE below, with its source and as-of date. If a number is not
   in EVIDENCE, do not use it. Illustrative examples must be labelled "Illustrative only" and use
   round, assumed figures, not projections.
5. Include the standard warning exactly:
   "Mutual Fund investments are subject to market risks, read all scheme related documents carefully."
6. If any past performance is mentioned, add: "Past performance may or may not be sustained in future."
7. Market commentary must acknowledge uncertainty ("no one can predict short-term moves").
8. CTAs invite education or a conversation (calculator, guide, call), never "invest now before it's late".

EVIDENCE: {top_8_chunks_with_ids_and_dates}  {sql_results_with_query_ids}
CTA LIBRARY: {approved_ctas}
```

### 2.3 Deliverable 1 — Short-Form Video Script (Reels/Shorts, 45–60 s)

**Task prompt**
```
Write a 45–60 second vertical video script on TOPIC: {topic.title}, ANGLE: {topic.angle}.
Structure: HOOK (0–3s) → CONTEXT (3–15s) → INSIGHT (15–40s) → TAKEAWAY (40–50s) → CTA + DISCLAIMER (50–60s).
- Hook ≤ 12 words, pattern: {competitor_pattern.hook_archetype}, no fear-bait.
- Each scene: spoken line, on-screen text (≤ 7 words), B-roll/visual suggestion.
- ~140–150 spoken words total.
- Disclaimer must be both on screen and spoken.
Return JSON matching ReelScript.
```

**`ReelScript` schema**
```json
{
  "asset_id": "2026-12-07_t1_reel",
  "topic_id": "t1",
  "language": "en | hi | hinglish",
  "duration_sec": 55,
  "hook": {"spoken": "Markets fell. Should your SIP stop too?", "on_screen": "Pause your SIP?", "archetype": "question"},
  "scenes": [
    {"t_start": 0,  "t_end": 3,  "section": "hook",     "spoken": "...", "on_screen": "...", "visual": "Founder to camera, red ticker overlay"},
    {"t_start": 3,  "t_end": 15, "section": "context",  "spoken": "...", "on_screen": "...", "visual": "Chart: index close (source caption)", "evidence_ids": ["sql:index_close_daily:q_01"]},
    {"t_start": 15, "t_end": 40, "section": "insight",  "spoken": "...", "on_screen": "Same ₹ → more units", "visual": "Animated unit-buying illustration — 'Illustrative only'"},
    {"t_start": 40, "t_end": 50, "section": "takeaway", "spoken": "...", "on_screen": "Goal first, noise later", "visual": "Checklist"},
    {"t_start": 50, "t_end": 60, "section": "cta",      "spoken": "...", "on_screen": "Comment 'SIP' for the calculator", "visual": "Logo + ARN"}
  ],
  "cta": {"type": "comment_keyword_to_dm", "keyword": "SIP", "destination": "whatsapp_optin_flow_sip_calc"},
  "disclaimer": {"text": "Mutual Fund investments are subject to market risks, read all scheme related documents carefully.", "on_screen": true, "voiced": true},
  "distributor_tag": "{DISTRIBUTOR_NAME} | AMFI-registered Mutual Fund Distributor | ARN-{ARN}",
  "caption": "...",
  "hashtags": ["#SIP", "#MutualFunds", "#InvestorEducation"],
  "sources": [{"id": "news_2026-12-07_et_8f3a2c_03", "url": "...", "as_of": "2026-12-07"}]
}
```

### 2.4 Deliverable 2 — Carousel / Post (Instagram & LinkedIn)

**Task prompt**
```
Create an 8-slide carousel on TOPIC: {topic.title}. Purpose: build trust by making the investor
feel smarter and calmer, not urgent.
Slide plan: 1 Hook · 2 What happened (sourced) · 3 Why it matters to you · 4–6 Three
principles/mistakes/myths · 7 Simple action checklist · 8 CTA + disclaimer + ARN.
Each slide: headline ≤ 8 words, body ≤ 30 words, visual note.
Also write: Instagram caption (≤ 150 words) and a LinkedIn post version (≤ 220 words, more analytical).
Return JSON matching Carousel.
```

**`Carousel` schema**
```json
{
  "asset_id": "2026-12-07_t1_carousel",
  "topic_id": "t1",
  "slides": [
    {"n": 1, "role": "hook",       "headline": "Markets fell. Now what?", "body": "", "visual": "Bold type on brand navy"},
    {"n": 2, "role": "context",    "headline": "What happened this week", "body": "...", "evidence_ids": ["..."], "source_caption": "Source: NSE, as of 06-Dec-2026"},
    {"n": 3, "role": "relevance",  "headline": "...", "body": "..."},
    {"n": 4, "role": "principle",  "headline": "...", "body": "..."},
    {"n": 5, "role": "principle",  "headline": "...", "body": "..."},
    {"n": 6, "role": "principle",  "headline": "...", "body": "..."},
    {"n": 7, "role": "checklist",  "headline": "Your 3-step check", "body": "1) ... 2) ... 3) ..."},
    {"n": 8, "role": "cta",        "headline": "Plan, don't panic", "body": "Get the free SIP goal calculator — link in bio.",
     "footer": "{DISTRIBUTOR_NAME} | AMFI-registered MFD | ARN-{ARN}. Mutual Fund investments are subject to market risks, read all scheme related documents carefully."}
  ],
  "instagram_caption": "...",
  "linkedin_post": "...",
  "alt_text": ["...per slide..."],
  "cta": {"type": "link_in_bio", "destination": "https://{domain}/sip-calculator?utm_source=ig&utm_campaign=2026-12-07_t1"},
  "sources": []
}
```

### 2.5 Deliverable 3 — SEO Blog Post (600–800 words)

**Task prompt**
```
Write a 600–800 word blog post.
PRIMARY KEYWORD: {primary_keyword}  SECONDARY: {secondary_keywords[]}  (from ScoutReport)
Search intent: {informational}. Reader: a salaried investor who just saw the news.
Structure:
- H1 containing the primary keyword (≤ 60 chars)
- Intro (≤ 80 words) answering the query directly
- 3–4 H2 sections; one must be "What this means for your SIP/goals"
- One "Illustrative example" box, clearly labelled, assumed round numbers, no projections
- A mid-article lead magnet block (calculator or checklist)
- FAQ section: 3 Q&As written for People-Also-Ask
- Closing CTA + disclaimer + distributor identity + "Sources" list with dates
Return JSON matching BlogPost; body in Markdown.
```

**`BlogPost` schema**
```json
{
  "asset_id": "2026-12-07_t1_blog",
  "slug": "should-you-pause-sip-when-markets-fall",
  "seo": {
    "title_tag": "Should You Pause Your SIP When Markets Fall? | {Brand}",
    "meta_description": "≤155 chars ...",
    "primary_keyword": "pause sip when market falls",
    "secondary_keywords": ["sip in volatile market", "rupee cost averaging"],
    "schema_org": ["Article", "FAQPage"]
  },
  "word_count": 742,
  "outline": ["H1 ...", "H2 ...", "H2 ...", "H2 What this means for your SIP", "H2 FAQs"],
  "body_markdown": "...",
  "lead_magnet": {"type": "calculator", "name": "SIP Goal Planner", "placement": "after_h2_2",
                  "form_fields": ["name", "mobile", "goal", "monthly_amount_band"],
                  "consent_text_version": "v3"},
  "faq": [{"q": "...", "a": "..."}],
  "internal_links": ["/what-is-sip", "/asset-allocation-basics"],
  "disclaimer_block": "Mutual Fund investments are subject to market risks, read all scheme related documents carefully. {DISTRIBUTOR_NAME} is an AMFI-registered Mutual Fund Distributor (ARN-{ARN}). This article is for education only and is not investment advice.",
  "sources": [{"title": "...", "publisher": "AMFI", "url": "...", "as_of": "2026-11"}]
}
```

### 2.6 Implementation notes for the generation calls

- Use **structured outputs** (`output_config.format` with the JSON schemas above) so drafts always parse; don't rely on prefill (not supported on current Claude models).
- Put the shared preamble + brand guide + CTA library first and mark it with `cache_control` — it's identical every day, so prompt caching cuts most of the repeated input cost.
- Run the Haiku enrichment of ~300 articles via the **Message Batches API** (50% cheaper, results within the morning window).
- Check `stop_reason` before parsing (handle `refusal` / `max_tokens`); log every request/response pair against `asset_id` for the audit trail.

---

## 3. Tech Stack, Costs & 30-Day Roadmap

### 3.1 Recommended stack

| Layer | Lean pick (launch) | Upgrade path (scale) |
|---|---|---|
| Orchestration (agents) | LangGraph (Python) | LangGraph Platform / own k8s |
| Workflow, cron, approvals, publishing | n8n self-hosted | n8n Cloud / Temporal |
| Fetching & parsing | httpx + feedparser + trafilatura | Apify actors for permitted sources |
| LLMs | Haiku 5.5 (enrich) · Opus 5.5 (scout/write) · Sonnet 5.5 (compliance judge) | Same; tune `effort` per route |
| Embeddings + rerank | BGE-M3 + bge-reranker-v2-m3 (self-hosted) | Voyage / GPU inference |
| Vector DB | Qdrant (Docker on VPS) | Qdrant Cloud managed |
| Relational DB | Postgres (Supabase free tier or on VPS) | Supabase Pro |
| Hosting | 1 VPS, 4 vCPU / 8 GB (Hetzner / DigitalOcean) | 2 VPS + managed DB |
| Keyword/trend data | DataForSEO (pay-as-you-go) | + Ahrefs/Semrush |
| Blog / landing pages | WordPress + RankMath, or Next.js on Vercel | — |
| Lead capture & nurture | WhatsApp Business Platform via a BSP (Interakt / AiSensy / Gupshup) + Zoho CRM / HubSpot free | Full CRM + MF platform integration (BSE StAR MF / NSE NMF II via your platform provider) |
| Video production | Phone + lavalier mic + CapCut; optional HeyGen/ElevenLabs only with clear AI disclosure | In-house editor |
| Monitoring | Langfuse (self-hosted) for traces/evals; Uptime Kuma | — |

### 3.2 Estimated monthly running cost (INR, ₹88/$)

**LLM token budget (per day, before caching):**

| Route | Model | Input tok/day | Output tok/day | $/day |
|---|---|---|---|---|
| Enrichment of ~300 articles (Batch, −50%) | Haiku 5.5 ($0.10 / $0.50 per M) | 450K | 40K | ≈ $0.03 |
| Scout | Opus 5.5 ($4 / $20 per M) | 80K | 6K | ≈ $0.44 |
| 3 assets + up to 2 revisions | Opus 5.5 | 150K | 35K | ≈ $1.30 |
| Compliance (claims + tone) | Sonnet 5.5 ($2 / $10 per M) | 120K | 12K | ≈ $0.36 |
| **Total** | | | | **≈ $2.1/day ≈ $65/mo** |

With prompt caching on the shared preamble/evidence, expect roughly 30–50% lower.

| Line item | Lean (₹/mo) | Growth (₹/mo) |
|---|---|---|
| Claude API (above) | 4,000 – 6,000 | 12,000 – 20,000 (Hindi variants, more assets) |
| VPS (n8n, Qdrant, Postgres, embeddings) | 1,500 – 3,000 | 6,000 – 10,000 |
| DataForSEO / trends | 1,500 – 3,000 | 5,000 – 8,000 |
| WhatsApp BSP + conversation charges | 2,500 – 5,000 | 10,000 – 25,000 |
| CRM | 0 (free tier) | 3,000 – 8,000 |
| Domain, hosting for blog, email | 800 – 1,500 | 2,000 – 4,000 |
| Design/video tools (Canva Pro, CapCut Pro) | 1,000 – 1,500 | 3,000 |
| **Total tech run-rate** | **≈ ₹11,000 – 20,000** | **≈ ₹40,000 – 80,000** |
| Paid amplification (Meta/YouTube ads) — separate budget | ₹30,000 – 75,000 | ₹2 – 5 lakh |

The software is cheap. The real costs are the human reviewer's time (30–45 min/day) and the ad budget.

### 3.3 30-Day build-and-launch roadmap

| Week | Build | Launch / Ops | Exit criteria |
|---|---|---|---|
| **Week 1 — Foundations & compliance spec** | VPS, Docker (n8n, Qdrant, Postgres, Langfuse). RSS + AMFI + SEBI fetchers. Postgres schemas. Write the **compliance playbook** (banned lists, required lines, tone rubric) and load it into `regulatory`. Brand voice guide + CTA library. | Set up IG Business, YouTube channel, LinkedIn page, WhatsApp Business number, website with ARN + disclaimer + privacy policy. | 7 days of clean ingestion; playbook signed off by the MFD principal. |
| **Week 2 — RAG + Scout** | Haiku enrichment (Batch), chunking, BGE-M3 hybrid index, reranker, recency scoring, TTL job. YouTube + IG Business Discovery listeners, LinkedIn swipe-file intake. Agent 1 + `ScoutReport`. | Manually produce 5 posts from Scout output to calibrate taste. | Retrieval eval: ≥ 85% of 40 hand-written queries return a relevant chunk in top-5; Scout picks judged "usable" ≥ 2 of 3 days. |
| **Week 3 — Content + Compliance loop** | Agent 3 (3 schemas), Agent 2 (rules engine + claims verifier + tone judge), LangGraph revision loop, n8n approval cards, content registry & audit log. | Soft-launch: 1 carousel + 1 blog/day; reels 3×/week. Build SIP goal calculator landing page + WhatsApp opt-in flow. | Red-team test: 30 seeded non-compliant drafts → rules+judge catch ≥ 95%; zero un-sourced numbers in approved assets. |
| **Week 4 — Distribution, funnel, feedback** | Auto-publish (IG Graph API, WordPress REST, YouTube upload), UTM tagging, `content_performance` sync, leads table, CRM pipeline stages, weekly KPI dashboard (Metabase). | Full cadence: 1 reel + 1 carousel + 1 blog daily. Start ₹1,000–2,500/day boosting on the top organic post. First webinar announced ("SIP in volatile markets"). | First 100 opted-in leads; lead→call booking tracked end-to-end; daily pipeline runs unattended except the approval click. |

### 3.4 Funnel metrics: what ₹1,000 Cr actually takes

₹1,000 Cr is a **multi-year** target. For a new MFD, 5–7 years is ambitious but plausible; ₹1,000 Cr in 12–24 months from digital content alone is not realistic. Plan backwards:

**AUM composition model (illustrative)**

| Segment | Clients | Avg AUM per client | AUM |
|---|---|---|---|
| Retail SIP investors | 10,000 | ₹6 lakh (5+ yrs of SIPs + market movement) | ₹600 Cr |
| Emerging affluent / NRI | 800 | ₹25 lakh | ₹200 Cr |
| HNI (referrals, webinars, CA/corporate tie-ups) | 130 | ₹1.5 Cr | ₹200 Cr |
| **Total** | **~10,900** | | **₹1,000 Cr** |

Content does most of the work in **retail acquisition and HNI trust-building**. HNI conversion still runs through relationships, events and referrals.

**Monthly funnel needed at steady state (from ~Month 9)**

| Stage | Benchmark rate (assumption — validate with your data) | Monthly volume |
|---|---|---|
| Reach (organic + paid, all platforms) | — | 2,500,000 |
| Profile visits / link clicks | 1.0% of reach | 25,000 |
| Leads (calculator / guide / WhatsApp opt-in) | 8% of clicks | 2,000 |
| Qualified leads (goal + ticket + KYC-ready) | 30% | 600 |
| Discovery calls held | 45% | 270 |
| New investors converted | 35% of calls | ~95 |
| — of which retail SIP | 85 × avg SIP ₹6,000 + avg lumpsum ₹1 lakh | +₹5.1 lakh/mo SIP book; ₹85 lakh lumpsum |
| — of which HNI / affluent | 10 × avg ₹35 lakh | ₹3.5 Cr |
| **Gross new money / month** | | **≈ ₹4.4 Cr + growing SIP book** |

At ~₹4–5 Cr/month you land around ₹350–500 Cr in 5 years (incl. SIP accumulation and market movement, which is **not guaranteed**). To reach ₹1,000 Cr you need either **~2× this funnel by Year 3** or the same funnel plus these levers:
- **Referral engine:** target 25–30% of new clients from referrals by Year 2 (post-onboarding NPS + referral ask).
- **HNI track:** monthly in-person/online seminars, CA/HR partnerships, NRI content.
- **Retention:** SIP continuity > 85% at 24 months; content during drawdowns is a *retention* tool, not just acquisition.
- **Hindi/Hinglish variants** of every asset (cheap with this pipeline, and they reach a larger audience).

**North-star KPIs for the weekly dashboard**

| KPI | Month-1 target | Month-6 target |
|---|---|---|
| Assets published (approved) | 60+ | 100+/mo incl. Hindi |
| Compliance first-pass rate | ≥ 60% | ≥ 85% |
| Saves + shares per 1K reach (trust proxy) | 15 | 25 |
| Leads / month | 100 | 1,000 |
| Lead → call booked | 20% | 35% |
| New SIPs / month | 10 | 60 |
| Net new AUM / month | ₹25 lakh | ₹2 – 3 Cr |
| SIP continuity (rolling) | — | ≥ 90% |
| Cost per qualified lead | track | < ₹400 |

---

## 4. Guardrails Checklist (pin this next to the approval button)

- [ ] Standard market-risk warning, verbatim, present (and voiced in video)
- [ ] Name + "AMFI-registered Mutual Fund Distributor" + ARN visible
- [ ] No return promise, no "best/safe/guaranteed", no specific scheme pitch
- [ ] Every number has a source + as-of date; past-performance line where relevant
- [ ] Illustrations labelled "Illustrative only"
- [ ] No "advisor/adviser/planner" self-description
- [ ] No copied competitor wording; no unlicensed logos/footage
- [ ] Lead form has DPDP-compliant consent text + privacy-policy link; WhatsApp is opt-in only
- [ ] No collaboration with unregistered finfluencers who give advice or make return claims (SEBI's 2024 framework on regulated entities' associations)
- [ ] Asset, sources, compliance report and approver stored in `content_registry`
