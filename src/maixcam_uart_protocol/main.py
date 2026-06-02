"""Demo: Encode and decode protocol frames (no hardware required)."""

from maixcam_uart_protocol import CMD, FLAGS, MSG, Protocol, decode, encode


def main() -> None:
    # Round-trip test: encode a request, decode it
    frame = encode(CMD.CMD_APP_LIST, FLAGS.FLAG_REQ, b"")
    print(f"Encoded {len(frame)} bytes: {frame.hex(' ')}")

    msg, _ = decode(frame)
    assert msg is not None
    print(f"Decoded: cmd=0x{msg.cmd:02X} is_req={msg.is_req} body={msg.body!r}")

    # Protocol ring-buffer demo
    proto = Protocol()
    # Simulate receiving data in chunks
    msg = proto.decode(frame[:5])
    assert msg is None  # incomplete
    msg = proto.decode(frame[5:])
    assert msg is not None
    print(f"Protocol decoded: cmd=0x{msg.cmd:02X}")

    # Encode a response
    reply = msg.encode_resp_ok(b"ACK")
    reply_msg, _ = decode(reply)
    assert reply_msg is not None
    print(f"Reply: is_resp={reply_msg.is_resp} resp_ok={reply_msg.resp_ok} body={reply_msg.body!r}")

    print("All tests passed.")


if __name__ == "__main__":
    main()
