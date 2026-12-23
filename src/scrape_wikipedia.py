"""Source 2 - Wikipedia Egyptian Premier League season pages (ethical scraper + grid parser).

Owner: Scraping & text lead.
Ethics: robots.txt is checked, a descriptive User-Agent with contact email is sent, there is a delay of
>= 1 s between requests, and each page is downloaded ONCE into data/raw/wikipedia (the cache).
Every later run reads the cache, never the live site.
"""
from __future__ import annotations

import logging
from urllib.parse import quote, unquote

import pandas as pd
from bs4 import BeautifulSoup

from utils import ROOT, PoliteClient, add_to_manifest, latest_raw, today_utc

log = logging.getLogger("pipeline")
SOURCE = "wikipedia"


def season_label(wiki_season: str) -> str:
    """'2021–22' (en dash) -> '2021-22'"""
    return wiki_season.replace("–", "-")


def download(cfg: dict, client: PoliteClient, force: bool = False) -> list:
    wk = cfg["wikipedia"]
    out_dir = cfg["paths"]["raw"] / SOURCE
    out_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    for season in wk["seasons"]:
        label = season_label(season)
        cached = latest_raw(cfg["paths"]["manifest"], SOURCE, f"EGY_{label}_")
        if cached is not None and cached.exists() and not force:
            log.info("cache hit for %s -> %s (not downloading again)", season, cached.name)
            saved.append(cached)
            continue
        if (out_dir / f"EGY_{label}_{today_utc()}.html").exists():  # never overwrite a snapshot
            saved.append(out_dir / f"EGY_{label}_{today_utc()}.html")
            continue
        url = wk["base_url"].format(season=quote(season))
        if not client.allowed_by_robots(wk["robots_url"], url):
            log.error("robots.txt disallows %s - skipped", url)
            continue
        html = client.get(url).text
        path = out_dir / f"EGY_{label}_{today_utc()}.html"
        path.write_text(html, encoding="utf-8")
        add_to_manifest(cfg["paths"]["manifest"], path, SOURCE, url, rows="n/a (HTML page)",
                        notes=f"season {label}; results grid under 'Home \\ Away'")
        log.info("scraped %s -> %s", url, path.name)
        saved.append(path)
    return saved


def _link_key(cell) -> str | None:
    """Wikipedia article a header cell links to; used to pair a column abbreviation with its row."""
    a = cell.find("a")
    if a is None or not a.get("href"):
        return None
    return unquote(a["href"].rstrip("/").split("/")[-1]).replace("_", " ")


def find_results_grid(soup: BeautifulSoup, header_text: str):
    for table in soup.find_all("table", class_="wikitable"):
        first = table.find("tr")
        if first and first.get_text(" ", strip=True).startswith(header_text):
            return table
    return None


def parse_grid(html: str, header_text: str) -> tuple[pd.DataFrame, dict]:
    """Return one row per grid cell (home row x away column), plus the column -> team mapping."""
    soup = BeautifulSoup(html, "html.parser")
    table = find_results_grid(soup, header_text)
    if table is None:
        raise ValueError("results grid not found")
    rows = table.find_all("tr")
    header_cells = rows[0].find_all(["th", "td"])[1:]
    columns = [{"abbr": c.get_text(strip=True), "link": _link_key(c)} for c in header_cells]

    home_rows = []
    for r in rows[1:]:
        cells = r.find_all(["th", "td"])
        if not cells:
            continue
        home_rows.append({"name": cells[0].get_text(" ", strip=True), "link": _link_key(cells[0]),
                          "cells": cells[1:]})

    # Pair every column abbreviation with a row team: by article link first, by position as a fallback.
    link_to_row = {h["link"]: h["name"] for h in home_rows if h["link"]}
    col_names, by_position = [], 0
    for i, col in enumerate(columns):
        name = link_to_row.get(col["link"])
        if name is None:
            name = home_rows[i]["name"]
            by_position += 1
        col_names.append(name)

    out = []
    for i, h in enumerate(home_rows):
        for j, cell in enumerate(h["cells"]):
            if j >= len(col_names):
                break
            out.append({
                "home_name_raw": h["name"], "home_link": h["link"], "away_abbr": columns[j]["abbr"], "away_name_raw": col_names[j],
                "cell_text": cell.get_text("", strip=True), "grid_row": i + 1, "grid_col": j + 1,
                "is_diagonal": h["name"] == col_names[j],
            })
    info = {"n_teams": len(home_rows), "n_columns": len(columns), "columns_matched_by_position": by_position,
            "abbreviations": {c["abbr"]: n for c, n in zip(columns, col_names)}}
    return pd.DataFrame(out), info


def load(cfg: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Parse every cached season page (offline). Returns (grid cells, abbreviation table)."""
    wk = cfg["wikipedia"]
    frames, abbr_rows = [], []
    for season in wk["seasons"]:
        label = season_label(season)
        path = latest_raw(cfg["paths"]["manifest"], SOURCE, f"EGY_{label}_")
        if path is None:
            raise FileNotFoundError(f"No cached page for {season}. Run: python src/pipeline.py --download")
        cells, info = parse_grid(path.read_text(encoding="utf-8"), wk["grid_header_text"])
        cells["season"] = label
        cells["raw_file"] = path.relative_to(ROOT).as_posix()
        frames.append(cells)
        for abbr, name in info["abbreviations"].items():
            abbr_rows.append({"season": label, "abbr": abbr, "team_name_raw": name})
        log.info("parsed %s: %d teams, %d grid cells, %d columns paired by position",
                 path.name, info["n_teams"], len(cells), info["columns_matched_by_position"])
    return pd.concat(frames, ignore_index=True), pd.DataFrame(abbr_rows)
