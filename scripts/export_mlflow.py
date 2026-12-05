"""Export MLflow run summaries (params, metrics, tags, artifacts list) to evidence/mlflow/runs.json via the REST API."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

URI = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:5000"
OUT = Path(__file__).resolve().parents[1] / "evidence" / "mlflow"


def main() -> None:
    c = httpx.Client(base_url=URI, timeout=20)
    exps = c.get("/api/2.0/mlflow/experiments/search", params={"max_results": 100}).json().get("experiments", [])
    exp_ids = [e["experiment_id"] for e in exps if e["name"] == "nvda-direction"]
    runs = c.post("/api/2.0/mlflow/runs/search", json={"experiment_ids": exp_ids, "max_results": 500,
                                                       "order_by": ["attributes.start_time ASC"]}).json().get("runs", [])
    out = []
    for r in runs:
        info, data = r["info"], r.get("data", {})
        arts = c.get("/api/2.0/mlflow/artifacts/list", params={"run_id": info["run_id"]}).json().get("files", [])
        out.append({"run_id": info["run_id"], "run_name": info.get("run_name"), "status": info["status"],
                    "start_time": info["start_time"],
                    "params": {p["key"]: p["value"] for p in data.get("params", [])},
                    "metrics": {m["key"]: m["value"] for m in data.get("metrics", [])},
                    "tags": {t["key"]: t["value"] for t in data.get("tags", []) if not t["key"].startswith("mlflow.")},
                    "artifacts": [a["path"] for a in arts]})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "runs.json").write_text(json.dumps({"tracking_uri": URI, "experiment_ids": exp_ids, "runs": out},
                                              indent=2) + "\n", encoding="utf-8")
    print(f"{len(out)} runs exported; stages:", [r["tags"].get("stage") for r in out])


if __name__ == "__main__":
    main()
