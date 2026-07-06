#!/usr/bin/env python3
"""freeeの支出取引にローカルの領収書ファイルを紐付けるスクリプト。

前提:
  - 環境変数 FREEE_ACCESS_TOKEN にfreee APIのアクセストークンを設定すること
  - 領収書ファイル(PDF等)をローカルディレクトリに集め、マニフェストCSVを用意すること

マニフェストCSVの列:
  file_path,date,amount,vendor
  例: receipts/GO_20250218.pdf,2025-02-18,700,GOタクシー

使い方:
  # 1. マッチング結果の確認のみ(デフォルト。freeeへの書き込みなし)
  python scripts/link_freee_receipts.py --manifest receipts.csv

  # 2. 確定/有力マッチをfreeeにアップロードして取引へ添付
  python scripts/link_freee_receipts.py --manifest receipts.csv --attach

マッチングルール:
  - 金額完全一致 かつ 日付一致        -> 確定マッチ(添付対象)
  - 金額完全一致 かつ 日付±3日以内    -> 有力マッチ(添付対象)
  - 同一条件で候補取引が複数          -> 曖昧マッチ(報告のみ、添付しない)
  - それ以外                          -> 未マッチ(報告のみ)
  - 既に領収書が添付済みの取引はスキップ(冪等)
"""

import argparse
import csv
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, timedelta

API_BASE = "https://api.freee.co.jp"


def api_request(method: str, path: str, token: str, params: dict | None = None,
                json_body: dict | None = None, multipart: dict | None = None):
    """freee APIを呼び出す。429/5xxは指数バックオフで最大4回リトライ。"""
    url = API_BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    elif multipart is not None:
        boundary = uuid.uuid4().hex
        parts = []
        for name, value in multipart.items():
            if isinstance(value, tuple):  # (filename, bytes)
                filename, content = value
                ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
                parts.append(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                    f'filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n'.encode() + content + b"\r\n"
                )
            else:
                parts.append(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
                )
        parts.append(f"--{boundary}--\r\n".encode())
        data = b"".join(parts)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"

    for attempt in range(5):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req) as res:
                body = res.read()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(2 ** (attempt + 1))
                continue
            detail = e.read().decode(errors="replace")
            raise RuntimeError(f"{method} {path} failed: HTTP {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            if attempt < 4:
                time.sleep(2 ** (attempt + 1))
                continue
            raise
    raise RuntimeError("unreachable")


def get_company_id(token: str) -> int:
    companies = api_request("GET", "/api/1/companies", token)["companies"]
    if len(companies) > 1:
        print("複数の事業所が見つかりました。最初の事業所を使用します:")
        for c in companies:
            print(f"  id={c['id']} name={c.get('display_name') or c.get('name')}")
    return companies[0]["id"]


def fetch_expense_deals(token: str, company_id: int, start: str, end: str) -> list[dict]:
    deals, offset, limit = [], 0, 100
    while True:
        res = api_request("GET", "/api/1/deals", token, params={
            "company_id": company_id, "type": "expense",
            "start_issue_date": start, "end_issue_date": end,
            "limit": limit, "offset": offset,
        })
        page = res.get("deals", [])
        deals.extend(page)
        if len(page) < limit:
            return deals
        offset += limit


def load_manifest(path: str) -> list[dict]:
    receipts = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            receipts.append({
                "file_path": row["file_path"].strip(),
                "date": date.fromisoformat(row["date"].strip()),
                "amount": int(float(row["amount"])),
                "vendor": (row.get("vendor") or "").strip(),
            })
    return receipts


def match(receipts: list[dict], deals: list[dict]):
    """各領収書に対し取引候補を探す。戻り値: (matched, ambiguous, unmatched)"""
    matched, ambiguous, unmatched = [], [], []
    used_deal_ids = set()
    for r in receipts:
        candidates = []
        for d in deals:
            if d["id"] in used_deal_ids or d.get("receipts") or d.get("receipt_ids"):
                continue  # 添付済み・使用済みはスキップ
            if abs(d["amount"]) != r["amount"]:
                continue
            deal_date = date.fromisoformat(d["issue_date"])
            delta = abs((deal_date - r["date"]).days)
            if delta <= 3:
                candidates.append((delta, d))
        candidates.sort(key=lambda x: x[0])
        if not candidates:
            unmatched.append(r)
        elif len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
            ambiguous.append((r, [d for _, d in candidates]))
        else:
            deal = candidates[0][1]
            used_deal_ids.add(deal["id"])
            matched.append((r, deal, candidates[0][0]))
    return matched, ambiguous, unmatched


def upload_receipt(token: str, company_id: int, file_path: str, issue_date: date,
                   amount: int, vendor: str) -> int:
    with open(file_path, "rb") as f:
        content = f.read()
    multipart = {
        "company_id": str(company_id),
        "receipt_metadatum_issue_date": issue_date.isoformat(),
        "receipt_metadatum_amount": str(amount),
        "description": f"{vendor} ¥{amount:,}"[:255],
        "receipt": (os.path.basename(file_path), content),
    }
    if vendor:
        multipart["receipt_metadatum_partner_name"] = vendor[:255]
    res = api_request("POST", "/api/1/receipts", token, multipart=multipart)
    return res["receipt"]["id"]


def attach_receipt_to_deal(token: str, company_id: int, deal: dict, receipt_id: int):
    """取引を既存内容そのままで更新し、receipt_idsのみ追加する。"""
    details = [{
        "id": det["id"],
        "account_item_id": det["account_item_id"],
        "tax_code": det["tax_code"],
        "amount": det["amount"],
        **({"item_id": det["item_id"]} if det.get("item_id") else {}),
        **({"section_id": det["section_id"]} if det.get("section_id") else {}),
        **({"description": det["description"]} if det.get("description") else {}),
    } for det in deal["details"]]
    existing = [r["id"] for r in deal.get("receipts", [])]
    body = {
        "company_id": company_id,
        "issue_date": deal["issue_date"],
        "type": deal["type"],
        "details": details,
        "receipt_ids": existing + [receipt_id],
        **({"partner_id": deal["partner_id"]} if deal.get("partner_id") else {}),
        **({"due_date": deal["due_date"]} if deal.get("due_date") else {}),
        **({"ref_number": deal["ref_number"]} if deal.get("ref_number") else {}),
    }
    api_request("PUT", f"/api/1/deals/{deal['id']}", token, json_body=body)


def verify_attachment(token: str, company_id: int, deal_id: int, receipt_id: int) -> bool:
    res = api_request("GET", f"/api/1/deals/{deal_id}", token,
                      params={"company_id": company_id, "accruals": "without"})
    ids = [r["id"] for r in res["deal"].get("receipts", [])]
    return receipt_id in ids


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--manifest", required=True, help="領収書マニフェストCSV")
    p.add_argument("--start", default="2025-01-01", help="対象期間の開始日 (default: 2025-01-01)")
    p.add_argument("--end", default="2025-12-31", help="対象期間の終了日 (default: 2025-12-31)")
    p.add_argument("--attach", action="store_true", help="freeeへ実際にアップロード・添付する(未指定ならdry-run)")
    args = p.parse_args()

    token = os.environ.get("FREEE_ACCESS_TOKEN")
    if not token:
        sys.exit("環境変数 FREEE_ACCESS_TOKEN を設定してください")

    company_id = get_company_id(token)
    print(f"事業所ID: {company_id}")

    deals = fetch_expense_deals(token, company_id, args.start, args.end)
    print(f"支出取引: {len(deals)}件 ({args.start}〜{args.end})")

    receipts = load_manifest(args.manifest)
    print(f"領収書: {len(receipts)}件\n")

    matched, ambiguous, unmatched = match(receipts, deals)

    print(f"=== マッチ結果: 確定/有力 {len(matched)}件, 曖昧 {len(ambiguous)}件, 未マッチ {len(unmatched)}件 ===")
    for r, deal, delta in matched:
        kind = "確定" if delta == 0 else f"有力(±{delta}日)"
        print(f"[{kind}] {r['file_path']} ¥{r['amount']:,} {r['date']} -> 取引ID {deal['id']} ({deal['issue_date']})")
    for r, cands in ambiguous:
        ids = ", ".join(str(d["id"]) for d in cands)
        print(f"[曖昧] {r['file_path']} ¥{r['amount']:,} {r['date']} -> 候補取引: {ids} (手動で確認してください)")
    for r in unmatched:
        print(f"[未マッチ] {r['file_path']} ¥{r['amount']:,} {r['date']} ({r['vendor']})")

    if not args.attach:
        print("\n--attach 未指定のため、freeeへの書き込みは行っていません。")
        return

    print("\n=== freeeへアップロード・添付 ===")
    ok = ng = 0
    for r, deal, _ in matched:
        try:
            receipt_id = upload_receipt(token, company_id, r["file_path"], r["date"],
                                        r["amount"], r["vendor"])
            attach_receipt_to_deal(token, company_id, deal, receipt_id)
            if verify_attachment(token, company_id, deal["id"], receipt_id):
                print(f"OK: {r['file_path']} -> 取引 {deal['id']} (receipt {receipt_id})")
                ok += 1
            else:
                print(f"NG: {r['file_path']} -> 取引 {deal['id']} 添付確認に失敗")
                ng += 1
        except Exception as e:
            print(f"NG: {r['file_path']} -> 取引 {deal['id']}: {e}")
            ng += 1
    print(f"\n完了: 成功 {ok}件 / 失敗 {ng}件 / 曖昧・未マッチ {len(ambiguous) + len(unmatched)}件")


if __name__ == "__main__":
    main()
