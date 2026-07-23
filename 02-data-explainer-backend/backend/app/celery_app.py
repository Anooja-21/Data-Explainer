"""
Optional Celery worker for the PRD's async, queue-based analysis flow
(section 3: "Redis + BullMQ / Celery ... Handle large file processing
asynchronously").

By default (ASYNC_PROCESSING=false) the API runs `run_analysis` synchronously
inside the upload request, which is what the bundled frontend expects since
it does not poll job status. To switch to the fully async flow described in
the PRD:

  1. Set ASYNC_PROCESSING=true and configure CELERY_BROKER_URL /
     CELERY_RESULT_BACKEND (a local Redis works out of the box, see
     docker-compose.yml).
  2. Run a worker:  celery -A app.celery_app worker --loglevel=info
  3. Update the frontend to poll GET /datasets/{id}/jobs/{job_id} after
     upload instead of assuming synchronous completion (see the
     `pollJobUntilComplete` helper added to src/api/datasets.ts).

The task body simply re-uses `run_analysis`, so business logic lives in one
place regardless of which execution mode is active.
"""
from __future__ import annotations

from celery import Celery

from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "data_explainer",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
)
celery_app.conf.task_serializer = "json"
celery_app.conf.result_serializer = "json"
celery_app.conf.accept_content = ["json"]


@celery_app.task(name="run_analysis_task", bind=True, max_retries=2)
def run_analysis_task(self, dataset_id: str, job_id: str) -> None:
    # Imported lazily to avoid circular imports and to keep worker startup
    # fast when Celery isn't in use.
    from app.analysis_pipeline import run_analysis
    from app.database import SessionLocal
    from app import models
    from app.storage import get_storage_backend

    db = SessionLocal()
    try:
        dataset = db.get(models.Dataset, dataset_id)
        job = db.get(models.AnalysisJob, job_id)
        if dataset is None or job is None:
            return
        storage = get_storage_backend()
        raw_bytes = storage.read(dataset.storage_url)
        run_analysis(db, dataset, job, raw_bytes)
    except Exception as exc:
        try:
            self.retry(exc=exc, countdown=5)
        except self.MaxRetriesExceededError:
            dataset = db.get(models.Dataset, dataset_id)
            job = db.get(models.AnalysisJob, job_id)
            if dataset and job:
                dataset.upload_status = "failed"
                dataset.error_message = "Analysis failed after multiple retries."
                job.status = "failed"
                job.error_message = str(exc)
                db.add_all([dataset, job])
                db.commit()
    finally:
        db.close()
