Refactor the whole Nucleus order system of Hooli Foods. Edit the existing files and add new ones
as needed. Keep the Pied Piper contract rules and the INC-8820 rule.

1. New module `hooli_harvest/money.py`: a frozen dataclass `Money(cents: int, currency: str = "TRY")`
   supporting `+` (ValueError on different currencies), `* int`, equality, and `str()` like
   `4.99 TRY`. All amounts everywhere become Money; no floats.
2. `catalog.py`: a frozen dataclass `Product(sku, price: Money, frozen: bool)`; `HOOLI_CATALOG` maps sku to
   Product; `lookup_sku` raises KeyError for unknown skus.
3. `pricing.py`: `loyalty_tier(completed_orders)` returns "none" below 5, "silver" from 5, "gold" from 20.
   `nucleus_total(items, customer, completed_orders=0) -> Money`: sum the items; apply the Pied Piper
   discount (7%) for customer "piedpiper"; then the tier discount (silver 3%, gold 6%), rounding half
   up to the cent after each discount; then add the 4.99 delivery fee if the result is below 40.00.
4. `orders.py`: `OrderStatus` enum (NEW, PACKED, DELIVERED, CANCELLED); `Order` dataclass with
   id, customer, items, status, total; `HooliOrderService` keeps `place(customer, items) -> int`
   (uses the customer's completed orders for the tier), `get(oid)`, `pack(oid)` (only from NEW),
   `deliver(oid)` (only from PACKED), `cancel(oid)` (not after delivery; not a packed order that holds
   frozen goods, error message mentions INC-8820), `completed_orders(customer)` (delivered orders).
   Invalid transitions raise ValueError.
5. `report.py`: `revenue_by_customer(service)` returns Money per customer, skipping cancelled orders;
   `to_csv(service)` returns a CSV with header `order_id,customer,status,total`, lowercase status,
   totals like `41.39`, ordered by id.
6. Update README.md to describe the new design.
