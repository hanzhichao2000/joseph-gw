from collections.abc import Iterator
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal
from typing import Protocol, runtime_checkable

from joseph_api.execution import ExecutionReport, ExecutionReportKind, OrderCommand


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
    ) -> None:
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

    def submit(self, command: OrderCommand) -> None:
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
        clock = bar.timestamp
        if not self._ready(command, clock):
            yield self._cancel(command, clock, "dependency unfilled")
            return
        price = float(bar.close if command.timing == "same_close" else bar.open)
        if self._slippage > 0:
            price *= 1 + self._slippage if command.side == "BUY" else 1 - self._slippage
        unmarketable = (
            command.type == "LIMIT"
            and (
                (command.side == "BUY" and price > command.price)
                or (command.side == "SELL" and price < command.price)
            )
            if command.price is not None
            else False
        )
        limited = (
            command.side == "BUY" and bar.limit_up is not None and price >= bar.limit_up
        ) or (command.side == "SELL" and bar.limit_down is not None and price <= bar.limit_down)
        quantity = min(command.quantity, self._budgets[bar.symbol])
        if limited or unmarketable or quantity <= 0:
            yield self._cancel(command, clock, "no fill at the bar")
            return
        yield self._report(command, ExecutionReportKind.PLACED, clock)
        yield self._report(
            command,
            ExecutionReportKind.FILL,
            clock,
            price=price,
            quantity=quantity,
            trading_day=bar.trading_date,
        )
        self._budgets[bar.symbol] -= quantity
        if quantity < command.quantity:
            yield self._cancel(command, clock, "participation")
        else:
            self._fill_clock[command.order_id] = clock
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
