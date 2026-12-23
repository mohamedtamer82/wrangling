"""Integration: stack both leagues, attach standard team IDs, join team details twice (home + away).

Owner: API & integration lead. Every merge checks key cardinality (validate=...), counts matches with
indicator=True and asserts row counts before/after. Results go to reports/integration_report.md
"""
from __future__ import annotations

import logging

import pandas as pd

log = logging.getLogger("pipeline")


class MergeLog:
    def __init__(self):
        self.rows: list[dict] = []

    def merge(self, name, left, right, on, how, validate, keep_rows=True):
        n_left, n_right = len(left), len(right)
        unique_right = right[on if isinstance(on, str) else list(on)].duplicated().sum() == 0
        m = left.merge(right, on=on, how=how, validate=validate, indicator=True)
        counts = m["_merge"].value_counts().to_dict()
        # right rows never used by the left side (e.g. teams with no match in this side of the merge)
        right_keys = right[on].drop_duplicates()
        used = m.loc[m["_merge"] == "both", on].drop_duplicates()
        right_unused = len(right_keys) - len(used)
        self.rows.append({"merge": name, "key": on if isinstance(on, str) else "+".join(on), "how": how,
                          "cardinality_checked": validate, "right_key_unique": bool(unique_right),
                          "left_rows_before": n_left, "right_rows": n_right, "rows_after": len(m),
                          "matched_both": counts.get("both", 0), "left_only": counts.get("left_only", 0),
                          "right_keys_never_used": int(right_unused)})
        if keep_rows:
            assert len(m) == n_left, f"{name}: row count changed {n_left} -> {len(m)}"
        log.info("merge %s: %d -> %d rows, both=%d, left_only=%d", name, n_left, len(m),
                 counts.get("both", 0), counts.get("left_only", 0))
        return m.drop(columns="_merge")


def make_match_ids(m: pd.DataFrame) -> pd.Series:
    return (m["league"] + "_" + m["season"].str.replace("-", "") + "_" + m["home_team_id"] + "_vs_"
            + m["away_team_id"])


def integrate(eng: pd.DataFrame, egy: pd.DataFrame, mapping: pd.DataFrame, teams: pd.DataFrame,
              ml: MergeLog) -> pd.DataFrame:
    # EGY has no half-time goals, referee or dates: drop its all-empty columns before stacking
    stacked = pd.concat([eng, egy.dropna(axis=1, how="all")], ignore_index=True)
    ml.rows.append({"merge": "stack ENG + EGY", "key": "-", "how": "concat", "cardinality_checked": "-",
                    "right_key_unique": "-", "left_rows_before": len(eng), "right_rows": len(egy),
                    "rows_after": len(stacked), "matched_both": "-", "left_only": "-", "right_keys_never_used": "-"})
    assert len(stacked) == len(eng) + len(egy)

    mp = mapping[["league", "team_name_raw", "team_id"]]
    m = ml.merge("home name -> team_id", stacked,
                 mp.rename(columns={"team_name_raw": "home_team_raw", "team_id": "home_team_id"}),
                 on=["league", "home_team_raw"], how="left", validate="m:1")
    m = ml.merge("away name -> team_id", m,
                 mp.rename(columns={"team_name_raw": "away_team_raw", "team_id": "away_team_id"}),
                 on=["league", "away_team_raw"], how="left", validate="m:1")

    details = teams[["team_id", "team_name", "founded_year", "stadium", "stadium_capacity", "name_ar"]]
    m = ml.merge("matches x team details (HOME side)", m,
                 details.rename(columns={"team_id": "home_team_id"}).add_prefix("home_")
                 .rename(columns={"home_home_team_id": "home_team_id", "home_team_name": "home_team"}),
                 on="home_team_id", how="left", validate="m:1")
    m = ml.merge("matches x team details (AWAY side)", m,
                 details.rename(columns={"team_id": "away_team_id"}).add_prefix("away_")
                 .rename(columns={"away_away_team_id": "away_team_id", "away_team_name": "away_team"}),
                 on="away_team_id", how="left", validate="m:1")

    m["result"] = (m["home_goals"] > m["away_goals"]).map({True: "H", False: ""}) + \
                  (m["home_goals"] == m["away_goals"]).map({True: "D", False: ""})
    m.loc[m["result"] == "", "result"] = "A"
    m["total_goals"] = m["home_goals"] + m["away_goals"]
    m["match_id"] = make_match_ids(m)
    return m


def merge_coverage(matches: pd.DataFrame, teams: pd.DataFrame) -> pd.DataFrame:
    """For the common figure 3: in the main merge (match sides x API team details) how many
    rows matched, and how many came from only one source."""
    sides = pd.concat([matches[["home_team_id"]].rename(columns={"home_team_id": "team_id"}),
                       matches[["away_team_id"]].rename(columns={"away_team_id": "team_id"})])
    api = teams[teams["has_api_record"]][["team_id"]]
    m = sides.merge(api, on="team_id", how="outer", indicator=True)
    counts = m["_merge"].map({"both": "matched (both sources)",
                              "left_only": "match side only (no API record)",
                              "right_only": "API team only (no match)"}).value_counts()
    return counts.rename_axis("category").reset_index(name="rows")
