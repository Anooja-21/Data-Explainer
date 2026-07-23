from __future__ import annotations

import math

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, status
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app import models, schemas
from app.analysis_pipeline import run_analysis
from app.config import get_settings
from app.database import get_db
from app.dependencies import get_current_user, get_owned_dataset
from app.storage import get_storage_backend

router = APIRouter(prefix="/api/v1/datasets", tags=["datasets"])
settings = get_settings()


@router.post("/upload", response_model=schemas.UploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_dataset(
    file: UploadFile,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    # Edge case #3: reject non-CSV/TSV content up front by filename/MIME.
    filename = file.filename or "upload.csv"
    if not filename.lower().endswith((".csv", ".tsv")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .csv and .tsv files are supported in this release.",
        )

    raw = await file.read()

    # Edge case #1: empty file.
    if len(raw) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This file has no data rows to analyze.",
        )

    # Edge case #2: enforce plan-tier size limit.
    max_bytes = (
        settings.PRO_TIER_MAX_UPLOAD_BYTES
        if current_user.plan_tier in ("pro", "team")
        else settings.FREE_TIER_MAX_UPLOAD_BYTES
    )
    if len(raw) > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=(
                f"File exceeds the {limit_mb}MB limit for your plan. "
                f"Upgrade your plan or trim the file."
            ),
        )

    storage = get_storage_backend()
    storage_url = storage.save(current_user.user_id, filename, raw)

    dataset = models.Dataset(
        user_id=current_user.user_id,
        file_name=filename,
        file_size_bytes=len(raw),
        storage_url=storage_url,
        upload_status="processing",
    )
    db.add(dataset)
    db.commit()
    db.refresh(dataset)

    job = models.AnalysisJob(dataset_id=dataset.dataset_id, status="queued")
    db.add(job)
    db.commit()
    db.refresh(job)

    if settings.ASYNC_PROCESSING:
        # PRD's queue-based flow: enqueue and return immediately. The client
        # is expected to poll GET /datasets/{id}/jobs/{job_id}.
        from app.celery_app import run_analysis_task

        run_analysis_task.delay(dataset.dataset_id, job.job_id)
    else:
        # Default: runs synchronously so the bundled frontend (which does not
        # poll job status) gets a fully analyzed dataset back from a single
        # request.
        try:
            run_analysis(db, dataset, job, raw)
        except Exception as exc:  # pragma: no cover - defensive catch-all
            import traceback

            traceback.print_exc()
            dataset.upload_status = "failed"
            dataset.error_message = str(exc)
            job.status = "failed"
            job.error_message = str(exc)
            db.add_all([dataset, job])
            db.commit()

    return schemas.UploadResponse(
        dataset_id=dataset.dataset_id,
        upload_status=dataset.upload_status,
        job_id=job.job_id,
    )


@router.get("", response_model=schemas.DatasetListOut)
def list_datasets(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    query = (
        db.query(models.Dataset)
        .filter(models.Dataset.user_id == current_user.user_id)
        .order_by(desc(models.Dataset.uploaded_at))
    )
    total = query.count()
    items = query.offset((page - 1) * page_size).limit(page_size).all()
    return schemas.DatasetListOut(
        datasets=[schemas.DatasetOut.model_validate(d) for d in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{dataset_id}", response_model=schemas.DatasetOut)
def get_dataset(dataset: models.Dataset = Depends(get_owned_dataset)):
    return schemas.DatasetOut.model_validate(dataset)


@router.delete("/{dataset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_dataset(
    dataset: models.Dataset = Depends(get_owned_dataset),
    db: Session = Depends(get_db),
):
    storage = get_storage_backend()
    try:
        storage.delete(dataset.storage_url)
    except FileNotFoundError:
        pass
    db.delete(dataset)  # cascades to profiles/insights/charts/jobs
    db.commit()
    return None