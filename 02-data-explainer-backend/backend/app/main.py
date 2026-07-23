from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import models  # noqa: F401  (ensures models are registered on Base.metadata)
from app.config import get_settings
from app.database import Base, engine
from app.routers import analysis, auth, datasets, export

settings = get_settings()

app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    description=(
        "Backend API for Data Explainer — upload a CSV, get AI-generated, "
        "plain-language insights grounded in computed statistics."
    ),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup() -> None:
    # For local dev / the bundled SQLite default. In production, manage
    # schema changes with Alembic migrations instead of create_all().
    Base.metadata.create_all(bind=engine)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    # Normalize error shape to {"detail": ..., "code": ...} per schemas.ErrorResponse
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.get("/health")
def health_check():
    return {"status": "ok"}


app.include_router(auth.router)
app.include_router(datasets.router)
app.include_router(analysis.router)
app.include_router(analysis.insights_router)
app.include_router(export.router)
