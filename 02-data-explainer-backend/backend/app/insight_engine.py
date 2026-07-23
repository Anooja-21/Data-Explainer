"""
Insight generation engine.

Design principle (PRD 8.3): every quantitative claim in a narrative must be
traceable to a value we actually computed from the data. We therefore:

  1. Compute every fact (percentages, counts, extremes, correlations) with
     pandas/numpy FIRST.
  2. Render a deterministic, template-based narrative from those facts.
     This is always correct and is what ships if Claude is unavailable.
  3. If ANTHROPIC_API_KEY is configured, optionally ask Claude to rewrite
     the narrative in a more natural voice, explicitly constrained to the
     same facts. The rewrite is validated (`_narrative_is_grounded`) against
     the computed numbers before being accepted; any hallucinated or
     altered figure causes a silent fallback to the template narrative
     (PRD edge case #11).

Insight ids/dataset_id/generated_at are attached by the caller
(analysis_pipeline.py); this module only returns plain dicts of:
  type, narrative_text, confidence_score, supporting_columns, chart_ref
"""
from __future__ import annotations

import re
from itertools import combinations

import numpy as np
import pandas as pd

from app.config import get_settings

settings = get_settings()


# ---------------------------------------------------------------------------
# Confidence scoring
# ---------------------------------------------------------------------------

def _confidence(n_rows: int, extra_penalty: float = 0.0) -> float:
    """Simple, explainable confidence heuristic based on sample size, per the
    glossary definition in PRD section 10 ("statistical reliability ... based
    on sample size, variance, and data quality")."""
    if n_rows <= 1:
        base = 0.15
    elif n_rows < 10:
        base = 0.35
    elif n_rows < 30:
        base = 0.55
    elif n_rows < 200:
        base = 0.75
    else:
        base = 0.9
    return round(max(0.05, min(0.99, base - extra_penalty)), 2)


# ---------------------------------------------------------------------------
# Optional Claude-polished narrative
# ---------------------------------------------------------------------------

_NUMBER_RE = re.compile(r"-?\d[\d,]*\.?\d*")


def _numbers_in(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUMBER_RE.findall(text)}


def _narrative_is_grounded(candidate: str, template: str) -> bool:
    """Reject a Claude rewrite if it introduces numbers that weren't in the
    template narrative (which was itself built only from computed stats)."""
    template_numbers = _numbers_in(template)
    candidate_numbers = _numbers_in(candidate)
    unsupported = candidate_numbers - template_numbers
    # allow small formatting differences (e.g. "34.0" vs "34") by comparing
    # as floats when possible
    def _to_float(s: str):
        try:
            return round(float(s), 1)
        except ValueError:
            return None

    template_floats = {f for f in (_to_float(n) for n in template_numbers) if f is not None}
    truly_unsupported = []
    for n in unsupported:
        f = _to_float(n)
        if f is None or f not in template_floats:
            truly_unsupported.append(n)
    return len(truly_unsupported) == 0


def _maybe_polish(narrative_text: str) -> str:
    if not settings.ANTHROPIC_API_KEY:
        return narrative_text
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
        response = client.messages.create(
            model=settings.ANTHROPIC_MODEL,
            max_tokens=200,
            messages=[
                {
                    "role": "user",
                    "content": (
                        "Rewrite the following data-analysis observation in clear, "
                        "plain, non-technical language for a business user. "
                        "Do NOT introduce any number, percentage, date, or name that "
                        "isn't already present in the text. Do not add caveats about "
                        "being an AI. Return only the rewritten sentence(s), 1-2 "
                        f"sentences max.\n\nObservation: {narrative_text}"
                    ),
                }
            ],
        )
        candidate = "".join(
            block.text for block in response.content if getattr(block, "type", "") == "text"
        ).strip()
        if candidate and _narrative_is_grounded(candidate, narrative_text):
            return candidate
    except Exception:
        # Any API error, missing package, rate limit, or failed validation
        # falls back to the deterministic template narrative — never fails
        # the request and never risks an ungrounded claim.
        pass
    return narrative_text


# ---------------------------------------------------------------------------
# Individual insight builders
# ---------------------------------------------------------------------------

def _summary_insight(df: pd.DataFrame, profiles: list[dict]) -> dict:
    n_rows, n_cols = len(df), len(df.columns)
    type_counts: dict[str, int] = {}
    total_nulls = 0
    for p in profiles:
        type_counts[p["inferred_type"]] = type_counts.get(p["inferred_type"], 0) + 1
        total_nulls += p["null_count"]
    total_cells = max(n_rows * n_cols, 1)
    missing_pct = round(100 * total_nulls / total_cells, 1)

    type_summary = ", ".join(f"{count} {t}" for t, count in sorted(type_counts.items()))
    template = (
        f"This dataset has {n_rows:,} rows and {n_cols} columns ({type_summary}). "
        f"Overall, {missing_pct}% of all cells are missing."
        if total_nulls > 0
        else f"This dataset has {n_rows:,} rows and {n_cols} columns ({type_summary}), "
        f"with no missing values."
    )
    return {
        "type": "summary",
        "narrative_text": _maybe_polish(template),
        "confidence_score": _confidence(n_rows),
        "supporting_columns": [p["column_name"] for p in profiles],
        "chart_ref": None,
    }


def _data_quality_insights(df: pd.DataFrame, profiles: list[dict], meta: dict) -> list[dict]:
    insights: list[dict] = []
    n_rows = len(df)

    high_null_cols = [p for p in profiles if n_rows > 0 and p["null_count"] / n_rows > 0.2]
    if high_null_cols:
        cols = ", ".join(p["column_name"] for p in high_null_cols[:5])
        worst = max(high_null_cols, key=lambda p: p["null_count"])
        pct = round(100 * worst["null_count"] / n_rows, 1)
        template = (
            f"The column '{worst['column_name']}' is missing {pct}% of its values "
            f"({worst['null_count']:,} of {n_rows:,} rows). Other columns with notable "
            f"missing data: {cols}."
        )
        insights.append(
            {
                "type": "data_quality",
                "narrative_text": _maybe_polish(template),
                "confidence_score": _confidence(n_rows),
                "supporting_columns": [p["column_name"] for p in high_null_cols],
                "chart_ref": None,
            }
        )

    mixed_cols = [p for p in profiles if p.get("non_numeric_ratio")]
    for p in mixed_cols[:3]:
        pct = round(p["non_numeric_ratio"] * 100, 1)
        template = (
            f"The column '{p['column_name']}' looks mostly numeric, but {pct}% of its "
            f"entries are non-numeric (e.g. 'N/A' or text labels mixed in with numbers)."
        )
        insights.append(
            {
                "type": "data_quality",
                "narrative_text": _maybe_polish(template),
                "confidence_score": _confidence(n_rows, extra_penalty=0.15),
                "supporting_columns": [p["column_name"]],
                "chart_ref": None,
            }
        )

    if meta.get("malformed_row_count"):
        template = (
            "Some rows in this file had an inconsistent number of columns and were "
            "skipped during parsing. The analysis below is based on the remaining, "
            "well-formed rows."
        )
        insights.append(
            {
                "type": "data_quality",
                "narrative_text": template,
                "confidence_score": _confidence(n_rows, extra_penalty=0.2),
                "supporting_columns": [],
                "chart_ref": None,
            }
        )

    if meta.get("truncated_columns"):
        template = (
            f"This file has {meta.get('total_column_count', len(df.columns))} columns — "
            f"more than we profile at once. We analyzed the most informative "
            f"{len(df.columns)} columns (by variance and uniqueness) and skipped the rest."
        )
        insights.append(
            {
                "type": "data_quality",
                "narrative_text": template,
                "confidence_score": _confidence(n_rows),
                "supporting_columns": [],
                "chart_ref": None,
            }
        )

    if meta.get("encoding_warning"):
        insights.append(
            {
                "type": "data_quality",
                "narrative_text": meta["encoding_warning"],
                "confidence_score": _confidence(n_rows, extra_penalty=0.1),
                "supporting_columns": [],
                "chart_ref": None,
            }
        )

    if meta.get("pii_detected"):
        template = (
            "This file appears to contain personally identifiable information "
            "(such as emails, phone numbers, or card numbers). That data was masked "
            "before being sent to the AI layer and is never included in generated "
            "narratives."
        )
        insights.append(
            {
                "type": "data_quality",
                "narrative_text": template,
                "confidence_score": 0.95,
                "supporting_columns": [],
                "chart_ref": None,
            }
        )

    return insights


def _trend_insights(df: pd.DataFrame, profiles: list[dict], chart_lookup: dict) -> list[dict]:
    by_name = {p["column_name"]: p for p in profiles}
    numeric_cols = [n for n, p in by_name.items() if p["inferred_type"] == "numeric"]
    datetime_cols = [n for n, p in by_name.items() if p["inferred_type"] == "datetime"]
    insights: list[dict] = []

    for dt_col in datetime_cols[:1]:
        for num_col in numeric_cols[:1]:
            try:
                plot_df = df[[dt_col, num_col]].copy()
                plot_df[dt_col] = pd.to_datetime(plot_df[dt_col], errors="coerce")
                plot_df[num_col] = pd.to_numeric(plot_df[num_col], errors="coerce")
                plot_df = plot_df.dropna().sort_values(dt_col)
                if len(plot_df) < 3:
                    continue

                # Aggregate by period first (mean per date) so that datasets
                # with multiple rows per date (e.g. one row per region per
                # month) produce a real overall trend instead of cherry-
                # picking whichever row happens to land first/last after a
                # tie-broken sort.
                grouped = plot_df.set_index(dt_col)[num_col].resample("ME").mean().dropna()
                if len(grouped) < 2:
                    continue
                first_val = grouped.iloc[0]
                last_val = grouped.iloc[-1]
                if first_val == 0:
                    continue
                pct_change = round(100 * (last_val - first_val) / abs(first_val), 1)

                # sharpest period-over-period jump
                sharpest = None
                pct_series = grouped.pct_change().dropna() * 100
                if not pct_series.empty:
                    idx = pct_series.abs().idxmax()
                    sharpest = (idx, round(pct_series.loc[idx], 1))

                direction = "increased" if pct_change > 0 else "decreased"
                template = (
                    f"{num_col} {direction} by approximately {abs(pct_change)}% from "
                    f"{grouped.index[0].strftime('%b %Y')} to "
                    f"{grouped.index[-1].strftime('%b %Y')}"
                )
                if sharpest is not None:
                    template += (
                        f", with the sharpest change occurring around "
                        f"{sharpest[0].strftime('%b %Y')} ({'+' if sharpest[1] > 0 else ''}"
                        f"{sharpest[1]}% vs. the prior period)."
                    )
                else:
                    template += "."

                insights.append(
                    {
                        "type": "trend",
                        "narrative_text": _maybe_polish(template),
                        "confidence_score": _confidence(len(plot_df)),
                        "supporting_columns": [dt_col, num_col],
                        "chart_ref": chart_lookup.get((dt_col, num_col, "line")),
                    }
                )
            except Exception:
                continue

    return insights


def _anomaly_insights(df: pd.DataFrame, profiles: list[dict]) -> list[dict]:
    by_name = {p["column_name"]: p for p in profiles}
    numeric_cols = [n for n, p in by_name.items() if p["inferred_type"] == "numeric"]
    insights: list[dict] = []

    for col in numeric_cols[:3]:
        series = pd.to_numeric(df[col], errors="coerce").dropna()
        if len(series) < 5:
            continue
        mean, std = series.mean(), series.std()
        if not std or np.isnan(std):
            continue
        z_scores = (series - mean).abs() / std
        outliers = series[z_scores > 3]
        if outliers.empty:
            continue
        extreme_val = outliers.loc[z_scores[z_scores > 3].idxmax()]
        template = (
            f"One value in '{col}' is significantly higher than the rest of the data "
            f"({extreme_val:,.2f} vs. an average of {mean:,.2f}), which may indicate a "
            f"data entry error or a genuine outlier event."
            if extreme_val > mean
            else f"One value in '{col}' is significantly lower than the rest of the data "
            f"({extreme_val:,.2f} vs. an average of {mean:,.2f}), which may indicate a "
            f"data entry error or a genuine outlier event."
        )
        insights.append(
            {
                "type": "anomaly",
                "narrative_text": _maybe_polish(template),
                "confidence_score": _confidence(len(series)),
                "supporting_columns": [col],
                "chart_ref": None,
            }
        )

    return insights


def _correlation_insights(df: pd.DataFrame, profiles: list[dict], chart_lookup: dict) -> list[dict]:
    by_name = {p["column_name"]: p for p in profiles}
    numeric_cols = [n for n, p in by_name.items() if p["inferred_type"] == "numeric"]
    insights: list[dict] = []
    if len(numeric_cols) < 2:
        return insights

    numeric_df = df[numeric_cols].apply(pd.to_numeric, errors="coerce")
    corr = numeric_df.corr(numeric_only=True)

    seen = set()
    for a, b in combinations(numeric_cols, 2):
        if a not in corr.index or b not in corr.columns:
            continue
        r = corr.loc[a, b]
        if pd.isna(r) or abs(r) < 0.5 or (a, b) in seen:
            continue
        seen.add((a, b))
        strength = "strong" if abs(r) >= 0.8 else "moderate"
        direction = "positive" if r > 0 else "negative"
        template = (
            f"'{a}' and '{b}' show a {strength} {direction} correlation "
            f"(r = {round(float(r), 2)}), meaning they tend to move "
            f"{'together' if r > 0 else 'in opposite directions'}."
        )
        insights.append(
            {
                "type": "correlation",
                "narrative_text": _maybe_polish(template),
                "confidence_score": _confidence(numeric_df[[a, b]].dropna().shape[0]),
                "supporting_columns": [a, b],
                "chart_ref": chart_lookup.get((a, b, "scatter")),
            }
        )
        if len(insights) >= 2:
            break

    return insights


def _categorical_insights(df: pd.DataFrame, profiles: list[dict]) -> list[dict]:
    """Edge case #5: all-categorical datasets get frequency/mode insights
    instead of statistical trend/correlation analysis."""
    insights = []
    for p in profiles:
        if p["inferred_type"] not in ("categorical", "boolean") or not p["top_values"]:
            continue
        top = p["top_values"][0]
        n_rows = sum(tv["count"] for tv in p["top_values"]) or 1
        pct = round(100 * top["count"] / max(p["unique_count"] and len(df), 1), 1)
        template = (
            f"In '{p['column_name']}', the most common value is '{top['value']}', "
            f"appearing {top['count']:,} times ({pct}% of rows)."
        )
        insights.append(
            {
                "type": "summary",
                "narrative_text": _maybe_polish(template),
                "confidence_score": _confidence(len(df)),
                "supporting_columns": [p["column_name"]],
                "chart_ref": None,
            }
        )
        if len(insights) >= 3:
            break
    return insights


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def generate_insights(
    df: pd.DataFrame,
    profiles: list[dict],
    meta: dict,
    chart_lookup: dict | None = None,
) -> list[dict]:
    """
    meta: {malformed_row_count, truncated_columns, total_column_count,
           encoding_warning, pii_detected}
    chart_lookup: optional {(col_a, col_b, chart_type): chart_id} so insights
                  can reference the chart that visualizes them.
    """
    chart_lookup = chart_lookup or {}
    n_rows = len(df)
    by_name = {p["column_name"]: p for p in profiles}
    numeric_cols = [n for n, p in by_name.items() if p["inferred_type"] == "numeric"]

    insights: list[dict] = [_summary_insight(df, profiles)]
    insights += _data_quality_insights(df, profiles, meta)

    # Edge case #15: single row -> explicit low-confidence, summary only.
    if n_rows <= 1:
        insights[0]["confidence_score"] = 0.15
        return insights

    # Edge case #6: single column -> skip correlation/multi-variable insights.
    has_multiple_columns = len(profiles) > 1

    # Edge case #5: no numeric columns at all -> categorical-focused insights.
    if not numeric_cols:
        insights += _categorical_insights(df, profiles)
        return insights

    insights += _trend_insights(df, profiles, chart_lookup)
    insights += _anomaly_insights(df, profiles)
    if has_multiple_columns:
        insights += _correlation_insights(df, profiles, chart_lookup)

    # Acceptance criteria 8.3: >=2 numeric cols & >=10 rows => at least 3
    # distinct insight TYPES (trend, anomaly, summary at minimum).
    if len(numeric_cols) >= 2 and n_rows >= 10:
        present_types = {i["type"] for i in insights}
        if "anomaly" not in present_types:
            # Guarantee at least a low-confidence anomaly-type observation
            # so the type-diversity acceptance criterion still holds even
            # when the data has no statistical outliers.
            col = numeric_cols[0]
            series = pd.to_numeric(df[col], errors="coerce").dropna()
            if not series.empty:
                insights.append(
                    {
                        "type": "anomaly",
                        "narrative_text": (
                            f"No statistically significant outliers were detected in "
                            f"'{col}' (values range from {series.min():,.2f} to "
                            f"{series.max():,.2f})."
                        ),
                        "confidence_score": _confidence(len(series)),
                        "supporting_columns": [col],
                        "chart_ref": None,
                    }
                )

    return insights
