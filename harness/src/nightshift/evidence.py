"""Evidence compaction: turn hundreds of noisy log lines into a small, complete picture.

Problem: with a hard cap (say 50 lines), a burst of 48 identical timeouts
pushes the one real error out of the model's view.

Solution, applied *before* any cap:
  1. Group near-identical lines (same level + normalized message) into one
     entry with a count and first/last seen times.
  2. Classify each group into an error type (taxonomy).
  3. When capping, take the biggest group of *every* error type first, then
     fill the remaining slots by size. A rare error type is never dropped
     while a common one gets a second slot.

Input lines must already be redacted. This module never sees raw secrets
and doesn't try to remove them.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from nightshift.fingerprint import normalize_message

DEFAULT_MAX_GROUPS = 25
DEFAULT_MAX_MESSAGE_CHARS = 400
TRUNCATION_MARKER = " …[truncated]"

_LEVEL_RANK = {"fatal": 0, "critical": 0, "error": 1, "warn": 2, "warning": 2, "info": 3, "debug": 4}


def _any(*alternatives: str) -> re.Pattern[str]:
    """Case-insensitive regex matching any of the alternatives (each is itself a regex)."""
    return re.compile("|".join(alternatives), re.I)


# First match wins, so more specific types come first. Tuned for Next.js / Node / Supabase apps.
TAXONOMY: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("rls_permission", _any(r"row[- ]level security", r"permission denied for", r"\b42501\b", r"new row violates")),
    (
        "auth",
        _any(
            r"\b(401|403)\b",
            r"unauthori[sz]ed",
            r"forbidden",
            r"jwt (expired|malformed)",
            r"invalid (token|api key)",
            r"not authenticated",
        ),
    ),
    (
        "database",
        _any(
            r"\b(42P01|42703|23505|23503|PGRST\d+)\b",
            r"relation .* does not exist",
            r"duplicate key",
            r"violates foreign key",
            r"syntax error at or near",
        ),
    ),
    ("timeout", _any(r"timed? ?out", r"timeout", r"ETIMEDOUT", r"deadline exceeded", r"504")),
    (
        "connection",
        _any(
            r"ECONNREFUSED",
            r"ECONNRESET",
            r"ENOTFOUND",
            r"EAI_AGAIN",
            r"socket hang up",
            r"connection (refused|reset|terminated)",
            r"too many (connections|clients)",
            r"pool (exhausted|timeout)",
        ),
    ),
    ("rate_limit", _any(r"\b429\b", r"rate.?limit", r"too many requests")),
    (
        "config_env",
        _any(
            r"(missing|undefined|not set).{0,40}(env|environment variable|api key|secret)",
            r"process\.env\.\w+ (is )?undefined",
        ),
    ),
    (
        "module",
        _any(
            r"cannot find module",
            r"module not found",
            r"failed to resolve import",
            r"failed to load url",
            r"is not exported from",
            r"ERR_MODULE_NOT_FOUND",
        ),
    ),
    ("hydration", _any(r"hydration", r"did not match\. server", r"text content does not match")),
    (
        "null_reference",
        _any(
            r"cannot read propert(y|ies) of (undefined|null)",
            r"is not a function",
            r"is not iterable",
            r"undefined is not an object",
        ),
    ),
    ("reference", _any(r"ReferenceError", r"is not defined")),
    ("validation", _any(r"ZodError", r"validation (failed|error)", r"invalid input", r"\b400\b", r"bad request")),
    ("not_found", _any(r"\b404\b", r"not found", r"ENOENT")),
    ("server_error", _any(r"\b50[0-3]\b", r"internal server error")),
)
UNKNOWN = "unknown"


@dataclass(frozen=True)
class LogLine:
    message: str
    level: str = "error"
    timestamp: str | None = None  # ISO-8601; compared as strings, which is correct for ISO-8601 UTC
    source: str | None = None


@dataclass
class LogGroup:
    key: str
    level: str
    error_type: str
    sample: str
    count: int = 0
    first_seen: str | None = None
    last_seen: str | None = None
    sources: set[str] = field(default_factory=set)

    def add(self, line: LogLine) -> None:
        self.count += 1
        if line.timestamp:
            if self.first_seen is None or line.timestamp < self.first_seen:
                self.first_seen = line.timestamp
            if self.last_seen is None or line.timestamp > self.last_seen:
                self.last_seen = line.timestamp
        if line.source:
            self.sources.add(line.source)


@dataclass(frozen=True)
class CompactedLogs:
    groups: tuple[LogGroup, ...]
    total_lines: int
    total_groups: int
    taxonomy: dict[str, int]  # error type -> number of lines, across ALL groups, kept or dropped

    @property
    def dropped_groups(self) -> int:
        return self.total_groups - len(self.groups)

    def render(self) -> str:
        """Compact text for a prompt. Counts are exact; samples are representative."""
        lines = [
            f"{self.total_lines} log lines -> {self.total_groups} distinct messages"
            + (f" (showing {len(self.groups)})" if self.dropped_groups else ""),
            "By type: " + ", ".join(f"{t}={n}" for t, n in sorted(self.taxonomy.items(), key=lambda kv: -kv[1])),
        ]
        for g in self.groups:
            when = ""
            if g.first_seen:
                when = f" [{g.first_seen}" + (f" .. {g.last_seen}]" if g.last_seen != g.first_seen else "]")
            lines.append(f"[x{g.count}] {g.level.upper()} {g.error_type}{when}: {g.sample}")
        if self.dropped_groups:
            lines.append(f"... {self.dropped_groups} smaller groups not shown (all their types are counted above)")
        return "\n".join(lines)


def classify_error_type(message: str) -> str:
    for name, pattern in TAXONOMY:
        if pattern.search(message):
            return name
    return UNKNOWN


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max(0, max_chars - len(TRUNCATION_MARKER))] + TRUNCATION_MARKER


def _rank(g: LogGroup) -> tuple[int, int, str]:
    return (_LEVEL_RANK.get(g.level, 5), -g.count, g.key)


def compact_logs(
    lines: Iterable[LogLine],
    *,
    max_groups: int = DEFAULT_MAX_GROUPS,
    max_message_chars: int = DEFAULT_MAX_MESSAGE_CHARS,
) -> CompactedLogs:
    if max_groups < 1:
        raise ValueError("max_groups must be at least 1")

    groups: dict[str, LogGroup] = {}
    total = 0
    for line in lines:
        total += 1
        level = (line.level or "error").lower()
        # The error type is part of the key: normalization turns every number into <n>,
        # so without it "status 401" and "status 500" would merge into one group.
        error_type = classify_error_type(line.message)
        key = f"{level}|{error_type}|{normalize_message(line.message)}"
        group = groups.get(key)
        if group is None:
            group = LogGroup(
                key=key,
                level=level,
                error_type=error_type,
                sample=_truncate(line.message.strip(), max_message_chars),
            )
            groups[key] = group
        group.add(line)

    taxonomy: Counter[str] = Counter()
    for g in groups.values():
        taxonomy[g.error_type] += g.count

    ordered = sorted(groups.values(), key=_rank)

    # Pass 1: the top group of every error type, most severe types first.
    chosen: list[LogGroup] = []
    seen_types: set[str] = set()
    for g in ordered:
        if g.error_type not in seen_types:
            seen_types.add(g.error_type)
            chosen.append(g)
    chosen = chosen[:max_groups]

    # Pass 2: fill the remaining slots by severity and size.
    chosen_keys = {g.key for g in chosen}
    for g in ordered:
        if len(chosen) >= max_groups:
            break
        if g.key not in chosen_keys:
            chosen.append(g)
            chosen_keys.add(g.key)

    chosen.sort(key=_rank)
    return CompactedLogs(
        groups=tuple(chosen),
        total_lines=total,
        total_groups=len(groups),
        taxonomy=dict(taxonomy),
    )
