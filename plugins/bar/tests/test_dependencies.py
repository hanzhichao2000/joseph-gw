from dataclasses import replace
from datetime import timedelta

import pytest
from joseph_gw_bar import BarGateway

from .test_placement import Bar, Feed, command


@pytest.mark.parametrize("days", [0, 1])
def test_roll(days):
    feed = Feed()
    gateway = BarGateway(feed)
    bar = Bar()
    feed.push(bar)
    list(gateway.poll())
    gateway.submit(command("close", side="SELL"))
    gateway.submit(command("open", after=("close",)))
    list(gateway.poll())
    later = bar.timestamp + (timedelta(days=1) if days else timedelta(minutes=1))
    feed.push(replace(bar, timestamp=later, trading_date=later.date()))
    reports = list(gateway.poll())
    assert [(r.order_id, r.kind.value) for r in reports] == [
        ("close", "placed"),
        ("close", "fill"),
        ("open", "placed"),
        ("open", "fill"),
    ]


def test_unfilled_dependency_does_not_wait():
    feed = Feed()
    gateway = BarGateway(feed)
    bar = Bar()
    feed.push(bar)
    list(gateway.poll())
    gateway.submit(command("close", side="SELL"))
    gateway.submit(command("open", after=("close",)))
    list(gateway.poll())
    feed.push(replace(bar, timestamp=bar.timestamp + timedelta(minutes=1), limit_down=100))
    reports = list(gateway.poll())
    assert [(r.order_id, r.reason) for r in reports] == [
        ("close", "no fill at the bar"),
        ("open", "dependency unfilled"),
    ]
    feed.push(replace(bar, timestamp=bar.timestamp + timedelta(minutes=2)))
    assert list(gateway.poll()) == []


def test_roll_across_contracts_in_unfavourable_order():
    """The legs of a roll are two contracts. The opening leg's bar may be processed first."""
    feed = Feed()
    gateway = BarGateway(feed)
    feed.push(Bar(symbol="NEW"))
    feed.push(Bar(symbol="OLD"))
    list(gateway.poll())
    gateway.submit(command("close", symbol="OLD", side="SELL"))
    gateway.submit(command("open", symbol="NEW", after=("close",)))
    list(gateway.poll())
    later = Bar().timestamp + timedelta(minutes=1)
    feed.push(Bar(symbol="NEW", timestamp=later))
    feed.push(Bar(symbol="OLD", timestamp=later))
    reports = list(gateway.poll())
    assert [(r.order_id, r.kind.value) for r in reports] == [
        ("close", "placed"),
        ("close", "fill"),
        ("open", "placed"),
        ("open", "fill"),
    ]
