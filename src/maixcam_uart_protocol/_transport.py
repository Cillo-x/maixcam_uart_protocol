from __future__ import annotations

import time

from ._constants import FLAGS
from ._protocol import MSG, Protocol, encode


class UARTTransport:
    """UART communication with a MaixCam device using the MaixCDK protocol.

    Usage::

        transport = UARTTransport("/dev/serial0", baudrate=115200)
        transport.open()

        # Send a request
        transport.send_request(0x01, b"hello")
        reply = transport.receive(timeout=1.0)

        transport.close()

    Or as a context manager::

        with UARTTransport("/dev/serial0") as t:
            t.send_request(0xF9)  # APP_LIST
            msg = t.receive(timeout=2.0)
    """

    def __init__(
        self,
        port: str,
        baudrate: int = 115200,
        timeout: float = 0.1,
        buff_size: int = 4096,
        **serial_kwargs,
    ):
        self._port = port
        self._baudrate = baudrate
        self._timeout = timeout
        self._serial_kwargs = serial_kwargs
        self._serial = None
        self._protocol = Protocol(buff_size)

    @property
    def is_open(self) -> bool:
        return self._serial is not None and self._serial.is_open

    def open(self) -> None:
        """Open the serial port."""
        if self.is_open:
            return
        import serial
        self._serial = serial.Serial(
            port=self._port,
            baudrate=self._baudrate,
            timeout=self._timeout,
            **self._serial_kwargs,
        )

    def close(self) -> None:
        if self._serial and self._serial.is_open:
            self._serial.close()
        self._serial = None

    def __enter__(self) -> UARTTransport:
        self.open()
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def send_raw(self, data: bytes) -> int:
        """Send raw bytes over UART. Returns number of bytes written."""
        if not self.is_open:
            raise RuntimeError("UART port not open")
        return self._serial.write(data)

    def send_request(self, cmd: int, body: bytes = b"") -> int:
        """Encode and send a request frame."""
        frame = encode(cmd, FLAGS.FLAG_REQ, body)
        return self.send_raw(frame)

    def send_response_ok(self, cmd: int, body: bytes = b"") -> int:
        """Encode and send a success response."""
        frame = encode(cmd, FLAGS.FLAG_RESP | FLAGS.FLAG_RESP_OK, body)
        return self.send_raw(frame)

    def send_response_err(self, cmd: int, code: int, msg: str = "") -> int:
        """Encode and send an error response."""
        frame = encode(cmd, FLAGS.FLAG_RESP | FLAGS.FLAG_RESP_ERR,
                       msg.encode(), code=code)
        return self.send_raw(frame)

    def send_report(self, cmd: int, body: bytes = b"") -> int:
        """Encode and send a report frame."""
        frame = encode(cmd, FLAGS.FLAG_RESP | FLAGS.FLAG_RESP_OK | FLAGS.FLAG_REPORT, body)
        return self.send_raw(frame)

    def receive(self, timeout: float | None = None) -> MSG | None:
        """Read from UART until a complete frame is decoded or timeout.

        Args:
            timeout: Max seconds to wait. Defaults to serial port timeout if None.

        Returns:
            Decoded MSG, or None if no complete frame arrived within timeout.
        """
        if not self.is_open:
            raise RuntimeError("UART port not open")

        deadline = time.monotonic() + (timeout if timeout is not None else self._timeout)

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None

            self._serial.timeout = min(remaining, 0.05)
            data = self._serial.read(self._serial.in_waiting or 1)
            if data:
                msg = self._protocol.decode(data)
                if msg is not None:
                    return msg
