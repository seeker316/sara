"""A small picture for each item: suggested from its name, or chosen by a person.

Choices are kept on the Pi in emojis.json, next to the database; the backend has no place for them.
The screen draws the pictures in hmi/emoji (made by make.py there); phones have their own.
"""
import json
import os
import re
import sys
import threading

from common import ApiError

# picture | name when it is tapped before typing | type | other words for it
TABLE = [tuple(part.strip() for part in line.split("|")) for line in """
🥔|Potatoes|Vegetables|potato aloo alu
🧅|Onions|Vegetables|onion pyaz pyaaz kanda
🍅|Tomatoes|Vegetables|tomato tamatar
🥕|Carrots|Vegetables|carrot gajar
🥒|Cucumber|Vegetables|cucumber kheera kakdi zucchini
🥬|Spinach|Vegetables|spinach palak lettuce cabbage greens methi patta gobi bhindi okra
🥦|Broccoli|Vegetables|broccoli cauliflower gobi phool
🍆|Brinjal|Vegetables|brinjal eggplant aubergine baingan
🫑|Capsicum|Vegetables|capsicum pepper shimla
🌽|Corn|Vegetables|corn maize makka bhutta
🍄|Mushrooms|Vegetables|mushroom
🫛|Peas|Vegetables|pea matar
🥗|Salad|Vegetables|salad
🍎|Apples|Fruit|apple seb
🍌|Bananas|Fruit|banana kela
🍊|Oranges|Fruit|orange santra mandarin mosambi
🥭|Mangoes|Fruit|mango aam
🍇|Grapes|Fruit|grape angoor raisin kishmish
🍉|Watermelon|Fruit|watermelon tarbooz melon
🍓|Strawberries|Fruit|strawberry berry
🫐|Blueberries|Fruit|blueberry
🍍|Pineapple|Fruit|pineapple ananas
🍐|Pears|Fruit|pear guava amrood
🍑|Peaches|Fruit|peach plum aadu
🍒|Cherries|Fruit|cherry
🥝|Kiwi|Fruit|kiwi
🥑|Avocado|Fruit|avocado
🥥|Coconut|Fruit|coconut nariyal
🍋|Lemons|Fruit|lemon lime nimbu
🥛|Milk|Dairy|milk doodh dudh amul buttermilk chaas lassi cream malai
🥚|Eggs|Dairy|egg anda ande
🧀|Cheese|Dairy|cheese paneer
🧈|Butter|Dairy|butter makhan ghee
🥣|Curd|Dairy|curd dahi yogurt yoghurt
💧|Water|Drinks|water paani pani bisleri
🧃|Juice|Drinks|juice tropicana frooti
🥤|Cold drink|Drinks|cola coke pepsi soda sprite fanta thums
☕|Coffee|Drinks|coffee nescafe bru
🍵|Tea|Drinks|tea chai
🍺|Beer|Drinks|beer
🍷|Wine|Drinks|wine
🍸|Vodka|Drinks|vodka gin tequila cocktail
🥃|Whisky|Drinks|whisky whiskey rum brandy
🍚|Rice|Grains|rice chawal basmati poha
🌾|Flour|Grains|flour atta wheat maida gehu suji rava besan oats cereal
🍞|Bread|Grains|bread pav bun toast
🫓|Roti|Grains|roti chapati naan paratha
🍝|Pasta|Grains|pasta spaghetti macaroni
🍜|Noodles|Grains|noodle maggi ramen yippee
🫘|Lentils|Grains|lentil dal daal bean rajma chana moong masoor toor
🥞|Pancake mix|Grains|pancake dosa idli batter
🧂|Salt|Spices|salt namak
🌶️|Chilli|Spices|chilli chili mirch
🍛|Curry powder|Spices|curry masala haldi turmeric jeera cumin garam dhania coriander
🧄|Garlic|Spices|garlic lehsun
🫚|Ginger|Spices|ginger adrak
🌿|Herbs|Spices|herb mint pudina basil tulsi
🛢️|Oil|Spices|oil tel sunflower mustard olive
🍯|Honey|Spices|honey shahad jam
🥫|Ketchup|Spices|ketchup sauce can tin
🍬|Sugar|Spices|sugar cheeni shakkar gud jaggery candy toffee
🍪|Biscuits|Snacks|biscuit cookie parle oreo
🍫|Chocolate|Snacks|chocolate cadbury kitkat
🍟|Chips|Snacks|chip crisp lays kurkure fries
🍿|Popcorn|Snacks|popcorn
🥜|Nuts|Snacks|nut peanut almond badam cashew kaju mungfali pista
🍕|Pizza|Snacks|pizza
🍔|Burger|Snacks|burger
🥪|Sandwich|Snacks|sandwich
🥟|Momos|Snacks|momo samosa dumpling
🍦|Ice cream|Snacks|icecream ice kulfi
🎂|Cake|Snacks|cake pastry
🍩|Doughnuts|Snacks|doughnut donut
🍗|Chicken|Other|chicken murga
🥩|Meat|Other|meat mutton beef lamb pork
🐟|Fish|Other|fish machli tuna salmon
🦐|Prawns|Other|prawn shrimp jhinga
🧼|Soap|Household|soap sabun dove lux dettol handwash
🧴|Shampoo|Household|shampoo lotion conditioner sunscreen facewash gel
🪥|Toothpaste|Household|toothpaste toothbrush brush colgate
🧻|Tissues|Household|tissue toilet paper napkin
🧽|Dish soap|Household|sponge scrub scrubber vim dish
🧺|Detergent|Household|detergent laundry surf ariel tide washing
🧹|Broom|Household|broom jhadu mop phenyl
🪒|Razor|Household|razor shaving blade
💊|Medicine|Household|medicine tablet dawa paracetamol vitamin
🩹|Bandages|Household|bandage plaster
🔋|Batteries|Household|battery cell
💡|Light bulb|Household|bulb light
🕯️|Candles|Household|candle
🗑️|Bin bags|Household|bin garbage trash dustbin
🍼|Baby milk|Household|baby diaper formula
🐶|Dog food|Household|dog pedigree
🐱|Cat food|Household|cat whiskas
📦|Box|Other|box
🛒|Groceries|Other|grocery
""".strip().splitlines()]
PICTURES = {row[0] for row in TABLE}
USUAL = {"Vegetables": "🥬", "Fruit": "🍎", "Dairy": "🥛", "Drinks": "🥤", "Grains": "🌾", "Spices": "🌿",
         "Snacks": "🍪", "Household": "🧴", "Other": "📦"}
FILE = os.path.join(os.path.dirname(os.path.abspath(os.environ.get("SARA_DB", "sara.db"))), "emojis.json")
lock = threading.Lock()


def one(word):
    """Tomatoes -> tomato, berries -> berry, eggs -> egg."""
    for end, new in (("ies", "y"), ("toes", "to"), ("goes", "go"), ("ches", "ch"), ("s", "")):
        if word.endswith(end) and len(word) > len(end) + 1 and not word.endswith("ss"):
            return word[:-len(end)] + new
    return word


WORDS = [(row, {one(word) for word in (row[1].lower() + " " + row[3]).split()} - {"cold", "powder", "mix", "food", "bag"})
         for row in TABLE]


def matches(name, unfinished=False):
    """The rows of TABLE that fit a name, best first. unfinished: the last word is still being typed."""
    said = re.findall(r"[^\W\d_]+", name.lower())
    found = []
    for row, words in WORDS:
        score = 0
        for place, word in enumerate(said, 1):
            if one(word) in words:
                score = max(score, 100 + place)  # apple juice is a juice
            elif unfinished and place == len(said) and any(w.startswith(word) for w in words):
                score = max(score, 50 + (row[1].lower().startswith(word)))
        if score:
            found.append((-score, len(found), row))
    return [row for _, _, row in sorted(found)]


def guess(name, category=None):
    found = matches(name)
    return found[0][0] if found else USUAL.get(category, "📦")


def suggest(name, category, count):
    """What to offer while a name is typed: what fits it, then others of the same type."""
    rows = matches(name, True)
    if rows:
        category = rows[0][2]
    rows += [row for row in TABLE if row[2] == category and row not in rows]
    return (rows + [row for row in TABLE if row not in rows])[:count]


# ---- what people chose ----
def chosen():
    try:
        with open(FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        sys.stderr.write("emojis: {!r}\n".format(e))
        return {}


def check(body):
    picture = body.get("emoji")
    if picture is not None and (not isinstance(picture, str) or picture not in PICTURES):
        raise ApiError(400, "Unknown picture")
    return picture


def choose(product_id, picture):
    if picture is None:
        return
    try:
        with lock:
            now = dict(chosen(), **{str(product_id): picture})
            with open(FILE + ".new", "w", encoding="utf-8") as f:
                json.dump(now, f, ensure_ascii=False)
            os.replace(FILE + ".new", FILE)
    except OSError as e:  # the item itself is saved, so don't say that it failed
        sys.stderr.write("emojis: {!r}\n".format(e))


def choose_for_item(body, product_id):
    if check(body) is None:
        raise ApiError(400, "Choose a picture")
    choose(product_id, body["emoji"])
    return {"ok": True}


def added(rows, key="id"):
    """Puts a picture on each item or shopping entry."""
    own = chosen()
    for row in rows:
        row["emoji"] = own.get(str(row[key])) or guess(row["name"], row.get("type") or row.get("category"))
    return rows
