"""
Nesting router — all endpoints under /api/v1/nesting/
"""

from __future__ import annotations

import csv
import io
import json
import os
from typing import Any, Dict, List, Optional

import structlog
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from app.config import settings
from app.services import task_manager as tm_module
from app.services.beam_nesting import run_nesting

log = structlog.get_logger()
router = APIRouter(prefix="/api/v1/nesting", tags=["nesting"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class NestingItem(BaseModel):
    item_index: int
    ref_id: Optional[str] = None
    section: str
    length: int                  # mm, integer required by CP-SAT
    parent: Optional[str] = None
    member_name: Optional[str] = None


class StockEntry(BaseModel):
    length: int
    qty: int


class SectionStock(BaseModel):
    section: str
    stock: List[StockEntry]


class NestingRequest(BaseModel):
    job_label: Optional[str] = None
    items: List[NestingItem]
    stock_per_section: List[SectionStock] = []
    default_stock: Optional[List[StockEntry]] = None
    kerf: int = 3
    time_limit: float = 300.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_task_manager() -> tm_module.TaskManager:
    if tm_module.task_manager is None:
        raise RuntimeError("TaskManager not initialised")
    return tm_module.task_manager


def _result_path(task_id: str) -> str:
    return os.path.join(settings.RESULTS_DIR, f"{task_id}.json")


def _load_result(task_id: str) -> Optional[Dict]:
    """Try in-memory first, then disk."""
    mgr = _get_task_manager()
    task = mgr.get_task(task_id)
    if task and task.result is not None:
        return task.result
    path = _result_path(task_id)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return None


def _to_cutting_list(result: Dict) -> Dict:
    """Reformat the raw nesting result into a cutting-list friendly structure."""
    sections_out = []
    for designation, sec in result.get("sections", {}).items():
        bars = []
        for bar_no, bin_ in enumerate(sec.get("result_bins", []), start=1):
            cuts = []
            for cut_no, item in enumerate(bin_.get("items", []), start=1):
                cuts.append({
                    "cut_no": cut_no,
                    "ref_id": item.get("ref_id"),
                    "member": item.get("member_name"),
                    "parent": item.get("parent"),
                    "length_mm": item["length"],
                })
            bars.append({
                "bar_label": f"Bar {bar_no}",
                "stock_id": bin_["stock_id"],
                "stock_length_mm": bin_["stock_length_mm"],
                "used_length_mm": bin_["used_length_mm"],
                "waste_mm": bin_["waste_mm"],
                "cuts": cuts,
            })
        sections_out.append({
            "designation": designation,
            "items_placed": sec["summary"]["items_placed"],
            "items_unassigned": sec["summary"]["items_unassigned"],
            "phase1_status": sec["phase1_status"],
            "phase2_status": sec.get("phase2_status"),
            "summary": sec["summary"],
            "bars": bars,
            "unassigned": sec.get("unassigned", []),
        })

    return {
        "job_label": result.get("job_label"),
        "run_at": result.get("run_at"),
        "totals": result.get("totals", {}),
        "sections": sections_out,
    }


def _cutting_list_to_csv(cutting_list: Dict) -> str:
    output = io.StringIO()
    writer = csv.writer(output)

    for sec in cutting_list["sections"]:
        writer.writerow([])
        writer.writerow(["Section", sec["designation"]])
        writer.writerow([
            "Bar", "Stock ID", "Stock Length (mm)", "Used (mm)", "Waste (mm)",
            "Cut No", "Ref ID", "Member", "Parent", "Length (mm)",
        ])
        for bar in sec["bars"]:
            if not bar["cuts"]:
                writer.writerow([
                    bar["bar_label"], bar["stock_id"], bar["stock_length_mm"],
                    bar["used_length_mm"], bar["waste_mm"],
                    "", "", "", "", "",
                ])
            for cut in bar["cuts"]:
                writer.writerow([
                    bar["bar_label"], bar["stock_id"], bar["stock_length_mm"],
                    bar["used_length_mm"], bar["waste_mm"],
                    cut["cut_no"], cut.get("ref_id", ""), cut.get("member", ""),
                    cut.get("parent", ""), cut["length_mm"],
                ])
        if sec["unassigned"]:
            writer.writerow([])
            writer.writerow(["UNASSIGNED ITEMS"])
            writer.writerow(["item_index", "ref_id", "member_name", "parent", "length_mm"])
            for it in sec["unassigned"]:
                writer.writerow([
                    it.get("item_index", ""), it.get("ref_id", ""),
                    it.get("member_name", ""), it.get("parent", ""), it["length"],
                ])

    return output.getvalue()


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/run")
async def run_nesting_job(request: NestingRequest) -> Dict[str, Any]:
    """Submit a nesting job. Returns task_id immediately; poll /status/{task_id}."""
    if not request.items:
        raise HTTPException(status_code=422, detail="items list is empty")
    if not request.stock_per_section and not request.default_stock:
        raise HTTPException(status_code=422, detail="Provide stock_per_section or default_stock")

    mgr = _get_task_manager()
    sections_queued = list({it.section for it in request.items})

    # Serialise Pydantic models to plain dicts for the worker thread
    items_raw = [it.model_dump() for it in request.items]
    stock_per_section_raw = [s.model_dump() for s in request.stock_per_section]
    default_stock_raw = [s.model_dump() for s in request.default_stock] if request.default_stock else None

    from app.config import settings as cfg

    def _job(task_id: str) -> Dict:
        result = run_nesting(
            job_label=request.job_label,
            items=items_raw,
            stock_per_section=stock_per_section_raw,
            default_stock=default_stock_raw,
            kerf=request.kerf,
            time_limit=request.time_limit,
            num_search_workers=cfg.workers_per_job,
            update_progress_fn=lambda p: mgr.update_progress(task_id, p),
        )
        # Persist to disk
        os.makedirs(cfg.RESULTS_DIR, exist_ok=True)
        with open(_result_path(task_id), "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        return result

    # We need the task_id before submitting so the closure can reference it.
    # Use a two-step approach: pre-register then submit.
    import secrets
    import threading

    task_id = secrets.token_hex(6)
    with mgr._lock:
        mgr._tasks[task_id] = tm_module.TaskInfo(status="pending")

    def _run_and_update():
        with mgr._lock:
            mgr._tasks[task_id].status = "running"
        try:
            result = _job(task_id)
            with mgr._lock:
                mgr._tasks[task_id].status = "completed"
                mgr._tasks[task_id].result = result
        except Exception as exc:
            log.error("nesting_job_failed", task_id=task_id, error=str(exc))
            with mgr._lock:
                mgr._tasks[task_id].status = "failed"
                mgr._tasks[task_id].error = str(exc)

    mgr._executor.submit(_run_and_update)

    return {
        "task_id": task_id,
        "status": "pending",
        "sections_queued": sections_queued,
        "items_count": len(request.items),
    }


@router.get("/status/{task_id}")
async def get_nesting_status(task_id: str) -> Dict[str, Any]:
    """Poll task status. Includes live solver progress while running."""
    mgr = _get_task_manager()
    task = mgr.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"Task {task_id!r} not found")

    response: Dict[str, Any] = {
        "task_id": task_id,
        "status": task.status,
        "progress": task.progress,
    }
    if task.status == "failed":
        response["error"] = task.error
    if task.status == "completed" and task.result is not None:
        response["result"] = task.result
    return response


@router.get("/result/{task_id}")
async def get_nesting_result(task_id: str) -> Dict[str, Any]:
    """Return full nesting result (from memory or persisted disk file)."""
    result = _load_result(task_id)
    if result is None:
        mgr = _get_task_manager()
        task = mgr.get_task(task_id)
        if task and task.status in ("pending", "running"):
            raise HTTPException(status_code=202, detail=f"Task {task_id!r} still {task.status}")
        raise HTTPException(status_code=404, detail=f"No result found for task {task_id!r}")
    return result


@router.get("/cutting-list/{task_id}")
async def get_cutting_list(task_id: str) -> Dict[str, Any]:
    """Return nesting result formatted as a structured cutting list."""
    result = _load_result(task_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"No result found for task {task_id!r}")
    return _to_cutting_list(result)


@router.get("/cutting-list/{task_id}/csv")
async def download_cutting_list_csv(task_id: str) -> StreamingResponse:
    """Download cutting list as CSV."""
    result = _load_result(task_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"No result found for task {task_id!r}")
    cutting_list = _to_cutting_list(result)
    csv_content = _cutting_list_to_csv(cutting_list)
    label = (result.get("job_label") or task_id).replace(" ", "_")
    filename = f"cutting_list_{label}.csv"
    return StreamingResponse(
        iter([csv_content]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
