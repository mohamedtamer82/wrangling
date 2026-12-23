# Schedule plan

## When to refresh
- **During the season (August - May): once a week, Tuesday 06:00 UTC.** Weekend and Monday matches are
  in by then, and football-data.co.uk updates its current-season file after each match day.
- **Off-season (June - July): once a month**, to catch late corrections on Wikipedia.

## How (Windows Task Scheduler)
```
Program:   C:\path\to\team_XX_football_league_results\.venv\Scripts\python.exe
Arguments: src\pipeline.py --download --refresh
Start in:  C:\path\to\team_XX_football_league_results
Trigger:   Weekly, Tuesday, 08:00 Egypt time (06:00 UTC)
```

Same thing with cron (Linux/macOS):
```
0 6 * * 2  cd /path/to/team_XX_football_league_results && .venv/bin/python src/pipeline.py --download --refresh >> logs/cron.log 2>&1
```

> Note: a scheduled refresh writes **new dated raw snapshots** (e.g. `E0_2324_2027-01-05.csv`) next to the old
> ones and adds them to `MANIFEST.csv`; offline runs always read the newest snapshot. Old raw files are never
> edited or overwritten (a snapshot that already exists for today is kept as it is). API answers (team details
> rarely change) stay cached and are not requested again.

## Retry plan
| Failure | What the pipeline does |
|---|---|
| Timeout / connection error / HTTP 5xx | retry up to `http.max_retries` (5) times, waiting 2, 4, 8, 16 s (exponential backoff) |
| HTTP 429 "too many requests" (TheSportsDB free key) | slow pace (7 s between calls), wait `Retry-After` if the server sends it, otherwise 15, 30, 60, 120 s |
| HTTP 4xx other than 429 (e.g. 404) | not retried; logged as ERROR and the run stops so nobody publishes half a dataset |
| All retries fail | the run stops with a non-zero exit code; the previous `data/final` stays as it was. The scheduled task is set to run again 1 hour later (Task Scheduler: "If the task fails, restart every 1 hour, up to 3 times") |
| A source disappears for good | switch to an equivalent source with the same kind of defects and document it in `reports/source_evaluation.md` |

Everything is logged with UTC timestamps in `logs/pipeline.log`.
