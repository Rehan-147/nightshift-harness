import pytest

from nightshift.budget import BudgetExceeded, BudgetGovernor, BudgetLimits, Usage, cost_usd


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_cost_calculation_opus():
    usage = Usage(input_tokens=1_000_000, output_tokens=100_000)
    assert cost_usd("claude-opus-5-5", usage) == pytest.approx(4.00 + 2.00)


def test_cache_reads_are_cheap_and_writes_cost_more():
    reads = cost_usd("claude-opus-5-5", Usage(cache_read_input_tokens=1_000_000))
    writes = cost_usd("claude-opus-5-5", Usage(cache_creation_input_tokens=1_000_000))
    assert reads == pytest.approx(0.20)
    assert writes == pytest.approx(5.00)


def test_unknown_model_refused():
    with pytest.raises(BudgetExceeded):
        cost_usd("some-unpriced-model", Usage(input_tokens=1))


def test_cost_limit_stops_job():
    gov = BudgetGovernor(limits=BudgetLimits(max_usd=1.00))
    gov.charge_model("claude-sonnet-5-5", Usage(input_tokens=200_000))  # $0.40
    with pytest.raises(BudgetExceeded, match="cost limit"):
        gov.charge_model("claude-sonnet-5-5", Usage(input_tokens=400_000))  # +$0.80 -> $1.20
    assert gov.remaining_usd == 0.0


def test_tool_call_limit():
    gov = BudgetGovernor(limits=BudgetLimits(max_tool_calls=3))
    for _ in range(3):
        gov.charge_tool()
    with pytest.raises(BudgetExceeded, match="tool-call"):
        gov.charge_tool()


def test_time_limit():
    clock = FakeClock()
    gov = BudgetGovernor(limits=BudgetLimits(max_wall_seconds=60), clock=clock)
    gov.check()
    clock.now += 61
    with pytest.raises(BudgetExceeded, match="time"):
        gov.check()


def test_patch_retries_are_bounded():
    """verification failures must not loop forever."""
    gov = BudgetGovernor(limits=BudgetLimits(max_patch_attempts=3))
    assert [gov.start_patch_attempt() for _ in range(3)] == [1, 2, 3]
    with pytest.raises(BudgetExceeded, match="patch-attempt"):
        gov.start_patch_attempt()


def test_haiku_triage_is_fractions_of_a_cent():
    cost = cost_usd("claude-haiku-5-5", Usage(input_tokens=3_000, output_tokens=200))
    assert cost < 0.001
