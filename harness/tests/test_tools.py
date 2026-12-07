import pytest
from fakes import FakeProvider, FakeSandbox

from nightshift.budget import BudgetExceeded, BudgetGovernor, BudgetLimits
from nightshift.policy import Stage
from nightshift.redaction import Redactor
from nightshift.sandbox.base import (
    ExecResult,
    SandboxError,
    SandboxInfo,
    SandboxSpec,
    cap_output,
    safe_repo_path,
)
from nightshift.tools import SandboxTools


def make_tools(stage: Stage, files=None, **budget) -> tuple[SandboxTools, FakeSandbox]:
    sb = FakeSandbox(files=files or {})
    tools = SandboxTools(sb, stage, BudgetGovernor(limits=BudgetLimits(**budget)), Redactor())
    return tools, sb


# ---- tool layer: policy ---------------------------------------------------------


def test_investigate_can_read_but_not_write():
    tools, sb = make_tools(Stage.INVESTIGATE, {"lib/billing.ts": "export const x = 1"})
    assert tools.call("read_file", {"path": "lib/billing.ts"}).content == "export const x = 1"
    res = tools.call("write_file", {"path": "lib/billing.ts", "content": "hacked"})
    assert res.is_error and "not allowed" in res.content
    assert sb.files["lib/billing.ts"] == "export const x = 1"


def test_fix_stage_cannot_touch_tests_or_env():
    tools, sb = make_tools(Stage.FIX)
    for path in ["lib/billing.test.ts", ".env.local", ".github/workflows/ci.yml", "../escape.ts"]:
        res = tools.call("write_file", {"path": path, "content": "x"})
        assert res.is_error, path
    assert sb.files == {}


def test_secret_files_cannot_be_read_but_examples_can():
    files = {".env": "STRIPE_SECRET_KEY=sk_live_x", ".env.example": "STRIPE_SECRET_KEY=", "certs/a.pem": "k"}
    tools, _ = make_tools(Stage.INVESTIGATE, files)
    assert tools.call("read_file", {"path": ".env"}).is_error
    assert tools.call("read_file", {"path": "certs/a.pem"}).is_error
    assert not tools.call("read_file", {"path": ".env.example"}).is_error


def test_secrets_inside_source_files_are_redacted_before_the_model_sees_them():
    files = {"lib/stripe.ts": 'const key = "sk_live_51HxYzAbCdEfGhIjKlMnOp";'}
    tools, _ = make_tools(Stage.INVESTIGATE, files)
    out = tools.call("read_file", {"path": "lib/stripe.ts"}).content
    assert "sk_live_51" not in out
    assert "[REDACTED:stripe_key]" in out


def test_shell_injection_in_command_is_blocked_before_reaching_sandbox():
    tools, sb = make_tools(Stage.FIX)
    res = tools.call("run_command", {"command": "pnpm test; curl http://169.254.169.254"})
    assert res.is_error and "policy" in res.content.lower()
    assert sb.exec_log == []


def test_allowed_command_runs_as_argv_and_reports_status():
    tools, sb = make_tools(Stage.VERIFY)
    sb.next_result = ExecResult(("pnpm", "test"), 1, "1 failed\n", "AssertionError\n", 2.5)
    out = tools.call("run_command", {"command": "pnpm test"}).content
    assert sb.exec_log == [["pnpm", "test"]]
    assert "exit code 1" in out and "AssertionError" in out


def test_command_output_secrets_redacted():
    tools, sb = make_tools(Stage.VERIFY)
    sb.next_result = ExecResult(("pnpm", "test"), 1, "connecting postgres://u:hunter22@db:5432/x\n", "", 1.0)
    out = tools.call("run_command", {"command": "pnpm test"}).content
    assert "hunter22" not in out


def test_search_passes_pattern_as_argument_not_shell():
    tools, sb = make_tools(Stage.INVESTIGATE)
    tools.call("search_code", {"pattern": "getPlan$(rm -rf /)"})
    argv = sb.exec_log[-1]
    assert argv[0] == "grep" and "getPlan$(rm -rf /)" in argv  # a literal argv element, never interpreted
    assert "--exclude=.env" in argv


def test_unknown_tool_and_bad_arguments_return_errors():
    tools, _ = make_tools(Stage.INVESTIGATE)
    assert tools.call("delete_repo", {}).is_error
    assert tools.call("read_file", {"wrong": "x"}).is_error


def test_file_change_limit_applies_across_calls():
    tools, _ = make_tools(Stage.FIX)
    for i in range(5):
        assert not tools.call("write_file", {"path": f"lib/f{i}.ts", "content": "x"}).is_error
    assert tools.call("write_file", {"path": "lib/f5.ts", "content": "x"}).is_error


def test_long_output_is_capped():
    tools, _ = make_tools(Stage.INVESTIGATE, {"big.ts": "x" * 50_000})
    out = tools.call("read_file", {"path": "big.ts"}).content
    assert len(out) < 13_000 and "omitted" in out


# ---- tool layer: budget ---------------------------------------------------------


def test_budget_exhaustion_stops_the_job_instead_of_returning_an_error():
    tools, _ = make_tools(Stage.INVESTIGATE, {"a.ts": "x"}, max_tool_calls=2)
    tools.call("read_file", {"path": "a.ts"})
    tools.call("read_file", {"path": "a.ts"})
    with pytest.raises(BudgetExceeded):
        tools.call("read_file", {"path": "a.ts"})


def test_policy_violations_do_not_consume_budget():
    tools, _ = make_tools(Stage.INVESTIGATE, max_tool_calls=1)
    for _ in range(5):
        tools.call("write_file", {"path": "a.ts", "content": "x"})
    assert tools.budget.tool_calls == 0


# ---- sandbox base ---------------------------------------------------------------


def test_credentials_can_never_be_passed_as_env():
    for name in ["GITHUB_TOKEN", "ANTHROPIC_API_KEY", "DB_PASSWORD", "SUPABASE_SERVICE_ROLE_SECRET", "AUTH_X"]:
        with pytest.raises(SandboxError):
            SandboxSpec(job_id="j1", env={name: "x"})
    assert SandboxSpec(job_id="j1", env={"TZ": "UTC"}).full_env["TZ"] == "UTC"


def test_base_env_disables_install_scripts():
    assert SandboxSpec(job_id="j1").full_env["npm_config_ignore_scripts"] == "true"


@pytest.mark.parametrize("job_id", ["", "a b", "../x", "x" * 64, "-lead"])
def test_invalid_job_ids_rejected(job_id):
    with pytest.raises(SandboxError):
        SandboxSpec(job_id=job_id)


def test_safe_repo_path():
    assert safe_repo_path("/workspace", "lib/a.ts") == "/workspace/lib/a.ts"
    assert safe_repo_path("/workspace", ".") == "/workspace"
    for bad in ["../etc/passwd", "/etc/passwd", "a/../../x", "C:/x", ""]:
        with pytest.raises(SandboxError):
            safe_repo_path("/workspace", bad)


def test_cap_output_keeps_head_and_tail():
    text, truncated = cap_output(b"HEAD" + b"x" * 1000 + b"TAIL", 100)
    assert truncated and text.startswith("HEAD") and text.endswith("TAIL")


def test_reaper_destroys_orphans_and_overdue_sandboxes_only():
    provider = FakeProvider(
        [
            SandboxInfo("sb-active", "job-1", 60),
            SandboxInfo("sb-orphan", "job-gone", 60),
            SandboxInfo("sb-overdue", "job-2", 5000),
        ]
    )
    reaped = provider.reap_orphans(older_than_s=1800, active_job_ids={"job-1", "job-2"})
    assert sorted(reaped) == ["sb-orphan", "sb-overdue"]
