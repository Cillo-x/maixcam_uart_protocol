"""Quick-start: Run with `uv run python main.py` or `uv run maixcam-uart-demo`."""

from maixcam_uart_protocol import CMD, FLAGS, Protocol, decode, encode

# --- Protocol encode/decode without hardware ---

# Encode a request
frame = encode(CMD.CMD_APP_LIST, FLAGS.FLAG_REQ)
print(f"APP_LIST request ({len(frame)} bytes): {frame.hex(' ')}")

# Decode it
msg, _ = decode(frame)
print(f"  -> cmd=0x{msg.cmd:02X} is_req={msg.is_req}")

# Encode the response
reply = msg.encode_resp_ok(b"camera_app,face_detect")
reply_msg, _ = decode(reply)
print(f"  <- reply: resp_ok={reply_msg.resp_ok} body={reply_msg.body!r}")


# --- UART example (uncomment on Raspberry Pi) ---
# from maixcam_uart_protocol import UARTTransport
#
# with UARTTransport("/dev/serial0", baudrate=115200) as t:
#     t.send_request(CMD.CMD_APP_LIST)
#     resp = t.receive(timeout=2.0)
#     if resp:
#         print(f"Installed apps: {resp.body.decode()}")


# --- File transfer example (uncomment on Raspberry Pi) ---
# from maixcam_uart_protocol import UARTTransport, FileTransfer
#
# with UARTTransport("/dev/serial0", baudrate=115200) as t:
#     xf = FileTransfer(t, chunk_size=512)
#
#     # Send a file to MaixCam
#     with open("firmware.bin", "rb") as f:
#         xf.send_file("firmware.bin", f.read(), timeout=30.0)
#
#     # Receive a file from MaixCam
#     result = xf.receive_file(timeout=60.0)
#     if result:
#         filename, data = result
#         with open(filename, "wb") as f:
#             f.write(data)
