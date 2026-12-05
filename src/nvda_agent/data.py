"""Data ingestion, validation and canonical hashing.

Validation follows the README field table. Invalid rows are rejected (never repaired or invented).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from dataclasses import dataclass, field

import pandas as pd

COLUMNS = ("date", "open", "high", "low", "close", "volume")
PRICE_COLS = ("open", "high", "low", "close")


def canonical_bars_sha256(bars: list) -> str:
    """README reference: json.dumps over bars sorted by date (stable), sorted keys, compact, no NaN."""
    ordered = sorted(bars, key=lambda b: str(b.get("date")) if isinstance(b, dict) else "")
    text = json.dumps(ordered, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def try_canonical_sha256(bars) -> str | None:
    try:
        if not isinstance(bars, list):
            return None
        return canonical_bars_sha256(bars)
    except (TypeError, ValueError):
        return None


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _parse_date(v) -> dt.date | None:
    if not isinstance(v, str) or len(v) != 10:
        return None
    try:
        return dt.date.fromisoformat(v)
    except ValueError:
        return None


def validate_row(row) -> list[str]:
    """Return a list of problems for one bar (empty list = valid)."""
    if not isinstance(row, dict):
        return ["not_an_object"]
    problems = []
    for col in COLUMNS:
        if col not in row or row[col] is None:
            problems.append(f"missing_{col}")
    if problems:
        return problems
    if _parse_date(row["date"]) is None:
        problems.append("bad_date")
    for col in PRICE_COLS:
        if not _is_number(row[col]):
            problems.append(f"non_finite_{col}")
        elif float(row[col]) <= 0:
            problems.append(f"non_positive_{col}")
    vol = row["volume"]
    if not _is_number(vol):
        problems.append("non_finite_volume")
    else:
        if float(vol) < 0:
            problems.append("negative_volume")
        if float(vol) != math.floor(float(vol)):
            problems.append("fractional_volume")
    if not any(p.startswith(("non_finite", "non_positive")) for p in problems):
        o, h, low, c = (float(row[k]) for k in PRICE_COLS)
        if low > h:
            problems.append("low_above_high")
        if not (low <= o <= h):
            problems.append("open_outside_range")
        if not (low <= c <= h):
            problems.append("close_outside_range")
    return problems


@dataclass
class ValidationReport:
    n_rows: int
    valid: pd.DataFrame                     # valid rows, unique dates, ascending
    issues: list[dict] = field(default_factory=list)   # {"date", "index", "problems", "row"}
    unordered: bool = False

    @property
    def n_invalid(self) -> int:
        return len(self.issues)

    def summary(self) -> dict:
        kinds: dict[str, int] = {}
        for issue in self.issues:
            for p in issue["problems"]:
                kinds[p] = kinds.get(p, 0) + 1
        return {"rows": self.n_rows, "valid_rows": int(len(self.valid)), "invalid_rows": self.n_invalid,
                "problem_counts": kinds, "unordered": self.unordered}


def validate_bars(bars) -> ValidationReport:
    """Validate an API snapshot (list of dicts). Duplicate dates invalidate every copy of that date."""
    if not isinstance(bars, list):
        return ValidationReport(0, empty_frame(), [{"date": None, "index": None, "problems": ["bars_not_a_list"],
                                                    "row": None}])
    issues, good = [], []
    dates_seen: dict[str, int] = {}
    for row in bars:
        if isinstance(row, dict) and isinstance(row.get("date"), str):
            dates_seen[row["date"]] = dates_seen.get(row["date"], 0) + 1
    for i, row in enumerate(bars):
        problems = validate_row(row)
        d = row.get("date") if isinstance(row, dict) else None
        if isinstance(d, str) and dates_seen.get(d, 0) > 1:
            problems.append("duplicate_date")
        if problems:
            issues.append({"date": d if isinstance(d, str) else None, "index": i, "problems": problems,
                           "row": _jsonable(row)})
        else:
            good.append({"date": row["date"], **{k: float(row[k]) for k in PRICE_COLS},
                         "volume": int(row["volume"])})
    dates = [b.get("date") for b in bars if isinstance(b, dict) and isinstance(b.get("date"), str)]
    unordered = dates != sorted(dates)
    frame = pd.DataFrame(good, columns=list(COLUMNS)) if good else empty_frame()
    frame = frame.sort_values("date").reset_index(drop=True)
    return ValidationReport(len(bars), frame, issues, unordered)


def _jsonable(row):
    try:
        json.dumps(row, allow_nan=False)
        return row
    except (TypeError, ValueError):
        return repr(row)[:500]


def empty_frame() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype="object" if c == "date" else "float64") for c in COLUMNS})


def load_csv(path: str) -> ValidationReport:
    """Load a six-column NVDA CSV and validate it with the same rules as API bars."""
    raw = pd.read_csv(resolve_dataset(path), dtype={"date": str})
    missing = [c for c in COLUMNS if c not in raw.columns]
    if missing:
        raise ValueError(f"{path}: missing columns {missing}")
    rows = []
    for rec in raw[list(COLUMNS)].to_dict("records"):
        rec = {k: (None if (isinstance(v, float) and math.isnan(v)) else v) for k, v in rec.items()}
        if isinstance(rec.get("volume"), float) and rec["volume"] is not None and rec["volume"].is_integer():
            rec["volume"] = int(rec["volume"])
        rows.append(rec)
    return validate_bars(rows)


def resolve_dataset(path: str, remote_dirs=("/dvc_remote", "/app/dvc_remote", "dvc_remote")) -> str:
    """Return a readable dataset path. If the DVC-tracked file has not been pulled, read the identical bytes
    from the packaged DVC cache committed in the repo (content-addressed by the md5 in <file>.dvc)."""
    import os
    import re
    if os.path.exists(path):
        return path
    dvc_file = path + ".dvc"
    if os.path.exists(dvc_file):
        m = re.search(r"md5:\s*([0-9a-f]{32})", open(dvc_file, encoding="utf-8").read())
        if m:
            h = m.group(1)
            for root in remote_dirs:
                cand = os.path.join(root, "files", "md5", h[:2], h[2:])
                if os.path.exists(cand):
                    return cand
    return path


def frame_to_bars(df: pd.DataFrame) -> list[dict]:
    return [{"date": r.date, "open": float(r.open), "high": float(r.high), "low": float(r.low),
             "close": float(r.close), "volume": int(r.volume)} for r in df.itertuples(index=False)]


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(resolve_dataset(path), "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
