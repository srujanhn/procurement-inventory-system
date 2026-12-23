import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import ui
from scm import forecasting, procurement

today = procurement.as_of(ui.conn())
_, items = ui.decisions()
lines = ui.query("SELECT * FROM v_po_lines")
urgent = items[items["order_qty"] > 0]
open_lines = lines[lines["qty_outstanding"] > 0]
late = open_lines[open_lines["expected_date"] < today.isoformat()]
recent = lines[lines["completed_date"] > (pd.Timestamp(today) - pd.Timedelta(days=180)).date().isoformat()]

cards = st.container(horizontal=True)
cards.metric("Stock value", ui.money((items["on_hand"] * items["unit_cost"]).sum()), border=True,
         help="Stock on hand at the latest purchase price")
cards.metric("Products to order now", f"{len(urgent)} of {len(items)}", border=True)
cards.metric("Late order lines", len(late), border=True, help="Past the date the supplier promised and still not complete")
cards.metric("On time, last 6 months",
         f"{(recent['completed_date'] <= recent['expected_date']).mean():.0%}" if len(recent) else "No deliveries",
         border=True, help="Share of order lines complete by the promised date")

left, right = st.columns(2)
with left:
    st.subheader("Running out first")
    top = items.head(8)
    st.dataframe(pd.DataFrame({
        "Product": top["product"], "Status": top["status"].map(ui.STATUS),
        "Days left": top["days_left"].round(), "Next due": pd.to_datetime(top["next_delivery"])}),
        hide_index=True, width="stretch",
        column_config={"Next due": st.column_config.DateColumn(format="D MMM", help="Promised date of the next open order")})
    if len(urgent):
        st.page_link("views/reorder.py", label=f"Review {ui.count(len(urgent), 'product')} to order", icon=":material/arrow_forward:")
with right:
    st.subheader("Late deliveries")
    if late.empty:
        st.info("No order is past its promised date.")
    else:
        late = late.assign(days=(pd.Timestamp(today) - pd.to_datetime(late["expected_date"])).dt.days)
        late = late.sort_values("days", ascending=False)
        st.dataframe(late[["po_id", "supplier", "product", "qty_outstanding", "days"]].head(8).rename(columns={
            "po_id": "Order", "supplier": "Supplier", "product": "Product", "qty_outstanding": "Units due", "days": "Days late"}),
            hide_index=True, width="stretch")

left, right = st.columns(2)
with left:
    st.subheader("Stock value, last 12 months")
    dates = pd.date_range(end=today, periods=365)
    cost = items.set_index("product_id")["unit_cost"]
    value = forecasting.closing_stock(ui.conn(), dates, cost.index.tolist()) @ cost.to_numpy()
    value, axis = ui.money_axis(value)
    line = go.Scatter(x=dates, y=value, mode="lines", line=dict(color=ui.colours()["main"], width=2),
                      hovertemplate="%{x|%d %b %Y}<br>%{y}<extra></extra>")
    fig = go.Figure(line)
    fig.update_yaxes(rangemode="tozero", hoverformat=",.1f", **axis)
    ui.chart(fig)
with right:
    st.subheader("Purchases per month")
    spend = lines[lines["status"] != "cancelled"].copy()
    spend["month"] = pd.to_datetime(spend["order_date"]).dt.to_period("M").dt.to_timestamp()
    spend = spend.groupby("month")["line_value"].sum().tail(12)
    value, axis = ui.money_axis(spend)
    fig = go.Figure(go.Bar(x=[f"{m:%b}" for m in spend.index], y=value, customdata=[f"{m:%B %Y}" for m in spend.index], marker_color=ui.colours()["main"], width=0.55,
                           hovertemplate="%{customdata}<br>%{y}<extra></extra>"))
    fig.update_xaxes(type="category")
    fig.update_yaxes(hoverformat=",.1f", **axis)
    ui.chart(fig)
    st.caption("Value of orders placed. The latest month is not complete yet.")
