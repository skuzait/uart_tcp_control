# uart-tcp-control

[![PyPI](https://img.shields.io/pypi/v/uart-tcp-control)](https://pypi.org/project/uart-tcp-control/)
![Python](https://img.shields.io/pypi/pyversions/uart-tcp-control)
![License](https://img.shields.io/pypi/l/uart-tcp-control)

Python client library for the [`uart_tcp_control` ESPHome component](https://github.com/skuzait/esphome-uart_tcp_control).

The ESPHome component exposes a raw UART-over-TCP data port and an optional control port for runtime UART framing changes. This package wraps both ports in a small stdlib-only client with a pyserial-like API.

## Install

```bash
python -m pip install uart-tcp-control
```

Python 3.11+ is required. There are no runtime dependencies outside the standard library.

## Usage

```python
from uart_tcp_control import UartTcpControl

with UartTcpControl(
    "192.168.10.21",
    data_port=8888,
    control_port=8889,       # optional
    baudrate=2400,
    parity="E",
    timeout=1.0,
) as meter:
    meter.parity = "N"       # SET 2400 8 N 1
    meter.write(b"\x55" * 512)
    meter.flush()            # FLUSH barrier
    meter.parity = "E"
    meter.write(b"\x10\x5b\xfe\x59\x16")
    frame = meter.read(64)
```

`control_port` is optional. Without it the client is a raw data client: `parity`/`baudrate` changes raise `UartTcpControlError` and `flush()` is a no-op.

Available methods and properties:

- `read(size=1)` / `write(data)`
- `flush()` — sends `FLUSH` and waits for `OK FLUSHED`
- `reset_input_buffer()` — sends `DRAIN` plus drains the local socket
- `parity`, `baudrate`, `data_bits`, `stop_bits`
- `set_framing(...)`, `reset_defaults()`
- `ping()`, `status()`
- context manager support and `close()`

The ESPHome component supports `role: server` and `role: client`; this client connects to the configured `port` (and optional `control_port`) when the component is used as a server.

See the ESPHome component documentation for the control protocol:
https://github.com/skuzait/esphome-uart_tcp_control/blob/main/docs/control-port.md

## Development

```bash
python -m pip install -e .
python -m pytest -q
ruff check .
```

Release builds use `python -m build` and `twine check dist/*`.

## License

MIT
