"""The sleep screen's scene: rooftops, a passing metro, a sleeping cat, a drink and a record that turns.
The sun and the moon are where they are in the sky now, and most things answer a tap (Scene.touch).

Everything that moves is a small ready-made picture. Each step only repaints the places where one of
them changed, because the Pi is too slow to repaint the whole screen many times a second.
"""
import datetime
import math
import os
import random

import pygame

import look

W, H = look.SIZE
LEDGE, TRACK = 648, 560  # as in design/make_room.py
DISC, DISC_AT = 236, (1122, 634)
LABEL = 156  # the cover, where the edge of the record is 236
TURN = 32  # seconds for one turn of the record while music plays
FINE = 4
TONES = {  # cat, cloud, train and its windows, how strong the lights are
    "dawn": ((214, 140, 84), (255, 206, 186), (92, 66, 104), (255, 226, 190), 0.55),
    "day": ((224, 150, 76), (232, 246, 248), (24, 92, 120), (206, 236, 240), 0.3),
    "dusk": ((206, 122, 62), (214, 108, 112), (62, 32, 74), (255, 216, 130), 0.9),
    "night": ((172, 106, 58), (38, 76, 100), (12, 38, 58), (255, 214, 130), 1)}


def fine(w, h):
    return pygame.Surface((int(w * FINE), int(h * FINE)), pygame.SRCALPHA)


def smooth(big):
    return pygame.transform.smoothscale(big, (big.get_width() // FINE, big.get_height() // FINE))


def glow(size, color, strength):
    """A soft round light."""
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    s.fill((*color, 0))
    for n in range(size // 2, 0, -1):
        near = 1 - n / (size / 2)
        pygame.draw.circle(s, (*color, int(255 * strength * near ** 2)), (size // 2, size // 2), n)
    return s


def wire(x):
    for a, b, ya, yb, sag in ((-20, 452, 262, 286, 52), (452, 880, 286, 276, 48), (880, 1300, 276, 268, 46)):
        if a <= x <= b:
            t = (x - a) / (b - a)
            return ya + (yb - ya) * t + sag * 4 * t * (1 - t)
    return 280


def cat(color, breath, ear, face=None):
    """Asleep, head on its paws. breath: 0 to 1. ear: how far one ear is turned. face: None while it sleeps. Awake:
    eyes (open, wide, happy, wink, heart, cross, laugh), wide (how far they are open), mouth (smile, o, yawn, laugh, flat,
    tongue), look (where to), tilt (degrees), lift (the head, 0 to 1), blush, paw (None, or how far it waves, -1 to 1)."""
    s = fine(260, 150)
    f, dark, pale = FINE, look.mix(color, (30, 16, 20), .42), look.mix(color, (255, 244, 226), .55)
    up, face = 5 * breath, face or {}

    def oval(on, c, x, y, w, h):
        pygame.draw.ellipse(on, c, (round(x * f), round(y * f), max(1, round(w * f)), max(1, round(h * f))))
    oval(s, color, 62, 54 - up, 182, 94 + up)  # back
    oval(s, color, 150, 76 - up * .4, 100, 70 + up * .4)  # hip
    for n in range(4):  # stripes
        x = 122 + n * 27
        look.stroke(s, dark, (x * f, (57 - up + abs(n - 1.2) * 4) * f), ((x + 6) * f, (81 - up + abs(n - 1) * 4) * f), 7 * f)
    pygame.draw.arc(s, dark, (158 * f, (84 - up * .4) * f, 78 * f, 78 * f), 1.2, 3.0, 3 * f)
    oval(s, pale, 48, 126, 66, 20), oval(s, color, 176, 128, 62, 18)  # paws
    h, hx, hy = fine(120, 120), 60, 66  # the head, on its own so that it can tilt
    h.fill((*color, 0))

    def line(c, *points, w):
        for a, b in zip(points, points[1:]):
            look.stroke(h, c, (a[0] * f, a[1] * f), (b[0] * f, b[1] * f), w * f)
    eyes, wide, mouth = face.get("eyes"), face.get("wide", 1), face.get("mouth")
    for side in (-1, 1):  # ears
        lean = ear * 7 if side > 0 else 0
        flat = 9 if eyes == "cross" else -3 if eyes == "wide" else 0
        tip = hx + side * (27 + flat) + lean, hy - 47 + abs(lean) * .7 + flat
        pygame.draw.polygon(h, color, [(p[0] * f, p[1] * f) for p in ((hx + side * 36, hy - 12), tip, (hx + side * 7, hy - 29))])
        pygame.draw.polygon(h, look.mix(color, (240, 150, 150), .55), [(p[0] * f, p[1] * f) for p in (
            (hx + side * 29, hy - 19), (tip[0] - side * 2, tip[1] + 9), (hx + side * 14, hy - 27))])
    oval(h, color, hx - 42, hy - 34, 84, 68)
    for n in (-1, 0, 1):
        line(dark, (hx + n * 10, hy - 31 + abs(n) * 2), (hx + n * 8, hy - 20 + abs(n)), w=4)
    oval(h, pale, hx - 19, hy + 5, 38, 25)
    if face.get("blush"):
        for side in (-1, 1):
            oval(h, look.mix(color, (255, 96, 110), .5), hx + side * 31 - 8, hy + 6, 16, 9)
    dx, dy = face.get("look", (0, 0))
    for side in (-1, 1):
        x, y = hx + side * 20, hy - 2
        kind = "happy" if eyes == "wink" and side > 0 else "open" if eyes == "wink" else eyes
        if kind in ("open", "wide", "cross") and wide > 0:
            size = 12.5 if kind == "wide" else 10
            tall = size * .95 * wide
            oval(h, (206, 224, 120), x - size, y - tall, 2 * size, 2 * tall)
            pupil = 3.4 if kind == "wide" else 3.6 if kind == "cross" else 4.6
            oval(h, (24, 18, 22), x + dx - pupil, y + (dy - pupil * 1.7) * wide, 2 * pupil, pupil * 3.4 * wide)
            oval(h, (255, 255, 255), x + dx, y + (dy - pupil * 1.2) * wide, 3.8, 3.8 * wide)
            if kind == "cross":  # the lids come down to the nose
                pygame.draw.polygon(h, color, [(a * f, b * f) for a, b in ((x - side * 13, y - 12), (x + side * 13, y - 14), (x + side * 13, y - 7), (x - side * 13, y + 1))])
                line(dark, (x + side * 11, y - 8), (x - side * 11, y), w=3)
        elif kind == "heart":
            shape = heart(24, (244, 62, 92), 255, False)
            h.blit(shape, shape.get_rect(center=(x * f, y * f)))
        elif kind == "laugh":
            line(dark, (x + side * 8, y - 7), (x - side * 6, y), (x + side * 8, y + 7), w=3.2)
        elif kind == "happy":
            pygame.draw.arc(h, dark, ((x - 10) * f, (y - 7) * f, 20 * f, 18 * f), .25, math.pi - .25, round(3.4 * f))
        else:
            pygame.draw.arc(h, dark, ((x - 10) * f, (y - 8) * f, 20 * f, 15 * f), math.pi + .3, math.tau - .3, 3 * f)
        for d in (0, 6):
            line(pale, (hx + side * 21, hy + 12 + d), (hx + side * 46, hy + 8 + d * 2), w=1.2)
    inside, tongue = (112, 36, 48), (240, 128, 138)
    if mouth in ("smile", "tongue", "flat"):
        if mouth == "tongue":
            oval(h, tongue, hx - 1, hy + 15, 9, 13)
        if mouth == "flat":
            line(dark, (hx - 7, hy + 20), (hx, hy + 17), (hx + 7, hy + 20), w=2.4)
        else:
            for side in (-1, 1):
                pygame.draw.arc(h, dark, ((hx + side * 5.5 - 6) * f, (hy + 9) * f, 12 * f, 11 * f), math.pi, math.tau, round(2.4 * f))
    elif mouth:
        w, high = {"o": (9, 11), "laugh": (24, 17), "yawn": (24, 27)}[mouth]
        if mouth == "laugh":
            pygame.draw.ellipse(h, inside, ((hx - w / 2) * f, (hy + 12 - high * .7) * f, w * f, high * 1.7 * f))
            pygame.draw.rect(h, pale, ((hx - w / 2 - 1) * f, (hy + 4) * f, (w + 2) * f, 9 * f))
            oval(h, tongue, hx - 6, hy + 19, 12, 8)
        else:
            oval(h, inside, hx - w / 2, hy + 12, w, high)
            if mouth == "yawn":
                oval(h, tongue, hx - 7, hy + 26, 14, 11)
                for side in (-1, 1):
                    pygame.draw.polygon(h, (255, 252, 244), [((hx + side * a) * f, (hy + b) * f) for a, b in ((9, 15), (4, 14), (6.5, 21))])
    pygame.draw.polygon(h, (226, 128, 128), [((hx + a) * f, (hy + b) * f) for a, b in ((-5, 6), (5, 6), (0, 12))])
    if face.get("tilt"):
        h = pygame.transform.rotozoom(h, face["tilt"], 1)
    s.blit(h, h.get_rect(center=(62 * f, (102 - 22 * face.get("lift", 0) - up * .3 - 6) * f)))
    if face.get("paw") is not None:  # one paw waves beside the head
        a = math.radians(-74 + 20 * face["paw"])
        end = 116 + 48 * math.cos(a), 124 + 48 * math.sin(a)
        for c, w in ((dark, 23), (color, 19)):
            look.stroke(s, c, (116 * f, 124 * f), (end[0] * f, end[1] * f), w * f)
        oval(s, pale, end[0] - 10, end[1] - 10, 20, 19)
        for n in (-1, 0, 1):
            oval(s, (226, 128, 128), end[0] + n * 5.5 - 2, end[1] - 6 + abs(n) * 1.5, 4, 4)
        oval(s, (226, 128, 128), end[0] - 4, end[1], 8, 6)
    return smooth(s)


def tail(color, sway):
    """Hangs over the ledge; only its end swings."""
    s, last = fine(120, 130), None
    dark = look.mix(color, (30, 16, 20), .42)
    for n in range(25):
        t = n / 24
        x, y = 44 + 26 * math.sin(t * 1.9) + sway * 34 * t * t, 12 + 92 * t - 16 * max(0, t - .72) * abs(sway)
        if last:
            look.stroke(s, dark if n in (12, 13, 17, 18, 22, 23, 24) else color, (last[0] * FINE, last[1] * FINE), (x * FINE, y * FINE), (20 - 6 * t) * FINE)
        last = x, y
    return smooth(s)


def cloud(color, seed, wide):
    r, s = random.Random(seed), fine(wide, 74)
    for n in range(9):
        t = n / 8
        size = (18 + 34 * math.sin(t * math.pi)) * r.uniform(.8, 1.15)
        pygame.draw.circle(s, color, ((size / 2 + 8 + t * (wide - size - 16)) * FINE, (60 - size * .42) * FINE), size * .5 * FINE)
    pygame.draw.rect(s, color, (14 * FINE, 46 * FINE, (wide - 28) * FINE, 16 * FINE), border_radius=8 * FINE)
    s = smooth(s)
    s.set_alpha(92)
    return s


def train(color, windows):
    s = fine(520, 30)
    for n in range(4):
        x = n * 130
        pygame.draw.rect(s, look.mix(color, (255, 255, 255), .14), ((x + 1) * FINE, 2 * FINE, 127 * FINE, 24 * FINE), border_radius=6 * FINE)
        pygame.draw.rect(s, look.ACCENT, ((x + 1) * FINE, 20 * FINE, 127 * FINE, 2 * FINE))
        for d in range(5):
            pygame.draw.rect(s, windows, ((x + 10 + d * 23) * FINE, 7 * FINE, 16 * FINE, 9 * FINE), border_radius=2 * FINE)
    return smooth(s)


def heart(size, color, alpha, small=True):
    s = fine(size, size)
    u = size * FINE / 20
    s.fill((*color, 0))
    for x in (6.2, 13.8):
        pygame.draw.circle(s, color, (x * u, 7 * u), 4.9 * u)
    pygame.draw.polygon(s, color, [(1.8 * u, 9.2 * u), (18.2 * u, 9.2 * u), (10 * u, 18.6 * u)])
    pygame.draw.rect(s, color, (6 * u, 6 * u, 8 * u, 5 * u))
    if not small:
        return s
    s = smooth(s)
    s.set_alpha(alpha)
    return s


def note(color, alpha):
    """A note of music."""
    s = fine(26, 32)
    s.fill((*color, 0))
    look.stroke(s, color, (13 * FINE, 24 * FINE), (13 * FINE, 5 * FINE), 2.6 * FINE)
    look.stroke(s, color, (13 * FINE, 5 * FINE), (21 * FINE, 11 * FINE), 4 * FINE)
    pygame.draw.ellipse(s, color, (3 * FINE, 20 * FINE, 11.5 * FINE, 8.5 * FINE))
    s = smooth(s)
    s.set_alpha(alpha)
    return s


def cross():
    """The mark of a cat that has had enough."""
    s = fine(34, 34)
    for turn in range(4):
        a = math.radians(45 + 90 * turn)
        x, y = 17 + 8 * math.cos(a), 17 + 8 * math.sin(a)
        for side in (-1, 1):
            b = a + side * 1.0
            look.stroke(s, (255, 92, 84), (x * FINE, y * FINE), ((x + 7 * math.cos(b)) * FINE, (y + 7 * math.sin(b)) * FINE), 3.6 * FINE)
    return smooth(s)


def dream():
    """A thought: a fish."""
    s = fine(118, 92)
    white, blue = (255, 246, 232), (92, 158, 190)
    for x, y, w, h in ((14, 6, 100, 54), (8, 16, 44, 40), (22, 62, 15, 13), (10, 78, 9, 8)):
        pygame.draw.ellipse(s, white, (x * FINE, y * FINE, w * FINE, h * FINE))
    pygame.draw.polygon(s, blue, [(x * FINE, y * FINE) for x, y in ((80, 33), (97, 21), (93, 33), (97, 45))])
    pygame.draw.ellipse(s, blue, (36 * FINE, 21 * FINE, 48 * FINE, 24 * FINE))
    pygame.draw.circle(s, white, (46 * FINE, 31 * FINE), 3 * FINE), pygame.draw.circle(s, (30, 30, 40), (46 * FINE, 31 * FINE), 1.7 * FINE)
    for x in (58, 66, 74):
        pygame.draw.arc(s, look.mix(blue, white, .45), ((x - 6) * FINE, 26 * FINE, 9 * FINE, 14 * FINE), -1.3, 1.3, 2 * FINE)
    return smooth(s)


def butterfly(color, open_):
    s = fine(34, 30)
    for side in (-1, 1):
        for y, w, h, c in ((4, 14, 15, color), (15, 10, 11, look.mix(color, (255, 255, 255), .3))):
            wide = w * open_
            pygame.draw.ellipse(s, c, ((17 + (side * wide / 2) - wide / 2) * FINE, y * FINE, max(1.5, wide) * FINE, h * FINE))
    look.stroke(s, (40, 26, 34), (17 * FINE, 7 * FINE), (17 * FINE, 23 * FINE), 2.4 * FINE)
    return smooth(s)


def falling_leaf(color, turn):
    s = fine(22, 22)
    a = math.radians(turn)
    points = [(11 + (x * math.cos(a) - y * math.sin(a)), 11 + (x * math.sin(a) + y * math.cos(a))) for x, y in
              ((-9, 0), (-4, -4), (3, -4), (9, 0), (3, 4), (-4, 4))]
    pygame.draw.polygon(s, color, [(x * FINE, y * FINE) for x, y in points])
    return smooth(s)


def glint(size, alpha):
    """A small four-pointed sparkle."""
    s = fine(size, size)
    m, u = size * FINE / 2, size * FINE / 2
    pygame.draw.polygon(s, (255, 250, 230), [(m, 0), (m + u * .16, m - u * .16), (2 * m, m), (m + u * .16, m + u * .16),
                                              (m, 2 * m), (m - u * .16, m + u * .16), (0, m), (m - u * .16, m - u * .16)])
    s = smooth(s)
    s.set_alpha(alpha)
    return s


def shooting(alpha):
    s = pygame.Surface((150, 70), pygame.SRCALPHA)
    s.fill((255, 255, 255, 0))
    for n in range(30):
        t = n / 30
        pygame.draw.circle(s, (240, 246, 255, int(alpha * t ** 2)), (int(4 + 138 * t), int(4 + 58 * t)), 1 + int(2 * t))
    return s


def flame(n):
    """A candle's flame, one of eight pictures."""
    s, lean = fine(20, 34), math.sin(n / 8 * math.tau) * 2.4
    high = 21 + 3 * math.sin(n / 8 * math.tau * 2 + 1)
    for color, wide, part in (((255, 150, 50), 6.4, 1), ((255, 206, 96), 4.6, .76), ((255, 246, 214), 2.6, .46)):
        tip = (10 + lean * part, 31 - high * part)
        pygame.draw.circle(s, color, (10 * FINE, (31 - wide) * FINE), wide * FINE)
        pygame.draw.polygon(s, color, [((10 - wide) * FINE, (30.4 - wide) * FINE), (tip[0] * FINE, tip[1] * FINE), ((10 + wide) * FINE, (30.4 - wide) * FINE)])
    return smooth(s)


def wax():
    """The candle under the flame."""
    s = fine(30, 30)
    pygame.draw.rect(s, (246, 232, 206), (9 * FINE, 2 * FINE, 12 * FINE, 25 * FINE), border_radius=2 * FINE)
    pygame.draw.rect(s, (255, 214, 150), (9 * FINE, 2 * FINE, 12 * FINE, 7 * FINE), border_radius=2 * FINE)
    pygame.draw.ellipse(s, (176, 128, 62), (2 * FINE, 24 * FINE, 26 * FINE, 6 * FINE))
    return smooth(s)


# ---- what stands on the books. Each is drawn at one moment of its movement, k of LOOP ----
LOOP = 16
CUP, FOOT = (130, 140), (65, 137)  # the size of the picture, and where the glass stands in it
WARM_DRINKS = ["chai", "coffee"]
EVENING_DRINKS = ["whisky", "red wine", "beer", "champagne", "martini", "mojito", "sunset"]
CLEAR, RIM, SHINE = (226, 240, 248, 46), (240, 248, 252, 150), (255, 255, 255, 120)


def drink(name, k):
    s, f, t = fine(*CUP), FINE, k / LOOP * math.tau
    s.fill((255, 255, 255, 0))
    cx, foot = FOOT

    def poly(color, *points):
        pygame.draw.polygon(s, color, [(x * f, y * f) for x, y in points])

    def oval(color, x, y, w, h, line=0):
        pygame.draw.ellipse(s, color, (round((x - w / 2) * f), round((y - h / 2) * f), round(w * f), round(h * f)), int(line * f))

    def line(color, *points, w=1.6):
        for a, b in zip(points, points[1:]):
            look.stroke(s, color, (a[0] * f, a[1] * f), (b[0] * f, b[1] * f), w * f)

    def glass(top, wide, low, deep, color, level, tilt=0.0, back=None):
        """A straight glass from y=top to the foot, filled from y=level. back: a second colour, for the bottom."""
        def edge(y):
            part = (y - top) / (low - top)
            return wide / 2 + (deep - wide) / 2 * part
        poly(CLEAR, (cx - wide / 2, top), (cx + wide / 2, top), (cx + deep / 2, foot), (cx - deep / 2, foot))
        steps = 14 if back else 1
        for n in range(steps):
            a, b = level + (low - 5 - level) * n / steps, level + (low - 5 - level) * (n + 1) / steps
            shade = look.mix(color[:3], back, n / (steps - 1)) + (color[3],) if back else color
            up = tilt if n == 0 else 0
            poly(shade, (cx - edge(a) + 2.5, a - up), (cx + edge(a) - 2.5, a + up), (cx + edge(b) - 2.5, b + .3), (cx - edge(b) + 2.5, b + .3))
        line(RIM, (cx - wide / 2, top), (cx - deep / 2, foot - 1), (cx + deep / 2, foot - 1), (cx + wide / 2, top))
        oval(RIM, cx, top, wide, 5, 1.2)
        line(SHINE, (cx - wide / 2 + 6, top + 8), (cx - deep / 2 + 6, low - 12), w=2.4)
        return edge

    def bubbles(places, top, low, color=(255, 252, 232, 190)):
        for n, (x, size) in enumerate(places):
            part = (k / LOOP + n * .37) % 1
            oval(color, x + 1.4 * math.sin(part * 9 + n), low - (low - top) * part, size, size)

    def stem(top, wide):
        line(RIM, (cx, top), (cx, foot - 3), w=2.6)
        oval((236, 246, 250, 120), cx, foot - 2.5, wide, 6), oval(RIM, cx, foot - 2.5, wide, 6, 1.2)

    def bowl(top, wide, high, color, level, tilt):
        """A round wine glass: the lower part of an ellipse, cut open at the top."""
        def side(y):
            return wide / 2 * math.sqrt(max(0, 1 - ((y - (top + high * .38)) / (high * .62)) ** 2))
        ys = [top + high * n / 24 for n in range(25)]
        poly(CLEAR, *[(cx - side(y), y) for y in ys], *[(cx + side(y), y) for y in reversed(ys)])
        wet = [y for y in ys if y > level]
        poly(color, (cx - side(level - tilt) + 2, level - tilt), *[(cx - max(0, side(y) - 2), y) for y in wet],
             *[(cx + max(0, side(y) - 2), y) for y in reversed(wet)], (cx + side(level + tilt) - 2, level + tilt))
        poly(look.mix(color[:3], (255, 255, 255), .3) + (color[3],), (cx - side(level) + 2, level - tilt), (cx + side(level) - 2, level + tilt),
             (cx + side(level) - 3, level + tilt + 2.2), (cx - side(level) + 3, level - tilt + 2.2))
        line(RIM, *[(cx - side(y), y) for y in ys]), line(RIM, *[(cx + side(y), y) for y in ys])
        oval(RIM, cx, top, side(top) * 2, 4.5, 1.2)
        line(SHINE, *[(cx - side(y) + 7, y) for y in ys[5:15]], w=2.4)
    if name == "chai":  # a small ribbed glass, as at a tea stall
        poly((206, 122, 58, 255), (cx - 22, 93), (cx + 22, 93), (cx + 17, foot), (cx - 17, foot))
        poly((236, 190, 140, 255), (cx - 22.5, 89 + math.sin(t)), (cx + 22.5, 89 - math.sin(t)), (cx + 22, 95), (cx - 22, 95))
        poly((236, 244, 248, 70), (cx - 25, 78), (cx + 25, 78), (cx + 22.5, 91), (cx - 22.5, 91))
        for n in range(5):
            line((246, 196, 140, 150), (cx - 16 + n * 8, 98), (cx - 13 + n * 6.5, foot - 4), w=1.8)
        line(RIM, (cx - 25, 78), (cx - 17, foot - 1), (cx + 17, foot - 1), (cx + 25, 78)), oval(RIM, cx, 78, 50, 5, 1.2)
    elif name == "coffee":  # a round mug
        mug, dark = (92, 148, 158), (62, 108, 120)
        pygame.draw.ellipse(s, mug, ((cx + 14) * f, 92 * f, 30 * f, 30 * f), int(6 * f))
        pygame.draw.rect(s, mug, ((cx - 29) * f, 84 * f, 58 * f, (foot - 84) * f), border_bottom_left_radius=18 * f, border_bottom_right_radius=18 * f)
        pygame.draw.rect(s, dark, ((cx - 29) * f, 108 * f, 58 * f, 8 * f))
        oval(look.mix(mug, (255, 255, 255), .25), cx, 84, 58, 13), oval((92, 54, 34), cx, 84.5, 50, 9.5)
        for n in range(3):  # the milk turns slowly
            a = t / 1 + n * math.tau / 3
            oval((236, 208, 170), cx + 12 * math.cos(a), 84.5 + 2.2 * math.sin(a), 11, 3)
        oval((236, 208, 170), cx, 84.5, 13, 3.4), line(SHINE, (cx - 22, 92), (cx - 21, 118), w=3)
    elif name == "whisky":
        glass(78, 60, foot - 3, 54, (206, 116, 34, 225), 104 + .6 * math.sin(t), 1.3 * math.sin(t))
        for x, y, size, late in ((-11, 104, 19, 0), (10, 107, 17, 1.7)):  # ice
            a = math.radians(14 * math.sin(t + late)) + late
            corners = [(cx + x + size * .7 * math.cos(a + q * math.pi / 2 + .78), y + 1.4 * math.sin(t + late) + size * .7 * math.sin(a + q * math.pi / 2 + .78))
                       for q in range(4)]
            poly((255, 236, 206, 150), *corners), line((255, 250, 240, 200), *corners, corners[0], w=1.2)
        poly((250, 170, 70, 235), (cx - 25, foot - 12), (cx + 25, foot - 12), (cx + 24, foot - 7), (cx - 24, foot - 7))
    elif name == "red wine":
        stem(100, 40), bowl(36, 54, 66, (150, 22, 52, 240), 70, 4.2 * math.sin(t))
    elif name == "beer":
        pygame.draw.ellipse(s, (240, 248, 252, 130), ((cx + 15) * f, 82 * f, 30 * f, 38 * f), int(5 * f))
        glass(66, 56, foot - 2, 54, (240, 168, 38, 240), 76)
        bubbles([(cx - 17, 3), (cx - 7, 2.4), (cx + 2, 3.2), (cx + 10, 2.4), (cx + 18, 2.8)], 80, foot - 10)
        for n, x in enumerate((-23, -13, -2, 9, 20)):
            oval((255, 250, 236), cx + x, 67 + .9 * math.sin(t + n * 1.4), 17, 17)
        pygame.draw.rect(s, (255, 250, 236), ((cx - 26) * f, 66 * f, 52 * f, 13 * f))
        oval((255, 250, 236), cx - 22, 79 + 1.2 * math.sin(t), 9, 13)
        for x in (-14, 0, 14):
            line((255, 222, 130, 130), (cx + x, 86), (cx + x, foot - 9), w=2.4)
    elif name == "champagne":
        stem(104, 34)
        shape = [(12.5, 32), (13, 56), (11.5, 78), (7, 96), (1.5, 105)]
        poly(CLEAR, *[(cx - w, y) for w, y in shape], *[(cx + w, y) for w, y in reversed(shape)])
        full = [(11.4, 48), (11.2, 58), (9.8, 78), (5.4, 95), (.6, 102)]
        poly((244, 206, 110, 235), *[(cx - w, y) for w, y in full], *[(cx + w, y) for w, y in reversed(full)])
        bubbles([(cx - 5, 2.4), (cx, 2.2), (cx + 4.5, 2.6), (cx - 1, 2.8), (cx + 2, 2), (cx - 3, 2)], 49, 98)
        line((255, 250, 226, 230), (cx - 11, 48), (cx + 11, 48), w=2.4)
        line(RIM, *[(cx - w, y) for w, y in shape]), line(RIM, *[(cx + w, y) for w, y in shape]), oval(RIM, cx, 32, 25, 4, 1.2)
        line(SHINE, (cx - 8.5, 40), (cx - 8, 70), w=2)
    elif name == "martini":
        stem(88, 42)
        tilt = 1.5 * math.sin(t)
        poly(CLEAR, (cx - 37, 46), (cx + 37, 46), (cx, 90)), poly((214, 232, 190, 200), (cx - 29, 55 - tilt), (cx + 29, 55 + tilt), (cx, 88))
        end = cx + 17 + 2 * math.sin(t), 36
        line((226, 200, 150), (cx - 11, 70), end, w=2)
        for part in (.16, .48):
            x, y = cx - 11 + (end[0] - cx + 11) * part, 70 + (end[1] - 70) * part
            oval((124, 158, 62), x, y, 12, 10), oval((206, 70, 52), x + 3, y - 1, 3.6, 3.6)
        line(RIM, (cx - 37, 46), (cx, 90), (cx + 37, 46)), oval(RIM, cx, 46, 74, 6, 1.2), line(SHINE, (cx - 27, 52), (cx - 12, 70), w=2.2)
    else:  # two long drinks
        mojito = name == "mojito"
        line((236, 110, 96) if not mojito else (246, 246, 240), (cx + 6, foot - 14), (cx + 19, 40 + math.sin(t)), w=4)
        glass(58, 48, foot - 2, 44, (206, 230, 158, 200) if mojito else (252, 184, 64, 240), 68, .8 * math.sin(t), None if mojito else (214, 44, 62))
        for x, y, late in ((-10, 78, 0), (8, 84, 2), (-6, 98, 4)):
            a = late + .16 * math.sin(t + late)
            corners = [(cx + x + 10 * math.cos(a + q * math.pi / 2), y + 1.2 * math.sin(t + late) + 10 * math.sin(a + q * math.pi / 2)) for q in range(4)]
            poly((255, 255, 255, 110), *corners), line((255, 255, 255, 170), *corners, corners[0], w=1)
        bubbles([(cx - 12, 2.4), (cx + 2, 2), (cx + 12, 2.6)], 72, foot - 10)
        color, inner = ((126, 190, 70), (214, 236, 150)) if mojito else ((244, 140, 40), (255, 206, 110))
        oval(color, cx - 23, 57, 26, 26), oval(inner, cx - 23, 57, 20, 20)  # a slice on the rim
        for n in range(6):
            a = n * math.pi / 3
            line(color, (cx - 23, 57), (cx - 23 + 9.5 * math.cos(a), 57 + 9.5 * math.sin(a)), w=1.3)
        if mojito:
            for n, turn in enumerate((-150, -100, -55)):
                a = math.radians(turn + 5 * math.sin(t + n))
                tip, wide = (cx + 2 + 23 * math.cos(a), 62 + 23 * math.sin(a)), 7
                mid = cx + 2 + 12 * math.cos(a), 62 + 12 * math.sin(a)
                poly(((70, 152, 82), (92, 176, 98), (58, 136, 74))[n], (cx + 2, 62), (mid[0] - wide * math.sin(a), mid[1] + wide * math.cos(a)), tip,
                     (mid[0] + wide * math.sin(a), mid[1] - wide * math.cos(a)))
        else:
            oval((206, 34, 52), cx + 2, 60 + .7 * math.sin(t), 11, 11), line((90, 130, 60), (cx + 3, 55), (cx + 10, 45), w=1.6)
    return smooth(s)


def bird(color, up):
    s = fine(26, 18)
    for side in (-1, 1):
        look.stroke(s, color, (13 * FINE, 9 * FINE), ((13 + side * 11) * FINE, (9 - up) * FINE), 2.2 * FINE)
    return smooth(s)


def platter(size=DISC):
    """The black record with its grooves. They are round, so only the cover has to turn."""
    n = size * 2
    s, mid = pygame.Surface((n, n), pygame.SRCALPHA), n // 2
    u = n / 472
    pygame.draw.circle(s, (14, 16, 22), (mid, mid), mid - 2)
    for r in range(int((LABEL + 8) * u), int(230 * u), max(2, int(6 * u))):
        pygame.draw.circle(s, (30, 34, 43), (mid, mid), r, 2)
    pygame.draw.circle(s, (14, 16, 22), (mid, mid), int((LABEL + 5) * u))
    return pygame.transform.smoothscale(s, (size, size))


def label(cover, size=DISC):
    """The cover in the middle of the record, at twice its size."""
    u = size * 2 / 472
    r, mid = int(LABEL * u), int((LABEL + 5) * u)
    face = pygame.Surface((2 * r, 2 * r), pygame.SRCALPHA)
    pygame.draw.circle(face, (255, 255, 255), (r, r), r)
    if cover:
        picture = pygame.transform.smoothscale(cover, (2 * r, 2 * r)).convert_alpha()
    else:
        picture = pygame.Surface((2 * r, 2 * r), pygame.SRCALPHA)
        picture.fill(look.ACCENT)
        logo = look.mark(int(r * 1.25), look.ON_ACCENT, look.ACCENT)
        picture.blit(logo, logo.get_rect(center=(r, int(r * .92))))
    face.blit(picture, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
    s = pygame.Surface((2 * mid, 2 * mid), pygame.SRCALPHA)
    pygame.draw.circle(s, (14, 16, 22), (mid, mid), mid)
    s.blit(face, (mid - r, mid - r))
    pygame.draw.circle(s, (14, 16, 22), (mid, mid), r + 1, max(2, int(5 * u)))
    if cover:
        pygame.draw.circle(s, (14, 16, 22), (mid, mid), int(11 * u))
        pygame.draw.circle(s, (190, 200, 206), (mid, mid), int(5 * u))
    return s


def turned(face, degrees):
    """The label at exactly this angle and its real size, always in a picture of the same size."""
    image, n = pygame.transform.rotozoom(face, -degrees, .5), face.get_width() // 2
    return image.subsurface(image.get_rect().clip(pygame.Rect((image.get_width() - n) // 2, (image.get_height() - n) // 2, n, n)))


class Spin:
    """How far the record has turned. A picture that comes late slows it for a moment, and never makes it jump.
    It runs out when the music stops, and then stands still."""

    def __init__(self):
        self.degrees, self.at, self.step, self.speed = 0, None, .08, 0

    def on(self, now, playing):
        gone = min(.3, max(0, now - self.at)) if self.at is not None else 0
        self.at = now
        self.step += (gone - self.step) * .12
        self.speed += ((360 / TURN if playing else 0) - self.speed) * min(1, self.step * 2)  # gathers speed, runs out
        if not playing and self.speed < .2:
            self.speed = 0
        self.degrees = (self.degrees + self.step * self.speed) % 360
        return self.degrees


def sheen(size=DISC):
    """The light on the record. It stays where it is while the record turns."""
    n = size * 2
    s, mid = pygame.Surface((n, n), pygame.SRCALPHA), n // 2
    s.fill((255, 255, 255, 0))
    for turn in (-52, 128):
        for spread, strength in ((17, 7), (11, 9), (6, 11)):
            layer = pygame.Surface((n, n), pygame.SRCALPHA)
            edge = [(mid + (mid - 5) * math.cos(math.radians(turn + d)), mid + (mid - 5) * math.sin(math.radians(turn + d)))
                    for d in range(-spread, spread + 1)]
            pygame.draw.polygon(layer, (255, 255, 255, strength), [(mid, mid)] + edge)
            s.blit(layer, (0, 0))
    hole = int((LABEL + 4) * n / 472)
    pygame.draw.circle(s, (255, 255, 255, 0), (mid, mid), hole)
    return pygame.transform.smoothscale(s, (size, size))


# ---- the sun and the moon ----
RISE, SET = 6.4, 18.3  # hours, when the weather service has not told them
PLACES = {"dawn": .12, "day": .5, "dusk": .9, "night": .5}  # for a time of day chosen by hand


def hours(at):
    return at.hour + at.minute / 60


def scene_now(at, sun=None):
    """The time of day outside. sun: the hours of sunrise and sunset."""
    (rise, down), now = sun or (RISE, SET), hours(at)
    return "dawn" if rise - .8 <= now < rise + 1.5 else "day" if rise + 1.5 <= now < down - 1.5 else "dusk" if down - 1.5 <= now < down + .7 else "night"


def sky_place(scene, at, sun=None):
    """How far the sun (at night the moon) is on its way: 0 as it rises, 1 as it sets."""
    (rise, down), now = sun or (RISE, SET), hours(at)
    if scene != scene_now(at, sun):
        return PLACES[scene]
    if scene == "night":
        now += 24 if now < down else 0
        return (now - down) / (24 - down + rise)
    return (now - rise) / (down - rise)


def on_arc(part):
    """Left to right, highest in the middle; before it rises and after it sets it is behind the roofs."""
    part = round(part * 180) / 180  # a step every four minutes: the whole screen is painted for it
    return int(236 + 736 * part), int(556 - 178 * math.sin(math.pi * part))


def moon_phase(at):
    """0 is the new moon, 0.5 the full moon."""
    known = datetime.datetime(2000, 1, 6, 18, 14)  # a new moon
    return (at - known).total_seconds() / 86400 / 29.530589 % 1


def moon(size, phase, sky):
    """The moon as it looks tonight; its dark part is only just seen."""
    n = size * FINE
    s, r = pygame.Surface((n, n), pygame.SRCALPHA), n / 2 - 2
    light = (238, 240, 224)
    pygame.draw.circle(s, look.mix(sky, light, .14), (n // 2, n // 2), r)
    lit, turn = [], math.cos(phase * math.tau)
    side = 1 if phase < .5 else -1  # growing: the right side is lit
    for k in range(41):  # the round edge, then back along the shadow's edge
        a = -math.pi / 2 + math.pi * k / 40
        lit.append((n / 2 + side * r * math.cos(a), n / 2 + r * math.sin(a)))
    for k in range(41):
        a = math.pi / 2 - math.pi * k / 40
        lit.append((n / 2 + side * turn * r * math.cos(a), n / 2 + r * math.sin(a)))
    pygame.draw.polygon(s, light, lit)
    shadow = pygame.Surface((n, n), pygame.SRCALPHA)
    for x, y, w in ((.36, .58, .17), (.62, .36, .12), (.58, .7, .09), (.4, .3, .08)):
        pygame.draw.circle(shadow, (120, 136, 140, 60), (x * n, y * n), w * n / 1.4)
    mask = pygame.mask.from_surface(s, 0).to_surface(setcolor=(255, 255, 255, 255), unsetcolor=(0, 0, 0, 0))
    shadow.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
    s.blit(shadow, (0, 0))
    return smooth(s)


LIGHT = {"dawn": (52, (255, 222, 170), (255, 190, 140)), "day": (42, (255, 240, 190), (255, 246, 214)),
         "dusk": (62, (255, 206, 104), (255, 160, 80)), "night": (44, (238, 240, 224), (130, 170, 190))}
halos = {}


def backdrop(name, at, sun=None):
    """The sky with the sun or the moon in its place, and the city in front of it."""
    s = look.wallpaper(name + "-sky").copy()
    size, color, halo = LIGHT[name]
    x, y = on_arc(sky_place(name, at, sun))
    if name not in halos:
        halos.clear()
        halos[name] = glow(900, halo, .5), glow(300, halo, .55)
    for soft in halos[name]:
        s.blit(soft, soft.get_rect(center=(x, y)))
    if name == "night":
        body = moon(size * 2, moon_phase(at), s.get_at((x, max(0, y - 60)))[:3])
    else:
        body = fine(size * 2, size * 2)
        pygame.draw.circle(body, color, (size * FINE, size * FINE), size * FINE)
        body = smooth(body)
    s.blit(body, body.get_rect(center=(x, y)))
    s.blit(look.wallpaper(name + "-city", alpha=True), (0, 0))
    return s


CAT, PLANT_AT, BOOKS, STAND = (424, LEDGE - 146), (-15, LEDGE - 277), (206, LEDGE - 68, 176, 72), (278, LEDGE - 67)


class Scene:
    def __init__(self, name, font):
        self.name, self.font = name, font
        self.view, self.placed = None, None
        self.ledge = look.wallpaper(name + "-ledge", alpha=True)
        fur, sky, metal, windows, self.power = TONES[name]
        self.cats = [cat(fur, n / 7, 0) for n in range(8)]
        self.ears = [cat(fur, .3, n / 3) for n in range(1, 4)]
        self.fur, self.awake = fur, {}
        self.tails = [tail(fur, (n - 8) / 8) for n in range(17)]
        strip = look.wallpaper(name + "-plant", alpha=True)
        self.leaves = [strip.subsurface((n * 250, 0, 250, 290)) for n in range(13)]
        self.clouds = [cloud(sky, n, w) for n, w in enumerate((300, 210, 260))]
        self.train = train(metal, windows)
        self.back_train = pygame.transform.flip(self.train, True, False)
        self.birds = [bird(look.mix(metal, (0, 0, 0), .2), up) for up in (7, 3, -2, 3)]
        self.steam = [glow(26 + 4 * n, (255, 246, 232), .30 * math.sin((n + .7) / 8.4 * math.pi)) for n in range(8)]
        warm = (255, 196, 96)
        self.bulbs = []
        for level in range(6):
            s = glow(54, warm, min(1, self.power * (.15 + .17 * level)))
            pygame.draw.circle(s, look.mix((150, 104, 52), (255, 236, 184), level / 5), (27, 27), 4)
            self.bulbs.append(s)
        s = glow(54, (255, 226, 150), 1)  # a bulb the ripple is passing
        pygame.draw.circle(s, (255, 250, 230), (27, 27), 5)
        self.bulbs.append(s)
        self.stars = [glow(12, (240, 246, 255), .2 * n) for n in range(6)]
        r = random.Random(12)
        self.star_places = [(r.randrange(W), r.randrange(300, 460), r.uniform(.5, 1.4), r.random() * 6) for _ in range(16)]
        drop = pygame.Surface((8, 30), pygame.SRCALPHA)
        pygame.draw.line(drop, (206, 226, 240, 96), (6, 0), (1, 29), 2)
        self.drop = drop
        self.drops = [(r.randrange(W), r.uniform(560, 760), r.random() * 400) for _ in range(34)]
        self.zed = [self.letter("z", n) for n in range(6)]
        self.sheen, self.platter, self.cover, self.label = sheen(), platter(), None, None
        self.front, self.shown = None, {}
        self.spin, self.still = Spin(), (None, 0, None)  # still: the label as it was last turned
        self.cups, self.poured, self.kind, self.skip, self.half = {}, -99, None, 0, None
        self.hearts = [heart(16 + 2 * n, (255, 120, 140), int(235 * (1 - n / 7))) for n in range(6)]
        self.glints = [glint(10 + 4 * n, 90 + 40 * n) for n in range(5)]
        self.wax, self.flames = wax(), [flame(n) for n in range(8)]
        self.candle = [glow(150, (255, 170, 80), .34 + .05 * n) for n in range(3)]
        self.falling = [falling_leaf(look.mix((92, 170, 112), metal, .2), n * 30) for n in range(12)]
        self.wings = [butterfly((255, 176, 92) if name != "night" else (150, 206, 255), .25 + .75 * n / 3) for n in range(4)]
        self.meteor = [shooting(int(255 * (1 - n / 4))) for n in range(4)]
        self.notes = [note((255, 214, 120) if n % 2 else (150, 220, 255), int(240 * (1 - n / 7))) for n in range(6)]
        self.cross, self.dream, self.words = cross(), dream(), {}
        self.pokes, self.mood, self.dozing = [], None, True  # when the cat was tapped; what it feels
        # what was tapped, and when
        self.felt, self.shaken, self.rippled, self.fallen, self.called, self.flown, self.fled = -99, -99, (0, -99), (0, 0, -99), None, -99, (0, 0, -99)

    def letter(self, words, n):
        s = pygame.transform.rotozoom(self.font.render(words, True, (244, 240, 228)), 10 - n * 4, .5 + n * .1)
        s.set_alpha(int(170 * math.sin((n + .5) / 6 * math.pi)))
        return s

    def word(self, words):
        text = pygame.transform.rotozoom(self.font.render(words, True, (40, 30, 40)), 0, .7)
        w, h = text.get_width() + 28, text.get_height() + 12
        s = fine(w, h + 9)
        pygame.draw.rect(s, (255, 246, 232), (0, 0, w * FINE, h * FINE), border_radius=h * FINE // 2)
        pygame.draw.polygon(s, (255, 246, 232), [(20 * FINE, (h - 3) * FINE), (36 * FINE, (h - 3) * FINE), (17 * FINE, (h + 9) * FINE)])
        s = smooth(s)
        s.blit(text, (14, 6))
        return s

    def says(self, words):
        if words not in self.words:
            self.words[words] = self.word(words)
        return self.words[words]

    def play(self, cover):
        """Puts another record on."""
        if self.label is None or cover is not self.cover:
            self.cover, self.label = cover, label(cover)

    def set_time(self, at, sun=None):
        """Moves the sun or the moon, and chooses the drink. True if the sky was painted anew."""
        warm = 5 <= hours(at) < (sun or (RISE, SET))[1]
        half = at.toordinal() * 48 + at.hour * 2 + at.minute // 30  # another one every half hour
        if half != self.half:
            self.half, self.skip = half, 0
        menu = WARM_DRINKS if warm else WARM_DRINKS + EVENING_DRINKS
        kind = random.Random(half // len(menu)).sample(menu, len(menu))[half % len(menu)]
        if self.skip:  # tapped: the others in turn, chai and coffee first
            others = [one for one in menu if one != kind]
            kind = (others + [kind])[(self.skip - 1) % len(menu)]
        self.warm = warm
        if kind != self.kind:
            self.kind, self.cups = kind, {}
        place = on_arc(sky_place(self.name, at, sun))
        if place == self.placed:
            return False
        self.view, self.placed, self.shown = backdrop(self.name, at, sun), place, {}
        return True

    def touch(self, pos, now):
        """Something was tapped. False if there is nothing that answers."""
        def at(x, y, w, h):
            return pygame.Rect(x, y, w, h).collidepoint(pos)
        if at(CAT[0], CAT[1], 262, 200):
            self.pet(now)
        elif at(STAND[0] - 50, STAND[1] - 112, 100, 116):
            self.skip, self.poured = self.skip + 1, now
            self.feel("curious", now, False)
        elif at(*BOOKS):
            self.flown = now
            self.feel("hunting", now, False)
        elif at(10, LEDGE - 230, 200, 260):
            self.shaken = now
            self.feel("startled", now, False)
        elif abs(pos[1] - wire(pos[0]) - 6) < 34:
            self.rippled = pos[0], now
        elif 256 < pos[1] < 520:
            if self.name == "night":
                self.fallen = pos[0], pos[1], now
            else:
                self.fled = pos[0], pos[1], now
        elif 520 <= pos[1] < LEDGE:
            self.called = now
        else:
            return False
        return True

    def pieces(self, now, rain, playing):
        """What moves: name -> (picture, place, is it in front of the ledge)."""
        p = {}
        if self.name == "night" and not rain:
            for n, (x, y, speed, late) in enumerate(self.star_places):
                p["star%d" % n] = self.stars[int(2.99 + 2.9 * math.sin(now * speed + late))], (x, y), False
        x, y, since = self.fallen
        t = (now - since) / .8
        if t < 1:
            p["meteor"] = self.meteor[int(t * 4)], (int(x - 130 + 330 * t), int(y - 60 + 140 * t)), False
        for n, (picture, y, speed) in enumerate(zip(self.clouds, (334, 384, 300), (5, 8, 3.5))):
            wide = W + picture.get_width()
            p["cloud%d" % n] = picture, (int((now * speed + n * 520) % wide) - picture.get_width(), y), False
        if self.name != "night" and not rain:
            t = now % 48
            for n, (dx, dy) in enumerate(((0, 0), (-34, 16), (-40, -14), (-72, 28), (-84, -20))):
                x = t * 62 + dx - 40
                if x < W:
                    p["bird%d" % n] = self.birds[int(now * 5 + n * 1.7) % 4], (int(x), int(410 + dy - t * 2.4 + 9 * math.sin(now + n))), False
        x, y, since = self.fled
        t = now - since
        if t < 3:  # birds fly up from where the sky was touched
            for n in range(6):
                a = math.radians(-160 + n * 28)
                far = 20 + t * (90 + n % 3 * 26)
                p["flock%d" % n] = self.birds[int(now * 9 + n) % 4], (int(x + math.cos(a) * far - 13), int(max(258, y + math.sin(a) * far * .6))), False
        t, there = now % 38, int(now // 38) % 2
        if self.called is not None:
            t, there = now - self.called, int(self.called) % 2
            if t > 14:
                self.called = None
        if t < 14:
            x = int(t / 14 * (W + 520))
            p["train"] = self.train if there else self.back_train, (x - 520 if there else W - x, TRACK - 27), False
        if rain:
            for n, (x, speed, late) in enumerate(self.drops):
                y = (now * speed + late) % 440
                p["drop%d" % n] = self.drop, (int(x - y * .17) % W, int(236 + y)), False
        start, since = self.rippled
        for n in range(26):
            x = 22 + n * 49
            level = max(0, min(5, int(3 + 2.4 * math.sin(now * (.5 + n * 7 % 5 * .13) + n * 1.9))))
            if abs(abs(x - start) - (now - since) * 620) < 70 and now - since < 2.2:
                level = 6
            p["bulb%d" % n] = self.bulbs[level], (x - 27, int(wire(x)) - 21), True
        self.plant(p, now)
        self.cat(p, now)
        self.books(p, now)
        if self.label is None:
            self.play(None)
        p["disc"] = self.platter, (DISC_AT[0] - DISC // 2, DISC_AT[1] - DISC // 2), True
        degrees = self.spin.on(now, playing)
        if self.still[:2] != (self.label, degrees):  # a record that stands still is not painted again
            self.still = self.label, degrees, turned(self.label, degrees)
        image = self.still[2]
        p["label"] = image, (DISC_AT[0] - image.get_width() // 2, DISC_AT[1] - image.get_height() // 2), True
        p["sheen"] = self.sheen, (DISC_AT[0] - DISC // 2, DISC_AT[1] - DISC // 2), True
        return p

    def plant(self, p, now):
        t = now - self.shaken
        sway = 1.7 * math.sin(now * .8) + 1.0 * math.sin(now * .37 + 1)  # a light wind
        if t < 2.2:
            sway += 6 * math.sin(t * 11) * (1 - t / 2.2)
        p["plant"] = self.leaves[max(0, min(12, round(6 + sway)))], PLANT_AT, True
        if t < 4:
            for n in range(5):  # a few leaves come off
                fall = t - .15 * n
                if 0 < fall < 2.6:
                    x = 66 + n * 26 + 20 * math.sin(fall * 3.4 + n)
                    p["leaf%d" % n] = self.falling[int(fall * 9 + n * 3) % 12], (int(x), int(LEDGE - 170 + n % 2 * 30 + 76 * fall)), True

    # ---- what the cat feels: how long, and whether a tap can bring it ----
    MOODS = {"purring": 5, "in love": 5, "singing": 6, "waving": 4.5, "startled": 3.6, "curious": 4.6, "yawning": 4.6,
             "laughing": 4, "cheeky": 4.4, "hungry": 5.5, "cross": 5, "hunting": 6.5}
    TAPPED = [name for name in MOODS if name not in ("cross", "hunting")]
    ALONE = ["yawning", "curious", "hungry", "cheeky"]

    def feel(self, mood, now, tapped=True):
        """What happens around it only wakes the cat when it sleeps."""
        if tapped or self.asleep(now):
            self.mood, self.felt = mood, now

    def asleep(self, now):
        return self.mood is None or now - self.felt > self.MOODS[self.mood]

    def pet(self, now):
        """Another mood with every tap, and enough is enough."""
        self.pokes = [at for at in self.pokes if now - at < 3.5] + [now]
        if len(self.pokes) > 4:
            self.pokes = []
            self.feel("cross", now)
        elif not (self.mood == "cross" and not self.asleep(now)):  # it sulks until that is over
            if self.mood is None:
                self.feel("purring", now)
            else:
                self.feel(random.choice([one for one in self.TAPPED if one != self.mood]), now)

    def cat(self, p, now):
        if self.asleep(now) and now % 50 < .3 and now - self.felt > 20:  # now and then it wakes by itself
            self.feel(random.choice(self.ALONE), now)
        t = now - self.felt
        sway, hop = 8 * math.sin(now * .9) * math.sin(now * .23), 0
        if self.asleep(now):
            breath = .5 - .5 * math.cos(now * 1.5)
            twitch = (now % 11) - 10.4
            p["cat"] = self.ears[int(3 * math.sin(twitch / .6 * math.pi)) % 3] if twitch > 0 else self.cats[round(breath * 7)], CAT, True
            for n in range(3):
                rise = (now / 5 + n / 3) % 1
                p["zed%d" % n] = self.zed[int(rise * 5.99)], (int(462 - 12 * math.sin(rise * 5 + n) - 34 * rise), int(LEDGE - 150 - 64 * rise)), True
        else:
            face, breath, sway, hop, words, rising = getattr(self, "is_" + self.mood.replace(" ", "_"))(p, t, now)
            left = self.MOODS[self.mood] - t
            soft = min(1, t / .3, left / .5)  # it lifts its head, and at the end lays it down
            face["lift"] = round(soft * face.get("lift", .7) * 6) / 6
            if soft < .5:
                face = {"lift": face["lift"]}
            elif face["eyes"] == "open" and 1.9 < t < 2.05:  # a blink
                face["wide"] = .12
            face["tilt"] = round(face.get("tilt", 0) * soft / 3) * 3
            key = round(breath * 3), tuple(sorted(face.items()))
            if key not in self.awake:
                if len(self.awake) > 90:
                    self.awake.clear()
                self.awake[key] = cat(self.fur, key[0] / 3, 0, face)
            p["cat"] = self.awake[key], (CAT[0], CAT[1] - int(hop)), True
            if words and .35 < t < min(2.4, left):
                p["says"] = self.says(words), (530, LEDGE - 204), True
            for n in range(5 if rising else 0):
                rise = (t - .5 - n * .55) / 1.8
                if 0 <= rise < 1:
                    p["heart%d" % n] = rising[int(rise * 5.99)], (int(462 + n % 3 * 24 - 20 + 12 * math.sin(rise * 6 + n)), int(LEDGE - 178 - 84 * rise)), True
        p["tail"] = self.tails[max(0, min(16, round(8 + sway)))], (600, LEDGE - 26), True

    # Each gives: the face, how far it breathes in, the tail, a hop, what it says, what rises from it.
    def is_purring(self, p, t, now):
        return {"eyes": "open" if t < 2.4 else "happy", "mouth": "smile"}, .5 + .5 * math.sin(now * 9), 8 * math.sin(now * 3), 0, "meow", self.hearts

    def is_in_love(self, p, t, now):
        return {"eyes": "heart", "mouth": "smile", "blush": True, "tilt": 8 * math.sin(t * 3), "lift": 1}, .5 + .5 * math.sin(now * 6), 8 * math.sin(now * 4), 0, "purrr", self.hearts

    def is_singing(self, p, t, now):
        mouth = ("o", "smile", "laugh", "smile")[int(t * 4) % 4]
        return {"eyes": "happy", "mouth": mouth, "blush": True, "tilt": 12 * math.sin(t * 5), "lift": 1}, .5 + .5 * math.sin(t * 5), 8 * math.sin(t * 5), 0, "la la la", self.notes

    def is_waving(self, p, t, now):
        return {"eyes": "wink" if 1.4 < t < 2.6 else "open", "mouth": "smile", "blush": True, "paw": round(math.sin(t * 9) * 2) / 2, "lift": .8}, .5, 7 * math.sin(now * 3), 0, "hi there!", None

    def is_startled(self, p, t, now):
        hop = 22 * abs(math.sin(t * 6)) * (1 - t / .9) if t < .9 else 0
        where = 0 if t < 1.2 else round(5 * math.sin(t * 5))
        return {"eyes": "wide", "mouth": "o", "look": (where, 0), "lift": 1}, 1, 8 if t < 1.4 else 5 * math.sin(now * 8), hop, "!!", None

    def is_curious(self, p, t, now):
        side = -1 if t < 2.5 else 1
        return {"eyes": "open", "look": (5 * side, -1), "tilt": -14 * side, "lift": .9}, .4, 6 * math.sin(now * 2), 0, "hmm?", None

    def is_yawning(self, p, t, now):
        big = .7 < t < 2.8
        return {"eyes": "asleep" if big else "open", "wide": 1 if big else .5, "mouth": "yawn" if big else None, "tilt": 9 if big else 0,
                "lift": 1 if big else .5}, 1 if big else .3, 8 if big else 3, 0, "yaaawn", None

    def is_laughing(self, p, t, now):
        return {"eyes": "laugh", "mouth": "laugh", "blush": True, "tilt": 6 * math.sin(t * 14), "lift": .8}, .5 + .5 * math.sin(t * 20), 8 * math.sin(now * 7), 3 * abs(math.sin(t * 14)), "hehehe", None

    def is_cheeky(self, p, t, now):
        return {"eyes": "wink" if t > 1 else "open", "mouth": "tongue", "tilt": -9 if t > 1 else 0, "lift": .8}, .5, 7 * math.sin(now * 3), 0, "mlem", None

    def is_hungry(self, p, t, now):
        if .6 < t < 5:
            p["dream"] = self.dream, (500, LEDGE - 226), True
        return {"eyes": "open", "look": (4, -4), "mouth": "tongue" if int(t * 2) % 2 else "smile", "lift": .7}, .4, 6 * math.sin(now * 4), 0, None, None

    def is_cross(self, p, t, now):
        if t < 4.4:
            p["cross"] = self.cross, (508, LEDGE - 176 + round(2 * math.sin(t * 12))), True
        return {"eyes": "cross", "mouth": "flat", "look": (-3, 1) if t > 2.6 else (0, 1), "tilt": 9 if t > 2.6 else 0, "lift": .8}, .8, 8 * (1 if math.sin(now * 11) > 0 else -1), 0, "hmph!", None

    def is_hunting(self, p, t, now):  # the butterfly
        x, y = self.butterfly_at(t)
        far = max(1, math.hypot(x - 486, y - LEDGE + 66))
        return {"eyes": "wide" if t < 4.5 else "open", "look": (round(5 * (x - 486) / far), round(4 * (y - LEDGE + 66) / far)), "lift": 1,
                "mouth": "o" if t > 4.5 else None, "tilt": -8 * (x - 486) / far}, .3, 8 * math.sin(now * 6), 0, None, None

    @staticmethod
    def butterfly_at(t):
        return 300 + 90 * math.sin(t * 1.3) + t * t * 13, LEDGE - 90 - 58 * t + 24 * math.sin(t * 3.1)

    def books(self, p, now):
        """The drink of the hour, a candle in the evening, and the butterfly from between the pages."""
        k = int(now * 7) % LOOP
        if k not in self.cups:
            self.cups[k] = drink(self.kind, k)
        t = now - self.poured
        hop = int(16 * abs(math.sin(t * 7)) * (1 - t / .9)) if t < .9 else 0  # a new one has just been put down
        x, y = STAND
        p["cup"] = self.cups[k], (x - FOOT[0], y - FOOT[1] - hop), True
        if self.kind in WARM_DRINKS:
            for n in range(7):
                rise = (now / 4.2 + n / 7) % 1
                puff = self.steam[int(rise * 7.99)]
                sx = x + 13 * math.sin(rise * 5.5 + now * .6) * rise + (n % 2 * 8 - 4)
                p["steam%d" % n] = puff, (int(sx - puff.get_width() / 2), int(y - 62 - 104 * rise - puff.get_height() / 2)), True
        if not self.warm:
            light = self.candle[int(1.5 + 1.49 * math.sin(now * 3.1) * math.sin(now * 1.7))]
            p["wax"] = self.wax, (340, y - 30), True
            p["candle"] = light, (355 - 75, y - 42 - 75), True
            p["flame"] = self.flames[int(now * 8) % 8], (345, y - 60), True
        shine = t / .9 if t < .9 else (now % 6.5) / .8  # now and then, light catches the glass
        if shine < 1 and (t < .9 or self.kind not in WARM_DRINKS):
            star = self.glints[int(4.99 * math.sin(shine * math.pi))]
            p["glint"] = star, (x + 20 - star.get_width() // 2, y - 62 - hop - star.get_height() // 2), True
        t = now - self.flown
        if t < 7:
            fx, fy = self.butterfly_at(t)
            p["butterfly"] = self.wings[(0, 1, 2, 3, 2, 1)[int(now * 14) % 6]], (int(fx), int(max(258, fy))), True

    def draw(self, screen, now, rain=False, playing=False, whole=False, more=None):
        """Repaints what changed, and returns where. front is the ledge with the words on it; more: pieces from outside."""
        pieces = dict(self.pieces(now, rain, playing), **(more or {}))
        spots = {name: image.get_rect(topleft=place) for name, (image, place, _) in pieces.items()}
        if whole or not self.shown:
            dirty = [pygame.Rect(0, 0, W, H)]
        else:
            dirty = []
            for name in {**self.shown, **pieces}:
                old, new = self.shown.get(name), pieces.get(name)
                if old and new and old[0] is new[0] and old[1] == new[1]:
                    continue
                both = [old[0].get_rect(topleft=old[1])] if old else []
                if new:
                    both.append(spots[name])
                if len(both) == 2 and both[0].colliderect(both[1]):
                    both = [both[0].union(both[1])]
                dirty += both
            dirty = joined([r for r in (r.clip((0, 0, W, H)) for r in dirty) if r.w and r.h])
        names, places = list(pieces), list(spots.values())
        for area in dirty:
            screen.set_clip(area)
            screen.blit(self.view, area, area)
            inside = [pieces[names[n]] for n in sorted(area.collidelistall(places))]
            for image, place, front in inside:
                if not front:
                    screen.blit(image, place)
            screen.blit(self.front or self.ledge, area, area)
            for image, place, front in inside:
                if front:
                    screen.blit(image, place)
        screen.set_clip(None)
        self.shown = pieces
        return dirty


def joined(rects):
    """Fewer, larger places where they overlap, so nothing is painted twice."""
    out = []
    for rect in rects:
        while True:
            hit = rect.collidelist(out)
            if hit < 0:
                break
            rect = rect.union(out.pop(hit))
        out.append(rect)
    return out
