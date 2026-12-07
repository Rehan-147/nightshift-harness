"""Modal sandbox provider (production).

STATUS: SMOKE-TESTED 2026-11-17 (modal 1.6.4) with a live run of this provider:
15/16 checks passed; the one failure was a bug in the smoke script, not here.

  VERIFY-1  ✅ exec, stdout/stderr, exit codes (including non-zero) and in-sandbox timeouts work.
  VERIFY-2  ✅ domain allowlist [registry] + empty CIDR allowlist: registry reachable, other sites blocked.
  VERIFY-3  ✅ `_experimental_set_outbound_network_policy([], [])` (alpha) blocks the registry
            immediately. Still alpha: keep the snapshot + block_network fallback in mind.
  VERIFY-4  ✅ `Sandbox.list(app_id=..., tags=...)` works synchronously; tag filter works.
  VERIFY-5  ✅ node:22-slim + add_python + `corepack enable` builds (~22s first time); pnpm available.
  Also ✅: internet and cloud metadata endpoint blocked with block_network; host env not visible.

Open findings:
  - Commands run as root (uid 0) inside Modal sandboxes (Docker provider runs as uid 1000).
    Modal sandboxes are isolated from the host, there is no network and no credentials, but
    for defense in depth we should drop to a non-root user for every exec (TODO).
  - Each exec/file call took ~2.5-6.5s when driven from a laptop in a distant region. Must be
    re-measured from a Modal Function (production location) before tuning; if still slow,
    batch reads and prefer fewer, larger tool calls.

Network model:
  NONE           -> block_network=True (strongest; can't be loosened).
  REGISTRY_ONLY  -> domain allowlist with only the registry hosts; lock_network()
                    replaces the policy with empty allowlists (alpha API).
"""

from __future__ import annotations

import time
from typing import Any

from nightshift.sandbox.base import (
    DEFAULT_MAX_READ_BYTES,
    ExecResult,
    NetworkPolicy,
    Sandbox,
    SandboxError,
    SandboxInfo,
    SandboxProvider,
    SandboxSpec,
    cap_output,
    safe_repo_path,
)

APP_NAME = "nightshift-sandboxes"
TAG = "nightshift"
_KILL_GRACE_S = 10


def _modal() -> Any:
    try:
        import modal  # optional dependency: `uv sync --group modal`
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise SandboxError("Modal SDK not installed; run `uv sync --group modal`") from exc
    return modal


class ModalSandbox(Sandbox):
    def __init__(self, sb: Any, spec: SandboxSpec, network: NetworkPolicy) -> None:
        self.spec = spec
        self._sb = sb
        self._network = network
        self._terminated = False

    @property
    def id(self) -> str:
        return str(self._sb.object_id)

    @property
    def network(self) -> NetworkPolicy:
        return self._network

    def _run(self, argv: list[str], *, timeout_s: int, cwd: str) -> tuple[int, bytes, bytes]:
        proc = self._sb.exec(
            "timeout",
            "-s",
            "KILL",
            str(int(timeout_s)),
            *argv,
            workdir=cwd,
            timeout=timeout_s + _KILL_GRACE_S,
            text=False,
        )
        stdout = proc.stdout.read()  # VERIFY-1
        stderr = proc.stderr.read()
        proc.wait()
        return proc.returncode, stdout, stderr

    def exec(self, argv: list[str], *, timeout_s: int = 300, cwd: str = ".") -> ExecResult:
        if self._terminated:
            raise SandboxError("sandbox already terminated")
        if not argv:
            raise SandboxError("empty command")
        workdir = safe_repo_path(self.spec.workdir, cwd)
        start = time.monotonic()
        try:
            code, out, err = self._run(argv, timeout_s=timeout_s, cwd=workdir)
        except Exception as exc:  # Modal raises its own error types; never leak them raw
            raise SandboxError(f"exec failed: {type(exc).__name__}") from exc
        duration = time.monotonic() - start
        stdout, t1 = cap_output(out if isinstance(out, bytes) else out.encode(), self.spec.max_output_bytes)
        stderr, t2 = cap_output(err if isinstance(err, bytes) else err.encode(), self.spec.max_output_bytes)
        timed_out = code in (124, 137) and duration >= timeout_s - 1
        return ExecResult(tuple(argv), code, stdout, stderr, duration, timed_out, t1 or t2)

    def read_file(self, path: str, *, max_bytes: int = DEFAULT_MAX_READ_BYTES) -> str:
        target = safe_repo_path(self.spec.workdir, path)
        try:
            data = bytes(self._sb.filesystem.read_bytes(target))
        except Exception as exc:
            raise SandboxError(f"cannot read {path!r}: {type(exc).__name__}") from exc
        text = data[:max_bytes].decode("utf-8", errors="replace")
        return text + ("\n…[file truncated]" if len(data) > max_bytes else "")

    def write_file(self, path: str, content: str) -> None:
        target = safe_repo_path(self.spec.workdir, path)
        try:
            self._sb.filesystem.write_text(content, target)
        except Exception as exc:
            raise SandboxError(f"cannot write {path!r}: {type(exc).__name__}") from exc

    def list_dir(self, path: str = ".") -> list[str]:
        target = safe_repo_path(self.spec.workdir, path)
        try:
            entries = self._sb.filesystem.list_files(target)
        except Exception as exc:
            raise SandboxError(f"cannot list {path!r}: {type(exc).__name__}") from exc
        return sorted(
            e.name + ("/" if str(getattr(e, "type", "")).lower().endswith("directory") else "") for e in entries
        )

    def upload_tar(self, tar_bytes: bytes) -> None:
        staging = "/tmp/nightshift-upload.tar"
        try:
            self._sb.filesystem.write_bytes(tar_bytes, staging)
        except Exception as exc:
            raise SandboxError(f"upload failed: {type(exc).__name__}") from exc
        res = self.exec(
            ["tar", "-x", "--no-same-owner", "--no-same-permissions", "-C", self.spec.workdir, "-f", staging],
            timeout_s=300,
        )
        if not res.ok:
            raise SandboxError(f"upload failed: {res.stderr.strip()[:200]}")

    def lock_network(self) -> None:
        if self._network is NetworkPolicy.NONE:
            return
        try:
            # VERIFY-3: alpha API. Both lists empty = block everything.
            self._sb._experimental_set_outbound_network_policy(outbound_domain_allowlist=[], outbound_cidr_allowlist=[])
        except Exception as exc:
            self.terminate()
            raise SandboxError(f"failed to lock network ({type(exc).__name__}); sandbox destroyed") from exc
        self._network = NetworkPolicy.NONE

    def terminate(self) -> None:
        if self._terminated:
            return
        try:
            self._sb.terminate()
        finally:
            self._terminated = True


class ModalSandboxProvider(SandboxProvider):
    name = "modal"

    def __init__(self, *, app_name: str = APP_NAME, python_for_image: str = "3.12") -> None:
        modal = _modal()
        self._modal = modal
        self._app = modal.App.lookup(app_name, create_if_missing=True)
        self._python = python_for_image
        self._images: dict[str, Any] = {}

    def _image(self, ref: str) -> Any:
        if ref not in self._images:
            # VERIFY-5. corepack makes pnpm/yarn available in the Node image.
            self._images[ref] = self._modal.Image.from_registry(ref, add_python=self._python).run_commands(
                "corepack enable"
            )
        return self._images[ref]

    def create(self, spec: SandboxSpec) -> ModalSandbox:
        network_kwargs: dict[str, Any]
        if spec.network is NetworkPolicy.NONE:
            network_kwargs = {"block_network": True}
        else:
            # VERIFY-2: both allowlists must be set at creation to be replaceable later.
            network_kwargs = {
                "outbound_domain_allowlist": list(spec.registry_hosts),
                "outbound_cidr_allowlist": [],
            }
        try:
            sb = self._modal.Sandbox.create(
                "sleep",
                "infinity",
                app=self._app,
                image=self._image(spec.image),
                timeout=spec.timeout_s,  # hard lifetime enforced by Modal
                idle_timeout=min(spec.timeout_s, 15 * 60),
                cpu=spec.cpu,
                memory=spec.memory_mb,
                workdir=spec.workdir,
                env=spec.full_env,
                tags={TAG: "1", "job": spec.job_id, "created": str(int(time.time()))},
                **network_kwargs,
            )
        except Exception as exc:
            raise SandboxError(f"failed to start Modal sandbox: {type(exc).__name__}") from exc
        return ModalSandbox(sb, spec, NetworkPolicy(spec.network))

    def list_sandboxes(self) -> list[SandboxInfo]:
        now = time.time()
        out = []
        for sb in self._modal.Sandbox.list(app_id=self._app.app_id, tags={TAG: "1"}):  # VERIFY-4
            tags = sb.get_tags()
            created = float(tags.get("created", "0") or 0)
            out.append(
                SandboxInfo(
                    id=sb.object_id, job_id=tags.get("job", ""), age_s=now - created if created else float("inf")
                )
            )
        return out

    def destroy(self, sandbox_id: str) -> None:
        self._modal.Sandbox.from_id(sandbox_id).terminate()
