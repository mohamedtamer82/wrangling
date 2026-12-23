"""Source 3 - TheSportsDB API (team details: stadium, founding year, alternate names).

Owner: API & integration lead.
- One search request per team name (with timeout, retries + exponential backoff, delay between requests).
- Every raw JSON response is saved untouched in data/raw/thesportsdb and listed in the manifest.
- load() reads the saved responses only (offline).
"""
from __future__ import annotations

import json
import logging

import pandas as pd

from text_features import slug
from utils import ROOT, PoliteClient, add_to_manifest, latest_raw, today_utc

log = logging.getLogger("pipeline")
SOURCE = "thesportsdb"
FIELDS = ["idTeam", "strTeam", "strTeamShort", "strTeamAlternate", "intFormedYear", "strSport",
          "strLeague", "strCountry", "strStadium", "intStadiumCapacity", "strLocation"]


def query_names(teams: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """For each raw team name, the search strings to try (in order)."""
    aliases = cfg["cleaning"]["manual_aliases"]
    rows = []
    for _, t in teams.iterrows():
        tries = [aliases.get(t["team_name_raw"], t["team_name_raw"])]
        if isinstance(t.get("wiki_link"), str) and t["wiki_link"] not in tries:
            tries.append(t["wiki_link"])
        rows.append({**t.to_dict(), "queries": tries})
    return pd.DataFrame(rows)


def _has_candidate(payload: dict, cfg: dict) -> bool:
    api = cfg["thesportsdb"]
    countries = sum(api["allowed_countries"].values(), [])
    for t in payload.get("teams") or []:
        if t.get("strSport") == api["sport"] and t.get("strCountry") in countries:
            return True
    return False


def api_client(cfg: dict) -> PoliteClient:
    """Own client with a slower pace: the free key is rate-limited."""
    api = cfg["thesportsdb"]
    http = {**cfg["http"], "polite_delay_seconds": api["delay_seconds"], "backoff_seconds": api["backoff_seconds"]}
    return PoliteClient(http)


def download(cfg: dict, client: PoliteClient | None, teams: pd.DataFrame, sample: int | None = None,
             out_dir=None) -> int:
    api = cfg["thesportsdb"]
    client = api_client(cfg)
    out_dir = out_dir or cfg["paths"]["raw"] / SOURCE
    out_dir.mkdir(parents=True, exist_ok=True)
    url = api["base_url"].format(key=api["api_key"])
    plan = query_names(teams, cfg)
    if sample:
        plan = plan.head(sample)
    n = 0
    for _, t in plan.iterrows():
        for q in t["queries"]:
            key = f"{t['league']}_{slug(q)}_"
            if not sample and latest_raw(cfg["paths"]["manifest"], SOURCE, key) is not None:
                log.info("API cache hit for '%s'", q)
                payload = json.loads(latest_raw(cfg["paths"]["manifest"], SOURCE, key).read_text(encoding="utf-8"))
            else:
                resp = client.get(url, params={"t": q})
                payload = resp.json()
                path = out_dir / f"{key}{today_utc()}.json"
                path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
                n_results = len(payload.get("teams") or [])
                if not sample:
                    add_to_manifest(cfg["paths"]["manifest"], path, SOURCE, f"{url}?t={q}", n_results,
                                    notes=f"search for raw name '{t['team_name_raw']}' ({t['league']})")
                log.info("API search '%s' -> %d results", q, n_results)
                n += 1
            if _has_candidate(payload, cfg):
                break  # no need for the fallback query
    return n


def load(cfg: dict, teams: pd.DataFrame) -> pd.DataFrame:
    """One row per (raw team name, API candidate) from the saved responses."""
    rows = []
    for _, t in query_names(teams, cfg).iterrows():
        for order, q in enumerate(t["queries"], start=1):
            path = latest_raw(cfg["paths"]["manifest"], SOURCE, f"{t['league']}_{slug(q)}_")
            if path is None:
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            for c in payload.get("teams") or []:
                rows.append({"league": t["league"], "team_name_raw": t["team_name_raw"], "query": q,
                             "query_order": order, "raw_file": path.relative_to(ROOT).as_posix(),
                             **{f: c.get(f) for f in FIELDS}})
    df = pd.DataFrame(rows)
    log.info("API: %d candidate rows for %d raw team names", len(df), teams["team_name_raw"].nunique())
    return df
