"""Run journal: a step-by-step, replayable record of one repair.

Records stage boundaries with timing, every model call (model, tokens, cost),
every tool call (name, arguments, error flag, output size) and every state
change. Tool outputs themselves are not stored, only their size: the journal is
safe to keep longer than the sandbox, and it never holds customer code.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from nightshift.redaction import Redactor


@dataclass
class Journal:
    job_id: str
    clock: Callable[[], float] = time.time
    events: list[dict[str, Any]] = field(default_factory=list)
    phase_seconds: dict[str, float] = field(default_factory=dict)
    _redactor: Redactor = field(default_factory=Redactor)

    def record(self, kind: str, **data: Any) -> None:
        self.events.append({"t": round(self.clock(), 3), "kind": kind, **self._redactor.value(data)})

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        start = time.monotonic()
        self.record("phase_start", phase=name)
        try:
            yield
        finally:
            elapsed = time.monotonic() - start
            self.phase_seconds[name] = self.phase_seconds.get(name, 0.0) + elapsed
            self.record("phase_end", phase=name, seconds=round(elapsed, 2))

    def kinds(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["kind"] == kind]

    def to_jsonl(self) -> str:
        return "\n".join(json.dumps(e, sort_keys=True, default=str) for e in self.events)
