"""
Project store — JSON-file persistence for pipeline state and execution history.

Each project lives at backend/data/<project_id>.json with the shape:

    {
      "id": "proj_xxx",
      "idea": "...",
      "status": "running" | "paused" | "done" | "failed" | "awaiting_human",
      "created_at": iso8601,
      "updated_at": iso8601,
      "stages": {
          "market_research":        {<stage record>},
          "tech_feasibility_check": {<stage record>},
          "biz_viability_check":    {<stage record>},
          "build_prototype":        {<stage record>},
          "ops_and_feedback":       {<stage record>}
      },
      "events": [<event record>, ...],
      "chats":  {<role>: [<chat msg>, ...]}
    }

Stage record:
    {
      "name": "market_research",
      "status": "pending" | "running" | "succeeded" | "failed" | "skipped",
      "input": {...},
      "output": {...},
      "error": "...",
      "started_at": iso8601 | None,
      "ended_at":   iso8601 | None,
      "duration_ms": int | None,
      "attempt": int
    }

Concurrency: a single process-wide RLock guards on-disk mutations.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

_DATA_DIR = Path(__file__).parent / "data"
_DATA_DIR.mkdir(parents=True, exist_ok=True)

STAGE_ORDER = [
    "market_research",
    "tech_feasibility_check",
    "biz_viability_check",
    "build_prototype",
    "ops_and_feedback",
]

_lock = threading.RLock()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _path(project_id: str) -> Path:
    return _DATA_DIR / f"{project_id}.json"


def _empty_stage(name: str) -> dict:
    return {
        "name": name,
        "status": "pending",
        "input": None,
        "output": None,
        "error": None,
        "started_at": None,
        "ended_at": None,
        "duration_ms": None,
        "attempt": 0,
    }


def create(project_id: str, idea: str) -> dict:
    with _lock:
        project = {
            "id": project_id,
            "idea": idea,
            "status": "pending",
            "created_at": _now(),
            "updated_at": _now(),
            "stages": {name: _empty_stage(name) for name in STAGE_ORDER},
            "events": [],
            "chats": {},
            "final_answer": "",
            "html_path": None,
        }
        _write(project)
        return project


def list_projects() -> list[dict]:
    with _lock:
        rows = []
        for p in sorted(_DATA_DIR.glob("proj_*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                rows.append({
                    "id": data["id"],
                    "idea": data["idea"],
                    "status": data["status"],
                    "created_at": data["created_at"],
                    "updated_at": data["updated_at"],
                })
            except (OSError, json.JSONDecodeError):
                continue
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return rows


def load(project_id: str) -> dict | None:
    with _lock:
        path = _path(project_id)
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))


def _write(project: dict) -> None:
    project["updated_at"] = _now()
    path = _path(project["id"])
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def update(project_id: str, mutate) -> dict:
    """Atomically load → mutate → save the project document."""
    with _lock:
        project = load(project_id)
        if project is None:
            raise KeyError(project_id)
        mutate(project)
        _write(project)
        return project


def append_event(project_id: str, event_type: str, payload: dict | None = None) -> dict:
    """Append a timeline event and return it."""
    event = {
        "ts": _now(),
        "type": event_type,
        "payload": payload or {},
    }

    def _mutate(p: dict) -> None:
        p["events"].append(event)

    update(project_id, _mutate)
    return event


def append_chat(project_id: str, role: str, sender: str, content: str) -> dict:
    msg = {"ts": _now(), "sender": sender, "content": content}

    def _mutate(p: dict) -> None:
        p["chats"].setdefault(role, []).append(msg)

    update(project_id, _mutate)
    return msg


def set_stage(project_id: str, stage: str, patch: dict[str, Any]) -> dict:
    def _mutate(p: dict) -> None:
        p["stages"][stage].update(patch)

    return update(project_id, _mutate)


def set_status(project_id: str, status: str) -> dict:
    def _mutate(p: dict) -> None:
        p["status"] = status

    return update(project_id, _mutate)
