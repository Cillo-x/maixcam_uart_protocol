"""MaixCam UART protocol — Encode/decode the MaixCDK binary communication protocol."""

from ._constants import FLAGS, CMD, HEADER, PROTOCOL_VERSION
from ._file_transfer import FT, FileTransfer
from ._protocol import MSG, Protocol, crc16_ibm, decode, encode
from ._transport import UARTTransport

__all__ = [
    "FLAGS",
    "CMD",
    "FT",
    "HEADER",
    "PROTOCOL_VERSION",
    "MSG",
    "Protocol",
    "UARTTransport",
    "FileTransfer",
    "crc16_ibm",
    "encode",
    "decode",
]
