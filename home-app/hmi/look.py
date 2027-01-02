"""How SARA looks: colours, the logo, the icons and the wallpapers. Everything here is drawn by code,
large and then smoothed, so it stays sharp at any size and needs no picture files besides the wallpapers.
"""
import math
import os

import pygame

# Peacock blue for the room, marigold for "do this", near-white for "this is chosen".
BG, PANEL, RAISED, PRESSED = (11, 29, 41), (20, 45, 60), (34, 67, 85), (62, 104, 126)
RAIL = (7, 20, 30)
TEXT, MUTED = (243, 247, 245), (163, 189, 200)
ACCENT, ON_ACCENT, WARN, GOOD = (255, 182, 39), (42, 26, 0), (255, 137, 110), (92, 216, 163)
CHOSEN, ON_CHOSEN = (232, 241, 240), (11, 29, 41)
# Each part of SARA has its own colour, on its icon and nowhere else as a button.
HUES = {"Home": (255, 209, 102), "Inventory": (98, 211, 154), "Shopping": (196, 160, 255), "People": (255, 146, 178),
        "Camera": (110, 199, 246), "Wallpaper": (255, 160, 112), "Music": (112, 214, 148), "Developer": (150, 176, 190),
        "Planner": (94, 216, 220), "Cooking": (212, 222, 104)}
SIZE = (1280, 800)
SCENES = ["dawn", "day", "dusk", "night"]
FINE = 5  # how much larger things are drawn before smoothing


def mix(a, b, t):
    return tuple(int(p + (q - p) * t) for p, q in zip(a, b))


# ---- the logo: a house that is also a speech bubble, with SARA's voice inside ----
REST = (0.42, 0.86, 0.6)


def mark(size, color=ACCENT, ink=ON_ACCENT, bars=REST):
    """bars: how tall each of the three voice bars is, 0 to 1."""
    big = pygame.Surface((size * FINE, size * FINE), pygame.SRCALPHA)
    u = size * FINE / 100

    def at(x, y):
        return round(x * u), round(y * u)
    body = [(50, 14), (86, 43), (86, 78), (43, 78), (22, 92), (24, 78), (14, 78), (14, 43)]
    pygame.draw.polygon(big, color, [at(*p) for p in body])
    for a, b in zip(body, body[1:] + body[:1]):
        stroke(big, color, at(*a), at(*b), 13 * u)
    for n, tall in enumerate(bars):
        high = 9 + 33 * tall
        pygame.draw.rect(big, ink, (*at(29 + n * 16.5, 52 - high / 2), round(9 * u), round(high * u)), border_radius=round(4.5 * u))
    return pygame.transform.smoothscale(big, (size, size))


def talking(now, state, levels=()):
    """The voice bars' heights while SARA listens, thinks or speaks. levels: how loud the microphone hears it."""
    if state == "listening":
        return [0.12 + 0.88 * level for level in ([0, 0, 0] + list(levels))[-3:]]
    if state == "thinking":
        return [0.12 + 0.5 * max(0, math.sin(now * 5 - n * 0.9)) for n in range(3)]
    if state == "speaking":
        return [0.25 + 0.5 * abs(math.sin(now * s + n)) for n, s in enumerate((4.1, 5.2, 3.6))]
    return REST


def dynamic_labs(height, color=TEXT):
    """The Dynamic Labs mark: a letter D with speed lines."""
    big, clear = pygame.Surface((520, 400), pygame.SRCALPHA), (0, 0, 0, 0)
    pygame.draw.rect(big, color, (180, 0, 140, 400))
    pygame.draw.circle(big, color, (320, 200), 200, draw_top_right=True, draw_bottom_right=True)
    pygame.draw.rect(big, clear, (260, 80, 60, 240))
    pygame.draw.circle(big, clear, (320, 200), 120, draw_top_right=True, draw_bottom_right=True)
    for y, left in ((0, 60), (160, 0), (320, 100)):
        pygame.draw.rect(big, color, (left, y, 180 - left, 80), border_top_left_radius=40, border_bottom_left_radius=40)
    for y in (80, 240):
        pygame.draw.rect(big, clear, (180, y, 80, 80))
    return pygame.transform.smoothscale(big, (height * 520 // 400, height))


def stroke(surface, color, a, b, width):
    """A thick line with round ends."""
    r, (ax, ay), (bx, by) = width / 2, a, b
    long = math.hypot(bx - ax, by - ay)
    if long:
        nx, ny = (ay - by) / long * r, (bx - ax) / long * r
        pygame.draw.polygon(surface, color, [(ax + nx, ay + ny), (bx + nx, by + ny), (bx - nx, by - ny), (ax - nx, ay - ny)])
    pygame.draw.circle(surface, color, a, r)
    pygame.draw.circle(surface, color, b, r)


# ---- icons, on a grid of 24 by 24. t runs from 0 to 1 while an icon moves after a tap ----
class Pen:
    def __init__(self, size, color):
        self.u, self.color = size * FINE / 24, color
        self.big = pygame.Surface((size * FINE, size * FINE), pygame.SRCALPHA)

    def at(self, p):
        return p[0] * self.u, p[1] * self.u

    def line(self, *points, w=2.0):
        for a, b in zip(points, points[1:]):
            stroke(self.big, self.color, self.at(a), self.at(b), w * self.u)

    def loop(self, *points, w=2.0):
        self.line(*points, points[0], w=w)

    def shape(self, *points):
        pygame.draw.polygon(self.big, self.color, [self.at(p) for p in points])

    def arc(self, x, y, r, start, end, w=2.0):
        """Degrees, clockwise from the right."""
        steps = max(4, int(abs(end - start) / 12))
        turns = [math.radians(start + (end - start) * n / steps) for n in range(steps + 1)]
        self.line(*[(x + r * math.cos(a), y + r * math.sin(a)) for a in turns], w=w)

    def ring(self, x, y, r, w=2.0):
        self.arc(x, y, r, 0, 360, w)

    def dot(self, x, y, r):
        pygame.draw.circle(self.big, self.color, self.at((x, y)), r * self.u)

    def box(self, x, y, w, h, r=2.0):
        """A rounded outline."""
        self.line((x + r, y), (x + w - r, y))
        self.line((x + w, y + r), (x + w, y + h - r))
        self.line((x + w - r, y + h), (x + r, y + h))
        self.line((x, y + h - r), (x, y + r))
        for cx, cy, a in ((x + r, y + r, 180), (x + w - r, y + r, 270), (x + w - r, y + h - r, 0), (x + r, y + h - r, 90)):
            self.arc(cx, cy, r, a, a + 90)


def wave(t, times=1):
    return math.sin(t * math.pi * times)


def home(p, t):
    p.line((3, 11.5), (12, 4), (21, 11.5))
    p.line((5.5, 10), (5.5, 20), (18.5, 20), (18.5, 10))
    p.line((12, 20), (12, 20 - 5 - 1.6 * wave(t)), w=3.6)


def jar(p, t):
    up = 2.2 * wave(t)
    p.line((7.5, 4 - up), (16.5, 4 - up), w=2.6)
    p.box(5, 7.5, 14, 13.5, 3.2)
    p.line((8.8, 14.2 + up / 2), (15.2, 14.2 + up / 2))


def bag(p, t):
    s = 1.6 * wave(t, 3) * (1 - t)
    p.line((5.2, 8.5), (18.8, 8.5), (20 + s, 20.5), (4 + s, 20.5), (5.2, 8.5))
    p.arc(12, 8.5, 4, 180, 360)
    p.line((9, 12.5), (9.3, 13)), p.line((15, 12.5), (14.7, 13))


def people(p, t):
    up = 1.8 * wave(t)
    p.ring(9, 8.2 - up, 3.4)
    p.arc(9, 21, 6.4, 188, 352)
    p.arc(16.4, 8.2 - up * 0.4, 3.1, 250, 440)
    p.arc(15.6, 21, 6, 292, 350)


def camera(p, t):
    p.box(3, 7, 18, 13, 2.6)
    p.line((8.5, 7), (10, 4), (14, 4), (15.5, 7))
    p.ring(12, 13.3, 3.5 - 2.2 * wave(t))


def picture(p, t):
    p.box(3, 4.5, 18, 15, 2.6)
    p.dot(8, 9.6 + 1.5 - 1.5 * t if t else 9.6, 1.7)
    p.line((3.5, 17.5), (9, 13.2), (12.5, 16), (16, 12), (20.5, 16.2))


def mic(p, t):
    p.box(9, 3, 6, 11, 3)
    p.arc(12, 11, 6.5, 0, 180)
    p.line((12, 17.5), (12, 21))


def barcode(p, t):
    for x, w in ((4, 1.6), (7.4, 2.6), (11, 1.4), (14, 2.6), (17, 1.4), (20, 1.8)):
        p.line((x, 6), (x, 18), w=w)


def plus(p, t):
    p.line((12, 5), (12, 19)), p.line((5, 12), (19, 12))


def minus(p, t):
    p.line((5, 12), (19, 12))


def back(p, t):
    p.line((14.5, 5), (7.5, 12), (14.5, 19), w=2.4)


def forward(p, t):
    p.line((9.5, 5), (16.5, 12), (9.5, 19), w=2.2)


def close(p, t):
    p.line((6, 6), (18, 18)), p.line((18, 6), (6, 18))


def check(p, t):
    p.line((5, 12.5), (10, 17.5), (19.5, 7), w=2.4)


def trash(p, t):
    p.line((4.5, 6.8), (19.5, 6.8)), p.line((9.5, 6.8), (10, 4), (14, 4), (14.5, 6.8))
    p.line((6.3, 7), (7.4, 20.5), (16.6, 20.5), (17.7, 7)), p.line((10.2, 11), (10.4, 16.5)), p.line((13.8, 11), (13.6, 16.5))


def pencil(p, t):
    p.loop((4.5, 19.5), (5.6, 14.8), (16.2, 4.4), (19.6, 7.8), (9.2, 18.4))


def bulb(p, t):
    p.arc(12, 9.6, 5.8, 130, 410)
    p.line((8.4, 14.2), (9.4, 17), (14.6, 17), (15.6, 14.2)), p.line((10.4, 20.4), (13.6, 20.4))


def wifi(p, t):
    lit = 4 if not t else int(t * 4) + 1
    p.dot(12, 18.4, 1.7)
    for n, r in enumerate((5, 9, 13)):
        if n + 1 < lit:
            p.arc(12, 18.4, r, 225, 315)


def bluetooth(p, t):
    p.line((6.5, 7.5), (17, 16.4), (12, 21), (12, 3), (17, 7.6), (6.5, 16.5))


def chip(p, t):
    p.box(6.5, 6.5, 11, 11, 1.8)
    for n in (9, 15):
        p.line((n, 3), (n, 5.6)), p.line((n, 18.4), (n, 21)), p.line((3, n), (5.6, n)), p.line((18.4, n), (21, n))


def log(p, t):
    p.box(3, 4.5, 18, 15, 2.6)
    p.line((7, 9.5), (9.8, 12), (7, 14.5)), p.line((12.5, 15), (17, 15))


def phone(p, t):
    p.box(7, 3, 10, 18, 2.4)
    p.line((11, 17.8), (13, 17.8), w=1.6)


def speaker(p, t):
    p.loop((4, 9.5), (7.5, 9.5), (12, 5.5), (12, 18.5), (7.5, 14.5), (4, 14.5))
    p.arc(12, 12, 4.6, -38, 38), p.arc(12, 12, 8.4, -42, 42)


def refresh(p, t):
    c, d = math.cos(t * math.tau), math.sin(t * math.tau)

    def spun(*points):
        return [(12 + (x - 12) * c - (y - 12.5) * d, 12.5 + (x - 12) * d + (y - 12.5) * c) for x, y in points]
    turns = [math.radians(50 + 250 * n / 20) for n in range(21)]
    p.line(*spun(*[(11.5 + 6.4 * math.cos(a), 13 + 6.4 * math.sin(a)) for a in turns]))
    p.line(*spun((14.7, 3.4), (18.4, 7.4), (14.2, 10.8))), p.line(*spun((18.2, 7.4), (13, 7.1)))


def lock(p, t):
    p.box(5, 10.5, 14, 10, 2.4)
    p.arc(12, 8, 4, 180, 360), p.line((8, 8), (8, 10.5)), p.line((16, 8), (16, 10.5)), p.dot(12, 15.5, 1.5)


def touch(p, t):
    p.dot(12, 12, 2.8), p.ring(12, 12, 6), p.arc(12, 12, 9.6, 200, 250), p.arc(12, 12, 9.6, 20, 70)


def search(p, t):
    p.ring(10.5, 10.5, 6.2), p.line((15.3, 15.3), (20, 20), w=2.4)


def heart(p, t):
    p.line((12, 20), (4.6, 12.4)), p.line((12, 20), (19.4, 12.4))
    p.arc(8.1, 8.9, 4.4, 128, 332), p.arc(15.9, 8.9, 4.4, 208, 412)


def play(p, t):
    p.loop((7.5, 5), (18.5, 12), (7.5, 19)), p.shape((7.5, 5), (18.5, 12), (7.5, 19))


def pause(p, t):
    p.line((8.5, 6), (8.5, 18), w=3.4), p.line((15.5, 6), (15.5, 18), w=3.4)


def stop(p, t):
    p.box(6.5, 6.5, 11, 11, 1.5), p.shape((6.5, 6.5), (17.5, 6.5), (17.5, 17.5), (6.5, 17.5))


def offline(p, t):
    p.arc(8, 14.5, 4.4, 95, 262), p.arc(12.4, 10.4, 5.6, 205, 345), p.arc(17, 14.9, 4, -80, 88)
    p.line((8, 18.9), (17, 18.9)), p.line((4, 4), (20.5, 21.5))


def server(p, t):
    p.box(4, 4, 16, 6.6, 1.8), p.box(4, 13.4, 16, 6.6, 1.8), p.dot(8, 7.3, 1.2), p.dot(8, 16.7, 1.2)


def globe(p, t):
    p.ring(12, 12, 8.6), p.line((3.8, 12), (20.2, 12))
    p.arc(4.5, 12, 11.4, -48, 48), p.arc(19.5, 12, 11.4, 132, 228)


def coin(p, t):
    p.ring(12, 12, 8.6), p.line((9, 8), (15, 8)), p.line((9, 11), (15, 11)), p.arc(10.5, 9.5, 3, -80, 80), p.line((9.6, 12.6), (13.4, 16.8))


def undo(p, t):
    p.arc(12.5, 13, 6.4, -120, 130), p.line((9.3, 3.4), (5.6, 7.4), (9.8, 10.8)), p.line((5.8, 7.4), (11, 7.1))


def sparkle(p, t):
    for x, y, r in ((10, 13, 7), (18.6, 5.6, 3)):
        p.shape((x, y - r), (x + r * .24, y - r * .24), (x + r, y), (x + r * .24, y + r * .24),
                (x, y + r), (x - r * .24, y + r * .24), (x - r, y), (x - r * .24, y - r * .24))


def music(p, t):
    p.line((9, 17.5), (9, 5.5), (19, 3.8), (19, 15.8)), p.dot(6.6, 17.6, 2.7), p.dot(16.6, 15.9, 2.7)


def moon(p, t):
    p.arc(12, 12, 8.4, 35, 300), p.arc(17.2, 8.1, 7.6, 73, 201)


def sun(p, t):
    p.ring(12, 12, 4.2)
    for n in range(8):
        c, d = math.cos(n * math.pi / 4), math.sin(n * math.pi / 4)
        p.line((12 + 7.4 * c, 12 + 7.4 * d), (12 + 9.4 * c, 12 + 9.4 * d))


def cloud(p, t):
    p.arc(8, 14.5, 4.4, 95, 262), p.arc(12.4, 10.4, 5.6, 205, 345), p.arc(17, 14.9, 4, -80, 88), p.line((8, 18.9), (17, 18.9))


def rain(p, t):
    p.arc(8, 11.5, 4.2, 95, 262), p.arc(12.4, 7.8, 5, 205, 345), p.arc(17, 12, 3.7, -80, 88), p.line((8, 15.7), (17, 15.7))
    for x in (8.5, 12.8, 17):
        p.line((x, 18.4), (x - 1, 21.4))


def bell(p, t):
    p.line((4.5, 17), (6.4, 14.6), (6.4, 10.5)), p.arc(12, 10, 5.6, 180, 360), p.line((17.6, 10.5), (17.6, 14.6), (19.5, 17), (4.5, 17))
    p.line((10.6, 20.4), (13.4, 20.4))


def calendar(p, t):
    p.box(4, 5.5, 16, 15, 2.6), p.line((4.5, 10.5), (19.5, 10.5)), p.line((8.5, 3.4), (8.5, 6.8)), p.line((15.5, 3.4), (15.5, 6.8))


def pot(p, t):
    lift = 1.6 * wave(t, 2) * (1 - t)
    p.line((5, 11.5), (5, 17), (7.4, 20), (16.6, 20), (19, 17), (19, 11.5)), p.line((2.6, 12.6), (5, 12.6)), p.line((19, 12.6), (21.4, 12.6))
    p.line((4, 8.6 - lift), (20, 8.6 - lift)), p.arc(12, 8.4 - lift, 5.4, 200, 340), p.dot(12, 3.4 - lift, 1.3)


def up(p, t):
    p.line((5, 15), (12, 8.5), (19, 15), w=2.4)


def following(p, t):
    p.shape((5.5, 5.5), (15.5, 12), (5.5, 18.5)), p.loop((5.5, 5.5), (15.5, 12), (5.5, 18.5)), p.line((18.6, 5.5), (18.6, 18.5), w=2.4)


def previous(p, t):
    p.shape((18.5, 5.5), (8.5, 12), (18.5, 18.5)), p.loop((18.5, 5.5), (8.5, 12), (18.5, 18.5)), p.line((5.4, 5.5), (5.4, 18.5), w=2.4)


ICONS = {f.__name__: f for f in (home, jar, bag, people, camera, picture, mic, barcode, plus, minus, back, forward, close, check, trash,
                                 pencil, bulb, wifi, bluetooth, chip, log, phone, speaker, refresh, lock, touch, search, heart,
                                 play, pause, stop, offline, server, globe, coin, undo, sparkle, music, moon, sun,
                                 cloud, rain, bell, calendar, pot, up, following, previous)}
STEPS = 10  # pictures in one icon's movement
kept = {}


def icon(name, size, color, t=0):
    """t: 0 when it rests, up to 1 while it moves."""
    key = name, size, color, round(t * STEPS)
    if key not in kept:
        if len(kept) > 600:
            kept.clear()
        pen = Pen(size, color)
        ICONS[name](pen, key[3] / STEPS)
        kept[key] = pygame.transform.smoothscale(pen.big, (size, size))
    return kept[key]


# ---- smooth round corners: plain rectangles for the middle, which is quick, and four small pictures ----
corners = {}


def card(surface, color, rect, radius=18):
    rect = pygame.Rect(rect)
    r = min(radius, rect.w // 2, rect.h // 2)
    if r < 2:
        surface.fill(color, rect)
        return
    if (r, color) not in corners:
        if len(corners) > 200:
            corners.clear()
        big = pygame.Surface((r * 8, r * 8), pygame.SRCALPHA)
        big.fill((*color, 0))
        pygame.draw.circle(big, color, (r * 4, r * 4), r * 4)
        corners[(r, color)] = pygame.transform.smoothscale(big, (r * 2, r * 2))
    disc = corners[(r, color)]
    surface.fill(color, (rect.x + r, rect.y, rect.w - 2 * r, rect.h))
    surface.fill(color, (rect.x, rect.y + r, r, rect.h - 2 * r))
    surface.fill(color, (rect.right - r, rect.y + r, r, rect.h - 2 * r))
    for x, y, part in ((rect.x, rect.y, (0, 0)), (rect.right - r, rect.y, (r, 0)),
                       (rect.x, rect.bottom - r, (0, r)), (rect.right - r, rect.bottom - r, (r, r))):
        surface.blit(disc, (x, y), (*part, r, r))


def outline(surface, color, inside, rect, radius=18, width=3):
    rect = pygame.Rect(rect)
    card(surface, color, rect, radius)
    card(surface, inside, rect.inflate(-2 * width, -2 * width), radius - width)


# ---- wallpapers. design/make_wallpapers.py and design/make_room.py draw them ----
papers = {}


def wallpaper(scene, quiet=False, alpha=False):
    """quiet: the calm version behind lists. Only those of one time of day are kept, 4 MB each."""
    name = scene + ("-quiet" if quiet else "")
    if name not in papers:
        for old in [n for n in papers if n.split("-")[0] != scene.split("-")[0]]:
            del papers[old]
        file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wallpapers", name + ".png")
        try:
            papers[name] = (lambda p: p.convert_alpha() if alpha else p.convert())(pygame.image.load(file))
        except (OSError, pygame.error):
            plain = papers[name] = pygame.Surface(SIZE, pygame.SRCALPHA if alpha else 0)
            plain.fill((0, 0, 0, 0) if alpha else BG)
    return papers[name]
