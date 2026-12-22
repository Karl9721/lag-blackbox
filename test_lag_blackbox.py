"""Run: python3 test_lag_blackbox.py"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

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

with tempfile.TemporaryDirectory() as folder:   # recorder and key press, with no other program to help (empty PATH)
    def start(word, how):
        return how([sys.executable, m.__file__, word], env={"XDG_STATE_HOME": folder, "HOME": folder, "PATH": ""},
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    assert "not recording" in start("mark", subprocess.run).stdout
    recorder = start("run", subprocess.Popen)
    try:
        time.sleep(2.5)
        assert "already running" in start("run", subprocess.run).stderr
        done = start("mark", subprocess.run)
        assert done.returncode == 0 and len(os.listdir(os.path.join(folder, "lag-blackbox"))) == 2, done
    finally:
        recorder.kill()
        recorder.communicate()
    assert "not recording" in start("mark", subprocess.run).stdout   # a dead recorder's number is not used

with tempfile.TemporaryDirectory() as folder:   # Sway and Hyprland keys, with the compositor itself played by this test
    def put(name, text):
        with open(os.path.join(folder, name), "w", newline="") as f:
            f.write(text)
        return os.path.join(folder, name)

    main = put("config", 'set $hyper "Mod4"\nset $ws $hyper+Shift\ninclude keys\nmode "resize" {\nbindsym $ws+h kill\n}\r\nend')
    put("keys", "bindsym --release $ws+b kill\n")
    lines = [w for _, w in m.sway_lines(main, {}, set())]
    assert ["bindsym", "--release", "Mod4+Shift+b", "kill"] in lines and not any("Mod4+Shift+h" in w for w in lines)

    def fail():
        raise RuntimeError("no answer")
    start = open(main, "rb").read()
    calls = iter([fail, lambda: ""])   # fails while loading the new key, works when the old state is loaded again
    assert m.own_file(main, "own", "#", "include own", "x", lambda: next(calls)()) == "no answer"
    assert open(main, "rb").read() == start and not os.path.exists(os.path.join(folder, "own"))
    assert m.own_file(main, "own", "#", "include own", "first", lambda: "") == ""
    after = open(main, "rb").read()
    assert after == start + b"\ninclude own\n"
    assert m.own_file(main, "own", "#", "include own", "second", lambda: "refused") == "refused"
    assert open(main, "rb").read() == after and "first" in m.read(os.path.join(folder, "own"))
    assert m.by_hand("x", "bind = SUPER, F9, exec, ~/bin/lag-blackbox mark") and not m.by_hand("x", "# lag-blackbox mark")

assert m.spell("Super+Shift+g", ("SUPER", "CTRL", "ALT", "SHIFT")) == (["SUPER", "SHIFT"], "g")
try:
    m.spell("Shfit+g", ("SUPER", "CTRL", "ALT", "SHIFT"))
    raise SystemExit("a wrong name was accepted")
except ValueError:
    pass

if shutil.which("niri"):
    with tempfile.TemporaryDirectory() as folder:
        config, keys = os.path.join(folder, "config.kdl"), os.path.join(folder, "keys.kdl")
        start = 'binds {\n    Mod+B { spawn "browser"; }\n    // Mod+C { spawn "old"; }\n}\n'
        for path, text in ((config, 'include "./keys.kdl"\n'), (keys, start)):
            with open(path, "w") as f:
                f.write(text)
        assert not m.change_niri(config, "Super+b")[0] and m.read(keys) == start      # taken
        assert not m.change_niri(config, "Mod+Nonsense")[0] and m.read(keys) == start  # niri refuses
        assert not m.change_niri(config, 'F9 { quit; }')[0] and m.read(keys) == start
        assert m.change_niri(config, "Mod+F9")[0] and "    Mod+F9 { spawn" in m.read(keys)
        assert m.change_niri(config, "Mod+C")[0]                                   # only a comment had it
        assert "F9" not in m.read(keys) and m.read(keys).count('"mark"') == 1
else:
    print("niri not found, key test skipped")
print("ok")
