import dataclasses
import os

import numpy as np
import pytest

from nvda_agent.config import ConfigError, load_settings
from nvda_agent.contract import PAYLOAD_KEYS, abstained, predicted
from nvda_agent.drift import data_drift, performance_drift
from nvda_agent.gate import quality_gate
from nvda_agent.policy import FROZEN_POLICY as P
from nvda_agent.registry import Registry
from nvda_agent.training import assemble_table, fit_candidate, labeled

COMMON = dict(roll_no="20I-0830", session_id="s", event_id="e1", as_of="2025-03-06", target_date="2025-03-07",
              model_version="nvda-v1-abcdef12", model_sha256="a" * 64, trained_through="2025-03-05",
              data_sha256="b" * 64, drift_detected=False)


def test_predicted_envelope_exact_keys_and_direction():
    p = predicted(**COMMON, probability_up=0.63)
    assert tuple(p) == PAYLOAD_KEYS
    assert p["direction"] == "UP" and p["status"] == "PREDICTED" and p["symbol"] == "NVDA"
    assert predicted(**COMMON, probability_up=0.5)["direction"] == "DOWN"       # UP only if > 0.5
    assert predicted(**COMMON, probability_up=0.30)["direction"] == "DOWN"


@pytest.mark.parametrize("p", [float("nan"), -0.01, 1.01, float("inf")])
def test_invalid_probability_rejected(p):
    with pytest.raises(ValueError):
        predicted(**COMMON, probability_up=p)


def test_trained_through_cannot_exceed_as_of():
    with pytest.raises(ValueError):
        predicted(**dict(COMMON, trained_through="2025-03-07"), probability_up=0.5)


def test_abstention_envelope():
    a = abstained(**dict(COMMON, data_sha256=None), reason_code="INVALID_DATA")
    assert a["direction"] is None and a["probability_up"] is None and a["status"] == "ABSTAINED"
    assert isinstance(a["drift_detected"], bool) and tuple(a) == PAYLOAD_KEYS
    with pytest.raises(ValueError):
        abstained(**dict(COMMON, data_sha256=None), reason_code="INSUFFICIENT_DATA")
    with pytest.raises(ValueError):
        abstained(**COMMON, reason_code="MISSED")


def _series(n, seed=0, vol=0.02, volume=1e7):
    rng = np.random.default_rng(seed)
    r = rng.normal(0, vol, n)
    close = 100 * np.exp(np.cumsum(r))
    import pandas as pd
    return pd.DataFrame({"date": [f"2030-{i // 28 + 1:02d}-{i % 28 + 1:02d}" for i in range(n)],
                         "open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
                         "volume": (volume * np.exp(rng.normal(0, 0.3, n))).astype(int)})


def test_drift_silent_on_stationary_and_fires_on_shift():
    import pandas as pd
    base = _series(300)
    assert not data_drift(base, P)["detected"]
    shifted = _series(30, seed=5, vol=0.08)
    shifted["close"] = shifted["close"] / shifted["close"].iloc[0] * base["close"].iloc[-1]
    both = pd.concat([base, shifted.assign(date=[f"2031-01-{i + 1:02d}" for i in range(30)])], ignore_index=True)
    d = data_drift(both, P)
    assert d["detected"] and "volatility" in d["triggers"]


def test_drift_min_sample_guard():
    d = data_drift(_series(60), P)
    assert not d["evaluated"] and not d["detected"]


def test_drift_invariant_to_price_scale():
    s = _series(300, seed=3)
    s2 = s.copy()
    s2[["open", "high", "low", "close"]] *= 0.25
    a, b = data_drift(s, P), data_drift(s2, P)
    assert a["ks_p"] == pytest.approx(b["ks_p"]) and a["vol_ratio"] == pytest.approx(b["vol_ratio"])


def test_performance_drift_needs_matured_labels():
    good = [{"p": 0.5, "base": 0.5, "y": i % 2} for i in range(10)]
    assert not performance_drift(good, P)["evaluated"]
    bad = [{"p": 0.95 if i % 2 == 0 else 0.05, "base": 0.5, "y": i % 2} for i in range(30)]
    assert performance_drift(bad, P)["detected"]


def test_config_replay_requires_credentials(env):
    with pytest.raises(ConfigError, match="MARKET_API_URL, MARKET_API_TOKEN, SESSION_ID"):
        load_settings(dict(env, DATA_MODE="replay"))
    s = load_settings(env)                    # offline starts without credentials
    assert not s.replay and s.market_api_token == ""


def test_replay_ignores_policy_overrides(env):
    over = dict(env, DATA_MODE="replay", MARKET_API_URL="http://x", MARKET_API_TOKEN="t", SESSION_ID="s",
                DRIFT_RECENT_WINDOW="5", GATE_MIN_BRIER_IMPROVEMENT="-1")
    assert load_settings(over).policy == P
    off = load_settings(dict(env, DRIFT_RECENT_WINDOW="25"))
    assert off.policy.drift_recent_window == 25


def test_config_rejects_bad_values(env):
    for k, v in (("BARS_LIMIT", "0"), ("BARS_LIMIT", "1501"), ("POLL_SECONDS", "-1"), ("DATA_MODE", "live")):
        with pytest.raises(ConfigError):
            load_settings(dict(env, **{k: v}))
    with pytest.raises(ConfigError):
        load_settings(dict(env, ROLL_NO=""))


# ---------------- quality gate: both outcomes + fallback ----------------
@pytest.fixture(scope="module")
def models(nvda):
    lab = labeled(assemble_table(nvda))
    train, hold = lab[lab["target_date"] < "2017-06-01"], lab[lab["date"] >= "2017-06-01"]
    good = fit_candidate(train, "lr", {"C": 0.01}, 0.25)
    poisoned_train = train.copy()
    poisoned_train["label"] = 1 - poisoned_train["label"]          # label-flipped (poisoned) data
    poisoned = fit_candidate(poisoned_train, "lr", {"C": 10.0}, 1.0)
    return train, hold, good, poisoned


def test_gate_rejects_poisoned_candidate(models, tmp_path):
    _, hold, good, poisoned = models
    base = hold["base"].to_numpy()
    reg = Registry(str(tmp_path))
    inc = reg.promote(reg.save_candidate(good), "incumbent")
    cand = reg.save_candidate(poisoned)
    g = quality_gate(poisoned.predict_proba(hold, base), good.predict_proba(hold, base), base,
                     hold["label"], P, True, cand["sha256"])
    assert not g["passed"] and not g["checks"]["beats_incumbent"]
    reg.discard(cand)
    assert reg.serving()[1]["version"] == inc["version"]          # incumbent keeps serving
    assert not os.path.exists(cand["path"])


def test_gate_promotes_better_candidate_and_it_serves(models, tmp_path):
    _, hold, good, poisoned = models
    base = hold["base"].to_numpy()
    reg = Registry(str(tmp_path))
    old = reg.promote(reg.save_candidate(poisoned), "weak incumbent")
    cand = reg.save_candidate(good)
    g = quality_gate(good.predict_proba(hold, base), poisoned.predict_proba(hold, base), base,
                     hold["label"], P, True, cand["sha256"])
    assert g["passed"], g
    new = reg.promote(cand, "gate passed")
    assert new["version"] != old["version"] and new["sha256"] == cand["sha256"]
    assert reg.serving()[1]["version"] == new["version"]
    model, entry = Registry(str(tmp_path)).load_current()           # survives restart
    assert entry["version"] == new["version"]
    np.testing.assert_allclose(model.predict_proba(hold, base), good.predict_proba(hold, base))


def test_gate_rejects_degenerate_and_bad_reload(models):
    _, hold, good, _ = models
    base = hold["base"].to_numpy()
    y = hold["label"]
    g = quality_gate(np.full(len(y), 0.5), base, base, y, P, True, "a" * 64)
    assert not g["checks"]["non_degenerate"]
    g = quality_gate(good.predict_proba(hold, base), base, base, y, P, False, "a" * 64)
    assert not g["checks"]["reload_reproduces"] and not g["passed"]
    assert dataclasses.asdict(P)["gate_min_brier_improvement"] > 0


def test_corrupt_model_falls_back_to_last_known_good(models, tmp_path):
    _, _, good, poisoned = models
    reg = Registry(str(tmp_path))
    first = reg.promote(reg.save_candidate(good), "v1")
    second = reg.promote(reg.save_candidate(poisoned), "v2")
    with open(second["path"], "wb") as f:
        f.write(b"corrupted")
    model, entry = Registry(str(tmp_path)).load_current()
    assert model is not None and entry["sha256"] == first["sha256"]


def test_missing_model_gives_none_and_baseline_spec(tmp_path):
    reg = Registry(str(tmp_path))
    assert reg.load_current() == (None, None)
    assert len(reg.baseline_sha) == 64
