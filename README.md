# joseph-trading-gw

A trading gateway host with no fill logic. The order owner calls a checked `GatewaySession`;
the session dispatches to exactly one `GatewayPlugin`, discovered by entry point. Plugins carry
orders and reports; the owner retains order state, positions, and accounting.

```python
from joseph_trading_gw import open_session

session = open_session(gateway_name, **run_inputs)
session.submit(order_command)
for report in session.reports():
    handle_report(report)
```

The caller supplies the gateway name, construction inputs, command and report handler. The public
contract is `contracts/trading-gateway-protocol.md` in `joseph-docs-public`.

The `joseph-trading-gw-bar` workspace plugin supplies `gw-bar` for bar-based execution. Its `same_close`
timing fills at the decision bar's close (look-ahead-sensitive); `next_open` holds an order until
the next eligible bar, including across a session boundary. Bars and window end are construction
inputs via an owner-controlled feed: the owner pushes the bars of one moment together and polls
after them; orders still held at the window end are cancelled with `window end`.
An order may name the orders that must fill first; it is placed only once they have filled at or
before its own bar, and until then it is not placed and holds no share of the bar's participation
budget.
