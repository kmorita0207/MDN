"""コマンドライン本体。"""

from __future__ import annotations

import argparse
import csv
import getpass
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import __version__
from .device import CiscoTelnetSession, Credentials, LoginError
from .inventory import CommandSet, Device, InventoryError, load_commands, load_devices
from .telnet import TelnetError

BASE_DIR = Path(__file__).resolve().parent.parent
INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\s]+')
ERROR_MARKERS = ("% Invalid input", "% Incomplete command", "% Ambiguous command", "% Unrecognized command")

_print_lock = threading.Lock()


def log(msg: str) -> None:
    with _print_lock:
        print(msg, flush=True)


def safe_name(text: str) -> str:
    name = INVALID_CHARS.sub("_", text.strip()).strip("._")
    return re.sub(r"_+", "_", name) or "_"


def site_dir_name(dev: Device) -> str:
    return safe_name(f"{dev.site}_{dev.site_name}" if dev.site_name else dev.site)


def split_host_port(value: str, default: int = 23) -> tuple[str, int]:
    if value.count(":") == 1:  # IPv4:port / ホスト名:port
        host, port = value.split(":")
        return host, int(port)
    return value, default


@dataclass
class DeviceResult:
    device: Device
    status: str = "NG"
    detected_type: str = ""
    used_type: str = ""
    ok_commands: list[str] = field(default_factory=list)
    ng_commands: list[str] = field(default_factory=list)
    message: str = ""


def collect_device(
    dev: Device,
    creds: Credentials,
    commands: CommandSet,
    output_root: Path,
    stamp: str,
    timeouts: dict[str, float],
) -> DeviceResult:
    result = DeviceResult(device=dev)
    host, port = split_host_port(dev.ip)
    session = CiscoTelnetSession(
        host,
        port,
        connect_timeout=timeouts["connect"],
        login_timeout=timeouts["login"],
        command_timeout=timeouts["command"],
    )
    try:
        session.connect(creds, dev.device_type)
        result.detected_type = session.detected_type or ""
        result.used_type = session.device_type or ""
        cmd_list = commands.for_type(result.used_type)
        if not cmd_list:
            raise TelnetError(f"[{result.used_type}] のコマンドが定義されていません")

        out_dir = output_root / site_dir_name(dev) / stamp
        out_dir.mkdir(parents=True, exist_ok=True)
        prompt = f"{session.prompt_name}#"
        for cmd in cmd_list:
            try:
                body = session.run_command(cmd)
            except TelnetError as exc:
                result.ng_commands.append(cmd)
                log(f"  NG {dev.label}: {cmd}: {exc}")
                if session.client is None or session.client.eof:
                    raise
                continue
            path = out_dir / f"{safe_name(dev.hostname)}_{safe_name(cmd)}.txt"
            with open(path, "w", encoding="utf-8", newline="\r\n") as f:
                f.write(f"{prompt}{cmd}\n{body}")
            if any(m in body for m in ERROR_MARKERS):
                result.ng_commands.append(cmd)
                log(f"  警告 {dev.label}: '{cmd}' が機器に受け付けられませんでした(ファイルは保存済み)")
            else:
                result.ok_commands.append(cmd)

        result.status = "OK" if not result.ng_commands else "一部NG"
        if result.ng_commands:
            result.message = "NG: " + " / ".join(result.ng_commands)
    except (LoginError, TelnetError, OSError) as exc:
        result.status = "NG"
        result.message = str(exc)
    finally:
        session.close()
    return result


def write_summary(path: Path, results: list[DeviceResult]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["site", "site_name", "hostname", "ip", "status", "detected_type", "used_type",
                    "ok_count", "ng_count", "message"])
        for r in results:
            d = r.device
            w.writerow([d.site, d.site_name, d.hostname, d.ip, r.status, r.detected_type, r.used_type,
                        len(r.ok_commands), len(r.ng_commands), r.message])


def ask_credentials() -> Credentials:
    username = input("ユーザー名: ").strip()
    password = getpass.getpass("パスワード: ")
    enable = getpass.getpass("enableパスワード(空Enterでログインパスワードと同じ): ")
    return Credentials(username, password, enable or password)


def filter_devices(devices: list[Device], sites: list[str], hosts: list[str]) -> list[Device]:
    targets = [d for d in devices if d.enabled]
    if sites:
        keys = {s.lower() for s in sites}
        targets = [d for d in targets if d.site.lower() in keys or d.site_name.lower() in keys]
    if hosts:
        keys = {h.lower() for h in hosts}
        targets = [d for d in targets if d.hostname.lower() in keys or d.ip.lower() in keys]
    return targets


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="collect",
        description="CSVの機器一覧に従い、Telnetでshowコマンドの結果を取得して保存します。",
    )
    p.add_argument("csv", nargs="?", default=str(BASE_DIR / "devices.csv"),
                   help="機器一覧CSV(既定: devices.csv)")
    p.add_argument("-c", "--commands", default=str(BASE_DIR / "commands.txt"),
                   help="コマンド定義ファイル(既定: commands.txt)")
    p.add_argument("-o", "--output", default=str(BASE_DIR / "output"), help="保存先フォルダ(既定: output)")
    p.add_argument("-s", "--site", action="append", default=[],
                   help="対象拠点を絞る(site または site_name。複数指定可)")
    p.add_argument("--host", action="append", default=[], help="対象機器を絞る(hostname または ip。複数指定可)")
    p.add_argument("-w", "--workers", type=int, default=4, help="同時接続数(既定: 4)")
    p.add_argument("--connect-timeout", type=float, default=10.0, help="接続タイムアウト秒(既定: 10)")
    p.add_argument("--login-timeout", type=float, default=20.0, help="ログイン応答タイムアウト秒(既定: 20)")
    p.add_argument("--command-timeout", type=float, default=120.0,
                   help="1コマンドの出力待ちタイムアウト秒(既定: 120)")
    p.add_argument("--dry-run", action="store_true", help="接続せず対象機器の一覧だけ表示")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(argv: list[str] | None = None, creds: Credentials | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        devices = load_devices(Path(args.csv))
        commands = load_commands(Path(args.commands))
    except (InventoryError, OSError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2

    targets = filter_devices(devices, args.site, args.host)
    if not targets:
        print("対象機器がありません(enabled / --site / --host を確認してください)", file=sys.stderr)
        return 2

    print(f"対象 {len(targets)} 台")
    for d in targets:
        print(f"  {d.label}  type={d.device_type}" + (f"  ({d.note})" if d.note else ""))
    if args.dry_run:
        return 0

    if creds is None:
        creds = ask_credentials()

    stamp = datetime.now().strftime("%y%m%d_%H%M")
    output_root = Path(args.output)
    timeouts = {"connect": args.connect_timeout, "login": args.login_timeout, "command": args.command_timeout}

    def worker(dev: Device) -> DeviceResult:
        log(f"開始 {dev.label}")
        r = collect_device(dev, creds, commands, output_root, stamp, timeouts)
        log(f"{r.status:4} {dev.label}  {r.message}".rstrip())
        return r

    with ThreadPoolExecutor(max_workers=max(args.workers, 1)) as ex:
        results = list(ex.map(worker, targets))

    summary = output_root / "_logs" / f"{stamp}_result.csv"
    write_summary(summary, results)

    ok = sum(1 for r in results if r.status == "OK")
    print()
    print(f"完了: OK {ok} 台 / 全 {len(results)} 台")
    for r in results:
        if r.status != "OK":
            print(f"  {r.status} {r.device.label}: {r.message}")
    print(f"結果一覧: {summary}")
    return 0 if ok == len(results) else 1
