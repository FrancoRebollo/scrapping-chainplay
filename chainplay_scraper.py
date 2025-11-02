#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Scrapes game rows from chainplay.gg list view into CSV/Excel.

Columns extracted (per screenshot):
- rank (optional)
- name (game name)
- ticker (small symbol under name, if present)
- blockchains (icons -> alt/title text, joined by '|')
- genre
- platforms (icons -> alt/title text, joined by '|')
- price_usd
- change_24h_pct
- volume_usd
- market_cap_usd

Notes:
- Pagination assumed via ?page={n}. Adjust build_page_url() if needed.
- If the site loads via JS and "requests" returns no rows, you may need to:
  (a) try a different listing URL, or
  (b) inspect DevTools → Network (XHR/fetch) and swap to that JSON endpoint.
"""

import argparse
import re
import sys
import time
from typing import List, Dict

import requests
from bs4 import BeautifulSoup
import pandas as pd

BASE_URL = "https://chainplay.gg/"
LIST_PATH = ""  # empty means homepage list; change if needed (e.g., "games/")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

MONEY_RE = re.compile(r"[-+]?\$?\s*([\d,]+(?:\.\d+)?)")
PCT_RE = re.compile(r"[-+]?\d+(?:\.\d+)?\s*%")

def parse_money(text: str):
    """Return float from money-like strings: '$68,746,683' -> 68746683.0."""
    if not text:
        return None
    m = MONEY_RE.search(text.replace("\xa0", " ").strip())
    if not m:
        return None
    val = m.group(1).replace(",", "")
    try:
        return float(val)
    except Exception:
        return None

def parse_percent(text: str):
    """Return float percent: '3.58%' -> 3.58; '-2.1 %' -> -2.1."""
    if not text:
        return None
    m = PCT_RE.search(text.replace("\xa0", " ").strip())
    if not m:
        return None
    try:
        return float(m.group(0).replace("%", "").strip())
    except Exception:
        return None

def text_or_none(el):
    return el.get_text(strip=True) if el else None

def join_icon_labels(cell):
    """
    Extract icon labels (alt/title/aria-label) from <img> or <svg> wrappers.
    Fallback to visible text if present.
    """
    labels = []

    # Images
    for img in cell.select("img"):
        for key in ("alt", "title", "aria-label"):
            if img.get(key):
                labels.append(img[key].strip())
                break

    # SVGS with title tags
    for title in cell.select("svg title"):
        if title.text.strip():
            labels.append(title.text.strip())

    # Fallback: any text chips/badges
    txt = cell.get_text(" ", strip=True)
    if txt and len(txt) < 80:
        # Avoid swallowing entire cell text when icons are present; keep minimal
        # de-duplicate labels if text overlaps
        if not labels:
            labels.append(txt)

    # De-duplicate while preserving order
    seen = set()
    out = []
    for x in labels:
        if x not in seen:
            out.append(x)
            seen.add(x)
    return " | ".join(out) if out else None

def extract_row(tr) -> Dict:
    """
    Try mapping columns by index. Adjust selectors if DOM differs.
    Expected cells (by screenshot):
      0: rank/heart
      1: name + ticker
      2: blockchain icons
      3: genre
      4: platform icons
      5: price
      6: 24h
      7: volume
      8: market cap
      9: last 7d (ignored)
    """
    tds = tr.find_all(["td", "div"], recursive=False)
    if len(tds) < 8:  # be lenient
        tds = tr.select("td")
    if len(tds) < 8:
        raise ValueError("Unexpected row structure")

    def safe(idx):
        return tds[idx] if idx < len(tds) else None

    # rank (optional)
    rank = text_or_none(safe(0))

    # name + ticker usually inside cell 1
    name_cell = safe(1)
    name = None
    ticker = None
    if name_cell:
        # name likely in <a> or strong span
        a = name_cell.select_one("a, strong, span")
        name = text_or_none(a) or text_or_none(name_cell)

        # ticker often a small uppercase near name
        small = name_cell.find("small")
        if small:
            tk = small.get_text(strip=True)
            # Clean something like "(SAND)" or "SAND"
            tk = re.sub(r"^[\(\[]|[\)\]]$", "", tk)
            ticker = tk

    blockchains = join_icon_labels(safe(2))
    genre = text_or_none(safe(3))
    platforms = join_icon_labels(safe(4))
    price_usd = parse_money(text_or_none(safe(5)))
    change_24h_pct = parse_percent(text_or_none(safe(6)))
    volume_usd = parse_money(text_or_none(safe(7)))
    market_cap_usd = parse_money(text_or_none(safe(8))) if len(tds) > 8 else None

    return {
        "rank": rank,
        "name": name,
        "ticker": ticker,
        "blockchains": blockchains,
        "genre": genre,
        "platforms": platforms,
        "price_usd": price_usd,
        "change_24h_pct": change_24h_pct,
        "volume_usd": volume_usd,
        "market_cap_usd": market_cap_usd,
    }

def build_page_url(page: int) -> str:
    """
    Many list pages use ?page=N. If chainplay.gg uses a different pattern,
    adjust here (e.g., '?p=', '/page/N', or add sorting params).
    """
    base = BASE_URL.rstrip("/")
    path = LIST_PATH.strip("/")
    if path:
        base = f"{base}/{path}"
    if page <= 1:
        return base + "/"
    return f"{base}/?page={page}"

def fetch_html(url: str) -> str:
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.text

def parse_table_rows(html: str) -> List[Dict]:
    soup = BeautifulSoup(html, "lxml")

    # Try common patterns: a table, or a div-based table/grid
    table = soup.select_one("table")
    rows = []
    if table:
        for tr in table.select("tbody tr"):
            try:
                rows.append(extract_row(tr))
            except Exception:
                continue

    # Fallback: list structured rows (divs)
    if not rows:
        for tr in soup.select("div table, div[class*=table] tbody tr"):
            try:
                rows.append(extract_row(tr))
            except Exception:
                continue

    # As a last resort, try any <tr> on page
    if not rows:
        for tr in soup.select("tr"):
            try:
                rows.append(extract_row(tr))
            except Exception:
                continue

    return rows

def crawl(limit: int, max_pages: int = 100, delay: float = 1.0) -> List[Dict]:
    results: List[Dict] = []
    for page in range(1, max_pages + 1):
        url = build_page_url(page)
        print(f"[INFO] Fetching page {page}: {url}")
        try:
            html = fetch_html(url)
        except Exception as e:
            print(f"[WARN] Failed to fetch page {page}: {e}")
            break

        rows = parse_table_rows(html)
        if not rows:
            print("[INFO] No rows found on this page; stopping.")
            break

        for r in rows:
            if r.get("name"):
                results.append(r)
            if len(results) >= limit:
                print(f"[INFO] Reached limit: {limit}")
                return results

        time.sleep(delay)
    return results

def main():
    ap = argparse.ArgumentParser(description="Scrape ChainPlay list into CSV/Excel.")
    ap.add_argument("--limit", type=int, default=400, help="Max rows to collect")
    ap.add_argument("--csv", default="chainplay_games.csv", help="CSV output path")
    ap.add_argument("--xlsx", default=None, help="Excel output path (optional)")
    ap.add_argument("--delay", type=float, default=1.0, help="Delay between pages (sec)")
    ap.add_argument("--max-pages", type=int, default=100, help="Safety cap for pages")
    args = ap.parse_args()

    data = crawl(limit=args.limit, max_pages=args.max_pages, delay=args.delay)

    if not data:
        print("[ERROR] No data collected. The site may be JS-rendered or selectors changed.")
        print("Try opening DevTools → Network → XHR to find a JSON endpoint and adapt the script.")
        sys.exit(2)

    df = pd.DataFrame(data)
    df.to_csv(args.csv, index=False)
    print(f"[OK] Wrote CSV: {args.csv}")

    if args.xlsx:
        df.to_excel(args.xlsx, index=False)
        print(f"[OK] Wrote Excel: {args.xlsx}")

if __name__ == "__main__":
    main()
