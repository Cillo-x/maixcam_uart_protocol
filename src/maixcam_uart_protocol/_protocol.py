from __future__ import annotations

import struct
from dataclasses import dataclass, field

from ._constants import (
    CRC16_IBM_TABLE,
    FLAGS,
    HEADER,
    MIN_FRAME_SIZE,
    PROTOCOL_VERSION,
)


def crc16_ibm(data: bytes | bytearray | memoryview) -> int:
    """CRC16-IBM (Modbus) using lookup table."""
    crc = 0x0000
    table = CRC16_IBM_TABLE
    for byte in data:
        crc = (crc >> 8) ^ table[(crc ^ byte) & 0xFF]
    return crc


def _crc16_ibm_slow(data: bytes) -> int:
    """Bitwise CRC16-IBM — matches C++ reference exactly. For verification."""
    crc = 0x0000
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc


@dataclass
class MSG:
    """Decoded protocol message."""

    cmd: int
    flags: int = FLAGS.FLAG_REQ
    body: bytes = field(default_factory=bytes)
    version: int = PROTOCOL_VERSION

    @property
    def is_resp(self) -> bool:
        return bool(self.flags & FLAGS.FLAG_IS_RESP_MASK)

    @property
    def is_req(self) -> bool:
        return not self.is_resp

    @property
    def is_report(self) -> bool:
        return bool(self.flags & FLAGS.FLAG_REPORT_MASK)

    @property
    def resp_ok(self) -> bool:
        return bool(self.flags & FLAGS.FLAG_RESP_OK_MASK)

    def encode_resp_ok(self, body: bytes = b"") -> bytes:
        """Encode a success response for this message's CMD."""
        return encode(self.cmd, FLAGS.FLAG_RESP | FLAGS.FLAG_RESP_OK, body)

    def encode_resp_err(self, code: int, msg: str = "") -> bytes:
        """Encode an error response for this message's CMD."""
        return encode(self.cmd, FLAGS.FLAG_RESP | FLAGS.FLAG_RESP_ERR,
                      msg.encode(), code=code)

    def encode_report(self, body: bytes = b"") -> bytes:
        """Encode a proactive report for this message's CMD."""
        return encode(self.cmd, FLAGS.FLAG_RESP | FLAGS.FLAG_RESP_OK | FLAGS.FLAG_REPORT, body)


def encode(
    cmd: int,
    flags: int,
    body: bytes = b"",
    code: int = 0xFF,
    version: int = PROTOCOL_VERSION,
) -> bytes:
    """Encode a protocol frame.

    Returns the raw frame bytes ready to send over UART.

    Args:
        cmd: Command byte.
        flags: Flags byte (use FLAGS constants or bitwise combinations).
        body: Message body payload.
        code: Error code (only meaningful for error responses; default 0xFF = no error).
        version: Protocol version (bits 0-1 of the flags byte).
    """
    if version != PROTOCOL_VERSION:
        raise ValueError(f"Unsupported protocol version: {version}")

    body_len = len(body)
    has_error = code != 0xFF

    if has_error:
        data_len = body_len + 5  # flags + cmd + code + body + crc
        total = body_len + 13
    else:
        data_len = body_len + 4  # flags + cmd + body + crc
        total = body_len + 12

    buf = bytearray(total)
    struct.pack_into("<I", buf, 0, HEADER)
    struct.pack_into("<I", buf, 4, data_len)
    buf[8] = flags | version
    buf[9] = cmd

    if has_error:
        buf[10] = code
        buf[11:11 + body_len] = body
        crc = crc16_ibm(buf[:11 + body_len])
        struct.pack_into("<H", buf, 11 + body_len, crc)
    else:
        buf[10:10 + body_len] = body
        crc = crc16_ibm(buf[:10 + body_len])
        struct.pack_into("<H", buf, 10 + body_len, crc)

    return bytes(buf)


def decode(data: bytes | bytearray, header: int = HEADER) -> tuple[MSG | None, int]:
    """Decode one frame from a byte buffer.

    Returns (MSG, consumed_bytes). If no valid frame found, returns (None, bytes_to_skip).
    The caller should remove `consumed_bytes` from the front of the buffer before retrying.

    Args:
        data: Raw bytes received from UART.
        header: Frame sync header word (default 0xBBACCAAA).

    Returns:
        Tuple of (decoded MSG or None, number of bytes consumed from front of buffer).
    """
    n = len(data)
    if n < MIN_FRAME_SIZE:
        return None, 0

    hdr_bytes = struct.pack("<I", header)

    # Find header
    pos = data.find(hdr_bytes)
    if pos < 0:
        # No header found; we can skip all but the last 3 bytes
        # (they might contain a partial header)
        return None, max(n - 3, 0)

    if n - pos < MIN_FRAME_SIZE:
        return None, 0  # need more data

    data_len = struct.unpack_from("<I", data, pos + 4)[0]

    # Not enough data for the declared frame length
    if data_len > n - pos - 8:
        return None, 0

    # CRC covers header + data_len_field + payload (everything before CRC)
    crc_covered_len = 4 + 4 + data_len - 2  # subtract CRC(2) from data_len portion
    crc_expected = crc16_ibm(data[pos:pos + crc_covered_len + 2])
    if crc_expected != 0:
        return None, pos + 1  # bad CRC, skip header byte and retry

    # Parse
    flags_byte = data[pos + 8]
    cmd_byte = data[pos + 9]

    is_resp = bool(flags_byte & FLAGS.FLAG_IS_RESP_MASK)
    is_err = is_resp and not bool(flags_byte & FLAGS.FLAG_RESP_OK_MASK)

    if is_err:
        code_byte = data[pos + 10]
        body = bytes(data[pos + 11:pos + 8 + data_len - 2])
    else:
        code_byte = 0
        body = bytes(data[pos + 10:pos + 8 + data_len - 2])

    consumed = pos + 8 + data_len

    msg = MSG(
        cmd=cmd_byte,
        flags=flags_byte,
        body=body,
        version=flags_byte & FLAGS.FLAG_VERSION_MASK,
    )

    return msg, consumed


class Protocol:
    """Ring-buffer based protocol decoder.

    Feed raw UART bytes via ``push_data()``, then call ``decode()`` to
    extract complete frames. Handles buffering, sync, and CRC validation.
    """

    def __init__(self, buff_size: int = 4096, header: int = HEADER):
        self._buff = bytearray(buff_size)
        self._data_len = 0
        self._buff_size = buff_size
        self._header = header

    @property
    def buff_size(self) -> int:
        return self._buff_size

    def push_data(self, data: bytes | bytearray) -> None:
        """Append raw bytes to the internal ring buffer."""
        add_len = len(data)
        if self._data_len + add_len > self._buff_size:
            raise BufferError(
                f"Protocol buffer full: {self._data_len + add_len} > {self._buff_size}"
            )
        self._buff[self._data_len:self._data_len + add_len] = data
        self._data_len += add_len

    def decode(self, new_data: bytes | bytearray | None = None) -> MSG | None:
        """Feed optional new data and attempt to decode one frame.

        Returns a decoded MSG if a complete, valid frame is found, or None.
        On success, the frame bytes are consumed from the internal buffer.
        Header-search garbage bytes are also consumed automatically.
        """
        if new_data:
            self.push_data(new_data)

        if self._data_len < MIN_FRAME_SIZE:
            return None

        msg, consumed = decode(self._buff[:self._data_len], self._header)
        if msg is not None:
            self._consume(consumed)
            return msg
        if consumed > 0:
            self._consume(consumed)
        return None

    def encode_resp_ok(self, cmd: int, body: bytes = b"") -> bytes:
        return encode(cmd, FLAGS.FLAG_RESP | FLAGS.FLAG_RESP_OK, body)

    def encode_resp_err(self, cmd: int, code: int, msg: str = "") -> bytes:
        return encode(cmd, FLAGS.FLAG_RESP | FLAGS.FLAG_RESP_ERR,
                      msg.encode(), code=code)

    def encode_report(self, cmd: int, body: bytes = b"") -> bytes:
        return encode(cmd, FLAGS.FLAG_RESP | FLAGS.FLAG_RESP_OK | FLAGS.FLAG_REPORT, body)

    def _consume(self, n: int) -> None:
        if n >= self._data_len:
            self._data_len = 0
            return
        remaining = self._data_len - n
        self._buff[:remaining] = self._buff[n:self._data_len]
        self._data_len = remaining
