"""Demand forecasting.

One gradient-boosted model is trained across all products. Each training row is
"standing on day t, predict day t+h", and every feature uses only what was known on day t,
so the same code serves training, backtesting and live forecasts without leaking the future.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd
from scipy.optimize import nnls
from sklearn.ensemble import HistGradientBoostingRegressor

from . import db

HORIZON = 56          # days ahead; covers lead time plus the weekly review for most suppliers
LOOKBACK = 56         # days of history behind the features
MIN_HISTORY = 180     # below this the model is not trained and the weekday average is used
FOLDS = 4
MODEL = "Machine learning"
BASELINES = ["Weekday average", "4-week average", "Same day last week"]
Z80 = 1.2816


@dataclass
class History:
    """Daily demand as a (days x products) grid. Days that ended with no stock are blank:
    sales on those days understate demand, so the model must not learn from them."""
    dates: pd.DatetimeIndex
    product_ids: list[int]
    demand: np.ndarray            # NaN on stock-out days
    discount: np.ndarray          # covers HORIZON extra days, because promotions are planned ahead
    category: np.ndarray
    price: np.ndarray

    def upto(self, days: int) -> "History":
        return History(self.dates[:days], self.product_ids, self.demand[:days],
                       self.discount[:days + HORIZON], self.category, self.price)


def load_history(conn) -> History:
    products = db.query(conn, "SELECT product_id, category, unit_price FROM products ORDER BY product_id")
    first, last = conn.execute(
        "SELECT MIN(movement_date), MAX(movement_date) FROM stock_movements WHERE kind = 'sale'").fetchone()
    if first is None:
        raise ValueError("There are no sales to forecast from yet.")
    dates = pd.date_range(first, last)
    ids = products["product_id"].tolist()
    sales = db.query(conn, """SELECT movement_date, product_id, -SUM(qty) AS units
                              FROM stock_movements WHERE kind = 'sale' GROUP BY 1, 2""")
    demand = (sales.assign(movement_date=pd.to_datetime(sales["movement_date"]))
              .pivot(index="movement_date", columns="product_id", values="units")
              .reindex(index=dates, columns=ids).fillna(0).to_numpy(float).copy())
    demand[closing_stock(conn, dates, ids) == 0] = np.nan

    discount = np.zeros((len(dates) + HORIZON, len(ids)))
    column = {pid: i for i, pid in enumerate(ids)}
    for row in conn.execute("SELECT product_id, start_date, end_date, discount_pct FROM promotions"):
        a = (pd.Timestamp(row["start_date"]) - dates[0]).days
        b = (pd.Timestamp(row["end_date"]) - dates[0]).days + 1
        discount[max(a, 0):max(b, 0), column[row["product_id"]]] = row["discount_pct"]
    return History(dates, ids, demand, discount,
                   products["category"].astype("category").cat.codes.to_numpy(),
                   products["unit_price"].to_numpy(float))


def closing_stock(conn, dates: pd.DatetimeIndex, ids: list[int]) -> np.ndarray:
    moves = db.query(conn, "SELECT movement_date, product_id, SUM(qty) AS qty FROM stock_movements GROUP BY 1, 2")
    grid = (moves.assign(movement_date=pd.to_datetime(moves["movement_date"]))
            .pivot(index="movement_date", columns="product_id", values="qty")
            .reindex(columns=ids).fillna(0).sort_index().cumsum())
    return grid.reindex(dates, method="ffill").fillna(0).to_numpy()


def _mean(values: np.ndarray, fallback) -> np.ndarray:
    """Column means that ignore blanks, with a fallback where a whole column is blank."""
    known = ~np.isnan(values)
    count = known.sum(axis=0)
    total = np.where(known, values, 0).sum(axis=0)
    return np.where(count > 0, total / np.maximum(count, 1), fallback)


def features(h: History, t: int) -> tuple[np.ndarray, np.ndarray]:
    """Features for every (horizon, product) seen from day index t. Returns (X, level)."""
    n = len(h.product_ids)
    past = h.demand[:t + 1]
    normal = np.where(h.discount[:t + 1] > 0, np.nan, past)     # demand without promotion uplift
    overall = _mean(past[-LOOKBACK:], _mean(past, 0.0))
    level = np.maximum(_mean(normal[-LOOKBACK:], overall), 0.1)

    m7, m28 = _mean(normal[-7:], level), _mean(normal[-28:], level)
    older = _mean(normal[-56:-28], level)
    recent = normal[-LOOKBACK:]
    spread = np.sqrt(_mean((recent - level) ** 2, 0.0)) / level
    day_of_week = h.dates.day_of_week.to_numpy()[:t + 1][-LOOKBACK:]
    by_weekday = np.stack([_mean(recent[day_of_week == d], level) / level for d in range(7)])

    steps = np.arange(1, HORIZON + 1)
    target = h.dates[t] + pd.to_timedelta(steps, unit="D")
    weekday, doy = target.day_of_week.to_numpy(), target.day_of_year.to_numpy()

    # How the same period last year compared with the weeks leading up to it.
    last_year = np.full((HORIZON, n), np.nan)
    if t - 364 - 28 >= 0:
        before = _mean(normal[t - 364 - 27:t - 364 + 1], np.nan)
        for k in range(HORIZON):
            centre = t + k + 1 - 364
            last_year[k] = _mean(normal[centre - 7:centre + 8], np.nan) / np.where(before > 0, before, np.nan)

    def per_product(v):
        return np.broadcast_to(v, (HORIZON, n))

    def per_step(v):
        return np.broadcast_to(np.asarray(v, float)[:, None], (HORIZON, n))

    X = np.stack([
        per_step(steps), per_step(weekday),
        per_step(np.sin(2 * np.pi * doy / 365)), per_step(np.cos(2 * np.pi * doy / 365)),
        by_weekday[weekday], per_product(m7 / level), per_product(m28 / level),
        per_product(m28 / np.maximum(older, 0.1)), per_product(spread), per_product(np.log(level)),
        h.discount[t + 1:t + 1 + HORIZON], last_year,
        per_product(h.category.astype(float)), per_product(np.log(h.price)),
    ], axis=-1)
    return X.reshape(HORIZON * n, -1), level


def train(h: History, seed: int = 0) -> HistGradientBoostingRegressor:
    """Fit on every weekly origin whose targets lie inside the history given."""
    days, n = h.demand.shape
    rows, targets, weights = [], [], []
    for t in range(days - 2, LOOKBACK - 2, -7):
        X, level = features(h, t)
        y = np.full((HORIZON, n), np.nan)
        known = h.demand[t + 1:t + 1 + HORIZON]
        y[:len(known)] = known
        ratio, weight = (y / level).ravel(), np.broadcast_to(level, y.shape).ravel()
        keep = ~np.isnan(ratio)
        rows.append(X[keep]), targets.append(ratio[keep]), weights.append(weight[keep])
    # Learning demand relative to its own recent level lets fast and slow sellers share one model.
    model = HistGradientBoostingRegressor(
        loss="poisson", learning_rate=0.06, max_iter=180, max_leaf_nodes=24,
        min_samples_leaf=200, l2_regularization=5.0, random_state=seed)
    return model.fit(np.concatenate(rows), np.concatenate(targets), sample_weight=np.concatenate(weights))


def predict(model, h: History) -> np.ndarray:
    """Forecast the HORIZON days after the end of the history: (days ahead x products)."""
    X, level = features(h, len(h.dates) - 1)
    return model.predict(X).reshape(HORIZON, -1) * level


def baseline(name: str, h: History) -> np.ndarray:
    n = len(h.product_ids)
    overall = _mean(h.demand[-LOOKBACK:], _mean(h.demand, 0.0))
    weekday = h.dates.day_of_week.to_numpy()
    future = (weekday[-1] + np.arange(1, HORIZON + 1)) % 7
    if name == "4-week average":
        return np.broadcast_to(_mean(h.demand[-28:], overall), (HORIZON, n)).copy()
    window = 56 if name == "Weekday average" else 7
    recent, days = h.demand[-window:], weekday[-window:]
    return np.stack([_mean(recent[days == d], overall) if (days == d).any() else overall for d in range(7)])[future]


def backtest(h: History, folds: int = FOLDS) -> dict:
    """Replay the past: forecast from several earlier dates and compare with what then sold."""
    days = len(h.dates)
    use_ml = days - folds * HORIZON >= MIN_HISTORY
    if not use_ml:
        folds = max(0, min(folds, (days - LOOKBACK) // HORIZON))
    names = ([MODEL] if use_ml else []) + BASELINES
    predictions, actuals = {m: [] for m in names}, []
    for k in range(folds, 0, -1):
        seen = h.upto(days - k * HORIZON)
        actuals.append(h.demand[days - k * HORIZON:days - (k - 1) * HORIZON])
        if use_ml:
            predictions[MODEL].append(predict(train(seen), seen))
        for m in BASELINES:
            predictions[m].append(baseline(m, seen))
    if not folds:
        return {"names": names, "folds": 0}
    return {"names": names, "folds": folds, "actual": np.stack(actuals),
            "predicted": {m: np.stack(p) for m, p in predictions.items()}}


def _blocks(actual: np.ndarray, predicted: np.ndarray, size: int):
    """Totals over consecutive blocks of days; stock-out days are left out of both sides."""
    known = ~np.isnan(actual)
    count = HORIZON // size
    shape = (actual.shape[0], count, size, actual.shape[2])
    a = np.where(known, actual, 0)[:, :count * size].reshape(shape).sum(axis=2)
    p = np.where(known, predicted, 0)[:, :count * size].reshape(shape).sum(axis=2)
    return a, p


def score(actual: np.ndarray, predicted: np.ndarray) -> dict:
    """WAPE = total absolute error / total demand, by day and by 4-week total."""
    a1, p1 = _blocks(actual, predicted, 1)
    a28, p28 = _blocks(actual, predicted, 28)
    total = max(a1.sum(), 1e-9)
    return {"wape_daily": float(np.abs(p1 - a1).sum() / total),
            "wape_4_weeks": float(np.abs(p28 - a28).sum() / total),
            "bias": float((p1 - a1).sum() / total)}


def error_model(actual: np.ndarray, predicted: np.ndarray, sizes) -> tuple[float, float]:
    """Fit variance = a*F + b*F^2, where F is the forecast total over a window.

    Random noise grows with F, and being consistently too high or low grows with F squared.
    Safety stock needs the error of the total over the lead time, not of a single day.
    """
    forecast, squared = [], []
    for size in sizes:
        a, p = _blocks(actual, predicted, size)
        keep = p > 0
        forecast.append(p[keep]), squared.append((a - p)[keep] ** 2)
    f, e = np.concatenate(forecast), np.concatenate(squared)
    (a, b), _ = nnls(np.column_stack([f, f ** 2]) / f[:, None] ** 1.5, e / f ** 1.5)
    return float(a), float(b)


def run(conn) -> int:
    """Backtest, pick the most accurate method, forecast the next 8 weeks and save it all."""
    h = load_history(conn)
    test = backtest(h)
    scores = {m: score(test["actual"], test["predicted"][m]) for m in test["names"]} if test["folds"] else {}
    # The 4-week total is what a reorder depends on, so it decides which method is used.
    best = min(scores, key=lambda m: scores[m]["wape_4_weeks"]) if scores else BASELINES[0]
    if scores:
        daily = error_model(test["actual"], test["predicted"][best], [1])
        window = error_model(test["actual"], test["predicted"][best], [7, 14, 28, 56])
    else:                                              # too little history to measure: assume wide errors
        daily, window = (2.0, 0.10), (2.0, 0.10)

    units = np.maximum(predict(train(h), h) if best == MODEL else baseline(best, h), 0)
    sigma = np.sqrt(daily[0] * units + daily[1] * units ** 2)
    low, high = np.maximum(units - Z80 * sigma, 0), units + Z80 * sigma
    future = [(h.dates[-1] + pd.Timedelta(days=k)).date().isoformat() for k in range(1, HORIZON + 1)]

    with db.transaction(conn):
        for table in ("forecast_metrics", "forecasts", "forecast_runs"):      # keep only the latest run
            conn.execute(f"DELETE FROM {table}")
        run_id = conn.execute(
            "INSERT INTO forecast_runs (created_at, as_of, model, params) VALUES (?,?,?,?)",
            (datetime.now().isoformat(timespec="seconds"), h.dates[-1].date().isoformat(), best,
             json.dumps({"window_error": window, "folds": test["folds"], "measured": bool(scores)}))).lastrowid
        conn.executemany("INSERT INTO forecasts VALUES (?,?,?,?,?,?)", [
            (run_id, pid, future[k], float(units[k, i]), float(low[k, i]), float(high[k, i]))
            for i, pid in enumerate(h.product_ids) for k in range(HORIZON)])
        for m in scores:
            _save_score(conn, run_id, m, None, scores[m])
            for i, pid in enumerate(h.product_ids):
                _save_score(conn, run_id, m, pid,
                            score(test["actual"][:, :, [i]], test["predicted"][m][:, :, [i]]))
    return run_id


def _save_score(conn, run_id, model, product_id, s) -> None:
    conn.execute("INSERT INTO forecast_metrics VALUES (?,?,?,?,?,?)",
                 (run_id, model, product_id, s["wape_daily"], s["wape_4_weeks"], s["bias"]))


def latest(conn) -> dict | None:
    row = conn.execute("SELECT * FROM forecast_runs ORDER BY run_id DESC LIMIT 1").fetchone()
    return {**dict(row), "params": json.loads(row["params"])} if row else None


def cumulative(conn) -> tuple[list[int], np.ndarray]:
    """Saved forecast as running totals: (product ids, [days ahead x products])."""
    f = db.query(conn, "SELECT product_id, forecast_date, units FROM forecasts")
    grid = f.pivot(index="forecast_date", columns="product_id", values="units").sort_index()
    return grid.columns.tolist(), grid.to_numpy().cumsum(axis=0)
