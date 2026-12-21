"""標準ライブラリ(socket)だけで書いた最小限のTelnetクライアント。

Python 3.13 で telnetlib が削除されたため、Cisco機器へのログインと
コマンド実行に必要な範囲だけを実装している。

- オプション交渉: ECHO / SGA は受け入れ、それ以外は拒否する
- サブネゴシエーション(SB ... SE)は読み捨てる
- 受信データ中の IAC IAC は 0xFF 1バイトに戻す
- 送信データ中の 0xFF は IAC IAC にエスケープする
"""

from __future__ import annotations

import re
import socket
import time

IAC = 255
DONT = 254
DO = 253
WONT = 252
WILL = 251
SB = 250
SE = 240

OPT_ECHO = 1
OPT_SGA = 3

ACCEPT_WILL = {OPT_ECHO, OPT_SGA}  # 相手が WILL してきたら DO を返すもの
ACCEPT_DO = {OPT_SGA}  # 相手が DO してきたら WILL を返すもの


class TelnetError(Exception):
    """Telnet通信のエラー。"""


class TelnetTimeout(TelnetError):
    """期待した文字列が時間内に来なかった。"""

    def __init__(self, message: str, received: bytes = b""):
        super().__init__(message)
        self.received = received


class TelnetClient:
    def __init__(self, host: str, port: int = 23, connect_timeout: float = 10.0):
        self.host = host
        self.port = port
        self._sock = socket.create_connection((host, port), timeout=connect_timeout)
        self._buf = bytearray()  # 未消費のアプリケーションデータ
        self._raw = bytearray()  # 未処理の受信生データ(IACが途中で切れた場合用)
        self._eof = False

    # ------------------------------------------------------------------ I/O
    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def __enter__(self) -> "TelnetClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def write(self, data: bytes) -> None:
        data = data.replace(bytes([IAC]), bytes([IAC, IAC]))
        self._sock.sendall(data)

    def send_line(self, text: str) -> None:
        self.write(text.encode("ascii", errors="replace") + b"\r\n")

    def _fill(self, timeout: float) -> bool:
        """最大 timeout 秒待って受信する。データが増えたら True。"""
        if self._eof:
            return False
        self._sock.settimeout(max(timeout, 0.01))
        try:
            chunk = self._sock.recv(65536)
        except socket.timeout:
            return False
        except OSError as exc:
            raise TelnetError(f"受信エラー: {exc}") from exc
        if not chunk:
            self._eof = True
            return False
        self._raw.extend(chunk)
        before = len(self._buf)
        self._process_raw()
        return len(self._buf) > before

    def _process_raw(self) -> None:
        raw = self._raw
        out = self._buf
        i = 0
        n = len(raw)
        while i < n:
            b = raw[i]
            if b != IAC:
                if b != 0:  # CR NUL の NUL は捨てる
                    out.append(b)
                i += 1
                continue
            if i + 1 >= n:
                break  # 続きを待つ
            cmd = raw[i + 1]
            if cmd == IAC:
                out.append(IAC)
                i += 2
            elif cmd in (DO, DONT, WILL, WONT):
                if i + 2 >= n:
                    break
                self._negotiate(cmd, raw[i + 2])
                i += 3
            elif cmd == SB:
                end = raw.find(bytes([IAC, SE]), i + 2)
                if end < 0:
                    break
                i = end + 2
            else:
                i += 2  # NOP, GA など
        del raw[:i]

    def _negotiate(self, cmd: int, opt: int) -> None:
        if cmd == WILL:
            reply = DO if opt in ACCEPT_WILL else DONT
        elif cmd == DO:
            reply = WILL if opt in ACCEPT_DO else WONT
        else:
            return  # DONT / WONT には応答しない
        try:
            self._sock.sendall(bytes([IAC, reply, opt]))
        except OSError:
            pass

    # --------------------------------------------------------------- expect
    def expect(self, patterns: list[re.Pattern[bytes]], timeout: float) -> tuple[int, re.Match[bytes], bytes]:
        """いずれかのパターンに一致するまで受信する。

        戻り値: (一致したパターン番号, Match, 一致部分までの全データ)
        一致部分までのデータはバッファから取り除かれる。
        """
        deadline = time.monotonic() + timeout
        while True:
            snapshot = bytes(self._buf)  # bytearrayのままだと削除後にMatchの中身が変わる
            for idx, pat in enumerate(patterns):
                m = pat.search(snapshot)
                if m:
                    data = snapshot[: m.end()]
                    del self._buf[: m.end()]
                    return idx, m, data
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TelnetTimeout("応答待ちタイムアウト", bytes(self._buf))
            if self._eof:
                raise TelnetError("相手から切断されました")
            self._fill(min(remaining, 1.0))

    def read_quiet(self, quiet: float) -> bytes:
        """quiet 秒間なにも来なくなるまで読んで返す(バッファは消費しない)。"""
        while self._fill(quiet):
            pass
        return bytes(self._buf)

    def take_buffer(self) -> bytes:
        data = bytes(self._buf)
        self._buf.clear()
        return data

    @property
    def buffer(self) -> bytes:
        return bytes(self._buf)

    def fill(self, timeout: float) -> bool:
        return self._fill(timeout)

    @property
    def eof(self) -> bool:
        return self._eof
