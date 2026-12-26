"""Convert between everyday units and SARA's base units (g, ml, pcs)."""

import re

from app.db.models import BaseUnit


class UnitError(ValueError):
    pass


# unit spelling -> (base unit, multiplier to reach the base unit)
_UNITS: dict[str, tuple[BaseUnit, float]] = {}


def _add(names: str, base: BaseUnit, factor: float) -> None:
    for name in names.split():
        _UNITS[name] = (base, factor)


_add("mg", BaseUnit.g, 0.001)
_add("g gm gms gr gram grams", BaseUnit.g, 1)
_add("kg kgs kilo kilos kilogram kilograms", BaseUnit.g, 1000)
_add("ml mls millilitre millilitres milliliter milliliters", BaseUnit.ml, 1)
_add("cl", BaseUnit.ml, 10)
_add("l ltr ltrs litre litres liter liters", BaseUnit.ml, 1000)
_add("pc pcs piece pieces nos no unit units ea each", BaseUnit.pcs, 1)
_add("dozen dz", BaseUnit.pcs, 12)

_QUANTITY_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*([a-zA-Z]+)?\.?\s*$")


def normalize(value: float, unit: str) -> tuple[float, BaseUnit]:
    """normalize(1.5, "kg") -> (1500.0, BaseUnit.g)"""
    if value < 0:
        raise UnitError("Quantity cannot be negative")
    key = unit.strip().lower()
    if key not in _UNITS:
        raise UnitError(f"Unknown unit '{unit}'. Use g, kg, ml, l, pcs or dozen.")
    base, factor = _UNITS[key]
    return value * factor, base


def parse_quantity(text: str) -> tuple[float, BaseUnit]:
    """parse_quantity("500 g") -> (500.0, g); a bare number means pieces."""
    match = _QUANTITY_RE.match(text)
    if not match:
        raise UnitError(f"Can't read quantity '{text}'. Try something like '500 g' or '6 pcs'.")
    value = float(match.group(1).replace(",", "."))
    return normalize(value, match.group(2) or "pcs")


def convert_to(value: float, unit: str, expected: BaseUnit) -> float:
    """Normalize and check the unit fits the product (e.g. no ml for a product measured in g)."""
    amount, base = normalize(value, unit)
    if base != expected:
        raise UnitError(f"This product is measured in {expected.value}, not '{unit}'.")
    return amount


def format_quantity(value: float, base: BaseUnit) -> str:
    """format_quantity(1500, g) -> '1.5 kg'"""
    if base == BaseUnit.g and value >= 1000:
        return f"{round(value / 1000, 2):g} kg"
    if base == BaseUnit.ml and value >= 1000:
        return f"{round(value / 1000, 2):g} L"
    return f"{round(value, 2):g} {base.value}"


def format_money(amount: float) -> str:
    """format_money(1250) -> '₹1,250'; format_money(56.5) -> '₹56.50'"""
    if abs(amount - round(amount)) < 0.005:
        return f"₹{round(amount):,}"
    return f"₹{amount:,.2f}"


def format_unit_price(per_base_unit: float, base: BaseUnit) -> str:
    """A price per g, ml or piece in the unit people compare: ₹/kg, ₹/L or ₹/pc."""
    if base == BaseUnit.g:
        return f"{format_money(per_base_unit * 1000)}/kg"
    if base == BaseUnit.ml:
        return f"{format_money(per_base_unit * 1000)}/L"
    return f"{format_money(per_base_unit)}/pc"
