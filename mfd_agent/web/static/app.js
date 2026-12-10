// MFD Research & Content Agent — dashboard (vanilla JS, no build step).
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const state = { status: null, content: null, asset: "reel", polling: null, lastJobId: null, lastLogCount: 0 };

// ---------------------------------------------------------------- helpers
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function safeUrl(u) {
  try { const p = new URL(u); return ["http:", "https:"].includes(p.protocol) ? p.href : "#"; } catch { return "#"; }
}
async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  let body = null;
  try { body = await res.json(); } catch { /* non-JSON */ }
  if (!res.ok) throw new Error((body && body.detail && (typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail))) || res.statusText);
  return body;
}
function toast(msg, kind = "ok") {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "fixed bottom-6 right-6 px-4 py-2.5 rounded-lg text-sm shadow-xl border " +
    (kind === "err" ? "bg-rose-950 border-rose-500/50 text-rose-200" : "bg-ink-800 border-accent/50 text-emerald-200");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), 3800);
}
function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso.length <= 10 ? iso + "T00:00:00+05:30" : iso);
  if (isNaN(d)) return iso;
  return d.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) + " IST";
}
function ago(iso) {
  if (!iso) return "";
  const mins = Math.round((Date.now() - new Date(iso)) / 60000);
  if (isNaN(mins)) return "";
  if (mins < 60) return `${mins}m ago`;
  if (mins < 1440) return `${Math.round(mins / 60)}h ago`;
  return `${Math.round(mins / 1440)}d ago`;
}

// ---------------------------------------------------------------- tabs
function showTab(name) {
  $$(".tab-btn").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
  $$(".tab-panel").forEach((p) => p.classList.toggle("hidden", p.id !== `tab-${name}`));
  history.replaceState(null, "", `#${name}`);
  if (name === "radar") loadRadar();
  if (name === "studio") loadContent();
  if (name === "kb") loadKB();
}
$$(".tab-btn").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
$$(".sub-btn").forEach((b) => b.addEventListener("click", () => {
  state.asset = b.dataset.asset;
  $$(".sub-btn").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
  renderAsset();
}));

// ---------------------------------------------------------------- status + control center
async function loadStatus() {
  try {
    const s = await api("/api/status");
    state.status = s;
    const cfg = s.config;
    const id = cfg.identity;
    $("#identity-line").textContent = `${id.distributor_name} · ${id.arn} · ${cfg.provider} (${cfg.models.writer})`;
    const mb = $("#mode-badge");
    if (cfg.mode === "demo") {
      mb.textContent = "DEMO MODE · sample AI outputs";
      mb.className = "px-2.5 py-1 rounded-full bg-amber-500/15 border border-amber-500/40 text-amber-300";
      const banner = $("#demo-banner");
      banner.classList.remove("hidden");
      banner.innerHTML = `<b>Demo mode.</b> No API key for <code>${esc(cfg.provider)}</code> was found in <code>.env</code>.
        News and AMFI data are fetched live, but the AI steps return built-in sample outputs (stored separately from your real data).
        Add <code>${cfg.provider === "anthropic" ? "ANTHROPIC_API_KEY" : "GEMINI_API_KEY"}</code> to <code>.env</code> and restart the app for live AI.`;
    } else {
      mb.textContent = "● LIVE";
      mb.className = "px-2.5 py-1 rounded-full bg-accent/15 border border-accent/40 text-accent";
    }
    const ls = s.last_scan || {};
    $("#last-ingest").textContent = ls.ingested_at ? `${fmtTime(ls.ingested_at)} (${ago(ls.ingested_at)})` : "never";
    $("#last-scout").textContent = ls.scout_at ? `${fmtTime(ls.scout_at)}` : "never";
    const calls = (s.usage_24h || []).reduce((a, r) => a + r.n, 0);
    $("#usage").textContent = calls ? `${calls} calls` : "0";
    $("#usage").title = (s.usage_24h || []).map((r) => `${r.model}: ${r.n} calls`).join("\n");
    if (cfg.provider === "gemini" && cfg.mode === "live") {
      $("#quota-hint").textContent = "Gemini free tier allows a limited number of requests per day per model. A full scan with content uses ~10–15 requests; already-finished steps are cached and not re-billed if you re-run.";
    }
    if (!id.complete) {
      $("#quota-hint").textContent += " ⚠ ARN / firm name in .env are still placeholders — set them before posting anything.";
    }
    applyJob(s.job, s.busy);
  } catch (e) {
    $("#identity-line").textContent = "Server not reachable: " + e.message;
  }
}

function setBusy(busy) {
  $("#busy-badge").classList.toggle("hidden", !busy);
  ["#scan-btn", "#gen-btn", "#ingest-btn"].forEach((s) => { $(s).disabled = busy; });
}

function applyJob(job, busy) {
  setBusy(!!busy);
  if (!job) return;
  $("#job-kind").textContent = `· ${job.kind.replace("_", " ")} · started ${fmtTime(job.started_at)}`;
  const st = $("#job-status");
  const colors = { running: "text-amber-300", succeeded: "text-emerald-300", failed: "text-rose-300" };
  st.className = "text-xs " + (colors[job.status] || "text-slate-400");
  st.textContent = job.status === "running" ? "Running…" : job.status === "succeeded" ? `Finished ${fmtTime(job.finished_at)}` : `Failed ${fmtTime(job.finished_at)}`;

  const box = $("#log");
  if (job.id !== state.lastJobId) { box.innerHTML = ""; state.lastJobId = job.id; state.lastLogCount = 0; }
  const logs = job.logs || [];
  for (const line of logs.slice(state.lastLogCount)) {
    const p = document.createElement("p");
    const lvl = line.level || "INFO";
    p.className = "log-line " + (lvl === "ERROR" ? "text-rose-300" : lvl === "WARNING" ? "text-amber-300" : /^Step \d/.test(line.msg) ? "text-accent font-semibold pt-1" : "text-slate-300");
    p.innerHTML = `<span class="text-slate-600">${esc(line.t || "")}</span> ${esc(line.msg)}`;
    box.appendChild(p);
  }
  if (logs.length !== state.lastLogCount) box.scrollTop = box.scrollHeight;
  state.lastLogCount = logs.length;
}

function pollJob() {
  clearInterval(state.polling);
  state.polling = setInterval(async () => {
    try {
      const { job } = await api("/api/jobs/current");
      applyJob(job, job && job.status === "running");
      if (!job || job.status !== "running") {
        clearInterval(state.polling);
        state.polling = null;
        if (job && job.status === "succeeded") toast(`${job.kind.replace("_", " ")} finished`);
        if (job && job.status === "failed") toast("Job failed — see the log", "err");
        loadStatus();
        const active = location.hash.slice(1);
        if (active === "radar") loadRadar();
        if (active === "studio") loadContent();
        if (active === "kb") loadKB();
      }
    } catch { /* transient */ }
  }, 1500);
}

async function startJob(path, body, label) {
  try {
    setBusy(true);
    const { job } = await api(path, { method: "POST", body: JSON.stringify(body || {}) });
    applyJob(job, true);
    toast(`${label} started`);
    pollJob();
    return job;
  } catch (e) {
    setBusy(false);
    toast(e.message, "err");
  }
}

$("#scan-btn").addEventListener("click", () => {
  startJob("/api/run-research", { skip_ingest: $("#opt-skip").checked, generate_content: $("#opt-generate").checked }, "Market scan");
});

// ---------------------------------------------------------------- radar
const sentimentChip = { positive: "text-emerald-300 bg-emerald-500/10", negative: "text-rose-300 bg-rose-500/10", neutral: "text-slate-300 bg-slate-500/10", mixed: "text-amber-300 bg-amber-500/10" };

async function loadRadar() {
  try {
    const r = await api(`/api/radar?hours=${$("#radar-hours").value}`);
    $("#news-count").textContent = `(${r.news.length} of ${r.news_total} tagged)`;
    $("#news-list").innerHTML = r.news.length ? r.news.map((n) => `
      <article class="rounded-xl border border-ink-700 bg-ink-900/60 p-4 hover:border-ink-600">
        <div class="flex items-center gap-2 text-[11px] text-slate-400 mb-1.5 flex-wrap">
          <span class="font-semibold text-slate-300">${esc(n.source)}</span><span>·</span><span>${esc(ago(n.published_at))}</span>
          ${n.sentiment ? `<span class="px-1.5 py-0.5 rounded ${sentimentChip[n.sentiment] || ""}">${esc(n.sentiment)}</span>` : ""}
          ${n.doc_type === "regulatory" ? `<span class="px-1.5 py-0.5 rounded bg-sky-500/10 text-sky-300">regulatory</span>` : ""}
          <span class="ml-auto font-mono text-accent" title="Investor relevance">${Math.round((n.relevance || 0) * 100)}%</span>
        </div>
        <a href="${esc(safeUrl(n.url))}" target="_blank" rel="noopener noreferrer" class="font-medium text-white hover:text-accent leading-snug">${esc(n.title)}</a>
        <p class="text-sm text-slate-400 mt-1.5 leading-relaxed">${esc(n.summary)}</p>
        ${(n.categories || []).length ? `<div class="flex flex-wrap gap-1 mt-2">${n.categories.map((c) => `<span class="text-[10px] px-1.5 py-0.5 rounded bg-ink-700 text-slate-300">${esc(c)}</span>`).join("")}</div>` : ""}
      </article>`).join("")
      : `<p class="text-sm text-slate-400">No tagged news in this window yet. Run a market scan from the Control Center.</p>`;

    const sc = r.scout;
    $("#scout-topics").innerHTML = sc ? `
      <p class="text-xs text-slate-400">Report ${esc(sc.report_date)} · market mood <span class="text-white">${esc(sc.market_mood.replace("_", " "))}</span></p>
      ${sc.selected_topics.map((t, i) => `
        <div class="rounded-lg bg-ink-900/70 border border-ink-700 p-3">
          <div class="flex justify-between gap-2"><span class="text-white font-medium">${i + 1}. ${esc(t.title)}</span>
            <span class="text-xs font-mono text-accent">${(t.priority_score ?? 0).toFixed(2)}</span></div>
          <p class="text-slate-400 text-xs mt-1">${esc(t.angle)}</p>
          <p class="text-[11px] text-slate-500 mt-1">Keyword: <span class="text-slate-300">${esc(t.primary_keyword)}</span> · ${esc(t.audience.join(", "))}</p>
          ${t.risk_flags.length ? `<p class="text-[11px] text-amber-300/80 mt-1">⚠ ${esc(t.risk_flags.join("; "))}</p>` : ""}
        </div>`).join("")}
      ${sc.aum_growth_triggers.length ? `<p class="text-xs text-slate-400 pt-1">Growth triggers: ${sc.aum_growth_triggers.map((g) => `<span class="text-slate-200">${esc(g.trigger)}</span> → ${esc(g.investor_action.replaceAll("_", " "))}`).join(" · ")}</p>` : ""}`
      : `<p class="text-slate-400">No scout report yet.</p>`;

    $("#kw-scout").innerHTML = sc ? sc.trending_keywords.map((k) =>
      `<span title="${esc(k.why)}" class="px-2.5 py-1 rounded-full bg-accent/10 border border-accent/30 text-emerald-200 text-xs cursor-help">${esc(k.keyword)} <span class="text-slate-500">${esc(k.language)}</span></span>`).join("") : "";
    const max = Math.max(1, ...r.keywords_from_news.map((k) => k.count));
    $("#kw-news").innerHTML = r.keywords_from_news.map((k) =>
      `<span class="px-2 py-0.5 rounded bg-ink-700 text-slate-300" style="font-size:${(0.68 + 0.3 * k.count / max).toFixed(2)}rem">${esc(k.keyword)} <span class="text-slate-500">${k.count}</span></span>`).join("") || `<span class="text-xs text-slate-500">—</span>`;

    const patterns = sc ? sc.competitor_patterns.map((p) =>
      `<div class="rounded-lg bg-ink-900/70 border border-ink-700 p-3"><span class="text-[10px] uppercase tracking-wide text-sky-300">pattern · ${esc(p.format)}</span><p class="text-slate-200 mt-0.5">${esc(p.hook_archetype)}</p></div>`).join("") : "";
    const hooks = r.hooks.slice(0, 12).map((h) =>
      `<div class="rounded-lg bg-ink-900/70 border border-ink-700 p-3">
        <div class="text-[11px] text-slate-400">${esc(h.platform || "")} · ${esc(h.handle || "")} ${h.engagement_rate ? `· <span class="text-accent">${(h.engagement_rate * 100).toFixed(1)}% ER</span>` : ""} <span class="text-slate-600">(${esc(h.kind)})</span></div>
        <a href="${esc(safeUrl(h.url))}" target="_blank" rel="noopener noreferrer" class="text-slate-200 hover:text-accent">${esc(h.text)}</a></div>`).join("");
    $("#hooks").innerHTML = (patterns + hooks) ||
      `<p class="text-slate-400 text-sm">No competitor hooks tracked yet. Add <code>YOUTUBE_API_KEY</code> + channel IDs in <code>.env</code>, or add rows to <code>knowledge/swipe_file.csv</code>.</p>`;
  } catch (e) {
    $("#news-list").innerHTML = `<p class="text-rose-300 text-sm">${esc(e.message)}</p>`;
  }
}
$("#radar-hours").addEventListener("change", loadRadar);

// ---------------------------------------------------------------- content studio
async function loadContent() {
  try {
    const [c, r] = await Promise.all([api("/api/content/latest"), api("/api/radar?hours=168").catch(() => null)]);
    state.content = c;
    const sel = $("#topic-select");
    const topics = (r && r.scout && r.scout.selected_topics) || [];
    sel.innerHTML = topics.length ? topics.map((t) => `<option value="${esc(t.topic_id)}">${esc(t.title)}</option>`).join("")
      : `<option value="">Run a market scan first</option>`;
    if (c.topic_id && topics.some((t) => t.topic_id === c.topic_id)) sel.value = c.topic_id;
    const a0 = c.assets[0];
    $("#studio-topic").innerHTML = a0 ? `Topic: <span class="text-white">${esc(a0.topic_title)}</span> · ${esc(c.run_date)}` : "No content yet — run a market scan.";
    renderAsset();
  } catch (e) {
    $("#asset-view").innerHTML = `<p class="text-rose-300 text-sm">${esc(e.message)}</p>`;
  }
}

function complianceBadge(a) {
  const v = a.compliance && a.compliance.verdict;
  if (a.status === "approved") return `<span class="px-3 py-1 rounded-full bg-emerald-500/15 border border-emerald-400/50 text-emerald-200 text-xs font-semibold">✔ SEBI/AMFI Compliance Verified · Approved by ${esc(a.approved_by)}</span>`;
  if (a.status === "rejected") return `<span class="px-3 py-1 rounded-full bg-slate-500/15 border border-slate-400/40 text-slate-300 text-xs font-semibold">Rejected by ${esc(a.approved_by)}</span>`;
  if (v === "PASS") return `<span class="px-3 py-1 rounded-full bg-emerald-500/15 border border-emerald-400/50 text-emerald-200 text-xs font-semibold">✔ SEBI/AMFI Compliance Verified · awaiting your approval</span>`;
  if (v === "NEEDS_HUMAN") return `<span class="px-3 py-1 rounded-full bg-amber-500/15 border border-amber-400/50 text-amber-200 text-xs font-semibold">⚠ Needs human compliance review</span>`;
  return `<span class="px-3 py-1 rounded-full bg-rose-500/15 border border-rose-400/50 text-rose-200 text-xs font-semibold">✖ Failed compliance checks — regenerate</span>`;
}

function complianceDetails(a) {
  const rep = a.compliance;
  if (!rep) return "";
  const rules = rep.rule_results.map((r) => {
    const c = r.status === "PASS" ? "text-emerald-300" : r.status === "FAIL" ? "text-rose-300" : "text-amber-300";
    return `<li class="flex gap-2"><span class="font-mono ${c} w-12 shrink-0">${esc(r.rule_id)}</span><span class="${c} w-24 shrink-0">${esc(r.status)}</span><span class="text-slate-400">${esc(r.detail)}</span></li>`;
  }).join("");
  const j = rep.judgement;
  const tone = j ? Object.entries(j.tone).map(([k, v]) => `<span class="px-2 py-0.5 rounded bg-ink-700 text-xs">${esc(k.replaceAll("_", " "))}: <b class="${v >= 4 ? "text-emerald-300" : "text-amber-300"}">${v}/5</b></span>`).join(" ") : "";
  const claims = j ? j.claims.map((c) => `<li><span class="${c.status === "SUPPORTED" ? "text-emerald-300" : "text-amber-300"}">${esc(c.status)}</span> — ${esc(c.claim)} <span class="text-slate-500 font-mono text-[11px]">[${esc(c.cited_id)}]</span></li>`).join("") : "";
  const fixes = rep.revision_instructions.length ? `<p class="text-xs text-amber-200 mt-2">Open items: ${esc(rep.revision_instructions.join(" · "))}</p>` : "";
  return `<details class="mt-5 rounded-xl border border-ink-700 bg-ink-900/50 p-4">
    <summary class="cursor-pointer text-sm text-slate-300">Compliance report · ${esc(rep.verdict)} · ${a.revisions} revision(s)</summary>
    <ul class="mt-3 space-y-1 text-xs">${rules}</ul>
    ${tone ? `<div class="mt-3 flex flex-wrap gap-1.5">${tone}${j.advice_risk ? `<span class="px-2 py-0.5 rounded bg-rose-500/15 text-rose-300 text-xs">reads as advice</span>` : ""}</div>` : ""}
    ${claims ? `<ul class="mt-3 space-y-1 text-xs text-slate-300">${claims}</ul>` : ""}${fixes}
  </details>`;
}

function renderAsset() {
  const view = $("#asset-view");
  const c = state.content;
  const a = c && c.assets.find((x) => x.type === state.asset);
  if (!a) {
    view.innerHTML = `<p class="text-slate-400 text-sm">No ${state.asset} yet. Run the Live Market Scan (with "Also write today's content" ticked) or pick a topic above and click Generate content.</p>`;
    return;
  }
  const canDecide = a.status === "pending_approval";
  view.innerHTML = `
    <div class="flex flex-wrap items-center justify-between gap-3 mb-5">
      ${complianceBadge(a)}
      <div class="flex flex-wrap gap-2">
        <button id="copy-btn" class="px-3 py-1.5 rounded-lg bg-accent text-ink-950 text-sm font-semibold hover:bg-emerald-300">⧉ 1-Click Copy</button>
        <a href="/api/content/${encodeURIComponent(a.asset_id)}/download?fmt=md" class="px-3 py-1.5 rounded-lg bg-ink-700 border border-ink-600 text-sm hover:bg-ink-600">⬇ .md</a>
        <a href="/api/content/${encodeURIComponent(a.asset_id)}/download?fmt=txt" class="px-3 py-1.5 rounded-lg bg-ink-700 border border-ink-600 text-sm hover:bg-ink-600">⬇ .txt</a>
        ${canDecide ? `
          <button data-decide="approve" class="px-3 py-1.5 rounded-lg bg-emerald-600/80 text-white text-sm hover:bg-emerald-500">Approve</button>
          <button data-decide="reject" class="px-3 py-1.5 rounded-lg bg-rose-700/70 text-white text-sm hover:bg-rose-600">Reject</button>` : ""}
      </div>
    </div>
    <div class="prose-dark max-w-none">${a.html}</div>
    ${complianceDetails(a)}`;
  $("#copy-btn").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(a.copy_text); toast("Copied — ready to paste"); }
    catch {
      const ta = document.createElement("textarea"); ta.value = a.copy_text; document.body.appendChild(ta);
      ta.select(); document.execCommand("copy"); ta.remove(); toast("Copied — ready to paste");
    }
  });
  $$("[data-decide]", view).forEach((b) => b.addEventListener("click", () => decide(a.asset_id, b.dataset.decide)));
}

async function decide(assetId, decision) {
  const by = $("#reviewer").value.trim();
  if (by.length < 2) { toast("Enter your name as reviewer first", "err"); $("#reviewer").focus(); return; }
  localStorage.setItem("mfd_reviewer", by);
  try {
    const { asset } = await api(`/api/content/${encodeURIComponent(assetId)}/decision`, { method: "POST", body: JSON.stringify({ decision, by }) });
    const i = state.content.assets.findIndex((x) => x.asset_id === assetId);
    state.content.assets[i] = asset;
    renderAsset();
    toast(decision === "approve" ? "Approved — ready to publish" : "Rejected");
  } catch (e) { toast(e.message, "err"); }
}

$("#gen-btn").addEventListener("click", () => {
  const topic = $("#topic-select").value;
  if (!topic) { toast("Run a market scan first", "err"); return; }
  startJob("/api/generate-content", { topic_id: topic }, "Content generation");
  showTab("control");
});
$("#reviewer").value = localStorage.getItem("mfd_reviewer") || "";

// ---------------------------------------------------------------- knowledge base
async function loadKB() {
  try {
    const r = await api("/api/rag-status");
    const col = r.collections;
    const indexed = Object.values(col).reduce((a, b) => a + b, 0);
    const stat = (label, value, sub) => `<div class="card p-4"><p class="text-xs text-slate-400">${label}</p><p class="text-2xl font-semibold text-white mt-1">${value}</p><p class="text-[11px] text-slate-500 mt-1">${sub}</p></div>`;
    $("#kb-stats").innerHTML =
      stat("Articles stored", r.documents.total.toLocaleString("en-IN"), `${r.documents.enriched} tagged · ${r.documents.pending} pending`) +
      stat("Indexed chunks", indexed.toLocaleString("en-IN"), Object.entries(col).map(([k, v]) => `${k.replace("_", " ")} ${v}`).join(" · ")) +
      stat("AMFI NAV rows", (r.nav.rows || 0).toLocaleString("en-IN"), r.nav.latest_date ? `latest NAV date ${r.nav.latest_date}` : "not fetched yet") +
      stat("Last fetch", r.documents.last ? ago(r.documents.last) : "never", r.documents.last ? fmtTime(r.documents.last) : "Run a market scan");

    const cfg = r.config;
    const keys = cfg.keys.map((k) => `<div class="flex items-center justify-between gap-3">
        <span><code class="text-slate-200">${esc(k.name)}</code><span class="block text-[11px] text-slate-500">${esc(k.purpose)}</span></span>
        ${k.set ? `<span class="text-emerald-300 text-xs">✔ set</span>` : `<span class="text-slate-500 text-xs">not set</span>`}</div>`).join("");
    const id = cfg.identity;
    $("#env-status").innerHTML = `
      <div class="flex justify-between"><span class="text-slate-400">Mode</span><span class="${cfg.mode === "live" ? "text-accent" : "text-amber-300"}">${cfg.mode.toUpperCase()}</span></div>
      <div class="flex justify-between"><span class="text-slate-400">LLM_PROVIDER</span><span>${esc(cfg.provider)}</span></div>
      <div class="flex justify-between gap-3"><span class="text-slate-400">Models</span><span class="text-right text-xs">${Object.entries(cfg.models).map(([k, v]) => `${k}: ${esc(v)}`).join("<br>")}</span></div>
      <div class="flex justify-between"><span class="text-slate-400">Reel language</span><span>${esc(cfg.reel_language)}</span></div>
      <hr class="border-ink-700 my-2">${keys}<hr class="border-ink-700 my-2">
      <div class="flex justify-between"><span class="text-slate-400">Distributor</span><span>${esc(id.distributor_name)}</span></div>
      <div class="flex justify-between"><span class="text-slate-400">ARN</span><span class="${id.arn === "ARN-000000" ? "text-amber-300" : ""}">${esc(id.arn)}${id.arn === "ARN-000000" ? " (placeholder)" : ""}</span></div>
      <div class="flex justify-between"><span class="text-slate-400">Website</span><span class="text-xs">${esc(id.website)}</span></div>`;

    const maxN = Math.max(1, ...r.by_source.map((s) => s.n));
    $("#by-source").innerHTML = r.by_source.map((s) => `
      <div class="flex items-center gap-3"><span class="w-44 shrink-0 truncate text-slate-300" title="${esc(s.source)}">${esc(s.source)}</span>
        <span class="flex-1 h-2 rounded bg-ink-700 overflow-hidden"><span class="block h-full bg-accent/70" style="width:${(100 * s.n / maxN).toFixed(0)}%"></span></span>
        <span class="w-10 text-right font-mono text-xs text-slate-400">${s.n}</span></div>`).join("") || `<p class="text-slate-500 text-sm">Nothing stored yet.</p>`;
  } catch (e) {
    $("#kb-stats").innerHTML = `<p class="text-rose-300 text-sm col-span-4">${esc(e.message)}</p>`;
  }
}

$("#ingest-btn").addEventListener("click", async () => {
  const url = $("#ingest-url").value.trim(), text = $("#ingest-text").value.trim(), title = $("#ingest-title").value.trim();
  if (!url && !text) { toast("Give a URL or paste some text", "err"); return; }
  const job = await startJob("/api/ingest", { url: url || null, text: text || null, title: title || null }, "Ingest");
  if (job) {
    $("#ingest-msg").textContent = "Ingest running — progress is in the Control Center log.";
    $("#ingest-url").value = ""; $("#ingest-text").value = ""; $("#ingest-title").value = "";
  }
});

// ---------------------------------------------------------------- boot
(async function boot() {
  await loadStatus();
  const s = state.status;
  if (s && s.busy) pollJob();
  const initial = location.hash.slice(1);
  showTab(["control", "radar", "studio", "kb"].includes(initial) ? initial : "control");
  setInterval(() => { if (!state.polling) loadStatus(); }, 30000);
  window.addEventListener("hashchange", () => {
    const t = location.hash.slice(1);
    if (["control", "radar", "studio", "kb"].includes(t)) showTab(t);
  });
})();
