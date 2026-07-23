"""
Pydantic response/request models.

Field names and shapes are kept byte-for-byte identical to
`frontend/src/types/index.ts` so the bundled React app can talk to this
backend with zero changes to its rendering code. A few additive,
optional fields (e.g. `pii_detected`) are included because extra JSON
properties are simply ignored by the TypeScript consumers.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

# ---------------------------------------------------------------------------
# Shared / enums
# ---------------------------------------------------------------------------

PlanTier = Literal["free", "pro", "team"]
UploadStatus = Literal["pending", "processing", "completed", "failed"]
ColumnType = Literal["numeric", "categorical", "datetime", "text", "boolean"]
InsightType = Literal["trend", "anomaly", "correlation", "summary", "data_quality"]
ChartType = Literal["bar", "line", "scatter", "histogram", "pie"]
JobStatus = Literal["queued", "running", "succeeded", "failed"]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

class SignupRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class UserOut(ORMModel):
    user_id: str
    email: str
    name: str
    plan_tier: PlanTier
    created_at: datetime
    last_login_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserOut


# ---------------------------------------------------------------------------
# Dataset
# ---------------------------------------------------------------------------

class DatasetOut(ORMModel):
    dataset_id: str
    user_id: str
    file_name: str
    file_size_bytes: int
    storage_url: str
    row_count: int
    column_count: int
    upload_status: UploadStatus
    uploaded_at: datetime
    # Additive, optional fields surfaced for edge-case UX (safe extras).
    pii_detected: bool = False
    truncated_columns: bool = False
    encoding_warning: str | None = None
    error_message: str | None = None


class DatasetListOut(BaseModel):
    datasets: list[DatasetOut]
    total: int
    page: int
    page_size: int


class UploadResponse(BaseModel):
    dataset_id: str
    upload_status: UploadStatus
    job_id: str


# ---------------------------------------------------------------------------
# Column profile
# ---------------------------------------------------------------------------

class TopValue(BaseModel):
    value: str
    count: int


class ColumnProfileOut(ORMModel):
    column_profile_id: str
    dataset_id: str
    column_name: str
    inferred_type: ColumnType
    null_count: int
    unique_count: int
    min: float | None
    max: float | None
    mean: float | None
    std_dev: float | None
    top_values: list[TopValue]


class ColumnProfileListOut(BaseModel):
    dataset_id: str
    columns: list[ColumnProfileOut]
    truncated: bool = False
    profiled_column_count: int = 0
    total_column_count: int = 0


# ---------------------------------------------------------------------------
# Insight
# ---------------------------------------------------------------------------

class InsightOut(ORMModel):
    insight_id: str
    dataset_id: str
    type: InsightType
    narrative_text: str
    confidence_score: float
    supporting_columns: list[str]
    chart_ref: str | None
    generated_at: datetime


class InsightListOut(BaseModel):
    dataset_id: str
    insights: list[InsightOut]


class InsightFeedbackRequest(BaseModel):
    helpful: bool


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


class AskResponse(BaseModel):
    dataset_id: str
    question: str
    answer: str
    supporting_columns: list[str] = []
    confidence_score: float = 0.5


# ---------------------------------------------------------------------------
# Chart
# ---------------------------------------------------------------------------

class ChartOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    chart_id: str
    dataset_id: str
    chart_type: ChartType
    x_axis_column: str
    y_axis_column: str | None
    config_json: dict[str, Any]
    data: list[dict[str, Any]] = Field(default_factory=list)

    @classmethod
    def from_orm_chart(cls, chart) -> "ChartOut":
        return cls(
            chart_id=chart.chart_id,
            dataset_id=chart.dataset_id,
            chart_type=chart.chart_type,
            x_axis_column=chart.x_axis_column,
            y_axis_column=chart.y_axis_column,
            config_json=chart.config_json or {},
            data=chart.chart_data or [],
        )


class ChartListOut(BaseModel):
    dataset_id: str
    charts: list[ChartOut]


# ---------------------------------------------------------------------------
# Analysis job
# ---------------------------------------------------------------------------

class AnalysisJobOut(ORMModel):
    job_id: str
    dataset_id: str
    status: JobStatus
    error_message: str | None
    started_at: datetime
    completed_at: datetime | None


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class ErrorResponse(BaseModel):
    detail: str
    code: str | None = None
