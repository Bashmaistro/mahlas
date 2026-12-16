"""Pricing rules agreed with Pied Piper Cafeterias (contract PPC-4471)."""
from hooli_harvest.catalog import lookup_sku

PIEDPIPER_DISCOUNT = 0.07
DELIVERY_FEE = 4.99
FREE_DELIVERY_FROM = 40.0


def nucleus_total(items, customer):
    total = 0.0
    for sku, qty in items.items():
        total += lookup_sku(sku)["price"] * qty
    if customer == "piedpiper":
        total = total * (1 - PIEDPIPER_DISCOUNT)
    if total < FREE_DELIVERY_FROM:
        total += DELIVERY_FEE
    return round(total, 2)
