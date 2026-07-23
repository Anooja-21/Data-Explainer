from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app import models, schemas
from app.database import get_db
from app.dependencies import get_owned_dataset
from app.pdf_export import build_pdf_report

router = APIRouter(prefix="/api/v1/datasets", tags=["export"])


@router.get("/{dataset_id}/export/pdf")
def export_pdf(
    dataset: models.Dataset = Depends(get_owned_dataset),
    db: Session = Depends(get_db),
):
    profiles = (
        db.query(models.ColumnProfile)
        .filter(models.ColumnProfile.dataset_id == dataset.dataset_id)
        .all()
    )
    insights = (
        db.query(models.Insight)
        .filter(models.Insight.dataset_id == dataset.dataset_id)
        .order_by(models.Insight.generated_at.asc())
        .all()
    )
    pdf_bytes = build_pdf_report(dataset, profiles, insights)
    safe_name = dataset.file_name.rsplit(".", 1)[0]
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}_insights.pdf"'
        },
    )


@router.get("/{dataset_id}/export/json")
def export_json(
    dataset: models.Dataset = Depends(get_owned_dataset),
    db: Session = Depends(get_db),
):
    profiles = (
        db.query(models.ColumnProfile)
        .filter(models.ColumnProfile.dataset_id == dataset.dataset_id)
        .all()
    )
    insights = (
        db.query(models.Insight)
        .filter(models.Insight.dataset_id == dataset.dataset_id)
        .order_by(models.Insight.generated_at.asc())
        .all()
    )
    charts = (
        db.query(models.Chart).filter(models.Chart.dataset_id == dataset.dataset_id).all()
    )
    payload = {
        "dataset": schemas.DatasetOut.model_validate(dataset).model_dump(mode="json"),
        "profile": [
            schemas.ColumnProfileOut.model_validate(p).model_dump(mode="json")
            for p in profiles
        ],
        "insights": [
            schemas.InsightOut.model_validate(i).model_dump(mode="json") for i in insights
        ],
        "charts": [schemas.ChartOut.from_orm_chart(c).model_dump(mode="json") for c in charts],
    }
    safe_name = dataset.file_name.rsplit(".", 1)[0]
    return Response(
        content=json.dumps(payload, indent=2),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}_export.json"'
        },
    )
