"""Write each run's assets as JSON plus one human-readable review sheet."""
from __future__ import annotations

import json
from pathlib import Path

from .config import OUTPUT_DIR
from .schemas import BlogPost, Carousel, ComplianceReport, ReelScript


def _report_md(rep: ComplianceReport) -> str:
    lines = [f"**Compliance verdict: {rep.verdict}**", ""]
    flagged = [r for r in rep.rule_results if r.status != "PASS"]
    lines += [f"- `{r.rule_id}` {r.status}: {r.detail}" for r in flagged] or ["- All rule checks passed"]
    if rep.judgement:
        j = rep.judgement
        lines.append(f"- Tone: {j.tone.model_dump()}  · advice risk: {j.advice_risk}")
        for c in j.claims:
            mark = "OK" if c.status == "SUPPORTED" else c.status
            lines.append(f"- Claim [{mark}] {c.claim} ← `{c.cited_id}`" + (f" — fix: {c.fix}" if mark != "OK" else ""))
    if rep.revision_instructions and rep.verdict != "PASS":
        lines += ["", "Open issues:"] + [f"- {i}" for i in rep.revision_instructions]
    return "\n".join(lines)


def _reel_md(a: ReelScript) -> str:
    rows = "\n".join(f"| {s.t_start}-{s.t_end}s | {s.section} | {s.spoken} | {s.on_screen} | {s.visual} |" for s in a.scenes)
    return (f"**Hook:** {a.hook_spoken}  \n**Duration:** {a.duration_sec}s\n\n"
            f"| Time | Section | Spoken | On screen | Visual |\n|---|---|---|---|---|\n{rows}\n\n"
            f"**Caption:** {a.caption}\n\n{' '.join(a.hashtags)}")


def _carousel_md(a: Carousel) -> str:
    slides = "\n".join(f"{s.n}. **{s.headline}** — {s.body} _(visual: {s.visual})_"
                       + (f" `{s.source_caption}`" if s.source_caption else "") for s in a.slides)
    return f"{slides}\n\n**Footer:** {a.footer}\n\n**Instagram caption:**\n{a.instagram_caption}\n\n**LinkedIn post:**\n{a.linkedin_post}"


def _blog_md(a: BlogPost) -> str:
    faq = "\n".join(f"**Q: {f.q}**  \n{f.a}" for f in a.faq)
    return (f"`/{a.slug}` · title tag: {a.title_tag} · meta: {a.meta_description}\n\n# {a.h1}\n\n{a.body_markdown}\n\n"
            f"> {a.lead_magnet_block}\n\n## FAQs\n{faq}\n\n_{a.disclaimer_block}_")


def write_outputs(state) -> Path:
    out = OUTPUT_DIR / state["run_date"]
    out.mkdir(parents=True, exist_ok=True)
    scout = state["scout"]
    (out / "scout_report.json").write_text(scout.model_dump_json(indent=2), encoding="utf-8")

    md = [f"# Daily content review — {state['run_date']}", "",
          f"**Topic:** {state['topic'].title}  ", f"**Angle:** {state['topic'].angle}  ",
          f"**Market mood:** {scout.market_mood}", "", "## Backup topics"]
    md += [f"- {t.title} (score {t.priority_score:.2f})" for t in scout.selected_topics[1:]]
    renderers = {"reel": _reel_md, "carousel": _carousel_md, "blog": _blog_md}
    for t, asset in state["assets"].items():
        asset_id = f"{state['run_date']}_{state['topic'].topic_id}_{t}"
        rep = state["reports"][t]
        (out / f"{asset_id}.json").write_text(
            json.dumps({"asset": asset.model_dump(), "compliance": rep.model_dump(),
                        "revisions": state["revisions"][t]}, ensure_ascii=False, indent=2), encoding="utf-8")
        md += ["", "---", f"## {t.title()} · `{asset_id}` · revisions: {state['revisions'][t]}", "",
               _report_md(rep), "", renderers[t](asset), "", "**Sources:**"]
        md += [f"- [{s.title}]({s.url}) — {s.as_of} `{s.source_id}`" for s in asset.sources]
    md += ["", "---", "Approve with: `python -m mfd_agent approve <asset_id> --by \"Your Name\"`"]
    (out / "REVIEW.md").write_text("\n".join(md), encoding="utf-8")
    write_html(out / "REVIEW.md")
    return out


HTML_CSS = """
body{font:16px/1.6 system-ui,-apple-system,'Segoe UI',sans-serif;max-width:920px;margin:2rem auto;padding:0 1.25rem;color:#1a1f2b;background:#fafaf7}
h1{font-size:1.7rem;margin-bottom:.25rem} h2{margin-top:2.5rem;border-bottom:1px solid #d9dce3;padding-bottom:.3rem}
table{border-collapse:collapse;width:100%;font-size:.92rem;margin:1rem 0} th,td{border:1px solid #d9dce3;padding:.45rem .6rem;vertical-align:top;text-align:left}
th{background:#eef0f4} code{background:#eef0f4;padding:.1rem .3rem;border-radius:4px;font-size:.85em}
blockquote{border-left:4px solid #2f6f4f;margin:1rem 0;padding:.4rem 1rem;background:#eef5f0}
hr{border:0;border-top:2px solid #c9ccd4;margin:2.5rem 0} a{color:#1d4ed8}
.verdict-PASS{color:#1f7a3f}.verdict-FAIL{color:#b42318}.verdict-NEEDS_HUMAN{color:#b54708}
"""


def write_html(md_path: Path) -> Path:
    """Render a REVIEW.md as a standalone HTML page for viewing in a browser."""
    import html as _html
    import re

    import markdown

    md_text = md_path.read_text(encoding="utf-8")
    body = markdown.markdown(md_text, extensions=["tables", "fenced_code", "sane_lists"])
    body = re.sub(r"<strong>Compliance verdict: (\w+)</strong>",
                  r'<strong class="verdict-\1">Compliance verdict: \1</strong>', body)
    title = _html.escape(md_text.splitlines()[0].lstrip("# ").strip() if md_text else "Review")
    page = (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><style>{HTML_CSS}</style>'
            f"</head><body>{body}</body></html>")
    out = md_path.with_suffix(".html")
    out.write_text(page, encoding="utf-8")
    return out
