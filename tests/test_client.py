"""Tests for the Python uart_tcp_control client using a tiny mock ESP."""

from __future__ import annotations

import socket
import threading
import time

from uart_tcp_control import (
    UartTcpControl,
    UartTcpControlError,
    UartTcpControlProtocolError,
)


class MockEsp:
    """Two local TCP listeners emulating the ESP data/control ports."""

    def __init__(self, *, with_control: bool = True, auto_reply: bytes | None = None):
        self.with_control = with_control
        self.auto_reply = auto_reply
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._conns: list[socket.socket] = []
        self.received = bytearray()
        self.commands: list[str] = []
        self.framing = {"baud": "2400", "data": "8", "parity": "EVEN", "stop": "1"}

        self.data_listener = self._listen()
        self.data_port = self.data_listener.getsockname()[1]
        self._start_accept(self.data_listener, self._data_client)

        self.control_listener: socket.socket | None = None
        self.control_port: int | None = None
        if with_control:
            self.control_listener = self._listen()
            self.control_port = self.control_listener.getsockname()[1]
            self._start_accept(self.control_listener, self._control_client)

    @staticmethod
    def _listen() -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        sock.settimeout(0.1)
        return sock

    def _start_accept(self, listener: socket.socket, target) -> None:
        thread = threading.Thread(
            target=self._accept_loop, args=(listener, target), daemon=True
        )
        thread.start()
        self._threads.append(thread)

    def _accept_loop(self, listener: socket.socket, target) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            conn.settimeout(0.1)
            with self._lock:
                self._conns.append(conn)
            target(conn)

    def _data_client(self, conn: socket.socket) -> None:
        while not self._stop.is_set():
            try:
                chunk = conn.recv(1024)
            except TimeoutError:
                continue
            except OSError:
                break
            if not chunk:
                break
            with self._lock:
                self.received.extend(chunk)
            if self.auto_reply:
                conn.sendall(self.auto_reply)

    def _control_client(self, conn: socket.socket) -> None:
        buf = bytearray()
        while not self._stop.is_set():
            try:
                chunk = conn.recv(1024)
            except TimeoutError:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf.extend(chunk)
            while b"\n" in buf:
                raw, _, rest = buf.partition(b"\n")
                buf = bytearray(rest)
                command = raw.rstrip(b"\r").decode("ascii", "replace")
                with self._lock:
                    self.commands.append(command)
                conn.sendall((self._handle_control(command) + "\n").encode("ascii"))

    def _handle_control(self, command: str) -> str:
        parts = command.split()
        if not parts:
            return "ERR UNKNOWN_COMMAND"
        cmd = parts[0].upper()
        if cmd == "PING":
            return "OK PONG"
        if cmd in ("STATUS", "GET"):
            with self._lock:
                f = dict(self.framing)
            return (
                "OK "
                f"baud={f['baud']} data={f['data']} parity={f['parity']} stop={f['stop']} "
                "data_client=1 control_client=1 uart_to_tcp=0 tcp_to_uart=0 "
                "last_uart_rx_age_ms=-1 last_uart_tx_age_ms=-1 "
                "data_disconnects=0 control_disconnects=0"
            )
        if cmd == "SET":
            if len(parts) != 5:
                return "ERR USAGE"
            parity = parts[3].upper()
            parity = {"N": "NONE", "NONE": "NONE", "E": "EVEN", "EVEN": "EVEN",
                      "O": "ODD", "ODD": "ODD"}.get(parity, parity)
            with self._lock:
                self.framing = {
                    "baud": parts[1],
                    "data": parts[2],
                    "parity": parity,
                    "stop": parts[4],
                }
            return (
                f"OK SET baud={parts[1]} data={parts[2]} parity={parity} stop={parts[4]}"
            )
        if cmd == "FLUSH":
            return "OK FLUSHED"
        if cmd == "DRAIN":
            return "OK DRAINED=0"
        if cmd == "RESET":
            with self._lock:
                self.framing = {"baud": "2400", "data": "8", "parity": "EVEN", "stop": "1"}
                f = dict(self.framing)
            return (
                f"OK RESET baud={f['baud']} data={f['data']} "
                f"parity={f['parity']} stop={f['stop']}"
            )
        return "ERR UNKNOWN_COMMAND"

    def wait_for_data(self, expected: bytes, timeout: float = 1.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if bytes(self.received) == expected:
                    return True
            time.sleep(0.01)
        return False

    def close(self) -> None:
        self._stop.set()
        targets = [self.data_listener]
        if self.control_listener is not None:
            targets.append(self.control_listener)
        with self._lock:
            targets.extend(self._conns)
            self._conns.clear()
        for sock in targets:
            try:
                sock.close()
            except OSError:
                pass
        for thread in self._threads:
            thread.join(timeout=1.0)


def test_control_sequence_and_framing() -> None:
    server = MockEsp()
    try:
        client = UartTcpControl(
            "127.0.0.1",
            server.data_port,
            server.control_port,
            timeout=0.2,
        )
        with client:
            assert client.is_open
            assert client.baudrate == 2400
            assert client.parity == "E"
            assert client.ping() is True

            client.parity = "N"
            assert client.parity == "N"
            client.write(b"\x55" * 8)
            client.flush()
            client.reset_input_buffer()
            client.reset_defaults()
            assert client.parity == "E"
            status = client.status()
            assert status["baud"] == "2400"

        assert server.wait_for_data(b"\x55" * 8)
        assert "PING" in server.commands
        assert "SET 2400 8 N 1" in server.commands
        assert "FLUSH" in server.commands
        assert "DRAIN" in server.commands
        assert "RESET" in server.commands
    finally:
        server.close()


def test_read_response_and_timeout() -> None:
    server = MockEsp(with_control=False, auto_reply=b"REPLY")
    try:
        client = UartTcpControl(
            "127.0.0.1",
            server.data_port,
            control_port=None,
            timeout=0.5,
        )
        with client:
            assert client.write(b"REQ") == 3
            assert client.read(5) == b"REPLY"
            assert client.read(1) == b""
            client.flush()  # no control port: no-op
            client.reset_input_buffer()
    finally:
        server.close()


def test_control_required_for_framing() -> None:
    server = MockEsp(with_control=False)
    try:
        client = UartTcpControl(
            "127.0.0.1",
            server.data_port,
            control_port=None,
            timeout=0.2,
        )
        with client:
            try:
                client.parity = "N"
            except UartTcpControlError:
                pass
            else:
                raise AssertionError("parity change should require control_port")
    finally:
        server.close()


def test_bad_control_response_is_reported() -> None:
    class BadServer(MockEsp):
        def _handle_control(self, command: str) -> str:
            if command.upper() == "STATUS":
                return "OK baud=2400 data=8 parity=EVEN stop=1"
            return "ERR TEST_ERROR"

    server = BadServer()
    try:
        with UartTcpControl(
            "127.0.0.1", server.data_port, server.control_port, timeout=0.2
        ) as client:
            try:
                client.flush()
            except UartTcpControlProtocolError as exc:
                assert "ERR TEST_ERROR" in str(exc)
            else:
                raise AssertionError("expected ProtocolError")
    finally:
        server.close()
