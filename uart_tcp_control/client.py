"""Python client for the ESPHome uart_tcp_control component."""

from __future__ import annotations

import socket
import time
from typing import Self

__all__ = [
    "UartTcpControl",
    "UartTcpControlError",
    "UartTcpControlProtocolError",
    "UartTcpControlTimeout",
]


class UartTcpControlError(Exception):
    """Base client error."""


class UartTcpControlProtocolError(UartTcpControlError):
    """The control port returned an error or an unexpected response."""


class UartTcpControlTimeout(UartTcpControlError):
    """A socket or control-port operation timed out."""


_PARITY_MAP = {
    "N": "N",
    "NONE": "N",
    "E": "E",
    "EVEN": "E",
    "O": "O",
    "ODD": "O",
}
_PARITY_NAMES = {"N": "NONE", "E": "EVEN", "O": "ODD"}


def _normalize_parity(value: str) -> str:
    try:
        return _PARITY_MAP[str(value).strip().upper()]
    except KeyError as exc:
        raise ValueError("parity must be N, E, O, NONE, EVEN or ODD") from exc


def _validate_framing(
    baudrate: int, data_bits: int, parity: str, stop_bits: int
) -> tuple[int, int, str, int]:
    if not 1 <= int(baudrate) <= 4_000_000:
        raise ValueError("baudrate must be between 1 and 4000000")
    if not 5 <= int(data_bits) <= 8:
        raise ValueError("data_bits must be between 5 and 8")
    if int(stop_bits) not in (1, 2):
        raise ValueError("stop_bits must be 1 or 2")
    return int(baudrate), int(data_bits), _normalize_parity(parity), int(stop_bits)


class UartTcpControl:
    """Raw UART-over-TCP data port plus optional control port.

    The data connection is a raw byte stream. If ``control_port`` is set, the
    client also maintains the line-oriented control connection and uses it for
    framing changes, ``flush()``, ``reset_input_buffer()`` and status queries.
    """

    def __init__(
        self,
        host: str,
        data_port: int,
        control_port: int | None = None,
        *,
        baudrate: int = 2400,
        data_bits: int = 8,
        parity: str = "E",
        stop_bits: int = 1,
        timeout: float = 1.0,
        connect_timeout: float = 3.0,
        control_timeout: float = 15.0,
    ) -> None:
        self.host = host
        self.data_port = int(data_port)
        self.control_port = None if control_port is None else int(control_port)
        (
            self._baudrate,
            self._data_bits,
            self._parity,
            self._stop_bits,
        ) = _validate_framing(baudrate, data_bits, parity, stop_bits)
        if timeout <= 0:
            raise ValueError("timeout must be > 0")
        if connect_timeout <= 0:
            raise ValueError("connect_timeout must be > 0")
        if control_timeout <= 0:
            raise ValueError("control_timeout must be > 0")
        self.timeout = float(timeout)
        self.connect_timeout = float(connect_timeout)
        self.control_timeout = float(control_timeout)
        self._data: socket.socket | None = None
        self._control: socket.socket | None = None
        self._control_buf = bytearray()

    @property
    def is_open(self) -> bool:
        return self._data is not None

    @property
    def baudrate(self) -> int:
        return self._baudrate

    @baudrate.setter
    def baudrate(self, value: int) -> None:
        self.set_framing(value, self._data_bits, self._parity, self._stop_bits)

    @property
    def data_bits(self) -> int:
        return self._data_bits

    @property
    def parity(self) -> str:
        return self._parity

    @parity.setter
    def parity(self, value: str) -> None:
        self.set_framing(self._baudrate, self._data_bits, value, self._stop_bits)

    @property
    def stop_bits(self) -> int:
        return self._stop_bits

    def open(self) -> None:
        if self._data is not None:
            return
        data = socket.create_connection(
            (self.host, self.data_port), timeout=self.connect_timeout
        )
        data.settimeout(self.timeout)
        data.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._data = data
        try:
            if self.control_port is not None:
                ctl = socket.create_connection(
                    (self.host, self.control_port), timeout=self.connect_timeout
                )
                ctl.settimeout(self.control_timeout)
                ctl.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._control = ctl
                self._control_buf.clear()
                self._apply_status(self.status())
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        for sock in (self._control, self._data):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        self._control = None
        self._data = None
        self._control_buf.clear()

    def __enter__(self) -> Self:
        self.open()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _require_open(self) -> socket.socket:
        if self._data is None:
            raise UartTcpControlError("client is not open")
        return self._data

    def _require_control(self) -> socket.socket:
        if self._control is None:
            if self.control_port is None:
                raise UartTcpControlError("control_port is required")
            raise UartTcpControlError("control connection is not open")
        return self._control

    def _read_control_line(self) -> str:
        ctl = self._require_control()
        while b"\n" not in self._control_buf:
            try:
                chunk = ctl.recv(256)
            except TimeoutError as exc:
                raise UartTcpControlTimeout("control response timed out") from exc
            except OSError as exc:
                raise UartTcpControlError(f"control receive failed: {exc}") from exc
            if not chunk:
                raise UartTcpControlError("control connection closed")
            self._control_buf.extend(chunk)
        raw, _, rest = self._control_buf.partition(b"\n")
        self._control_buf = bytearray(rest)
        return raw.rstrip(b"\r").decode("ascii", "replace")

    def _command(self, command: str) -> str:
        ctl = self._require_control()
        try:
            ctl.sendall((command + "\n").encode("ascii"))
        except TimeoutError as exc:
            raise UartTcpControlTimeout(f"control send timed out: {command}") from exc
        except OSError as exc:
            raise UartTcpControlError(f"control send failed: {exc}") from exc
        line = self._read_control_line()
        if not line.startswith("OK"):
            raise UartTcpControlProtocolError(line)
        return line

    @staticmethod
    def _parse_status(line: str) -> dict[str, str]:
        if not line.startswith("OK"):
            raise UartTcpControlProtocolError(line)
        result: dict[str, str] = {}
        for token in line.split()[1:]:
            if "=" in token:
                key, value = token.split("=", 1)
                result[key] = value
        return result

    def _apply_status(self, status: dict[str, str]) -> None:
        if "baud" in status:
            self._baudrate = int(status["baud"])
        if "data" in status:
            self._data_bits = int(status["data"])
        if "parity" in status:
            self._parity = _normalize_parity(status["parity"])
        if "stop" in status:
            self._stop_bits = int(status["stop"])

    def ping(self) -> bool:
        """Return True when the ESP/control port answers PING."""
        return self._command("PING") == "OK PONG"

    def status(self) -> dict[str, str]:
        """Return the parsed STATUS key/value response."""
        return self._parse_status(self._command("STATUS"))

    def set_framing(
        self, baudrate: int, data_bits: int, parity: str, stop_bits: int
    ) -> None:
        baud, bits, par, stop = _validate_framing(baudrate, data_bits, parity, stop_bits)
        self._require_control()
        self._command(f"SET {baud} {bits} {par} {stop}")
        self._baudrate, self._data_bits, self._parity, self._stop_bits = (
            baud,
            bits,
            par,
            stop,
        )

    def read(self, size: int = 1) -> bytes:
        """Read up to size bytes, returning b'' on timeout."""
        sock = self._require_open()
        if size <= 0:
            return b""
        deadline = time.monotonic() + self.timeout
        out = bytearray()
        try:
            while len(out) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                sock.settimeout(remaining)
                try:
                    chunk = sock.recv(size - len(out))
                except TimeoutError:
                    break
                except OSError as exc:
                    raise UartTcpControlError(f"data receive failed: {exc}") from exc
                if not chunk:
                    raise UartTcpControlError("data connection closed")
                out.extend(chunk)
        finally:
            try:
                sock.settimeout(self.timeout)
            except OSError:
                pass
        return bytes(out)

    def write(self, data: bytes | bytearray | memoryview) -> int:
        sock = self._require_open()
        raw = bytes(data)
        try:
            sock.sendall(raw)
        except TimeoutError as exc:
            raise UartTcpControlTimeout("data write timed out") from exc
        except OSError as exc:
            raise UartTcpControlError(f"data write failed: {exc}") from exc
        return len(raw)

    def flush(self) -> None:
        """Wait for bytes on the data port to leave the remote UART.

        Without a control port this is a no-op because there is no remote
        barrier; ``sendall`` has already queued the bytes on the data socket.
        """
        if self.control_port is None:
            return
        self._command("FLUSH")

    def reset_input_buffer(self) -> None:
        """Discard remote UART RX bytes and locally buffered data bytes."""
        sock = self._require_open()
        if self.control_port is not None:
            self._command("DRAIN")
        try:
            sock.setblocking(False)
            while True:
                try:
                    chunk = sock.recv(4096)
                except BlockingIOError:
                    break
                if not chunk:
                    break
        finally:
            try:
                sock.settimeout(self.timeout)
            except OSError:
                pass

    def reset_defaults(self) -> None:
        """Restore the YAML UART defaults via the RESET control command."""
        self._require_control()
        line = self._command("RESET")
        values = self._parse_status(line)
        if "baud" in values and "data" in values and "parity" in values and "stop" in values:
            self._apply_status(values)
