"""Replies as they should be heard: "2 L" is "2 litres", "₹56/kg" is "56 rupees per kilo".

The screen keeps the short form; only what is spoken is rewritten.
"""

import re

# short unit -> (one, many)
_UNITS = {
    "L": ("litre", "litres"), "l": ("litre", "litres"), "ml": ("millilitre", "millilitres"),
    "kg": ("kilo", "kilos"), "g": ("gram", "grams"), "mg": ("milligram", "milligrams"),
    "pcs": ("piece", "pieces"), "pc": ("piece", "pieces"),
}
_PER = {"kg": "kilo", "L": "litre", "l": "litre", "pc": "piece", "g": "gram", "ml": "millilitre"}

_NUMBER = r"(\d[\d,]*(?:\.\d+)?)"
_MONEY = re.compile(r"₹\s?" + _NUMBER + r"(?:/(kg|L|l|pc|g|ml)\b)?")
_AMOUNT = re.compile(_NUMBER + r"\s?(L|l|ml|kg|g|mg|pcs|pc)\b")


def _number(text: str) -> tuple[str, float]:
    plain = text.replace(",", "")
    value = float(plain)
    if plain.endswith(".00"):
        plain = plain[:-3]
    return plain, value


def _money(match: re.Match) -> str:
    plain, value = _number(match.group(1))
    words = f"{plain} rupee" + ("" if value == 1 else "s")
    return words + (f" per {_PER[match.group(2)]}" if match.group(2) else "")


def _amount(match: re.Match) -> str:
    plain, value = _number(match.group(1))
    one, many = _UNITS[match.group(2)]
    return f"{plain} {one if value == 1 else many}"


def spoken(text: str) -> str:
    text = _MONEY.sub(_money, text)
    text = _AMOUNT.sub(_amount, text)
    return " ".join(text.split())
