#!/usr/bin/env python3
"""明細CSV（Amex/PayPay/給与）をNotion Transactions取込用に正規化する。

使い方:
    python3 scripts/normalize_statements.py --source amex 明細.csv
    python3 scripts/normalize_statements.py --source paypay 取引履歴.csv
    python3 scripts/normalize_statements.py --source amex 明細.csv --existing 既存取込ID.txt

出力は取込ID付きの正規化済みCSV（stdout）。--existing に既存の取込ID一覧
（1行1ID）を渡すと、重複行をスキップして件数を報告する。
Notionへの登録はこの出力をClaudeに渡して行う（docs/notion-expense-mvp.md参照）。
"""

import argparse
import csv
import re
import sys
import unicodedata
from datetime import datetime

CATEGORY_RULES = [
    ("食費", ["スーパー", "マルエツ", "ライフ", "イオン", "成城石井", "seven", "セブン", "ローソン", "ファミリーマート", "まいばすけっと"]),
    ("外食", ["レストラン", "食堂", "スターバックス", "ドトール", "マクドナルド", "すき家", "サイゼリヤ", "居酒屋", "ubereats", "出前館"]),
    ("日用品", ["ドラッグ", "マツモトキヨシ", "ウエルシア", "ニトリ", "無印良品", "ダイソー", "ハンズ"]),
    ("交通", ["jr", "メトロ", "タクシー", "pasmo", "suica", "モバイルパスモ", "航空", "ana", "jal"]),
    ("通信", ["docomo", "au ", "softbank", "楽天モバイル", "ocn", "nuro", "so-net"]),
    ("サブスク", ["netflix", "spotify", "youtube", "amazon prime", "icloud", "google one", "chatgpt", "claude", "notion", "adobe", "kindle unlimited"]),
    ("医療", ["病院", "クリニック", "薬局", "歯科", "調剤"]),
    ("書籍・学習", ["書店", "紀伊國屋", "丸善", "ジュンク", "amazon kindle", "udemy", "oreilly"]),
]


def normalize_store(name: str) -> str:
    """店名の表記ゆれを吸収する（全角→半角、連続空白圧縮、記号除去）。"""
    name = unicodedata.normalize("NFKC", name).strip()
    name = re.sub(r"\s+", " ", name)
    name = re.sub(r"[／/]{2,}", "/", name)
    return name


def parse_date(raw: str) -> str:
    raw = unicodedata.normalize("NFKC", raw).strip()
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%Y年%m月%d日", "%m/%d/%Y", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(f"日付を解釈できません: {raw!r}")


def parse_amount(raw: str) -> int:
    cleaned = unicodedata.normalize("NFKC", raw).replace(",", "").replace("円", "").replace("¥", "").strip()
    return round(float(cleaned))


def categorize(store: str) -> str:
    lowered = store.lower()
    for category, keywords in CATEGORY_RULES:
        if any(k.lower() in lowered for k in keywords):
            return category
    return "その他"


def import_id(method: str, date: str, amount: int, store: str) -> str:
    return f"{method}_{date}_{amount}_{normalize_store(store)}"


def read_rows(path: str, source: str):
    """ソース別のCSV列を (日付, 店名, 金額) に揃えて返す。

    Amex: 利用日, 利用店名・商品名, 金額 の列名（ヘッダー行あり）を想定。
    PayPay: 取引日, 取引先, 出金金額（円） を想定。列名が異なる場合は
    先頭3列（日付・店名・金額）として読む。
    """
    expect = {
        "amex": (["利用日", "ご利用日"], ["利用店名・商品名", "ご利用店名及び商品名"], ["金額", "ご利用金額"]),
        "paypay": (["取引日"], ["取引先"], ["出金金額（円）", "出金金額"]),
    }[source]
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        header = next(reader)
        idx = []
        for candidates in expect:
            found = next((header.index(c) for c in candidates if c in header), None)
            idx.append(found)
        if any(i is None for i in idx):
            idx = [0, 1, 2]  # 列名不一致なら先頭3列を日付・店名・金額とみなす
        for row in reader:
            if not row or not row[idx[0]].strip():
                continue
            amount_raw = row[idx[2]]
            if not amount_raw.strip():
                continue  # PayPayの入金行など金額空欄はスキップ
            yield row[idx[0]], row[idx[1]], amount_raw


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path")
    parser.add_argument("--source", required=True, choices=["amex", "paypay"])
    parser.add_argument("--method", help="支払手段の表示名（省略時はsourceから Amex/PayPay）")
    parser.add_argument("--existing", help="既存の取込ID一覧ファイル（1行1ID）。重複行をスキップする")
    args = parser.parse_args()

    method = args.method or {"amex": "Amex", "paypay": "PayPay"}[args.source]
    existing = set()
    if args.existing:
        with open(args.existing, encoding="utf-8") as f:
            existing = {line.strip() for line in f if line.strip()}

    writer = csv.writer(sys.stdout)
    writer.writerow(["店名", "利用日", "金額", "カテゴリ", "収支", "支払手段", "取込ID", "ステータス"])
    total, skipped = 0, 0
    for date_raw, store_raw, amount_raw in read_rows(args.csv_path, args.source):
        date = parse_date(date_raw)
        amount = parse_amount(amount_raw)
        store = normalize_store(store_raw)
        iid = import_id(method, date, amount, store)
        if iid in existing:
            skipped += 1
            continue
        writer.writerow([store, date, amount, categorize(store), "支出", method, iid, "確定"])
        total += 1

    print(f"登録対象 {total} 件、重複スキップ {skipped} 件", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
