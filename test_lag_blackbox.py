"""Run: python3 test_lag_blackbox.py"""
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

recorder = m.Recorder()
assert recorder.sample() is None
real = recorder.sample()
assert 0 <= real["cpu"] <= 100 and real["free"] > 0 and real["ram"]
m.verdict([real])
print("ok")
