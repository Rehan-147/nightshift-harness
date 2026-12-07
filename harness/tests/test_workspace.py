import io
import tarfile

import pytest

from nightshift.capabilities import build_profile
from nightshift.sandbox.base import NetworkPolicy, SandboxError, SandboxSpec
from nightshift.sandbox.docker import DockerSandboxProvider, docker_available
from nightshift.workspace import make_tar, prepare_workspace


def test_make_tar_roundtrip_and_rejects_escapes():
    data = make_tar({"package.json": "{}", "src/a.ts": b"x"})
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        assert sorted(tar.getnames()) == ["package.json", "src/a.ts"]
    for bad in ["../x", "/etc/passwd"]:
        with pytest.raises(SandboxError):
            make_tar({bad: "x"})


@pytest.mark.docker
@pytest.mark.skipif(not docker_available(), reason="Docker daemon not available")
def test_failed_install_destroys_the_sandbox():
    provider = DockerSandboxProvider(allow_full_network_for_install=True)
    files = {"package.json": '{"name":"x","dependencies":{"left-pad":"1.3.0"}}'}  # no lockfile: `npm ci` must fail
    profile = build_profile(files["package.json"], files)
    before = {i.id for i in provider.list_sandboxes()}
    with pytest.raises(SandboxError, match="install failed"):
        prepare_workspace(provider, SandboxSpec(job_id="ws-fail", image="nightshift/node22:dev"), files, profile)
    assert {i.id for i in provider.list_sandboxes()} <= before


@pytest.mark.docker
@pytest.mark.skipif(not docker_available(), reason="Docker daemon not available")
def test_workspace_is_offline_after_install():
    provider = DockerSandboxProvider(allow_full_network_for_install=True)
    files = {
        "package.json": '{"name":"x","version":"1.0.0","lockfileVersion":3}',
        "package-lock.json": (
            '{"name":"x","version":"1.0.0","lockfileVersion":3,"requires":true,'
            '"packages":{"":{"name":"x","version":"1.0.0"}}}'
        ),
    }
    profile = build_profile(files["package.json"], files)
    sb = prepare_workspace(provider, SandboxSpec(job_id="ws-ok", image="nightshift/node22:dev"), files, profile)
    try:
        assert sb.network is NetworkPolicy.NONE
        assert sb.exec(["ls", "/sys/class/net"]).stdout.split() == ["lo"]
    finally:
        sb.terminate()
