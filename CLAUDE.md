# Beam Nesting Service

A FastAPI microservice that solves 1D bin-packing for structural steel beams using Google OR-Tools CP-SAT solver. Given a list of beam segments to cut and available stock lengths, it optimises which pieces to cut from which bars to maximise utilisation and minimise waste.

Ported from the Jupyter notebook at `C:\Dev\PSS\ifc British Sugar\Refined Nesting.ipynb`.

## Project structure

```
nesting-service/
  Dockerfile
  docker-compose.yml
  requirements.txt
  app/
    __init__.py
    main.py              # FastAPI app, lifespan, CORS, root + health endpoints
    config.py            # Pydantic Settings (env prefix NESTING_)
    routers/
      nesting.py         # All /api/v1/nesting/ endpoints + Pydantic models
    services/
      beam_nesting.py    # CP-SAT two-phase solver + greedy fallback
      task_manager.py    # ThreadPoolExecutor-based async job queue
```

## How to run

### Docker (recommended)

```bash
docker compose up --build
```

Service starts on port **8001**. Swagger docs at `http://localhost:8001/docs`.

### Local (without Docker)

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8001 --reload
```

When running locally, set `NESTING_OUTPUT_DIR` and `NESTING_RESULTS_DIR` to valid local paths (the defaults are `/app/outputs` and `/app/outputs/results`, which assume Docker).

## Environment variables

All prefixed with `NESTING_`:

| Variable | Default | Purpose |
|---|---|---|
| `NESTING_OUTPUT_DIR` | `/app/outputs` | Base output directory |
| `NESTING_RESULTS_DIR` | `/app/outputs/results` | Where result JSON files are persisted |
| `NESTING_MAX_CONCURRENT_JOBS` | `2` | Max simultaneous CP-SAT solves |

`workers_per_job` is auto-calculated as `cpu_count // MAX_CONCURRENT_JOBS`.

## API endpoints

All nesting endpoints are under `/api/v1/nesting/`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Service info |
| GET | `/health` | Health check (`{"status": "ok"}`) |
| POST | `/api/v1/nesting/run` | Submit a nesting job (returns 202 with `task_id`) |
| GET | `/api/v1/nesting/status/{task_id}` | Poll job status with live solver progress |
| GET | `/api/v1/nesting/result/{task_id}` | Full raw nesting result (JSON) |
| GET | `/api/v1/nesting/cutting-list/{task_id}` | Formatted cutting list (JSON) |
| GET | `/api/v1/nesting/cutting-list/{task_id}/csv` | Download cutting list as CSV |

### Request format (POST /run)

```json
{
  "job_label": "optional name",
  "items": [
    { "item_index": 0, "section": "UB254x102x25", "length": 5000,
      "ref_id": "B001", "parent": "Frame 1", "member_name": "Beam A" }
  ],
  "stock_per_section": [
    { "section": "UB254x102x25", "stock": [{ "length": 6000, "qty": 10 }] }
  ],
  "default_stock": [{ "length": 6000, "qty": 5 }],
  "kerf": 3,
  "time_limit": 300.0
}
```

- `items`: beams to cut. `length` must be integer mm (CP-SAT requirement).
- `stock_per_section`: available stock by section profile.
- `default_stock`: fallback if a section isn't in `stock_per_section`.
- `kerf`: blade thickness in mm (default 3).
- `time_limit`: max solver time per section in seconds (default 300).

### Async workflow

1. POST `/run` returns immediately with `{ "task_id": "...", "status": "pending" }`.
2. Poll `GET /status/{task_id}` for live progress (phase, items placed, elapsed time).
3. When status is `"completed"`, result is embedded in the status response.
4. Use `/result/{task_id}` or `/cutting-list/{task_id}` for formatted output.

## Solver algorithm (beam_nesting.py)

Two-phase CP-SAT approach per section:

**Phase 1 -- Maximise placement**: maximise the number of items assigned to bins. Identifies items that genuinely cannot fit in any available stock.

**Phase 2 -- Minimise waste**: fix the assigned count from Phase 1, then minimise total scrap across all used bins.

Key details:
- Stock is expanded into individual bins and sorted **shortest-first** so offcuts/shorter stock gets used before full-length bars.
- **Warm-start**: a greedy first-fit-decreasing pass provides initial hints to speed up convergence.
- **Symmetry breaking**: for identical stock lengths, the solver prefers lower-index bins.
- **Fallback**: if CP-SAT returns a corrupted feasible solution on timeout (item in multiple bins or bin overloaded), the service falls back to the greedy first-fit result.
- Phase statuses: `optimal`, `feasible`, `infeasible`, `greedy_fallback`, `no_stock`.
- Each section is solved independently.

## Task management (task_manager.py)

- `ThreadPoolExecutor` with configurable max workers.
- Tasks tracked in-memory as `TaskInfo` dataclasses (status, progress, result, error).
- Thread-safe via `threading.Lock`.
- Task IDs are 12-char hex tokens (`secrets.token_hex(6)`).
- Results are persisted to disk as `{RESULTS_DIR}/{task_id}.json` after completion, so they survive restarts.

## Result persistence

Completed results are saved to `{RESULTS_DIR}/{task_id}.json`. The `/result/` and `/cutting-list/` endpoints check in-memory cache first, then fall back to disk.

## Dependencies

| Package | Version | Purpose |
|---|---|---|
| fastapi | 0.109.0 | REST API framework |
| uvicorn[standard] | 0.27.0 | ASGI server |
| pydantic | 2.5.3 | Request/response validation |
| pydantic-settings | 2.1.0 | Environment-based config |
| ortools | >=9.7 | Google OR-Tools CP-SAT solver |
| structlog | 24.1.0 | Structured logging |

## Docker setup

- **Base image**: `python:3.11-slim`
- **Port**: 8001
- **Volumes** (in docker-compose):
  - `./app:/app/app` -- hot-reload for development
  - `./outputs:/app/outputs` -- persist results outside container
- **Restart policy**: `unless-stopped`
- Runs with `--reload` flag (remove for production)

## Notes for remote deployment

- Remove `--reload` from the Dockerfile CMD for production.
- CORS is currently wide open (`allow_origins=["*"]`). Lock this down to your frontend origin(s).
- There is no authentication on any endpoint. Add API key or token auth before exposing publicly.
- The `./outputs` volume mount in docker-compose keeps results on the host. On a server, point this to a persistent volume or networked storage if results need to survive container recreation.
- `MAX_CONCURRENT_JOBS` should be tuned to the server's CPU count. Each job gets `cpu_count // MAX_CONCURRENT_JOBS` solver threads.
- For large models, increase `time_limit` or accept feasible (non-optimal) solutions.
- No database is required; all state is in-memory + JSON files on disk.
