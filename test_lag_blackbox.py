"""Run: python3 test_lag_blackbox.py"""
import os
import shutil
import tempfile

import lag_blackbox as m

CALM = dict(gap=1.0, temp=60, mhz=2700, max_mhz=2700, cpu=20, throttle=0, wait_cpu=0, wait_mem=0, wait_io=0,
            free=4000, swap=0, top=[["game", 80]], ram=[["chrome", 1900]])


def record(bad=0, at=0, **change):
    """90 calm seconds, of which `bad` seconds, starting at `at`, have the changed values."""
    return [{**CALM, **(change if at <= i < at + bad else {}), "time": 1000.0 + i} for i in range(90)]


def first(samples):
    return m.verdict(samples)[0]


assert first(record()).startswith("Nothing")
assert first(record(10, 70, throttle=30, temp=101)).startswith("Heat")
assert first(record(10, 70, temp=101, mhz=1400, cpu=80)).startswith("Heat")
assert first(record(10, 70, temp=101)).endswith("but the CPU was at 101 °C")  # hot, but full speed
assert first(record(10, 70, wait_mem=40, free=200)) == "Memory ran short: 200 MB free, biggest chrome 1900 MB (10 s)"
assert first(record(10, 70, wait_io=60)).startswith("Programs waited")
assert first(record(10, 70, cpu=99)) == "The CPU was full, biggest game 80 % (10 s)"
assert first(record(1, 80, gap=7.5)) == "The whole computer froze for 7.5 s"
assert first(record(2, 70, cpu=99)).startswith("Nothing")                  # too short
assert first(record(10, 5, cpu=99)).startswith("Nothing")                  # over a minute ago
assert first(record(10, 70, temp=None, mhz=None, max_mhz=None, throttle=None,
                    wait_mem=None, wait_io=None)).startswith("Nothing")    # sensors missing
assert first(record(10, 70, cpu=99, top=[], ram=[])).startswith("The CPU was full")

assert m.spark([0, 50, 100], 0, 100) == "▁▅█"
assert m.spark([1, 9, 1, 1], 0, 10, max, 2) == "█▁"
assert m.spark([None, 5], 0, 10) == " ▅"
assert m.printable("a\x1b[31m") == "a?[31m"

assert m.combination("b", False, False, True, True) == "Mod+Shift+B"
assert m.combination("F9", False, False, False, False) == "F9"
assert m.combination("b", False, False, True, False) is None       # Shift+B is typing

recorder = m.Recorder()
assert recorder.sample() is None
real = recorder.sample()
assert 0 <= real["cpu"] <= 100 and real["free"] > 0 and real["ram"]
m.verdict([real])

if shutil.which("niri"):
    with tempfile.TemporaryDirectory() as folder:
        config, keys = os.path.join(folder, "config.kdl"), os.path.join(folder, "keys.kdl")
        start = 'binds {\n    Mod+B { spawn "browser"; }\n    // Mod+C { spawn "old"; }\n}\n'
        for path, text in ((config, 'include "./keys.kdl"\n'), (keys, start)):
            with open(path, "w") as f:
                f.write(text)
        assert not m.change_key(config, "Super+b")[0] and m.read(keys) == start      # taken
        assert not m.change_key(config, "Mod+Nonsense")[0] and m.read(keys) == start  # niri refuses
        assert not m.change_key(config, 'F9 { quit; }')[0] and m.read(keys) == start
        assert m.change_key(config, "Mod+F9")[0] and "    Mod+F9 { spawn" in m.read(keys)
        assert m.change_key(config, "Mod+C")[0]                                   # only a comment had it
        assert "F9" not in m.read(keys) and m.read(keys).count('"mark"') == 1
else:
    print("niri not found, key test skipped")
print("ok")
