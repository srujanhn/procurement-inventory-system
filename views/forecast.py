import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import ui
from scm import forecasting

conn = ui.conn()
run = forecasting.latest(conn)
metrics = ui.query("SELECT * FROM forecast_metrics")
overall = metrics[metrics["product_id"].isna()].set_index("model")

left, right = st.columns([3, 1], vertical_alignment="bottom")
with left:
    product_id = ui.product_picker(key="forecast_product")
if right.button("Refresh forecast", width="stretch", help="Retrains on all sales recorded so far"):
    with st.spinner("Training and testing on past data"):
        forecasting.run(conn)
    ui.flash("Forecast refreshed.")
    st.rerun()

f = ui.query("SELECT * FROM forecasts WHERE product_id = ? ORDER BY forecast_date", (product_id,))
f["date"] = pd.to_datetime(f["forecast_date"])
past = ui.query("""SELECT movement_date, -SUM(qty) AS units FROM stock_movements
                   WHERE product_id = ? AND kind = 'sale' GROUP BY 1""", (product_id,))
dates = pd.date_range(end=run["as_of"], periods=112)
sales = past.set_index(pd.to_datetime(past["movement_date"]))["units"].reindex(dates, fill_value=0).astype(float)
empty = forecasting.closing_stock(conn, dates, [product_id])[:, 0] == 0

own = metrics[(metrics["product_id"] == product_id) & (metrics["model"] == run["model"])]
cards = st.container(horizontal=True)
cards.metric("Next 4 weeks", f"{f['units'].head(28).sum():,.0f} units", border=True)
cards.metric("Previous 4 weeks sold", f"{sales.tail(28).sum():,.0f} units", border=True)
cards.metric("Usual 4-week error, this product", f"{own['wape_4_weeks'].iat[0]:.0%}" if len(own) else "Not measured", border=True,
         help="How far 4-week totals were off, on average, when past periods were forecast")

colour = ui.colours()
fig = go.Figure()
fig.add_scatter(x=[*f["date"], *f["date"][::-1]], y=[*f["high"], *f["low"][::-1]], fill="toself", fillcolor=colour["wash"],
                line_width=0, name="80% range", hoverinfo="skip")
fig.add_scatter(x=dates, y=sales, name="Sold", mode="lines", line=dict(color=colour["soft"], width=1.5),
                hovertemplate="%{x|%a %d %b}: %{y:,.0f} sold<extra></extra>")
if empty.any():
    fig.add_scatter(x=dates[empty], y=sales[empty], name="Ran out of stock", mode="markers",
                    marker=dict(color=colour["second"], size=8, symbol="x"), hovertemplate="%{x|%a %d %b}: ran out<extra></extra>")
fig.add_scatter(x=f["date"], y=f["units"], name="Forecast", mode="lines", line=dict(color=colour["main"], width=2),
                customdata=f[["low", "high"]],
                hovertemplate="%{x|%a %d %b}: %{y:,.0f} forecast (%{customdata[0]:,.0f} to %{customdata[1]:,.0f})<extra></extra>")
promos = ui.query("SELECT * FROM promotions WHERE product_id = ? AND end_date >= ? AND start_date <= ?",
                  (product_id, dates[0].date().isoformat(), f["forecast_date"].max()))
for p in promos.itertuples():
    fig.add_vrect(x0=max(pd.Timestamp(p.start_date), dates[0]) - pd.Timedelta(hours=12), layer="below", line_width=0,
                  x1=min(pd.Timestamp(p.end_date), f["date"].max()) + pd.Timedelta(hours=12), fillcolor=colour["promo"],
                  annotation_text=f"{p.discount_pct:.0f}% off", annotation_position="top left", annotation_font_color=colour["soft"])
fig.update_yaxes(rangemode="tozero")
ui.chart(fig, height=380, y_title="Units per day", legend=True)
if empty.any():
    st.caption("Days that ended out of stock are left out of training, because sales on those days understate demand.")

st.subheader("How accurate is it?")
if overall.empty:
    st.info("There is too little history to test the forecast, so reorder points use a cautious error allowance. "
            "Testing starts at about 16 weeks of sales, and the machine learning model at about 13 months.")
else:
    folds = run["params"]["folds"]
    st.write(f"Each method forecast the last {folds * forecasting.HORIZON // 7} weeks of sales in {folds} blocks of "
             f"{forecasting.HORIZON // 7} weeks, using only earlier data. The best one is used for ordering: **{run['model'].lower()}**.")
    t = overall.sort_values("wape_4_weeks", ascending=False)
    left, right = st.columns([3, 2], vertical_alignment="center")
    with left:
        fig = go.Figure(go.Bar(
            x=t["wape_4_weeks"], y=t.index, orientation="h", width=0.5, text=[f"{v:.1%}" for v in t["wape_4_weeks"]],
            textposition="outside", cliponaxis=False, marker_color=[colour["main"] if m == run["model"] else colour["muted"] for m in t.index],
            hovertemplate="%{y}: %{x:.1%}<extra></extra>"))
        fig.update_xaxes(visible=False, range=[0, t["wape_4_weeks"].max() * 1.15])
        ui.chart(fig, height=220, grid=False)
        st.caption("Average error in 4-week totals, as a share of demand. Lower is better.")
    with right:
        st.dataframe(pd.DataFrame({"Method": t.index[::-1], "4-week error": t["wape_4_weeks"][::-1] * 100,
                                   "Daily error": t["wape_daily"][::-1] * 100, "Bias": t["bias"][::-1] * 100}),
                     hide_index=True, width="stretch", column_config={
                         "4-week error": st.column_config.NumberColumn(format="%.1f%%"),
                         "Daily error": st.column_config.NumberColumn(format="%.1f%%"),
                         "Bias": st.column_config.NumberColumn(format="%+.1f%%", help="Above zero means it forecasts too high")})
