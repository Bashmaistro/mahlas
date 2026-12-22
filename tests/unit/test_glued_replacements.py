"""A pseudonym glued to a placeholder or a PII fake must still reverse (I2), in streams too (I7).

Found by a 2,000-example run: in ``token: sk-ant-qqq…q-çce`` the secret rule takes the
trailing ``-``, so the word after it ends up glued to the placeholder
(``MAHLAS_SECRET_1ED5BFvumetu``). ``F→v`` is no sub-word boundary, so the boundary-mode
pseudonym was not recognized on the way back.
"""

from __future__ import annotations

import pytest

from mahlas.core.transform import Transformer
from tests.conftest import make_transformer
from tests.property.test_strict import make_strict


def stream(t: Transformer, y: str, size: int) -> str:
    r = t.text_reverser()
    return "".join(r.feed(y[i : i + size]) for i in range(0, len(y), size)) + r.flush()


def test_word_glued_after_a_placeholder() -> None:
    t = make_strict()
    x = "token: sk-ant-qqqqqqqqqqqqqqqqqqqqqqqqqqqq-çce"
    y = t.forward(x)
    assert "çce" not in y and "qqqq" not in y
    assert t.reverse(y) == x
    for size in range(1, 12):
        assert stream(t, y, size) == x, size


def test_upper_name_glued_before_a_placeholder() -> None:
    t = make_transformer()
    t.forward('password = "9Zq!fakePw77"')  # the value is now a known secret
    x = "ALI9Zq!fakePw77 done"  # 'I'→'9' is a boundary here; after replacement 'O'→'M' is not
    y = t.forward(x)
    assert "ALI" not in y and "9Zq!fakePw77" not in y
    assert t.reverse(y) == x
    for size in range(1, 12):
        assert stream(t, y, size) == x, size


@pytest.mark.parametrize("glue", ["", " ", "-"])
def test_word_glued_after_a_fake(glue: str) -> None:
    t = make_strict()
    x = f"mail ahmet@globex.com.tr{glue}çce today"
    y = t.forward(x)
    assert "ahmet" not in y
    assert t.reverse(y) == x
    for size in range(1, 12):
        assert stream(t, y, size) == x, size
