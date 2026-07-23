"""
Selects 2-4 chart types based on column data types (PRD 4.1 / 8.4) and
pre-computes the data points the frontend's Recharts components render
directly, so the frontend needs zero client-side aggregation logic.
"""
from __future__ import annotations

import pandas as pd

MAX_CATEGORIES = 12
MAX_SCATTER_POINTS = 500
MAX_LINE_POINTS = 200


def _downsample(df: pd.DataFrame, max_points: int) -> pd.DataFrame:
    if len(df) <= max_points:
        return df
    step = max(len(df) // max_points, 1)
    return df.iloc[::step].head(max_points)


def build_charts(df: pd.DataFrame, profiles: list[dict]) -> list[dict]:
    by_name = {p["column_name"]: p for p in profiles}
    numeric_cols = [n for n, p in by_name.items() if p["inferred_type"] == "numeric"]
    categorical_cols = [
        n for n, p in by_name.items() if p["inferred_type"] in ("categorical", "boolean")
    ]
    datetime_cols = [n for n, p in by_name.items() if p["inferred_type"] == "datetime"]

    charts: list[dict] = []

    # 1) Datetime + numeric -> line chart (time series trend)
    if datetime_cols and numeric_cols:
        x_col, y_col = datetime_cols[0], numeric_cols[0]
        try:
            plot_df = df[[x_col, y_col]].copy()
            plot_df[x_col] = pd.to_datetime(plot_df[x_col], errors="coerce")
            plot_df[y_col] = pd.to_numeric(plot_df[y_col], errors="coerce")
            plot_df = plot_df.dropna().sort_values(x_col)
            plot_df = _downsample(plot_df, MAX_LINE_POINTS)
            data = [
                {x_col: row[x_col].strftime("%Y-%m-%d"), y_col: round(float(row[y_col]), 4)}
                for _, row in plot_df.iterrows()
            ]
            if data:
                charts.append(
                    {
                        "chart_type": "line",
                        "x_axis_column": x_col,
                        "y_axis_column": y_col,
                        "config_json": {"title": f"{y_col} over {x_col}"},
                        "chart_data": data,
                    }
                )
        except Exception:
            pass

    # 2) Categorical + numeric -> bar chart (mean of numeric per category)
    if categorical_cols and numeric_cols:
        x_col = categorical_cols[0]
        y_col = numeric_cols[0]
        try:
            grouped = (
                df[[x_col, y_col]]
                .assign(**{y_col: pd.to_numeric(df[y_col], errors="coerce")})
                .dropna()
                .groupby(x_col)[y_col]
                .mean()
                .sort_values(ascending=False)
                .head(MAX_CATEGORIES)
            )
            data = [
                {x_col: str(idx), y_col: round(float(val), 4)}
                for idx, val in grouped.items()
            ]
            if data:
                charts.append(
                    {
                        "chart_type": "bar",
                        "x_axis_column": x_col,
                        "y_axis_column": y_col,
                        "config_json": {"title": f"Average {y_col} by {x_col}"},
                        "chart_data": data,
                    }
                )
        except Exception:
            pass

    # 3) Two numeric columns -> scatter (correlation view)
    if len(numeric_cols) >= 2:
        x_col, y_col = numeric_cols[0], numeric_cols[1]
        try:
            plot_df = df[[x_col, y_col]].apply(pd.to_numeric, errors="coerce").dropna()
            plot_df = _downsample(plot_df, MAX_SCATTER_POINTS)
            data = [
                {x_col: round(float(row[x_col]), 4), y_col: round(float(row[y_col]), 4)}
                for _, row in plot_df.iterrows()
            ]
            if data:
                charts.append(
                    {
                        "chart_type": "scatter",
                        "x_axis_column": x_col,
                        "y_axis_column": y_col,
                        "config_json": {"title": f"{y_col} vs {x_col}"},
                        "chart_data": data,
                    }
                )
        except Exception:
            pass

    # 4) Single categorical -> pie/frequency chart
    if categorical_cols and len(charts) < 4:
        x_col = categorical_cols[0] if categorical_cols[0] not in [c.get("x_axis_column") for c in charts] else (
            categorical_cols[1] if len(categorical_cols) > 1 else categorical_cols[0]
        )
        try:
            counts = df[x_col].astype(str).value_counts().head(MAX_CATEGORIES)
            # NOTE: the frontend's ChartRenderer uses `x_axis_column` as the
            # Recharts `nameKey` and `y_axis_column ?? 'value'` as `dataKey`
            # directly against these row objects, so the keys here MUST
            # match x_axis_column/y_axis_column exactly (not literal
            # "name"/"value" strings) or the pie slices render empty.
            data = [{x_col: str(k), "value": int(v)} for k, v in counts.items()]
            if data:
                charts.append(
                    {
                        "chart_type": "pie",
                        "x_axis_column": x_col,
                        "y_axis_column": "value",
                        "config_json": {"title": f"Distribution of {x_col}"},
                        "chart_data": data,
                    }
                )
        except Exception:
            pass

    # 5) Fallback: single numeric column -> histogram
    if not charts and numeric_cols:
        x_col = numeric_cols[0]
        try:
            series = pd.to_numeric(df[x_col], errors="coerce").dropna()
            bins = min(10, max(series.nunique(), 1))
            counts, edges = pd.cut(series, bins=bins, retbins=True, duplicates="drop")
            hist = counts.value_counts().sort_index()
            # Keys must match x_axis_column/y_axis_column since ChartRenderer
            # reads dataKey={x_axis_column} / dataKey={y_axis_column ?? 'value'}
            # straight off these row objects.
            data = [
                {"bucket": str(interval), "value": int(count)}
                for interval, count in hist.items()
            ]
            if data:
                charts.append(
                    {
                        "chart_type": "histogram",
                        "x_axis_column": "bucket",
                        "y_axis_column": "value",
                        "config_json": {"title": f"Distribution of {x_col}"},
                        "chart_data": data,
                    }
                )
        except Exception:
            pass

    return charts[:4]
