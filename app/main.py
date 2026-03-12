from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.services.task_manager import init_task_manager
from app.routers import nesting

log = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    import os
    os.makedirs(settings.RESULTS_DIR, exist_ok=True)
    init_task_manager(max_concurrent_jobs=settings.MAX_CONCURRENT_JOBS)
    log.info(
        "nesting_service_started",
        max_concurrent_jobs=settings.MAX_CONCURRENT_JOBS,
        workers_per_job=settings.workers_per_job,
    )
    yield
    from app.services import task_manager as tm_module
    if tm_module.task_manager:
        tm_module.task_manager.shutdown()


app = FastAPI(
    title=settings.API_TITLE,
    version=settings.API_VERSION,
    description=settings.API_DESCRIPTION,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(nesting.router)


@app.get("/")
async def root():
    return {
        "service": settings.API_TITLE,
        "version": settings.API_VERSION,
        "docs": "/docs",
    }


@app.get("/health")
async def health():
    return {"status": "ok"}
