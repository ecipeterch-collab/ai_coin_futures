"""File bridge between the futures runner and the stock web dashboard.

Same-machine IPC: both run on the Oracle VM, each in its own repo.

  data/futures_status.json  runner -> web   (rewritten every cycle)
  data/futures_pause.json   web    -> runner (persistent pause flag)
  data/futures_cmd.json     web    -> runner (one-shot command, consumed)

All helpers tolerate missing files. Corrupt JSON is treated as absent
(commands: the corrupt file is deleted so it cannot poison the loop).
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path


STATUS_FILENAME = "futures_status.json"
PAUSE_FILENAME = "futures_pause.json"
CMD_FILENAME = "futures_cmd.json"

VALID_CMD_ACTIONS = ("flatten",)


def _read_json(path: Path):
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_pause(data_dir: str | Path) -> bool:
    data = _read_json(Path(data_dir) / PAUSE_FILENAME)
    return bool(data and data.get("paused"))


def write_pause(data_dir: str | Path, paused: bool) -> None:
    _write_json(
        Path(data_dir) / PAUSE_FILENAME,
        {"paused": bool(paused), "ts": datetime.now().isoformat(timespec="seconds")},
    )


def read_status(data_dir: str | Path) -> dict | None:
    return _read_json(Path(data_dir) / STATUS_FILENAME)


def write_status(data_dir: str | Path, payload: dict) -> None:
    _write_json(Path(data_dir) / STATUS_FILENAME, payload)


def write_command(data_dir: str | Path, action: str) -> None:
    if action not in VALID_CMD_ACTIONS:
        raise ValueError(f"unknown command: {action}")
    _write_json(
        Path(data_dir) / CMD_FILENAME,
        {"action": action, "ts": datetime.now().isoformat(timespec="seconds")},
    )


def take_command(data_dir: str | Path) -> dict | None:
    """Read and consume the pending one-shot command (if any)."""
    path = Path(data_dir) / CMD_FILENAME
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        path.unlink()
    except OSError:
        pass
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("action") not in VALID_CMD_ACTIONS:
        return None
    return data
