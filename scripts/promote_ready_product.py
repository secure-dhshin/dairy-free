import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["plan", "commit"], required=True)
    parser.add_argument("--sheet-id", default=os.environ.get("SHEET_ID", ""))
    parser.add_argument("--sa-json", default=os.environ.get("GCP_SA_KEY_JSON", ""))
    parser.add_argument("--tab", default="Products")
    parser.add_argument("--ids-out", default="/tmp/ready_ids.txt")
    args = parser.parse_args()

    service = get_sheets_service(args.sa_json)
    values = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=args.sheet_id, range=f"{args.tab}!A1:AB")
        .execute()
        .get("values", [])
    )

    if len(values) < 5:
        Path(args.ids_out).write_text("", encoding="utf-8")
        return 0

    headers = [h.strip() for h in values[3]]  # 4행 헤더 기준
    col_idx = {h: i for i, h in enumerate(headers)}
    id_i = col_idx["Product ID"]
    status_i = col_idx["Queue status"]
    posted_at_i = col_idx["Posted at"]

    if args.mode == "plan":
        ready_ids = []
        for row in values[4:]:
            pid = row[id_i].strip() if id_i < len(row) else ""
            status = row[status_i].strip() if status_i < len(row) else ""
            if pid and status.lower() == "ready":
                ready_ids.append(pid)

        Path(args.ids_out).write_text("\n".join(ready_ids), encoding="utf-8")
        print(f"Found {len(ready_ids)} Ready products: {ready_ids}")
        return 0

    # mode == "commit": 배포 성공 후 Ready -> Posted 일괄 업데이트
    ids_path = Path(args.ids_out)
    if not ids_path.exists():
        return 0

    target_ids = {line.strip() for line in ids_path.read_text(encoding="utf-8").splitlines() if line.strip()}
    if not target_ids:
        return 0

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    updates = []
    updated_count = 0

    for row_num, row in enumerate(values[4:], start=5):
        pid = row[id_i].strip() if id_i < len(row) else ""
        if pid in target_ids:
            updates.append({
                "range": f"{args.tab}!{col_to_letter(status_i)}{row_num}",
                "values": [["Posted"]],
            })
            updates.append({
                "range": f"{args.tab}!{col_to_letter(posted_at_i)}{row_num}",
                "values": [[now_iso]],
            })
            updated_count += 1

    if updates:
        service.spreadsheets().values().batchUpdate(
            spreadsheetId=args.sheet_id,
            body={"valueInputOption": "USER_ENTERED", "data": updates},
        ).execute()
        print(f"Updated {updated_count} rows to Posted at {now_iso}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
