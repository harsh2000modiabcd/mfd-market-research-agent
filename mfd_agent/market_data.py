"""Structured market facts from SQL. Numbers in content come from here, never from embeddings."""
from __future__ import annotations

import statistics

from . import db


def nav_category_snapshot(max_categories: int = 12) -> str:
    """Median 1-day NAV change per AMFI category (Growth options only), when two NAV dates exist."""
    with db.connect() as c:
        dates = [r[0] for r in c.execute("SELECT DISTINCT nav_date FROM nav_daily ORDER BY nav_date DESC LIMIT 2")]
        if not dates:
            return "(no AMFI NAV data ingested yet)"
        lines = [f"[sql:nav_daily:latest] Latest AMFI NAV date in store: {dates[0]} (Source: AMFI NAVAll.txt)"]
        if len(dates) < 2:
            lines.append("(only one NAV date stored so far; day-on-day category changes available from the next run)")
            return "\n".join(lines)
        rows = c.execute(
            """SELECT a.category, (a.nav - b.nav) / b.nav * 100 AS chg
               FROM nav_daily a JOIN nav_daily b ON a.scheme_code = b.scheme_code
               WHERE a.nav_date = ? AND b.nav_date = ? AND b.nav > 0
                 AND a.scheme_name LIKE '%Growth%' AND a.category LIKE '%Equity%'""",
            (dates[0], dates[1]),
        ).fetchall()
    by_cat: dict[str, list[float]] = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r["chg"])
    ranked = sorted(by_cat.items(), key=lambda kv: len(kv[1]), reverse=True)[:max_categories]
    for cat, vals in ranked:
        lines.append(
            f"[sql:nav_daily:chg] {cat}: median 1-day NAV change {statistics.median(vals):+.2f}% "
            f"across {len(vals)} growth options ({dates[1]} -> {dates[0]}, Source: AMFI)"
        )
    return "\n".join(lines)


def known_sql_ids() -> set[str]:
    return {"sql:nav_daily:latest", "sql:nav_daily:chg"}
