"""No-show prediction for appointments (logistic regression).

Trained on synthetic appointment history whose behaviour mirrors published no-show studies:
longer lead time, early slots, Mondays, rain and a history of missed visits raise the risk;
priority patients (seniors, emergencies) rarely miss.
"""
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

PRIORITIES = ["normal", "senior", "pregnant", "disabled", "emergency"]


def _features(lead_days, hour, dow, priority, prior_noshows, rain):
    return [
        min(lead_days, 30) / 30,
        1.0 if hour < 10 else 0.0,
        1.0 if hour >= 16 else 0.0,
        1.0 if dow == 0 else 0.0,
        1.0 if dow >= 5 else 0.0,
        1.0 if priority in ("senior", "pregnant", "disabled") else 0.0,
        1.0 if priority == "emergency" else 0.0,
        min(prior_noshows, 5) / 5,
        float(rain),
    ]


class NoShowModel:
    def __init__(self, seed: int = 11):
        rng = np.random.default_rng(seed)
        n = 6000
        lead = rng.integers(0, 30, n)
        hour = rng.integers(8, 20, n)
        dow = rng.integers(0, 7, n)
        pr = rng.choice(PRIORITIES, n, p=[0.75, 0.12, 0.05, 0.04, 0.04])
        prior = rng.poisson(0.4, n)
        rain = rng.random(n) < 0.15
        X = np.array([_features(*t) for t in zip(lead, hour, dow, pr, prior, rain)])
        true_w = np.array([2.2, 0.5, 0.35, 0.3, 0.2, -0.6, -2.0, 2.4, 0.6])
        logits = -2.6 + X @ true_w
        y = rng.random(n) < 1 / (1 + np.exp(-logits))
        split = int(n * 0.8)
        self.model = LogisticRegression(max_iter=500).fit(X[:split], y[:split])
        self.auc = round(float(roc_auc_score(y[split:], self.model.predict_proba(X[split:])[:, 1])), 3)
        self.base_rate = round(float(y.mean()), 3)

    def predict(self, lead_days: float, hour: int, dow: int, priority: str = "normal",
                prior_noshows: int = 0, rain: int = 0) -> float:
        x = np.array([_features(lead_days, hour, dow, priority, prior_noshows, rain)])
        return round(float(self.model.predict_proba(x)[0, 1]), 3)


noshow_model = NoShowModel()
