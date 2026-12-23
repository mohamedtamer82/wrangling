"""Cleaning: missing values, types, duplicates, team-name mapping (fuzzy + review), rejected rows.

Owner: Cleaning lead.

Missing-value policy (also in README):
  * football-data blank lines (no teams) -> rejected 'blank_row'.
  * Goals that are not whole numbers -> rejected 'goals_not_numeric' (a match without a score is useless).
  * Half-time goals / referee missing -> kept as NaN (not needed for the main question). Never filled.
  * API values written as "", "0", "null", None -> NaN. Founding year 0 or outside [1850, this year] -> NaN.
  * Stadium missing -> NaN (no guessing).
"""
from __future__ import annotations

import logging
from datetime import datetime
from difflib import SequenceMatcher

import pandas as pd

from text_features import arabic_name, normalize_team_name, slug, split_alternates
from utils import ChangeLog, save_rejected

log = logging.getLogger("pipeline")
MISSING_TOKENS = ["", "0", "null", "None", "NULL", "N/A"]


# ----------------------------------------------------------------- football-data rows
def clean_football_data(df: pd.DataFrame, cl: ChangeLog, rejected_path) -> pd.DataFrame:
    df = df.copy()
    n0 = len(df)

    blank = df["HomeTeam"].isna() | df["AwayTeam"].isna()
    save_rejected(df[blank], "blank_row", rejected_path)
    cl.add("reject_blank_rows", "HomeTeam/AwayTeam", "row without teams -> rejected", int(blank.sum()))
    df = df[~blank]

    for col in ["FTHG", "FTAG", "HTHG", "HTAG"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    bad_goals = df["FTHG"].isna() | df["FTAG"].isna() | (df["FTHG"] % 1 != 0) | (df["FTAG"] % 1 != 0)
    save_rejected(df[bad_goals], "goals_not_numeric", rejected_path)
    cl.add("reject_bad_goals", "FTHG/FTAG", "full-time goals must be whole numbers", int(bad_goals.sum()))
    df = df[~bad_goals]
    cl.add("cast_goals", "FTHG/FTAG/HTHG/HTAG", "text -> integer (nullable)", len(df), "'2'", 2)

    for col in ["HomeTeam", "AwayTeam", "Referee"]:
        stripped = df[col].str.strip()
        changed = (stripped != df[col]) & df[col].notna()
        if changed.any():
            ex = df.loc[changed, col].iloc[0]
            cl.add("strip_spaces", col, "remove leading/trailing spaces", int(changed.sum()), repr(ex), repr(ex.strip()))
        df[col] = stripped

    out = pd.DataFrame({
        "league": "ENG", "season": df["season_code"].map(lambda c: f"20{c[:2]}-{c[2:]}"),
        "match_date": df["match_date"], "kickoff_utc": df["kickoff_utc"], "date_unknown": df["match_date"].isna(),
        "date_parse_failed": df["date_parse_failed"],
        "home_team_raw": df["HomeTeam"], "away_team_raw": df["AwayTeam"],
        "home_goals": df["FTHG"].astype(int), "away_goals": df["FTAG"].astype(int),
        "ht_home_goals": df["HTHG"].astype("Int64"), "ht_away_goals": df["HTAG"].astype("Int64"),
        "referee": df["Referee"], "score_footnote": False, "cell_text_raw": pd.NA,
        "ftr_raw": df["FTR"],
        "source": "football-data", "raw_file": df["raw_file"], "raw_ref": "line " + df["raw_line"].astype(str),
    })
    log.info("football-data cleaning: %d raw -> %d kept", n0, len(out))
    return out.reset_index(drop=True)


def drop_duplicate_matches(m: pd.DataFrame, cl: ChangeLog, rejected_path) -> pd.DataFrame:
    """Same league, season, home team and away team = the same match."""
    key = ["league", "season", "home_team_raw", "away_team_raw"]
    dup = m.duplicated(key, keep="first")
    save_rejected(m[dup], "duplicate_match", rejected_path)
    cl.add("drop_duplicates", ",".join(key), "keep first occurrence of each fixture", int(dup.sum()))
    return m[~dup].reset_index(drop=True)


# ----------------------------------------------------------------- team-name mapping
def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, normalize_team_name(a), normalize_team_name(b)).ratio()


def _candidate_names(row) -> list[str]:
    names = [row["strTeam"], row.get("strTeamShort")]
    names += split_alternates(row.get("strTeamAlternate"))
    return [n for n in names if isinstance(n, str) and n.strip()]


def build_team_mapping(raw_teams: pd.DataFrame, candidates: pd.DataFrame, cfg: dict, cl: ChangeLog) -> pd.DataFrame:
    """raw team name -> standard team_id. Exact/fuzzy against the API names + alternates, then review flags."""
    c_cfg = cfg["cleaning"]
    countries = cfg["thesportsdb"]["allowed_countries"]
    aliases = c_cfg["manual_aliases"]
    out = []
    for _, t in raw_teams.iterrows():
        raw, league = t["team_name_raw"], t["league"]
        probes = [raw] + ([aliases[raw]] if raw in aliases else []) + \
                 ([t["wiki_link"]] if isinstance(t.get("wiki_link"), str) else [])
        cand = candidates[(candidates["team_name_raw"] == raw) & (candidates["league"] == league)]
        cand = cand[(cand["strSport"] == cfg["thesportsdb"]["sport"]) & cand["strCountry"].isin(countries[league])]
        best, best_score, best_name = None, 0.0, None
        for _, c in cand.drop_duplicates("idTeam").iterrows():
            for name in _candidate_names(c):
                for p in probes:
                    s = similarity(p, name)
                    if s > best_score:
                        best, best_score, best_name = c, s, name
        if best is not None and best_score >= c_cfg["fuzzy_review_min"]:
            if best_score == 1.0 and normalize_team_name(raw) == normalize_team_name(best_name):
                method = "exact_after_normalization"
            elif raw in aliases:
                method = "manual_alias_then_fuzzy"
            else:
                method = "fuzzy"
            needs_review = best_score < c_cfg["fuzzy_auto_accept"]
            out.append({"league": league, "team_name_raw": raw, "team_id": f"T{best['idTeam']}",
                        "team_name_std": best["strTeam"], "matched_on": best_name, "score": round(best_score, 3),
                        "method": method, "needs_review": needs_review, "api_raw_file": best["raw_file"]})
        else:
            out.append({"league": league, "team_name_raw": raw, "team_id": f"X_{league}_{slug(raw)}",
                        "team_name_std": raw, "matched_on": best_name, "score": round(best_score, 3),
                        "method": "unmatched_local_id", "needs_review": True, "api_raw_file": pd.NA})
    m = pd.DataFrame(out).sort_values(["league", "team_name_raw"]).reset_index(drop=True)
    for method, n in m["method"].value_counts().items():
        ex = m[m["method"] == method].iloc[0]
        cl.add("team_mapping", "home/away team", method, int(n), ex["team_name_raw"], ex["team_name_std"])
    log.info("team mapping: %s", m["method"].value_counts().to_dict())
    return m


def build_teams_table(mapping: pd.DataFrame, candidates: pd.DataFrame, cfg: dict,
                      cl: ChangeLog) -> tuple[pd.DataFrame, pd.DataFrame]:
    """One row per team_id with cleaned details. Returns (teams, founded_year_before_after)."""
    matched = mapping[~mapping["team_id"].str.startswith("X_")]
    c = candidates.assign(team_id="T" + candidates["idTeam"].astype(str)).drop_duplicates("team_id")
    teams = mapping.drop_duplicates("team_id")[["team_id", "team_name_std", "league"]].merge(
        c[["team_id", "strTeamShort", "strTeamAlternate", "intFormedYear", "strStadium",
           "intStadiumCapacity", "strLocation", "strCountry"]], on="team_id", how="left", validate="1:1")

    # "before" = every raw API answer (duplicates, other sports, other countries included)
    before = pd.to_numeric(candidates["intFormedYear"], errors="coerce").reset_index(drop=True)
    # missing tokens -> NaN
    for col in ["strTeamShort", "strTeamAlternate", "intFormedYear", "strStadium", "intStadiumCapacity", "strLocation"]:
        is_tok = teams[col].isin(MISSING_TOKENS)
        if is_tok.any():
            cl.add("missing_tokens_to_nan", col, f"values in {MISSING_TOKENS} -> NaN", int(is_tok.sum()),
                   repr(teams.loc[is_tok, col].iloc[0]), "NaN")
        teams[col] = teams[col].mask(is_tok)

    year = pd.to_numeric(teams["intFormedYear"], errors="coerce")
    out_of_range = year.notna() & ((year < c_min(cfg)) | (year > datetime.now().year))
    cl.add("founded_year_range", "intFormedYear", f"outside [{c_min(cfg)}, this year] -> NaN", int(out_of_range.sum()))
    year = year.mask(out_of_range)

    teams = pd.DataFrame({
        "team_id": teams["team_id"], "team_name": teams["team_name_std"], "league": teams["league"],
        "short_name": teams["strTeamShort"], "name_ar": teams["strTeamAlternate"].map(arabic_name),
        "founded_year": year.astype("Int64"), "stadium": teams["strStadium"],
        "stadium_capacity": pd.to_numeric(teams["intStadiumCapacity"], errors="coerce").astype("Int64"),
        "location": teams["strLocation"], "country": teams["strCountry"],
        "has_api_record": teams["team_id"].isin(matched["team_id"]),
    })
    n_ar = teams["name_ar"].notna().sum()
    cl.add("extract_arabic_name", "strTeamAlternate", "first Arabic part of the packed cell, normalized", int(n_ar))
    fy = pd.DataFrame({"before": before, "after": teams["founded_year"].astype(float).reset_index(drop=True)})
    fy.attrs["n_teams"] = len(teams)
    fy.attrs["teams_without_year"] = int(teams["founded_year"].isna().sum())
    return teams.sort_values(["league", "team_name"]).reset_index(drop=True), fy


def c_min(cfg):
    return cfg["cleaning"]["founded_year_min"]
