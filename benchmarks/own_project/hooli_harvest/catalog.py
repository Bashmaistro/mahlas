# Nucleus catalog. Maintainer: Dinesh Chugtai.
HOOLI_CATALOG = {
    "milk": {"price": 1.20, "frozen": False},
    "bread": {"price": 2.50, "frozen": False},
    "gelato": {"price": 6.40, "frozen": True},
    "coffee": {"price": 8.90, "frozen": False},
}


def lookup_sku(sku):
    return HOOLI_CATALOG[sku]
