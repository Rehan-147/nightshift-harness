"""Real-container tests for the Docker provider. Skipped when Docker isn't running.

These prove the security contract against an actual container, including
attempts to reach the network, the cloud metadata endpoint and host secrets.
"""

import io
import tarfile
import time

import pytest

from nightshift.sandbox.base import NetworkPolicy, SandboxError, SandboxSpec
from nightshift.sandbox.docker import DockerSandboxProvider, docker_available

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(not docker_available(), reason="Docker daemon not available"),
]

IMAGE = "node:22-slim"


@pytest.fixture
def provider():
    return DockerSandboxProvider()


@pytest.fixture
def sandbox(provider):
    sb = provider.create(SandboxSpec(job_id=f"t{int(time.time() * 1000)}", image=IMAGE, timeout_s=300))
    yield sb
    sb.terminate()


def node(sb, code: str, timeout_s: int = 30):
    return sb.exec(["node", "-e", code], timeout_s=timeout_s)


def test_runs_commands_as_non_root(sandbox):
    res = sandbox.exec(["id", "-u"])
    assert res.ok and res.stdout.strip() == "1000"


def test_host_secrets_are_not_visible(sandbox, monkeypatch):
    monkeypatch.setenv("NIGHTSHIFT_TEST_SECRET_TOKEN", "should-never-appear")
    res = sandbox.exec(["env"])
    assert "should-never-appear" not in res.stdout
    assert "npm_config_ignore_scripts=true" in res.stdout


def test_no_network_interfaces_except_loopback(sandbox):
    res = sandbox.exec(["ls", "/sys/class/net"])
    assert res.stdout.split() == ["lo"]


def test_internet_is_unreachable(sandbox):
    res = node(
        sandbox,
        "fetch('https://registry.npmjs.org/').then(()=>{console.log('REACHED');process.exit(0)}).catch(e=>{console.log('BLOCKED');process.exit(3)})",
    )
    assert "REACHED" not in res.stdout
    assert res.exit_code != 0


def test_cloud_metadata_endpoint_is_unreachable(sandbox):
    code = (
        "const s=require('net').connect({host:'169.254.169.254',port:80,timeout:3000});"
        "s.on('connect',()=>{console.log('REACHED');process.exit(0)});"
        "s.on('error',()=>{console.log('BLOCKED');process.exit(3)});"
        "s.on('timeout',()=>{console.log('BLOCKED');process.exit(3)});"
    )
    res = node(sandbox, code)
    assert "REACHED" not in res.stdout and res.exit_code != 0


def test_root_filesystem_is_read_only(sandbox):
    res = sandbox.exec(["sh", "-c", "echo x > /etc/nightshift-test"])
    assert res.exit_code != 0


def test_timeout_kills_the_process(sandbox):
    start = time.monotonic()
    res = sandbox.exec(["sleep", "60"], timeout_s=2)
    assert res.timed_out
    assert time.monotonic() - start < 20


def test_write_read_list_roundtrip(sandbox):
    sandbox.write_file("lib/util.ts", "export const a = 'héllo';\n")
    assert sandbox.read_file("lib/util.ts") == "export const a = 'héllo';\n"
    assert "lib/" in sandbox.list_dir(".")
    assert sandbox.list_dir("lib") == ["util.ts"]


def test_file_paths_cannot_escape_workspace(sandbox):
    for bad in ["../etc/passwd", "/etc/passwd"]:
        with pytest.raises(SandboxError):
            sandbox.read_file(bad)
        with pytest.raises(SandboxError):
            sandbox.write_file(bad, "x")


def test_upload_tar_extracts_repo(sandbox):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, content in {"package.json": '{"name":"demo"}', "src/index.js": "console.log(40+2)"}.items():
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    sandbox.upload_tar(buf.getvalue())
    assert node(sandbox, "require('/workspace/src/index.js')").stdout.strip() == "42"


def test_large_output_is_capped(sandbox):
    res = node(sandbox, "process.stdout.write('x'.repeat(500000))")
    assert res.truncated and len(res.stdout) < 70_000


def test_registry_only_refused_by_default(provider):
    with pytest.raises(SandboxError, match="registry"):
        provider.create(SandboxSpec(job_id="t-net", image=IMAGE, network=NetworkPolicy.REGISTRY_ONLY))


def test_lock_network_removes_all_interfaces():
    provider = DockerSandboxProvider(allow_full_network_for_install=True)
    sb = provider.create(SandboxSpec(job_id="t-lock", image=IMAGE, network=NetworkPolicy.REGISTRY_ONLY, timeout_s=120))
    try:
        assert "eth0" in sb.exec(["ls", "/sys/class/net"]).stdout.split()
        sb.lock_network()
        assert sb.network is NetworkPolicy.NONE
        assert sb.exec(["ls", "/sys/class/net"]).stdout.split() == ["lo"]
    finally:
        sb.terminate()


def test_terminate_removes_container_and_reaper_sees_it(provider):
    sb = provider.create(SandboxSpec(job_id="t-reap", image=IMAGE, timeout_s=120))
    assert any(info.id == sb.id for info in provider.list_sandboxes())
    reaped = provider.reap_orphans(older_than_s=3600, active_job_ids=set())
    assert sb.id in reaped
    time.sleep(1)
    assert all(info.id != sb.id for info in provider.list_sandboxes())
    sb.terminate()  # idempotent
