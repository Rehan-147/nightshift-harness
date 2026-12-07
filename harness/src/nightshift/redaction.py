"""Secret and personal-data redaction.

Runs before anything is stored and again before anything is sent to a model.

Layers:
  1. Value rules: well-known credential formats and personal identifiers found
     anywhere in text. Each rule has an action:
       - REDACT: replace with a labeled placeholder, e.g. ``[REDACTED:github_token]``
       - BLOCK:  refuse the whole content (raises ``ContentBlocked``)
       - AUDIT:  leave the text, but count the match
  2. Key names: any mapping value whose key looks sensitive is replaced,
     whatever the value looks like.
  3. Consistent placeholders: identifiers such as emails and IP addresses get
     numbered placeholders (``[EMAIL_1]``, ``[EMAIL_2]``) that stay the same for
     the same value within one ``Redactor``, so the model can still tell
     "user 1" from "user 2" without seeing who they are.

Every ``Redactor`` keeps a report of match counts per rule. It never stores
the matched values, so the report is safe to log and audit.

False positives are acceptable; leaking a credential is not.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

REDACTED_PREFIX = "[REDACTED"
SENSITIVE_KEY_PLACEHOLDER = "[REDACTED:sensitive_key]"
TOO_DEEP_PLACEHOLDER = "[REDACTED:too_deep]"


class Action(StrEnum):
    REDACT = "redact"
    BLOCK = "block"
    AUDIT = "audit"


class ContentBlocked(Exception):
    """Raised when content matches a BLOCK rule. Carries the rule name, never the value."""

    def __init__(self, rule: str) -> None:
        super().__init__(f"content blocked by redaction rule '{rule}'")
        self.rule = rule


def luhn_valid(candidate: str) -> bool:
    """Card-number check: 13-19 digits, a card-network first digit (3-6), and a valid Luhn checksum.

    The first-digit rule keeps most millisecond timestamps (which start with 1) from being
    mistaken for card numbers.
    """
    digits = [int(c) for c in candidate if c.isdigit()]
    if not 13 <= len(digits) <= 19 or digits[0] not in (3, 4, 5, 6):
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    action: Action = Action.REDACT
    # Groups kept verbatim around the placeholder (e.g. "postgres://user:" ... "@").
    prefix_group: int | None = None
    suffix_group: int | None = None
    # When set, matches get numbered placeholders like [EMAIL_1] instead of a label.
    consistent_kind: str | None = None
    # Extra check on the matched text to cut false positives (e.g. Luhn for cards).
    validator: Callable[[str], bool] | None = None


def _r(pattern: str, flags: int = 0) -> re.Pattern[str]:
    return re.compile(pattern, flags)


# Order matters: more specific rules first, so a JWT isn't half-eaten by a generic rule.
DEFAULT_RULES: tuple[Rule, ...] = (
    Rule("private_key", _r(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    Rule("anthropic_key", _r(r"sk-ant-[A-Za-z0-9_\-]{10,}")),
    Rule("stripe_key", _r(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}")),
    Rule("github_token", _r(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    Rule("aws_access_key", _r(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    Rule("slack_token", _r(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}")),
    Rule("generic_sk_key", _r(r"\bsk-[A-Za-z0-9_\-]{20,}")),
    Rule("jwt", _r(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")),
    Rule("bearer_token", _r(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/\-]{12,}=*"), prefix_group=1),
    Rule(
        "url_credentials",
        _r(r"(?i)\b([a-z][a-z0-9+.\-]*://[^\s:/@]+:)[^\s@/]+(@)"),
        prefix_group=1,
        suffix_group=2,
    ),
    # Payment card numbers: always redacted, and counted so we can warn the customer
    # that their app is logging card data.
    Rule("card_number", _r(r"\b(?:\d[ \-]?){12,18}\d\b"), validator=luhn_valid),
    Rule(
        "kv_secret",
        _r(
            r"(?i)\b((?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|auth|session|cookie)"
            r"\s*[=:]\s*)(?!\[)(\"[^\"]*\"|'[^']*'|[^\s&,;]+)"
        ),
        prefix_group=1,
    ),
    Rule("email", _r(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), consistent_kind="EMAIL"),
    Rule(
        "ipv4",
        _r(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"),
        consistent_kind="IP",
    ),
)

# "token" matches secrets (access_token, GITHUB_TOKEN) but not counts ("input_tokens",
# "max_tokens"): a plural "tokens" is a number of model tokens, not a credential.
_SENSITIVE_KEY = re.compile(
    r"(?i)(password|passwd|pwd|secret|token(?!s)|api[_-]?key|access[_-]?key|private[_-]?key|"
    r"authorization|auth|cookie|session|credential|ssn|card[_-]?number|cvv)"
)

_MAX_DEPTH = 32


def is_sensitive_key(key: str) -> bool:
    return bool(_SENSITIVE_KEY.search(key))


@dataclass
class RedactionReport:
    """Counts of matches per rule. Never contains matched values."""

    redacted: Counter[str] = field(default_factory=Counter)
    audited: Counter[str] = field(default_factory=Counter)

    @property
    def total_redacted(self) -> int:
        return sum(self.redacted.values())

    def as_dict(self) -> dict[str, dict[str, int]]:
        return {"redacted": dict(self.redacted), "audited": dict(self.audited)}


class Redactor:
    """Stateful redactor for one scope (one incident or one repair job).

    Keep one instance per scope so consistent placeholders stay consistent,
    and never share an instance across customers.
    """

    def __init__(self, rules: Sequence[Rule] = DEFAULT_RULES) -> None:
        self._rules = tuple(rules)
        self._placeholders: dict[tuple[str, str], str] = {}
        self._kind_counts: Counter[str] = Counter()
        self.report = RedactionReport()

    def _placeholder_for(self, kind: str, value: str) -> str:
        key = (kind, value.lower())
        if key not in self._placeholders:
            self._kind_counts[kind] += 1
            self._placeholders[key] = f"[{kind}_{self._kind_counts[kind]}]"
        return self._placeholders[key]

    def _apply_rule(self, rule: Rule, text: str) -> str:
        def replace(m: re.Match[str]) -> str:
            whole = m.group(0)
            if rule.validator is not None and not rule.validator(whole):
                return whole
            if rule.action is Action.BLOCK:
                raise ContentBlocked(rule.name)
            if rule.action is Action.AUDIT:
                self.report.audited[rule.name] += 1
                return whole
            self.report.redacted[rule.name] += 1
            if rule.consistent_kind:
                core = self._placeholder_for(rule.consistent_kind, whole)
            else:
                core = f"[REDACTED:{rule.name}]"
            prefix = m.group(rule.prefix_group) if rule.prefix_group else ""
            suffix = m.group(rule.suffix_group) if rule.suffix_group else ""
            return f"{prefix}{core}{suffix}"

        return rule.pattern.sub(replace, text)

    def text(self, text: str) -> str:
        """Redact free text. Raises ContentBlocked if a BLOCK rule matches."""
        if not text:
            return text
        out = text
        for rule in self._rules:
            out = self._apply_rule(rule, out)
        return out

    def value(self, value: Any, *, _depth: int = 0) -> Any:
        """Recursively redact strings, mappings and sequences.

        Mapping values under sensitive-looking keys are fully replaced. Depth is
        capped so hostile, deeply nested payloads can't exhaust the stack.
        """
        if _depth > _MAX_DEPTH:
            return TOO_DEEP_PLACEHOLDER
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, Mapping):
            out: dict[Any, Any] = {}
            for k, v in value.items():
                if isinstance(k, str) and is_sensitive_key(k):
                    self.report.redacted["sensitive_key"] += 1
                    out[k] = SENSITIVE_KEY_PLACEHOLDER
                else:
                    out[k] = self.value(v, _depth=_depth + 1)
            return out
        if isinstance(value, (list, tuple)):
            return type(value)(self.value(v, _depth=_depth + 1) for v in value)
        return value


def redact_text(text: str) -> str:
    """One-off redaction with a fresh Redactor (no shared placeholder numbering)."""
    return Redactor().text(text)


def redact(value: Any) -> Any:
    """One-off recursive redaction with a fresh Redactor."""
    return Redactor().value(value)
