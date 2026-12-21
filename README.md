# MDN コンフィグ取得ツール

CSV に書いた Cisco 機器へ Telnet でログインし、show コマンドの結果をテキストファイルに保存するツールです。
Python の標準ライブラリだけで動きます（追加インストール不要。Python 3.13 以降で削除された `telnetlib` も使いません）。

- 対象: Cisco IOS ルータ／スイッチ、Catalyst C1200/C1300
- 接続: Telnet（ポート 23）。踏み台なし
- 機種判定: ログインプロンプトで自動判定
  - `Username:` → IOS（`terminal length 0` / `terminal width 511`）
  - `User Name:` → C1200/C1300（`terminal datadump`）
- 認証情報: 全台共通。実行時に入力し、ファイルには保存しません

## 必要なもの

- Windows 11 + Python 3.10 以降（3.15 で動作する想定。`py` ランチャーで起動）

## 初回準備

1. `devices_template.csv` をコピーして `devices.csv` にし、機器を書きます（Excel で編集可）。
2. 取得したいコマンドを `commands.txt` で調整します。

`devices.csv` と `output\` は `.gitignore` 済みで、リポジトリには入りません。

### devices.csv の列

| 列 | 必須 | 内容 |
|---|---|---|
| site | ○ | 拠点コード（例: `001`）。保存フォルダ名に使います |
| site_name | | 拠点名（例: `本店`）。あればフォルダ名は `001_本店` |
| hostname | ○ | ホスト名。ファイル名に使います |
| ip | ○ | IP アドレス（23 番以外なら `192.0.2.1:2323`） |
| device_type | | 空 or `auto`=自動判定、`ios` / `c1300` で強制 |
| enabled | | `0` / `no` / `false` / `×` で対象外。空なら対象 |
| note | | メモ（ツールは表示するだけ） |

- 文字コードは UTF-8（BOM 有無どちらも可）と Shift_JIS（Excel の「CSV (コンマ区切り)」）に対応。
- `site` 列が `#` で始まる行はコメントとして無視します。

### commands.txt

```
[ios]
show version
show running-config

[c1300]
show version
show running-config
```

`[ios]` と `[c1300]` に分けて、1 行 1 コマンドで書きます。上から順に実行します。

## 実行

コマンドプロンプト／PowerShell でこのフォルダに移動して:

```
py collect.py                 # devices.csv の対象全台
py collect.py --dry-run       # 接続せず対象一覧だけ表示
py collect.py -s 001          # 拠点 001 だけ（site / site_name どちらでも可、複数指定可）
py collect.py --host HONTEN-RT01 --host 192.0.2.2   # 機器を指定
py collect.py other.csv -w 8  # 別CSV、同時接続 8 台
```

`collect.bat` をダブルクリックしても実行できます（`devices.csv` 全台）。

起動するとユーザー名・パスワード・enable パスワードを聞かれます。
enable パスワードを空 Enter にするとログインパスワードと同じものを使います。
ログイン直後に `#` の機器は enable を送りません。

主なオプション（`py collect.py -h` で全部）:

| オプション | 既定 | 内容 |
|---|---|---|
| `-c` | `commands.txt` | コマンド定義ファイル |
| `-o` | `output` | 保存先フォルダ |
| `-w` | 4 | 同時接続台数 |
| `--command-timeout` | 120 秒 | 1 コマンドの出力待ち上限 |

## 保存先

```
output\
  001_本店\
    261221_1030\                       ← 実行日時 (yymmdd_HHMM)
      HONTEN-RT01_show_version.txt
      HONTEN-RT01_show_running-config.txt
  _logs\
    261221_1030_result.csv             ← 全台の OK/NG 一覧
```

- 1 回の実行は全台同じ日時フォルダに入ります。
- ファイルの 1 行目は `ホスト名#コマンド`、2 行目以降が出力です（改行は CRLF、UTF-8）。
- コマンド名の空白や `|` などファイル名に使えない文字は `_` に置き換えます。

## 結果の見方

`_logs\*_result.csv` の status 列:

- `OK` … 全コマンド取得成功
- `一部NG` … 一部のコマンドが `% Invalid input` などで失敗（ルータで `show interfaces status` 等）。ファイルは保存されます
- `NG` … 接続できない／認証失敗／タイムアウト。message 列に理由

全台 OK なら終了コード 0、それ以外は 1 です。

## テスト

疑似 Cisco Telnet サーバを相手にしたテストがあります。

```
py -m unittest -v
```

## 構成

```
collect.py / collect.bat     起動用
config_collector/
  telnet.py     標準ライブラリだけの Telnet クライアント
  device.py     ログイン・機種判定・コマンド実行
  inventory.py  CSV / コマンド定義の読み込み
  cli.py        引数処理・保存・結果一覧
devices_template.csv, commands.txt
docs/spec.md  仕様メモ
tests/        モック機器とテスト
```
