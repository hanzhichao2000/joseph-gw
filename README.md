# joseph-gw

Trading gateway for the joseph-* family: a plugin host plus gateway plugins. The order owner
submits order commands to a gateway session and receives execution reports. A plugin (bar fills,
tick fills or a venue) is discovered by entry point and never sees the order owner, the host or
the account.

Status: scaffold. The public contract will be `contracts/trading-gateway-protocol.md` in
[joseph-docs-public](https://github.com/hanzhichao2000/joseph-docs-public).
