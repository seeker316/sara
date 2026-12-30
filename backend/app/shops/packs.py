"""Read the pack sizes shopping apps write ("500 g", "900 g - 1 kg", "2 x 200 g", "Pack of 6",
"1 pc (400-600 g)") as amounts in base units."""

import math
import re
from typing import Optional

from app.db.models import BaseUnit
from app.inventory.units import UnitError, normalize

_NUMBER = r"\d+(?:[.,]\d+)?"
_UNIT = (r"kgs?|kilos?|kilograms?|gms?|grams?|g|gr|mg|ltrs?|litres?|liters?|l|ml|mls|millilit(?:re|er)s?|cl|"
         r"pcs?|pieces?|nos|units?|dozen|dz")
_AMOUNT = re.compile(rf"(?:(\d+)\s*[x×*]\s*)?({_NUMBER})(?:\s*(?:-|to)\s*({_NUMBER}))?\s*({_UNIT})\b"
                     rf"(?:\s*[x×*]\s*(\d+)\b)?", re.I)
_RANGE = re.compile(rf"({_NUMBER})\s*({_UNIT})\s*(?:-|to)\s*({_NUMBER})\s*({_UNIT})\b", re.I)
_PACK_OF = re.compile(r"\b(?:pack|set|combo|box)\s+of\s+(\d+)\b", re.I)


def _number(text: str) -> float:
    return float(text.replace(",", "."))


def readings(pack: str) -> list[tuple[float, BaseUnit]]:
    """Every amount the text gives, one per kind of unit, the first one first.
    "1 pc (400-600 g)" -> [(pcs, 1), (g, 500)]; a range counts as its middle."""
    found: dict[BaseUnit, float] = {}
    times = _PACK_OF.search(pack)
    for low, low_unit, high, high_unit in _RANGE.findall(pack):  # "900 g - 1 kg"
        try:
            (a, base), (b, other) = normalize(_number(low), low_unit), normalize(_number(high), high_unit)
        except UnitError:
            continue
        if base == other and base not in found:
            found[base] = (a + b) / 2
    pack = _RANGE.sub(" ", pack)
    for before, low, high, unit, after in _AMOUNT.findall(pack):
        try:
            value, base = normalize((_number(low) + _number(high or low)) / 2, unit)
        except UnitError:
            continue
        count = int(before or after or 1)
        if base not in found:
            found[base] = value * count
    if times and BaseUnit.pcs not in found:
        count = int(times.group(1))
        # "Pack of 2 (200 g each)": the weight is per piece
        if re.search(r"\beach\b", pack, re.I):
            found = {base: value * count for base, value in found.items()}
        found[BaseUnit.pcs] = count
    return list(found.items())


def amount_in(pack: str, unit: BaseUnit) -> Optional[float]:
    """One pack in this unit, if the text says it."""
    return next((value for base, value in readings(pack) if base == unit), None)


def packs_for(needed: Optional[float], per_pack: Optional[float]) -> int:
    """How many packs cover what's needed (at least one). 1 kg from 500 g packs is 2."""
    if not needed or not per_pack or per_pack <= 0:
        return 1
    return max(1, math.ceil(needed / per_pack - 1e-9))
