import hashlib
import math
import random
from collections.abc import Iterator
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal
from typing import Any, Protocol, runtime_checkable

from joseph_api import RevisionRecord
from joseph_api.execution import ExecutionReport, ExecutionReportKind, OrderCommand

from .fill_synthesis import FillSynthesisConfig


@runtime_checkable
class BarLike(Protocol):
    symbol: str
    timestamp: datetime
    trading_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    limit_up: float | None
    limit_down: float | None


@runtime_checkable
class BarFeed(Protocol):
    def fetch(self) -> BarLike | None: ...

    @property
    def ended(self) -> bool: ...


class CostRecord(Protocol):
    @property
    def symbol(self) -> str: ...

    @property
    def trading_date(self) -> date: ...

    @property
    def known_at(self) -> datetime: ...

    @property
    def rate(self) -> float: ...

    @property
    def fixed_per_lot(self) -> float: ...

    @property
    def multiplier(self) -> float: ...

    @property
    def close_rate(self) -> float | None: ...

    @property
    def close_today_rate(self) -> float | None: ...

    @property
    def close_fixed_per_lot(self) -> float | None: ...

    @property
    def close_today_fixed_per_lot(self) -> float | None: ...


class CostInputs(Protocol):
    @property
    def receipt(self) -> RevisionRecord: ...

    def cost(self, symbol: str, trading_day: date, at: datetime) -> CostRecord | None: ...


class BarGateway:
    """The bar gateway. The owner pushes the bars it holds, polls once after each batch (the bars
    of one moment), and closes the feed to end the window; it pushes at most one bar per symbol
    between two polls. An order waiting on another order is decided after the bars of one poll."""

    def __init__(
        self,
        feed: BarFeed,
        *,
        gateway_id: str = "gw-bar",
        slippage: float = 0.0,
        participation: float | None = None,
        synthesis: FillSynthesisConfig | None = None,
        cost_inputs: CostInputs | None = None,
    ) -> None:
        if cost_inputs is None:
            raise ValueError("admitted cost inputs are required")
        self._synthesis = synthesis
        self._cost_inputs = cost_inputs
        self.gateway_id = gateway_id
        self._feed = feed
        self._slippage = slippage
        self._participation = participation
        self._queued: list[OrderCommand] = []
        self._held: list[OrderCommand] = []
        self._bars: dict[str, BarLike] = {}
        self._budgets: dict[str, float] = {}
        self._fill_clock: dict[str, datetime] = {}
        self._terminal: set[str] = set()
        self._cancelled: set[str] = set()
        self._latest: datetime | None = None
        self._seen: set[str] = set()

    def submit(self, command: OrderCommand) -> None:
        if command.order_id in self._seen:
            raise ValueError("duplicate order id")
        self._seen.add(command.order_id)
        self._queued.append(command)

    def _now(self, command: OrderCommand) -> datetime:
        return max(self._latest, command.as_of) if self._latest is not None else command.as_of

    def cancel(self, order_id: str) -> None:
        if order_id not in self._terminal and any(
            c.order_id == order_id for c in self._queued + self._held
        ):
            self._cancelled.add(order_id)

    def _report(
        self,
        command: OrderCommand,
        kind: ExecutionReportKind,
        clock: datetime,
        *,
        reason: str | None = None,
        price: float | None = None,
        quantity: float | None = None,
        trading_day: date | None = None,
    ) -> ExecutionReport:
        return ExecutionReport(
            report_id=f"{command.order_id}_{kind.value.upper()}",
            order_id=command.order_id,
            kind=kind,
            gateway_id=self.gateway_id,
            venue_clock=clock,
            reason=reason,
            price=price,
            quantity=quantity,
            trading_day=trading_day,
        )

    def _cancel(self, command: OrderCommand, clock: datetime, reason: str) -> ExecutionReport:
        self._terminal.add(command.order_id)
        self._cancelled.discard(command.order_id)
        return self._report(command, ExecutionReportKind.CANCEL, clock, reason=reason)

    def _ready(self, command: OrderCommand, clock: datetime) -> bool:
        return all(
            order_id in self._fill_clock and self._fill_clock[order_id] <= clock
            for order_id in command.after
        )

    def _match(self, command: OrderCommand, bar: BarLike) -> Iterator[ExecutionReport]:
        if self._synthesis is not None:
            yield from self._match_synthetic(command, bar)
            return
        clock = bar.timestamp
        if not self._ready(command, clock):
            yield self._cancel(command, clock, "dependency unfilled")
            return
        price = float(bar.close if command.timing == "same_close" else bar.open)
        if self._slippage > 0:
            price *= 1 + self._slippage if command.side == "BUY" else 1 - self._slippage
        unmarketable = (
            command.type == "LIMIT"
            and command.price is not None
            and (
                (command.side == "BUY" and price > command.price)
                or (command.side == "SELL" and price < command.price)
            )
        )
        limited = (
            command.side == "BUY" and bar.limit_up is not None and price >= bar.limit_up
        ) or (command.side == "SELL" and bar.limit_down is not None and price <= bar.limit_down)
        quantity = min(command.quantity, self._budgets[bar.symbol])
        if limited or unmarketable or quantity <= 0:
            yield self._cancel(command, clock, "no fill at the bar")
            return
        amount = self._fee(command, bar, price, quantity, FillSynthesisConfig(), clock)
        fill = ExecutionReport.model_validate(
            {
                "report_id": f"{command.order_id}_FILL",
                "order_id": command.order_id,
                "kind": ExecutionReportKind.FILL,
                "gateway_id": self.gateway_id,
                "venue_clock": clock,
                "price": price,
                "quantity": quantity,
                "trading_day": bar.trading_date,
                "fee": float(amount),
            }
        )
        yield self._report(command, ExecutionReportKind.PLACED, clock)
        yield fill
        self._budgets[bar.symbol] -= quantity
        if quantity < command.quantity:
            yield self._cancel(command, clock, "participation")
        else:
            self._fill_clock[command.order_id] = clock
            self._terminal.add(command.order_id)

    @staticmethod
    def _cost_at(cost: Any, at: datetime) -> datetime:
        if at.utcoffset() is None and cost.known_at.utcoffset() is not None:
            return at.replace(tzinfo=cost.known_at.tzinfo)
        return at

    def estimate_opening_fee(
        self,
        *,
        symbol: str,
        trading_day: date,
        at: datetime,
        price: float,
        quantity: float,
    ) -> float:
        cost = self._cost_inputs.cost(symbol, trading_day, at)
        if cost is None or cost.symbol != symbol or cost.trading_date != trading_day:
            raise ValueError("missing or mismatched cost input")
        if cost.known_at > self._cost_at(cost, at):
            raise ValueError("cost input is not yet known")
        return float(
            self._round_fee(
                cost.rate,
                cost.fixed_per_lot,
                cost.multiplier,
                price,
                quantity,
                FillSynthesisConfig(),
            )
        )

    def _round_fee(
        self,
        rate: float,
        fixed: float,
        multiplier: float,
        price: float,
        quantity: float,
        config: FillSynthesisConfig,
    ) -> Decimal:
        values = [Decimal(str(value)) for value in (rate, fixed, multiplier)]
        if any(not value.is_finite() or value < 0 for value in values) or values[2] == 0:
            raise ValueError("invalid cost input")
        raw = Decimal(str(quantity)) * (Decimal(str(price)) * values[2] * values[0] + values[1])
        return raw.quantize(Decimal(1).scaleb(-config.fee_decimals), rounding=config.fee_rounding)

    def _fee(
        self,
        command: OrderCommand,
        bar: BarLike,
        price: float,
        quantity: float,
        config: FillSynthesisConfig,
        at: datetime,
    ) -> Decimal:
        cost = self._cost_inputs.cost(command.symbol, bar.trading_date, at)
        if cost is None or cost.symbol != command.symbol or cost.trading_date != bar.trading_date:
            raise ValueError("missing or mismatched cost input")
        if cost.known_at > self._cost_at(cost, at):
            raise ValueError("cost input is not yet known")
        rate, fixed = cost.rate, cost.fixed_per_lot
        if command.offset in ("CLOSE", "CLOSE_YESTERDAY", "CLOSE_TODAY"):
            rate = cost.close_rate if cost.close_rate is not None else rate
            fixed = cost.close_fixed_per_lot if cost.close_fixed_per_lot is not None else fixed
        if command.offset == "CLOSE_TODAY":
            rate = cost.close_today_rate if cost.close_today_rate is not None else rate
            fixed = (
                cost.close_today_fixed_per_lot
                if cost.close_today_fixed_per_lot is not None
                else fixed
            )
        return self._round_fee(rate, fixed, cost.multiplier, price, quantity, config)

    def _match_synthetic(self, command: OrderCommand, bar: BarLike) -> Iterator[ExecutionReport]:
        config = self._synthesis
        costs = self._cost_inputs
        assert config is not None and costs is not None
        if not self._ready(command, bar.timestamp):
            yield self._cancel(command, bar.timestamp, "dependency unfilled")
            return
        reference = bar.close if command.timing == "same_close" else bar.open
        if not math.isfinite(reference) or reference <= 0:
            raise ValueError("invalid reference price")
        target = reference
        if self._slippage > 0:
            target *= 1 + self._slippage if command.side == "BUY" else 1 - self._slippage
        budgeted_quantity = min(command.quantity, self._budgets[bar.symbol])
        if budgeted_quantity <= 0:
            yield self._cancel(command, bar.timestamp, "participation")
            return
        lower, upper = bar.low, bar.high
        if command.side == "BUY" and bar.limit_up is not None:
            if target >= bar.limit_up:
                yield self._cancel(command, bar.timestamp, "no fill at the bar")
                return
            upper = min(upper, math.nextafter(bar.limit_up, -math.inf))
        elif command.side == "SELL" and bar.limit_down is not None:
            if target <= bar.limit_down:
                yield self._cancel(command, bar.timestamp, "no fill at the bar")
                return
            lower = max(lower, math.nextafter(bar.limit_down, math.inf))
        if command.type == "LIMIT" and command.price is not None:
            if command.side == "BUY":
                upper = min(upper, command.price)
            else:
                lower = max(lower, command.price)
        if self._slippage > 0:
            if command.side == "BUY":
                lower = max(lower, target)
            else:
                upper = min(upper, target)
        unmet = []
        if lower > upper:
            if target < bar.low or target > bar.high:
                unmet.append("ohlc")
            price = target
        else:
            price = min(max(target, lower), upper)
        if (
            command.type == "LIMIT"
            and command.price is not None
            and (
                (command.side == "BUY" and price > command.price)
                or (command.side == "SELL" and price < command.price)
            )
        ):
            unmet.append("limit")
        if budgeted_quantity > bar.volume:
            unmet.append("volume")
        tolerance = 0 if config.mode == "greedy" else config.price_tolerance_bps
        seed = f"{config.seed}|{bar.symbol}|{bar.timestamp.isoformat()}|{command.order_id}"
        rng = random.Random(int.from_bytes(hashlib.sha256(seed.encode()).digest(), "big"))
        count = (
            config.fills_per_bar
            if config.mode == "greedy"
            else rng.randint(config.min_fills, config.max_fills)
        )
        weights = (
            [1.0] * count
            if config.mode == "greedy"
            else [rng.random() + 0.01 for _ in range(count)]
        )
        total = sum(weights)
        quantities = []
        remaining = budgeted_quantity
        for weight in weights[:-1]:
            quantity = min(remaining, budgeted_quantity * (weight / total))
            if quantity > 0:
                quantities.append(quantity)
                remaining -= quantity
        if remaining > 0:
            quantities.append(remaining)
        prices = [price] * len(quantities)
        if config.mode == "sample" and lower <= upper:
            radius = reference * config.price_tolerance_bps / 10000
            sample_lower = max(lower, target - radius)
            sample_upper = min(upper, target + radius)
            if sample_lower <= sample_upper:
                prices = [rng.uniform(sample_lower, sample_upper) for _ in quantities]
        deviation = (
            sum(p * (q / budgeted_quantity) for p, q in zip(prices, quantities, strict=True))
            / reference
            - 1
        ) * 10000
        if abs(deviation) > tolerance + 1e-9:
            unmet.append("reference_vwap")
        reports = []
        bar_start = getattr(bar, "open_time", None) or bar.timestamp
        if bar_start > bar.timestamp:
            raise ValueError("bar open_time is after timestamp")
        start = max(
            bar_start,
            command.as_of,
            max((self._fill_clock[o] for o in command.after), default=command.as_of),
        )
        if start > bar.timestamp:
            raise ValueError("bar ends before order is executable")
        times = (
            sorted(start + (bar.timestamp - start) * rng.random() for _ in quantities)
            if config.mode == "sample"
            else [bar.timestamp] * count
        )
        for index, quantity in enumerate(quantities):
            amount = self._fee(command, bar, prices[index], quantity, config, times[index])
            reports.append(
                ExecutionReport.model_validate(
                    {
                        "report_id": f"{command.order_id}_FILL_{index + 1}",
                        "order_id": command.order_id,
                        "kind": ExecutionReportKind.FILL,
                        "gateway_id": self.gateway_id,
                        "venue_clock": times[index],
                        "price": prices[index],
                        "quantity": quantity,
                        "trading_day": bar.trading_date,
                        "fee": float(amount),
                        "synthetic": {
                            "method": config.mode,
                            "unmet_constraints": unmet,
                            "price_deviation_bps": deviation,
                            "review_warning": bool(unmet),
                        },
                    }
                )
            )
        yield self._report(command, ExecutionReportKind.PLACED, times[0])
        yield from reports
        self._budgets[bar.symbol] -= budgeted_quantity
        if budgeted_quantity < command.quantity:
            yield self._cancel(command, bar.timestamp, "participation")
        else:
            self._fill_clock[command.order_id] = bar.timestamp
            self._terminal.add(command.order_id)

    def poll(self) -> Iterator[ExecutionReport]:
        deferred: list[tuple[OrderCommand, BarLike]] = []
        while (bar := self._feed.fetch()) is not None:
            self._latest = bar.timestamp
            self._bars[bar.symbol] = bar
            self._budgets[bar.symbol] = (
                float("inf")
                if self._participation is None
                else float(
                    (
                        Decimal(str(bar.volume)) * Decimal(str(self._participation))
                    ).to_integral_value(rounding=ROUND_FLOOR)
                )
            )
            remaining = []
            for command in self._held:
                if command.order_id in self._cancelled:
                    yield self._cancel(command, self._now(command), "cancelled by the order owner")
                elif command.symbol == bar.symbol and command.as_of < bar.timestamp:
                    if self._ready(command, bar.timestamp):
                        yield from self._match(command, bar)
                    else:
                        deferred.append((command, bar))
                else:
                    remaining.append(command)
            self._held = remaining
        while deferred:
            waiting: list[tuple[OrderCommand, BarLike]] = []
            for command, bar in deferred:
                if self._ready(command, bar.timestamp):
                    yield from self._match(command, bar)
                else:
                    waiting.append((command, bar))
            if len(waiting) == len(deferred):
                break
            deferred = waiting
        for command, bar in deferred:
            yield self._cancel(command, bar.timestamp, "dependency unfilled")
        remaining = []
        for command in self._held:
            if command.order_id in self._cancelled:
                yield self._cancel(command, self._now(command), "cancelled by the order owner")
            else:
                remaining.append(command)
        self._held = remaining
        queued, self._queued = self._queued, []
        for command in queued:
            yield self._report(command, ExecutionReportKind.RECEIVED, command.as_of)
            if command.type == "LIMIT" and command.price is None:
                self._terminal.add(command.order_id)
                yield self._report(
                    command,
                    ExecutionReportKind.REJECT,
                    command.as_of,
                    reason="limit order without a price",
                )
            elif command.order_id in self._cancelled:
                yield self._cancel(command, self._now(command), "cancelled by the order owner")
            elif command.timing == "next_open":
                self._held.append(command)
            else:
                bar = self._bars.get(command.symbol)
                if bar is None or bar.timestamp != command.as_of:
                    self._terminal.add(command.order_id)
                    yield self._report(
                        command, ExecutionReportKind.REJECT, command.as_of, reason="no bar at as_of"
                    )
                else:
                    yield from self._match(command, bar)
        if self._feed.ended:
            held, self._held = self._held, []
            for command in held:
                yield self._cancel(command, self._now(command), "window end")
