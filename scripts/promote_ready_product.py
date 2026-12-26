import argparse
import hashlib
import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

KST = timezone(timedelta(hours=9))
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


def get_sheets_service(sa_json_str: str):
    info = json.loads(sa_json_str)
    creds = Credentials.from_service_account_info(info, scopes=SCOPES)
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def col_to_letter(idx_zero_based: int) -> str:
    result = ""
    n = idx_zero_based + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


def load_ledger(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"releases": []}


def save_ledger(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["plan", "commit", "mark-recovery"], required=True)
    parser.add_argument("--sheet-id", default=os.environ.get("SHEET_ID", ""))
    parser.add_argument("--sa-json", default=os.environ.get("GCP_SA_KEY_JSON", ""))
    parser.add_argument("--tab", default="Products")
    parser.add_argument("--ledger", default="data/release_ledger.json")
    parser.add_argument("--plan-out", default="/tmp/daily_candidate.json")
    args = parser.parse_args()

    kst_date = datetime.now(KST).strftime("%Y-%m-%d")
    ledger_path = Path(args.ledger)
    ledger = load_ledger(ledger_path)

    service = get_sheets_service(args.sa_json)
    values = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=args.sheet_id, range=f"{args.tab}!A1:AB")
        .execute()
        .get("values", [])
    )

    if len(values) < 5:
        raise RuntimeError("Products sheet has no data rows.")

    headers = values[3]  # 4행 헤더 기준
    col_idx = {h.strip(): i for i, h in enumerate(headers)}
    id_i = col_idx["Product ID"]
    order_i = col_idx["Publish order"]
    status_i = col_idx["Queue status"]
    posted_at_i = col_idx["Posted at"]

    existing = next((r for r in ledger["releases"] if r["kst_date"] == kst_date), None)

    if args.mode == "plan":
        if existing and existing.get("phase") == "needs_recovery":
            raise RuntimeError(f"Recovery required for KST date {kst_date}: {existing}")

        if existing:
            Path(args.plan_out).write_text(json.dumps(existing, ensure_ascii=False), encoding="utf-8")
            return 0

        ready_rows = []
        seen_ids = set()
        for row_num, row in enumerate(values[4:], start=5):
            pid = row[id_i].strip() if id_i < len(row) else ""
            status = row[status_i].strip() if status_i < len(row) else ""
            order_raw = row[order_i].strip() if order_i < len(row) else ""
            if not pid:
                continue
            if pid in seen_ids:
                raise RuntimeError(f"Duplicate Product ID detected: {pid}")
            seen_ids.add(pid)
            if status == "Ready":
                order_val = int(order_raw)
                fingerprint = hashlib.sha256("|".join(row).encode("utf-8")).hexdigest()[:16]
                ready_rows.append((order_val, row_num, pid, fingerprint))

        if not ready_rows:
            Path(args.plan_out).write_text("null", encoding="utf-8")
            return 0

        ready_rows.sort(key=lambda x: x[0])
        order_val, _, pid, fingerprint = ready_rows[0]
        candidate = {
            "kst_date": kst_date,
            "product_id": pid,
            "publish_order": order_val,
            "source_fingerprint": fingerprint,
            "phase": "planned",
        }
        ledger["releases"].append(candidate)
        save_ledger(ledger_path, ledger)
        Path(args.plan_out).write_text(json.dumps(candidate, ensure_ascii=False), encoding="utf-8")
        return 0

    if args.mode == "mark-recovery":
        if existing and existing.get("phase") != "written_back":
            existing["phase"] = "needs_recovery"
            save_ledger(ledger_path, ledger)
        return 0

    # mode == "commit": 배포 성공 후에만 시트 반영
    if not existing or existing.get("phase") == "written_back":
        return 0

    target_pid = existing["product_id"]
    target_row_num = None
    for row_num, row in enumerate(values[4:], start=5):
        pid = row[id_i].strip() if id_i < len(row) else ""
        if pid == target_pid:
            target_row_num = row_num
            break

    if target_row_num is None:
        existing["phase"] = "needs_recovery"
        save_ledger(ledger_path, ledger)
        raise RuntimeError(f"Candidate Product ID not found during write-back: {target_pid}")

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    updates = [
        {
            "range": f"{args.tab}!{col_to_letter(status_i)}{target_row_num}",
            "values": [["Posted"]],
        },
        {
            "range": f"{args.tab}!{col_to_letter(posted_at_i)}{target_row_num}",
            "values": [[now_iso]],
        },
    ]
    service.spreadsheets().values().batchUpdate(
        spreadsheetId=args.sheet_id,
        body={"valueInputOption": "USER_ENTERED", "data": updates},
    ).execute()

    existing["phase"] = "written_back"
    existing["posted_at_utc"] = now_iso
    save_ledger(ledger_path, ledger)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
