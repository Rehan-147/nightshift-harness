"""Repair job state machine.

Every job's state lives in Postgres; this module is the single authority on
which state changes are legal. Stages call `transition()` and persist the
result. An illegal transition is a bug, so it raises instead of being ignored.
"""

from __future__ import annotations

from enum import StrEnum


class RepairState(StrEnum):
    RECEIVED = "RECEIVED"
    DEDUPLICATED = "DEDUPLICATED"  # merged into an existing incident; terminal for this event
    NOT_ACTIONABLE = "NOT_ACTIONABLE"  # noise, third-party outage, browser extension, etc.
    QUEUED = "QUEUED"
    RECOVERING = "RECOVERING"  # rule-based rollback in progress
    RECOVERED = "RECOVERED"  # rollback done and error rate back to normal
    INVESTIGATING = "INVESTIGATING"
    ROOT_CAUSE_IDENTIFIED = "ROOT_CAUSE_IDENTIFIED"
    REPRODUCING = "REPRODUCING"
    REPRODUCED = "REPRODUCED"
    PATCHING = "PATCHING"
    VERIFYING = "VERIFYING"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    JUDGING = "JUDGING"
    PR_CREATED = "PR_CREATED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    SHIPPING = "SHIPPING"
    WATCHING = "WATCHING"  # post-ship health watch
    RESOLVED = "RESOLVED"  # shipped and stayed healthy through the watch window
    ROLLED_BACK_AFTER_SHIP = "ROLLED_BACK_AFTER_SHIP"
    DIAGNOSIS_ONLY = "DIAGNOSIS_ONLY"  # honest outcome: root cause explained, no safe automatic fix
    REQUIRES_HUMAN_REVIEW = "REQUIRES_HUMAN_REVIEW"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


S = RepairState

TERMINAL_STATES: frozenset[RepairState] = frozenset(
    {
        S.DEDUPLICATED,
        S.NOT_ACTIONABLE,
        S.RESOLVED,
        S.ROLLED_BACK_AFTER_SHIP,
        S.DIAGNOSIS_ONLY,
        S.REQUIRES_HUMAN_REVIEW,
        S.FAILED,
        S.CANCELLED,
    }
)

# States from which a job may always give up honestly.
_EXITS = {S.DIAGNOSIS_ONLY, S.REQUIRES_HUMAN_REVIEW, S.FAILED, S.CANCELLED}

ALLOWED_TRANSITIONS: dict[RepairState, frozenset[RepairState]] = {
    S.RECEIVED: frozenset({S.DEDUPLICATED, S.NOT_ACTIONABLE, S.QUEUED, S.CANCELLED, S.FAILED}),
    S.QUEUED: frozenset({S.RECOVERING, S.INVESTIGATING, S.CANCELLED, S.FAILED}),
    S.RECOVERING: frozenset({S.RECOVERED, S.INVESTIGATING} | _EXITS),
    S.RECOVERED: frozenset({S.INVESTIGATING} | _EXITS),
    S.INVESTIGATING: frozenset({S.ROOT_CAUSE_IDENTIFIED, S.NOT_ACTIONABLE} | _EXITS),
    S.ROOT_CAUSE_IDENTIFIED: frozenset({S.REPRODUCING} | _EXITS),
    S.REPRODUCING: frozenset({S.REPRODUCED} | _EXITS),
    S.REPRODUCED: frozenset({S.PATCHING} | _EXITS),
    S.PATCHING: frozenset({S.VERIFYING} | _EXITS),
    S.VERIFYING: frozenset({S.JUDGING, S.VERIFICATION_FAILED} | _EXITS),
    # A failed verification may loop back for another bounded patch attempt.
    S.VERIFICATION_FAILED: frozenset({S.PATCHING} | _EXITS),
    S.JUDGING: frozenset({S.PR_CREATED, S.PATCHING} | _EXITS),
    S.PR_CREATED: frozenset({S.AWAITING_APPROVAL, S.SHIPPING} | _EXITS),  # SHIPPING directly = Autopilot
    S.AWAITING_APPROVAL: frozenset({S.SHIPPING} | _EXITS),
    S.SHIPPING: frozenset({S.WATCHING, S.FAILED, S.REQUIRES_HUMAN_REVIEW}),
    S.WATCHING: frozenset({S.RESOLVED, S.ROLLED_BACK_AFTER_SHIP, S.REQUIRES_HUMAN_REVIEW}),
}
for _terminal in TERMINAL_STATES:
    ALLOWED_TRANSITIONS[_terminal] = frozenset()


class InvalidTransition(Exception):
    def __init__(self, current: RepairState, target: RepairState) -> None:
        super().__init__(f"illegal repair transition {current} -> {target}")
        self.current = current
        self.target = target


def can_transition(current: RepairState, target: RepairState) -> bool:
    return target in ALLOWED_TRANSITIONS[current]


def transition(current: RepairState, target: RepairState) -> RepairState:
    """Return `target` if the move is legal, otherwise raise InvalidTransition."""
    if not can_transition(current, target):
        raise InvalidTransition(current, target)
    return target


def is_terminal(state: RepairState) -> bool:
    return state in TERMINAL_STATES
