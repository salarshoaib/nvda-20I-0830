import os
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
DATA = ROOT / "data" / "nvda.csv"
os.environ.setdefault("MOCK_DATASET", str(DATA))
os.environ.setdefault("MOCK_EVENT_WINDOW", "30")
os.environ.setdefault("WALKFORWARD_PATH", str(ROOT / "evidence" / "ml" / "walkforward.json"))


@pytest.fixture(scope="session")
def nvda() -> pd.DataFrame:
    from nvda_agent.data import load_csv
    return load_csv(str(DATA)).valid


@pytest.fixture
def env(tmp_path):
    return {"ROLL_NO": "20I-0830", "DATA_MODE": "offline", "DATASET_PATH": str(DATA),
            "EVIDENCE_PATH": str(tmp_path / "evidence"), "STATE_PATH": str(tmp_path / "state"),
            "POLL_SECONDS": "1", "BARS_LIMIT": "750", "MLFLOW_TRACKING_URI": ""}
