"""Provider-neutral sandbox interface.

Security contract every provider must honor:
  - One sandbox per repair job; never reused across jobs or customers.
  - The host environment is never inherited. Only `SandboxSpec.env` is passed,
    and it may not contain anything that looks like a credential.
  - Network starts as `NONE` or `REGISTRY_ONLY` and can only be *tightened*
    (`lock_network`), never loosened.
  - Hard lifetime limit (`timeout_s`) enforced by the provider itself, so a
    crashed harness can't leave a sandbox running forever.
  - All file paths are repo-relative and can't escape the workspace.
  - Command output is size-capped before it reaches the harness.
"""

from __future__ import annotations

import posixpath
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Self

DEFAULT_IMAGE = "node:22-slim"
DEFAULT_WORKDIR = "/workspace"
DEFAULT_MAX_OUTPUT_BYTES = 64 * 1024
DEFAULT_MAX_READ_BYTES = 256 * 1024
NPM_REGISTRY_HOSTS: tuple[str, ...] = ("registry.npmjs.org",)

# Minimal environment for Node tooling. Note: no PATH override, no host values.
BASE_ENV: dict[str, str] = {
    "CI": "1",
    "NODE_ENV": "test",
    "NEXT_TELEMETRY_DISABLED": "1",
    "npm_config_ignore_scripts": "true",  # dependency install scripts never run
    "npm_config_fund": "false",
    "npm_config_audit": "false",
}

_SENSITIVE_ENV = re.compile(r"(?i)(secret|token|password|passwd|api[_-]?key|private|credential|auth|session|cookie)")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class NetworkPolicy(StrEnum):
    NONE = "none"  # no network at all (investigate, fix, verify)
    REGISTRY_ONLY = "registry_only"  # package registry only (dependency install)


class SandboxError(Exception):
    """Sandbox could not be created, used or cleaned up."""


@dataclass(frozen=True)
class SandboxSpec:
    job_id: str
    image: str = DEFAULT_IMAGE
    cpu: float = 2.0
    memory_mb: int = 4096
    timeout_s: int = 20 * 60
    workdir: str = DEFAULT_WORKDIR
    network: NetworkPolicy = NetworkPolicy.NONE
    registry_hosts: tuple[str, ...] = NPM_REGISTRY_HOSTS
    env: dict[str, str] = field(default_factory=dict)
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,62}", self.job_id):
            raise SandboxError("job_id must be 1-63 chars of letters, digits, '_', '.', '-'")
        if not self.workdir.startswith("/"):
            raise SandboxError("workdir must be absolute")
        if not 30 <= self.timeout_s <= 2 * 60 * 60:
            raise SandboxError("timeout_s must be between 30 seconds and 2 hours")
        for name, value in self.env.items():
            if not _ENV_NAME.match(name):
                raise SandboxError(f"invalid env var name: {name!r}")
            if _SENSITIVE_ENV.search(name):
                raise SandboxError(f"env var {name!r} looks like a credential; credentials never enter the sandbox")
            if not isinstance(value, str):
                raise SandboxError(f"env var {name!r} must be a string")

    @property
    def full_env(self) -> dict[str, str]:
        return {**BASE_ENV, **self.env}


@dataclass(frozen=True)
class ExecResult:
    argv: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


def safe_repo_path(workdir: str, path: str) -> str:
    """Resolve a repo-relative path to an absolute path inside `workdir`, or raise."""
    if not path or "\x00" in path:
        raise SandboxError("empty or invalid path")
    p = path.replace("\\", "/")
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        raise SandboxError(f"absolute paths are not allowed: {path!r}")
    norm = posixpath.normpath(p)
    if norm == ".." or norm.startswith("../"):
        raise SandboxError(f"path escapes the workspace: {path!r}")
    return workdir if norm == "." else posixpath.join(workdir, norm)


def cap_output(data: bytes, limit: int) -> tuple[str, bool]:
    """Decode command output, keeping the head and tail when it's too long (errors are often at the end)."""
    if len(data) <= limit:
        return data.decode("utf-8", errors="replace"), False
    half = limit // 2
    head = data[:half].decode("utf-8", errors="replace")
    tail = data[-half:].decode("utf-8", errors="replace")
    return f"{head}\n…[{len(data) - limit} bytes omitted]…\n{tail}", True


class Sandbox(ABC):
    spec: SandboxSpec

    @property
    @abstractmethod
    def id(self) -> str: ...

    @property
    @abstractmethod
    def network(self) -> NetworkPolicy: ...

    @abstractmethod
    def exec(self, argv: list[str], *, timeout_s: int = 300, cwd: str = ".") -> ExecResult:
        """Run argv directly (no shell) inside the workspace. Never raises on non-zero exit."""

    @abstractmethod
    def read_file(self, path: str, *, max_bytes: int = DEFAULT_MAX_READ_BYTES) -> str: ...

    @abstractmethod
    def write_file(self, path: str, content: str) -> None: ...

    @abstractmethod
    def list_dir(self, path: str = ".") -> list[str]:
        """Entry names; directories end with '/'."""

    @abstractmethod
    def upload_tar(self, tar_bytes: bytes) -> None:
        """Extract an uncompressed tar archive into the workspace (how the repo arrives)."""

    @abstractmethod
    def lock_network(self) -> None:
        """Tighten the network to NONE. One-way: there is no unlock."""

    @abstractmethod
    def terminate(self) -> None:
        """Destroy the sandbox. Safe to call more than once."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.terminate()


@dataclass(frozen=True)
class SandboxInfo:
    id: str
    job_id: str
    age_s: float


class SandboxProvider(ABC):
    name: str

    @abstractmethod
    def create(self, spec: SandboxSpec) -> Sandbox: ...

    @abstractmethod
    def list_sandboxes(self) -> list[SandboxInfo]:
        """All live sandboxes created by this provider (for the orphan reaper)."""

    @abstractmethod
    def destroy(self, sandbox_id: str) -> None: ...

    def reap_orphans(self, *, older_than_s: float, active_job_ids: set[str]) -> list[str]:
        """Destroy sandboxes whose job is no longer active or that outlived their budget."""
        reaped = []
        for info in self.list_sandboxes():
            if info.job_id not in active_job_ids or info.age_s > older_than_s:
                self.destroy(info.id)
                reaped.append(info.id)
        return reaped
