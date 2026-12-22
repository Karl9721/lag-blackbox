"""Draws window.png for the README from made-up data: python3 demo_picture.py"""
import math
import random
import cairo
import lag_blackbox as m

random.seed(4)
samples = []
for i in range(300):
    hot, short = i > 262, 225 < i < 246
    load = 98 if hot else 55 + 18 * math.sin(i / 17) + random.uniform(-9, 9)
    samples.append(dict(
        time=1767285000.0 + i, gap=1.0, temp=round(min(101, 66 + i / 9 + (12 if hot else 0) + random.uniform(-1, 1))),
        mhz=round((1350 if hot else 2600) + random.uniform(-90, 90)), max_mhz=2700, cpu=round(load), throttle=0,
        wait_cpu=0, wait_mem=round(random.uniform(20, 65) if short else random.uniform(0, 3), 1),
        wait_io=round(random.uniform(10, 45) if short else random.uniform(0, 5), 1),
        free=round(3600 - i * 11 + (0 if i < 246 else 900)), swap=400,
        top=[["game", round(load * 2.6)], ["browser", 41], ["music", 6]],
        ram=[["browser", 1900], ["game", 1480], ["music", 210]]))
surface = cairo.ImageSurface(cairo.FORMAT_RGB24, m.WIDTH, m.HEIGHT)
m.draw(cairo.Context(surface), samples)
surface.write_to_png("window.png")
