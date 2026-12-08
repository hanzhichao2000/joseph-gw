from collections.abc import Callable, Iterator
from datetime import date, datetime
from importlib.metadata import entry_points
from typing import Any, cast

from joseph_api.execution import ExecutionReport, OrderCommand

from joseph_trading_gw.protocols import GATEWAY_ENTRY_POINT_GROUP, GatewayPlugin, GatewaySession


class GatewayError(Exception):
    pass


GatewayFactory = Callable[..., GatewayPlugin]


def discover_gateways() -> dict[str, GatewayFactory]:
    entries = list(entry_points(group=GATEWAY_ENTRY_POINT_GROUP))
    names = [entry.name for entry in entries]
    if len(names) != len(set(names)):
        raise GatewayError("duplicate gateway entry point names: " + ", ".join(sorted(names)))
    factories = {}
    for entry in entries:
        factory = entry.load()
        if not callable(factory):
            raise GatewayError(f"gateway entry point {entry.name!r} is not callable")
        factories[entry.name] = cast(GatewayFactory, factory)
    return factories


def open_session(name: str, **inputs: Any) -> GatewaySession:
    factories = discover_gateways()
    if name not in factories:
        raise GatewayError(f"unknown gateway {name!r}; installed ids: {sorted(factories)}")
    plugin = factories[name](**inputs)
    if not isinstance(plugin, GatewayPlugin):
        raise GatewayError(f"gateway {name!r} does not implement GatewayPlugin")
    return _Session(plugin)


class _Session:
    def __init__(self, plugin: GatewayPlugin) -> None:
        self._plugin = plugin
        self._orders: set[str] = set()
        self._clocks: dict[str, datetime] = {}

    def submit(self, command: OrderCommand) -> None:
        missing = set(command.after) - self._orders
        if missing:
            raise GatewayError(f"unknown dependencies: {sorted(missing)}")
        if command.order_id in self._orders:
            raise GatewayError(f"duplicate order {command.order_id!r}")
        self._plugin.submit(command)
        self._orders.add(command.order_id)
        self._clocks[command.order_id] = command.as_of

    def cancel(self, order_id: str) -> None:
        if order_id not in self._orders:
            raise GatewayError(f"unknown order {order_id!r}")
        self._plugin.cancel(order_id)

    def estimate_opening_fee(
        self, *, symbol: str, trading_day: date, at: datetime, price: float, quantity: float
    ) -> float | None:
        estimator = getattr(self._plugin, "estimate_opening_fee", None)
        if estimator is None:
            return None
        result = estimator(
            symbol=symbol, trading_day=trading_day, at=at, price=price, quantity=quantity
        )
        return float(result) if result is not None else None

    def reports(self) -> Iterator[ExecutionReport]:
        for report in self._plugin.poll():
            if report.order_id not in self._orders:
                raise GatewayError(
                    f"report {report.report_id!r} names unknown order {report.order_id!r}"
                )
            if report.gateway_id != self._plugin.gateway_id:
                raise GatewayError(
                    f"report {report.report_id!r} has foreign gateway {report.gateway_id!r}"
                )
            previous = self._clocks.get(report.order_id)
            if previous is not None and report.venue_clock < previous:
                raise GatewayError(f"report {report.report_id!r} has a backwards venue clock")
            self._clocks[report.order_id] = report.venue_clock
            yield report
