import io

import numpy as np
import pandas as pd
import pytest

from scm import db, forecasting, importer, reorder


def templates():
    return {n: pd.read_csv(io.StringIO(importer.template(n)), dtype=str) for n in importer.SPEC}


def company(days):
    f = templates()
    dates = pd.date_range("2025-01-01", periods=days).strftime("%Y-%m-%d")
    f["sales"] = pd.DataFrame({"date": dates, "sku": "SKU-001", "units": np.random.default_rng(0).poisson(9, days) + 1}).astype(str)
    del f["purchases"]
    return f


def test_templates_import_and_end_at_the_stock_given(empty):
    importer.load(empty, templates())
    row = empty.execute("SELECT * FROM v_inventory").fetchone()
    assert (row["on_hand"], row["on_order"]) == (240, 0)
    assert db.scalar(empty, "SELECT status FROM purchase_orders") == "received"


@pytest.mark.parametrize("days, model", [(20, "Weekday average"), (150, None), (420, None)])
def test_short_and_long_histories_both_give_recommendations(empty, days, model):
    importer.load(empty, company(days))
    forecasting.run(empty)
    if model:
        assert forecasting.latest(empty)["model"] == model
    r = reorder.recommend(empty)
    assert len(r) == 1 and 7 < r["daily_demand"].iat[0] < 13


def test_every_problem_is_reported_with_its_row(empty):
    f = templates()
    f["products"].loc[0, "unit_price"] = "free"
    f["sales"].loc[0, "date"] = "02/01/2026"
    f["sales"].loc[1] = ["2026-01-03", "SKU-001", "1.5"]
    with pytest.raises(importer.ImportProblem) as e:
        importer.load(empty, f)
    text = str(e.value)
    assert "products row 2: unit_price" in text and "sales row 2: date" in text and "sales row 3: units" in text


def test_unknown_sku_and_missing_supplier_are_caught(empty):
    f = templates()
    f["sales"].loc[0, "sku"] = "NOPE"
    f["products"].loc[1] = ["SKU-002", "x", "y", "1", "0", ""]
    with pytest.raises(importer.ImportProblem, match="NOPE") as e:
        importer.load(empty, f)
    assert "SKU-002" in str(e.value)


def test_failed_import_keeps_existing_data(scratch):
    f = templates()
    f["sales"] = None
    with pytest.raises(importer.ImportProblem):
        importer.load(scratch, f)
    assert db.scalar(scratch, "SELECT COUNT(*) FROM products") == 40
