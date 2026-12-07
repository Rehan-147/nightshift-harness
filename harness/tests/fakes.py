"""In-memory sandbox for unit tests: no Docker, no network."""

from __future__ import annotations

from nightshift.sandbox.base import (
    ExecResult,
    NetworkPolicy,
    Sandbox,
    SandboxError,
    SandboxInfo,
    SandboxProvider,
    SandboxSpec,
    safe_repo_path,
)


class FakeSandbox(Sandbox):
    def __init__(self, spec: SandboxSpec | None = None, files: dict[str, str] | None = None) -> None:
        self.spec = spec or SandboxSpec(job_id="test-job")
        self.files = dict(files or {})
        self.exec_log: list[list[str]] = []
        self.next_result: ExecResult | None = None
        self.terminated = False
        self._network = self.spec.network

    @property
    def id(self) -> str:
        return "fake-1"

    @property
    def network(self) -> NetworkPolicy:
        return self._network

    def _key(self, path: str) -> str:
        return safe_repo_path(self.spec.workdir, path)[len(self.spec.workdir) + 1 :]

    def exec(self, argv, *, timeout_s=300, cwd="."):
        self.exec_log.append(list(argv))
        return self.next_result or ExecResult(tuple(argv), 0, "ok\n", "", 0.1)

    def read_file(self, path, *, max_bytes=256 * 1024):
        key = self._key(path)
        if key not in self.files:
            raise SandboxError(f"cannot read {path!r}: no such file")
        return self.files[key][:max_bytes]

    def write_file(self, path, content):
        self.files[self._key(path)] = content

    def list_dir(self, path="."):
        return sorted({k.split("/")[0] + ("/" if "/" in k else "") for k in self.files})

    def upload_tar(self, tar_bytes):
        raise NotImplementedError

    def lock_network(self):
        self._network = NetworkPolicy.NONE

    def terminate(self):
        self.terminated = True


class FakeProvider(SandboxProvider):
    name = "fake"

    def __init__(self, live: list[SandboxInfo]) -> None:
        self.live = list(live)
        self.destroyed: list[str] = []

    def create(self, spec):
        return FakeSandbox(spec)

    def list_sandboxes(self):
        return list(self.live)

    def destroy(self, sandbox_id):
        self.destroyed.append(sandbox_id)
