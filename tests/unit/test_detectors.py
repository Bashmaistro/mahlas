from __future__ import annotations

import pytest

from mahlas.core.detectors.pii import (
    detect_pii,
    iban_valid,
    luhn_valid,
    make_fake,
    tckn_valid,
)
from mahlas.core.detectors.secrets import detect_secrets

KEY = b"k" * 32

# Synthetic values only. Token-shaped strings are assembled at runtime so the
# repository never contains anything a secret scanner would flag.
AWS = "AKIA" + "Q" * 16
GH = "ghp_" + "a1B2" * 9
ANT = "sk-ant-" + "x" * 30


def found(text: str) -> list[str]:
    return [text[d.start : d.end] for d in detect_secrets(text)]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        (f"key = {AWS}", AWS),
        (f"token: {GH}", GH),
        (f"export ANTHROPIC_API_KEY={ANT}", ANT),
        ('password = "hunter2xyz"', "hunter2xyz"),
        ("DB_PASSWORD=S3cr3t!pass", "S3cr3t!pass"),
        ('"clientSecret": "abc-123-def"', "abc-123-def"),
        ("Server=db;User Id=sa;Password=P@ssw0rd99;", "P@ssw0rd99"),
        ("postgres://app:pa55word@db.internal:5432/x", "pa55word"),
    ],
)
def test_secret_detected(text: str, value: str) -> None:
    assert value in found(text)


@pytest.mark.parametrize(
    "text",
    [
        "password = password",
        "token: str = None",
        "const apiKey = process.env.API_KEY",
        'password = "${DB_PASSWORD}"',
        "secret = MAHLAS_SECRET_ABC123",
        "def get_token(self):",
    ],
)
def test_secret_not_detected(text: str) -> None:
    assert found(text) == []


def test_pem_body_lines_are_separate_secrets() -> None:
    body = ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "BKcwggSjAgEAAoIBAQC7"]
    pem = "-----BEGIN PRIVATE KEY-----\n" + "\n".join(body) + "\n-----END PRIVATE KEY-----\n"
    assert found(pem) == body


def test_detection_repr_hides_value() -> None:
    (d,) = detect_secrets('password = "hunter2xyz"')
    assert "hunter2" not in repr(d)


@pytest.mark.parametrize(
    "value", ["+90 212 555 01 88", "0212 555 01 88", "+44 20 7946 0958", "+1 415 555 0132"]
)
def test_landline_and_international_phones_with_spaces(value: str) -> None:
    """Found in a real run: a '+90 212 555 01 88' support number went out unchanged."""
    assert kinds(f"call {value} now")[value] == "phone"


@pytest.mark.parametrize(
    "text", ["2026-12-16 10:20:30", "v1 2 3 4", "version 12.34.56", "port 8787 and 8788", "+ 5 3"]
)
def test_numbers_that_are_not_phones(text: str) -> None:
    assert not any(d.kind == "phone" for d in detect_pii(text))


def kinds(text: str) -> dict[str, str]:
    return {text[d.start : d.end]: d.kind for d in detect_pii(text)}


def test_pii_detected() -> None:
    text = (
        "mail ahmet.yilmaz@globex.com.tr ip 10.20.30.40 v6 fe80::1:2:3 "
        "tel +90 532 123 45 67 iban TR33 0006 1005 1978 6457 8413 26 "
        "tckn 10000000146 card 4111 1111 1111 1111"
    )
    k = kinds(text)
    assert k["ahmet.yilmaz@globex.com.tr"] == "email"
    assert k["10.20.30.40"] == "ipv4"
    assert k["fe80::1:2:3"] == "ipv6"
    assert k["+90 532 123 45 67"] == "phone"
    assert k["TR33 0006 1005 1978 6457 8413 26"] == "iban"
    assert k["10000000146"] == "tckn"
    assert k["4111 1111 1111 1111"] == "card"


@pytest.mark.parametrize(
    "text",
    [
        "127.0.0.1",
        "0.0.0.0",
        "version 1.2.3.4.5",
        "std::vector<int>",
        "user@example.com",
        "ts 1702551234567",
        "10000000147",  # bad TCKN checksum
        "TR33 0006 1005 1978 6457 8413 27",  # bad IBAN checksum
    ],
)
def test_pii_not_detected(text: str) -> None:
    assert kinds(text) == {}


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("email", "ahmet@globex.com"),
        ("ipv4", "10.20.30.40"),
        ("ipv6", "fe80::1:2:3"),
        ("phone", "+90 532 123 45 67"),
        ("phone", "0532-123-45-67"),
        ("phone", "+90 212 555 01 88"),
        ("phone", "0212 555 01 88"),
        ("phone", "+44 20 7946 0958"),
        ("iban", "TR33 0006 1005 1978 6457 8413 26"),
        ("tckn", "10000000146"),
        ("card", "4111-1111-1111-1111"),
    ],
)
def test_fakes_are_valid_and_format_preserving(kind: str, value: str) -> None:
    fake = make_fake(KEY, kind, value, 0)
    assert fake != value
    assert fake == make_fake(KEY, kind, value, 0)
    assert kinds(fake).get(fake) == kind or kind in {"ipv4", "ipv6", "email"}
    if kind in {"phone", "iban", "card"}:
        assert [c.isalnum() for c in fake] == [c.isalnum() for c in value]
    if kind == "iban":
        assert iban_valid(fake)
    if kind == "tckn":
        assert tckn_valid(fake)
    if kind == "card":
        assert luhn_valid(fake.replace("-", ""))
