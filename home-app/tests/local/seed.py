"""Fills an empty local backend with made-up things to look at: seed.py <address>"""
import datetime
import json
import sys
import urllib.request


def ask(method, path, body=None):
    request = urllib.request.Request(sys.argv[1] + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "X-Sara-Token": "local"}, method=method)
    with urllib.request.urlopen(request, timeout=10) as answer:
        return json.loads(answer.read() or b"null")


if ask("GET", "/people"):
    raise SystemExit  # already filled
asha, raj = (ask("POST", "/people", {"name": n})["id"] for n in ("Asha", "Raj"))
day = lambda n: (datetime.date.today() + datetime.timedelta(days=n)).isoformat()
STOCK = [("Milk", "dairy", "ml", 2, "l", 2, None), ("Eggs", "dairy", "pcs", 12, "pcs", 9, None), ("Bread", "bakery", "pcs", 1, "pcs", 1, None),
         ("Rice", "grains", "g", 5, "kg", 200, None), ("Onions", "vegetables", "g", 1, "kg", 12, None),
         ("Tomatoes", "vegetables", "g", 1, "kg", 4, None), ("Bananas", "fruits", "pcs", 6, "pcs", 3, None),
         ("Oil", "oils", "ml", 1, "l", 200, None), ("Lays", "snacks", "pcs", 2, "pcs", 60, None),
         ("Soap", "personal care", "pcs", 2, "pcs", None, asha), ("Shampoo", "personal care", "ml", 340, "ml", None, raj)]
for name, category, base, amount, unit, days, owner in STOCK:
    product = ask("POST", "/products", {"name": name, "category": category, "base_unit": base, "personal": bool(owner)})
    ask("POST", "/inventory/lots", {"product_id": product["id"], "amount": amount, "unit": unit, "owner_id": owner,
                                    "expires_on": day(days) if days else None})
    if name == "Milk":
        ask("PUT", "/routines", {"product_id": product["id"], "amount": 1, "unit": "l", "every_days": 1})
for name, note, whose in (("Potatoes", "1 kg", None), ("Aloo bhujia", "1 pack", None), ("Pepsi", "2 L", None), ("Juice", "1 L", raj)):
    ask("POST", "/shopping", {"name": name, "quantity_note": note, "for_id": whose})
print("Filled with sample items.")
