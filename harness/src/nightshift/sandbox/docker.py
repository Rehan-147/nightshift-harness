"""Local Docker sandbox provider, for development and automated tests.

Uses the `docker` CLI (no extra Python dependency). Hardening per container:
  --network none (or bridge only when explicitly allowed for local installs)
  --read-only root filesystem, writable tmpfs for /workspace, /tmp and $HOME
  --cap-drop ALL, --security-opt no-new-privileges, non-root user
  --memory / --cpus / --pids-limit
  The container's main process is `sleep <timeout_s>` with --rm, so it
  destroys itself when its lifetime ends even if the harness crashes.

Limitation: Docker can't allow "registry only". REGISTRY_ONLY is refused
unless `allow_full_network_for_install=True` (local development only), and
then it means full network until `lock_network()` is called. Production uses
the Modal provider's domain allowlist instead.
"""

from __future__ import annotations

import shutil
import subprocess
import time
import uuid
from datetime import UTC, datetime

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

LABEL = "nightshift.sandbox"
JOB_LABEL = "nightshift.job"
SANDBOX_USER = "1000:1000"  # the `node` user in official Node images
_KILL_GRACE_S = 10


def docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _docker(args: list[str], *, stdin: bytes | None = None, timeout: float = 60) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(["docker", *args], input=stdin, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise SandboxError(f"docker {args[0]} timed out after {timeout}s") from exc
    except OSError as exc:
        raise SandboxError(f"docker not available: {exc}") from exc


class DockerSandbox(Sandbox):
    def __init__(self, container: str, spec: SandboxSpec, network: NetworkPolicy) -> None:
        self.spec = spec
        self._container = container
        self._network = network
        self._terminated = False

    @property
    def id(self) -> str:
        return self._container

    @property
    def network(self) -> NetworkPolicy:
        return self._network

    def _exec_raw(
        self, argv: list[str], *, stdin: bytes | None = None, timeout: float = 60, cwd: str | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        args = ["exec", "-i", "-w", cwd or self.spec.workdir]
        for k, v in self.spec.full_env.items():
            args += ["-e", f"{k}={v}"]
        return _docker([*args, self._container, *argv], stdin=stdin, timeout=timeout)

    def exec(self, argv: list[str], *, timeout_s: int = 300, cwd: str = ".") -> ExecResult:
        if self._terminated:
            raise SandboxError("sandbox already terminated")
        if not argv:
            raise SandboxError("empty command")
        workdir = safe_repo_path(self.spec.workdir, cwd)
        # `timeout` runs *inside* the container, so the process really dies; killing the
        # docker client alone would leave it running.
        wrapped = ["timeout", "-s", "KILL", str(int(timeout_s)), *argv]
        start = time.monotonic()
        proc = self._exec_raw(wrapped, timeout=timeout_s + _KILL_GRACE_S, cwd=workdir)
        duration = time.monotonic() - start
        stdout, t1 = cap_output(proc.stdout, self.spec.max_output_bytes)
        stderr, t2 = cap_output(proc.stderr, self.spec.max_output_bytes)
        timed_out = proc.returncode in (124, 137) and duration >= timeout_s - 1
        return ExecResult(tuple(argv), proc.returncode, stdout, stderr, duration, timed_out, t1 or t2)

    def read_file(self, path: str, *, max_bytes: int = DEFAULT_MAX_READ_BYTES) -> str:
        target = safe_repo_path(self.spec.workdir, path)
        proc = self._exec_raw(["head", "-c", str(max_bytes + 1), "--", target])
        if proc.returncode != 0:
            raise SandboxError(f"cannot read {path!r}: {proc.stderr.decode(errors='replace').strip()[:200]}")
        data = proc.stdout
        text = data[:max_bytes].decode("utf-8", errors="replace")
        return text + ("\n…[file truncated]" if len(data) > max_bytes else "")

    def write_file(self, path: str, content: str) -> None:
        target = safe_repo_path(self.spec.workdir, path)
        # Path is passed as an argument ($1), never interpolated into the script.
        proc = self._exec_raw(
            ["sh", "-c", 'mkdir -p -- "$(dirname -- "$1")" && cat > "$1"', "nightshift-write", target],
            stdin=content.encode("utf-8"),
        )
        if proc.returncode != 0:
            raise SandboxError(f"cannot write {path!r}: {proc.stderr.decode(errors='replace').strip()[:200]}")

    def list_dir(self, path: str = ".") -> list[str]:
        target = safe_repo_path(self.spec.workdir, path)
        proc = self._exec_raw(["ls", "-1Ap", "--", target])
        if proc.returncode != 0:
            raise SandboxError(f"cannot list {path!r}: {proc.stderr.decode(errors='replace').strip()[:200]}")
        return [line for line in proc.stdout.decode("utf-8", errors="replace").splitlines() if line]

    def upload_tar(self, tar_bytes: bytes) -> None:
        # --no-same-owner / --no-same-permissions: archive metadata can't grant anything.
        proc = self._exec_raw(
            ["tar", "-x", "--no-same-owner", "--no-same-permissions", "-C", self.spec.workdir, "-f", "-"],
            stdin=tar_bytes,
            timeout=300,
        )
        if proc.returncode != 0:
            raise SandboxError(f"upload failed: {proc.stderr.decode(errors='replace').strip()[:200]}")

    def lock_network(self) -> None:
        if self._network is NetworkPolicy.NONE:
            return
        proc = _docker(
            ["inspect", "-f", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}", self._container]
        )
        for net in proc.stdout.decode().split():
            if net != "none":
                result = _docker(["network", "disconnect", "-f", net, self._container])
                if result.returncode != 0:
                    # Can't guarantee isolation: destroy rather than continue with network.
                    self.terminate()
                    raise SandboxError(f"failed to lock network ({net}); sandbox destroyed")
        self._network = NetworkPolicy.NONE

    def terminate(self) -> None:
        if self._terminated:
            return
        _docker(["rm", "-f", self._container], timeout=60)
        self._terminated = True


class DockerSandboxProvider(SandboxProvider):
    name = "docker"

    def __init__(self, *, allow_full_network_for_install: bool = False) -> None:
        self._allow_full_network = allow_full_network_for_install

    def create(self, spec: SandboxSpec) -> DockerSandbox:
        if spec.network is NetworkPolicy.REGISTRY_ONLY and not self._allow_full_network:
            raise SandboxError(
                "Docker can't restrict network to the registry only; "
                "use the Modal provider, or allow_full_network_for_install=True for local development"
            )
        network = "none" if spec.network is NetworkPolicy.NONE else "bridge"
        name = f"nightshift-{spec.job_id}-{uuid.uuid4().hex[:8]}"
        uid, gid = SANDBOX_USER.split(":")
        args = [
            "run",
            "-d",
            "--rm",
            "--name",
            name,
            "--label",
            f"{LABEL}=1",
            "--label",
            f"{JOB_LABEL}={spec.job_id}",
            "--network",
            network,
            "--read-only",
            "--tmpfs",
            f"{spec.workdir}:rw,exec,uid={uid},gid={gid},size=2g",
            "--tmpfs",
            f"/tmp:rw,exec,uid={uid},gid={gid},size=512m",
            "--tmpfs",
            f"/home/node:rw,exec,uid={uid},gid={gid},size=512m",
            "--user",
            SANDBOX_USER,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "512",
            "--memory",
            f"{spec.memory_mb}m",
            "--cpus",
            str(spec.cpu),
            "-w",
            spec.workdir,
            spec.image,
            "sleep",
            str(spec.timeout_s),
        ]
        proc = _docker(args, timeout=120)
        if proc.returncode != 0:
            raise SandboxError(f"failed to start sandbox: {proc.stderr.decode(errors='replace').strip()[:300]}")
        return DockerSandbox(name, spec, NetworkPolicy(spec.network))

    def list_sandboxes(self) -> list[SandboxInfo]:
        proc = _docker(
            [
                "ps",
                "--filter",
                f"label={LABEL}=1",
                "--format",
                '{{.Names}}\t{{.Label "' + JOB_LABEL + '"}}\t{{.CreatedAt}}',
            ]
        )
        out = []
        now = datetime.now(UTC)
        for line in proc.stdout.decode().splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            name, job, created = parts
            try:
                # Docker format: "2026-11-16 10:00:00 +0000 UTC"
                created_at = datetime.strptime(created.rsplit(" ", 1)[0], "%Y-%m-%d %H:%M:%S %z")
                age = (now - created_at).total_seconds()
            except ValueError:
                age = float("inf")  # unknown age: treat as old so it gets reaped
            out.append(SandboxInfo(id=name, job_id=job, age_s=age))
        return out

    def destroy(self, sandbox_id: str) -> None:
        _docker(["rm", "-f", sandbox_id], timeout=60)
