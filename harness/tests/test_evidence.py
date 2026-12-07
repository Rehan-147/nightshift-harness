import pytest

from nightshift.evidence import (
    TRUNCATION_MARKER,
    LogLine,
    classify_error_type,
    compact_logs,
)


def _ts(i: int) -> str:
    return f"2026-11-16T02:{i // 60:02d}:{i % 60:02d}Z"


def test_rare_real_error_is_not_crowded_out_by_a_burst():
    """The core problem: 48 timeouts must not hide the 1 RLS error."""
    lines = [LogLine(f"upstream request timed out after {3000 + i}ms", timestamp=_ts(i)) for i in range(48)]
    lines.append(LogLine('new row violates row-level security policy for table "orders"', timestamp=_ts(50)))
    out = compact_logs(lines, max_groups=1)
    types = {g.error_type for g in out.groups}
    assert types == {"rls_permission"} or types == {"timeout"}  # only one slot...
    # ...but with two slots both types must appear, even though timeouts are 48x larger.
    out2 = compact_logs(lines, max_groups=2)
    assert {g.error_type for g in out2.groups} == {"timeout", "rls_permission"}
    timeout = next(g for g in out2.groups if g.error_type == "timeout")
    assert timeout.count == 48
    assert timeout.first_seen == _ts(0) and timeout.last_seen == _ts(47)


def test_every_error_type_kept_before_second_samples():
    lines = []
    lines += [LogLine("Cannot read properties of undefined (reading 'plan')")] * 30
    lines += [LogLine("Cannot read properties of null (reading 'id')")] * 20  # same type, different group
    lines += [LogLine("connect ECONNREFUSED [IP_1]:5432")] * 2
    lines += [LogLine("Error: Cannot find module './utils/format'")]
    out = compact_logs(lines, max_groups=3)
    assert {g.error_type for g in out.groups} == {"null_reference", "connection", "module"}


def test_taxonomy_counts_include_dropped_groups():
    lines = [LogLine(f"Cannot read properties of undefined (reading 'f{i}')") for i in range(10)]
    lines += [LogLine("request timed out")] * 5
    out = compact_logs(lines, max_groups=2)
    assert out.total_lines == 15
    assert out.taxonomy == {"null_reference": 10, "timeout": 5}
    assert out.dropped_groups == out.total_groups - 2


def test_near_identical_lines_group_together():
    lines = [
        LogLine('User 4821 not found: "alice" id=3fa85f64-5717-4562-b3fc-2c963f66afa6'),
        LogLine('User 77 not found: "bob" id=6ba7b810-9dad-11d1-80b4-00c04fd430c8'),
    ]
    out = compact_logs(lines)
    assert out.total_groups == 1
    assert out.groups[0].count == 2


def test_different_status_codes_do_not_merge():
    out = compact_logs([LogLine("request failed with status 401"), LogLine("request failed with status 500")])
    assert out.total_groups == 2
    assert {g.error_type for g in out.groups} == {"auth", "server_error"}


def test_levels_are_kept_apart_and_errors_rank_first():
    lines = [LogLine("cache miss", level="info")] * 40 + [LogLine("cache miss", level="error")]
    out = compact_logs(lines)
    assert out.total_groups == 2
    assert out.groups[0].level == "error"


def test_long_messages_truncated():
    out = compact_logs([LogLine("x" * 5000)], max_message_chars=100)
    assert len(out.groups[0].sample) == 100
    assert out.groups[0].sample.endswith(TRUNCATION_MARKER)


def test_render_is_compact_and_honest():
    lines = [LogLine("request timed out", timestamp=_ts(i)) for i in range(48)]
    lines += [LogLine("permission denied for table orders", timestamp=_ts(55))]
    # Unquoted, so the property names stay distinct after normalization: 3 separate groups.
    lines += [LogLine(f"Cannot read properties of undefined (reading k{i})") for i in range(3)]
    text = compact_logs(lines, max_groups=3).render()
    assert "52 log lines -> 5 distinct messages (showing 3)" in text
    assert "[x48] ERROR timeout" in text
    assert "rls_permission" in text
    assert "2 smaller groups not shown" in text
    assert len(text.splitlines()) <= 6


def test_empty_input():
    out = compact_logs([])
    assert out.total_lines == 0 and out.groups == ()


def test_invalid_cap_rejected():
    with pytest.raises(ValueError):
        compact_logs([LogLine("x")], max_groups=0)


@pytest.mark.parametrize(
    "message,expected",
    [
        ('new row violates row-level security policy for table "profiles"', "rls_permission"),
        ("PostgrestError: permission denied for table orders (42501)", "rls_permission"),
        ("JWT expired", "auth"),
        ('relation "public.invoices" does not exist', "database"),
        ("FetchError: request to https://api.stripe.com failed, reason: ETIMEDOUT", "timeout"),
        ("Error: connect ECONNREFUSED [IP_1]:5432", "connection"),
        ("remaining connection slots are reserved; too many clients already", "connection"),
        ("429 Too Many Requests", "rate_limit"),
        ("Missing required environment variable NEXT_PUBLIC_SUPABASE_URL", "config_env"),
        ("Module not found: Can't resolve '@/lib/format'", "module"),
        ("Error: Hydration failed because the initial UI does not match", "hydration"),
        ("TypeError: Cannot read properties of undefined (reading 'plan')", "null_reference"),
        ("TypeError: items.map is not a function", "null_reference"),
        ("ReferenceError: window is not defined", "reference"),
        ("ZodError: invalid input", "validation"),
        ("GET /api/foo 404", "not_found"),
        ("Internal Server Error", "server_error"),
        ("something odd happened", "unknown"),
    ],
)
def test_taxonomy(message, expected):
    assert classify_error_type(message) == expected
