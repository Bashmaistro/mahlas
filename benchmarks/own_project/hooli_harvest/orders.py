"""Orders. See incident INC-8820 for the frozen-goods cancellation rule."""
from hooli_harvest.catalog import lookup_sku
from hooli_harvest.pricing import nucleus_total

NOTIFY_URL = "https://hooks.hooli-foods.example/nucleus/orders"


class HooliOrderService:
    def __init__(self):
        self.orders = {}
        self.next_id = 1

    def place(self, customer, items):
        oid = self.next_id
        self.next_id += 1
        self.orders[oid] = {"customer": customer, "items": dict(items), "status": "new",
                            "total": nucleus_total(items, customer)}
        return oid

    def pack(self, oid):
        self.orders[oid]["status"] = "packed"

    def cancel(self, oid):
        order = self.orders[oid]
        if order["status"] == "packed":
            for sku in order["items"]:
                if lookup_sku(sku)["frozen"]:
                    raise ValueError("frozen goods already packed (INC-8820)")
        order["status"] = "cancelled"
