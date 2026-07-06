# freee支出取引 × 領収書 紐付けツール

Google Driveなどに保存した領収書ファイルを、freee会計の支出取引に自動添付するためのスクリプト。

## 事前準備

1. **freee APIアクセストークンの発行**
   1. https://app.secure.freee.co.jp/developers にログインし「新規アプリ作成」
   2. アプリ名は任意(例: `receipt-linker`)、権限で「取引(収入/支出)」と「ファイルボックス」の**参照・更新**にチェック
   3. アプリ詳細画面の「アクセストークン」タブから開発用アクセストークンを発行
   4. 発行したトークンを環境変数に設定: `export FREEE_ACCESS_TOKEN=xxxx`
   - 注意: アクセストークンの有効期限は約6時間。失効したら再発行する
2. **領収書ファイルをローカルに集める**(Driveからダウンロード)
3. **マニフェストCSVを作成**(列: `file_path,date,amount,vendor`)

```csv
file_path,date,amount,vendor
receipts/GO領収書_20250218.pdf,2025-02-18,700,GOタクシー
receipts/receipt_peach.pdf,2025-09-08,14980,Peach Aviation
```

## 使い方

```bash
# dry-run: マッチング結果の表示のみ(freeeへの書き込みなし)
python scripts/link_freee_receipts.py --manifest receipts.csv

# 実行: ファイルボックスへアップロードし、取引に添付
python scripts/link_freee_receipts.py --manifest receipts.csv --attach

# 期間指定(デフォルトは2025年分)
python scripts/link_freee_receipts.py --manifest receipts.csv --start 2025-01-01 --end 2025-06-30
```

## マッチングルール

| 条件 | 扱い |
|---|---|
| 金額完全一致 + 日付一致 | 確定マッチ → 添付 |
| 金額完全一致 + 日付±3日以内 | 有力マッチ → 添付 |
| 同条件の候補取引が複数 | 曖昧 → 報告のみ(誤添付防止) |
| 一致なし | 未マッチ → 報告のみ |

- 既に領収書が添付済みの取引はスキップするため、再実行しても二重添付されない(冪等)
- 添付後は取引を再取得して添付されたことを検証する

## 注意

- トークンや個人の財務データ(明細CSV・領収書ファイル)はリポジトリにコミットしないこと
- 添付はfreee画面上からいつでも解除できる(破壊的操作ではない)
