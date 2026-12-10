from datetime import datetime
from pydantic import BaseModel, HttpUrl, Field, ConfigDict


class APICreate(BaseModel):
    """What the client sends when adding an API."""
    name: str = Field(min_length=1, max_length=100)
    url: HttpUrl
    interval_seconds: int = Field(default=60, ge=10, le=3600)


class APIOut(BaseModel):
    """What we send back."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    url: str
    interval_seconds: int
    created_at: datetime


class CheckOut(BaseModel):
    """One stored health-check result."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    api_id: int
    status_code: int | None
    response_time_ms: float | None
    success: bool
    error: str | None
    checked_at: datetime


class APIStats(BaseModel):
    """Totals for one monitored API."""
    total_checks: int
    uptime_percent: float
    avg_response_ms: float | None
    last_status: str
    last_checked_at: datetime | None


class APIStatus(BaseModel):
    """Latest health snapshot for one monitored API."""
    id: int
    name: str
    url: str
    last_status: str
    last_response_ms: float | None
    last_status_code: int | None
    uptime_percent: float
    last_checked_at: datetime | None
    has_open_incident: bool


class IncidentOut(BaseModel):
    """One outage, including the API it belongs to."""
    id: int
    api_id: int
    name: str
    url: str
    started_at: datetime
    resolved_at: datetime | None
    duration_seconds: float
    status: str
    failure_count: int
    last_error: str | None
