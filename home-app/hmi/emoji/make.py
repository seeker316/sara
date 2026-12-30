"""Makes the pictures in this folder from the Noto Color Emoji font (see LICENSE). Only needed after
changing TABLE in server/emojis.py. Needs Pillow:  python3 make.py [font file]"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE + "/../../server")
from emojis import PICTURES  # noqa: E402

font = ImageFont.truetype((sys.argv[1:] or ["/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"])[0], 109)
for picture in sorted(PICTURES):
    big = Image.new("RGBA", (180, 180))
    ImageDraw.Draw(big).text((20, 20), picture, font=font, embedded_color=True)
    if not big.getbbox():
        raise SystemExit("not in the font: " + picture)
    small = big.crop(big.getbbox())
    side = max(small.size)
    square = Image.new("RGBA", (side, side))
    square.paste(small, ((side - small.width) // 2, (side - small.height) // 2))
    square.resize((96, 96), Image.LANCZOS).save("{}/{:x}.png".format(HERE, ord(picture[0])), optimize=True)
