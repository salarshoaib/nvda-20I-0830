"""Model definition: classifier on scale-free features, shrunk toward the causal base rate.

p = clip(base + lam * (p_model - base), lo, hi). lam = 0 is exactly the base-rate predictor.
"""
from __future__ import annotations

import hashlib
import io
import os
import tempfile

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from .features import FEATURES

MODEL_KINDS = ("lr", "hgb")


class NvdaModel:
    def __init__(self, kind: str = "lr", params: dict | None = None, lam: float = 0.5,
                 clip_lo: float = 0.05, clip_hi: float = 0.95, seed: int = 20830):
        if kind not in MODEL_KINDS:
            raise ValueError(kind)
        self.kind = kind
        self.params = dict(params or {})
        self.lam = float(lam)
        self.clip_lo, self.clip_hi = clip_lo, clip_hi
        self.seed = seed
        self.features = list(FEATURES)
        self.scaler: StandardScaler | None = None
        self.clf = None
        self.lo_q: np.ndarray | None = None
        self.hi_q: np.ndarray | None = None
        self.meta: dict = {}

    # ---- fitting ----
    def _matrix(self, X: pd.DataFrame) -> np.ndarray:
        m = X[self.features].to_numpy(dtype=float)
        m = np.clip(m, self.lo_q, self.hi_q)        # winsorize with training-window quantiles only
        m = np.where(np.isnan(m), 0.0, m)
        return self.scaler.transform(m)

    def fit(self, X: pd.DataFrame, y: np.ndarray, sample_weight=None) -> NvdaModel:
        raw = X[self.features].to_numpy(dtype=float)
        self.lo_q = np.nanquantile(raw, 0.01, axis=0)
        self.hi_q = np.nanquantile(raw, 0.99, axis=0)
        clipped = np.clip(raw, self.lo_q, self.hi_q)
        self.scaler = StandardScaler().fit(np.where(np.isnan(clipped), np.nanmean(clipped, axis=0), clipped))
        self.scaler.mean_ = np.nan_to_num(self.scaler.mean_)
        Xm = self._matrix(X)
        if self.kind == "lr":
            self.clf = LogisticRegression(C=self.params.get("C", 0.1), max_iter=2000)
        else:
            self.clf = HistGradientBoostingClassifier(
                max_depth=self.params.get("max_depth", 2), max_iter=self.params.get("max_iter", 100),
                learning_rate=self.params.get("learning_rate", 0.05), l2_regularization=1.0,
                min_samples_leaf=self.params.get("min_samples_leaf", 40), random_state=self.seed)
        self.clf.fit(Xm, np.asarray(y).astype(int), sample_weight=sample_weight)
        return self

    # ---- inference ----
    def raw_proba(self, X: pd.DataFrame) -> np.ndarray:
        return self.clf.predict_proba(self._matrix(X))[:, 1]

    def predict_proba(self, X: pd.DataFrame, base: np.ndarray | float) -> np.ndarray:
        base = np.broadcast_to(np.asarray(base, dtype=float), (len(X),))
        p = base + self.lam * (self.raw_proba(X) - base)
        return np.clip(p, self.clip_lo, self.clip_hi)

    def describe(self) -> dict:
        return {"kind": self.kind, "params": self.params, "lam": self.lam, "features": self.features,
                "clip": [self.clip_lo, self.clip_hi], **self.meta}


def save_model(model: NvdaModel, directory: str, stem: str) -> tuple[str, str]:
    """Serialize atomically; return (path, sha256 of the file bytes)."""
    os.makedirs(directory, exist_ok=True)
    buf = io.BytesIO()
    joblib.dump(model, buf, compress=3)
    data = buf.getvalue()
    sha = hashlib.sha256(data).hexdigest()
    path = os.path.join(directory, f"{stem}-{sha[:8]}.joblib")
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return path, sha


def load_model(path: str, expected_sha: str | None = None) -> NvdaModel:
    with open(path, "rb") as f:
        data = f.read()
    sha = hashlib.sha256(data).hexdigest()
    if expected_sha and sha != expected_sha:
        raise ValueError(f"model hash mismatch for {path}: {sha} != {expected_sha}")
    model = joblib.load(io.BytesIO(data))
    if not isinstance(model, NvdaModel):
        raise ValueError(f"{path} is not an NvdaModel")
    return model


def brier(p, y) -> float:
    p, y = np.asarray(p, float), np.asarray(y, float)
    return float(np.mean((p - y) ** 2))


def log_loss(p, y) -> float:
    p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
    y = np.asarray(y, float)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def scores(p, y, base) -> dict:
    p, y, base = (np.asarray(a, float) for a in (p, y, base))
    pred = (p > 0.5).astype(int)
    yi = y.astype(int)
    acc = float(np.mean(pred == yi))
    tpr = float(np.mean(pred[yi == 1] == 1)) if (yi == 1).any() else float("nan")
    tnr = float(np.mean(pred[yi == 0] == 0)) if (yi == 0).any() else float("nan")
    b_model, b_base = brier(p, y), brier(base, y)
    return {"n": int(len(y)), "brier": b_model, "baseline_brier": b_base,
            "brier_skill": (1 - b_model / b_base) if b_base > 0 else 0.0,
            "log_loss": log_loss(p, y), "accuracy": acc, "balanced_accuracy": (tpr + tnr) / 2,
            "up_fraction": float(y.mean()), "mean_prob": float(p.mean()), "prob_std": float(p.std())}
