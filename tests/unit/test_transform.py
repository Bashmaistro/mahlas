from __future__ import annotations

from mahlas.core.casing import fold
from mahlas.core.transform import Transformer


def alias(t: Transformer, term: str) -> str:
    return t.variants[fold(term)][0].alias


def test_subword_replacement_keeps_semantics(t: Transformer) -> None:
    a = alias(t, "globex").capitalize()
    out = t.forward("class GlobexLoanInterestCalculator {}")
    assert out == f"class {a}LoanInterestCalculator {{}}"
    assert t.reverse(out) == "class GlobexLoanInterestCalculator {}"


def test_paths_and_substring_mode(t: Transformer) -> None:
    a = alias(t, "globex")
    text = "src/Globex.Integration/GlobexClient.cs com.globex.loans globex-prod.internal"
    out = t.forward(text)
    assert "globex" not in out.lower()
    assert f"src/{a.capitalize()}.Integration/{a.capitalize()}Client.cs" in out
    assert f"com.{a}.loans {a}-prod.internal" in out
    assert t.reverse(out) == text


def test_invented_identifiers_reverse(t: Transformer) -> None:
    a = alias(t, "globex").capitalize()
    t.forward("GlobexLoanService")
    assert t.reverse(f"{a}LoanServiceTests") == "GlobexLoanServiceTests"
    assert t.reverse(f"{a.upper()}_TIMEOUT") == "GLOBEX_TIMEOUT"


def test_boundary_mode_short_terms(t: Transformer) -> None:
    # 'mesa' (boundary) must not match inside 'mesaj' or 'Message'.
    assert t.forward("mesaj Message") == "mesaj Message"
    out = t.forward("MesaClient mesa_v2")
    assert "mesa" not in out.lower()
    # 'Ali' is a short person name: boundary mode.
    assert t.forward("Alignment") == "Alignment"
    assert "Ali" not in t.forward("Ask Ali Bey")


def test_turkish_surfaces_round_trip(t: Transformer) -> None:
    for text in ["KASIRGA kasırga Kasırga", "IŞIL Işıl ışıl", "KasırgaServisi"]:
        out = t.forward(text)
        assert out.isascii() or "ş" not in out
        assert t.reverse(out) == text


def test_secret_placeholder_round_trip_and_json_safe(t: Transformer) -> None:
    text = 'password = "p@ss\\"w0rd!"'
    out = t.forward(text)
    assert "w0rd" not in out and "MAHLAS_SECRET_" in out
    assert t.reverse(out) == text
    assert "w0rd" not in repr(t.secrets)


def test_pii_fakes_round_trip(t: Transformer) -> None:
    text = "contact ahmet@globex.com.tr from 10.20.30.40, tckn 10000000146"
    out = t.forward(text)
    assert "ahmet" not in out and "10.20.30.40" not in out and "10000000146" not in out
    assert t.reverse(out) == text


def test_known_values_are_replaced_without_context(t: Transformer) -> None:
    t.forward('password = "hunter2xyz"')
    out = t.forward("the value hunter2xyz again")  # no key-name context now
    assert "hunter2xyz" not in out


def test_newlines_and_unmatched_bytes_untouched(t: Transformer) -> None:
    text = "line1 Globex\r\nline2\n\n\tInitech  \n"
    out = t.forward(text)
    assert out.count("\n") == text.count("\n") and out.count("\r") == text.count("\r")
    assert out.startswith("line1 ") and out.endswith("  \n")


def test_leak_guard_ids_never_contain_terms(t: Transformer) -> None:
    hits = t.leaks("hello Globex and kasırga")
    assert len(hits) == 2
    assert all("globex" not in h.lower() and "kas" not in h.lower() for h in hits)
    assert t.leaks(t.forward("hello Globex and kasırga")) == []


def test_unseen_casings(t: Transformer) -> None:
    a = alias(t, "globex")
    t.forward("Globex")
    assert t.reverse(a.upper()) == "GLOBEX"
    assert t.reverse(a) == "globex"
    assert t.forward("GLOBEX") == a.upper()


def test_deterministic_across_instances() -> None:
    from tests.conftest import make_transformer

    text = "Globex Kasırga ahmet@globex.com 10.1.2.3"
    assert make_transformer().forward(text) == make_transformer().forward(text)


def test_stream_reverser_equals_reverse(t: Transformer) -> None:
    text = "Globex calls KasırgaService at 10.20.30.40 with token sk-ant-" + "y" * 30
    fwd = t.forward(text)
    for size in range(1, 8):
        r = t.text_reverser()
        out = "".join(r.feed(fwd[i : i + size]) for i in range(0, len(fwd), size)) + r.flush()
        assert out == text
