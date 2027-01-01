"""JSONL trade journal (append-only, corrupt lines are skipped)."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path


class Journal:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, event: str, **fields) -> None:
        payload = {"ts": datetime.now().isoformat(timespec="seconds"), "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def read_all(self) -> list[dict]:
        if not self.path.exists():
            return []
        out: list[dict] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(raw, dict):
                out.append(raw)
        return out

    def realized_today(self, day: date | None = None, *, include_dry_run: bool = False) -> float:
        """Sum of close-event PnL for `day` (dry-run closes need opt-in)."""
        day = day or date.today()
        total = 0.0
        for e in self.read_all():
            if e.get("event") != "close":
                continue
            if e.get("dry_run") and not include_dry_run:
                continue
            try:
                if datetime.fromisoformat(str(e.get("ts"))).date() != day:
                    continue
            except ValueError:
                continue
            try:
                total += float(e.get("pnl_usdt") or 0.0)
            except (TypeError, ValueError):
                continue
        return total

    def realized_today_net(self, day: date | None = None, *, include_dry_run: bool = False) -> float:
        """Same-day sum of net PnL (fees/slippage deducted).

        Lines written before net accounting fall back to gross pnl_usdt.
        """
        day = day or date.today()
        total = 0.0
        for e in self.read_all():
            if e.get("event") != "close":
                continue
            if e.get("dry_run") and not include_dry_run:
                continue
            try:
                if datetime.fromisoformat(str(e.get("ts"))).date() != day:
                    continue
            except ValueError:
                continue
            raw = e.get("net_pnl_usdt")
            if raw is None:
                raw = e.get("pnl_usdt")
            try:
                total += float(raw or 0.0)
            except (TypeError, ValueError):
                continue
        return total
