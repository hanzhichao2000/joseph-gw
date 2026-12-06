from collections.abc import Iterator
from typing import Protocol, runtime_checkable

from joseph_api.execution import ExecutionReport, OrderCommand

GATEWAY_ENTRY_POINT_GROUP = "joseph_trading_gw.gateways"


@runtime_checkable
class GatewayPlugin(Protocol):
    gateway_id: str

    def submit(self, command: OrderCommand) -> None: ...

    def cancel(self, order_id: str) -> None: ...

    def poll(self) -> Iterator[ExecutionReport]: ...


@runtime_checkable
class GatewaySession(Protocol):
    def submit(self, command: OrderCommand) -> None: ...

    def cancel(self, order_id: str) -> None: ...

    def reports(self) -> Iterator[ExecutionReport]: ...
