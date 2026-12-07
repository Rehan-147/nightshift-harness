"""The agent's tool surface: the only way a model touches a sandbox.

Every call goes through, in order:
  1. Policy: is this tool allowed in this stage? Is this path/command allowed?
  2. Budget: charge the tool call (raises BudgetExceeded, which stops the job).
  3. Sandbox: perform the action.
  4. Output hygiene: redact secrets found in repo files or command output,
     then cap the size before it goes back into the model's context.

Policy and sandbox errors are returned to the model as tool errors so it can
correct course. Budget exhaustion is not: it propagates and ends the stage.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nightshift.budget import BudgetGovernor
from nightshift.policy import ChangeSet, PolicyViolation, Stage, check_command, check_read, check_tool
from nightshift.redaction import Redactor
from nightshift.sandbox.base import Sandbox, SandboxError

DEFAULT_MAX_TOOL_OUTPUT_CHARS = 12_000
MAX_SEARCH_MATCHES = 200


@dataclass(frozen=True)
class ToolResult:
    content: str
    is_error: bool = False


def _cap(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n…[{len(text) - limit} chars omitted]…\n{text[-half:]}"


@dataclass
class SandboxTools:
    sandbox: Sandbox
    stage: Stage
    budget: BudgetGovernor
    redactor: Redactor
    max_output_chars: int = DEFAULT_MAX_TOOL_OUTPUT_CHARS
    changes: ChangeSet = field(init=False)

    def __post_init__(self) -> None:
        self.changes = ChangeSet(self.stage)
        self._handlers: dict[str, Callable[..., str]] = {
            "read_file": self._read_file,
            "list_dir": self._list_dir,
            "search_code": self._search_code,
            "write_file": self._write_file,
            "run_command": self._run_command,
        }

    def call(self, tool: str, args: dict[str, Any]) -> ToolResult:
        try:
            check_tool(self.stage, tool)
            handler = self._handlers.get(tool)
            if handler is None:
                return ToolResult(f"tool '{tool}' is not available yet", is_error=True)
            self.budget.charge_tool()
            out = handler(**args)
            return ToolResult(_cap(self.redactor.text(out), self.max_output_chars))
        except PolicyViolation as exc:
            return ToolResult(f"Blocked by policy: {exc}", is_error=True)
        except SandboxError as exc:
            return ToolResult(f"Sandbox error: {exc}", is_error=True)
        except TypeError as exc:
            # Wrong or missing arguments from the model.
            return ToolResult(f"Invalid arguments for '{tool}': {exc}", is_error=True)

    # ---- handlers -----------------------------------------------------------

    def _read_file(self, path: str) -> str:
        return self.sandbox.read_file(check_read(path))

    def _list_dir(self, path: str = ".") -> str:
        return "\n".join(self.sandbox.list_dir(check_read(path)))

    def _search_code(self, pattern: str, path: str = ".") -> str:
        if not pattern or len(pattern) > 200:
            raise PolicyViolation("search pattern must be 1-200 characters")
        # argv, not a shell: the pattern can't inject anything.
        result = self.sandbox.exec(
            [
                "grep",
                "-rnI",
                "-E",
                "--exclude-dir=node_modules",
                "--exclude-dir=.git",
                "--exclude-dir=.next",
                "--exclude=.env",
                "--exclude=.env.*",
                "--exclude=*.pem",
                "--exclude=*.key",  # gitleaks:allow (file-name pattern, not a secret)
                "--exclude=.npmrc",  # gitleaks:allow (file-name pattern, not a secret)
                "-m",
                str(MAX_SEARCH_MATCHES),
                "-e",
                pattern,
                "--",
                check_read(path),
            ],
            timeout_s=60,
        )
        if result.exit_code == 1:
            return "No matches."
        if result.exit_code != 0:
            raise SandboxError(f"search failed: {result.stderr.strip()[:200]}")
        return result.stdout

    def _write_file(self, path: str, content: str) -> str:
        norm = self.changes.record_write(path)
        self.sandbox.write_file(norm, content)
        return f"Wrote {norm} ({len(content)} chars)."

    def _run_command(self, command: str, timeout_s: int = 600) -> str:
        argv = check_command(self.stage, command)
        result = self.sandbox.exec(argv, timeout_s=min(int(timeout_s), 900))
        status = "TIMED OUT" if result.timed_out else f"exit code {result.exit_code}"
        parts = [f"$ {' '.join(argv)}", f"[{status}, {result.duration_s:.1f}s]"]
        if result.stdout.strip():
            parts.append(result.stdout.rstrip())
        if result.stderr.strip():
            parts.append("--- stderr ---\n" + result.stderr.rstrip())
        return "\n".join(parts)
