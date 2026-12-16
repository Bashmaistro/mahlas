def revenue_by_customer(service):
    totals = {}
    for order in service.orders.values():
        if order["status"] != "cancelled":
            totals[order["customer"]] = totals.get(order["customer"], 0) + order["total"]
    return totals
