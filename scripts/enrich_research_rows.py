#!/usr/bin/env python3
"""
Enrich Google Sheets 'Products' rows where Queue status == 'Research'
using Gemini API structured JSON output, then mark Queue status -> 'Needs review'.
"""

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

TARGET_COLUMNS = [
    "Product name (display)",
    "Brand",
    "Category",
    "Country / seller",
    "Image URL",
    "Retailer / purchase link",
    "Allergen statement",
    "Ingredient check",
    "Cross-contact warning",
    "Verification source URL",
    "Verified on",
    "Editorial title",
    "Short review",
    "Tags",
    "Editor notes",
    "Product name (EN)",
    "Ingredients (EN)",
    "Ingredients (KR)",
    "Product image URLs (one per line)",
    "Usage image URLs (one per line)",
    "Net weight / size",
    "Price / currency",
]

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        col: {"type": "STRING"} for col in TARGET_COLUMNS
    },
    "required": [
        "Brand",
        "Category",
        "Allergen statement",
        "Ingredient check",
        "Cross-contact warning",
        "Ingredients (EN)",
        "Ingredients (KR)",
        "Short review",
    ],
}


def col_to_letter(idx_zero_based: int) -> str:
    result = ""
    n = idx_zero_based + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


def get_sheets_service(sa_json_str: str):
    creds = Credentials.from_service_account_info(json.loads(sa_json_str), scopes=SCOPES)
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def fetch_page_excerpt(url: str, max_chars: int = 6000) -> str:
    if not url or not url.startswith(("http://", "https://")):
        return ""
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; DairyFreeBot/1.0)"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        text = re.sub(r"<script.*?>.*?</script>|<style.*?>.*?</style>", " ", html, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text[:max_chars]
    except Exception as exc:
        return f"[fetch_error: {exc}]"

def search_product_grounding(api_key: str, model: str, row_map: dict, page_excerpt: str) -> dict:
    """1단계: Google Search 그라운딩으로 제품 성분/알레르기/출처 URL 수집."""
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )
    query_hint = " ".join(
        part for part in (
            row_map.get("Brand", ""),
            row_map.get("Product name (display)", ""),
            row_map.get("Product ID", ""),
            "dairy-free ingredients allergens",
        ) if part
    )
    prompt = (
        f"다음 유제품 대체식품의 공식 성분표, 알레르기 표시, 교차접촉 주의사항, 중량/가격을 웹 검색으로 확인하세요.\n"
        f"검색 힌트: {query_hint}\n"
        f"기존 URL 발췌: {page_excerpt}\n"
        f"추측하지 말고 확인된 사실과 출처만 요약하세요."
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.loads(resp.read().decode("utf-8"))

    candidate = (body.get("candidates") or [{}])[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    summary = "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()

    chunks = ((candidate.get("groundingMetadata") or {}).get("groundingChunks")) or []
    sources = []
    for ch in chunks:
        web = ch.get("web") or {}
        if web.get("uri"):
            sources.append({"title": web.get("title", ""), "uri": web["uri"]})

    return {"summary": summary, "sources": sources}


def call_gemini_extract(api_key: str, model: str, row_context: dict, page_excerpt: str) -> dict:
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )
    prompt = (
        "당신은 Dairy Free Korea의 제품 데이터 정리 어시스턴트입니다.\n"
        "제공된 시트 행 정보와 페이지 발췌만 바탕으로 제품 필드를 분리하세요.\n"
        "규칙:\n"
        "1. 추측이나 허위 알레르기 안전 보증을 절대 쓰지 마세요.\n"
        "2. 교차접촉 정보가 불명확하면 '확인 필요(제조사 포장 재확인)'로 적으세요.\n"
        "3. Ingredients (EN)과 Ingredients (KR)은 한 줄에 한 항목씩 맞추세요.\n"
        "4. 알 수 없는 값은 빈 문자열('')로 두세요.\n\n"
        f"현재 행 데이터:\n{json.dumps(row_context, ensure_ascii=False, indent=2)}\n\n"
        f"페이지 발췌:\n{page_excerpt}"
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
        },
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.loads(resp.read().decode("utf-8"))

    candidates = body.get("candidates") or []
    parts = ((candidates[0].get("content") or {}).get("parts")) if candidates else []
    text = (parts[0].get("text") if parts else "") or "{}"
    return json.loads(text)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sheet-id", default=os.environ.get("SHEET_ID", ""))
    parser.add_argument("--sa-json", default=os.environ.get("GCP_SA_KEY_JSON", ""))
    parser.add_argument("--api-key", default=os.environ.get("GEMINI_API_KEY", ""))
    parser.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"))
    parser.add_argument("--tab", default="Products")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not args.sheet_id or not args.sa_json or not args.api_key:
        print("Missing SHEET_ID, GCP_SA_KEY_JSON, or GEMINI_API_KEY", file=sys.stderr)
        return 1

    service = get_sheets_service(args.sa_json)
    values = (
        service.spreadsheets()
        .values()
        .get(spreadsheetId=args.sheet_id, range=f"{args.tab}!A1:AB")
        .execute()
        .get("values", [])
    )
    if len(values) < 5:
        print("No data rows found.")
        return 0

    headers = [h.strip() for h in values[3]]
    col_idx = {h: i for i, h in enumerate(headers)}
    status_i = col_idx["Queue status"]
    id_i = col_idx["Product ID"]

    updates = []
    processed = 0
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    for row_num, row in enumerate(values[4:], start=5):
        if processed >= args.limit:
            break
        status = row[status_i].strip() if status_i < len(row) else ""
        if status.lower() != "research":
            continue

        row_map = {h: (row[i].strip() if i < len(row) else "") for i, h in enumerate(headers)}
        source_url = row_map.get("Verification source URL") or row_map.get("Product URL") or ""
        excerpt = fetch_page_excerpt(source_url)
        grounded = search_product_grounding(args.api_key, args.model, row_map, excerpt)

        extracted = call_gemini_extract(args.api_key, args.model, row_map, grounded["summary"] + grounded["sources"])

        for col_name in TARGET_COLUMNS:
            if col_name not in col_idx:
                continue
            i = col_idx[col_name]
            existing_val = row[i].strip() if i < len(row) else ""
            new_val = (extracted.get(col_name) or "").strip()
            if not existing_val and new_val:
                if col_name == "Verified on" and not source_url:
                    continue
                updates.append({
                    "range": f"{args.tab}!{col_to_letter(i)}{row_num}",
                    "values": [[new_val]],
                })

        # 출처 확인 전이므로 Needs review로 전환 (Ready로 자동 승격 금지)
        updates.append({
            "range": f"{args.tab}!{col_to_letter(status_i)}{row_num}",
            "values": [["Needs review"]],
        })
        if "Editor notes" in col_idx:
            ei = col_idx["Editor notes"]
            prev_note = row[ei].strip() if ei < len(row) else ""
            auto_note = f"[auto-enriched {today_utc} via {args.model}]"
            merged_note = f"{prev_note} {auto_note}".strip() if auto_note not in prev_note else prev_note
            updates.append({
                "range": f"{args.tab}!{col_to_letter(ei)}{row_num}",
                "values": [[merged_note]],
            })

        processed += 1
        print(f"Prepared enrichment for row {row_num} ({row_map.get(headers[id_i], '')})")

    if not updates:
        print("No Research rows to enrich.")
        return 0

    if args.dry_run:
        print(f"Dry-run: {len(updates)} cell updates prepared.")
        return 0

    service.spreadsheets().values().batchUpdate(
        spreadsheetId=args.sheet_id,
        body={"valueInputOption": "USER_ENTERED", "data": updates},
    ).execute()
    print(f"Applied {len(updates)} cell updates across {processed} Research rows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
