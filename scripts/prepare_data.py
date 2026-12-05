"""Clean the supplied multi-ticker file down to the NVDA-only development dataset.

Usage: python scripts/prepare_data.py <path/to/all_stocks_5yr.csv> data/nvda.csv
Writes the six README columns (date,open,high,low,close,volume) for NVDA, validated with the same rules the
service applies to API bars, plus data/nvda.provenance.json (source hash, row counts, validation summary).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nvda_agent.data import COLUMNS, file_sha256, validate_bars  # noqa: E402


def main(src: str, dst: str) -> None:
    raw = pd.read_csv(src, dtype={"date": str})
    nvda = raw[raw["Name"] == "NVDA"].copy()
    rows = []
    for rec in nvda[list(COLUMNS)].to_dict("records"):
        rec = {k: (None if isinstance(v, float) and pd.isna(v) else v) for k, v in rec.items()}
        rows.append(rec)
    report = validate_bars(rows)
    if report.n_invalid:
        print("rejected rows:", json.dumps(report.issues, default=str)[:2000])
    clean = report.valid
    out = Path(dst)
    out.parent.mkdir(parents=True, exist_ok=True)
    clean.to_csv(out, index=False, columns=list(COLUMNS), lineterminator="\n")
    prov = {
        "source_file": Path(src).name,
        "source_sha256": file_sha256(src),
        "source_rows": int(len(raw)),
        "source_tickers": int(raw["Name"].nunique()),
        "source_null_counts": {k: int(v) for k, v in raw.isna().sum().items()},
        "filter": "Name == 'NVDA'; columns date,open,high,low,close,volume; rows validated with nvda_agent.data",
        "nvda_rows_in_source": int(len(nvda)),
        "validation": report.summary(),
        "output_file": out.name,
        "output_rows": int(len(clean)),
        "output_sha256": file_sha256(str(out)),
        "date_min": clean["date"].min(),
        "date_max": clean["date"].max(),
    }
    out.with_suffix(".provenance.json").write_text(json.dumps(prov, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(prov, indent=2))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
