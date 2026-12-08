import math
from dataclasses import dataclass
from decimal import (
    ROUND_05UP,
    ROUND_CEILING,
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_DOWN,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    ROUND_UP,
)
from typing import Literal


@dataclass(frozen=True)
class FillSynthesisConfig:
    mode: Literal["greedy", "sample"] = "greedy"
    fills_per_bar: int = 1
    min_fills: int = 1
    max_fills: int = 1
    price_tolerance_bps: float = 0.0
    seed: int = 0
    fee_decimals: int = 2
    fee_rounding: str = ROUND_HALF_UP

    def __post_init__(self) -> None:
        if (
            self.mode not in ("greedy", "sample")
            or any(
                type(value) is not int
                for value in (
                    self.fills_per_bar,
                    self.min_fills,
                    self.max_fills,
                    self.seed,
                    self.fee_decimals,
                )
            )
            or not math.isfinite(self.price_tolerance_bps)
            or self.fee_rounding
            not in (
                ROUND_05UP,
                ROUND_CEILING,
                ROUND_DOWN,
                ROUND_FLOOR,
                ROUND_HALF_DOWN,
                ROUND_HALF_EVEN,
                ROUND_HALF_UP,
                ROUND_UP,
            )
            or self.fills_per_bar < 1
            or self.min_fills < 1
            or self.max_fills < self.min_fills
            or self.price_tolerance_bps < 0
            or self.fee_decimals < 0
        ):
            raise ValueError("invalid fill synthesis configuration")
