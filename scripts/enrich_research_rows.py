#!/usr/bin/env python3
"""
Enrich Google Sheets 'Products' rows where Queue status == 'Research'
using:
  1) Optional HTTP page excerpt fetch (Product URL / Verification source URL)
  2) Gemini API + Google Search grounding (collect facts & source URIs)
  3) Gemini API structured JSON output (map to 28-column Products schema)
  4) Write-back only to empty target cells + Verification source URL fallback
  5) Transition Queue status -> 'Needs review' (never auto-promote to 'Ready')
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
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
    "properties": {col: {"type": "STRING"} for col in TARGET_COLUMNS},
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


def fetch_page_excerpt(url: str, max_chars: int = 5000) -> str:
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


def post_gemini_with_retry(
    api_key: str,
    model: str,
    payload: dict,
    max_retries: int = 4,
    base_sleep: float = 5.0,
) -> dict:
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )
    data = json.dumps(payload).encode("utf-8")

    for attempt in range(max_retries + 1):
        req = urllib.request.Request(
            endpoint,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=75) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="ignore")
            if exc.code in (429, 500, 502, 503, 504) and attempt < max_retries:
                wait = base_sleep * (2**attempt)
                print(
                    f"[WARN] Gemini HTTP {exc.code} (attempt {attempt + 1}/{max_retries}), "
                    f"retrying in {wait:.1f}s...",
                    file=sys.stderr,
                )
                time.sleep(wait)
                continue
            raise RuntimeError(f"Gemini API HTTP {exc.code}: {body[:500]}") from exc


def search_product_grounding(
    api_key: str,
    model: str,
    row_map: dict,
    page_excerpt: str,
    max_retries: int,
    base_sleep: float,
) -> dict:
    """Step 1: Collect verified facts and source URIs using Google Search grounding."""
    query_hint = " ".join(
        part
        for part in (
            row_map.get("Brand", ""),
            row_map.get("Product name (display)", ""),
            row_map.get("Product name (EN)", ""),
            row_map.get("Product ID", ""),
            "dairy-free ingredients allergens",
        )
        if part
    )
    prompt = (
        "다음 유제품 대체식품의 공식 성분표, 알레르기 표시, 교차접촉 주의사항, "
        "중량/가격, 공식 판매/제조사 페이지 URL을 웹 검색으로 확인하세요.\n"
        f"검색 힌트: {query_hint}\n"
        f"기존 페이지 발췌: {page_excerpt}\n"
        "규칙:\n"
        "- 추측하거나 확인되지 않은 안전 보증을 작성하지 마세요.\n"
        "- 원문 성분(EN)과 한국어 요약, 알레르기/교차접촉 문구, 출처를 구분해 정리하세요."
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }
    body = post_gemini_with_retry(
        api_key=api_key,
        model=model,
        payload=payload,
        max_retries=max_retries,
        base_sleep=base_sleep,
    )

    candidate = (body.get("candidates") or [{}])[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    summary = "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()

    chunks = ((candidate.get("groundingMetadata") or {}).get("groundingChunks")) or []
    sources = []
    seen_uris = set()
    for ch in chunks:
        web = ch.get("web") or {}
        uri = (web.get("uri") or "").strip()
        if uri and uri not in seen_uris:
            seen_uris.add(uri)
            sources.append({"title": (web.get("title") or "").strip(), "uri": uri})

    return {"summary": summary, "sources": sources}


def call_gemini_extract(
    api_key: str,
    model: str,
    row_map: dict,
    page_excerpt: str,
    grounded: dict,
    max_retries: int,
    base_sleep: float,
) -> dict:
    """Step 2: Structure grounded findings into the Products sheet schema."""
    context = {
        "existing_row": row_map,
        "page_excerpt": page_excerpt,
        "grounded_summary": grounded.get("summary", ""),
        "grounded_sources": grounded.get("sources", []),
    }
    prompt = (
        "당신은 Dairy Free Korea의 제품 데이터 구조화 어시스턴트입니다.\n"
        "제공된 existing_row, page_excerpt, grounded_summary, grounded_sources만 사용해 "
        "스키마 필드를 채우세요.\n"
        "규칙:\n"
        "1. 추측이나 허위 알레르기 안전 보증을 절대 쓰지 마세요.\n"
        "2. 교차접촉 정보가 불명확하면 '확인 필요(제조사 포장 재확인)'로 적으세요.\n"
        "3. Ingredients (EN)과 Ingredients (KR)은 한 줄에 한 항목씩 줄바꿈으로 구분하세요.\n"
        "4. Verification source URL에는 grounded_sources 중 가장 신뢰할 수 있는 공식/판매처 URL을 넣으세요.\n"
        "5. 확인되지 않은 값은 빈 문자열('')로 두세요.\n\n"
        f"{json.dumps(context, ensure_ascii=False, indent=2)}"
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
        },
    }
    body = post_gemini_with_retry(
        api_key=api_key,
        model=model,
        payload=payload,
        max_retries=max_retries,
        base_sleep=base_sleep,
    )

    candidates = body.get("candidates") or []
    parts = ((candidates[0].get("content") or {}).get("parts")) if candidates else []
    text = (parts[0].get("text") if parts else "") or "{}"
    return json.loads(text)


def pick_verification_url(row_map: dict, extracted: dict, grounded: dict) -> str:
    existing_verify = (row_map.get("Verification source URL") or "").strip()
    if existing_verify.startswith(("http://", "https://")):
        return existing_verify

    extracted_url = (extracted.get("Verification source URL") or "").strip()
    sources = grounded.get("sources") or []
    source_uris = {s["uri"] for s in sources if s.get("uri")}

    # Prefer URL actually returned by grounding chunks; otherwise fall back to first source URI
    if extracted_url in source_uris:
        return extracted_url
    if sources:
        return sources[0]["uri"]
    if extracted_url.startswith(("http://", "https://")):
        return extracted_url
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Enrich Research rows in Products sheet")
    parser.add_argument("--sheet-id", default=os.environ.get("SHEET_ID", ""))
    parser.add_argument("--sa-json", default=os.environ.get("GCP_SA_KEY_JSON", ""))
    parser.add_argument("--api-key", default=os.environ.get("GEMINI_API_KEY", ""))
    parser.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"))
    parser.add_argument("--tab", default="Products")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--sleep", type=float, default=5.0, help="Seconds to sleep between rows")
    parser.add_argument("--max-retries", type=int, default=4)
    parser.add_argument("--skip-grounding", action="store_true")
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

        if args.skip_grounding:
            grounded = {"summary": "", "sources": []}
        else:
            grounded = search_product_grounding(
                api_key=args.api_key,
                model=args.model,
                row_map=row_map,
                page_excerpt=excerpt,
                max_retries=args.max_retries,
                base_sleep=args.sleep,
            )

        extracted = call_gemini_extract(
            api_key=args.api_key,
            model=args.model,
            row_map=row_map,
            page_excerpt=excerpt,
            grounded=grounded,
            max_retries=args.max_retries,
            base_sleep=args.sleep,
        )

        chosen_source_url = pick_verification_url(row_map, extracted, grounded)
        if chosen_source_url:
            extracted["Verification source URL"] = chosen_source_url
            if not (row_map.get("Verified on") or "").strip():
                extracted["Verified on"] = today_utc

        for col_name in TARGET_COLUMNS:
            if col_name not in col_idx:
                continue
            i = col_idx[col_name]
            existing_val = row[i].strip() if i < len(row) else ""
            new_val = (extracted.get(col_name) or "").strip()
            if not existing_val and new_val:
                updates.append(
                    {
                        "range": f"{args.tab}!{col_to_letter(i)}{row_num}",
                        "values": [[new_val]],
                    }
                )

        # Move to Needs review for human verification before Ready/Posted
        updates.append(
            {
                "range": f"{args.tab}!{col_to_letter(status_i)}{row_num}",
                "values": [["Needs review"]],
            }
        )
        if "Editor notes" in col_idx:
            ei = col_idx["Editor notes"]
            prev_note = row[ei].strip() if ei < len(row) else ""
            src_count = len(grounded.get("sources") or [])
            auto_note = f"[auto-enriched {today_utc} via {args.model}, sources={src_count}]"
            merged_note = (
                f"{prev_note} {auto_note}".strip() if auto_note not in prev_note else prev_note
            )
            updates.append(
                {
                    "range": f"{args.tab}!{col_to_letter(ei)}{row_num}",
                    "values": [[merged_note]],
                }
            )

        processed += 1
        pid = row_map.get("Product ID", "")
        print(
            f"Prepared enrichment for row {row_num} ({pid}) "
            f"with {len(grounded.get('sources') or [])} grounded source(s)"
        )
        if args.sleep > 0 and processed < args.limit:
            time.sleep(args.sleep)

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
