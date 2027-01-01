#!/usr/bin/env python3
"""
enrich_research_rows.py

Google Sheets 'Products' 탭(4행 헤더, 28컬럼 기준)에서
최소한 'Product name (display)'와 'Product URL'만 입력된 행(또는 Queue status == 'Research' / 빈 값)을 찾아
1) 빈 Product ID / Publish order 자동 채번
2) Product URL 페이지 HTML/텍스트 추출 (그라운딩 없이도 공식 성분·설명 보강 가능)
3) 기존 작성 행을 few-shot 스타일 예시로 삼아 Gemini API로 28컬럼 JSON 구조화
4) 기존 값이 있는 셀은 보호하면서 시트에 업데이트하고 Queue status를 'Needs review'로 변경

필수 환경변수:
  - GEMINI_API_KEY
  - GOOGLE_SHEET_ID
  - GOOGLE_SERVICE_ACCOUNT_JSON  (서비스 계정 JSON 본문 또는 파일 경로)

선택 환경변수:
  - GOOGLE_SHEET_TAB (기본값: Products)
  - GEMINI_MODEL (기본값: gemini-3.5-flash-lite)
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

# Google Sheets API (gspread 대신 표준 google-api-python-client 사용 가능; 여기서는 gspread 우선 지원)
try:
    import gspread
    from google.oauth2.service_account import Credentials
except ImportError:
    gspread = None
    Credentials = None

HEADER_ROW_INDEX = 4  # 1-based (Google Sheets 4행이 헤더)
DATA_START_ROW = 5    # 1-based

TARGET_FIELDS = [
    "Brand",
    "Category",
    "Country / seller",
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
    "Net weight / size",
    "Price / currency",
]

# 자동 덮어쓰기를 피해야 하는 보호 컬럼
PROTECTED_COLUMNS = {
    "Product ID",
    "Publish order",
    "Queue status",
    "Product name (display)",
    "Product URL",
    "Ghost post ID",
    "Posted at",
}


def load_service_account_creds():
    if gspread is None or Credentials is None:
        raise RuntimeError(
            "gspread 및 google-auth가 필요합니다. `pip install gspread google-auth requests`를 실행하세요."
        )
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        raise RuntimeError("환경변수 GOOGLE_SERVICE_ACCOUNT_JSON이 설정되지 않았습니다.")

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive.readonly",
    ]
    if raw.startswith("{"):
        info = json.loads(raw)
        return Credentials.from_service_account_info(info, scopes=scopes)
    if os.path.exists(raw):
        return Credentials.from_service_account_file(raw, scopes=scopes)
    raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON이 유효한 JSON 문자열이나 파일 경로가 아닙니다.")


def slugify_id_part(text: str, max_len: int = 24) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", (text or "").upper()).strip("-")
    if not cleaned:
        return "ITEM"
    return cleaned[:max_len].strip("-")


def generate_product_id(name: str, existing_ids: set[str]) -> str:
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).strftime("%Y%m%d")
    base = f"DF-{today}-{slugify_id_part(name)}"
    if base not in existing_ids:
        return base
    idx = 2
    while f"{base}-{idx}" in existing_ids:
        idx += 1
    return f"{base}-{idx}"


def next_publish_order(rows: List[List[str]], col_map: Dict[str, int]) -> int:
    idx = col_map.get("Publish order")
    if idx is None:
        return 1
    max_order = 0
    for r in rows:
        if idx < len(r):
            val = str(r[idx]).strip()
            if val.isdigit():
                max_order = max(max_order, int(val))
    return max_order + 1


def fetch_page_context(url: str, timeout: int = 15) -> str:
    """Product URL에서 메타 설명/본문 텍스트를 간단히 추출합니다."""
    if not url or not url.startswith(("http://", "https://")):
        return ""
    try:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}/" if parts.scheme and parts.netloc else ""

        if origin:
          headers["Referer"] = origin

        resp = requests.get(
            url,
            timeout=timeout,
            headers={
              "User-Agent": (
                  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0.0.0 Safari/537.36"
              ),
              "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
              "Accept-Language": "en-CA,en;q=0.9,ko;q=0.8",
              "Referer": origin,
              "Upgrade-Insecure-Requests": "1",
          },
        )
        if resp.status_code >= 400:
            return f"[HTTP {resp.status_code} while fetching URL]"
        raw_html = resp.text

        # script/style 제거 후 텍스트 정제
        cleaned = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
        # og:image 힌트 추출
        og_imgs = re.findall(
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            raw_html,
            flags=re.I,
        )
        text = re.sub(r"<[^>]+>", " ", cleaned)
        text = html.unescape(text)
        text = re.sub(r"\s+", " ", text).strip()

        parts = []
        if og_imgs:
            parts.append("OG_IMAGE_CANDIDATES: " + " | ".join(dict.fromkeys(og_imgs[:3])))
        parts.append("PAGE_TEXT_EXCERPT: " + text[:7000])
        return "\n".join(parts)
    except Exception as e:
        return f"[URL fetch error: {e}]"


def pick_style_examples(rows: List[List[str]], header: List[str], col_map: Dict[str, int], limit: int = 2) -> List[Dict[str, str]]:
    """기존 Posted/Needs review 행 중 내용이 충실한 행을 few-shot 예시로 선택합니다."""
    examples = []
    status_idx = col_map.get("Queue status")
    ing_en_idx = col_map.get("Ingredients (EN)")
    for r in rows:
        status = r[status_idx].strip() if status_idx is not None and status_idx < len(r) else ""
        ing_en = r[ing_en_idx].strip() if ing_en_idx is not None and ing_en_idx < len(r) else ""
        if status in ("Posted", "Ready", "Needs review") and ing_en:
            ex = {}
            for field in ["Product name (display)", "Product URL"] + TARGET_FIELDS:
                i = col_map.get(field)
                if i is not None and i < len(r):
                    ex[field] = r[i]
            examples.append(ex)
            if len(examples) >= limit:
                break
    return examples


def call_gemini(
    api_key: str,
    model: str,
    product_name: str,
    product_url: str,
    page_context: str,
    examples: List[Dict[str, str]],
    skip_grounding: bool = False,
    max_retries: int = 4,
) -> Dict[str, str]:
    today_str = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).strftime("%Y-%m-%d")

    system_prompt = (
        "You are a data normalizer for the Dairy-Free Korea 'Products' Google Sheet (28 columns).\n"
        "Follow these strict rules:\n"
        "1. Return ONLY a valid JSON object containing exactly the requested keys.\n"
        "2. Match the bullet ('• ') style, tone, and Korean/English pairing of the style examples.\n"
        "3. Keep 'Ingredients (EN)' and 'Ingredients (KR)' aligned line-by-line (same number of bullets).\n"
        "4. Never invent prices, allergen clearances, shared-facility claims, or image URLs.\n"
        "   - If price is unknown, write 'KRW/CAD · 판매 가격 미확인 (게시 전 확인 필요)'.\n"
        "   - If cross-contact info is absent, state clearly that it was not found on the official page.\n"
        "   - If image URL is not explicitly present in the context, leave '' .\n"
        f"5. Set 'Verified on' to '{today_str}' and 'Verification source URL' to the official URL used.\n"
    )

    user_prompt = json.dumps(
        {
            "target_fields": TARGET_FIELDS,
            "product_input": {
                "Product name (display)": product_name,
                "Product URL": product_url,
            },
            "fetched_page_context": page_context,
            "style_examples": examples,
        },
        ensure_ascii=False,
        indent=2,
    )

    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload: Dict[str, Any] = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    if not skip_grounding:
        payload["tools"] = [{"google_search": {}}]

    last_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.post(
                endpoint,
                params={"key": api_key},
                json=payload,
                timeout=60,
            )
            if resp.status_code == 429:
                wait = min(60, 5 * (2 ** (attempt - 1)))
                print(f"  [WARN] 429 Rate Limit. {wait}초 대기 후 재시도 ({attempt}/{max_retries})...")
                time.sleep(wait)
                continue
            resp.raise_for_status()
            data = resp.json()
            text = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            ).strip()
            # 코드블록 감쌈 방어
            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                raise ValueError("Gemini 응답이 JSON 객체가 아닙니다.")
            return {k: str(parsed.get(k, "") or "").strip() for k in TARGET_FIELDS}
        except Exception as e:
            last_err = e
            wait = min(30, 3 * attempt)
            print(f"  [WARN] Gemini 호출 실패 ({attempt}/{max_retries}): {e} -> {wait}초 후 재시도")
            time.sleep(wait)
    raise RuntimeError(f"Gemini API 호출 최종 실패: {last_err}")


def col_letter(col_idx_1based: int) -> str:
    result = ""
    n = col_idx_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Enrich minimal Research rows in Google Sheets using Gemini.")
    parser.add_argument("--sheet-id", default=os.environ.get("GOOGLE_SHEET_ID", ""), help="Google Sheet ID")
    parser.add_argument("--tab", default=os.environ.get("GOOGLE_SHEET_TAB", "Products"), help="Worksheet tab name")
    parser.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"), help="Gemini model name")
    parser.add_argument("--skip-grounding", action="store_true", help="Disable google_search grounding tool (avoids 429)")
    parser.add_argument("--sleep", type=float, default=5.0, help="Seconds to sleep between rows")
    parser.add_argument("--limit", type=int, default=10, help="Max rows to process in one run")
    parser.add_argument("--dry-run", action="store_true", help="Do not write changes back to Google Sheets")
    parser.add_argument("--overwrite-existing", action="store_true", help="Overwrite non-empty target fields")
    args = parser.parse_args()

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[ERROR] 환경변수 GEMINI_API_KEY가 필요합니다.", file=sys.stderr)
        return 1
    if not args.sheet_id:
        print("[ERROR] GOOGLE_SHEET_ID 또는 --sheet-id 인자가 필요합니다.", file=sys.stderr)
        return 1

    creds = load_service_account_creds()
    gc = gspread.authorize(creds)
    ws = gc.open_by_key(args.sheet_id).worksheet(args.tab)

    all_values = ws.get_all_values()
    if len(all_values) < HEADER_ROW_INDEX:
        print("[ERROR] 시트에 4행 헤더가 없습니다.", file=sys.stderr)
        return 1

    header = [h.strip() for h in all_values[HEADER_ROW_INDEX - 1]]
    col_map = {name: i for i, name in enumerate(header)}
    data_rows = all_values[DATA_START_ROW - 1 :]

    required_cols = ["Product ID", "Publish order", "Queue status", "Product name (display)", "Product URL"]
    missing_cols = [c for c in required_cols if c not in col_map]
    if missing_cols:
        print(f"[ERROR] 필수 헤더 컬럼이 없습니다: {missing_cols}", file=sys.stderr)
        return 1

    existing_ids = {
        r[col_map["Product ID"]].strip()
        for r in data_rows
        if col_map["Product ID"] < len(r) and r[col_map["Product ID"]].strip()
    }
    order_counter = next_publish_order(data_rows, col_map)
    examples = pick_style_examples(data_rows, header, col_map, limit=2)

    print(
        f"Loaded {len(data_rows)} data rows from '{args.tab}'. "
        f"Next Publish order={order_counter}, style examples={len(examples)}, "
        f"model={args.model}, skip_grounding={args.skip_grounding}"
    )

    processed = 0
    for offset, row in enumerate(data_rows):
        if processed >= args.limit:
            break
        sheet_row_num = DATA_START_ROW + offset

        # 행 길이를 헤더 길이에 맞춰 패딩
        padded = row + [""] * max(0, len(header) - len(row))
        status = padded[col_map["Queue status"]].strip()
        name = padded[col_map["Product name (display)"]].strip()
        url = padded[col_map["Product URL"]].strip()
        pid = padded[col_map["Product ID"]].strip()
        porder = padded[col_map["Publish order"]].strip()

        # 최소 입력(이름 + URL)이 있고 상태가 Research이거나 비어 있는 행만 처리
        if not name or not url:
            continue
        if status not in ("", "Research"):
            continue

        print(f"[{processed+1}/{args.limit}] Row {sheet_row_num}: {name} ({url})")

        updates: List[Tuple[str, str]] = []
        if not pid:
            pid = generate_product_id(name, existing_ids)
            existing_ids.add(pid)
            updates.append((f"{col_letter(col_map['Product ID'] + 1)}{sheet_row_num}", pid))
            print(f"  -> Auto Product ID: {pid}")

        if not porder:
            porder = str(order_counter)
            order_counter += 1
            updates.append((f"{col_letter(col_map['Publish order'] + 1)}{sheet_row_num}", porder))
            print(f"  -> Auto Publish order: {porder}")

        page_context = fetch_page_context(url)
        enriched = call_gemini(
            api_key=api_key,
            model=args.model,
            product_name=name,
            product_url=url,
            page_context=page_context,
            examples=examples,
            skip_grounding=args.skip_grounding,
        )

        for field, value in enriched.items():
            if field in PROTECTED_COLUMNS or field not in col_map:
                continue
            c_idx = col_map[field]
            current_val = padded[c_idx].strip()
            if current_val and not args.overwrite_existing:
                continue
            if value:
                cell_a1 = f"{col_letter(c_idx + 1)}{sheet_row_num}"
                updates.append((cell_a1, value))

        # 보강 완료 후 상태를 'Needs review'로 전환
        status_cell = f"{col_letter(col_map['Queue status'] + 1)}{sheet_row_num}"
        updates.append((status_cell, "Needs review"))

        if args.dry_run:
            print(f"  [DRY-RUN] {len(updates)}개 셀 업데이트 예정 (Product ID={pid}, order={porder})")
            print(json.dumps(enriched, ensure_ascii=False, indent=2)[:800])
        else:
            batch_data = [{"range": rng, "values": [[val]]} for rng, val in updates]
            ws.batch_update(batch_data, value_input_option="RAW")
            print(f"  [OK] {len(updates)}개 셀 업데이트 완료 -> Queue status='Needs review'")

        processed += 1
        if processed < args.limit and args.sleep > 0:
            time.sleep(args.sleep)

    print(f"Done. Processed {processed} row(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
