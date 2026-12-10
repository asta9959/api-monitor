# API Monitoring & Incident Management Platform

A platform that continuously checks the availability and response time of REST APIs, detects failures automatically, and tracks incidents from start to recovery, with a live dashboard.

![Dashboard](screenshots/dashboard.png)

## Features

- **Automated health checks**: a background task pings every monitored API at its own interval (10 s to 1 h), measuring status code and response time. Timeouts and connection errors are recorded as failures.
- **Incident management**: an incident opens after 3 consecutive failures and closes automatically on the next successful check, with duration, failure count and last error.
- **Uptime and latency stats**: per-API uptime %, average response time and check history.
- **Live dashboard**: React UI that refreshes every 5 seconds, with summary cards, status table, latency chart and incident history.
- **REST API** with interactive docs at `/docs`.
- **Dockerized**: one command starts the app and PostgreSQL.

![Latency chart](screenshots/details.png)

## Tech stack

Python, FastAPI, SQLAlchemy, PostgreSQL (SQLite for local development), httpx, React 18 (CDN, no build step), Chart.js, Docker, Docker Compose.

## Run with Docker

```bash
docker compose up --build
```

Open http://localhost:8000/dashboard (API docs at http://localhost:8000/docs).

## Run locally (SQLite, no Docker)

```bash
python -m pip install -r requirements.txt
python -m uvicorn main:app --reload
```

Set `DATABASE_URL` (for example `postgresql+psycopg2://user:pass@host:5432/db`) to use PostgreSQL instead.

## API overview

| Method | Endpoint | Description |
|---|---|---|
| POST | `/apis` | Add an API to monitor |
| GET | `/apis` | List monitored APIs |
| GET | `/apis/{id}` | Get one API |
| DELETE | `/apis/{id}` | Remove an API and its history |
| GET | `/apis/{id}/checks` | Recent health checks |
| GET | `/apis/{id}/stats` | Uptime %, average response time, last status |
| GET | `/apis/{id}/incidents` | Incidents for one API |
| GET | `/status` | Current status of every API |
| GET | `/incidents` | All incidents (`?status=open\|resolved\|all`) |
| GET | `/dashboard` | The web dashboard |

## How incidents work

1. Every check is saved as a row in `checks`.
2. After 3 failed checks in a row, an incident opens, starting at the first failure of the streak.
3. Further failures increase the failure count and update the last error.
4. The next successful check resolves the incident and records its duration.

## Project structure

```
main.py          FastAPI app and endpoints
models.py        SQLAlchemy tables (monitored_apis, checks, incidents)
schemas.py       Pydantic request/response models
database.py      Database connection
checker.py       Background health checker and incident logic
static/          React dashboard (index.html)
Dockerfile, docker-compose.yml
```
