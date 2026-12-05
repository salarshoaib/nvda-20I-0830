import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from nvda_agent.data import canonical_bars_sha256, frame_to_bars, try_canonical_sha256, validate_bars
from nvda_agent.features import FEATURES, base_rate_now, make_features, make_labels, rolling_base_rate
from nvda_agent.training import assemble_table, fit_candidate, labeled, walk_forward

GOOD = {"date": "2025-03-06", "open": 120.0, "high": 124.0, "low": 119.0, "close": 123.0, "volume": 210000000}


def bad(**kw):
    return dict(GOOD, **kw)


@pytest.mark.parametrize("row,problem", [
    (bad(close=None), "missing_close"),
    ({k: v for k, v in GOOD.items() if k != "open"}, "missing_open"),
    (bad(date="2025-3-6"), "bad_date"),
    (bad(date="2025-02-30"), "bad_date"),
    (bad(close=float("nan")), "non_finite_close"),
    (bad(high=float("inf")), "non_finite_high"),
    (bad(close="123"), "non_finite_close"),
    (bad(open=True), "non_finite_open"),
    (bad(low=-1.0), "non_positive_low"),
    (bad(open=0.0), "non_positive_open"),
    (bad(volume=-5), "negative_volume"),
    (bad(volume=1.5), "fractional_volume"),
    (bad(high=118.0), "low_above_high"),
    (bad(open=125.0), "open_outside_range"),
    (bad(close=118.5), "close_outside_range"),
])
def test_invalid_rows_rejected(row, problem):
    rep = validate_bars([row])
    assert rep.n_invalid == 1 and len(rep.valid) == 0
    assert problem in rep.issues[0]["problems"]


def test_valid_row_and_zero_volume_allowed():
    rep = validate_bars([GOOD, dict(GOOD, date="2025-03-07", volume=0)])
    assert rep.n_invalid == 0 and len(rep.valid) == 2


def test_duplicate_dates_and_order():
    rep = validate_bars([dict(GOOD, date="2025-03-07"), GOOD, dict(GOOD, close=122.0)])
    assert rep.unordered
    assert {i["date"] for i in rep.issues} == {"2025-03-06"}       # both copies rejected
    assert list(rep.valid["date"]) == ["2025-03-07"]


def test_real_malformed_rows_from_source_file():
    rows = json.loads((Path(__file__).parent / "fixtures" / "malformed_rows.json").read_text())["rows"]
    rows = [{k: v for k, v in r.items() if k != "source_ticker"} for r in rows]
    rep = validate_bars(rows)
    assert rep.n_invalid == len(rows) and len(rep.valid) == 0


def test_non_list_snapshot():
    assert validate_bars({"bars": 1}).issues[0]["problems"] == ["bars_not_a_list"]
    assert try_canonical_sha256([{"date": "2025-01-01", "close": float("nan")}]) is None


def test_canonical_hash_matches_reference():
    bars = [dict(GOOD, date="2025-03-07"), GOOD]
    ref = hashlib.sha256(json.dumps(sorted(bars, key=lambda b: b["date"]), sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()
    assert canonical_bars_sha256(bars) == ref
    assert canonical_bars_sha256(list(reversed(bars))) == ref


def test_labels_ties_down_and_last_unlabeled():
    df = pd.DataFrame({"date": ["2025-03-06", "2025-03-07", "2025-03-10", "2025-03-11"],
                       "close": [123.0, 125.0, 125.0, 121.0]})
    lab = make_labels(df)
    assert list(lab["label"][:3]) == [1.0, 0.0, 0.0]     # tie (125 -> 125) is DOWN
    assert np.isnan(lab["label"].iloc[-1])
    assert list(lab["target_date"][:3]) == ["2025-03-07", "2025-03-10", "2025-03-11"]


def test_features_at_t_do_not_use_future(nvda):
    cut = 700
    full = make_features(nvda)
    past = make_features(nvda.iloc[:cut])
    future_changed = nvda.copy()
    future_changed.loc[cut:, ["open", "high", "low", "close"]] *= 3.0
    changed = make_features(future_changed)
    pd.testing.assert_frame_equal(full.iloc[:cut].reset_index(drop=True), past.reset_index(drop=True))
    pd.testing.assert_frame_equal(changed.iloc[:cut], full.iloc[:cut])


def test_features_are_scale_free(nvda):
    a = make_features(nvda)
    scaled = nvda.copy()
    scaled[["open", "high", "low", "close"]] *= 0.25
    b = make_features(scaled)
    cols = [c for c in FEATURES if not c.startswith("vlm")]
    np.testing.assert_allclose(a[cols].to_numpy(float), b[cols].to_numpy(float), rtol=1e-9, equal_nan=True)


def test_base_rate_uses_only_visible_labels():
    labels = pd.Series([1.0, 0.0, 1.0, np.nan])
    rate = rolling_base_rate(labels)
    assert rate.iloc[0] == 0.5                  # nothing visible at the first row
    assert rate.iloc[1] == 0.95                 # clipped 1.0 (only label of row 0 visible)
    assert base_rate_now([1, 2, 1, 2]) == pytest.approx(2 / 3)


def test_walk_forward_trains_only_on_past_targets(nvda):
    wf = walk_forward(assemble_table(nvda), "2017-01-01", nvda["date"].max())
    for f in wf.folds:
        assert f["train_cutoff"] < f["fold_start"]


def test_scaler_and_winsorizer_fit_on_train_only(nvda):
    lab = labeled(assemble_table(nvda))
    train = lab[lab["target_date"] < "2016-01-01"]
    m = fit_candidate(train, "lr", {"C": 0.01}, 0.25)
    raw = train[FEATURES].to_numpy(float)
    np.testing.assert_allclose(m.lo_q, np.nanquantile(raw, 0.01, axis=0))
    assert m.meta["trained_through"] < "2016-01-01"


def test_sources_featurized_separately_and_api_wins_overlap(nvda):
    dev = nvda.iloc[:800]
    api = nvda.iloc[780:900].copy()
    api[["open", "high", "low", "close"]] *= 0.25            # different basis
    t = assemble_table(dev, api)
    assert not (t[t["source"] == "dev"]["date"] >= api["date"].min()).any()
    first_api = t[t["source"] == "api"].iloc[0]
    assert np.isnan(first_api["ret_1"])                     # no return across the seam
    assert frame_to_bars(api)[0]["date"] == api["date"].iloc[0]
