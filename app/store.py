"""Service state in one JSON file: the LinkedIn token, slot results, post history.

The file lives on the host's persistent disk, so a redeploy keeps the login and
the record of which slots have already been posted.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

MAX_HISTORY = 200
MAX_SLOTS = 60


def _empty_state() -> dict:
    return {"token": None, "oauth_state": None, "slots": {}, "history": []}


class Store:
    def __init__(self, path: Path):
        self.path = path

    def read(self) -> dict:
        state = _empty_state()
        if self.path.exists():
            state.update(json.loads(self.path.read_text(encoding="utf-8")))
        return state

    def update(self, mutate: Callable[[dict], None]) -> dict:
        """Read the state, apply `mutate` to it, and write it back atomically."""
        state = self.read()
        mutate(state)
        state["history"] = state["history"][-MAX_HISTORY:]
        # Slot keys are "YYYY-MM-DD HH:MM", so sorting them is chronological.
        for key in sorted(state["slots"])[:-MAX_SLOTS]:
            del state["slots"][key]

        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        return state
