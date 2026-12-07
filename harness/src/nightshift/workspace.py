"""Prepare a repair workspace: sandbox + repo files + dependencies, then lock the network.

Sequence (the only time a sandbox has any network at all):
  1. Create the sandbox with REGISTRY_ONLY network.
  2. Upload the repo as a tar archive (built here from file contents; the
     sandbox never holds a GitHub token and never runs `git clone`).
  3. Install dependencies with install scripts disabled.
  4. Lock the network to NONE. Everything after this runs offline.

If install fails, the sandbox is destroyed and the error is reported; the
harness never continues in a half-prepared workspace.
"""

from __future__ import annotations

import io
import tarfile
from collections.abc import Mapping
from dataclasses import replace

from nightshift.capabilities import RepoProfile
from nightshift.sandbox.base import NetworkPolicy, Sandbox, SandboxError, SandboxProvider, SandboxSpec, safe_repo_path

INSTALL_TIMEOUT_S = 600


def make_tar(files: Mapping[str, bytes | str]) -> bytes:
    """Build an uncompressed tar of repo-relative files. Rejects paths that escape the repo."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(files):
            safe_repo_path("/repo", path)  # validation only
            data = files[path]
            raw = data.encode("utf-8") if isinstance(data, str) else data
            info = tarfile.TarInfo(path.replace("\\", "/"))
            info.size = len(raw)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def prepare_workspace(
    provider: SandboxProvider,
    spec: SandboxSpec,
    files: Mapping[str, bytes | str],
    profile: RepoProfile,
) -> Sandbox:
    install_spec = replace(spec, network=NetworkPolicy.REGISTRY_ONLY)
    sandbox = provider.create(install_spec)
    try:
        sandbox.upload_tar(make_tar(files))
        result = sandbox.exec(profile.install_argv, timeout_s=INSTALL_TIMEOUT_S)
        if not result.ok:
            detail = "timed out" if result.timed_out else (result.stderr or result.stdout).strip()[-400:]
            raise SandboxError(f"dependency install failed: {detail}")
        sandbox.lock_network()
        if sandbox.network is not NetworkPolicy.NONE:
            raise SandboxError("network did not lock after install")
        return sandbox
    except BaseException:
        sandbox.terminate()
        raise
