import math
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from scm import db, procurement as pr, reorder
from conftest import END


def option(**changes):
    base = dict(product_id=1, supplier_id=1, lead_mean=7.0, lead_sd=0.0, reject_rate=0.0, unit_cost=100.0,
                moq=1, pack_size=1, order_cost=500.0, holding_rate=0.2)
    return {**base, **changes}


def evaluate(*rows, daily=10.0, error=(0.0, 0.0), service=0.95):
    cum = (np.full((56, 1), daily)).cumsum(axis=0)
    n = len(rows)
    return reorder.evaluate_options(pd.DataFrame(rows), cum, np.zeros(n, int), error, np.full(n, service))


def test_formulas_by_hand():
    r = evaluate(option(lead_sd=2.0), error=(4.0, 0.0)).iloc[0]
    demand = 10 * (7 + reorder.REVIEW_DAYS)
    safety = math.ceil(1.6448536 * math.sqrt(4 * demand + (10 * 2) ** 2))
    assert r["safety_stock"] == safety
    assert r["reorder_point"] == demand + safety
    assert r["order_size"] == math.ceil(math.sqrt(2 * 3650 * 500 / 20))


def test_order_size_respects_minimum_and_pack():
    assert reorder.round_up(23, 1, 10) == 30
    assert reorder.round_up(3, 25, 10) == 30
    assert evaluate(option(moq=5000, pack_size=12)).iloc[0]["order_size"] == 5004


def test_unreliable_supplier_needs_more_safety_stock():
    r = evaluate(option(), option(supplier_id=2, lead_sd=5.0), error=(2.0, 0.0))
    assert r["safety_stock"].iat[1] > r["safety_stock"].iat[0]


def test_slightly_cheaper_but_erratic_supplier_costs_more_overall():
    r = evaluate(option(), option(supplier_id=2, unit_cost=99.8, lead_mean=25, lead_sd=10, reject_rate=0.02))
    assert r["yearly_cost"].idxmin() == 0


def test_days_until_empty():
    cum = np.full(56, 10.0).cumsum()
    assert reorder.days_until_empty(cum, 0) == 0
    assert reorder.days_until_empty(cum, 25) == pytest.approx(2.5)
    assert reorder.days_until_empty(cum, 10) == pytest.approx(1)
    assert reorder.days_until_empty(cum, 1120) == pytest.approx(112)


def test_recommendations_follow_the_reorder_point(demo):
    r = reorder.recommend(demo)
    assert len(r) == 40
    assert ((r["order_qty"] > 0) == (r["position"] <= r["reorder_point"])).all()
    ordered = r[r["order_qty"] > 0]
    assert (ordered["order_qty"] % ordered["pack_size"] == 0).all()
    assert (ordered["order_qty"] >= ordered["moq"]).all()
    assert (ordered["position"] + ordered["order_qty"] >= ordered["reorder_point"]).all()


def test_ordering_the_recommendations_clears_them(scratch):
    r = reorder.recommend(scratch)
    picked = r[r["order_qty"] > 0]
    created = pr.create_from_recommendations(scratch, picked, END)
    assert len(created) == picked["supplier_id"].nunique()
    assert (reorder.recommend(scratch)["order_qty"] == 0).all()
    assert db.scalar(scratch, "SELECT MIN(expected_date) FROM purchase_orders WHERE source = 'recommendation'") \
        > (END + timedelta(days=1)).isoformat()


def test_lead_time_estimates_track_real_deliveries(demo):
    lt = reorder.lead_times(demo).groupby("supplier_id").agg(mean=("lead_mean", "mean"), quoted=("quoted_lead_days", "mean"))
    ratio = lt["mean"] / lt["quoted"]
    assert ratio[7] > 1.15 > 1.1 > ratio[1]       # Eastgate runs late, Kaveri keeps its promises


def test_policy_beats_the_fixed_rule_on_the_demo(demo):
    s = reorder.simulate(demo, runs=5).set_index("Policy")
    assert s.loc["Forecast-based", "Demand met"] > s.loc["Fixed rule", "Demand met"]
    assert s.loc["Forecast-based", "Total cost"] < s.loc["Fixed rule", "Total cost"]


def test_enough_on_order_but_not_in_time_is_flagged(demo):
    r = reorder.recommend(demo)
    due = (pd.to_datetime(r["next_delivery"]) - pd.Timestamp(END)).dt.days
    gap = (r["on_hand"] > 0) & (r["order_qty"] == 0) & (due >= 0) & (r["days_left"] < due)
    assert (r.loc[gap, "status"] == "Chase delivery").all()
    assert not (r.loc[r["on_order"] == 0, "status"] == "Chase delivery").any()
