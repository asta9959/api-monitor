import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Depends, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

import checker
import models, schemas
from database import Base, engine, get_db

# Creates the tables if they don't exist yet.
Base.metadata.create_all(bind=engine)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(checker.monitor_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="API Monitor", lifespan=lifespan)

# Lets the React app (running on another port) call this backend.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def root():
    return {"status": "ok"}


@app.get("/dashboard")
def dashboard():
    """Single-file React dashboard. No Node or build step."""
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.post("/apis", response_model=schemas.APIOut, status_code=201)
def add_api(payload: schemas.APICreate, db: Session = Depends(get_db)):
    url = str(payload.url)
    if db.scalar(select(models.MonitoredAPI).where(models.MonitoredAPI.url == url)):
        raise HTTPException(status_code=409, detail="This URL is already being monitored")
    api = models.MonitoredAPI(
        name=payload.name, url=url, interval_seconds=payload.interval_seconds
    )
    db.add(api)
    db.commit()
    db.refresh(api)
    return api


@app.get("/apis", response_model=list[schemas.APIOut])
def list_apis(db: Session = Depends(get_db)):
    return db.scalars(select(models.MonitoredAPI).order_by(models.MonitoredAPI.id)).all()


@app.get("/apis/{api_id}", response_model=schemas.APIOut)
def get_api(api_id: int, db: Session = Depends(get_db)):
    api = db.get(models.MonitoredAPI, api_id)
    if not api:
        raise HTTPException(status_code=404, detail="API not found")
    return api


@app.delete("/apis/{api_id}", status_code=204)
def delete_api(api_id: int, db: Session = Depends(get_db)):
    api = db.get(models.MonitoredAPI, api_id)
    if not api:
        raise HTTPException(status_code=404, detail="API not found")
    db.delete(api)
    db.commit()


@app.get("/apis/{api_id}/checks", response_model=list[schemas.CheckOut])
def list_checks(
    api_id: int,
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """Most recent health checks for one API. Defaults to the latest 50."""
    if not db.get(models.MonitoredAPI, api_id):
        raise HTTPException(status_code=404, detail="API not found")
    return db.scalars(
        select(models.Check)
        .where(models.Check.api_id == api_id)
        .order_by(models.Check.checked_at.desc(), models.Check.id.desc())
        .limit(limit)
    ).all()


def _status_word(success: bool | None) -> str:
    if success is None:
        return "unknown"
    return "up" if success else "down"


def _uptime_percent(total: int | None, successes: int | None) -> float:
    total = int(total or 0)
    if total == 0:
        return 0.0
    return round(int(successes or 0) / total * 100, 2)


def _average_ms(value) -> float | None:
    if value is None:
        return None
    return round(float(value), 2)


def _check_aggregates():
    """One row per API: how many checks, how many succeeded, average success time."""
    return (
        select(
            models.Check.api_id.label("api_id"),
            func.count(models.Check.id).label("total"),
            func.sum(case((models.Check.success.is_(True), 1), else_=0)).label("successes"),
            func.avg(
                case((models.Check.success.is_(True), models.Check.response_time_ms))
            ).label("avg_ms"),
        )
        .group_by(models.Check.api_id)
        .subquery()
    )


def _latest_checks():
    """One row per API: the newest check. Window function, so this stays one query."""
    ranked = (
        select(
            models.Check.api_id.label("api_id"),
            models.Check.success.label("success"),
            models.Check.response_time_ms.label("response_time_ms"),
            models.Check.status_code.label("status_code"),
            models.Check.checked_at.label("checked_at"),
            func.row_number()
            .over(
                partition_by=models.Check.api_id,
                order_by=(models.Check.checked_at.desc(), models.Check.id.desc()),
            )
            .label("rn"),
        )
        .subquery()
    )
    return select(ranked).where(ranked.c.rn == 1).subquery()


@app.get("/apis/{api_id}/stats", response_model=schemas.APIStats)
def api_stats(api_id: int, db: Session = Depends(get_db)):
    if not db.get(models.MonitoredAPI, api_id):
        raise HTTPException(status_code=404, detail="API not found")

    aggregates = _check_aggregates()
    latest = _latest_checks()
    row = db.execute(
        select(
            aggregates.c.total,
            aggregates.c.successes,
            aggregates.c.avg_ms,
            latest.c.success,
            latest.c.checked_at,
        )
        .select_from(models.MonitoredAPI)
        .outerjoin(aggregates, aggregates.c.api_id == models.MonitoredAPI.id)
        .outerjoin(latest, latest.c.api_id == models.MonitoredAPI.id)
        .where(models.MonitoredAPI.id == api_id)
    ).one()

    return schemas.APIStats(
        total_checks=int(row.total or 0),
        uptime_percent=_uptime_percent(row.total, row.successes),
        avg_response_ms=_average_ms(row.avg_ms),
        last_status=_status_word(row.success),
        last_checked_at=row.checked_at,
    )


@app.get("/status", response_model=list[schemas.APIStatus])
def status(db: Session = Depends(get_db)):
    aggregates = _check_aggregates()
    latest = _latest_checks()
    open_incidents = _open_incident_apis()
    rows = db.execute(
        select(
            models.MonitoredAPI.id,
            models.MonitoredAPI.name,
            models.MonitoredAPI.url,
            aggregates.c.total,
            aggregates.c.successes,
            latest.c.success,
            latest.c.response_time_ms,
            latest.c.status_code,
            latest.c.checked_at,
            open_incidents.c.api_id.label("open_api_id"),
        )
        .outerjoin(aggregates, aggregates.c.api_id == models.MonitoredAPI.id)
        .outerjoin(latest, latest.c.api_id == models.MonitoredAPI.id)
        .outerjoin(open_incidents, open_incidents.c.api_id == models.MonitoredAPI.id)
        .order_by(models.MonitoredAPI.id)
    ).all()
    return [
        schemas.APIStatus(
            id=row.id,
            name=row.name,
            url=row.url,
            last_status=_status_word(row.success),
            last_response_ms=None if row.response_time_ms is None else float(row.response_time_ms),
            last_status_code=row.status_code,
            uptime_percent=_uptime_percent(row.total, row.successes),
            last_checked_at=row.checked_at,
            has_open_incident=row.open_api_id is not None,
        )
        for row in rows
    ]


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _duration_seconds(started_at: datetime, resolved_at: datetime | None) -> float:
    end = _as_utc(resolved_at) if resolved_at is not None else datetime.now(timezone.utc)
    return round((end - _as_utc(started_at)).total_seconds(), 2)


def _open_incident_apis():
    """API ids that currently have an unresolved incident."""
    return (
        select(models.Incident.api_id.label("api_id"))
        .where(models.Incident.resolved_at.is_(None))
        .distinct()
        .subquery()
    )


def _incident_rows(db: Session, status: str, limit: int, api_id: int | None = None):
    query = (
        select(models.Incident, models.MonitoredAPI.name, models.MonitoredAPI.url)
        .join(models.MonitoredAPI, models.Incident.api_id == models.MonitoredAPI.id)
        .order_by(models.Incident.started_at.desc(), models.Incident.id.desc())
        .limit(limit)
    )
    if api_id is not None:
        query = query.where(models.Incident.api_id == api_id)
    if status == "open":
        query = query.where(models.Incident.resolved_at.is_(None))
    elif status == "resolved":
        query = query.where(models.Incident.resolved_at.is_not(None))
    rows = []
    for incident, name, url in db.execute(query).all():
        rows.append(
            schemas.IncidentOut(
                id=incident.id,
                api_id=incident.api_id,
                name=name,
                url=url,
                started_at=incident.started_at,
                resolved_at=incident.resolved_at,
                duration_seconds=_duration_seconds(incident.started_at, incident.resolved_at),
                status="open" if incident.resolved_at is None else "resolved",
                failure_count=incident.failure_count,
                last_error=incident.last_error,
            )
        )
    return rows


@app.get("/incidents", response_model=list[schemas.IncidentOut])
def list_incidents(
    status: Literal["open", "resolved", "all"] = "all",
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """Newest incidents. status=open, resolved, or all."""
    return _incident_rows(db, status, limit)


@app.get("/apis/{api_id}/incidents", response_model=list[schemas.IncidentOut])
def list_api_incidents(
    api_id: int,
    status: Literal["open", "resolved", "all"] = "all",
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
):
    if not db.get(models.MonitoredAPI, api_id):
        raise HTTPException(status_code=404, detail="API not found")
    return _incident_rows(db, status, limit, api_id=api_id)
