"""Cisco機器へのログイン、機種判定、コマンド実行。"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from .telnet import TelnetClient, TelnetError, TelnetTimeout

DEVICE_TYPES = ("ios", "c1300")

# ログインプロンプトで機種を判定する
# 'Username:'  → IOS(ルータ/Catalyst)
# 'User Name:' → Catalyst C1200/C1300 系
RE_USERNAME_IOS = re.compile(rb"Username:\s*\Z")
RE_USERNAME_C1300 = re.compile(rb"User Name:\s*\Z")
RE_PASSWORD = re.compile(rb"[Pp]assword:\s*\Z")
RE_PROMPT = re.compile(rb"(?:^|[\r\n])([^\r\n]*?[^\s>#])([>#])\s*\Z")
RE_AUTH_FAIL = re.compile(
    rb"(?i)(authentication failed|login invalid|access denied|bad passwords?|bad secrets?|login incorrect)"
)
RE_MORE = re.compile(rb"(?: ?-+ ?More ?-+ ?|More: <space>[^\r\n]*)")
RE_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

PAGING_COMMANDS = {
    "ios": ["terminal length 0", "terminal width 511"],
    "c1300": ["terminal datadump"],
}

# プロンプトが出たあと、この秒数だけ追加データが無ければ「出力終わり」とみなす
PROMPT_QUIET = 0.3


class LoginError(Exception):
    """ログイン(認証/enable)に失敗した。"""


@dataclass
class Credentials:
    username: str
    password: str
    enable_password: str


def clean_output(text: str) -> str:
    """制御文字・ANSIエスケープ・バックスペースを除去し改行を \\n に揃える。"""
    text = RE_ANSI.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for line in text.split("\n"):
        if "\b" in line:
            chars: list[str] = []
            for ch in line:
                if ch == "\b":
                    if chars:
                        chars.pop()
                else:
                    chars.append(ch)
            line = "".join(chars)
        lines.append(line.rstrip())
    return "\n".join(lines)


class CiscoTelnetSession:
    def __init__(
        self,
        host: str,
        port: int = 23,
        connect_timeout: float = 10.0,
        login_timeout: float = 20.0,
        command_timeout: float = 120.0,
    ):
        self.host = host
        self.port = port
        self.connect_timeout = connect_timeout
        self.login_timeout = login_timeout
        self.command_timeout = command_timeout
        self.client: TelnetClient | None = None
        self.detected_type: str | None = None
        self.device_type: str | None = None
        self.prompt_name: str = ""

    # ---------------------------------------------------------------- login
    def connect(self, creds: Credentials, device_type: str = "auto") -> None:
        try:
            self.client = TelnetClient(self.host, self.port, self.connect_timeout)
        except OSError as exc:
            raise TelnetError(f"接続できません ({self.host}:{self.port}): {exc}") from exc
        c = self.client

        try:
            idx, _, _ = c.expect([RE_USERNAME_IOS, RE_USERNAME_C1300, RE_PASSWORD], self.login_timeout)
        except TelnetTimeout as exc:
            raise LoginError("ログインプロンプトが表示されません") from exc

        if idx == 0:
            self.detected_type = "ios"
        elif idx == 1:
            self.detected_type = "c1300"
        else:
            self.detected_type = "ios"  # パスワードのみ(line password)の機器

        if idx in (0, 1):
            c.send_line(creds.username)
            try:
                c.expect([RE_PASSWORD], self.login_timeout)
            except TelnetTimeout as exc:
                raise LoginError("パスワードプロンプトが表示されません") from exc
        c.send_line(creds.password)

        mark = self._wait_after_secret("ログイン")
        if mark == ">":
            self._enable(creds)

        self.device_type = self.detected_type if device_type in ("", "auto") else device_type

        for cmd in PAGING_COMMANDS[self.device_type]:
            self.run_command(cmd, timeout=self.login_timeout)

    def _wait_after_secret(self, what: str) -> str:
        """パスワード送信後、プロンプトか失敗表示を待つ。プロンプト記号(> / #)を返す。"""
        assert self.client is not None
        c = self.client
        deadline = time.monotonic() + self.login_timeout
        while True:
            remaining = deadline - time.monotonic()
            try:
                idx, m, _ = c.expect(
                    [RE_AUTH_FAIL, RE_USERNAME_IOS, RE_USERNAME_C1300, RE_PASSWORD, RE_PROMPT],
                    max(remaining, 0.1),
                )
            except TelnetTimeout as exc:
                raise LoginError(f"{what}後のプロンプトが表示されません") from exc
            if idx < 4:
                raise LoginError(f"{what}に失敗しました(ユーザー名/パスワードを確認)")
            # バナーの途中で '#' などに一致した可能性があるので、静かになるのを確認
            if c.read_quiet(PROMPT_QUIET):
                continue
            self.prompt_name = m.group(1).decode("ascii", errors="replace").strip()
            return m.group(2).decode()

    def _enable(self, creds: Credentials) -> None:
        assert self.client is not None
        c = self.client
        c.send_line("enable")
        try:
            idx, m, _ = c.expect([RE_PASSWORD, RE_PROMPT], self.login_timeout)
        except TelnetTimeout as exc:
            raise LoginError("enable の応答がありません") from exc
        if idx == 0:
            c.send_line(creds.enable_password)
            mark = self._wait_after_secret("enable")
        else:
            mark = m.group(2).decode()
        if mark != "#":
            raise LoginError("特権モード(#)に入れません(enableパスワードを確認)")

    # -------------------------------------------------------------- command
    def run_command(self, command: str, timeout: float | None = None) -> str:
        """コマンドを実行し、エコー行とプロンプトを除いた出力を返す。"""
        assert self.client is not None
        c = self.client
        timeout = self.command_timeout if timeout is None else timeout
        prompt_re = re.compile(
            # エコー行の後(改行の直後)に出たプロンプトだけを終端とみなす
            rb"[\r\n]" + re.escape(self.prompt_name.encode()) + rb"(?:\([^)\r\n]*\))?#\s*\Z"
        )

        c.take_buffer()  # 前のコマンドの残りを捨てる
        c.send_line(command)
        collected = bytearray()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TelnetTimeout(f"コマンド応答待ちタイムアウト: {command}", bytes(collected))
            c.fill(min(remaining, 1.0))
            collected.extend(c.take_buffer())

            # 念のためページング表示が出たらスペースで送る
            tail_start = max(len(collected) - 200, 0)
            m = RE_MORE.search(collected, tail_start)
            if m and collected[m.end():].strip(b"\x08 ") == b"":
                del collected[m.start():]
                c.write(b" ")
                continue

            if prompt_re.search(collected):
                if c.fill(PROMPT_QUIET):
                    collected.extend(c.take_buffer())
                    continue
                break
            if c.eof:
                raise TelnetError(f"コマンド実行中に切断されました: {command}")

        text = clean_output(collected.decode("utf-8", errors="replace"))
        lines = text.split("\n")
        # 先頭はコマンドのエコー、末尾はプロンプト
        if lines and command.strip() and command.strip() in lines[0]:
            lines = lines[1:]
        while lines and (lines[-1].strip() == "" or re.fullmatch(
            re.escape(self.prompt_name) + r"(\([^)]*\))?#", lines[-1].strip()
        )):
            lines.pop()
        return "\n".join(lines) + "\n"

    def close(self) -> None:
        if self.client is None:
            return
        try:
            self.client.send_line("exit")
            self.client.fill(0.2)
        except (OSError, TelnetError):
            pass
        self.client.close()
        self.client = None
