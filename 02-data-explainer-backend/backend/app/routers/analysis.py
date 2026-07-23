from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app import models, schemas
from app.config import get_settings
from app.database import get_db
from app.dependencies import get_current_user, get_owned_dataset

settings = get_settings()

# Two prefixes are needed because the PRD nests jobs/profile/insights/charts/ask
# under /datasets/{dataset_id}/..., but insight feedback lives directly under
# /insights/{insight_id}/feedback (PRD section 6.3).
router = APIRouter(prefix="/api/v1/datasets", tags=["analysis"])
insights_router = APIRouter(prefix="/api/v1/insights", tags=["insights"])


@router.get("/{dataset_id}/jobs/{job_id}", response_model=schemas.AnalysisJobOut)
def get_job(
    job_id: str,
    dataset: models.Dataset = Depends(get_owned_dataset),
    db: Session = Depends(get_db),
):
    job = db.get(models.AnalysisJob, job_id)
    if job is None or job.dataset_id != dataset.dataset_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return schemas.AnalysisJobOut.model_validate(job)


@router.get("/{dataset_id}/profile", response_model=schemas.ColumnProfileListOut)
def get_profile(
    dataset: models.Dataset = Depends(get_owned_dataset),
    db: Session = Depends(get_db),
):
    columns = (
        db.query(models.ColumnProfile)
        .filter(models.ColumnProfile.dataset_id == dataset.dataset_id)
        .all()
    )
    return schemas.ColumnProfileListOut(
        dataset_id=dataset.dataset_id,
        columns=[schemas.ColumnProfileOut.model_validate(c) for c in columns],
        truncated=dataset.truncated_columns,
        profiled_column_count=len(columns),
        total_column_count=dataset.column_count,
    )


@router.get("/{dataset_id}/insights", response_model=schemas.InsightListOut)
def get_insights(
    dataset: models.Dataset = Depends(get_owned_dataset),
    db: Session = Depends(get_db),
):
    insights = (
        db.query(models.Insight)
        .filter(models.Insight.dataset_id == dataset.dataset_id)
        .order_by(models.Insight.generated_at.asc())
        .all()
    )
    return schemas.InsightListOut(
        dataset_id=dataset.dataset_id,
        insights=[schemas.InsightOut.model_validate(i) for i in insights],
    )


@router.get("/{dataset_id}/charts", response_model=schemas.ChartListOut)
def get_charts(
    dataset: models.Dataset = Depends(get_owned_dataset),
    db: Session = Depends(get_db),
):
    charts = (
        db.query(models.Chart).filter(models.Chart.dataset_id == dataset.dataset_id).all()
    )
    return schemas.ChartListOut(
        dataset_id=dataset.dataset_id,
        charts=[schemas.ChartOut.from_orm_chart(c) for c in charts],
    )


@router.post("/{dataset_id}/ask", response_model=schemas.AskResponse)
def ask_question(
    payload: schemas.AskRequest,
    dataset: models.Dataset = Depends(get_owned_dataset),
    db: Session = Depends(get_db),
):
    """
    Phase 2 (PRD 4.2): natural-language follow-up questions about the
    uploaded data. Grounded the same way as insight narratives — the model
    (or the deterministic fallback) is only ever shown the already-computed
    ColumnProfile stats, never the raw data, so answers stay traceable and
    PII never reaches the LLM.
    """
    if dataset.upload_status != "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This dataset hasn't finished processing yet.",
        )

    profiles = (
        db.query(models.ColumnProfile)
        .filter(models.ColumnProfile.dataset_id == dataset.dataset_id)
        .all()
    )
    stats_context = [
        {
            "column_name": p.column_name,
            "type": p.inferred_type,
            "null_count": p.null_count,
            "unique_count": p.unique_count,
            "min": p.min,
            "max": p.max,
            "mean": p.mean,
            "std_dev": p.std_dev,
            "top_values": p.top_values,
        }
        for p in profiles
    ]
    mentioned = [
        p.column_name
        for p in profiles
        if p.column_name.lower() in payload.question.lower()
    ]

    answer = _answer_from_stats(payload.question, stats_context)
    return schemas.AskResponse(
        dataset_id=dataset.dataset_id,
        question=payload.question,
        answer=answer,
        supporting_columns=mentioned or [p.column_name for p in profiles[:3]],
        confidence_score=0.6 if mentioned else 0.4,
    )


def _answer_from_stats(question: str, stats_context: list[dict]) -> str:
    if settings.ANTHROPIC_API_KEY:
        try:
            import anthropic

            client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
            response = client.messages.create(
                model=settings.ANTHROPIC_MODEL,
                max_tokens=300,
                messages=[
                    {
                        "role": "user",
                        "content": (
                            "You answer questions about a dataset using ONLY the "
                            "computed column statistics provided below as JSON. "
                            "Never invent a number that isn't derivable from these "
                            "stats. If the stats can't answer the question, say so "
                            "plainly instead of guessing.\n\n"
                            f"Column statistics:\n{json.dumps(stats_context, default=str)}\n\n"
                            f"Question: {question}"
                        ),
                    }
                ],
            )
            text = "".join(
                b.text for b in response.content if getattr(b, "type", "") == "text"
            ).strip()
            if text:
                return text
        except Exception:
            pass

    # Deterministic fallback: no API key, or the API call failed.
    if not stats_context:
        return "This dataset has no profiled columns to answer that question from."
    lines = [
        f"'{c['column_name']}' ({c['type']})"
        + (
            f": ranges from {c['min']:,.2f} to {c['max']:,.2f}, average {c['mean']:,.2f}"
            if c["type"] == "numeric" and c["mean"] is not None
            else f": {c['unique_count']} unique values, {c['null_count']} missing"
        )
        for c in stats_context[:5]
    ]
    return (
        "I can't run a live AI query right now, but here's what the computed "
        "column statistics show: " + "; ".join(lines) + "."
    )


@insights_router.post("/{insight_id}/feedback", status_code=status.HTTP_204_NO_CONTENT)
def submit_feedback(
    insight_id: str,
    payload: schemas.InsightFeedbackRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    insight = db.get(models.Insight, insight_id)
    if insight is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Insight not found")
    dataset = db.get(models.Dataset, insight.dataset_id)
    if dataset is None or dataset.user_id != current_user.user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Insight not found")

    if payload.helpful:
        insight.helpful_votes += 1
    else:
        insight.unhelpful_votes += 1
    db.add(insight)
    db.commit()
    return None
