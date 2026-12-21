"""テスト用の疑似Cisco Telnetサーバ。"""

from __future__ import annotations

import socket
import socketserver
import threading
from dataclasses import dataclass, field

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240

RUNNING_CONFIG = "\r\n".join(
    ["Building configuration...", "", "Current configuration : 1234 bytes", "!", "hostname {host}", "!",
     "banner motd ^C", "  fake prompt line {host}#", "^C", "!"]
    + [f"interface GigabitEthernet0/{i}\r\n description port{i}\r\n!" for i in range(1, 30)]
    + ["end"]
)


@dataclass
class DeviceProfile:
    kind: str = "ios"  # ios / c1300
    hostname: str = "R1"
    username: str = "admin"
    password: str = "pass"
    enable_password: str = "secret"
    start_privileged: bool = False
    ignore_paging_commands: bool = False  # terminal length 0 を無視してページングし続ける
    outputs: dict[str, str] = field(default_factory=dict)
    received: list[str] = field(default_factory=list)


class _Conn:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.buf = bytearray()

    def send(self, text: str | bytes) -> None:
        data = text.encode() if isinstance(text, str) else text
        self.sock.sendall(data)

    def _recv(self) -> None:
        chunk = self.sock.recv(4096)
        if not chunk:
            raise ConnectionError
        self.buf.extend(chunk)
        # クライアントからのオプション応答(IAC x y)は取り除く
        while True:
            i = self.buf.find(bytes([IAC]))
            if i < 0 or i + 2 >= len(self.buf):
                break
            if self.buf[i + 1] == IAC:
                del self.buf[i]
                continue
            del self.buf[i : i + 3]

    def read_char(self) -> bytes:
        while not self.buf:
            self._recv()
        c = bytes(self.buf[:1])
        del self.buf[:1]
        return c

    def read_line(self, echo: bool) -> str:
        line = bytearray()
        while True:
            c = self.read_char()
            if c in (b"\r", b"\n"):
                if c == b"\r" and self.buf[:1] in (b"\n", b"\x00"):
                    del self.buf[:1]
                if echo:
                    self.send(b"\r\n")
                return line.decode()
            line.extend(c)
            if echo:
                self.send(c)


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        p: DeviceProfile = self.server.profile  # type: ignore[attr-defined]
        conn = _Conn(self.request)
        try:
            self._session(conn, p)
        except (ConnectionError, OSError):
            pass

    def _session(self, conn: _Conn, p: DeviceProfile) -> None:
        conn.send(bytes([IAC, WILL, 1, IAC, WILL, 3, IAC, DO, 24, IAC, DO, 31]))
        conn.send(bytes([IAC, SB, 24, 1, IAC, SE]))
        conn.send("\r\n##############################\r\n# Authorized access only #\r\n##############################\r\n\r\n")
        user_prompt = "Username: " if p.kind == "ios" else "User Name:"
        for _ in range(3):
            conn.send(user_prompt)
            user = conn.read_line(echo=True)
            conn.send("Password: ")
            pw = conn.read_line(echo=False)
            if user == p.username and pw == p.password:
                break
            conn.send("\r\n% Authentication failed\r\n\r\n")
        else:
            return

        priv = p.start_privileged
        paging = True
        conn.send("\r\n")
        while True:
            conn.send(f"{p.hostname}{'#' if priv else '>'}")
            cmd = conn.read_line(echo=True).strip()
            p.received.append(cmd)
            if cmd == "":
                continue
            if cmd == "exit":
                return
            if cmd == "enable":
                conn.send("Password: ")
                if conn.read_line(echo=False) == p.enable_password:
                    priv = True
                else:
                    conn.send("% Access denied\r\n\r\n")
                continue
            if cmd in ("terminal length 0", "terminal datadump"):
                if not p.ignore_paging_commands:
                    paging = False
                continue
            if cmd == "terminal width 511":
                continue
            if cmd in p.outputs:
                out = p.outputs[cmd].format(host=p.hostname)
            elif cmd == "show running-config" and priv:
                out = RUNNING_CONFIG.format(host=p.hostname)
            else:
                out = "                 ^\r\n% Invalid input detected at '^' marker.\r\n"
            self._send_output(conn, out, paging)

    @staticmethod
    def _send_output(conn: _Conn, out: str, paging: bool) -> None:
        lines = out.split("\r\n")
        if not paging:
            conn.send("\r\n".join(lines) + "\r\n")
            return
        for i in range(0, len(lines), 10):
            conn.send("\r\n".join(lines[i : i + 10]) + "\r\n")
            if i + 10 < len(lines):
                conn.send(" --More-- ")
                if conn.read_char() != b" ":
                    return
                conn.send("\b" * 10 + " " * 10 + "\b" * 10)


class MockDevice:
    def __init__(self, profile: DeviceProfile):
        self.profile = profile
        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.server.profile = profile  # type: ignore[attr-defined]
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "MockDevice":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
