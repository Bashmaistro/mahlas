"""Structured PII detection and format-preserving fakes (ARCHITECTURE §4.7)."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re
from collections.abc import Iterator

from mahlas.core.detectors.secrets import Detection

_EMAIL = re.compile(
    r"(?<![\w.%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b"
)
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){3,7}[0-9A-Fa-f]{0,4}(?![\w:])")
_PHONE_TR = re.compile(r"(?<![\w+])(?:\+90[ -]?|0)?5\d{2}[ -]?\d{3}[ -]?\d{2}[ -]?\d{2}(?!\w)")
_PHONE_E164 = re.compile(r"(?<![\w+])\+[1-9]\d{7,14}(?!\w)")
# International with separators: +90 212 555 01 88, +44 20 7946 0958 (8-15 digits, see below).
_PHONE_INTL = re.compile(r"(?<![\w+])\+[1-9]\d{0,2}(?:[ -]\d{1,4}){2,5}(?!\w)")
# Turkish landline with the trunk 0 and separators: 0212 555 01 88.
_PHONE_TR_LANDLINE = re.compile(r"(?<![\w+])0[2-4]\d{2}[ -]\d{3}[ -]\d{2}[ -]\d{2}(?!\w)")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
_TCKN = re.compile(r"(?<!\d)[1-9]\d{10}(?!\d)")
_CARD = re.compile(r"(?<![\d-])[2-6](?:[ -]?\d){12,18}(?![\d-])")

_SKIP_EMAIL_DOMAINS = re.compile(
    r"(?i)(?:^|\.)(?:example\.(?:com|org|net)|[a-z0-9-]+\.(?:example|test|invalid|localhost))$"
)
FAKE_V4 = ipaddress.ip_network("198.18.0.0/15")
FAKE_V6 = ipaddress.ip_network("2001:db8::/32")


def _ipv4_ok(s: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(s)
    except ValueError:
        return False
    return not (
        ip.is_loopback
        or ip.is_unspecified
        or ip == ipaddress.IPv4Address("255.255.255.255")
        or ip in FAKE_V4
    )


def _ipv6_ok(s: str) -> bool:
    if s.count(":") < 3 or not any(c.isdigit() or c in "abcdefABCDEF" for c in s):
        return False
    try:
        ip = ipaddress.IPv6Address(s)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_unspecified or ip in FAKE_V6)


def iban_valid(s: str) -> bool:
    raw = s.replace(" ", "")
    if not 15 <= len(raw) <= 34:
        return False
    moved = raw[4:] + raw[:4]
    digits = "".join(str(int(c, 36)) for c in moved)
    return int(digits) % 97 == 1


def tckn_valid(s: str) -> bool:
    d = [int(c) for c in s]
    if len(d) != 11 or d[0] == 0:
        return False
    d10 = ((d[0] + d[2] + d[4] + d[6] + d[8]) * 7 - (d[1] + d[3] + d[5] + d[7])) % 10
    return d[9] == d10 and d[10] == sum(d[:10]) % 10


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, c in enumerate(reversed(digits)):
        n = int(c)
        if i % 2 == 1:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def detect_pii(text: str) -> list[Detection]:
    out: list[Detection] = []
    for m in _EMAIL.finditer(text):
        domain = m.group().rsplit("@", 1)[1]
        if not _SKIP_EMAIL_DOMAINS.search(domain):
            out.append(Detection(m.start(), m.end(), "email"))
    for m in _IPV4.finditer(text):
        if _ipv4_ok(m.group()):
            out.append(Detection(m.start(), m.end(), "ipv4"))
    for m in _IPV6.finditer(text):
        if _ipv6_ok(m.group()):
            out.append(Detection(m.start(), m.end(), "ipv6"))
    for rx in (_PHONE_TR, _PHONE_E164, _PHONE_TR_LANDLINE):
        for m in rx.finditer(text):
            out.append(Detection(m.start(), m.end(), "phone"))
    for m in _PHONE_INTL.finditer(text):
        if 8 <= len(re.sub(r"\D", "", m.group())) <= 15:
            out.append(Detection(m.start(), m.end(), "phone"))
    for m in _IBAN.finditer(text):
        if iban_valid(m.group()):
            out.append(Detection(m.start(), m.end(), "iban"))
    for m in _TCKN.finditer(text):
        if tckn_valid(m.group()):
            out.append(Detection(m.start(), m.end(), "tckn"))
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and luhn_valid(digits):
            out.append(Detection(m.start(), m.end(), "card"))
    return out


# ---------------------------------------------------------------- fakes


def _stream(key: bytes, kind: str, value: str, counter: int) -> Iterator[int]:
    block = hmac.new(
        key, f"fake\x00{kind}\x00{value}\x00{counter}".encode(), hashlib.sha256
    ).digest()
    while True:
        yield from block
        block = hashlib.sha256(block).digest()


def _digits_like(template: str, b: Iterator[int], keep: int) -> str:
    """Replace digits after the first ``keep`` digits; keep every other character."""
    out = []
    seen = 0
    for c in template:
        if c.isdigit():
            out.append(c if seen < keep else str(next(b) % 10))
            seen += 1
        else:
            out.append(c)
    return "".join(out)


def _reformat(template: str, raw: str) -> str:
    """Lay ``raw`` characters into ``template``'s alnum positions (keeps separators)."""
    it = iter(raw)
    return "".join(next(it) if c.isalnum() else c for c in template)


def make_fake(key: bytes, kind: str, value: str, counter: int) -> str:
    b = _stream(key, kind, value, counter)
    if kind == "email":
        lead = re.match(r"[^A-Za-z0-9]*", value)
        prefix = lead.group() if lead else ""
        return f"{prefix}user{bytes(next(b) for _ in range(3)).hex()}@example.com"
    if kind == "ipv4":
        n = int.from_bytes(bytes(next(b) for _ in range(4)), "big") % FAKE_V4.num_addresses
        return str(FAKE_V4.network_address + n)
    if kind == "ipv6":
        n = int.from_bytes(bytes(next(b) for _ in range(12)), "big") % FAKE_V6.num_addresses
        return str(FAKE_V6.network_address + n)
    if kind == "phone":
        # Keep the country code / trunk prefix so the format stays realistic.
        if value.startswith("+90"):
            keep = 3
        elif value.startswith("+"):
            keep = 1
        elif value.startswith(("05", "02", "03", "04")):
            keep = 2
        else:
            keep = 1
        return _digits_like(value, b, keep)
    if kind == "tckn":
        d = [1 + next(b) % 9] + [next(b) % 10 for _ in range(8)]
        d.append(((d[0] + d[2] + d[4] + d[6] + d[8]) * 7 - (d[1] + d[3] + d[5] + d[7])) % 10)
        d.append(sum(d) % 10)
        return "".join(map(str, d))
    if kind == "card":
        n = len(re.sub(r"\D", "", value))
        body = "4" + "".join(str(next(b) % 10) for _ in range(n - 2))
        for check in "0123456789":
            if luhn_valid(body + check):
                return _reformat(value, body + check)
    if kind == "iban":
        raw = value.replace(" ", "")
        country = raw[:2]
        bban = "".join(
            str(next(b) % 10) if c.isdigit() else chr(65 + next(b) % 26) for c in raw[4:]
        )
        moved = bban + country + "00"
        check_digits = 98 - int("".join(str(int(c, 36)) for c in moved)) % 97
        return _reformat(value, f"{country}{check_digits:02d}{bban}")
    raise ValueError(f"no fake for kind {kind}")
