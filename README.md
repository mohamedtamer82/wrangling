# Project 15 — Football League Results & Team Dataset (team_XX)

## 1. Question
How do results, goals and home advantage compare between the **Egyptian Premier League** and the **English
Premier League**? The dataset gives one clean row per match, linked to each club's stadium and founding year.

## 2. Sources
Details and scores per source are in [`reports/source_evaluation.md`](reports/source_evaluation.md).

| # | Source | Type | Contains | Main defects |
|---|---|---|---|---|
| 1 | [football-data.co.uk](https://www.football-data.co.uk/data.php), `E0.csv` per season | **downloaded file** | English Premier League matches 2016-17 to 2023-24: date, time, teams, full- and half-time goals, referee | the number of columns changes from 62 to 106 between seasons; `Time` only exists from 2019-20; years written with 2 digits in 2016-17 and 4 digits later; short team names (`Man United`, `Nott'm Forest`) |
| 2 | [Wikipedia, Egyptian Premier League season pages](https://en.wikipedia.org/wiki/2023–24_Egyptian_Premier_League), 2021-22 to 2024-25 | **scraped page** | results grid (home teams as rows, away teams as columns) | results drawn as a grid, not rows; columns labelled with abbreviations (`AHL`); scores use an en dash and carry footnotes (`2–0[a]`); no match dates; club names differ from the API |
| 3 | [TheSportsDB API](https://www.thesportsdb.com/free_sports_api), `searchteams.php` | **API** | club stadium, founding year, alternate names (including Arabic) | rate-limited (HTTP 429); missing values written as `""`, `"0"` or `null`; several names packed in one field; search can return the wrong club (`Nottingham Forest` returns a **netball** team) |

## 3. How to run
Requirements: Python 3.12 and the libraries in `requirements.txt`. No API key is needed (the free test key `123` is in `config.yaml`).

```
pip install -r requirements.txt
python src/pipeline.py
```

That **one command** runs every stage from the saved raw data, **offline** (no downloads).

Other options:

```
python src/pipeline.py --download            # download any missing raw files first (polite, cached), then run
python src/pipeline.py --download --refresh  # scheduled refresh: new dated snapshots (see schedule.md)
python src/pipeline.py --sample 10           # demo of the download step on 10 records -> data/raw_sample/
python src/pipeline.py --from clean          # re-run from one stage using saved outputs (ingest|clean|integrate|transform|validate|publish)
python -m unittest discover -s tests -v      # tests for the text and pattern features (11 tests)
```

Before publishing anything, put your **contact email** in `config.yaml → http.user_agent`. This is required by the scraping ethics rules.

## 4. Row counts
Computed by the pipeline in [`reports/row_reconciliation.csv`](reports/row_reconciliation.csv); also checked by validation check 2.

| Source | Raw rows | Final rows | Rejected | Not data | Reconciles |
|---|---|---|---|---|---|
| football-data (ENG), 8 season files | 3,040 data lines | 3,040 | 0 | 0 | ✅ 3,040 = 3,040 + 0 |
| Wikipedia (EGY), 4 grids of 18×18 | 1,296 grid cells | 1,071 | 153 | 72 diagonal cells (a team against itself) | ✅ 1,296 = 1,071 + 153 + 72 |
| TheSportsDB | 63 JSON answers, 81 candidate rows | 57 teams | — | — | 3 club names have no API record |

**Final dataset:** `data/final/matches.csv` has **4,111 rows × 29 columns**: 3,040 English matches (8 × 380) and 1,071 Egyptian
matches (3 × 306, plus 153 for 2024-25). The 153 rejected Wikipedia cells are all from 2024-25. That season's
regular stage was a single round-robin, so half of the grid is empty by design (reason `grid_cell_empty_match_not_played`).
Every final row keeps `raw_file` and `raw_ref` (the CSV line number, or the grid row and column), so it can be traced back to its raw record.

## 5. Key cleaning decisions
1. **Explicit date format per season** (`config.yaml → date_formats`). pandas is never allowed to guess a day-first date, because `03/04/24` could silently become 4 March. 2016-17 uses `%d/%m/%y` and later seasons use `%d/%m/%Y`. Validation check 5 proves every English date was parsed. This check caught a wrong format during development.
2. **Kick-off times: UK local time → UTC.** Times are localized to `Europe/London` and then converted, which handles British summer time correctly. Seasons without a `Time` column keep `kickoff_utc` empty.
3. **Results grid → rows.** Each off-diagonal cell becomes one match. Diagonal cells are not matches; they are counted, not rejected. Empty cells go to `data/rejected/` with a reason. Footnotes such as `[a]` are stripped, and `score_footnote = True` records that one was there (often an awarded result).
4. **Missing-value policy: never fill.** Matches without a score are rejected. Half-time goals, referee and dates that the source does not give stay empty. API values `""`, `"0"` and `null` become NaN. A founding year outside 1850 to this year becomes NaN.
5. **Team-name matching** (`cleaning.build_team_mapping`). Names are normalized first (lowercase, accents removed, `Al-/El-/SC/FC` dropped, `&` → `and`). The matcher keeps only candidates with **sport = Soccer** and the right **country** (Cardiff and Swansea are Welsh), then compares names with `difflib` similarity. A score ≥ **0.88** is accepted automatically; **0.70–0.88** is accepted but flagged for review; below 0.70, the team gets a local ID `X_<league>_<name>`.
6. **Reviewed manual aliases** for short names the API search cannot find (`Man City` → `Manchester City`, `Tala'ea El Gaish` → `El Gaish`, …), kept in `config.yaml`.
7. **Renamed clubs share one ID.** `Future`, `Modern Future` and `Modern Sport` are the same club (same API `idTeam`), so their seasons join up.
8. **Duplicates:** the same league, season, home team and away team means the same fixture, so only the first is kept. None were found.

Every step, with the number of rows affected and a before/after example, is in [`reports/cleaning_changelog.csv`](reports/cleaning_changelog.csv).

## 6. Figures
Figures are drawn by the pipeline with pandas and saved in `reports/figures/`. The findings below are computed from the same numbers; see [`reports/visualization_notes.md`](reports/visualization_notes.md).

| # | Figure | Finding |
|---|---|---|
| 1 | Points race, ENG 2023-24, top 5 (line) | Manchester City finished on 91 points, only 2 ahead of Arsenal. After 31 matches the top three were within 1 point; City took the lead at match 32 and won every remaining match. |
| 2 | Home vs away goals per league-season (grouped bars) | Home teams score more in all 12 league-seasons (+0.24 goals per match on average). The smallest gap is ENG 2020-21 (+0.01), the season played in empty stadiums. |
| 3 | Total goals per match (histogram) | 2 goals is the most common total. English matches average 2.83 goals and Egyptian matches 2.22. |
| 4 | Missing values per column, before/after (horizontal bars) | `kickoff_utc` is the emptiest column (no times before 2019-20 and none for Egypt). Missing goals drop to 0% after the empty grid cells are rejected. |
| 5 | Founding year, raw API answers vs cleaned (box plot) | The raw answers include wrong candidates (other sports, duplicates) with years up to 2025. After cleaning, 54 of 57 clubs have a year (1863–2011). |
| 6 | Main merge coverage (bars) | 8,078 of 8,222 team appearances (98.2%) have API details. 144 belong to the 3 clubs the API does not know. |

## 7. Limitations
- **No dates for Egyptian matches.** The Wikipedia grid has none, so `date_unknown = True`, there is no recent form, and Egypt cannot appear in the points race.
- **2024-25 Egypt covers the regular stage only** (single round-robin). The championship and relegation play-offs are separate tables and are not included.
- **3 clubs have no API details:** Nottingham Forest (the free search returns a netball team), Eastern Company and Baladiyat El Mahalla. They keep local IDs and empty stadium and founding-year fields.
- **Stadium capacity was dropped.** The free API key returns it empty for every club.
- **Awarded results:** Wikipedia marks them only with a footnote. They are kept and flagged (`score_footnote`) but not separated from played matches.
- **TheSportsDB is crowd-sourced.** Stadium and founding year are not official. Wikipedia scores can be edited by anyone; this dataset is a snapshot from the dates in `MANIFEST.csv`.

## 8. Team roles
Each member owns these files and must be able to explain them at the defense.

| Role | Member | Owns |
|---|---|---|
| 1. Files & profiling lead | _name_ | `src/ingest_files.py`, `src/profiling.py`, `src/utils.py` (hashing + manifest), `data/raw/MANIFEST.csv`, `reports/source_evaluation.md`, `reports/data_quality_report.md` |
| 2. API & integration lead | _name_ | `src/ingest_api.py`, `src/utils.py` (`PoliteClient`: retries/timeouts), `src/integration.py`, `reports/integration_report.md` |
| 3. Scraping & text lead | _name_ | `src/scrape_wikipedia.py`, `src/text_features.py`, `tests/test_text_features.py` |
| 4. Cleaning lead | _name_ | `src/cleaning.py`, `reports/cleaning_changelog.csv`, `data/rejected/`, `data/final/team_name_mapping.csv`, `reports/team_name_review.csv` |
| 5. Dates & transformation lead | _name_ | `src/dates_transform.py`, `src/visualize.py`, `reports/figures/`, `reports/visualization_notes.md` |
| 6. Validation & publishing lead | _name_ | `src/pipeline.py`, `src/validation.py`, `config.yaml`, `logs/`, `schedule.md`, `README.md`, `data/final/data_dictionary.csv` |

## Output files
| File | What |
|---|---|
| `data/final/matches.csv` | **main dataset**: one row per match (4,111 × 29) |
| `data/final/data_dictionary.csv` | every column of `matches.csv` explained |
| `data/final/team_season_table.csv` | standings: played, W/D/L, goals, points, position, last-5 form |
| `data/final/teams.csv` | one row per club: stadium, founding year, Arabic name |
| `data/final/team_name_mapping.csv` | every raw name → `team_id`, with method and score |
| `data/final/egy_grid_abbreviations.csv` | grid abbreviation (`AHL`) → club name, per season |
| `data/final/running_points.csv` | cumulative points after each match (ENG) |
