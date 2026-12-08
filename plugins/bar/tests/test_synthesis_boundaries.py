from dataclasses import replace

import pytest
from joseph_trading_gw_bar import FillSynthesisConfig

from .test_fill_synthesis import run
from .test_placement import Bar, command


def test_zero_reference_rejected_before_generating_reports():
    with pytest.raises(ValueError, match="reference price"):
        run(FillSynthesisConfig(), bar=replace(Bar(), close=0))


def test_tiny_order_does_not_create_zero_sized_fills_or_overfill():
    quantity = 5e-324
    fills = run(
        FillSynthesisConfig(fills_per_bar=4), order=command(timing="same_close", quantity=quantity)
    )
    assert all(fill.quantity > 0 for fill in fills)
    assert sum(fill.quantity for fill in fills) <= quantity
