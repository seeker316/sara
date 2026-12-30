"""Draws the wallpapers into hmi/wallpapers: a kitchen windowsill at four times of day.
    docker run --rm --user $(id -u) -v $PWD/hmi:/app -v $PWD/design:/d:ro sara python3 /d/make_wallpapers.py
The panel shows 65,000 colours, so smooth skies get a fine grain here; without it they show stripes.
"""
import math
import os
import random
import sys

os.environ["SDL_VIDEODRIVER"] = "dummy"
sys.path.insert(0, "/app")
sys.dont_write_bytecode = True
import numpy  # noqa: E402
import pygame  # noqa: E402
import look  # noqa: E402

W, H, Z = 1280, 800, 2
SILL = 262  # where the windowsill starts; Home puts its cards below it
SCENES = {  # sky from top to bottom, sun or moon (x, y, size, colour, glow), far and near roofs, sill, things, shine
    "dawn": ([(52, 47, 92), (150, 84, 120), (246, 158, 122)], (860, 196, 46, (255, 222, 170), (255, 190, 140)),
             (150, 88, 122), (84, 56, 98), (43, 38, 66), (30, 26, 50), (255, 190, 150)),
    "day": ([(13, 84, 130), (38, 128, 170), (128, 198, 208)], (1130, 74, 38, (255, 240, 190), (255, 246, 214)),
            (84, 160, 184), (34, 106, 136), (14, 58, 80), (9, 40, 58), (190, 232, 236)),
    "dusk": ([(34, 26, 78), (122, 52, 104), (255, 150, 74)], (800, 212, 54, (255, 206, 104), (255, 160, 80)),
             (142, 62, 98), (70, 34, 82), (38, 24, 60), (25, 15, 44), (255, 172, 96)),
    "night": ([(5, 14, 34), (10, 34, 60), (24, 66, 92)], (1120, 82, 34, (236, 240, 224), (130, 170, 190)),
              (18, 52, 76), (10, 34, 54), (10, 27, 42), (5, 17, 29), (116, 164, 184))}


def gradient(colors, height):
    stops = numpy.linspace(0, height - 1, len(colors))
    return numpy.stack([numpy.interp(numpy.arange(height), stops, [c[n] for c in colors]) for n in range(3)], 1)


def paint(picture, rows, top):
    pixels = pygame.surfarray.pixels3d(picture)
    pixels[:, top:top + len(rows)] = rows[None, :, :].astype("uint8")


def glow(field, x, y, reach, color, strength):
    """Adds soft light to a (W, H, 3) array of floats."""
    xs, ys = numpy.arange(field.shape[0])[:, None], numpy.arange(field.shape[1])[None, :]
    near = strength * numpy.exp(-((xs - x) ** 2 + (ys - y) ** 2) / (2 * reach ** 2))[..., None]
    field[:] = field * (1 - near) + numpy.array(color) * near


def roofs(s, color, base, seed, low, high, windows=None):
    """A skyline of flat roofs with water tanks, a temple tower, a dome and coconut palms."""
    r, x = random.Random(seed), -30
    while x < W:
        wide, tall = r.randint(54, 120), r.randint(low, high)
        top = base - tall
        pygame.draw.rect(s, color, (x * Z, top * Z, wide * Z, (tall + 4) * Z))
        pygame.draw.rect(s, color, ((x - 3) * Z, top * Z, (wide + 6) * Z, 4 * Z))
        kind = r.random()
        if kind < .45:  # the black water tank on every roof
            tx = x + r.randint(8, wide - 30)
            pygame.draw.rect(s, color, ((tx + 2) * Z, (top - 8) * Z, 16 * Z, 9 * Z))
            pygame.draw.rect(s, color, (tx * Z, (top - 26) * Z, 20 * Z, 18 * Z), border_radius=4 * Z)
            pygame.draw.rect(s, color, ((tx + 6) * Z, (top - 30) * Z, 8 * Z, 5 * Z))
        elif kind < .6:  # clothes line
            pygame.draw.line(s, color, ((x + 8) * Z, (top - 18) * Z), ((x + wide - 8) * Z, (top - 18) * Z), Z)
            for px in (x + 8, x + wide - 8):
                pygame.draw.line(s, color, (px * Z, (top - 20) * Z), (px * Z, top * Z), 2 * Z)
            for n in range(3):
                pygame.draw.rect(s, color, ((x + 16 + n * 13) * Z, (top - 18) * Z, 9 * Z, 11 * Z))
        elif kind < .68:
            pygame.draw.circle(s, color, ((x + wide // 2) * Z, top * Z), wide * Z // 3, draw_top_left=True, draw_top_right=True)
            pygame.draw.line(s, color, ((x + wide // 2) * Z, (top - wide // 3 - 14) * Z), ((x + wide // 2) * Z, top * Z), 2 * Z)
        if windows:
            for wy in range(top + 12, base - 8, 16):
                for wx in range(x + 9, x + wide - 12, 16):
                    if r.random() < .22:
                        pygame.draw.rect(s, windows, (wx * Z, wy * Z, 6 * Z, 8 * Z))
        x += wide + r.choice((-6, 0, 0, 8))


def temple(s, color, x, base):
    for n in range(7):
        half = 34 - n * 4.4
        pygame.draw.rect(s, color, ((x - half) * Z, (base - 26 - n * 13) * Z, 2 * half * Z, 14 * Z), border_radius=3 * Z)
    pygame.draw.rect(s, color, ((x - 38) * Z, (base - 28) * Z, 76 * Z, 34 * Z))
    pygame.draw.circle(s, color, (x * Z, (base - 118) * Z), 7 * Z)
    pygame.draw.line(s, color, (x * Z, (base - 138) * Z), (x * Z, (base - 118) * Z), 2 * Z)


def palm(s, color, x, base, tall, lean):
    top = x + lean, base - tall
    points = [(x + lean * (n / 12) ** 2, base - tall * n / 12) for n in range(13)]
    for a, b in zip(points, points[1:]):
        look.stroke(s, color, (a[0] * Z, a[1] * Z), (b[0] * Z, b[1] * Z), 5 * Z)
    for turn in (-172, -145, -112, -78, -42, -14, 14, 194):
        a, last = math.radians(turn), top
        for n in range(1, 9):
            now = top[0] + math.cos(a) * n * 6, top[1] + math.sin(a) * n * 6 + n * n * .62
            look.stroke(s, color, (last[0] * Z, last[1] * Z), (now[0] * Z, now[1] * Z), (7 - n * .7) * Z)
            last = now


def things(s, c, shine, sill):
    """What stands on the sill: a tulsi pot, stacked steel tins, a kettle and a pressure cooker."""
    def r(x, y, w, h, radius=0, color=c, **k):
        pygame.draw.rect(s, color, (round(x * Z), round(y * Z), round(w * Z), round(h * Z)), border_radius=round(radius * Z), **k)

    def lit(x, y, h):
        r(x, y, 3, h, 1.5, look.mix(c, shine, .5))
    # tulsi
    pygame.draw.polygon(s, c, [(p[0] * Z, p[1] * Z) for p in ((640, sill - 40), (704, sill - 40), (694, sill + 2), (650, sill + 2))])
    r(634, sill - 48, 76, 12, 3)
    lit(654, sill - 34, 28)
    rnd = random.Random(4)
    for turn in (-128, -110, -92, -74, -54):
        a = math.radians(turn)
        long = rnd.randint(54, 78)
        tip = 672 + math.cos(a) * long, sill - 48 + math.sin(a) * long
        look.stroke(s, c, (672 * Z, (sill - 48) * Z), (tip[0] * Z, tip[1] * Z), 3 * Z)
        for n in range(2, 7):
            px, py = 672 + math.cos(a) * long * n / 6, sill - 48 + math.sin(a) * long * n / 6
            for side in (-1, 1):
                leaf = pygame.Surface((22 * Z, 11 * Z), pygame.SRCALPHA)
                pygame.draw.ellipse(leaf, c, leaf.get_rect())
                leaf = pygame.transform.rotate(leaf, -turn + side * 52)
                s.blit(leaf, leaf.get_rect(center=((px + side * 8) * Z, (py - 3) * Z)))
    # steel tins, one on another
    for y, w, h in ((sill - 46, 84, 48), (sill - 88, 70, 40), (sill - 122, 56, 32)):
        r(790 - w / 2, y, w, h, 5)
        r(790 - w / 2 - 3, y - 2, w + 6, 8, 3)
        lit(790 - w / 2 + 9, y + 11, h - 18)
    r(783, sill - 131, 14, 10, 4)
    # kettle
    pygame.draw.ellipse(s, c, (890 * Z, (sill - 66) * Z, 96 * Z, 67 * Z))
    r(896, sill - 26, 84, 28, 8)
    r(918, sill - 72, 40, 10, 4), r(932, sill - 82, 12, 12, 5)
    look.stroke(s, c, (976 * Z, (sill - 26) * Z), (1006 * Z, (sill - 58) * Z), 12 * Z)
    pygame.draw.arc(s, c, (900 * Z, (sill - 116) * Z, 76 * Z, 88 * Z), .25, math.pi - .25, 6 * Z)
    lit(908, sill - 44, 26)
    # pressure cooker
    r(1064, sill - 62, 116, 64, 12), r(1058, sill - 70, 128, 13, 5)
    r(1176, sill - 68, 62, 12, 6), r(1040, sill - 48, 26, 10, 5)
    pygame.draw.ellipse(s, c, (1074 * Z, (sill - 86) * Z, 96 * Z, 32 * Z))
    r(1117, sill - 98, 10, 16, 2), r(1112, sill - 104, 20, 10, 4)
    lit(1076, sill - 48, 38)


def grain(field, seed=1):
    """Rounds to what the panel can show, with noise instead of stripes."""
    noise = numpy.random.default_rng(seed).random(field.shape[:2])[..., None]
    steps = numpy.array([8.0, 4.0, 8.0])
    return (numpy.clip(numpy.floor(field / steps + noise), 0, [31, 63, 31]) * [255 / 31, 255 / 63, 255 / 31]).astype("uint8")


def save(field, name):
    s = pygame.Surface((W, H))
    pygame.surfarray.pixels3d(s)[:] = grain(field)
    pygame.image.save(s, "/app/wallpapers/%s.png" % name)


def small(s):
    return pygame.surfarray.array3d(pygame.transform.smoothscale(s, (W, H))).astype(float)


def layer(field, draw):
    """Draws shapes at twice the size and lays them over the picture."""
    s = pygame.Surface((W * Z, H * Z), pygame.SRCALPHA)
    draw(s)
    s = pygame.transform.smoothscale(s, (W, H))
    cover = pygame.surfarray.array_alpha(s)[..., None] / 255
    field[:] = field * (1 - cover) + pygame.surfarray.array3d(s) * cover


pygame.init()
pygame.display.set_mode((1, 1))


def main():
    for name, (sky, (sx, sy, size, sun, halo), far, near, sill, dark, shine) in SCENES.items():
        field = numpy.zeros((W, H, 3))
        field[:, :SILL + 10] = gradient(sky, SILL + 10)[None]
        glow(field, sx, sy, 210, halo, .55), glow(field, sx, sy, 80, halo, .5)
        if name == "night":
            def stars(s):
                r = random.Random(8)
                for _ in range(110):
                    pygame.draw.circle(s, look.mix((60, 96, 120), (235, 240, 240), r.random()),
                                       (r.randrange(W * Z), r.randrange(190 * Z)), r.choice((1.4, 1.8, 2.6)))
            layer(field, stars)
        def sun_or_moon(s):
            pygame.draw.circle(s, sun, (sx * Z, sy * Z), size * Z)
            if name == "night":  # a crescent
                pygame.draw.circle(s, (*sun, 0), ((sx + 14) * Z, (sy - 8) * Z), (size - 3) * Z)
        layer(field, sun_or_moon)

        def birds(s):
            for x, y, w in ((980, 66, 13), (1014, 84, 10), (948, 92, 9), (700, 60, 10)):
                for side in (-1, 1):
                    look.stroke(s, look.mix(sky[1], dark, .45), (x * Z, y * Z), ((x + side * w) * Z, (y - w * .45) * Z), 2.4 * Z)
        if name != "night":
            layer(field, birds)
        lamp = (255, 206, 120) if name in ("night", "dusk") else None
        layer(field, lambda s: (roofs(s, far, SILL + 6, 5, 34, 74), temple(s, far, 560, SILL + 6)))
        glow(field, W / 2, SILL - 30, 90, sky[2], .1)
        layer(field, lambda s: (palm(s, near, 1010, SILL + 6, 132, 26), palm(s, near, 1046, SILL + 6, 96, -20),
                                roofs(s, near, SILL + 6, 21, 14, 44, lamp and look.mix(near, lamp, .75))))
        field[:, SILL:] = gradient([look.mix(sill, shine, .16), sill, look.mix(sill, dark, .75), dark], H - SILL)[None]
        layer(field, lambda s: things(s, dark, shine, SILL))
        field[:, SILL:SILL + 3] = look.mix(sill, shine, .55)
        save(field, name)
        # The calm one: the same light, far away.
        quiet = numpy.zeros((W, H, 3))
        quiet[:] = gradient([look.mix(look.BG, sill, .55), look.BG, look.mix(look.BG, look.RAIL, .7)], H)[None]
        glow(quiet, 1210, -40, 340, look.mix(look.BG, sky[2], .5), .55)
        layer(quiet, lambda s: roofs(s, look.mix(look.BG, sill, .35), H, 5, 26, 66))
        save(quiet, name + "-quiet")


if __name__ == "__main__":
    main()
