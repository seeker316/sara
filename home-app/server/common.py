"""Checks shared by the local inventory (sara_api.py) and the Jetson one (jetson.py)."""
import math
import re


class ApiError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status


def number(value, name, low=None, high=1000000):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ApiError(400, name + " must be a number")
    if (low is not None and value < low) or abs(value) > high:
        raise ApiError(400, name + " is out of range")
    return round(value, 3)


def clean_name(name):
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 40:
        raise ApiError(400, "Name must be 1 to 40 characters")
    return " ".join(name.split())


def clean_barcode(code):
    """EAN-8 or EAN-13 with a correct check digit; UPC-A becomes EAN-13."""
    if not isinstance(code, str) or not re.match(r"^([0-9]{8}|[0-9]{12,13})$", code):
        raise ApiError(400, "A barcode has 8, 12 or 13 digits")
    if len(code) == 12:
        code = "0" + code
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(reversed(code)))
    if total % 10:
        raise ApiError(400, "That number is not a valid barcode. Check the digits.")
    return code
