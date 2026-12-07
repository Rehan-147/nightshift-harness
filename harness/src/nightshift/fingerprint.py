"""Stable error fingerprints for grouping duplicate errors into one incident.

The same bug must produce the same fingerprint across users, deploys and
builds, so we strip everything that varies: line/column numbers, build
hashes in bundle names, query strings, absolute paths, numbers, IDs and
quoted values. Only the top in-app frames count; library frames vary with
dependency versions and rarely identify the bug.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

MAX_FRAMES = 5

_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_HEX = re.compile(r"\b0x[0-9a-f]+\b|\b[0-9a-f]{12,}\b", re.I)
# Numbers, including ones glued to units ("3000ms", "5s", "2MB"), but not digits inside
# identifiers ("k0", "v2", "user_42"), which often name the thing that broke.
_NUM = re.compile(r"(?<![A-Za-z_])\d+(?:\.\d+)?")
_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'|`[^`]*`")
_WS = re.compile(r"\s+")

_LINE_COL = re.compile(r":\d+(?::\d+)?\)?$")
_QUERY = re.compile(r"\?[^\s):]*")
_BUILD_HASH = re.compile(r"([.\-_])[0-9a-f]{6,}(?=\.(?:m?js|cjs|ts|tsx|jsx|css)\b)", re.I)
_URL_ORIGIN = re.compile(r"^[a-z]+://[^/]+", re.I)
_LIBRARY_MARKERS = ("node_modules/", "node:internal", "webpack/runtime", "<anonymous>", "native")


@dataclass(frozen=True)
class Fingerprint:
    value: str
    error_type: str
    normalized_message: str
    frames: tuple[str, ...]


def normalize_message(message: str) -> str:
    m = _UUID.sub("<id>", message)
    m = _QUOTED.sub("<str>", m)
    m = _HEX.sub("<hex>", m)
    m = _NUM.sub("<n>", m)
    return _WS.sub(" ", m).strip()[:300]


def _normalize_location(location: str) -> str:
    loc = location.strip().replace("\\", "/")
    loc = _URL_ORIGIN.sub("", loc)
    loc = _QUERY.sub("", loc)
    loc = _LINE_COL.sub("", loc)
    loc = _BUILD_HASH.sub(r"\1<h>", loc)
    # Keep the path from the project root onward; drop machine-specific prefixes.
    for root in ("/src/", "/app/", "/pages/", "/lib/", "/components/", "/_next/"):
        idx = loc.find(root)
        if idx != -1:
            loc = loc[idx + 1 :]
            break
    return loc


_FRAME = re.compile(r"^\s*at\s+(?:(?P<fn>[^\s(]+)\s+\()?(?P<loc>[^)]+)\)?\s*$")


def parse_in_app_frames(stack: str, limit: int = MAX_FRAMES) -> tuple[str, ...]:
    """Extract normalized `function@file` frames from a V8-style stack trace."""
    frames: list[str] = []
    for line in stack.splitlines():
        match = _FRAME.match(line)
        if not match:
            continue
        loc = match.group("loc")
        if any(marker in loc for marker in _LIBRARY_MARKERS):
            continue
        fn = match.group("fn") or "<anon>"
        frames.append(f"{fn}@{_normalize_location(loc)}")
        if len(frames) >= limit:
            break
    return tuple(frames)


def compute_fingerprint(error_type: str, message: str, stack: str | None) -> Fingerprint:
    """Fingerprint = error type + in-app frames; the message is used only when there are no frames."""
    etype = (error_type or "Error").strip()[:100]
    frames = parse_in_app_frames(stack or "")
    norm_msg = normalize_message(message or "")
    basis = "|".join([etype, *frames]) if frames else f"{etype}|{norm_msg}"
    digest = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]
    return Fingerprint(value=digest, error_type=etype, normalized_message=norm_msg, frames=frames)
