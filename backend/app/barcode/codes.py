"""Product barcode numbers (EAN-13, EAN-8, UPC-A, GTIN-14) and their check digit.

The last digit of every product barcode is a checksum of the others, so a misread digit
(by a scanner or by an AI reading the printed numbers) is almost always caught.
"""

from typing import Optional

GTIN_LENGTHS = (8, 12, 13, 14)


def digits_only(text: Optional[str]) -> Optional[str]:
    if text is None:
        return None
    digits = "".join(ch for ch in str(text) if ch.isdigit())
    return digits or None


def check_digit_ok(code: str) -> bool:
    """GS1 mod-10: weights 3,1,3,1... from the right, starting next to the check digit."""
    if not code.isdigit() or len(code) not in GTIN_LENGTHS:
        return False
    body, check = code[:-1], int(code[-1])
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def expand_upce(code: str) -> Optional[str]:
    """UPC-E (8 digits, the short code on small packs) -> the UPC-A it stands for (12 digits)."""
    if len(code) != 8 or not code.isdigit() or code[0] not in "01":
        return None
    n, d, check = code[0], code[1:7], code[7]
    last = d[5]
    if last in "012":
        middle = d[0:2] + last + "0000" + d[2:5]
    elif last == "3":
        middle = d[0:3] + "00000" + d[3:5]
    elif last == "4":
        middle = d[0:4] + "00000" + d[4]
    else:
        middle = d[0:5] + "0000" + last
    return n + middle + check


def normalize_code(text: Optional[str]) -> Optional[str]:
    """Digits of a valid product barcode in one canonical form, or None if it isn't valid.

    UPC-A (12 digits) becomes the same EAN-13 with a leading 0, and GTIN-14 with a leading
    0 becomes EAN-13, so one product always has one key.
    """
    code = digits_only(text)
    if code is None or not check_digit_ok(code):
        return None
    if len(code) == 12:
        code = "0" + code
    elif len(code) == 14 and code.startswith("0"):
        code = code[1:]
    return code
