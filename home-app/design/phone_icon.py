"""Draws SARA's logo as the phone page's icon, server/icon.png. From the project folder:
    docker run --rm --user $(id -u) -v "$PWD":/w -w /w -e SDL_VIDEODRIVER=dummy sara python3 design/phone_icon.py"""
import sys

import pygame

sys.dont_write_bytecode = True
sys.path.insert(0, "hmi")
import look  # noqa: E402

pygame.init()
tile = pygame.Surface((192, 192))
tile.fill(look.BG)
logo = look.mark(132)
tile.blit(logo, logo.get_rect(center=(96, 96)))
pygame.image.save(tile, "server/icon.png")
