from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import ui
from scm import forecasting, procurement

conn = ui.conn()
today = procurement.as_of(conn)
_, items = ui.decisions()

a, b, c = st.columns(3)
search = a.text_input("Search", placeholder="Name or SKU")
categories = b.multiselect("Category", sorted(items["category"].unique()), placeholder="All categories")
statuses = c.multiselect("Status", list(ui.STATUS), format_func=ui.STATUS.get, placeholder="Any status")
shown = items
if search:
    shown = shown[(shown["product"] + " " + shown["sku"]).str.contains(search.strip(), case=False, regex=False)]
if categories:
    shown = shown[shown["category"].isin(categories)]
if statuses:
    shown = shown[shown["status"].isin(statuses)]

if shown.empty:
    st.info("No products match these filters.")
else:
    st.dataframe(pd.DataFrame({
        "SKU": shown["sku"], "Product": shown["product"], "Category": shown["category"], "Class": shown["abc"],
        "Status": shown["status"].map(ui.STATUS), "In stock": shown["on_hand"], "On order": shown["on_order"],
        "Reorder point": shown["reorder_point"], "Per day": shown["daily_demand"], "Days left": shown["days_left"].round(),
        "Stock value": shown["on_hand"] * shown["unit_cost"]}), hide_index=True, width="stretch", height=420, column_config={
            "Class": st.column_config.TextColumn(help="A products bring in the first 80% of revenue, B the next 15%, C the rest"),
            "Per day": st.column_config.NumberColumn(format="%.1f", help="Forecast sales per day, averaged over the next 8 weeks"),
            "Days left": st.column_config.NumberColumn(help="How long stock on hand lasts at the forecast rate"),
            "Stock value": ui.money_column("Stock value")})

st.subheader("Stock history")
product_id = ui.product_picker(key="inventory_product")
item = items[items["product_id"] == product_id].iloc[0]
dates = pd.date_range(end=today, periods=180)
colour = ui.colours()
fig = go.Figure(go.Scatter(x=dates, y=forecasting.closing_stock(conn, dates, [product_id])[:, 0], mode="lines",
                           line=dict(color=colour["main"], width=2, shape="hv"),
                           hovertemplate="%{x|%d %b %Y}<br>%{y:,.0f} units<extra></extra>"))
fig.update_yaxes(rangemode="tozero")
ui.chart(fig, y_title="Units in stock")

with st.expander("Record a sale or a stock correction"), st.form("movement", clear_on_submit=True, border=False):
    a, b, c = st.columns(3)
    kind = a.radio("What happened", ["sale", "adjustment"], format_func={"sale": "Sale", "adjustment": "Stock correction"}.get)
    qty = b.number_input("Quantity", value=0, step=1, help="For a correction, use a minus sign to take stock away")
    on = c.date_input("Date", value=today, max_value=max(today, date.today()), format="DD/MM/YYYY")
    note = st.text_input("Note", placeholder="Optional, for example: stock count")
    if st.form_submit_button(f"Save for {item['product']}", type="primary"):
        try:
            procurement.record_movement(conn, product_id, kind, qty, on, note)
            ui.flash(f"Saved for {item['product']}.")
            st.rerun()
        except ValueError as error:
            st.error(str(error))
