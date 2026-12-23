from datetime import date, timedelta

import pandas as pd
import streamlit as st

import ui
from scm import procurement

conn = ui.conn()
today = procurement.as_of(conn)
latest_day = max(today, date.today())
lines = ui.query("SELECT * FROM v_po_lines ORDER BY po_id DESC, line_id")
waiting = lines[lines["qty_outstanding"] > 0]

track, receive, new = st.tabs(["Track orders", "Receive a delivery", "New order"])

with track:
    a, b = st.columns(2)
    statuses = a.multiselect("Status", list(ui.ORDER_STATUS), default=["open", "partial"], format_func=ui.ORDER_STATUS.get)
    suppliers = b.multiselect("Supplier", sorted(lines["supplier"].unique()), placeholder="All suppliers")
    orders = lines.groupby("po_id", sort=False).agg(
        supplier=("supplier", "first"), order_date=("order_date", "first"), expected_date=("expected_date", "first"),
        status=("status", "first"), products=("product_id", "count"), units=("qty_ordered", "sum"),
        due=("qty_outstanding", "sum"), value=("line_value", "sum")).reset_index()
    orders = orders[orders["status"].isin(statuses or list(ui.ORDER_STATUS))
                    & (orders["supplier"].isin(suppliers) if suppliers else True)]
    is_late = (orders["due"] > 0) & (orders["expected_date"] < today.isoformat())
    if orders.empty:
        st.info("No orders match these filters.")
    else:
        st.dataframe(pd.DataFrame({
            "Order": orders["po_id"], "Supplier": orders["supplier"],
            "Status": orders["status"].map(ui.ORDER_STATUS).where(~is_late, "⚠️ Late"),
            "Ordered": pd.to_datetime(orders["order_date"]), "Expected": pd.to_datetime(orders["expected_date"]),
            "Products": orders["products"], "Units": orders["units"], "Units due": orders["due"], "Value": orders["value"]}),
            hide_index=True, width="stretch", column_config={
                "Ordered": st.column_config.DateColumn(format="D MMM YYYY"),
                "Expected": st.column_config.DateColumn(format="D MMM YYYY"), "Value": ui.money_column("Value")})
        chosen = st.selectbox("Look inside an order", orders["po_id"], format_func=lambda p: f"Order {p}")
        detail = lines[lines["po_id"] == chosen]
        st.dataframe(detail[["sku", "product", "qty_ordered", "qty_accepted", "qty_rejected", "qty_outstanding", "unit_cost",
                             "line_value"]].rename(columns={
                                 "sku": "SKU", "product": "Product", "qty_ordered": "Ordered", "qty_accepted": "Accepted",
                                 "qty_rejected": "Rejected", "qty_outstanding": "Due"}),
                     hide_index=True, width="stretch", column_config={
                         "unit_cost": ui.money_column("Unit cost", 2), "line_value": ui.money_column("Value")})
        if detail["status"].iat[0] == "open":
            with st.popover("Cancel this order"):
                st.write(f"Order {chosen} will be closed and its goods no longer counted as on the way. This cannot be undone.")
                if st.button("Cancel order", type="primary"):
                    procurement.cancel_po(conn, chosen)
                    ui.flash(f"Order {chosen} is cancelled.")
                    st.rerun()

with receive:
    if waiting.empty:
        st.info("No goods are on the way.")
    else:
        names = waiting.groupby("po_id").agg(s=("supplier", "first"), e=("expected_date", "first")).sort_values("e")
        chosen = st.selectbox("Order", names.index, format_func=lambda p: f"Order {p}, {names.at[p, 's']}, expected {ui.day(names.at[p, 'e'])}")
        rows = waiting[waiting["po_id"] == chosen]
        ordered_on = date.fromisoformat(rows["order_date"].iat[0])
        received = st.date_input("Received on", value=max(today, ordered_on), min_value=ordered_on,
                                 max_value=max(latest_day, ordered_on), format="DD/MM/YYYY", key=f"received-{chosen}")
        table = pd.DataFrame({"Product": rows["product"], "Due": rows["qty_outstanding"], "Accepted": rows["qty_outstanding"],
                              "Rejected": 0}).reset_index(drop=True)
        edited = st.data_editor(table, hide_index=True, width="stretch", disabled=["Product", "Due"], key=f"receive-{chosen}-{ui.stamp()}",
                                column_config={
                                    "Accepted": st.column_config.NumberColumn(min_value=0, step=1, required=True, help="Goes into stock"),
                                    "Rejected": st.column_config.NumberColumn(min_value=0, step=1, required=True, help="Damaged or wrong, not added to stock")})
        if st.button("Save delivery", type="primary"):
            try:
                procurement.receive(conn, received, list(zip(rows["line_id"], edited["Accepted"], edited["Rejected"])))
                ui.flash(f"Delivery saved for order {chosen}. {int(edited['Accepted'].sum()):,} units added to stock.")
                st.rerun()
            except ValueError as error:
                st.error(str(error))

with new:
    suppliers = ui.query("SELECT supplier_id, name FROM suppliers ORDER BY name")
    names = dict(zip(suppliers["supplier_id"], suppliers["name"]))
    a, b, c = st.columns(3)
    supplier = a.selectbox("Supplier", list(names), format_func=names.get)
    order_date = b.date_input("Order date", value=today, max_value=latest_day, format="DD/MM/YYYY")
    terms = ui.query("""SELECT sp.*, p.sku, p.name AS product, v.on_hand, v.on_order FROM supplier_products sp
                        JOIN products p USING (product_id) JOIN v_inventory v USING (product_id)
                        WHERE supplier_id = ? ORDER BY p.sku""", (supplier,))
    if terms.empty:
        st.info("This supplier has no products listed.")
    else:
        expected = c.date_input("Expected delivery", value=order_date + timedelta(days=int(terms["quoted_lead_days"].max())),
                                min_value=order_date, format="DD/MM/YYYY", key=f"expected-{supplier}-{order_date}")
        table = pd.DataFrame({"SKU": terms["sku"], "Product": terms["product"], "In stock": terms["on_hand"], "On order": terms["on_order"],
                              "Minimum": terms["moq"], "Pack": terms["pack_size"], "Quantity": 0, "Unit cost": terms["unit_cost"]})
        edited = st.data_editor(table, hide_index=True, width="stretch", key=f"new-{supplier}-{ui.stamp()}",
                                disabled=["SKU", "Product", "In stock", "On order", "Minimum", "Pack"], column_config={
                                    "Quantity": st.column_config.NumberColumn(min_value=0, step=1, required=True),
                                    "Unit cost": ui.money_column("Unit cost", 2, min_value=0.01, required=True)})
        chosen = edited["Quantity"] > 0
        st.write(f"**Order value: {ui.money((edited['Quantity'] * edited['Unit cost']).sum())}**")
        if st.button("Create order", type="primary", disabled=not chosen.any()):
            try:
                po = procurement.create_po(conn, supplier, order_date, expected, list(zip(
                    terms.loc[chosen, "product_id"], edited.loc[chosen, "Quantity"], edited.loc[chosen, "Unit cost"])))
                ui.flash(f"Created order {po} with {names[supplier]}.")
                st.rerun()
            except ValueError as error:
                st.error(str(error))
