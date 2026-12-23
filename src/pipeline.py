"""ONE command runs everything from the saved raw data (offline):

    python src/pipeline.py                 # full run from data/raw (no internet)
    python src/pipeline.py --download      # first download any missing raw files, then full run
    python src/pipeline.py --download --refresh   # scheduled refresh: new dated snapshots, then full run
    python src/pipeline.py --sample 10     # demo: download 10 records per source to data/raw_sample/, then stop
    python src/pipeline.py --from clean    # re-run from one stage using the saved outputs of the stage before

Stages: ingest -> clean -> integrate -> transform -> validate -> publish (figures, reports, final files)
Owner: Validation & publishing lead.
"""
from __future__ import annotations

import argparse
import pickle
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cleaning  # noqa: E402
import dates_transform as dt  # noqa: E402
import ingest_api  # noqa: E402
import ingest_files  # noqa: E402
import integration  # noqa: E402
import profiling  # noqa: E402
import scrape_wikipedia  # noqa: E402
import validation  # noqa: E402
import visualize  # noqa: E402
from profiling import md_table  # noqa: E402
from utils import (ROOT, ChangeLog, PoliteClient, load_config, read_manifest, setup_logging,  # noqa: E402
                   utc_now, verify_manifest)

STAGES = ["ingest", "clean", "integrate", "transform", "validate", "publish"]


def state_path(cfg, stage):
    return cfg["paths"]["interim"] / f"_state_after_{stage}.pkl"


def save_state(cfg, stage, state):
    with open(state_path(cfg, stage), "wb") as f:
        pickle.dump(state, f)


def load_state(cfg, stage):
    p = state_path(cfg, stage)
    if not p.exists():
        raise SystemExit(f"No saved state after '{stage}'. Run the full pipeline once first.")
    with open(p, "rb") as f:
        return pickle.load(f)


def raw_team_names(fd_raw: pd.DataFrame, cells: pd.DataFrame) -> pd.DataFrame:
    eng = pd.unique(pd.concat([fd_raw["HomeTeam"], fd_raw["AwayTeam"]]).dropna().str.strip())
    egy = cells.drop_duplicates("home_name_raw")[["home_name_raw", "home_link"]]
    return pd.concat([
        pd.DataFrame({"league": "ENG", "team_name_raw": sorted(eng), "wiki_link": None}),
        pd.DataFrame({"league": "EGY", "team_name_raw": egy["home_name_raw"], "wiki_link": egy["home_link"]}),
    ], ignore_index=True)


# ======================================================================= stages
def stage_download(cfg, log, sample=None, refresh=False):
    client = PoliteClient(cfg["http"])
    if sample:
        out = ROOT / "data" / "raw_sample"
        log.info("SAMPLE MODE: %d records per source -> %s (manifest untouched)", sample, out)
        ingest_files.download(cfg, client, sample=sample, out_dir=out / "football_data")
        fd_raw, _ = ingest_files.load(cfg)
        cells, _ = scrape_wikipedia.load(cfg)
        ingest_api.download(cfg, client, raw_team_names(fd_raw, cells), sample=sample, out_dir=out / "thesportsdb")
        log.info("sample done -> %s", out)
        return
    manifest = read_manifest(cfg["paths"]["manifest"])
    have_fd = manifest["source"].eq("football_data").sum() >= len(cfg["football_data"]["seasons"])
    if refresh or not have_fd:
        ingest_files.download(cfg, client)
    else:
        log.info("football-data raw files already present - not downloading again (raw is never overwritten)")
    scrape_wikipedia.download(cfg, client, force=refresh)
    fd_raw, _ = ingest_files.load(cfg)
    cells, _ = scrape_wikipedia.load(cfg)
    ingest_api.download(cfg, client, raw_team_names(fd_raw, cells))
    log.info("download finished: %d HTTP requests", client.requests_made)


def stage_ingest(cfg, log, st):
    st["manifest_check"] = verify_manifest(cfg["paths"]["manifest"])
    bad = st["manifest_check"][~st["manifest_check"]["ok"]]
    log.info("manifest check: %d files, %d mismatched", len(st["manifest_check"]), len(bad))
    st["fd_raw"], st["fd_columns"] = ingest_files.load(cfg)
    st["cells"], st["abbr"] = scrape_wikipedia.load(cfg)
    st["teams_raw"] = raw_team_names(st["fd_raw"], st["cells"])
    st["api_candidates"] = ingest_api.load(cfg, st["teams_raw"])
    st["fd_columns"].to_csv(cfg["paths"]["reports"] / "football_data_columns.csv", index=False)
    return st


def stage_clean(cfg, log, st):
    rej = cfg["paths"]["rejected"]
    for f in rej.glob("*.csv"):
        f.unlink()
    cl = ChangeLog()
    fd = dt.parse_fd_dates(st["fd_raw"], cfg, cl)
    eng = cleaning.clean_football_data(fd, cl, rej / "football_data_rejected.csv")
    egy, st["grid_counts"] = dt.grid_to_matches(st["cells"], cl, rej / "wikipedia_rejected.csv")
    eng = cleaning.drop_duplicate_matches(eng, cl, rej / "football_data_rejected.csv")
    egy = cleaning.drop_duplicate_matches(egy, cl, rej / "wikipedia_rejected.csv")
    st["mapping"] = cleaning.build_team_mapping(st["teams_raw"], st["api_candidates"], cfg, cl)
    st["teams"], st["founded_before_after"] = cleaning.build_teams_table(st["mapping"], st["api_candidates"], cfg, cl)
    st["eng"], st["egy"], st["changelog"] = eng, egy, cl
    eng.to_csv(cfg["paths"]["interim"] / "eng_matches_clean.csv", index=False)
    egy.to_csv(cfg["paths"]["interim"] / "egy_matches_clean.csv", index=False)
    st["api_candidates"].to_csv(cfg["paths"]["interim"] / "api_team_candidates.csv", index=False)
    return st


def stage_integrate(cfg, log, st):
    ml = integration.MergeLog()
    st["matches"] = integration.integrate(st["eng"], st["egy"], st["mapping"], st["teams"], ml)
    st["merge_log"] = ml
    st["coverage"] = integration.merge_coverage(st["matches"], st["teams"])
    return st


def stage_transform(cfg, log, st):
    st["table"] = dt.team_season_table(st["matches"])
    st["running"] = dt.running_points(st["matches"])
    return st


def reconciliation(cfg, st) -> pd.DataFrame:
    rej = cfg["paths"]["rejected"]

    def n_rej(name):
        p = rej / name
        return len(pd.read_csv(p, dtype=str)) if p.exists() else 0

    m = st["matches"]
    gc = st["grid_counts"]
    rows = [
        {"source": "football-data (ENG)", "raw_rows": len(st["fd_raw"]),
         "final_rows": int((m["source"] == "football-data").sum()), "rejected_rows": n_rej("football_data_rejected.csv"),
         "not_data": 0, "note": "raw rows = data lines in the season CSVs"},
        {"source": "wikipedia (EGY)", "raw_rows": gc["grid_cells"],
         "final_rows": int((m["source"] == "wikipedia").sum()), "rejected_rows": n_rej("wikipedia_rejected.csv"),
         "not_data": gc["diagonal"], "note": "raw rows = grid cells; diagonal cells (team vs itself) are not matches"},
    ]
    r = pd.DataFrame(rows)
    r["reconciles"] = r["raw_rows"] == r["final_rows"] + r["rejected_rows"] + r["not_data"]
    return r


def stage_validate(cfg, log, st):
    st["reconciliation"] = reconciliation(cfg, st)
    st["validation"] = validation.run_checks(st["matches"], st["table"], st["mapping"], st["teams"],
                                             st["manifest_check"], st["reconciliation"], cfg)
    validation.write_report(cfg["paths"]["reports"] / "validation_report.md", st["validation"])
    return st


FINAL_COLUMNS = ["match_id", "league", "season", "match_date", "kickoff_utc", "date_unknown",
                 "home_team_id", "home_team", "away_team_id", "away_team", "home_goals", "away_goals", "total_goals",
                 "result", "ht_home_goals", "ht_away_goals", "referee",
                 "home_stadium", "home_founded_year", "home_name_ar",
                 "away_stadium", "away_founded_year", "away_name_ar",
                 "score_footnote", "home_team_raw", "away_team_raw", "source", "raw_file", "raw_ref"]

DICTIONARY = {
    "match_id": "Unique match key: league_season_homeTeamId_vs_awayTeamId",
    "league": "ENG = English Premier League (football-data.co.uk), EGY = Egyptian Premier League (Wikipedia)",
    "season": "Season label YYYY-YY",
    "match_date": "Match date (ENG only; parsed with an explicit day-first format per season). Empty for EGY",
    "kickoff_utc": "Kick-off time in UTC (UK local time converted). Only seasons 2019-20 onward have a time",
    "date_unknown": "True when the source gives no date (all EGY grid matches)",
    "home_team_id": "Standard team ID: T<TheSportsDB idTeam>, or X_<league>_<name> when the API had no match",
    "home_team": "Standard team name (TheSportsDB strTeam)",
    "away_team_id": "Standard team ID of the away team", "away_team": "Standard name of the away team",
    "home_goals": "Full-time goals of the home team (integer >= 0)", "away_goals": "Full-time goals of the away team",
    "total_goals": "home_goals + away_goals", "result": "H home win, D draw, A away win (computed from goals)",
    "ht_home_goals": "Half-time goals home (ENG only)", "ht_away_goals": "Half-time goals away (ENG only)",
    "referee": "Referee name (ENG only)",
    "home_stadium": "Home team's stadium (API)",
    "home_founded_year": "Year the home club was founded (API; 0 treated as missing)",
    "home_name_ar": "Arabic name of the home club extracted from API alternate names, normalized",
    "away_stadium": "Away team's stadium (API)",
    "away_founded_year": "Year the away club was founded (API)", "away_name_ar": "Arabic name of the away club",
    "score_footnote": "True when the Wikipedia score cell carried a footnote (often an awarded result)",
    "home_team_raw": "Home team name exactly as written in the source", "away_team_raw": "Away team name as in source",
    "source": "football-data or wikipedia", "raw_file": "Raw snapshot the row came from (see MANIFEST.csv)",
    "raw_ref": "Where in the raw file: CSV line number, or grid row/column for Wikipedia",
}


def stage_publish(cfg, log, st):
    p = cfg["paths"]
    final = st["matches"][FINAL_COLUMNS].sort_values(["league", "season", "match_date", "match_id"])
    final.to_csv(p["final"] / "matches.csv", index=False)
    st["table"].to_csv(p["final"] / "team_season_table.csv", index=False)
    st["teams"].to_csv(p["final"] / "teams.csv", index=False)
    st["mapping"].to_csv(p["final"] / "team_name_mapping.csv", index=False)
    st["abbr"].to_csv(p["final"] / "egy_grid_abbreviations.csv", index=False)
    st["running"].to_csv(p["final"] / "running_points.csv", index=False)
    pd.DataFrame([{"column": c, "dtype": str(final[c].dtype), "description": DICTIONARY.get(c, "")}
                  for c in final.columns]).to_csv(p["final"] / "data_dictionary.csv", index=False)
    st["mapping"][st["mapping"]["needs_review"]].to_csv(p["reports"] / "team_name_review.csv", index=False)
    st["changelog"].save(p["reports"] / "cleaning_changelog.csv")
    st["reconciliation"].to_csv(p["reports"] / "row_reconciliation.csv", index=False)

    # data quality report: raw vs final
    # "before" table: both raw sources under the final column names (grid cells: off-diagonal only;
    # an empty score cell means home_goals/away_goals are missing before cleaning)
    grid = st["cells"][~st["cells"]["is_diagonal"]]
    raw_like = pd.concat([
        st["fd_raw"].drop(columns=["season_code", "raw_file", "raw_line", "Div", "FTR"]),
        pd.DataFrame({"HomeTeam": grid["home_name_raw"], "AwayTeam": grid["away_name_raw"],
                      "FTHG": grid["cell_text"], "FTAG": grid["cell_text"]})], ignore_index=True)
    sections = [profiling.profile(st["fd_raw"].drop(columns=["raw_file", "raw_line"]), "football-data raw (all seasons)",
                                  ["season_code", "HomeTeam", "AwayTeam"]),
                profiling.profile(st["cells"].drop(columns=["raw_file"]), "Wikipedia grid cells (raw)",
                                  ["season", "home_name_raw", "away_name_raw"]),
                profiling.profile(st["api_candidates"].drop(columns=["raw_file"]), "TheSportsDB candidates (raw)"),
                profiling.profile(final.drop(columns=["raw_file", "raw_ref"]), "FINAL matches.csv", ["match_id"])]
    fd_cols = st["fd_columns"]
    notes = [f"football-data: {len(st['fd_raw'])} rows in {len(fd_cols)} season files; column count per season "
             f"ranges {fd_cols['n_columns_raw'].min()}-{fd_cols['n_columns_raw'].max()} "
             f"(dropped columns listed in reports/football_data_columns.csv).",
             f"'Time' is missing in {int((~fd_cols['has_Time']).sum())} older seasons -> kickoff_utc empty there.",
             f"Wikipedia: {st['grid_counts']['grid_cells']} grid cells, {st['grid_counts']['diagonal']} diagonal, "
             f"{st['grid_counts']['empty_off_diagonal']} empty off-diagonal (match not played in that grid).",
             f"API: {st['api_candidates']['idTeam'].nunique()} distinct teams returned for "
             f"{len(st['teams_raw'])} raw names; founding year written as 0 for "
             f"{int((st['founded_before_after']['before'] == 0).sum())} teams."]
    profiling.write_report(p["reports"] / "data_quality_report.md", sections, notes)

    # integration report
    ml = pd.DataFrame(st["merge_log"].rows)
    mp = st["mapping"]
    lines = ["# Integration report", "", f"_Generated by the pipeline at {utc_now()} (UTC)._", "",
             "## Keys and cardinality", "",
             "- Matches are stacked (ENG + EGY) with a `league` and `source` column.",
             "- Team names -> `team_id` through `team_name_mapping.csv` (key: league + raw name, **many-to-one**).",
             "- Team details are joined **twice** (home side and away side) on `team_id`, **many-to-one**; "
             "columns are prefixed `home_` / `away_`.", "",
             "## Merges (row counts before/after)", "", md_table(ml), "",
             "## Team-name mapping", "",
             md_table(mp["method"].value_counts().rename_axis("method").reset_index(name="teams")), "",
             f"Teams flagged for review: **{int(mp['needs_review'].sum())}** (see `reports/team_name_review.csv`).", "",
             "## Main merge coverage (figure 6)", "", md_table(st["coverage"]), "",
             "## Row reconciliation", "", md_table(st["reconciliation"]), ""]
    (p["reports"] / "integration_report.md").write_text("\n".join(lines), encoding="utf-8")

    # figures + notes
    missing_before = profiling.missing_share(raw_like.rename(columns={
        "HomeTeam": "home_team_raw", "AwayTeam": "away_team_raw", "FTHG": "home_goals", "FTAG": "away_goals",
        "HTHG": "ht_home_goals", "HTAG": "ht_away_goals", "Referee": "referee", "Date": "match_date",
        "Time": "kickoff_utc"}))
    missing_after = profiling.missing_share(final.drop(columns=["raw_file", "raw_ref"]))
    common = sorted(set(missing_before.index) & set(missing_after.index))
    notes = visualize.make_all(final, st["table"], st["running"], missing_before[common], missing_after[common],
                               st["founded_before_after"], st["coverage"], cfg)
    md = ["# Visualization notes", "", f"_Generated by the pipeline at {utc_now()} (UTC); numbers computed, not typed._", ""]
    for i, (f, note) in enumerate(notes, start=1):
        md += [f"## Figure {i}: `{f}`", "", f"![{f}](figures/{f})", "", note, ""]
    (p["reports"] / "visualization_notes.md").write_text("\n".join(md), encoding="utf-8")
    log.info("final dataset: %d rows x %d columns -> data/final/matches.csv", *final.shape)
    return st


RUNNERS = {"ingest": stage_ingest, "clean": stage_clean, "integrate": stage_integrate,
           "transform": stage_transform, "validate": stage_validate, "publish": stage_publish}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--download", action="store_true", help="download missing raw files before running")
    ap.add_argument("--refresh", action="store_true",
                    help="with --download: take NEW dated snapshots of the files and pages (scheduled refresh)")
    ap.add_argument("--sample", type=int, help="download N records per source into data/raw_sample and stop")
    ap.add_argument("--from", dest="start", choices=STAGES, default="ingest", help="start from this stage")
    args = ap.parse_args(argv)

    cfg = load_config()
    log = setup_logging(cfg["paths"]["logs"])
    t0 = time.time()
    log.info("=" * 70)
    log.info("pipeline start (download=%s, sample=%s, from=%s)", args.download, args.sample, args.start)

    if args.sample:
        stage_download(cfg, log, sample=args.sample)
        return
    if args.download:
        stage_download(cfg, log, refresh=args.refresh)

    i0 = STAGES.index(args.start)
    st = {} if i0 == 0 else load_state(cfg, STAGES[i0 - 1])
    for stage in STAGES[i0:]:
        log.info("---- stage: %s", stage)
        st = RUNNERS[stage](cfg, log, st)
        if stage != "publish":
            save_state(cfg, stage, st)
    v = st["validation"]
    log.info("pipeline done in %.1fs | final rows=%d | checks passed %d/%d",
             time.time() - t0, len(st["matches"]), int(v["passed"].sum()), len(v))


if __name__ == "__main__":
    main()
