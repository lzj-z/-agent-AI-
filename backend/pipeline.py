"""
Pipeline state machine

Orchestrates the 5-stage product-incubation flow explicitly (instead of letting
an LLM agent decide tool order). This makes every transition observable and
gives operators clean pause / modify-input / rerun handles.

Flow:
    market_research  (A)
        → tech_feasibility_check (B)
        → biz_viability_check    (C)
        → build_prototype        (D)  [gated on B and C = pass]
        → ops_and_feedback       (E)

For each stage we record:
    status, input dict, output dict, error, started_at, ended_at,
    duration_ms, attempt count

Cross-cutting features:
    - Per-project background thread runs the pipeline.
    - A per-project Event() controls pause/resume — pause is checked at every
      stage boundary, so an in-flight LLM call still completes (we can't
      interrupt the model mid-stream).
    - Streaming: every state change is pushed to a per-project asyncio queue
      consumed by SSE clients.
    - Human-in-the-loop: `modify_stage_input(...)` overrides the stored input
      and re-enqueues that stage; downstream stages reset to pending.

Concurrency model: each project has one worker thread. Multiple projects can
run in parallel. Bridging thread→asyncio uses asyncio.run_coroutine_threadsafe.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from agent.role_A_agent import market_research
from agent.role_B_agent import tech_feasibility_check
from agent.role_C_agent import biz_viability_check
from agent.role_D_agent import build_prototype
from agent.role_E_agent import ops_and_feedback

from backend import store
from backend.store import STAGE_ORDER

# Tool wrappers expose .invoke(dict) — the LangChain @tool interface.
_TOOLS: dict[str, Any] = {
    "market_research": market_research,
    "tech_feasibility_check": tech_feasibility_check,
    "biz_viability_check": biz_viability_check,
    "build_prototype": build_prototype,
    "ops_and_feedback": ops_and_feedback,
}

# Per-project runtime handles.
_workers: dict[str, "Worker"] = {}
_workers_lock = threading.Lock()

# Per-project SSE subscribers. asyncio.Queue lives on the FastAPI event loop.
_subscribers: dict[str, list[asyncio.Queue]] = {}
_subscribers_lock = threading.Lock()

# Captured at server startup so worker threads can hand events back to asyncio.
_main_loop: asyncio.AbstractEventLoop | None = None


def set_main_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _main_loop
    _main_loop = loop


# ---------------------------------------------------------------------------
# Event broadcasting
# ---------------------------------------------------------------------------

def subscribe(project_id: str) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue()
    with _subscribers_lock:
        _subscribers.setdefault(project_id, []).append(q)
    return q


def unsubscribe(project_id: str, q: asyncio.Queue) -> None:
    with _subscribers_lock:
        if project_id in _subscribers and q in _subscribers[project_id]:
            _subscribers[project_id].remove(q)


def _broadcast(project_id: str, event: dict) -> None:
    """Called from worker thread — push to every asyncio.Queue subscriber."""
    if _main_loop is None:
        return
    with _subscribers_lock:
        queues = list(_subscribers.get(project_id, []))
    for q in queues:
        try:
            asyncio.run_coroutine_threadsafe(q.put(event), _main_loop)
        except RuntimeError:
            pass


def emit(project_id: str, event_type: str, payload: dict | None = None) -> dict:
    event = store.append_event(project_id, event_type, payload or {})
    _broadcast(project_id, event)
    return event


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------

class Worker:
    def __init__(self, project_id: str):
        self.project_id = project_id
        self.thread: threading.Thread | None = None
        # paused.set() means "may proceed". cleared = paused.
        self.proceed = threading.Event()
        self.proceed.set()
        # Stop flag — also gates new stages from starting.
        self.cancelled = threading.Event()
        # If non-None, restart pipeline from this stage on next iteration.
        self.restart_from: str | None = None
        self._lock = threading.Lock()

    # ----- control surface -------------------------------------------------

    def pause(self) -> None:
        self.proceed.clear()
        store.set_status(self.project_id, "paused")
        emit(self.project_id, "paused", {})

    def resume(self) -> None:
        self.proceed.set()
        store.set_status(self.project_id, "running")
        emit(self.project_id, "resumed", {})

    def cancel(self) -> None:
        self.cancelled.set()
        self.proceed.set()  # let worker exit its wait
        emit(self.project_id, "cancelled", {})

    def request_restart_from(self, stage: str) -> None:
        with self._lock:
            self.restart_from = stage

    # ----- main loop -------------------------------------------------------

    def _wait_if_paused(self) -> None:
        if not self.proceed.is_set():
            emit(self.project_id, "waiting", {"reason": "paused"})
            self.proceed.wait()

    def _stage_input(self, stage: str, project: dict) -> dict:
        """Compute the input payload for a stage, using upstream outputs."""
        idea = project["idea"]
        stages = project["stages"]

        def out(name: str) -> dict:
            return stages[name].get("output") or {}

        if stage == "market_research":
            return {"idea_raw": idea}
        if stage == "tech_feasibility_check":
            return {"idea_raw": idea, "market_report": out("market_research").get("report", "")}
        if stage == "biz_viability_check":
            return {"idea_raw": idea, "market_report": out("market_research").get("report", "")}
        if stage == "build_prototype":
            m = out("market_research").get("json_summary", {})
            b = out("tech_feasibility_check").get("json_summary", {})
            c = out("biz_viability_check").get("json_summary", {})
            return {
                "idea_summary": m.get("idea_summary", idea[:80]),
                "top_user_segment": m.get("top_user_segment", ""),
                "key_opportunity": m.get("key_opportunity", ""),
                "recommended_business_model": c.get("recommended_business_model", ""),
                "mvp_estimate_weeks": int(b.get("mvp_estimate_weeks", 0) or 0),
                "estimated_monthly_cost_cny": int(b.get("estimated_monthly_cost_cny", 0) or 0),
                "pipeline_gate_B": b.get("pipeline_gate", "fail"),
                "pipeline_gate_C": c.get("pipeline_gate", "fail"),
            }
        if stage == "ops_and_feedback":
            m = out("market_research").get("json_summary", {})
            c = out("biz_viability_check").get("json_summary", {})
            d_report = out("build_prototype").get("report", "")
            # Use first 800 chars of D's report as the prototype description.
            return {
                "idea_summary": m.get("idea_summary", idea[:80]),
                "top_user_segment": m.get("top_user_segment", ""),
                "recommended_business_model": c.get("recommended_business_model", ""),
                "prototype_description": d_report[:800],
            }
        raise ValueError(f"unknown stage: {stage}")

    def _run_stage(self, stage: str) -> dict:
        project = store.load(self.project_id)
        if project is None:
            raise RuntimeError(f"project {self.project_id} missing")

        # Honor manually-overridden input if present.
        existing_input = project["stages"][stage].get("input")
        manual_override = (
            existing_input
            and project["stages"][stage].get("status") == "pending"
            and project["stages"][stage].get("attempt", 0) > 0
        )
        stage_input = existing_input if manual_override else self._stage_input(stage, project)

        attempt = project["stages"][stage].get("attempt", 0) + 1
        started_ms = time.time()
        started_iso = store._now()

        store.set_stage(self.project_id, stage, {
            "status": "running",
            "input": stage_input,
            "output": None,
            "error": None,
            "started_at": started_iso,
            "ended_at": None,
            "duration_ms": None,
            "attempt": attempt,
        })
        emit(self.project_id, "stage_started", {"stage": stage, "input": stage_input, "attempt": attempt})

        try:
            tool = _TOOLS[stage]
            raw = tool.invoke(stage_input)
            output = json.loads(raw) if isinstance(raw, str) else raw

            duration_ms = int((time.time() - started_ms) * 1000)
            store.set_stage(self.project_id, stage, {
                "status": "succeeded",
                "output": output,
                "ended_at": store._now(),
                "duration_ms": duration_ms,
            })
            emit(self.project_id, "stage_succeeded", {
                "stage": stage,
                "duration_ms": duration_ms,
                "output_preview": _preview(output),
            })

            # Side effect: save HTML if D produced one.
            if stage == "build_prototype":
                html = (output or {}).get("html", "")
                if html and len(html) > 200:
                    html_dir = Path(__file__).parent / "data" / "html"
                    html_dir.mkdir(parents=True, exist_ok=True)
                    html_path = html_dir / f"{self.project_id}.html"
                    html_path.write_text(html, encoding="utf-8")
                    store.update(self.project_id, lambda p: p.update({"html_path": str(html_path.name)}))
                    emit(self.project_id, "prototype_saved", {"file": html_path.name})

            return output
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
            store.set_stage(self.project_id, stage, {
                "status": "failed",
                "error": err,
                "ended_at": store._now(),
                "duration_ms": int((time.time() - started_ms) * 1000),
            })
            emit(self.project_id, "stage_failed", {"stage": stage, "error": str(exc)})
            raise

    def _execute(self, start_from: str | None = None) -> None:
        try:
            store.set_status(self.project_id, "running")
            emit(self.project_id, "started", {"start_from": start_from or STAGE_ORDER[0]})

            order = STAGE_ORDER
            if start_from:
                order = STAGE_ORDER[STAGE_ORDER.index(start_from):]
                # Reset downstream stages of `start_from` to pending.
                self._reset_from(start_from)

            for stage in order:
                if self.cancelled.is_set():
                    return
                self._wait_if_paused()
                if self.cancelled.is_set():
                    return

                # Cooperative restart: if user requested restart while we were
                # paused, jump to that stage now.
                with self._lock:
                    requested = self.restart_from
                    self.restart_from = None
                if requested and requested != stage:
                    self._reset_from(requested)
                    order = STAGE_ORDER[STAGE_ORDER.index(requested):]
                    # restart this for-loop from the requested stage
                    return self._execute(start_from=requested)

                # Gate D on B and C results.
                if stage == "build_prototype":
                    project = store.load(self.project_id)
                    b = (project["stages"]["tech_feasibility_check"].get("output") or {}).get("json_summary", {})
                    c = (project["stages"]["biz_viability_check"].get("output") or {}).get("json_summary", {})
                    if b.get("pipeline_gate") != "pass" or c.get("pipeline_gate") != "pass":
                        emit(self.project_id, "gate_blocked", {
                            "stage": "build_prototype",
                            "B_gate": b.get("pipeline_gate"),
                            "C_gate": c.get("pipeline_gate"),
                        })
                        store.set_status(self.project_id, "awaiting_human")
                        self.pause()
                        # Wait for human to either resume (with overrides) or cancel.
                        self._wait_if_paused()
                        if self.cancelled.is_set():
                            return

                self._run_stage(stage)

            self._finalize()
        except Exception as exc:  # noqa: BLE001
            store.set_status(self.project_id, "failed")
            emit(self.project_id, "failed", {"error": str(exc)})

    def _finalize(self) -> None:
        project = store.load(self.project_id)
        final_lines = ["# 项目执行全程记录", "", f"创意：{project['idea']}", ""]
        for name in STAGE_ORDER:
            s = project["stages"][name]
            final_lines.append(f"## {name} — {s['status']} ({s.get('duration_ms', 0)} ms)")
            output = s.get("output") or {}
            if isinstance(output, dict) and "report" in output:
                final_lines.append(str(output["report"])[:2000])
            final_lines.append("")
        final_answer = "\n".join(final_lines)
        store.update(self.project_id, lambda p: p.update({"final_answer": final_answer}))
        store.set_status(self.project_id, "done")
        emit(self.project_id, "done", {})

    def _reset_from(self, stage: str) -> None:
        idx = STAGE_ORDER.index(stage)
        for s in STAGE_ORDER[idx:]:
            store.set_stage(self.project_id, s, {
                "status": "pending",
                "output": None,
                "error": None,
                "ended_at": None,
                "duration_ms": None,
            })

    def start(self, start_from: str | None = None) -> None:
        self.cancelled.clear()
        self.proceed.set()
        self.thread = threading.Thread(
            target=self._execute,
            args=(start_from,),
            name=f"pipeline-{self.project_id}",
            daemon=True,
        )
        self.thread.start()


def _preview(output: Any) -> str:
    if isinstance(output, dict):
        for key in ("report", "html"):
            v = output.get(key)
            if isinstance(v, str) and v:
                return v[:300]
    return (str(output) if output is not None else "")[:300]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_worker(project_id: str) -> Worker | None:
    with _workers_lock:
        return _workers.get(project_id)


def start_project(project_id: str) -> Worker:
    with _workers_lock:
        worker = _workers.get(project_id)
        if worker is None:
            worker = Worker(project_id)
            _workers[project_id] = worker
    worker.start()
    return worker


def restart_from_stage(project_id: str, stage: str) -> Worker:
    """Cancel any running thread and start a new one beginning at `stage`."""
    with _workers_lock:
        existing = _workers.get(project_id)
    if existing is not None and existing.thread is not None and existing.thread.is_alive():
        existing.cancel()
        existing.thread.join(timeout=2)
    worker = Worker(project_id)
    with _workers_lock:
        _workers[project_id] = worker
    worker.start(start_from=stage)
    return worker
