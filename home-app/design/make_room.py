"""Draws the sleep screen's scene into hmi/wallpapers: the sky, the city, the ledge in front, and the
plant in 13 positions side by side.
    docker run --rm --user $(id -u) -v $PWD/hmi:/app -v $PWD/design:/d:ro sara python3 /d/make_room.py
Everything else (sun, moon, cat, drinks, lights, train, clouds, record) is drawn by hmi/lofi.py.
"""
import math
import random
import sys

sys.path.insert(0, "/d")
import make_wallpapers as art  # noqa: E402
import numpy  # noqa: E402
import pygame  # noqa: E402
import look  # noqa: E402

W, H, Z = art.W, art.H, art.Z
LEDGE, TRACK = 648, 560  # where the ledge starts, and the metro line
PLANT = 250, 290  # the size of one picture of the plant; its stem is at (125, 215)


def wire(x):
    """The string of lights: how low it hangs at x."""
    for a, b, ya, yb, sag in ((-20, 452, 262, 286, 52), (452, 880, 286, 276, 48), (880, 1300, 276, 268, 46)):
        if a <= x <= b:
            t = (x - a) / (b - a)
            return ya + (yb - ya) * t + sag * 4 * t * (1 - t)
    return 280


def ledge(s, sill, dark, shine, near, lamp):
    r = random.Random(3)
    art.palm(s, near, 1196, LEDGE + 6, 190, 30), art.palm(s, near, 1246, LEDGE + 6, 140, -26)
    art.roofs(s, near, LEDGE + 6, 22, 26, 70, lamp and look.mix(near, lamp, .8))
    points = [(x * Z, wire(x) * Z) for x in range(-20, W + 20, 6)]
    for a, b in zip(points, points[1:]):
        look.stroke(s, look.mix(dark, near, .3), a, b, 2.2 * Z)
    for y in range(LEDGE * Z, H * Z):
        t = (y / Z - LEDGE) / (H - LEDGE)
        pygame.draw.line(s, look.mix(look.mix(sill, shine, .2), dark, min(1, t * 1.25)), (0, y), (W * Z, y))
    pygame.draw.rect(s, look.mix(sill, shine, .6), (0, LEDGE * Z, W * Z, 3 * Z))

    def box(x, y, w, h, color, radius=0):
        pygame.draw.rect(s, color, (round(x * Z), round(y * Z), round(w * Z), round(h * Z)), border_radius=round(radius * Z))
    body = look.mix(dark, sill, .25)
    # a money plant in a round pot
    pygame.draw.ellipse(s, body, (56 * Z, (LEDGE - 62) * Z, 108 * Z, 82 * Z))
    box(66, LEDGE - 66, 88, 14, body, 5), box(74, LEDGE + 8, 72, 10, body, 4)
    look.stroke(s, look.mix(body, shine, .5), (72 * Z, (LEDGE - 34) * Z), (76 * Z, (LEDGE - 8) * Z), 3 * Z)
    # books, for a glass to stand on
    for n, (x, w, color) in enumerate(((206, 176, (64, 116, 140)), (218, 150, (190, 104, 92)), (210, 164, (206, 170, 110)))):
        y = LEDGE - 4 - (n + 1) * 24 + 8
        color = look.mix(color, dark, .5)
        box(x, y, w, 23, color, 4), box(x + w - 9, y + 4, 9, 15, look.mix((240, 230, 210), dark, .42), 2)
        box(x + 16, y, 5, 23, look.mix(color, shine, .35)), box(x + 26, y, 2, 23, look.mix(color, shine, .35))
    # the mat the cat sleeps on
    box(420, LEDGE - 10, 260, 16, look.mix((150, 70, 84), dark, .45), 7)
    for x in range(436, 670, 22):
        box(x, LEDGE - 10, 6, 16, look.mix((226, 160, 90), dark, .4))


def plant(dark, shine, sway):
    """The money plant's leaves, leaning by sway, -1 to 1."""
    s, r = pygame.Surface((PLANT[0] * Z, PLANT[1] * Z), pygame.SRCALPHA), random.Random(3)
    leafy = look.mix(look.mix(dark, (60, 150, 100), .5), shine, .06)
    s.fill((*leafy, 0))
    for k, (turn, long) in enumerate(((-150, 92), (-128, 120), (-106, 142), (-88, 150), (-68, 136), (-48, 112), (-28, 84), (165, 70), (12, 66))):
        a = math.radians(turn)
        for n in range(1, 7):
            t = n / 6
            lean = sway * (15 + k % 3 * 5) * t * t
            px, py = 125 + math.cos(a) * long * t + lean, 215 + math.sin(a) * long * t + 26 * t * t + abs(lean) * .2
            leaf = pygame.Surface((38 * Z, 20 * Z), pygame.SRCALPHA)
            tone = look.mix(leafy, shine, r.random() * .22)
            leaf.fill((*tone, 0))
            pygame.draw.polygon(leaf, tone, [(0, 10 * Z), (10 * Z, 1 * Z), (24 * Z, 2 * Z), (38 * Z, 10 * Z), (24 * Z, 18 * Z), (10 * Z, 19 * Z)])
            leaf = pygame.transform.rotozoom(leaf, -turn + (52 if n % 2 else -52) - sway * 14 * t, .55 + .45 * (1 - t))
            s.blit(leaf, leaf.get_rect(center=(px * Z, py * Z)))
            if n > 1:
                look.stroke(s, leafy, (last[0] * Z, last[1] * Z), (px * Z, py * Z), 2.4 * Z)
            last = px, py
    return pygame.transform.smoothscale(s, PLANT)


def main():
    for name, (sky, _, far, near, sill, dark, shine) in art.SCENES.items():
        field = numpy.zeros((W, H, 3))
        field[:] = art.gradient([sky[0], look.mix(sky[0], sky[1], .8), sky[1], sky[2], sky[2]], H)[None]
        lamp = (255, 206, 120) if name in ("night", "dusk") else None
        if name == "night":
            def stars(s):
                r = random.Random(8)
                for _ in range(170):
                    pygame.draw.circle(s, look.mix((50, 84, 110), (225, 235, 240), r.random() ** 2),
                                       (r.randrange(W * Z), r.randrange(480 * Z)), r.choice((1.4, 1.8, 2.6)))
            art.layer(field, stars)
        art.save(field, name + "-sky")
        s = pygame.Surface((W * Z, H * Z), pygame.SRCALPHA)
        s.fill((*look.mix(sky[2], far, .6), 0))
        art.roofs(s, look.mix(sky[2], far, .6), 640, 11, 90, 190)
        art.temple(s, look.mix(sky[2], far, .75), 612, 560)
        art.roofs(s, far, 650, 5, 50, 112, lamp and look.mix(far, lamp, .55))
        color = look.mix(far, near, .6)  # the metro line
        pygame.draw.rect(s, color, (0, TRACK * Z, W * Z, 11 * Z))
        for x in range(40, W, 150):
            pygame.draw.rect(s, color, (x * Z, TRACK * Z, 14 * Z, 120 * Z))
            pygame.draw.polygon(s, color, [((x + d) * Z, y * Z) for d, y in ((-18, TRACK + 8), (32, TRACK + 8), (14, TRACK + 28), (0, TRACK + 28))])
        pygame.image.save(pygame.transform.smoothscale(s, (W, H)), "/app/wallpapers/%s-city.png" % name)
        front = pygame.Surface((W * Z, H * Z), pygame.SRCALPHA)
        front.fill((*near, 0))
        ledge(front, sill, dark, shine, near, lamp)
        pygame.image.save(pygame.transform.smoothscale(front, (W, H)), "/app/wallpapers/%s-ledge.png" % name)
        strip = pygame.Surface((PLANT[0] * 13, PLANT[1]), pygame.SRCALPHA)
        for n in range(13):
            strip.blit(plant(dark, shine, (n - 6) / 6), (n * PLANT[0], 0), special_flags=pygame.BLEND_RGBA_MAX)
        pygame.image.save(strip, "/app/wallpapers/%s-plant.png" % name)


main()
