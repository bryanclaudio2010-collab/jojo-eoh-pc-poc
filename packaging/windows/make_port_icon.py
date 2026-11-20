"""Draws the launcher icon (a gold play mark with a hard shadow on deep purple, a thick magenta border:
the launcher's THEME colours) as .ico and .png. Plain shapes, no game art or logos. Needs Pillow.
usage: make_port_icon.py launcher/port.ico launcher/port.png"""
import sys
from PIL import Image, ImageDraw

S = 1024  # drawn large, scaled down for every icon size
PURPLE, SHADOW, PINK, GOLD = (42, 22, 64, 255), (14, 6, 20, 255), (224, 54, 140, 255), (242, 194, 48, 255)


def draw():
    image = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(image)
    d.rounded_rectangle((24, 24, S - 24, S - 24), radius=96, fill=PINK)
    d.rounded_rectangle((104, 104, S - 104, S - 104), radius=40, fill=PURPLE)
    # speed lines in the corner
    for i in range(4):
        x = 600 + i * 90
        d.polygon([(x, 104), (x + 34, 104), (x - 230, S - 104), (x - 264, S - 104)], fill=(51, 25, 77, 255))
    d.rounded_rectangle((104, 104, S - 104, S - 104), radius=40, outline=PINK, width=8)
    play = [(370, 280), (370, 744), (770, 512)]
    d.polygon([(x + 36, y + 36) for x, y in play], fill=SHADOW)
    d.polygon(play, fill=GOLD)
    d.line(play + [play[0]], fill=SHADOW, width=20, joint='curve')
    return image


def main():
    image = draw()
    image.save(sys.argv[1], sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
    image.resize((256, 256), Image.LANCZOS).save(sys.argv[2])


if __name__ == '__main__':
    main()
