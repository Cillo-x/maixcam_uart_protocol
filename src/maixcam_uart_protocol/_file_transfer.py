"""File transfer protocol over MaixCam UART.

Single-command design: all transfer frames use ``CMD_FILE_TRANSFER`` (0x10),
with a sub-type byte at the start of the body to distinguish frame roles.

Body layout per type::

    START:  [type=0x01] [filename_len(2B LE)] [filename] [total_chunks(2B LE)] [chunk_size(2B LE)]
    CHUNK:  [type=0x02] [index(2B LE)] [payload]
    END:    [type=0x03] [total_bytes(4B LE)] [crc32(4B LE)]
    ACK:    [type=0x04] [index(2B LE)]
    ERROR:  [type=0x05] [code(1B)] [msg_len(2B LE)] [msg]

Flow::

    Sender                                    Receiver
      START  ──────────────────────────────>
                                                ACK (index=0)
             <──────────────────────────────
      CHUNK 0 ──────────────────────────────>
                                                ACK (index=0)
             <──────────────────────────────
      CHUNK 1 ──────────────────────────────>
                                                ACK (index=1)
             <──────────────────────────────
      ...
      END    ──────────────────────────────>
                                                ACK (index=total)
             <──────────────────────────────
"""

from __future__ import annotations

import binascii
import enum
import struct
import time
from typing import Protocol as TypingProtocol

from ._constants import CMD, FLAGS
from ._protocol import MSG, encode

# ---------------------------------------------------------------------------
# Sub-type constants
# ---------------------------------------------------------------------------


class FT(enum.IntEnum):
    """File-transfer sub-types (first byte of body)."""

    START = 0x01
    CHUNK = 0x02
    END = 0x03
    ACK = 0x04
    ERROR = 0x05


# Max retries per chunk before giving up
DEFAULT_MAX_RETRIES = 5
DEFAULT_CHUNK_SIZE = 512


# ---------------------------------------------------------------------------
# Transport interface
# ---------------------------------------------------------------------------


class TransportLike(TypingProtocol):
    """Minimal transport interface needed by FileTransfer."""

    def send_request(self, cmd: int, body: bytes = b"") -> int: ...
    def receive(self, timeout: float | None = None) -> MSG | None: ...


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _crc32(data: bytes) -> int:
    return binascii.crc32(data) & 0xFFFFFFFF


def _pack_start(filename: str, total_chunks: int, chunk_size: int) -> bytes:
    fb = filename.encode()
    return struct.pack("<BH", FT.START, len(fb)) + fb + struct.pack("<HH", total_chunks, chunk_size)


def _pack_chunk(index: int, payload: bytes) -> bytes:
    return struct.pack("<BH", FT.CHUNK, index) + payload


def _pack_end(total_bytes: int, crc: int) -> bytes:
    return struct.pack("<BII", FT.END, total_bytes, crc)


def _pack_ack(index: int) -> bytes:
    return struct.pack("<BH", FT.ACK, index)


def _pack_error(code: int, msg: str) -> bytes:
    mb = msg.encode()
    return struct.pack("<BBH", FT.ERROR, code, len(mb)) + mb


# ---------------------------------------------------------------------------
# FileTransfer
# ---------------------------------------------------------------------------


class FileTransfer:
    """Reliable file transfer over the MaixCam UART protocol.

    Parameters
    ----------
    transport:
        An object with ``send_request(cmd, body)`` and ``receive(timeout)``,
        e.g. an :class:`~maixcam_uart_protocol.UARTTransport` instance.
    chunk_size:
        Payload bytes per chunk (excludes protocol framing overhead).
    max_retries:
        Times to re-send a chunk when no ACK is received before timeout.
    """

    def __init__(
        self,
        transport: TransportLike,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ):
        self._transport = transport
        self._chunk_size = max(chunk_size, 32)
        self._max_retries = max_retries

    # -- public API ----------------------------------------------------------

    def send_file(
        self,
        filename: str,
        data: bytes,
        timeout: float = 10.0,
    ) -> bool:
        """Send a file to the peer in chunks with ACK flow control.

        Returns ``True`` on success, ``False`` on timeout or peer error.
        """
        total = self._chunk_count(data)
        return self._run(
            filename, data, total, timeout,
        )

    def receive_file(self, timeout: float = 60.0) -> tuple[str, bytes] | None:
        """Receive a file from the peer.

        Blocks until ``END`` is received or timeout expires.
        Returns ``(filename, data)`` or ``None`` on failure.
        """
        return self._recv_file(timeout)

    # -- sender --------------------------------------------------------------

    def _chunk_count(self, data: bytes) -> int:
        return max((len(data) + self._chunk_size - 1) // self._chunk_size, 1)

    def _run(self, filename: str, data: bytes, total: int, timeout: float) -> bool:
        # START (ACK index = 0xFFFF to distinguish from chunk ACKs)
        start = _pack_start(filename, total, self._chunk_size)
        if not self._send_and_wait_ack(CMD.CMD_FILE_TRANSFER, start, 0xFFFF, timeout):
            return False

        # CHUNKs
        for i in range(total):
            offset = i * self._chunk_size
            payload = data[offset:offset + self._chunk_size]
            if not self._send_and_wait_ack(
                CMD.CMD_FILE_TRANSFER, _pack_chunk(i, payload), i, timeout
            ):
                return False

        # END
        end = _pack_end(len(data), _crc32(data))
        ok, ack = self._send_and_wait_ack_raw(
            CMD.CMD_FILE_TRANSFER, end, total, timeout
        )
        return ok

    def _send_and_wait_ack(
        self, cmd: int, body: bytes, expected_idx: int, timeout: float
    ) -> bool:
        ok, _ = self._send_and_wait_ack_raw(cmd, body, expected_idx, timeout)
        return ok

    def _send_and_wait_ack_raw(
        self, cmd: int, body: bytes, expected_idx: int, timeout: float
    ) -> tuple[bool, MSG | None]:
        for _ in range(self._max_retries):
            self._transport.send_request(cmd, body)
            msg = self._transport.receive(timeout)
            if msg is None:
                continue  # timeout → retry

            # Parse ACK/ERROR
            ft, index = self._parse_ack(msg)

            if ft == FT.ERROR:
                err_code = msg.body[1] if len(msg.body) > 1 else 0
                err_msg = ""
                if len(msg.body) > 4:
                    msg_len = struct.unpack_from("<H", msg.body, 2)[0]
                    err_msg = bytes(msg.body[4:4 + msg_len]).decode(errors="replace")
                print(f"[FileTransfer] Peer error: code={err_code} msg={err_msg}")
                return False, msg

            if ft == FT.ACK and index == expected_idx:
                return True, msg

            # Unexpected frame — ignore and retry
        return False, None

    @staticmethod
    def _parse_ack(msg: MSG) -> tuple[int | None, int | None]:
        """Return (ft_type, index) from an ACK/ERROR frame body."""
        if len(msg.body) < 3:
            return None, None
        ft = msg.body[0]
        index = struct.unpack_from("<H", msg.body, 1)[0]
        if ft in (FT.ACK, FT.ERROR):
            return ft, index
        return None, None

    # -- receiver ------------------------------------------------------------

    def _recv_file(self, timeout: float) -> tuple[str, bytes] | None:
        state = _RxState()
        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            msg = self._transport.receive(remaining)
            if msg is None:
                return None

            if msg.cmd != CMD.CMD_FILE_TRANSFER:
                continue

            if len(msg.body) < 1:
                continue

            ft = msg.body[0]

            if ft == FT.START:
                state = _RxState()
                ok = self._rx_start(state, msg)
                if ok:
                    self._ack(state, 0xFFFF)
                else:
                    self._err(state, 1, "Bad START frame")
            elif ft == FT.CHUNK:
                self._rx_chunk(state, msg)
            elif ft == FT.END:
                self._rx_end(state, msg)
                if state.crc_ok:
                    self._ack(state, state.total_chunks)
                    return state.filename, bytes(state.buffer)
                else:
                    self._err(state, 2, "CRC mismatch")
                    return None
            elif ft == FT.ERROR:
                # Sender aborted
                return None

        return None

    def _rx_start(self, state: _RxState, msg: MSG) -> bool:
        try:
            fb_len = struct.unpack_from("<H", msg.body, 1)[0]
            filename = bytes(msg.body[3:3 + fb_len]).decode()
            offset = 3 + fb_len
            total_chunks, chunk_size = struct.unpack_from("<HH", msg.body, offset)
        except (struct.error, UnicodeDecodeError):
            return False
        if total_chunks <= 0 or chunk_size <= 0:
            return False
        state.filename = filename
        state.total_chunks = total_chunks
        state.chunk_size = chunk_size
        state.buffer = bytearray()
        state.seen_chunks = set()
        state.crc_ok = False
        return True

    def _rx_chunk(self, state: _RxState, msg: MSG) -> None:
        try:
            index = struct.unpack_from("<H", msg.body, 1)[0]
            payload = bytes(msg.body[3:])
        except struct.error:
            return
        if index in state.seen_chunks:
            self._ack(state, index)
            return
        if index != state.next_index:
            # Out of order — ignore (could buffer, but keep it simple)
            return
        state.buffer.extend(payload)
        state.seen_chunks.add(index)
        state.next_index += 1
        self._ack(state, index)

    def _rx_end(self, state: _RxState, msg: MSG) -> None:
        try:
            total_bytes, crc = struct.unpack_from("<II", msg.body, 1)
        except struct.error:
            return
        expected = _crc32(bytes(state.buffer))
        state.crc_ok = (crc == expected and total_bytes == len(state.buffer))

    def _ack(self, state: _RxState, index: int) -> None:
        ack = encode(CMD.CMD_FILE_TRANSFER, FLAGS.FLAG_REQ, _pack_ack(index))
        if hasattr(self._transport, "send_raw"):
            self._transport.send_raw(ack)

    def _err(self, state: _RxState, code: int, msg: str) -> None:
        err = encode(CMD.CMD_FILE_TRANSFER, FLAGS.FLAG_REQ, _pack_error(code, msg))
        if hasattr(self._transport, "send_raw"):
            self._transport.send_raw(err)


# ---------------------------------------------------------------------------
# Internal receiver state
# ---------------------------------------------------------------------------


class _RxState:
    def __init__(self):
        self.filename: str = ""
        self.total_chunks: int = 0
        self.chunk_size: int = 0
        self.buffer: bytearray = bytearray()
        self.seen_chunks: set[int] = set()
        self.next_index: int = 0
        self.crc_ok: bool = False
