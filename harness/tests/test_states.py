import pytest

from nightshift.states import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATES,
    InvalidTransition,
    is_terminal,
    transition,
)
from nightshift.states import (
    RepairState as S,
)


def test_every_state_has_a_transition_entry():
    assert set(ALLOWED_TRANSITIONS) == set(S)


def test_terminal_states_have_no_exits():
    for state in TERMINAL_STATES:
        assert ALLOWED_TRANSITIONS[state] == frozenset()
        assert is_terminal(state)


def test_happy_path_with_rollback_and_approval():
    path = [
        S.RECEIVED,
        S.QUEUED,
        S.RECOVERING,
        S.RECOVERED,
        S.INVESTIGATING,
        S.ROOT_CAUSE_IDENTIFIED,
        S.REPRODUCING,
        S.REPRODUCED,
        S.PATCHING,
        S.VERIFYING,
        S.JUDGING,
        S.PR_CREATED,
        S.AWAITING_APPROVAL,
        S.SHIPPING,
        S.WATCHING,
        S.RESOLVED,
    ]
    state = path[0]
    for nxt in path[1:]:
        state = transition(state, nxt)
    assert state is S.RESOLVED


def test_autopilot_ships_without_approval_state():
    assert transition(S.PR_CREATED, S.SHIPPING) is S.SHIPPING


def test_cannot_skip_reproduction():
    with pytest.raises(InvalidTransition):
        transition(S.ROOT_CAUSE_IDENTIFIED, S.PATCHING)


def test_cannot_create_pr_without_verification_and_judging():
    with pytest.raises(InvalidTransition):
        transition(S.PATCHING, S.PR_CREATED)
    with pytest.raises(InvalidTransition):
        transition(S.VERIFYING, S.PR_CREATED)


def test_cannot_ship_unverified():
    for state in (S.INVESTIGATING, S.PATCHING, S.VERIFYING, S.VERIFICATION_FAILED):
        with pytest.raises(InvalidTransition):
            transition(state, S.SHIPPING)


def test_failed_verification_can_retry_patch():
    assert transition(S.VERIFICATION_FAILED, S.PATCHING) is S.PATCHING


def test_every_working_state_can_end_honestly():
    working = set(S) - TERMINAL_STATES - {S.RECEIVED, S.QUEUED, S.SHIPPING, S.WATCHING}
    for state in working:
        assert S.DIAGNOSIS_ONLY in ALLOWED_TRANSITIONS[state], state
        assert S.FAILED in ALLOWED_TRANSITIONS[state], state


def test_resolved_is_final():
    with pytest.raises(InvalidTransition):
        transition(S.RESOLVED, S.INVESTIGATING)
