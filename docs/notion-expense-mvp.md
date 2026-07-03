# Notion支出管理MVP（マネーフォワード代替・private用）

クレカ（Amex/Marriott）・PayPay・給与などの収入支出をNotionで一元管理するMVPの設計と運用手順。
一般ローンチはせず、個人利用のみを想定する。

## 既存資産（再利用する）

Notionページ「💳 Amex支出管理システム」配下の2つのDBをそのまま使う。**新規DBは作成しない。**

- **📊 Transactions**（data source: `30a366c0-0a3d-4d92-9947-f1348abf2e3e`）
  - 店名（Title）／金額（¥）／利用日（Date）／カテゴリ（Select 10種：食費・外食・日用品・交通・通信・サブスク・医療・書籍・学習・交際費・その他）／ステータス（速報・確定）／固定費（Checkbox）／メモ／月次サマリー（Relation）
- **📈 Monthly Summary**（data source: `be687b14-9cef-45dc-97af-6a116efe0ed9`）
  - 月（Title）／対象月（Date)／カテゴリ別合計10列／合計支出／前月比／3ヶ月移動平均／翌月予測／異常検知メモ／取引明細（Relation）

## スキーマ拡張（Transactions に3プロパティ追加）

| プロパティ | 型 | 目的 |
|---|---|---|
| 収支 | Select（支出/収入） | 給与・賞与を同一DBで管理 |
| 支払手段 | Select（Amex/Marriott/PayPay/銀行振込/現金/その他） | ソース別の可視化・PASMO問題の切り分け |
| 取込ID | Text（`手段_日付_金額_店名`） | 複数ソース取込時の二重計上防止 |

Monthly Summary には集計の受け皿として以下2列を追加する。

| プロパティ | 型 | 目的 |
|---|---|---|
| 収入合計 | Number（¥） | 月次の収入側合計 |
| 収支差額 | Number（¥） | 収入合計 − 合計支出 |

### 適用DDL（Notion MCP `update-data-source`）

```sql
-- Transactions (30a366c0-0a3d-4d92-9947-f1348abf2e3e)
ADD COLUMN "収支" SELECT('支出':red, '収入':green);
ADD COLUMN "支払手段" SELECT('Amex':blue, 'Marriott':purple, 'PayPay':red, '銀行振込':green, '現金':yellow, 'その他':gray);
ADD COLUMN "取込ID" RICH_TEXT
```

```sql
-- Monthly Summary (be687b14-9cef-45dc-97af-6a116efe0ed9)
ADD COLUMN "収入合計" NUMBER FORMAT 'yen';
ADD COLUMN "収支差額" NUMBER FORMAT 'yen'
```

## MVP運用フロー（自動化は後回し、まず手動バッチ）

1. **月次投下**：Amex CSV／PayPay取引履歴CSV／給与明細をチャットに投下
2. **Claudeが処理**：
   - 正規化（日付・金額・店名の表記ゆれ吸収）
   - カテゴリ分類（既存10カテゴリ）
   - 取込ID（`手段_日付_金額_店名`）を生成し、既存レコードと突合して重複スキップ
   - 収支（支出/収入）・支払手段を付与して Transactions へ一括登録
3. **月次集計**：Monthly Summary に収入合計・合計支出・収支差額・カテゴリ別合計を集計

### 二重計上防止ルール

- 取込IDが完全一致する既存レコードがあれば登録しない（スキップ理由を報告）
- Amex速報（Gmail通知由来・ステータス=速報）は月次CSV取込時に確定値で上書き
- PayPayのAmexチャージなど、手段間で二重になる取引は「支払手段」で片側のみ計上する

## 正規化スクリプト（ローカル前処理用・任意）

`scripts/normalize_statements.py` でCSVを取込用に前処理できる。チャット投下前に
ローカルで正規化・重複チェックを済ませたい場合に使う（Claudeに生CSVを直接
投下してもよい。その場合は同等の処理をClaudeが行う）。

```bash
# Amex明細を正規化（店名の全角半角ゆれ吸収・カテゴリ分類・取込ID生成）
python3 scripts/normalize_statements.py --source amex 明細.csv > 取込用.csv

# 既存取込IDと突合して重複をスキップ
python3 scripts/normalize_statements.py --source paypay 取引履歴.csv --existing 既存ID.txt
```

## 月次取込プロンプト（コピペ用）

```text
添付の明細（Amex CSV / PayPay CSV / 給与明細）を処理してほしい。
1. 正規化してカテゴリ分類（食費/外食/日用品/交通/通信/サブスク/医療/書籍・学習/交際費/その他）
2. 収支（支出/収入）と支払手段（Amex/Marriott/PayPay/銀行振込/現金/その他）を付与
3. 取込ID（手段_日付_金額_店名）で既存レコードと突合し、重複はスキップ
4. NotionのTransactions DBへ確定フラグ付きで一括登録
5. Monthly Summaryに収入合計・合計支出・収支差額・カテゴリ別合計を集計
6. 異常値（前月比+50%超のカテゴリ、単発高額決済）を指摘
```

## ステータス

- [x] 既存資産の確認（二重設計のDB2つを確認、再利用方針で確定）
- [ ] Transactions への3プロパティ追加（Notion MCPの承認待ちで保留。上記DDLをそのまま再実行すれば完了）
- [ ] Monthly Summary への2列追加（同上）
- [ ] 「💳 Amex支出管理システム」ページの運用手順を複数ソース対応版に更新
- [ ] 初回データ取込（Amex／PayPay／給与）

## 将来拡張（MVP外）

- Gmail経由のAmex利用通知の自動取込（速報フラグ）
- PayPay明細の定期取込の自動化
- PASMOオートチャージの経路重複の自動判定
