import pytest

from app.db.models import BaseUnit
from app.inventory.units import UnitError, convert_to, format_quantity, normalize, parse_quantity


@pytest.mark.parametrize("value, unit, expected", [
    (1.5, "kg", (1500, BaseUnit.g)),
    (250, "GM", (250, BaseUnit.g)),
    (2, "L", (2000, BaseUnit.ml)),
    (500, "ml", (500, BaseUnit.ml)),
    (1, "dozen", (12, BaseUnit.pcs)),
    (6, "pcs", (6, BaseUnit.pcs)),
])
def test_normalize(value, unit, expected):
    assert normalize(value, unit) == expected


@pytest.mark.parametrize("text, expected", [
    ("500 g", (500, BaseUnit.g)),
    ("1.5kg", (1500, BaseUnit.g)),
    ("1,5 kg", (1500, BaseUnit.g)),
    ("1 ltr", (1000, BaseUnit.ml)),
    ("6", (6, BaseUnit.pcs)),
])
def test_parse_quantity(text, expected):
    assert parse_quantity(text) == expected


@pytest.mark.parametrize("bad", ["", "abc", "5 bananas", "-2 kg"])
def test_parse_quantity_rejects_bad_input(bad):
    with pytest.raises(UnitError):
        parse_quantity(bad)


def test_convert_to_rejects_wrong_unit():
    with pytest.raises(UnitError):
        convert_to(200, "ml", BaseUnit.g)


@pytest.mark.parametrize("value, base, text", [
    (1500, BaseUnit.g, "1.5 kg"),
    (250, BaseUnit.g, "250 g"),
    (2000, BaseUnit.ml, "2 L"),
    (6, BaseUnit.pcs, "6 pcs"),
    (37.456, BaseUnit.g, "37.46 g"),
])
def test_format_quantity(value, base, text):
    assert format_quantity(value, base) == text
