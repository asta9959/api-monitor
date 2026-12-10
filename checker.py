import asyncio
import logging
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
from sqlalchemy import func, select

import models
from database import SessionLocal

logger = logging.getLogger(__name__)

# How often the loop looks for APIs that are due for another check.
POLL_SECONDS = 5
REQUEST_TIMEOUT = 10.0
# Open an incident only after this many failed checks in a row.
FAILURE_THRESHOLD = 3


def _as_utc(value: datetime) -> datetime:
    """SQLite often hands back naive datetimes; treat those as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


async def check_api(client: httpx.AsyncClient, api) -> dict:
    """GET one API and return the fields for a Check row.

    success is True only when a response arrives and its status is below 400.
    A timeout or connection error is a failed check with no status code.
    """
    started = time.perf_counter()
    try:
        response = await client.get(api.url, timeout=REQUEST_TIMEOUT)
    except (httpx.TimeoutException, httpx.ConnectError) as exc:
        return {
            "api_id": api.id,
            "status_code": None,
            "response_time_ms": None,
            "success": False,
            "error": str(exc) or exc.__class__.__name__,
        }

    elapsed_ms = (time.perf_counter() - started) * 1000
    return {
        "api_id": api.id,
        "status_code": response.status_code,
        "response_time_ms": elapsed_ms,
        "success": response.status_code < 400,
        "error": None,
    }


def _due_apis() -> list[SimpleNamespace]:
    """APIs with no check yet, or whose latest check is older than their interval."""
    db = SessionLocal()
    try:
        last_checked = (
            select(func.max(models.Check.checked_at))
            .where(models.Check.api_id == models.MonitoredAPI.id)
            .correlate(models.MonitoredAPI)
            .scalar_subquery()
        )
        rows = db.execute(select(models.MonitoredAPI, last_checked)).all()
        now = datetime.now(timezone.utc)
        due = []
        for api, checked_at in rows:
            if checked_at is not None:
                age = (now - _as_utc(checked_at)).total_seconds()
                if age < api.interval_seconds:
                    continue
            due.append(SimpleNamespace(id=api.id, url=api.url))
        return due
    finally:
        db.close()


def _failure_message(check: models.Check) -> str | None:
    if check.error:
        return check.error
    if check.status_code is not None:
        return f"HTTP {check.status_code}"
    return None


def _open_incident(db, api_id: int) -> models.Incident | None:
    return db.scalar(
        select(models.Incident)
        .where(models.Incident.api_id == api_id, models.Incident.resolved_at.is_(None))
        .order_by(models.Incident.id.desc())
        .limit(1)
    )


def _apply_incident(db, check: models.Check) -> None:
    """Open, update, or resolve the single open incident for this API."""
    incident = _open_incident(db, check.api_id)
    if check.success:
        if incident is not None:
            incident.resolved_at = check.checked_at
        return

    message = _failure_message(check)
    if incident is not None:
        incident.failure_count += 1
        incident.last_error = message
        return

    recent = db.scalars(
        select(models.Check.success)
        .where(models.Check.api_id == check.api_id)
        .order_by(models.Check.checked_at.desc(), models.Check.id.desc())
        .limit(FAILURE_THRESHOLD)
    ).all()
    if len(recent) < FAILURE_THRESHOLD or any(recent):
        return

    last_success_id = db.scalar(
        select(models.Check.id)
        .where(models.Check.api_id == check.api_id, models.Check.success.is_(True))
        .order_by(models.Check.checked_at.desc(), models.Check.id.desc())
        .limit(1)
    )
    streak_filter = [
        models.Check.api_id == check.api_id,
        models.Check.success.is_(False),
    ]
    if last_success_id is not None:
        streak_filter.append(models.Check.id > last_success_id)
    first = db.scalars(
        select(models.Check).where(*streak_filter).order_by(models.Check.id.asc()).limit(1)
    ).first()
    failure_count = db.scalar(
        select(func.count()).select_from(models.Check).where(*streak_filter)
    )
    db.add(
        models.Incident(
            api_id=check.api_id,
            started_at=first.checked_at,
            failure_count=int(failure_count or 0),
            last_error=message,
        )
    )


def _save_checks(results: list[dict]) -> None:
    if not results:
        return
    db = SessionLocal()
    try:
        checked_at = datetime.now(timezone.utc)
        for result in results:
            check = models.Check(checked_at=checked_at, **result)
            db.add(check)
            db.flush()
            _apply_incident(db, check)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


async def monitor_loop() -> None:
    """Every few seconds, check every API that is due and store one row each."""
    async with httpx.AsyncClient() as client:
        while True:
            try:
                due = await asyncio.to_thread(_due_apis)
                if due:
                    outcomes = await asyncio.gather(
                        *(check_api(client, api) for api in due),
                        return_exceptions=True,
                    )
                    results = []
                    for api, outcome in zip(due, outcomes):
                        if isinstance(outcome, Exception):
                            logger.exception("Check failed for api %s", api.id, exc_info=outcome)
                            results.append(
                                {
                                    "api_id": api.id,
                                    "status_code": None,
                                    "response_time_ms": None,
                                    "success": False,
                                    "error": str(outcome) or outcome.__class__.__name__,
                                }
                            )
                        else:
                            results.append(outcome)
                    await asyncio.to_thread(_save_checks, results)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Monitor loop iteration failed")
            await asyncio.sleep(POLL_SECONDS)
