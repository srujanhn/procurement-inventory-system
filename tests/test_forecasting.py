import numpy as np
import pandas as pd
import pytest

from scm import db, forecasting as fc


def toy(days=300, n=2):
    dates = pd.date_range("2025-01-01", periods=days)
    demand = np.tile((10 + 5 * (dates.day_of_week == 0))[:, None], (1, n)).astype(float)
    return fc.History(dates, list(range(n)), demand, np.zeros((days + fc.HORIZON, n)), np.zeros(n), np.full(n, 100.0))


def test_features_never_look_at_the_future():
    h = toy()
    X, level = fc.features(h, 200)
    h.demand[201:] = 9999
    X2, level2 = fc.features(h, 200)
    np.testing.assert_array_equal(X, X2)
    np.testing.assert_array_equal(level, level2)


def test_stock_out_days_are_blank_not_zero(demo):
    h = fc.load_history(demo)
    assert (fc.closing_stock(demo, h.dates, h.product_ids)[np.isnan(h.demand)] == 0).all()
    assert 0 < np.isnan(h.demand).mean() < 0.15


def test_weekday_average_learns_the_weekly_pattern():
    h = toy()
    forecast = fc.baseline("Weekday average", h)
    future = pd.date_range(h.dates[-1] + pd.Timedelta(days=1), periods=fc.HORIZON)
    np.testing.assert_allclose(forecast[:, 0], 10 + 5 * (future.day_of_week == 0))


def test_error_model_recovers_known_noise():
    rng = np.random.default_rng(0)
    f = np.full((40, fc.HORIZON, 30), 1.0) * rng.uniform(5, 200, 30)
    a, b = fc.error_model(rng.normal(f, np.sqrt(2 * f)), f, [1])
    assert a == pytest.approx(2, rel=0.15) and b < 0.002


def test_model_beats_every_baseline_and_is_the_one_used(demo):
    m = db.query(demo, "SELECT * FROM forecast_metrics WHERE product_id IS NULL").set_index("model")["wape_4_weeks"]
    assert m[fc.MODEL] < m[fc.BASELINES].min()
    assert fc.latest(demo)["model"] == fc.MODEL


def test_saved_forecast_is_complete_and_sane(demo):
    f = db.query(demo, "SELECT * FROM forecasts")
    assert len(f) == 40 * fc.HORIZON
    assert ((f["low"] >= 0) & (f["low"] <= f["units"]) & (f["units"] <= f["high"])).all()


def test_80_percent_range_covers_about_80_percent(demo):
    h = fc.load_history(demo)
    test = fc.backtest(h, folds=2)
    actual, p = test["actual"], test["predicted"][fc.MODEL]
    a, b = fc.error_model(actual, p, [1])
    inside = np.abs(actual - p) <= fc.Z80 * np.sqrt(a * p + b * p ** 2)
    assert 0.74 < inside[~np.isnan(actual)].mean() < 0.88


def test_forecast_reacts_to_a_planned_promotion(demo):
    h = fc.load_history(demo)
    model = fc.train(h.upto(500))
    h.discount[len(h.dates):] = 0
    plain = fc.predict(model, h)
    h.discount[len(h.dates):] = 20
    assert fc.predict(model, h).sum() > plain.sum() * 1.2
