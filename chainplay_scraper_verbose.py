#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Verbose Chainplay scraper with console checkpoints.

Usage examples:
  python chainplay_scraper_verbose.py --limit 100 --csv out.csv --verbose
  python chainplay_scraper_verbose.py --limit 50 --csv out.csv --save-html page1.html

This prints checkpoints to the console so you can see exactly where it stops.
"""
import copy
import argparse
import re
import sys
import time
import sys
import logging
from typing import List, Dict
import json
from pathlib import Path
import requests
from bs4 import BeautifulSoup
from urllib.parse import urlparse
import pandas as pd
import logging
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Global session with retries/timeouts
session = requests.Session()
retry = Retry(
    total=3, connect=3, read=3,
    backoff_factor=0.5,
    status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods={"GET", "HEAD", "OPTIONS", "POST"},
)
adapter = HTTPAdapter(max_retries=retry)
session.mount("https://", adapter)
session.mount("http://", adapter)

# --- Config / constants ---
BASE_URL = "https://chainplay.gg/"
LIST_PATH = ""  # change if needed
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

def clean_txt(s):
    if not s: return ""
    return (s.replace("\u00a0"," ").replace("\u2009"," ").replace("—","-")
            .replace("–","-").strip())

def jget(obj, path: str):
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
        if cur is None:
            return None
    return cur

# --- Parsing helpers (same as before, small helper functions) ---
def parse_money(text: str):
    if not text:
        return None
    text = clean_txt(text)
    # ignore placeholders
    if text.lower() in {"n/a", "-", ""}: return None
    m = MONEY_RE.search(text)
    if not m: return None
    val = m.group(1).replace(",", "")
    try:
        return float(val)
    except Exception:
        return None

def parse_percent(text: str):
    if not text:
        return None
    text = clean_txt(text)
    if text.lower() in {"n/a", "-", ""}: return None
    m = PCT_RE.search(text)
    if not m: return None
    try:
        return float(m.group(0).replace("%","").strip())
    except Exception:
        return None

import copy

def fill_template(obj, page=None, cursor=None, limit=None):
    # Reemplaza valores string "{{page}}"/"{{cursor}}"/"{{limit}}" en un dict anidado
    def repl(v):
        if isinstance(v, str):
            if v == "{{page}}": return page
            if v == "{{cursor}}": return cursor
            if v == "{{limit}}": return limit
        return v

    def walk(x):
        if isinstance(x, dict):
            return {k: walk(repl(v)) for k,v in x.items()}
        if isinstance(x, list):
            return [walk(repl(v)) for v in x]
        return repl(x)

    return walk(copy.deepcopy(obj))


def text_or_none(el):
    return el.get_text(strip=True) if el else None


def join_icon_labels(cell):
    if not cell:
        return None

    labels = []

    # 1) Preferir alt/title/aria-label en <img>
    for img in cell.select("img"):
        for key in ("alt", "title", "aria-label"):
            if img.get(key):
                labels.append(img[key].strip())
                break

    # 2) Títulos en <svg><title>
    for title in cell.select("svg title"):
        if title.text.strip():
            labels.append(title.text.strip())

    # 3) Si aún no hay etiquetas, probar anchors con href semántico (platforms, chains, etc.)
    #    Ej: /platform/browser/ -> "browser"
    if not labels:
        for a in cell.select("a[href]"):
            href = a.get("href", "").strip()
            if not href:
                continue
            try:
                path = urlparse(href).path  # e.g., "/platform/browser/"
                # último segmento no vacío
                segs = [s for s in path.split("/") if s]
                if segs:
                    last = segs[-1]
                    # saltar "games", "genre", etc. si no aplica:
                    if last not in {"games", "genre", "chain", "platform"}:
                        labels.append(last.replace("-", " ").strip())
            except Exception:
                continue

    # 4) Como último recurso, texto visible corto
    if not labels:
        txt = cell.get_text(" ", strip=True)
        if txt and len(txt) < 80:
            labels.append(txt)

    # de-dup preservando orden
    seen, out = set(), []
    for x in labels:
        if x and x not in seen:
            out.append(x)
            seen.add(x)

    return " | ".join(out) if out else None

# --- Row extraction with try/except for per-row checkpointing ---
def extract_row(tr, verbose=False, mapping=None) -> Dict:
    if mapping:
        def sel(s):
            el = tr.select_one(s) if s else None
            return el

        def txt(s):
            el = sel(s)
            return el.get_text(strip=True) if el else None

        out = {
            "name": txt(mapping.get("name")),
            "ticker": txt(mapping.get("ticker")),
            "blockchains": (sel(mapping.get("blockchains")) and 
                            join_icon_labels(sel(mapping.get("blockchains"))) ) or txt(mapping.get("blockchains")),
            "genre": txt(mapping.get("genre")),
            "platforms": (sel(mapping.get("platforms")) and 
                          join_icon_labels(sel(mapping.get("platforms"))) ) or txt(mapping.get("platforms")),
            "price_usd": parse_money(txt(mapping.get("price_usd"))),
            "change_24h_pct": parse_percent(txt(mapping.get("change_24h_pct"))),
            "volume_usd": parse_money(txt(mapping.get("volume_usd"))),
            "market_cap_usd": parse_money(txt(mapping.get("market_cap_usd")))
        }
        if verbose: logging.debug(f"extract_row(map): {out.get('name')}")
        return out

    # fallback = your previous positional parsing...


# --- Page URL builder ---
def build_page_url(page: int) -> str:
    base = BASE_URL.rstrip("/")
    path = LIST_PATH.strip("/")
    if path:
        base = f"{base}/{path}"
    if page <= 1:
        return base + "/"
    return f"{base}/?page={page}"

# --- Fetch HTML with checkpoints ---
def fetch_html(url: str, verbose=False) -> str:
    logging.info(f"[CHECKPOINT] Fetching URL: {url}")
    try:
        resp = requests.get(url, headers=HEADERS, timeout=30)
        logging.info(f"[CHECKPOINT] HTTP status: {resp.status_code}")
        if verbose:
            logging.debug(f"[CHECKPOINT] Response headers: {resp.headers}")
        resp.raise_for_status()
        text = resp.text
        logging.info(f"[CHECKPOINT] Fetched HTML length: {len(text)} chars")
        return text
    except Exception as e:
        logging.error(f"[CHECKPOINT] fetch_html error: {e}")
        raise

# --- Parse table rows with checkpoints ---
def parse_table_rows(html: str, verbose=False,
                     container_selector: str | None = None,
                     row_selector: str | None = None,
                     mapping=None) -> list[dict]:
    from bs4 import BeautifulSoup
    import logging
    soup = BeautifulSoup(html, "lxml")

    # 1) Ubicar contenedor de la grilla
    container = soup
    if container_selector:
        container = soup.select_one(container_selector)
        if container is None:
            logging.warning(f"[CHECKPOINT] Container selector '{container_selector}' NO encontrado. Volviendo a 'soup' completo.")
            container = soup
        else:
            logging.info(f"[CHECKPOINT] Container encontrado por '{container_selector}'")

    rows = []

    # 2) Si te pasan un selector de filas explícito, usarlo
    if row_selector:
        rs = row_selector.strip()
        # Caso especial: hijos directos tipo "> tr"
        if rs.startswith(">"):
            tag = rs[1:].strip() or "tr"
            candidates = container.find_all(tag, recursive=False)
            logging.info(f"[CHECKPOINT] Direct children '{tag}': {len(candidates)} filas candidatas dentro del container")
        else:
            # Selector CSS normal
            candidates = container.select(rs)
            logging.info(f"[CHECKPOINT] Row selector '{row_selector}': {len(candidates)} filas candidatas dentro del container")

        for idx, node in enumerate(candidates, start=1):
            row = extract_row(node, verbose=verbose, mapping=mapping)
            if row and row.get("name"):
                rows.append(row)
            elif verbose:
                logging.debug(f"[CHECKPOINT] fila {idx} saltada (sin name)")

        logging.info(f"[CHECKPOINT] Filas parseadas con row_selector: {len(rows)}")
        return rows

    # 3) Sin row_selector: intentar tablas dentro del container
    tables = container.find_all("table")
    logging.info(f"[CHECKPOINT] Dentro del container: {len(tables)} <table> encontradas")
    if tables:
        for table in tables:
            tbody = table.select_one("tbody")
            candidates = tbody.find_all("tr") if tbody else table.find_all("tr")
            logging.info(f"[CHECKPOINT] tabla: {len(candidates)} <tr> candidatos")
            for idx, tr in enumerate(candidates, start=1):
                row = extract_row(node, verbose=verbose, mapping=mapping)
                if row and row.get("name"):
                    rows.append(row)
                elif verbose:
                    logging.debug(f"[CHECKPOINT] <tr> {idx} saltado (sin name)")
        if rows:
            logging.info(f"[CHECKPOINT] Filas parseadas en tablas del container: {len(rows)}")
            return rows

    # 4) Fallback: listas/divs tipo grilla dentro del container
    div_tables = container.select("div[class*=table], div[class*=list], div[class*=grid]")
    logging.info(f"[CHECKPOINT] Dentro del container: {len(div_tables)} contenedores tipo tabla/lista")
    for cont in div_tables:
        candidate_rows = cont.select("div[class*=row], div[class*=item], li")
        logging.info(f"[CHECKPOINT] contenedor DIV candidato: {len(candidate_rows)} items")
        for idx, item in enumerate(candidate_rows, start=1):
            row = extract_row(node, verbose=verbose, mapping=mapping)
            if row and row.get("name"):
                rows.append(row)
            elif verbose:
                logging.debug(f"[CHECKPOINT] item {idx} saltado (sin name)")

    logging.info(f"[CHECKPOINT] Filas parseadas en container (fallback): {len(rows)}")
    return rows

def crawl_json(api_url: str,
               items_path: str,
               next_cursor_path: str | None,
               page_param: str,
               page_start: int,
               cursor_param: str,
               page_size_param: str | None,
               page_size: int | None,
               limit: int,
               delay: float,
               verbose: bool,
               api_method: str = "POST",
               body_template: dict | None = None,
               extra_headers: dict | None = None) -> List[Dict]:

    results = []
    seen_keys = set()
    page = page_start
    cursor = None

    def build_params():
        params = {}
        if not next_cursor_path:
            # page mode
            params[page_param] = page
        if page_size_param and page_size:
            params[page_size_param] = page_size
        return params

    def build_body():
        if body_template is None:
            # fallback simple
            if next_cursor_path:
                body = {cursor_param: cursor, (page_size_param or "limit"): page_size or 50}
            else:
                body = {page_param: page, (page_size_param or "limit"): page_size or 50}
            return body
        return fill_template(body_template, page=page, cursor=cursor, limit=(page_size or 50))

    while True:
        headers = {**HEADERS, **(extra_headers or {})}

        if api_method.upper() == "GET":
            params = build_params()
            if next_cursor_path and cursor:
                params[cursor_param] = cursor
            logging.info(f"[JSON] GET {api_url} params={params}")
            resp = session.get(api_url, headers=headers, params=params, timeout=(10, 30))
        else:
            # POST con body (recomendado para este endpoint)
            body = build_body()
            logging.info(f"[JSON] POST {api_url} json={body}")
            resp = session.post(api_url, headers=headers, json=body, timeout=(10, 30))

            # si el server pide cursor en query además del body, podés mezclar: session.post(..., params={cursor:...})

        logging.info(f"[JSON] status={resp.status_code} bytes={len(resp.content)}")
        if resp.status_code >= 400:
            # Logueá una muestra del error para ajustar template
            try:
                logging.error(f"[JSON] error payload sample: {resp.text[:500]}")
            except Exception:
                pass
            resp.raise_for_status()

        data = resp.json()
        items = jget(data, items_path)
        if not items:
            logging.info("[JSON] No items; stopping.")
            break

        new_count = 0
        for it in items:
            # Ajustá estos campos según el JSON real
            name  = it.get("name") or it.get("title")
            slug  = (it.get("slug") or it.get("path") or it.get("url") or "")
            if slug and "/" in slug:
                slug = slug.rstrip("/").split("/")[-1]
            price = it.get("price") or it.get("price_usd")
            ch24  = it.get("change_24h") or it.get("changePercent")
            vol   = it.get("volume") or it.get("volume_usd")
            mcap  = it.get("market_cap") or it.get("marketCap")

            key = slug or name
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)

            results.append({
                "name": name,
                "slug": slug or None,
                "price_usd": parse_money(str(price)) if isinstance(price, str) else price,
                "change_24h_pct": parse_percent(str(ch24)) if isinstance(ch24, str) else ch24,
                "volume_usd": parse_money(str(vol)) if isinstance(vol, str) else vol,
                "market_cap_usd": parse_money(str(mcap)) if isinstance(mcap, str) else mcap,
            })
            new_count += 1

            if limit > 0 and len(results) >= limit:
                logging.info(f"[JSON] Reached limit {limit}")
                return results

        logging.info(f"[JSON] got={len(items)} new={new_count} total={len(results)}")

        # avanzar paginación
        if next_cursor_path:
            cursor = jget(data, next_cursor_path)
            if not cursor:
                logging.info("[JSON] No next cursor; done.")
                break
        else:
            page += 1

        time.sleep(delay)

    return results



# --- Crawler with checkpoints and debug saves ---
def crawl(limit: int,
          max_pages: int = 100,
          delay: float = 1.0,
          verbose=False,
          save_html_path=None,
          container_selector=None,
          row_selector=None,
          mapping=None) -> List[Dict]:
    results: List[Dict] = []
    seen_keys = set()  # p.ej. slugs o name
    last_url = None

    for page in range(1, max_pages + 1):
        url = build_page_url(page)

        # Si tu build_page_url devuelve siempre lo mismo, cortamos.
        if last_url is not None and url == last_url:
            logging.info(f"[PAGE] URL {url} no cambia entre páginas. Es SPA. Corto paginación HTML.")
            break
        last_url = url

        html = fetch_html(url, verbose=verbose)
        rows = parse_table_rows(...)

        if not rows:
            logging.info("[CHECKPOINT] No rows found; stopping.")
            break

        new_count = 0
        for r in rows:
            key = (r.get("slug") or r.get("name"))
            if not key:
                continue
            if key in seen_keys:
                continue
            seen_keys.add(key)
            results.append(r)
            if verbose:
                logging.debug(f"[APPEND] {key}")
            new_count += 1

            if limit > 0 and len(results) >= limit:
                logging.info(f"[CHECKPOINT] Reached overall limit: {limit}")
                return results

        logging.info(f"[PAGE] {page}: new={new_count}, total={len(results)}")
        if new_count == 0:
            logging.info("[PAGE] No hay filas nuevas. Corto.")
            break

        time.sleep(delay)

    return results

# --- Main / CLI ---
def main():
    import sys
    import logging
    import argparse
    import json
    from pathlib import Path

    ap = argparse.ArgumentParser(description="Verbose ChainPlay scraper with console checkpoints.")
    ap.add_argument("--limit", type=int, default=0, help="Max rows to collect (0 = ilimitado)")
    ap.add_argument("--csv", default="chainplay_games_verbose.csv", help="CSV output path")
    ap.add_argument("--container", default=None,
                    help="CSS selector del contenedor de la grilla (ej: '#gamesTable' o 'section.games-table')")
    ap.add_argument("--row-sel", default=None,
                    help="Selector CSS para las filas dentro del contenedor (ej: 'tbody tr' o 'div.row-item')")
    ap.add_argument("--xlsx", default=None, help="Excel output path (optional)")
    ap.add_argument("--delay", type=float, default=1.0, help="Delay between pages (sec)")
    ap.add_argument("--max-pages", type=int, default=2000, help="Safety cap for pages (alto para 4k+)")
    ap.add_argument("--verbose", action="store_true", help="Enable debug logs (prints more checkpoints)")
    ap.add_argument("--save-html", default=None, help="Save first page HTML to this path for debugging (e.g., page1.html)")
    ap.add_argument("--map-json", default=None,
                    help="Path to JSON mapping: field -> CSS selector (relative to each <tr>)")

    ap.add_argument("--api-url", default=None, help="Endpoint JSON de la grilla (activa modo JSON)")
    ap.add_argument("--api-page-param", default="page", help="Nombre del parámetro de página (si aplica)")
    ap.add_argument("--api-page-start", type=int, default=1, help="Página inicial (si aplica)")
    ap.add_argument("--api-items-path", default="data.items", help="Ruta JSON a la lista de filas")
    ap.add_argument("--api-next-cursor-path", default=None, help="Ruta JSON al 'cursor' de siguiente página (si hay cursor)")
    ap.add_argument("--api-cursor-param", default="cursor", help="Nombre del parámetro de cursor (si aplica)")
    ap.add_argument("--api-page-size-param", default=None, help="Nombre de parámetro de tamaño de página (opcional)")
    ap.add_argument("--api-page-size", type=int, default=None, help="Valor del tamaño de página (opcional)")
    ap.add_argument("--api-method", default="POST", choices=["GET","POST"],
                help="Método HTTP para el endpoint JSON (default POST)")
    ap.add_argument("--api-body-template", default=None,
                    help="JSON template para el body. Usá placeholders {{page}}, {{cursor}}, {{limit}} si aplica")
    ap.add_argument("--api-headers-json", default=None,
                    help="JSON con headers adicionales (ej. {'Origin':'https://chainplay.gg','Referer':'https://chainplay.gg/'})")

    extra_headers = {}
    if args.api_headers_json:
        extra_headers = json.loads(args.api_headers_json)

    body_template = None
    if args.api_body_template:
        body_template = json.loads(args.api_body_template)


    args = ap.parse_args()

    # ---- LOGGING: configurar una sola vez y a stdout, con force=True ----
    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
        force=True,
    )
    logging.info("[START] chainplay_scraper_verbose starting")

    # ---- Cargar mapping (si viene) ----
    mapping = None
    if args.map_json:
        mapping = json.loads(Path(args.map_json).read_text(encoding="utf-8"))
        logging.info(f"[CONFIG] map_json loaded with keys: {list(mapping.keys())}")
    else:
        logging.warning("[CONFIG] NO map_json provided. Using fallback extract_row().")

    logging.info(f"[CONFIG] limit={args.limit} (0=unlimited), delay={args.delay}, "
                 f"max_pages={args.max_pages}, save_html={args.save_html}")

    if args.api_url:
        data = crawl_json(
            api_url=args.api_url,
            items_path=args.api_items_path,
            next_cursor_path=args.api_next_cursor_path,
            page_param=args.api_page_param,
            page_start=args.api_page_start,
            cursor_param=args.api_cursor_param,
            page_size_param=args.api_page_size_param,
            page_size=args.api_page_size,
            limit=args.limit,
            delay=args.delay,
            verbose=args.verbose,
            api_method=args.api_method,
            body_template=body_template,
            extra_headers=extra_headers,
        )
    else:
        data = crawl(
            limit=args.limit,
            max_pages=args.max_pages,
            delay=args.delay,
            verbose=args.verbose,
            save_html_path=args.save_html,
            container_selector=args.container,
            row_selector=args.row_sel,
            mapping=mapping,
        )

    if not data:
        logging.error("[END] No data collected. The site is likely JS-rendered or selectors need adjustment.")
        sys.exit(2)

    # ---- Salida ----
    df = pd.DataFrame(data)
    df.to_csv(args.csv, index=False)
    logging.info(f"[END] Wrote CSV: {args.csv}")

    if args.xlsx:
        df.to_excel(args.xlsx, index=False)
        logging.info(f"[END] Wrote Excel: {args.xlsx}")


if __name__ == "__main__":
    main()
