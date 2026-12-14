from __future__ import annotations

import pytest

from mahlas.core.transform import Transformer

KEY = bytes(range(32))

# Canary terms: fictional, used across tests.
CANARIES = [
    ("Globex", "org"),
    ("Kasırga", "codename"),
    ("Initech", "product"),
    ("Işıl", "person"),
    ("Ali", "person"),
    ("mesa", "codename"),
]


def make_transformer() -> Transformer:
    t = Transformer(KEY)
    for term, cat in CANARIES:
        t.add_term(term, cat)
    t.add_safe("Contoso")
    return t


@pytest.fixture
def t() -> Transformer:
    return make_transformer()
