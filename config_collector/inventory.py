"""機器一覧CSVとコマンド定義ファイルの読み込み。"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

from .device import DEVICE_TYPES

REQUIRED_COLUMNS = ("site", "hostname", "ip")
ALL_COLUMNS = ("site", "site_name", "hostname", "ip", "device_type", "enabled", "note")
FALSE_VALUES = {"0", "false", "no", "n", "off", "×", "x", "-", "無効"}


class InventoryError(Exception):
    pass


@dataclass
class Device:
    site: str
    site_name: str
    hostname: str
    ip: str
    device_type: str = "auto"
    enabled: bool = True
    note: str = ""
    line_no: int = 0

    @property
    def label(self) -> str:
        return f"{self.site}/{self.hostname}({self.ip})"


@dataclass
class CommandSet:
    by_type: dict[str, list[str]] = field(default_factory=dict)

    def for_type(self, device_type: str) -> list[str]:
        return self.by_type.get(device_type, [])


def read_text_auto(path: Path) -> str:
    """UTF-8(BOM有無) → CP932(Excelの既定) の順で読む。"""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp932"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise InventoryError(f"{path}: 文字コードを判別できません(UTF-8 か Shift_JIS で保存してください)")


def parse_enabled(value: str) -> bool:
    v = value.strip().lower()
    return v not in FALSE_VALUES


def load_devices(path: Path) -> list[Device]:
    text = read_text_auto(path)
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise InventoryError(f"{path}: 空のファイルです")
    headers = [h.strip().lower() for h in reader.fieldnames]
    reader.fieldnames = headers
    missing = [c for c in REQUIRED_COLUMNS if c not in headers]
    if missing:
        raise InventoryError(f"{path}: 必須列がありません: {', '.join(missing)}")

    devices: list[Device] = []
    errors: list[str] = []
    for row in reader:
        line_no = reader.line_num
        row = {k: (v or "").strip() for k, v in row.items() if k}
        if not any(row.values()):
            continue
        if row.get("site", "").startswith("#"):
            continue  # コメント行
        dtype = (row.get("device_type") or "auto").lower()
        if dtype not in ("auto", *DEVICE_TYPES):
            errors.append(f"{line_no}行目: device_type '{dtype}' は auto / {' / '.join(DEVICE_TYPES)} のいずれかにしてください")
            continue
        for col in REQUIRED_COLUMNS:
            if not row.get(col):
                errors.append(f"{line_no}行目: {col} が空です")
                break
        else:
            devices.append(
                Device(
                    site=row["site"],
                    site_name=row.get("site_name", ""),
                    hostname=row["hostname"],
                    ip=row["ip"],
                    device_type=dtype,
                    enabled=parse_enabled(row.get("enabled", "")),
                    note=row.get("note", ""),
                    line_no=line_no,
                )
            )
    if errors:
        raise InventoryError(f"{path}:\n  " + "\n  ".join(errors))
    return devices


SECTION_RE = re.compile(r"^\[([A-Za-z0-9_]+)\]$")


def load_commands(path: Path) -> CommandSet:
    """コマンド定義ファイルを読む。

    書式:
        [ios]
        show version
        [c1300]
        show version
    '#' で始まる行と空行は無視する。
    """
    text = read_text_auto(path)
    cs = CommandSet()
    current: str | None = None
    for no, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = SECTION_RE.match(s)
        if m:
            current = m.group(1).lower()
            if current not in DEVICE_TYPES:
                raise InventoryError(f"{path}:{no}: 未知のセクション [{current}]")
            cs.by_type.setdefault(current, [])
            continue
        if current is None:
            raise InventoryError(f"{path}:{no}: セクション([ios] など)の前にコマンドがあります")
        cs.by_type[current].append(s)
    return cs
