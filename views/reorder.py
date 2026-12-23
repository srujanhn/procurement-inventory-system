import pandas as pd
import streamlit as st

import ui
from scm import procurement, reorder

today = procurement.as_of(ui.conn())
options, items = ui.decisions()
due = items[items["order_qty"] > 0].reset_index(drop=True)

if due.empty:
    st.info("Every product is above its reorder point, so nothing needs ordering this week.")
else:
    st.write("These products have dropped to their reorder point. Change quantities or untick rows, then create the orders.")
    table = pd.DataFrame({
        "Order": True, "Product": due["product"], "Quantity": due["order_qty"], "Buy from": due["supplier"],
        "Unit cost": due["order_unit_cost"], "Arrives in": due["lead_mean"].round(), "Days left": due["days_left"].round(),
        "In stock": due["on_hand"], "On order": due["on_order"], "Reorder at": due["reorder_point"].astype(int)})
    edited = st.data_editor(
        table, hide_index=True, width="stretch", key=f"reorder-{ui.stamp()}",
        disabled=[c for c in table if c not in ("Order", "Quantity")],
        column_config={
            "Order": st.column_config.CheckboxColumn(width="small"),
            "Days left": st.column_config.NumberColumn(help="How long stock on hand lasts at the forecast rate"),
            "Arrives in": st.column_config.NumberColumn(help="Days, from this supplier's real deliveries, not its quote"),
            "Quantity": st.column_config.NumberColumn(min_value=1, step=1, required=True),
            "Unit cost": ui.money_column("Unit cost", 2)})
    picked = due.assign(order_qty=edited["Quantity"])[edited["Order"]]
    total = (picked["order_qty"] * picked["order_unit_cost"]).sum()
    left, right = st.columns([3, 1], vertical_alignment="center")
    left.write(f"**{ui.count(len(picked), 'product')} from {ui.count(picked['supplier_id'].nunique(), 'supplier')}, {ui.money(total)} in total**")
    if right.button("Create purchase orders", type="primary", disabled=picked.empty, width="stretch"):
        try:
            created = procurement.create_from_recommendations(ui.conn(), picked, today)
            ui.flash(f"Created {ui.count(len(created), 'purchase order')}, dated {ui.day(today)}. You can see them under Purchase orders.")
            st.rerun()
        except ValueError as error:
            st.error(str(error))

    broken = picked[(picked["order_qty"] < picked["moq"]) | (picked["order_qty"] % picked["pack_size"] != 0)]
    for r in broken.itertuples():
        st.warning(f"{r.product}: {r.supplier} sells packs of {r.pack_size} with a minimum of {r.moq}.")

st.subheader("Why this supplier and quantity")
product_id = ui.product_picker(key="reorder_product", first=int((due if len(due) else items)["product_id"].iat[0]))
item = items[items["product_id"] == product_id].iloc[0]
choices = options[options["product_id"] == product_id].sort_values("yearly_cost")
best = choices.iloc[0]

cards = st.container(horizontal=True)
cards.metric("In stock + on order", f"{item['position']:,}", border=True)
cards.metric("Reorder point", f"{item['reorder_point']:,.0f}", border=True)
cards.metric("of which safety stock", f"{item['safety_stock']:,.0f}", border=True)
cards.metric("Usual order size", f"{item['order_size']:,}", border=True)
st.write(
    f"An order placed now has to last about {best['lead_mean'] + reorder.REVIEW_DAYS:.0f} days: "
    f"{best['lead_mean']:.0f} for delivery and {reorder.REVIEW_DAYS} until the next weekly review. "
    f"Forecast demand over that time is {best['lead_demand']:,.0f} units. Safety stock covers forecast error and late "
    f"deliveries, aiming for a {best['service_level']:.0%} chance of not running out (class {best['abc']} product).")

lowest = choices.loc[choices["unit_cost"].idxmin()]
if lowest["supplier_id"] != best["supplier_id"]:
    st.info(f"{lowest['supplier']} quotes the lowest price, but {best['supplier']} costs less over a year once rejects, "
            "ordering and the extra safety stock for slow or uneven deliveries are counted.")
fastest = choices.loc[choices["lead_mean"].idxmin()]
due_in = (pd.Timestamp(item["next_delivery"]) - pd.Timestamp(today)).days if pd.notna(item["next_delivery"]) else None
covered = due_in is not None and 0 <= due_in <= item["days_left"]        # an open order should arrive in time
if item["order_qty"] and not covered and item["days_left"] < best["lead_mean"] and fastest["lead_mean"] < best["lead_mean"] - 1:
    st.warning(f"Stock on hand runs out in about {ui.count(round(item['days_left']), 'day')}, before {best['supplier']} would deliver. "
               f"{fastest['supplier']} usually takes {fastest['lead_mean']:.0f} days, at "
               f"{ui.currency()}{fastest['unit_cost']:,.2f} a unit instead of {ui.currency()}{best['unit_cost']:,.2f}. "
               "Consider a smaller rush order from them.")
st.dataframe(pd.DataFrame({
    "Supplier": choices["supplier"], "Unit cost": choices["unit_cost"], "Quoted days": choices["quoted_lead_days"],
    "Real days": choices["lead_mean"], "Varies by": choices["lead_sd"], "Rejected": choices["reject_rate"] * 100,
    "Safety stock": choices["safety_stock"], "Goods": choices["purchase_cost"], "Ordering": choices["ordering_cost"],
    "Holding": choices["holding_cost"], "Total per year": choices["yearly_cost"]}),
    hide_index=True, width="stretch", column_config={
        "Unit cost": ui.money_column("Unit cost", 2),
        "Real days": st.column_config.NumberColumn(format="%.1f"),
        "Varies by": st.column_config.NumberColumn("± days", format="%.1f"),
        "Rejected": st.column_config.NumberColumn(format="%.1f%%"),
        "Goods": ui.money_column("Goods", help="A year of forecast demand, including units that will be rejected"),
        "Ordering": ui.money_column("Ordering"), "Holding": ui.money_column("Holding"),
        "Total per year": ui.money_column("Per year")})

st.subheader("Would these rules have worked?")
st.write(f"This replays recent months twice from the same starting stock: once with these recommendations and once with a "
         f"common manual rule (lowest quote, order {reorder.FIXED_RULE['cover_days']} days' worth when stock falls below the "
         f"quoted lead time plus {reorder.FIXED_RULE['buffer_days']} days). The recommendations only use what was known at the time.")
if st.toggle("Run the replay"):
    result, about = ui.policy_test()
    if result is None:
        st.info("The replay needs about 14 months of sales history and a supplier for every product.")
    else:
        t = result.set_index("Policy")
        ours, rule = t.loc["Forecast-based"], t.loc["Fixed rule"]
        rows = [("Demand met", "{:.1%}"), ("Stock-out days", "{:.1%}"), ("Average stock value", None), ("Order lines", "{:,.0f}"),
                ("Lost margin", None), ("Holding cost", None), ("Ordering cost", None), ("Rejects and price above lowest quote", None),
                ("Total cost", None)]
        show = lambda v, f: f.format(v) if f else ui.money(v)                               # noqa: E731
        st.dataframe(pd.DataFrame([{"": n, "Recommendations": show(ours[n], f), "Manual rule": show(rule[n], f)}
                                   for n, f in rows]), hide_index=True, width="stretch")
        st.caption(f"{ui.day(about['start'])} to {ui.day(about['end'])}, average of {about['runs']} runs with delivery times drawn "
                   "from each supplier's record. Total cost adds lost margin, holding, ordering, rejected goods and any price above the lowest quote.")
