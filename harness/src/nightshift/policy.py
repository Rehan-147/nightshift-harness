"""Safety policy engine.

The model proposes; this module decides. Every tool call, file write and
command passes through here before it touches the sandbox. Nothing the model
says can change these rules: they are code, not prompt.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass, field
from enum import StrEnum
from fnmatch import fnmatch


class Stage(StrEnum):
    GATEKEEPER = "gatekeeper"
    CASE_FILE = "case_file"
    INVESTIGATE = "investigate"
    REPRODUCE = "reproduce"
    FIX = "fix"
    VERIFY = "verify"
    JUDGE = "judge"


class PolicyViolation(Exception):
    """Raised when a proposed action breaks policy. The harness returns it to the model as a tool error."""


# Paths that no stage may ever write, whatever the model argues.
FORBIDDEN_WRITE_GLOBS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*/.env",
    "*/.env.*",
    ".git/*",
    ".github/*",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lockb",
    "bun.lock",
    "*.pem",
    "*.key",
    "*.p12",
    "*.crt",
    "supabase/migrations/*",
    "migrations/*",
    "prisma/migrations/*",  # no automatic DB changes in v1
    "vercel.json",
    "netlify.toml",
    ".vercel/*",
    ".netlify/*",
    "node_modules/*",
    "*/node_modules/*",
)

TEST_FILE_GLOBS: tuple[str, ...] = (
    "*.test.*",
    "*.spec.*",
    "__tests__/*",
    "*/__tests__/*",
    "tests/*",
    "*/tests/*",
    "e2e/*",
)

# The only directory the Reproduce stage may create files in.
REPRO_TEST_DIR = "__nightshift__"

_SHELL_META = re.compile(r"[;&|`$<>\n\r\\]")

# Allowed command prefixes (argv[0..n]); arguments after the prefix are free text but
# still screened for shell metacharacters.
_TEST_RUNNERS: tuple[tuple[str, ...], ...] = (
    ("pnpm", "test"),
    ("npm", "test"),
    ("yarn", "test"),
    ("pnpm", "vitest"),
    ("npx", "vitest"),
    ("pnpm", "exec", "vitest"),
    ("pnpm", "jest"),
    ("npx", "jest"),
    ("pnpm", "exec", "jest"),
)
_CHECKS: tuple[tuple[str, ...], ...] = (
    ("pnpm", "tsc"),
    ("npx", "tsc"),
    ("pnpm", "exec", "tsc"),
    ("yarn", "tsc"),
    ("pnpm", "lint"),
    ("npm", "run", "lint"),
    ("yarn", "lint"),
    ("pnpm", "exec", "eslint"),
    ("npx", "eslint"),
    ("pnpm", "build"),
    ("npm", "run", "build"),
    ("yarn", "build"),
    ("pnpm", "exec", "next", "build"),
)
_READ_ONLY: tuple[tuple[str, ...], ...] = (("git", "log"), ("git", "show"), ("git", "diff"), ("git", "status"))


@dataclass(frozen=True)
class StagePolicy:
    tools: frozenset[str]
    commands: tuple[tuple[str, ...], ...] = ()
    can_write: bool = False
    write_only_under: str | None = None  # if set, writes must be inside this directory
    may_edit_tests: bool = False
    max_files_changed: int = 0


_READ_TOOLS = frozenset({"read_file", "list_dir", "search_code", "repo_map"})

POLICIES: dict[Stage, StagePolicy] = {
    Stage.GATEKEEPER: StagePolicy(tools=frozenset()),
    Stage.CASE_FILE: StagePolicy(tools=_READ_TOOLS),
    Stage.INVESTIGATE: StagePolicy(tools=_READ_TOOLS | {"run_command", "record_finding"}, commands=_READ_ONLY),
    Stage.REPRODUCE: StagePolicy(
        tools=_READ_TOOLS | {"write_file", "run_command"},
        commands=_TEST_RUNNERS,
        can_write=True,
        write_only_under=REPRO_TEST_DIR,
        may_edit_tests=True,
        max_files_changed=2,
    ),
    Stage.FIX: StagePolicy(
        tools=_READ_TOOLS | {"write_file", "run_command"},
        commands=_TEST_RUNNERS + _CHECKS,
        can_write=True,
        may_edit_tests=False,
        max_files_changed=5,
    ),
    Stage.VERIFY: StagePolicy(tools=frozenset({"run_command"}), commands=_TEST_RUNNERS + _CHECKS),
    Stage.JUDGE: StagePolicy(tools=_READ_TOOLS | {"record_verdict"}),
}


def check_tool(stage: Stage, tool: str) -> None:
    if tool not in POLICIES[stage].tools:
        raise PolicyViolation(f"tool '{tool}' is not allowed in stage '{stage}'")


def normalize_repo_path(path: str) -> str:
    """Return a clean repo-relative POSIX path, rejecting anything that escapes the repo."""
    if not path or "\x00" in path:
        raise PolicyViolation("empty or invalid path")
    p = path.replace("\\", "/")
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        raise PolicyViolation(f"absolute paths are not allowed: {path!r}")
    norm = posixpath.normpath(p)
    if norm == ".." or norm.startswith("../") or norm == ".":
        raise PolicyViolation(f"path escapes the repository: {path!r}")
    return norm


def _matches(path: str, globs: tuple[str, ...]) -> bool:
    name = posixpath.basename(path)
    return any(fnmatch(path, g) or fnmatch(name, g) for g in globs)


def is_test_file(path: str) -> bool:
    return _matches(path, TEST_FILE_GLOBS)


# Files that may hold real credentials. Reading them gains the model nothing for a
# repair and risks leaking secrets that redaction patterns don't recognize.
FORBIDDEN_READ_GLOBS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*/.env",
    "*/.env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "*.keystore",
    ".npmrc",
    "*/.npmrc",
    ".git/config",
)
_READ_ALLOWED_EXAMPLES = (".env.example", ".env.sample", ".env.template")


def check_read(path: str) -> str:
    """Validate a proposed file read or directory listing; returns the normalized path."""
    norm = "." if path in ("", ".", "./") else normalize_repo_path(path)
    if posixpath.basename(norm) in _READ_ALLOWED_EXAMPLES:
        return norm
    if _matches(norm, FORBIDDEN_READ_GLOBS):
        raise PolicyViolation(f"reading '{norm}' is not allowed (may contain credentials)")
    return norm


def check_write(stage: Stage, path: str) -> str:
    """Validate a proposed file write; returns the normalized path."""
    policy = POLICIES[stage]
    if not policy.can_write:
        raise PolicyViolation(f"stage '{stage}' may not write files")
    norm = normalize_repo_path(path)
    if _matches(norm, FORBIDDEN_WRITE_GLOBS):
        raise PolicyViolation(f"writing '{norm}' is forbidden")
    if policy.write_only_under and not norm.startswith(policy.write_only_under + "/"):
        raise PolicyViolation(f"stage '{stage}' may only write under '{policy.write_only_under}/'")
    if not policy.may_edit_tests and (is_test_file(norm) or norm.startswith(REPRO_TEST_DIR + "/")):
        raise PolicyViolation(f"stage '{stage}' may not modify tests ('{norm}')")
    return norm


def check_command(stage: Stage, command: str) -> list[str]:
    """Validate a proposed command; returns argv to execute without a shell."""
    if _SHELL_META.search(command):
        raise PolicyViolation("shell operators, redirects and substitutions are not allowed")
    try:
        argv = shlex.split(command, posix=True)
    except ValueError as exc:
        raise PolicyViolation(f"unparseable command: {exc}") from exc
    if not argv:
        raise PolicyViolation("empty command")
    allowed = POLICIES[stage].commands
    if not any(tuple(argv[: len(prefix)]) == prefix for prefix in allowed):
        raise PolicyViolation(f"command not allowed in stage '{stage}': {argv[0]} {' '.join(argv[1:3])}".strip())
    return argv


@dataclass
class ChangeSet:
    """Tracks files changed by a stage so per-stage limits hold across many write calls."""

    stage: Stage
    files: set[str] = field(default_factory=set)

    def record_write(self, path: str) -> str:
        norm = check_write(self.stage, path)
        limit = POLICIES[self.stage].max_files_changed
        if norm not in self.files and len(self.files) >= limit:
            raise PolicyViolation(f"stage '{self.stage}' may change at most {limit} files")
        self.files.add(norm)
        return norm
