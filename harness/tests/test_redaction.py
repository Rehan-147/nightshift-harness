import re

import pytest

from nightshift.redaction import (
    REDACTED_PREFIX,
    SENSITIVE_KEY_PLACEHOLDER,
    Action,
    ContentBlocked,
    Redactor,
    Rule,
    luhn_valid,
    redact,
    redact_text,
)

SECRETS = [
    ("sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123", "anthropic_key"),
    ("sk_live_51HxYzAbCdEfGhIjKlMnOp", "stripe_key"),
    ("rk_test_abcdefghij1234567890", "stripe_key"),
    ("ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", "github_token"),
    ("github_pat_11ABCDEFG0123456789_abcdefghijklmnop", "github_token"),
    ("ghs_ABCDEFGHIJKLMNOPQRSTUVWXYZ01234", "github_token"),
    ("AKIAIOSFODNN7EXAMPLE", "aws_access_key"),
    ("xoxb-123456789012-abcdefghijkl", "slack_token"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.c2lnbmF0dXJlLXZhbHVl", "jwt"),
]


# ---- value rules -------------------------------------------------------------


@pytest.mark.parametrize("secret,rule", SECRETS)
def test_known_credential_formats_are_removed_with_label(secret, rule):
    out = redact_text(f"failed to call API with key {secret} at startup")
    assert secret not in out
    assert f"[REDACTED:{rule}]" in out


def test_private_key_block_removed():
    text = "cfg: -----BEGIN RSA PRIVATE KEY-----\nMIIEow...\nabc\n-----END RSA PRIVATE KEY----- end"
    out = redact_text(text)
    assert "MIIEow" not in out and out.endswith("end")
    assert "[REDACTED:private_key]" in out


def test_bearer_header_keeps_scheme_word():
    out = redact_text("Authorization: Bearer abcdef1234567890ghijk")
    assert "abcdef1234567890ghijk" not in out
    assert "Bearer [REDACTED:bearer_token]" in out


def test_connection_string_password_removed_but_host_kept():
    out = redact_text("connect ECONNREFUSED postgres://app_user:S3cr3tPass@db.example.com:5432/app")
    assert "S3cr3tPass" not in out
    assert "postgres://app_user:[REDACTED:url_credentials]@db.example.com" in out


def test_query_string_secrets_removed():
    out = redact_text("GET /api/hook?token=abc123xyz&page=2 failed")
    assert "abc123xyz" not in out
    assert "page=2" in out


def test_placeholder_is_not_redacted_twice():
    out = redact_text("token=ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
    assert out == "token=[REDACTED:github_token]"


def test_ordinary_error_text_untouched():
    msg = "TypeError: Cannot read properties of undefined (reading 'plan') at getPlan (lib/billing.ts:42:13)"
    assert redact_text(msg) == msg


# ---- card numbers -------------------------------------------------------------


def test_luhn():
    assert luhn_valid("4242 4242 4242 4242")
    assert luhn_valid("5555-5555-5555-4444")
    assert not luhn_valid("4242 4242 4242 4241")


def test_card_numbers_redacted_and_counted():
    r = Redactor()
    out = r.text("charge failed for card 4242 4242 4242 4242 amount 1999")
    assert "4242" not in out
    assert "[REDACTED:card_number]" in out
    assert "1999" in out
    assert r.report.redacted["card_number"] == 1


def test_timestamps_and_ids_are_not_mistaken_for_cards():
    text = "job 1731715200000 order 4242424242424241 done"  # ms timestamp; bad-checksum number
    assert redact_text(text) == text


# ---- consistent placeholders ---------------------------------------------------


def test_same_email_gets_same_placeholder_within_scope():
    r = Redactor()
    a = r.text("login failed for jane.doe@example.com")
    b = r.text("retry by bob@example.org then JANE.DOE@example.com again")
    assert "[EMAIL_1]" in a
    assert "[EMAIL_2]" in b and b.count("[EMAIL_1]") == 1
    assert "example.com" not in a + b


def test_placeholders_do_not_carry_across_scopes():
    assert "[EMAIL_1]" in Redactor().text("x@example.com")
    assert "[EMAIL_1]" in Redactor().text("y@example.com")


def test_ip_addresses_get_consistent_placeholders():
    r = Redactor()
    out = r.text("from 203.0.113.7 then 198.51.100.2 then 203.0.113.7")
    assert out == "from [IP_1] then [IP_2] then [IP_1]"


# ---- actions and report --------------------------------------------------------


def test_block_rule_raises_without_leaking_value():
    rules = (Rule("internal_dump", re.compile(r"BEGIN CUSTOMER EXPORT"), action=Action.BLOCK),)
    with pytest.raises(ContentBlocked) as exc:
        Redactor(rules).text("... BEGIN CUSTOMER EXPORT ...")
    assert exc.value.rule == "internal_dump"
    assert "CUSTOMER EXPORT" not in str(exc.value)


def test_audit_rule_counts_but_keeps_text():
    rules = (Rule("internal_host", re.compile(r"db\.internal\.corp"), action=Action.AUDIT),)
    r = Redactor(rules)
    assert r.text("connect db.internal.corp failed") == "connect db.internal.corp failed"
    assert r.report.audited["internal_host"] == 1


def test_report_counts_rules_and_never_stores_values():
    r = Redactor()
    r.text("k1 ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 k2 AKIAIOSFODNN7EXAMPLE")
    report = r.report.as_dict()
    assert report["redacted"] == {"github_token": 1, "aws_access_key": 1}
    assert "ghp_" not in repr(report) and "AKIA" not in repr(report)
    assert r.report.total_redacted == 2


# ---- structured payloads ---------------------------------------------------------


def test_sensitive_keys_in_nested_payload():
    payload = {
        "headers": {"Authorization": "Basic Zm9vOmJhcg==", "Cookie": "sid=abc", "accept": "json"},
        "body": {"user": {"password": "hunter2", "name": "x"}},
        "env": [{"STRIPE_SECRET_KEY": "whatever"}],
    }
    out = redact(payload)
    assert out["headers"]["Authorization"] == SENSITIVE_KEY_PLACEHOLDER
    assert out["headers"]["Cookie"] == SENSITIVE_KEY_PLACEHOLDER
    assert out["headers"]["accept"] == "json"
    assert out["body"]["user"]["password"] == SENSITIVE_KEY_PLACEHOLDER
    assert out["body"]["user"]["name"] == "x"
    assert out["env"][0]["STRIPE_SECRET_KEY"] == SENSITIVE_KEY_PLACEHOLDER


def test_token_counts_are_not_mistaken_for_secrets():
    """Found in the first real run: the journal redacted input_tokens/output_tokens."""
    out = redact(
        {
            "input_tokens": 1200,
            "output_tokens": 90,
            "max_tokens": 16000,
            "access_token": "abc",
            "GITHUB_TOKEN": "x",
            "token": "y",
        }
    )
    assert out["input_tokens"] == 1200 and out["output_tokens"] == 90 and out["max_tokens"] == 16000
    assert out["access_token"] == out["GITHUB_TOKEN"] == out["token"] == SENSITIVE_KEY_PLACEHOLDER


def test_deeply_nested_payload_is_capped():
    payload: dict = {}
    cur = payload
    for _ in range(100):
        cur["n"] = {}
        cur = cur["n"]
    out = redact(payload)  # must not raise RecursionError
    s = repr(out)
    assert REDACTED_PREFIX in s
