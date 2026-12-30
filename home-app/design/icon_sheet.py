"""Saves every icon and the logo on one picture, to look at them:
    docker run --rm --user $(id -u) -v $PWD/hmi:/app:ro -v $PWD/design:/d:ro -v <folder>:/out sara python3 /d/icon_sheet.py"""
import os
import sys
os.environ["SDL_VIDEODRIVER"] = "dummy"
sys.path.insert(0, "/app")
sys.dont_write_bytecode = True
import look  # noqa: E402
import pygame  # noqa: E402

pygame.init()
s = pygame.Surface((1200, 860))
s.fill(look.BG)
for n, size in enumerate((260, 120, 64, 40, 24)):
    s.blit(look.mark(size), ((20, 300, 440, 520, 570)[n], 20))
for n, state in enumerate(("listening", "thinking", "speaking")):
    s.blit(look.mark(120, bars=look.talking(1.3, state)), (640 + n * 140, 20))
s.blit(look.dynamic_labs(60), (300, 180))
for n, name in enumerate(look.ICONS):
    x, y = 20 + n % 12 * 98, 310 + n // 12 * 100
    look.card(s, look.PANEL, (x, y, 84, 84))
    s.blit(look.icon(name, 48, look.TEXT), (x + 18, y + 18))
for n, (name, hue) in enumerate(zip(("home", "jar", "bag", "people", "camera", "picture"), look.HUES.values())):
    for k in range(5):
        x, y = 20 + n * 196 + k * 38, 640
        s.blit(look.icon(name, 36, hue, k / 5), (x, y))
    look.card(s, hue, (20 + n * 196, 700, 84, 84))
    s.blit(look.icon(name, 48, look.BG), (38 + n * 196, 718))
pygame.image.save(s, "/out/icons.png")
