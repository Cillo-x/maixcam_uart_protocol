# maixcam-uart-protocol

MaixCDK 二进制 UART 协议的 Python 实现。编解码帧、与 MaixCam 串口通信、可靠分块传输大文件 — 为树莓派设计，配合 pyserial 即可使用。

## 功能

- 完整的 MaixCDK 协议帧格式（HEADER + DATA_LEN + FLAGS + CMD + BODY + CRC16-IBM）
- CRC16-IBM（Modbus），查表法实现，已验证与 C++ 参考一致
- **Protocol** 流式环形缓冲区解码器，处理粘包、分片到达、垃圾数据跳过、CRC 校验失败自动重同步
- **UARTTransport** 高层串口封装，context manager，带超时的 send/receive
- **FileTransfer** 基于 ACK 的分块可靠文件传输，CRC32 校验，避免 UART FIFO 溢出丢包

## 安装

```bash
# 从 PyPI（发布后）
uv add maixcam-uart-protocol

# 从 Git 仓库直接引用
uv add git+https://github.com/你的用户名/maixcam_uart_protocol.git

# 本地路径（editable 模式，方便联调）
uv add ~/maixcam_uart_protocol
```

## API 层级

整个库分四层，可以根据需求选择合适的抽象层级：

```
UARTTransport   ← 开箱即用，打开串口直接通信
FileTransfer    ← 可靠大文件传输，ACK + 重试
Protocol        ← 流式缓冲区，处理粘包/垃圾数据
encode/decode   ← 底层编解码，CRC 校验，无状态
```

---

## 示例

### 一、底层编解码（不需要硬件）

```python
from maixcam_uart_protocol import encode, decode, CMD, FLAGS

# ---- 编码一帧 ----
frame = encode(CMD.CMD_APP_LIST, FLAGS.FLAG_REQ, b"")
# frame = b'\xaa\xca\xac\xbb\x04\x00\x00\x00\x01\xf9...'

# ---- 解码一帧 ----
msg, consumed = decode(frame)
print(msg.cmd)       # 0xF9
print(msg.is_req)    # True
print(msg.body)      # b''

# ---- 带 body 的帧 ----
frame = encode(CMD.CMD_START_APP, FLAGS.FLAG_REQ, b"face_detect")
msg, _ = decode(frame)
print(msg.body)      # b'face_detect'
```

### 二、MSG 消息对象

解码后的 `MSG` 提供便捷属性和快捷回复方法：

```python
from maixcam_uart_protocol import encode, decode, FLAGS

# 模拟收到一条请求
req_frame = encode(0x10, FLAGS.FLAG_REQ, b"hello")
msg, _ = decode(req_frame)

# ---- 属性 ----
print(msg.cmd)          # 0x10
print(msg.body)         # b'hello'
print(msg.is_req)       # True
print(msg.is_resp)      # False
print(msg.is_report)    # False
print(msg.resp_ok)      # False
print(msg.version)      # 1

# ---- 快捷回复（使用收到的 cmd 自动组包）----
reply = msg.encode_resp_ok(b"world")            # 成功响应
reply = msg.encode_resp_err(code=1, msg="fail")  # 错误响应
reply = msg.encode_report(b"periodic data")      # 主动上报
```

### 三、Protocol 缓冲区（处理流式数据）

处理分片到达、粘包、垃圾字节等真实串口场景：

```python
from maixcam_uart_protocol import Protocol, encode, CMD, FLAGS

proto = Protocol(buff_size=4096)

# 模拟串口分三次到达一帧
frame = encode(CMD.CMD_APP_LIST, FLAGS.FLAG_REQ, b"hello world")
# [part1, part2, part3]
print(proto.decode(frame[:5]))   # None，帧不完整
print(proto.decode(frame[5:10])) # None，还不够
msg = proto.decode(frame[10:])   # MSG，解码成功！
print(msg.body)  # b'hello world'

# 帧前面有垃圾字节，自动跳过
garbage = b'\xff\xfe\xfd' + frame
msg = proto.decode(garbage)      # 自动跳过垃圾，找到帧头
print(msg.body)  # b'hello world'

# 同时喂入一批数据，逐帧取出
frames = encode(0x01, FLAGS.FLAG_REQ, b'first') \
       + encode(0x02, FLAGS.FLAG_REQ, b'second')
proto.push_data(frames)
m1 = proto.decode()  # cmd=0x01 body=b'first'
m2 = proto.decode()  # cmd=0x02 body=b'second'
```

### 四、UARTTransport 串口通信（树莓派）

```python
from maixcam_uart_protocol import UARTTransport, CMD

# ---- 方式 A：context manager（推荐）----
with UARTTransport("/dev/serial0", baudrate=115200) as cam:

    # 获取应用列表
    cam.send_request(CMD.CMD_APP_LIST)
    resp = cam.receive(timeout=2.0)
    if resp and resp.resp_ok:
        print("已安装应用:", resp.body.decode())

    # 启动人脸检测
    cam.send_request(CMD.CMD_START_APP, b"face_detect")
    resp = cam.receive(timeout=2.0)
    if resp:
        print("启动结果:", "OK" if resp.resp_ok else "失败")

    # 发送自定义命令（值 < 0xC8）
    cam.send_request(0x20, b'\x01\x02\x03')
    resp = cam.receive(timeout=1.0)

# ---- 方式 B：手动 open/close ----
cam = UARTTransport("/dev/serial0", baudrate=115200, timeout=0.1)
cam.open()

# 发送
cam.send_request(CMD.CMD_CUR_APP_INFO)
# 接收
msg = cam.receive(timeout=3.0)

cam.close()
```

### 五、启用硬件流控 RTS/CTS

如果 MaixCam 也启用了 RTS/CTS，只需加一个参数：

```python
with UARTTransport("/dev/serial0", baudrate=115200, rtscts=True) as cam:
    cam.send_request(CMD.CMD_APP_LIST)
    resp = cam.receive(timeout=2.0)
```

`**serial_kwargs` 透传给 `serial.Serial`，支持所有 pyserial 参数。

### 六、轮询监听主动上报

MaixCam 开启 `CMD_SET_REPORT` 后会自动上报数据，树莓派侧轮询接收：

```python
from maixcam_uart_protocol import UARTTransport, CMD

with UARTTransport("/dev/serial0") as cam:
    # 让 MaixCam 开始上报（具体 body 格式取决于固件）
    cam.send_request(CMD.CMD_SET_REPORT, b'\x01')

    while True:
        msg = cam.receive(timeout=1.0)
        if msg and msg.is_report:
            print(f"收到上报: cmd=0x{msg.cmd:02X} body={msg.body.hex(' ')}")
        # Ctrl+C 退出
```

### 七、文件传输 — 发文件到 MaixCam

```python
from maixcam_uart_protocol import UARTTransport, FileTransfer

with UARTTransport("/dev/serial0", baudrate=115200) as t:
    xf = FileTransfer(t, chunk_size=512, max_retries=5)

    # 读取文件并发送
    with open("firmware.bin", "rb") as f:
        data = f.read()

    ok = xf.send_file("firmware.bin", data, timeout=30.0)
    if ok:
        print(f"发送成功: {len(data)} 字节")
    else:
        print("发送失败（超时或对端错误）")
```

### 八、文件传输 — 从 MaixCam 收文件

```python
from maixcam_uart_protocol import UARTTransport, FileTransfer

with UARTTransport("/dev/serial0", baudrate=115200) as t:
    xf = FileTransfer(t, chunk_size=512)

    print("等待接收文件...")
    result = xf.receive_file(timeout=60.0)
    if result:
        filename, data = result
        with open(filename, "wb") as f:
            f.write(data)
        print(f"接收完成: {filename} ({len(data)} 字节)")
    else:
        print("接收超时")
```

### 九、自定义文件传输帧（不用 FileTransfer 类）

如果不想依赖 `FileTransfer`，可以自己组帧、分块：

```python
from maixcam_uart_protocol import UARTTransport, FileTransfer, CMD, FLAGS, encode, decode
import struct

with UARTTransport("/dev/serial0") as t:
    data = b"x" * 9216  # 9KB 图片
    chunk_size = 256
    total = (len(data) + chunk_size - 1) // chunk_size

    # 发 chunks
    for i in range(total):
        offset = i * chunk_size
        chunk = data[offset:offset + chunk_size]
        t.send_request(0x10, chunk)
        ack = t.receive(timeout=1.0)
        if ack is None or not ack.resp_ok:
            print(f"Chunk {i} 失败")
            break
```

### 十、CRC16 校验工具

自带 CRC16-IBM，也可单独使用：

```python
from maixcam_uart_protocol import crc16_ibm

# 计算 CRC16-IBM
crc = crc16_ibm(b"hello")
print(f"0x{crc:04X}")  # 0x4B20
```

---

## 协议帧格式

```
| HEADER (4 B LE) | DATA_LEN (4 B LE) | FLAGS (1 B) | CMD (1 B) | [CODE*] | BODY (N B) | CRC16 (2 B LE) |
   0xBBACCAAA                           version|report|resp_ok|is_resp    * 仅错误响应
```

### 内置命令（`CMD` 枚举）

| 常量 | 值 | 说明 |
|---|---|---|
| `CMD_SET_REPORT` | `0xF8` | 设置自动上报模式 |
| `CMD_APP_LIST` | `0xF9` | 获取已安装应用列表 |
| `CMD_START_APP` | `0xFA` | 启动应用 |
| `CMD_EXIT_APP` | `0xFB` | 退出当前应用 |
| `CMD_CUR_APP_INFO` | `0xFC` | 获取当前应用信息 |
| `CMD_APP_INFO` | `0xFD` | 获取指定应用信息 |
| `CMD_KEY` | `0xFE` | 按键事件 |
| `CMD_TOUCH` | `0xFF` | 触摸事件 |
| `CMD_FILE_TRANSFER` | `0x10` | 文件传输（分块 + ACK） |
| `CMD_APP_MAX` | `0xC8` | 自定义命令必须小于此值 |

### FLAGS 常量

```python
from maixcam_uart_protocol import FLAGS

# 请求帧
FLAGS.FLAG_REQ          # 0x00

# 响应帧
FLAGS.FLAG_RESP         # 0x80

# 响应 OK / 错误
FLAGS.FLAG_RESP_OK      # 0x40
FLAGS.FLAG_RESP_ERR     # 0x00

# 主动上报
FLAGS.FLAG_REPORT       # 0x20

# 位掩码（用于解析原始 flags 字节）
FLAGS.FLAG_IS_RESP_MASK # 0x80
FLAGS.FLAG_RESP_OK_MASK # 0x40
FLAGS.FLAG_REPORT_MASK  # 0x20
FLAGS.FLAG_VERSION_MASK # 0x03
```

### 文件传输子类型（`FT` 枚举）

```python
from maixcam_uart_protocol import FT

FT.START   # 0x01 开始传输
FT.CHUNK   # 0x02 数据块
FT.END     # 0x03 结束（带 CRC32）
FT.ACK     # 0x04 确认
FT.ERROR   # 0x05 错误
```

---

## 树莓派配置

```bash
# 启用串口硬件
sudo raspi-config
# → Interface Options → Serial Port
# → "No" to login shell, "Yes" to serial hardware

# 用户加入 dialout 组（注销重新登录生效）
sudo usermod -a -G dialout $USER

# 检查串口设备
ls /dev/serial0
```

---

## License

Apache 2.0（与 Sipeed MaixCDK 参考实现一致）
