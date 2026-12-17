"""Privacy shield: hides Indian personal data before a prompt leaves your server.

Detected and replaced with placeholders such as [AADHAAR_1]:
  * Aadhaar numbers  - 12 digits, checked with the Verhoeff checksum UIDAI uses,
                       so random 12-digit numbers (order IDs etc.) are NOT masked
  * PAN numbers      - 5 letters, 4 digits, 1 letter, with a valid 4th letter (holder type)
  * Email addresses
  * Indian mobile numbers - 10 digits starting 6-9, with optional +91 / 0

The AI provider only ever sees the placeholders. When the reply comes back,
placeholders are swapped back to the real values, so the user still sees them.
"""

import re
from dataclasses import dataclass, field

# --- Verhoeff checksum (used by UIDAI for the last digit of every Aadhaar number) ---
_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2], [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_valid(number: str) -> bool:
    """True if the digits pass the Verhoeff check (the last digit is the check digit)."""
    check = 0
    for i, digit in enumerate(reversed(number)):
        check = _D[check][_P[i % 8][int(digit)]]
    return check == 0


def verhoeff_check_digit(number: str) -> str:
    """Return the digit that makes `number + digit` Verhoeff-valid (handy for making test data)."""
    check = 0
    for i, digit in enumerate(reversed(number)):
        check = _D[check][_P[(i + 1) % 8][int(digit)]]
    return str(_INV[check])


# --- Patterns ---------------------------------------------------------------
# PAN: 4th letter is the holder type (P person, C company, H HUF, F firm, A AOP, T trust,
# B BOI, L local authority, J artificial juridical person, G government).
_PAN = re.compile(r"\b[A-Z]{3}[PCHFATBLJG][A-Z]\d{4}[A-Z]\b")
_AADHAAR = re.compile(r"(?<![\d-])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![\d-])")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<![\w+])(?:\+91[ -]?|0)?[6-9]\d{4}[ -]?\d{5}(?!\d)")

KINDS = ("aadhaar", "pan", "email", "phone")


@dataclass
class MaskResult:
    text: str
    mapping: dict = field(default_factory=dict)   # placeholder -> original value
    counts: dict = field(default_factory=dict)    # kind -> how many were masked

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def mask(text: str) -> MaskResult:
    """Replace personal data with numbered placeholders. The same value gets the same placeholder."""
    mapping: dict[str, str] = {}
    seen: dict[tuple[str, str], str] = {}
    counts = {kind: 0 for kind in KINDS}

    def replacer(kind: str, validate=None):
        def _sub(match: re.Match) -> str:
            value = match.group(0)
            if validate and not validate(value):
                return value
            key = (kind, re.sub(r"[ -]", "", value).lower())
            if key not in seen:
                counts[kind] += 1
                placeholder = f"[{kind.upper()}_{counts[kind]}]"
                seen[key] = placeholder
                mapping[placeholder] = value
            return seen[key]
        return _sub

    def aadhaar_ok(value: str) -> bool:
        return verhoeff_valid(re.sub(r"[ -]", "", value))

    # Order matters: Aadhaar (12 digits) before phone (10 digits), emails before phones.
    text = _AADHAAR.sub(replacer("aadhaar", aadhaar_ok), text)
    text = _PAN.sub(replacer("pan"), text)
    text = _EMAIL.sub(replacer("email"), text)
    text = _PHONE.sub(replacer("phone"), text)
    return MaskResult(text=text, mapping=mapping, counts={k: v for k, v in counts.items() if v})


def unmask(text: str, mapping: dict) -> str:
    """Put the original values back into the AI's reply."""
    for placeholder, original in mapping.items():
        text = text.replace(placeholder, original)
    return text
