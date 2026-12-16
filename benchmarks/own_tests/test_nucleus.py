"""Hidden acceptance tests for the refactor task (the model never sees this file)."""
import pytest

from hooli_harvest.catalog import HOOLI_CATALOG, Product, lookup_sku
from hooli_harvest.money import Money
from hooli_harvest.orders import HooliOrderService, OrderStatus
from hooli_harvest.pricing import loyalty_tier, nucleus_total
from hooli_harvest.report import revenue_by_customer, to_csv


def test_money() -> None:
    assert Money(120) + Money(5) == Money(125)
    assert Money(100) * 3 == Money(300)
    assert str(Money(499)) == "4.99 TRY"
    with pytest.raises(ValueError):
        Money(1, "TRY") + Money(1, "EUR")


def test_catalog() -> None:
    p = lookup_sku("gelato")
    assert isinstance(p, Product) and p.price == Money(640) and p.frozen
    assert set(HOOLI_CATALOG) == {"milk", "bread", "gelato", "coffee"}
    with pytest.raises(KeyError):
        lookup_sku("nope")


@pytest.mark.parametrize("n,tier", [(0, "none"), (4, "none"), (5, "silver"), (19, "silver"), (20, "gold")])
def test_tiers(n: int, tier: str) -> None:
    assert loyalty_tier(n) == tier


def test_totals() -> None:
    assert nucleus_total({"milk": 2}, "walkin") == Money(739)  # 240 + 499
    assert nucleus_total({"coffee": 5}, "walkin") == Money(4450)  # free delivery from 40
    assert nucleus_total({"coffee": 5}, "piedpiper") == Money(4139)  # 7% off: 4138.5 rounds up
    assert nucleus_total({"coffee": 5}, "walkin", completed_orders=5) == Money(4317)
    assert nucleus_total({"coffee": 5}, "walkin", completed_orders=20) == Money(4183)


def test_lifecycle() -> None:
    s = HooliOrderService()
    a = s.place("walkin", {"gelato": 1})
    assert s.get(a).status is OrderStatus.NEW
    with pytest.raises(ValueError):
        s.deliver(a)
    s.pack(a)
    with pytest.raises(ValueError, match="INC-8820"):
        s.cancel(a)
    s.deliver(a)
    assert s.get(a).status is OrderStatus.DELIVERED
    with pytest.raises(ValueError):
        s.cancel(a)
    b = s.place("walkin", {"milk": 1})
    s.pack(b)
    s.cancel(b)
    assert s.get(b).status is OrderStatus.CANCELLED
    assert s.completed_orders("walkin") == 1


def test_reports() -> None:
    s = HooliOrderService()
    s.place("piedpiper", {"coffee": 5})
    c = s.place("walkin", {"milk": 2})
    s.cancel(c)
    assert revenue_by_customer(s) == {"piedpiper": Money(4139)}
    assert to_csv(s).splitlines() == ["order_id,customer,status,total", "1,piedpiper,new,41.39",
                                      "2,walkin,cancelled,7.39"]
