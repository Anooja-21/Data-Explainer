from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app import models
from app.chart_builder import build_charts
from app.csv_processing import CSVValidationError, ParseResult, profile_dataframe, validate_and_parse_csv
from app.insight_engine import generate_insights
from app.pii import scan_dataframe_for_pii


def run_analysis(db: Session, dataset: models.Dataset, job: models.AnalysisJob, raw_bytes: bytes) -> None:
    """
    Runs synchronously inside the upload request (see app.config.ASYNC_PROCESSING
    for the alternative Celery-backed flow). Mutates `dataset` and `job` in
    place and commits. Any failure marks both as failed with a clear message
    rather than raising, so the upload endpoint can always return a clean
    response to the frontend.
    """
    job.status = "running"
    db.add(job)
    db.commit()

    try:
        parsed: ParseResult = validate_and_parse_csv(raw_bytes, dataset.file_name)
    except CSVValidationError as exc:
        dataset.upload_status = "failed"
        dataset.error_message = exc.message
        job.status = "failed"
        job.error_message = exc.message
        job.completed_at = datetime.now(timezone.utc)
        db.add_all([dataset, job])
        db.commit()
        return

    df = parsed.df
    profiles = profile_dataframe(df)
    pii_categories = scan_dataframe_for_pii(df)

    charts = build_charts(df, profiles)

    # Map (col_a, col_b, chart_type) -> chart_id once persisted, so insights
    # can cross-reference the chart that visualizes them (Insight.chart_ref).
    chart_lookup: dict[tuple, str] = {}
    chart_models: list[models.Chart] = []
    for c in charts:
        chart_model = models.Chart(
            dataset_id=dataset.dataset_id,
            chart_type=c["chart_type"],
            x_axis_column=c["x_axis_column"],
            y_axis_column=c["y_axis_column"],
            config_json=c["config_json"],
            chart_data=c["chart_data"],
        )
        chart_models.append(chart_model)
        key_cols = tuple(sorted([c["x_axis_column"], c["y_axis_column"] or ""]))
        chart_lookup[(key_cols[0], key_cols[1], c["chart_type"])] = chart_model

    meta = {
        "malformed_row_count": parsed.malformed_row_count,
        "truncated_columns": parsed.truncated_columns,
        "total_column_count": parsed.total_column_count,
        "encoding_warning": parsed.encoding_warning,
        "pii_detected": bool(pii_categories),
    }

    # Build a lookup keyed the same (sorted col pair, type) so
    # generate_insights can find the right chart_id; done in a second pass
    # since chart_model.chart_id is only assigned once added+flushed.
    db.add_all(chart_models)
    db.flush()
    resolved_lookup = {}
    for c in charts:
        key_cols = tuple(sorted([c["x_axis_column"], c["y_axis_column"] or ""]))
        match = next(
            (
                cm
                for cm in chart_models
                if cm.chart_type == c["chart_type"]
                and tuple(sorted([cm.x_axis_column, cm.y_axis_column or ""])) == key_cols
            ),
            None,
        )
        if match:
            resolved_lookup[(c["x_axis_column"], c["y_axis_column"], c["chart_type"])] = match.chart_id
            resolved_lookup[(c["y_axis_column"], c["x_axis_column"], c["chart_type"])] = match.chart_id

    insight_dicts = generate_insights(df, profiles, meta, chart_lookup=resolved_lookup)

    insight_models = [
        models.Insight(
            dataset_id=dataset.dataset_id,
            type=i["type"],
            narrative_text=i["narrative_text"],
            confidence_score=i["confidence_score"],
            supporting_columns=i["supporting_columns"],
            chart_ref=i["chart_ref"],
        )
        for i in insight_dicts
    ]

    profile_models = [
        models.ColumnProfile(
            dataset_id=dataset.dataset_id,
            column_name=p["column_name"],
            inferred_type=p["inferred_type"],
            null_count=p["null_count"],
            unique_count=p["unique_count"],
            min=p["min"],
            max=p["max"],
            mean=p["mean"],
            std_dev=p["std_dev"],
            top_values=p["top_values"],
            non_numeric_ratio=p["non_numeric_ratio"],
        )
        for p in profiles
    ]

    dataset.row_count = int(len(df))
    dataset.column_count = int(len(df.columns))
    dataset.upload_status = "completed"
    dataset.pii_detected = bool(pii_categories)
    dataset.truncated_columns = parsed.truncated_columns
    dataset.encoding_warning = parsed.encoding_warning

    job.status = "succeeded"
    job.completed_at = datetime.now(timezone.utc)

    db.add_all([dataset, job, *profile_models, *insight_models])
    db.commit()
