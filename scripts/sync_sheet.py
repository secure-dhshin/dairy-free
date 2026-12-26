#!/usr/bin/env python3
"""
Google Sheets (Products tab, gid=864345434) -> static JSON sync script.
Uses Python standard library only (zero pip install required).

Exact Sheet structure:
- Rows 1-2: Title & instructions
- Row 3: Blank
- Row 4: Actual header row (28 columns)
- Rows 5+: Product rows
"""

import argparse
import csv
import io
import json
import sys
import urllib.request
from collections import Counter
from datetime import datetime, timezone

REQUIRED_HEADERS = {"Product ID", "Queue status", "Product name (display)", "Category"}

DEFAULT_CSV_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1H1aLDN8DppQx9ylydU5idQ_GHeRAr-LSQ2JDmLQI9-4"
    "/export?format=csv&gid=864345434"
)


def split_bullets(value: str) -> list[str]:
    if not value:
        return []
    items = []
    for line in value.replace("\r\n", "\n").split("\n"):
        cleaned = line.strip().lstrip("•*-·").strip()
        if cleaned:
            items.append(cleaned)
    return items


def split_lines(value: str) -> list[str]:
    if not value:
        return []
    return [line.strip() for line in value.replace("\r\n", "\n").split("\n") if line.strip()]


def parse_order(value: str) -> float:
    try:
        return float(str(value).strip())
    except (ValueError, TypeError):
        return 999999.0


def fetch_csv_text(url: str | None, input_file: str | None) -> str:
    if input_file:
        with open(input_file, "r", encoding="utf-8-sig") as f:
            return f.read()
    target_url = (url or DEFAULT_CSV_URL).strip()
    if not target_url:
        raise ValueError("SHEET_CSV_URL is empty. Provide --url or --input.")
    req = urllib.request.Request(
        target_url,
        headers={"User-Agent": "dairy-free-catalog-sync/1.0"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    return raw.decode("utf-8-sig")


def find_header_index(rows: list[list[str]]) -> int:
    for idx, row in enumerate(rows[:10]):
        row_set = {cell.strip() for cell in row if cell and cell.strip()}
        if REQUIRED_HEADERS.issubset(row_set):
            return idx
    raise ValueError(
        f"Could not find header row containing {sorted(REQUIRED_HEADERS)} in first 10 rows."
    )


def normalize_row(raw: dict[str, str]) -> dict:
    def g(col: str) -> str:
        return (raw.get(col) or "").strip()

    product_images = split_lines(g("Product image URLs (one per line)"))
    usage_images = split_lines(g("Usage image URLs (one per line)"))
    primary_image = g("Image URL") or (product_images[0] if product_images else "")

    retailer_url = g("Retailer / purchase link")
    product_url = g("Product URL")
    purchase_url = retailer_url or product_url

    tags = [t.strip() for t in g("Tags").split(",") if t.strip()]
    cross_contact = split_bullets(g("Cross-contact warning"))
    cross_contact_text = " ".join(cross_contact)
    cross_contact_unconfirmed = any(
        kw in cross_contact_text for kw in ("확인되지 않음", "not found", "확인 필요", "confirm")
    )

    return {
        "id": g("Product ID"),
        "publish_order": parse_order(g("Publish order")),
        "queue_status": g("Queue status"),
        "name_display": g("Product name (display)"),
        "name_en": g("Product name (EN)"),
        "editorial_title": g("Editorial title"),
        "brand": g("Brand"),
        "category": g("Category"),
        "country_seller": g("Country / seller"),
        "product_url": product_url,
        "image_url": primary_image,
        "image_fallback_used": (not g("Image URL")) and bool(product_images),
        "product_image_urls": product_images,
        "usage_image_urls": usage_images,
        "retailer_url": retailer_url,
        "purchase_url": purchase_url,
        "has_retailer_link": bool(retailer_url),
        "net_weight": g("Net weight / size"),
        "price_currency": g("Price / currency"),
        "allergen_statement": split_bullets(g("Allergen statement")),
        "ingredient_check": split_bullets(g("Ingredient check")),
        "cross_contact_warning": cross_contact,
        "cross_contact_unconfirmed": cross_contact_unconfirmed,
        "ingredients_en": split_bullets(g("Ingredients (EN)")),
        "ingredients_kr": split_bullets(g("Ingredients (KR)")),
        "short_review": split_bullets(g("Short review")),
        "tags": tags,
        "verification_source_url": g("Verification source URL"),
        "verified_on": g("Verified on"),
        "posted_at": g("Posted at"),
        "editor_notes": g("Editor notes"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync Products Google Sheet tab to JSON")
    parser.add_argument("--url", default="", help="Google Sheet CSV export URL")
    parser.add_argument("--input", default="", help="Local CSV file path (for offline testing)")
    parser.add_argument("--out", default="site/data/products.json", help="Output JSON path")
    parser.add_argument(
        "--statuses",
        default="Posted",
        help="Comma-separated Queue status values to publish (use ALL to include every row)",
    )
    parser.add_argument(
        "--include-id",
        action="append",
        default=[],
        help="Specific Product ID to include in output even if Queue status is outside --statuses (repeatable)",
    )
    args = parser.parse_args()

    csv_text = fetch_csv_text(args.url or None, args.input or None)
    all_rows = list(csv.reader(io.StringIO(csv_text)))
    if not all_rows:
        raise ValueError("CSV input is empty.")

    header_idx = find_header_index(all_rows)
    headers = [h.strip() for h in all_rows[header_idx]]

    parsed_rows = []
    for row in all_rows[header_idx + 1 :]:
        if not any(cell.strip() for cell in row):
            continue
        padded = row + [""] * max(0, len(headers) - len(row))
        record = dict(zip(headers, padded[: len(headers)]))
        if not (record.get("Product ID") or "").strip():
            continue
        parsed_rows.append(normalize_row(record))

    status_counts = Counter(r["queue_status"] for r in parsed_rows)

    allowed_raw = [s.strip() for s in args.statuses.split(",") if s.strip()]
    include_ids = {pid.strip() for pid in args.include_id if pid and pid.strip()}

    if any(s.upper() == "ALL" for s in allowed_raw):
        published = list(parsed_rows)
    else:
        allowed_lower = {s.lower() for s in allowed_raw}
        published = [
            r
            for r in parsed_rows
            if r["queue_status"].lower() in allowed_lower or r["id"] in include_ids
        ]

    # Deduplicate by Product ID while preserving deterministic ordering
    deduped = {}
    for r in published:
        deduped[r["id"]] = r
    published = sorted(deduped.values(), key=lambda r: (r["publish_order"], r["id"]))

    included_ids_found = sorted({r["id"] for r in published if r["id"] in include_ids})
    missing_include_ids = sorted(include_ids - set(included_ids_found))
    if missing_include_ids:
        print(
            f"[WARN] --include-id not found in sheet: {missing_include_ids}",
            file=sys.stderr,
        )

    warnings = []
    for r in parsed_rows:
        if not r["image_url"]:
            warnings.append(f"[WARN] {r['id']}: missing image URL")
        if not r["net_weight"]:
            warnings.append(f"[WARN] {r['id']}: missing Net weight / size")

    categories = Counter(r["category"] for r in published if r["category"])
    brands = Counter(r["brand"] for r in published if r["brand"])

    payload = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_tab": "Products",
        "header_row_detected": header_idx + 1,
        "published_status_filter": allowed_raw,
        "included_ids": included_ids_found,
        "total_rows_in_sheet": len(parsed_rows),
        "published_count": len(published),
        "status_counts": dict(status_counts),
        "category_counts": dict(categories),
        "brand_counts": dict(brands),
        "products": published,
    }

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(
        f"Synced {len(published)}/{len(parsed_rows)} rows "
        f"(header row={header_idx + 1}, filter={allowed_raw}, include_id={included_ids_found}) -> {args.out}"
    )
    if warnings:
        print(f"Data quality warnings ({len(warnings)}):")
        for w in warnings[:10]:
            print(" ", w)
        if len(warnings) > 10:
            print(f"  ... and {len(warnings) - 10} more")
    return 0


if __name__ == "__main__":
    sys.exit(main())
