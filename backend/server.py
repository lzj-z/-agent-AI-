"""
FastAPI server — Pipeline orchestration, observation, and human-in-the-loop control.

Endpoints
---------
GET  /                              → Web UI (static index.html)
GET  /api/projects                  → list all projects
POST /api/projects                  → create + start a new project
GET  /api/projects/{id}             → full project state
GET  /api/projects/{id}/stream      → Server-Sent Events stream
POST /api/projects/{id}/pause       → pause pipeline
POST /api/projects/{id}/resume      → resume pipeline
POST /api/projects/{id}/cancel      → cancel pipeline
POST /api/projects/{id}/stages/{name}/input    → override a stage's input
POST /api/projects/{id}/stages/{name}/rerun    → restart from this stage
GET  /api/projects/{id}/html        → fetch the generated prototype HTML
POST /api/projects/{id}/chat        → send a free-form chat message to a role
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Ensure project root is on sys.path so `agent.*` and `backend.*` resolve when
# this file is run via `uvicorn backend.server:app` from the repo root.
_PROJECT_ROOT = Path(__file__).parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from backend import pipeline, store
from backend.store import STAGE_ORDER

# Role chat support — uses create_agent for each role with its own prompt.
from langchain.agents import create_agent
from langchain_core.messages import AIMessage
from model.init_llm import deepseekllm

app = FastAPI(title="AI Worker Console")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class CreateProjectReq(BaseModel):
    idea: str


class StageInputReq(BaseModel):
    input: dict


class ChatReq(BaseModel):
    role: str  # market_research / tech_feasibility_check / ... / boss
    message: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_project_id(idea_raw: str) -> str:
    keyword = re.sub(r"[^\w一-鿿]", "", idea_raw)[:10]
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    return f"proj_{keyword}_{ts}"


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

@app.on_event("startup")
async def _startup() -> None:
    pipeline.set_main_loop(asyncio.get_running_loop())


# ---------------------------------------------------------------------------
# REST endpoints
# ---------------------------------------------------------------------------

@app.get("/api/projects")
def list_projects():
    return store.list_projects()


@app.post("/api/projects")
def create_project(req: CreateProjectReq):
    idea = req.idea.strip()
    if not idea:
        raise HTTPException(400, "idea is required")
    project_id = _make_project_id(idea)
    project = store.create(project_id, idea)
    pipeline.emit(project_id, "project_created", {"idea": idea})
    pipeline.start_project(project_id)
    return project


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    project = store.load(pid)
    if project is None:
        raise HTTPException(404, "project not found")
    return project


@app.post("/api/projects/{pid}/pause")
def pause_project(pid: str):
    worker = pipeline.get_worker(pid)
    if worker is None:
        raise HTTPException(404, "no active worker for project")
    worker.pause()
    return {"ok": True}


@app.post("/api/projects/{pid}/resume")
def resume_project(pid: str):
    worker = pipeline.get_worker(pid)
    if worker is None:
        raise HTTPException(404, "no active worker for project")
    worker.resume()
    return {"ok": True}


@app.post("/api/projects/{pid}/cancel")
def cancel_project(pid: str):
    worker = pipeline.get_worker(pid)
    if worker is None:
        raise HTTPException(404, "no active worker for project")
    worker.cancel()
    return {"ok": True}


@app.post("/api/projects/{pid}/stages/{stage}/input")
def override_stage_input(pid: str, stage: str, req: StageInputReq):
    if stage not in STAGE_ORDER:
        raise HTTPException(400, f"unknown stage {stage}")
    if store.load(pid) is None:
        raise HTTPException(404, "project not found")
    store.set_stage(pid, stage, {
        "input": req.input,
        "status": "pending",
        "output": None,
        "error": None,
        "started_at": None,
        "ended_at": None,
        "duration_ms": None,
        "attempt": 1,  # mark as human-overridden
    })
    pipeline.emit(pid, "input_overridden", {"stage": stage, "input": req.input})
    return {"ok": True}


@app.post("/api/projects/{pid}/stages/{stage}/rerun")
def rerun_stage(pid: str, stage: str):
    if stage not in STAGE_ORDER:
        raise HTTPException(400, f"unknown stage {stage}")
    if store.load(pid) is None:
        raise HTTPException(404, "project not found")
    pipeline.emit(pid, "rerun_requested", {"stage": stage})
    pipeline.restart_from_stage(pid, stage)
    return {"ok": True}


@app.get("/api/projects/{pid}/html")
def get_html(pid: str):
    project = store.load(pid)
    if project is None:
        raise HTTPException(404, "project not found")
    name = project.get("html_path")
    if not name:
        raise HTTPException(404, "no prototype html yet")
    path = Path(__file__).parent / "data" / "html" / name
    if not path.exists():
        raise HTTPException(404, "html file missing on disk")
    return FileResponse(path, media_type="text/html")


# ---------------------------------------------------------------------------
# Chat endpoint — converse with any role using its own prompt
# ---------------------------------------------------------------------------

_PROMPT_DIR = _PROJECT_ROOT / "prompt"
_ROLE_PROMPT_FILES = {
    "market_research": "role_A.md",
    "tech_feasibility_check": "role_B.md",
    "biz_viability_check": "role_C.md",
    "build_prototype": "role_D.md",
    "ops_and_feedback": "role_E.md",
    "boss": "Boss_agent.md",
}
_chat_agents: dict[str, object] = {}


def _agent_for(role: str):
    if role not in _ROLE_PROMPT_FILES:
        raise HTTPException(400, f"unknown role {role}")
    if role not in _chat_agents:
        system_prompt = (_PROMPT_DIR / _ROLE_PROMPT_FILES[role]).read_text(encoding="utf-8")
        _chat_agents[role] = create_agent(
            model=deepseekllm,
            tools=[],
            system_prompt=system_prompt,
        )
    return _chat_agents[role]


def _last_ai_text(result: dict) -> str:
    for msg in reversed(result.get("messages", [])):
        if isinstance(msg, AIMessage):
            content = msg.content
            return content if isinstance(content, str) else str(content)
    return ""


@app.post("/api/projects/{pid}/chat")
async def chat(pid: str, req: ChatReq):
    if store.load(pid) is None:
        raise HTTPException(404, "project not found")
    agent = _agent_for(req.role)

    # Build messages from saved chats with this role + the new user message.
    project = store.load(pid)
    prior = project.get("chats", {}).get(req.role, [])
    messages: list[tuple[str, str]] = []
    for m in prior[-20:]:  # keep last 20 turns
        sender = "human" if m["sender"] == "user" else "ai"
        messages.append((sender, m["content"]))
    messages.append(("human", req.message))

    store.append_chat(pid, req.role, "user", req.message)
    pipeline.emit(pid, "chat_user", {"role": req.role, "content": req.message})

    try:
        result = await asyncio.to_thread(agent.invoke, {"messages": messages})
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"chat failed: {exc}")

    reply = _last_ai_text(result)
    store.append_chat(pid, req.role, "assistant", reply)
    pipeline.emit(pid, "chat_assistant", {"role": req.role, "content": reply})
    return {"reply": reply}


# ---------------------------------------------------------------------------
# SSE stream
# ---------------------------------------------------------------------------

@app.get("/api/projects/{pid}/stream")
async def stream(pid: str):
    if store.load(pid) is None:
        raise HTTPException(404, "project not found")

    q = pipeline.subscribe(pid)

    async def event_source():
        # Replay current state once at connection.
        snapshot = store.load(pid)
        yield f"event: snapshot\ndata: {json.dumps(snapshot, ensure_ascii=False)}\n\n"
        try:
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=20)
                    yield f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    # keep-alive comment
                    yield ": ping\n\n"
        finally:
            pipeline.unsubscribe(pid, q)

    return StreamingResponse(event_source(), media_type="text/event-stream")


# ---------------------------------------------------------------------------
# Static UI
# ---------------------------------------------------------------------------

_STATIC_DIR = Path(__file__).parent / "static"
if _STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
def root() -> HTMLResponse:
    index = _STATIC_DIR / "index.html"
    if index.exists():
        return HTMLResponse(index.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>AI Worker</h1><p>UI not built yet.</p>")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.server:app", host="127.0.0.1", port=8000, reload=False)
