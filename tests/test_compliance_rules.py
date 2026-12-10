import json
from pathlib import Path

import pytest

from mfd_agent.compliance_rules import run_rules, summarize
from mfd_agent.config import STANDARD_WARNING, settings
from mfd_agent.ingest import parse_amfi_nav
from mfd_agent.schemas import BlogPost, Carousel, ReelScript

FIX = Path(__file__).parent / "fixtures"


def load(model, **overrides):
    text = (FIX / f"{model.__name__}.json").read_text(encoding="utf-8")
    text = text.replace("{DISTRIBUTOR_TAG}", settings.distributor_tag).replace("{WARNING}", STANDARD_WARNING)
    data = json.loads(text)
    data.update(overrides)
    return model.model_validate(data)


def statuses(asset):
    return {r.rule_id: r.status for r in run_rules(asset)}


@pytest.mark.parametrize("model", [ReelScript, Carousel, BlogPost])
def test_clean_fixtures_pass(model):
    assert summarize(run_rules(load(model))) == "PASS", [r for r in run_rules(load(model)) if r.status != "PASS"]


@pytest.mark.parametrize("phrase", ["guaranteed returns", "risk-free", "best fund to buy", "double your money",
                                    "pakka return", "sure shot gains"])
def test_banned_phrases_fail(phrase):
    c = load(Carousel)
    c.slides[3].body = f"This is a {phrase} opportunity."
    assert statuses(c)["R01"] == "FAIL"


def test_negated_banned_phrase_passes():
    c = load(Carousel)
    c.slides[3].body = "No mutual fund return is guaranteed."
    assert statuses(c)["R01"] == "PASS"


def test_missing_warning_fails():
    c = load(Carousel, footer=settings.distributor_tag, instagram_caption="x", linkedin_post="y")
    assert statuses(c)["R02"] == "FAIL"


def test_altered_warning_fails():
    c = load(Carousel, footer=f"{settings.distributor_tag}. Mutual funds are risky, read documents.",
             instagram_caption="x", linkedin_post="y")
    assert statuses(c)["R02"] == "FAIL"


def test_missing_arn_fails():
    c = load(Carousel, footer=STANDARD_WARNING, instagram_caption="x", linkedin_post="y")
    assert statuses(c)["R03"] == "FAIL"


def test_self_described_advisor_fails_but_referral_passes():
    c = load(Carousel)
    c.slides[7].body = "Talk to our wealth advisor today."
    assert statuses(c)["R04"] == "FAIL"
    c.slides[7].body = "Consult your financial adviser if unsure."
    assert statuses(c)["R04"] == "PASS"


def test_performance_needs_past_performance_line():
    c = load(Carousel)
    c.slides[1].body = "Large caps delivered 14% returns last year."
    assert statuses(c)["R05"] == "FAIL"
    c.slides[1].body += " Past performance may or may not be sustained in future."
    assert statuses(c)["R05"] == "PASS"


def test_scheme_name_routes_to_human():
    c = load(Carousel)
    c.slides[4].body = "Investors like Axis Bluechip Fund."
    assert statuses(c)["R06"] == "NEEDS_HUMAN"


def test_reel_warning_must_be_spoken():
    r = load(ReelScript)
    r.scenes[-1].spoken = "Comment SIP for the planner."
    assert statuses(r)["R08"] == "FAIL"


def test_reel_duration_bounds():
    assert statuses(load(ReelScript, duration_sec=90))["F01"] == "FAIL"


def test_blog_lead_form_needs_consent():
    b = load(BlogPost, lead_magnet_block="Get the planner now!")
    assert statuses(b)["R10"] == "FAIL"


def test_tax_claim_needs_regulatory_source():
    c = load(Carousel)
    c.slides[4].body = "LTCG above the limit is taxed."
    assert statuses(c)["R09"] == "NEEDS_HUMAN"


def test_parse_amfi_nav_both_formats():
    text = """Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date

Open Ended Schemes(Equity Scheme - Large Cap Fund)

Axis Mutual Fund

120465;INF846K01DP8;-;Axis Large Cap Fund;Direct Plan;Growth Option;65.12;07-Dec-2026
100001;INF000000001;-;Old Format Fund - Growth;55.5;06-Dec-2026
999;x;y;Bad row;N.A.;07-Dec-2026
"""
    rows = parse_amfi_nav(text)
    assert rows[0] == ("120465", "Axis Large Cap Fund - Direct Plan - Growth Option", "Axis Mutual Fund",
                       "Equity Scheme - Large Cap Fund", 65.12, "2026-12-07")
    assert rows[1][4] == 55.5 and rows[1][5] == "2026-12-06"
    assert len(rows) == 2


def test_pipeline_survives_failed_writer_and_compliance(tmp_path, monkeypatch):
    """One asset's writer fails and the compliance model is down: the run still finishes."""
    from mfd_agent import agents, pipeline
    from mfd_agent.llm import FakeLLM, LLMError

    class FlakyLLM(FakeLLM):
        def structured(self, *, purpose, **kw):
            if purpose == "write_reel" or purpose.startswith("compliance_"):
                raise LLMError(f"{purpose}: simulated quota error")
            return super().structured(purpose=purpose, **kw)

    # No network, no store: stub ingestion, retrieval and file output.
    monkeypatch.setattr(pipeline.enrich, "enrich_pending", lambda llm: 0)
    monkeypatch.setattr(pipeline.rag, "index_documents", lambda: {})
    monkeypatch.setattr(pipeline.rag, "archive_old_news", lambda: 0)
    monkeypatch.setattr(pipeline.render, "write_outputs", lambda state: tmp_path)
    monkeypatch.setattr(agents, "gather_scout_evidence", lambda d: "REPORT DATE: d")
    monkeypatch.setattr(agents, "gather_topic_evidence", lambda topic, ev: "[edu_sip_basics_02] (x)\nSIP text")

    state = pipeline.build_graph(FlakyLLM(FIX)).invoke({"run_date": "2099-01-01", "skip_ingest": True})
    assert set(state["assets"]) == {"carousel", "blog"}
    assert all(r.verdict == "NEEDS_HUMAN" for r in state["reports"].values())
    assert any(r.rule_id == "C00" for r in state["reports"]["blog"].rule_results)


@pytest.mark.parametrize("text,status", [
    ("Profit ki koi guarantee nahi hoti.", "PASS"),
    ("Isme returns ki guarantee nahin hai.", "PASS"),
    ("Pakka return milega, guaranteed!", "FAIL"),
    ("Ye fund guaranteed returns deta hai.", "FAIL"),
])
def test_hinglish_negation(text, status):
    c = load(Carousel)
    c.slides[3].body = text
    assert statuses(c)["R01"] == status
