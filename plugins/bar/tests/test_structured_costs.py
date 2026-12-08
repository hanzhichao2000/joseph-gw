from dataclasses import dataclass
from datetime import UTC, date, datetime

import pytest
from joseph_trading_gw_bar import FillSynthesisConfig

from .test_fill_synthesis import run
from .test_placement import command


@dataclass(frozen=True)
class Record:
    symbol: str
    trading_date: date
    known_at: datetime
    rate: float = 0.001
    fixed_per_lot: float = 2
    multiplier: float = 10
    close_rate: float | None = None
    close_today_rate: float | None = None
    close_fixed_per_lot: float | None = None
    close_today_fixed_per_lot: float | None = None


class Costs:
    def cost(self, symbol, trading_day, at):
        return Record(symbol, trading_day, at)


def test_combined_rate_and_fixed_cost():
    fills = run(
        FillSynthesisConfig(), order=command(timing="same_close", quantity=2), costs=Costs()
    )
    assert fills[0].fee == 6.10


@pytest.mark.parametrize("naive", [False, True])
def test_opening_fee_estimate_matches_fill_without_side_effects(naive):
    from joseph_trading_gw_bar import BarGateway

    from .test_placement import Bar, Feed

    feed = Feed()
    bar = Bar()

    class AwareCosts:
        def cost(self, symbol, trading_day, at):
            return Record(symbol, trading_day, bar.timestamp.replace(tzinfo=UTC))

    actual = run(FillSynthesisConfig(), bar=bar, costs=Costs())[0]
    gateway = BarGateway(feed, cost_inputs=AwareCosts())
    estimate = gateway.estimate_opening_fee(
        symbol=bar.symbol,
        trading_day=bar.trading_date,
        at=bar.timestamp.replace(tzinfo=None) if naive else bar.timestamp,
        price=bar.close,
        quantity=actual.quantity,
    )
    assert estimate == actual.fee
    assert list(gateway.poll()) == []


def test_close_overrides_and_fallbacks():
    from dataclasses import replace

    import pytest

    class CloseCosts:
        def __init__(self, **changes):
            self.changes = changes

        def cost(self, symbol, trading_day, at):
            return replace(Record(symbol, trading_day, at), **self.changes)

    for offset, expected in (
        ("OPEN", 6.1),
        ("CLOSE", 3.05),
        ("CLOSE_YESTERDAY", 3.05),
        ("CLOSE_TODAY", 2.0),
    ):
        fills = run(
            FillSynthesisConfig(),
            order=command(timing="same_close", quantity=2, offset=offset),
            costs=CloseCosts(close_rate=0.0005, close_fixed_per_lot=1, close_today_rate=0),
        )
        assert fills[0].fee == pytest.approx(expected)


def test_invalid_and_future_records_fail_closed():
    from dataclasses import replace
    from datetime import timedelta

    import pytest

    class BadCosts:
        def __init__(self, **changes):
            self.changes = changes

        def cost(self, symbol, trading_day, at):
            return replace(Record(symbol, trading_day, at), **self.changes)

    for changes in (
        {"symbol": "OTHER"},
        {"trading_date": date(2020, 1, 1)},
        {"rate": -1},
        {"fixed_per_lot": float("nan")},
        {"multiplier": 0},
        {"known_at": datetime(2026, 1, 1, 9, 30) + timedelta(seconds=1)},
    ):
        with pytest.raises(ValueError):
            run(FillSynthesisConfig(), costs=BadCosts(**changes))
