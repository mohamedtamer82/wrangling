"""Shared helpers: config, logging (UTC), hashing, manifest, polite HTTP, change log and rejected rows.

Owner: Validation & publishing lead (config + logging) and Files lead (manifest + hashing).
"""
from __future__ import annotations

import csv
import hashlib
import logging
import re
import time
import urllib.robotparser
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests
import yaml

ROOT = Path(__file__).resolve().parents[1]
log = logging.getLogger("pipeline")


# ----------------------------------------------------------------- config
def load_config(path: str | Path = ROOT / "config.yaml") -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    # turn every path into an absolute Path and make sure folders exist
    for key, rel in cfg["paths"].items():
        p = ROOT / rel
        cfg["paths"][key] = p
        (p.parent if p.suffix else p).mkdir(parents=True, exist_ok=True)
    return cfg


# ----------------------------------------------------------------- logging
def setup_logging(log_file: Path, level=logging.INFO) -> logging.Logger:
    """Log to file and console; every timestamp is UTC."""
    fmt = logging.Formatter("%(asctime)sZ | %(levelname)-7s | %(module)-16s | %(message)s",
                            datefmt="%Y-%m-%dT%H:%M:%S")
    fmt.converter = time.gmtime  # UTC timestamps
    logger = logging.getLogger("pipeline")
    logger.setLevel(level)
    logger.handlers.clear()
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(fmt)
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(ch)
    return logger


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ----------------------------------------------------------------- hashing + manifest
MANIFEST_COLS = ["file", "source", "source_url", "retrieved_at_utc", "sha256", "rows", "notes"]


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def read_manifest(manifest: Path) -> pd.DataFrame:
    if manifest.exists():
        return pd.read_csv(manifest, dtype=str)
    return pd.DataFrame(columns=MANIFEST_COLS)


def add_to_manifest(manifest: Path, file: Path, source: str, url: str, rows: int | str, notes: str = "") -> None:
    """Add or replace one raw file's row in MANIFEST.csv."""
    df = read_manifest(manifest)
    rel = file.relative_to(ROOT).as_posix()
    df = df[df["file"] != rel]
    new = pd.DataFrame([{
        "file": rel, "source": source, "source_url": url, "retrieved_at_utc": utc_now(),
        "sha256": sha256_of(file), "rows": rows, "notes": notes,
    }])
    df = pd.concat([df, new], ignore_index=True).sort_values("file")
    df.to_csv(manifest, index=False, quoting=csv.QUOTE_MINIMAL)


def verify_manifest(manifest: Path) -> pd.DataFrame:
    """Re-hash every raw file and compare with the manifest. Returns one row per file."""
    df = read_manifest(manifest)
    out = []
    for _, r in df.iterrows():
        p = ROOT / r["file"]
        actual = sha256_of(p) if p.exists() else "MISSING"
        out.append({"file": r["file"], "expected": r["sha256"], "actual": actual,
                    "ok": actual == r["sha256"]})
    return pd.DataFrame(out)


def latest_raw(manifest: Path, source: str, key: str) -> Path | None:
    """Newest raw file of one source named '<key><YYYY-MM-DD>.<ext>' (used in offline runs)."""
    df = read_manifest(manifest)
    pattern = re.escape(key) + r"\d{4}-\d{2}-\d{2}\.\w+"
    names = df["file"].str.rsplit("/", n=1).str[-1]
    df = df[(df["source"] == source) & names.str.fullmatch(pattern)]
    if df.empty:
        return None
    return ROOT / df.sort_values("retrieved_at_utc").iloc[-1]["file"]


# ----------------------------------------------------------------- polite HTTP
class PoliteClient:
    """requests wrapper: descriptive User-Agent, timeout, retries with exponential backoff,
    a minimum delay between requests, and (optionally) a robots.txt check."""

    def __init__(self, http_cfg: dict):
        self.cfg = http_cfg
        self.session = requests.Session()
        self.session.headers["User-Agent"] = http_cfg["user_agent"]
        self._last_request = 0.0
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self.requests_made = 0

    def allowed_by_robots(self, robots_url: str, url: str) -> bool:
        if robots_url not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            text = self.get(robots_url).text
            rp.parse(text.splitlines())
            self._robots[robots_url] = rp
        return self._robots[robots_url].can_fetch(self.cfg["user_agent"], url)

    def get(self, url: str, params: dict | None = None) -> requests.Response:
        attempts = self.cfg["max_retries"]
        for attempt in range(1, attempts + 1):
            wait = self.cfg["polite_delay_seconds"] - (time.time() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            try:
                self._last_request = time.time()
                self.requests_made += 1
                resp = self.session.get(url, params=params, timeout=self.cfg["timeout_seconds"])
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise requests.HTTPError(f"HTTP {resp.status_code}", response=resp)
                resp.raise_for_status()
                return resp
            except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as e:
                status = getattr(getattr(e, "response", None), "status_code", None)
                if status is not None and status < 500 and status != 429:
                    log.error("GET %s failed with HTTP %s (not retried)", url, status)
                    raise
                if attempt == attempts:
                    log.error("GET %s failed after %d attempts: %s", url, attempts, e)
                    raise
                backoff = self.cfg["backoff_seconds"] * 2 ** (attempt - 1)
                retry_after = getattr(getattr(e, "response", None), "headers", {}).get("Retry-After", "")
                if str(retry_after).isdigit():  # the server told us how long to wait
                    backoff = max(backoff, int(retry_after))
                log.warning("GET %s attempt %d/%d failed (%s); retrying in %.0fs",
                            url, attempt, attempts, e, backoff)
                time.sleep(backoff)
        raise RuntimeError("unreachable")


# ----------------------------------------------------------------- change log + rejected rows
class ChangeLog:
    """Collects one row per cleaning/transformation step -> reports/cleaning_changelog.csv"""

    def __init__(self):
        self.rows: list[dict] = []

    def add(self, step: str, column: str, rule: str, rows_affected: int,
            before_example="", after_example=""):
        self.rows.append({"step_no": len(self.rows) + 1, "step": step, "column": column, "rule": rule,
                          "rows_affected": int(rows_affected),
                          "before_example": str(before_example), "after_example": str(after_example)})
        log.info("changelog | %s | %s | %s | rows=%d", step, column, rule, rows_affected)

    def save(self, path: Path):
        pd.DataFrame(self.rows).to_csv(path, index=False)


def save_rejected(df: pd.DataFrame, reason: str, path: Path) -> int:
    """Append rejected rows (never delete!) with a reject_reason column."""
    if df.empty:
        return 0
    out = df.copy()
    out["reject_reason"] = reason
    if path.exists():  # union of columns, so rows from different stages fit in one file
        out = pd.concat([pd.read_csv(path, dtype=str), out.astype(str)], ignore_index=True)
    out.to_csv(path, index=False)
    log.info("rejected %d rows -> %s (%s)", len(df), path.name, reason)
    return len(df)
