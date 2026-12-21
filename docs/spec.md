# 仕様メモ

## 前提（2026-12 ヒアリング）

| 項目 | 内容 |
|---|---|
| 用途 | 定期バックアップ、保守・新規要件時の show 結果取得 |
| 実行 | 必要時に手動実行（スケジュール実行なし） |
| 対象 | Cisco IOS ルータ/スイッチ中心、一部 Catalyst C1200/C1300。Meraki は対象外 |
| 接続 | Telnet のみ、踏み台なし |
| 実行環境 | Windows 11、Python 3.15.1 |
| 認証 | 全台共通。実行時に入力し、CSV・ファイルには書かない |

## 方式

- Python 3.13 で標準の `telnetlib` が削除されたため、`socket` で最小限の Telnet を自前実装（`config_collector/telnet.py`）。外部ライブラリ（Netmiko 等）は使わない。
- オプション交渉は ECHO / SGA のみ受け入れ、他（TTYPE, NAWS 等）は拒否。画面幅は `terminal width` で設定する。

## ログイン手順

既存の Tera Term マクロ（万代NW_Login_auto.ttl）の流れを踏襲。

1. Telnet 接続
2. `Username:` / `User Name:` / `Password:` のどれが出るかで機種を判定
   - `Username:` → `ios`、`User Name:` → `c1300`、`Password:` のみ → `ios` 扱い
3. ユーザー名・パスワード送信。`% Authentication failed` 等や再度のログインプロンプトは認証失敗
4. プロンプトが `>` なら `enable` → enable パスワード。`#` にならなければ失敗
5. ページング無効化
   - ios: `terminal length 0`, `terminal width 511`
   - c1300: `terminal datadump`
6. `commands.txt` の該当セクションを順に実行
7. `exit` で切断

CSV の `device_type` が `ios` / `c1300` のときは、判定結果に関係なくその種別のページング設定とコマンドを使う（判定結果も結果一覧に残す）。

## 出力の終端判定

- ログイン時に見えたプロンプト（例 `HONTEN-RT01#`）を記憶し、コマンド出力の後に改行＋そのプロンプト（`(config)` 付き含む）が来て、0.3 秒追加データがなければ終わりとみなす。
- コンフィグ中のバナーなどに同じ文字列があっても、行頭一致かつ後続データ無しを条件にして誤判定を減らしている。
- `--More--` / `More: <space>` が出た場合は自動でスペースを送る（ページング無効化が効かない機器への保険）。
- 出力から ANSI エスケープ・バックスペースを除去し、先頭のエコー行と末尾のプロンプトを除いて保存。

## 保存

- `output\<site>_<site_name>\<yymmdd_HHMM>\<hostname>_<コマンド>.txt`
  - 元の希望（`拠点\ホスト名_command_yymmdd.txt`）から、1 回の実行を 1 フォルダにまとめる形に変更。同日に複数回取っても上書きされない。
- 1 行目に `ホスト名#コマンド`、以降に出力。UTF-8 / CRLF。
- 結果一覧 `output\_logs\<yymmdd_HHMM>_result.csv`（UTF-8 BOM 付き、Excel でそのまま開ける）。

## エラー時の扱い

| 事象 | 扱い |
|---|---|
| 接続不可・認証失敗・enable 失敗 | その機器は NG、他の機器は続行 |
| コマンドが `% Invalid input` 等 | ファイルは保存し、一部NG として記録 |
| コマンドのタイムアウト | そのコマンドを NG にして次へ（切断されていればその機器を終了） |

## 未確認・今後

- C1200/C1300 の実機での動作（`User Name:` 判定、`terminal datadump`、`show ip interface` / `show vlan` などコマンド名）は未検証。実機で一度確認が必要。
- 1 コマンドの出力が 120 秒を超える機器（大きなコンフィグ・低速回線）があれば `--command-timeout` を延ばす。
- 世代管理・差分比較、取得結果の自動整理は未実装。
