#!/usr/bin/env python3
"""lag-blackbox: a black box recorder for a Linux desktop that stutters.

  lag-blackbox run        record (start it with your session)
  lag-blackbox mark       save the last minutes and open the report (bind a key to this)
  lag-blackbox window [N] open the newest report, or number N from the list
  lag-blackbox [show N]   the same as text in the terminal
  lag-blackbox list       list saved reports
  lag-blackbox key [KEY]  show or change the key (niri, Hyprland, Sway), for example: lag-blackbox key Mod+Shift+G
"""
import fcntl
import glob
import os
import re
import signal
import sys
import time
from collections import deque

KEEP = 300    # seconds kept in memory and saved
JUDGE = 60    # seconds before the key press that the verdict looks at
MIN_BAD = 3   # a cause must last this many seconds to count

TICK = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
CPUS = os.cpu_count() or 1
STATE = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "lag-blackbox")


def read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def number(path):
    text = read(path).strip()
    return int(text) if text.isdigit() else None


# ---- recording ----

def temp_file():
    for name in glob.glob("/sys/class/hwmon/hwmon*/name"):
        if read(name).strip() in ("coretemp", "k10temp", "zenpower", "cpu_thermal"):
            return os.path.join(os.path.dirname(name), "temp1_input")
    return ""


class Recorder:
    def __init__(self):
        cpu = "/sys/devices/system/cpu/cpu[0-9]*/"
        self.temp = temp_file()
        self.freqs = glob.glob(cpu + "cpufreq/scaling_cur_freq")
        self.throttles = glob.glob(cpu + "thermal_throttle/*_throttle_total_time_ms")
        self.max_khz = number("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
        self.old = None
        self.pids = {}
        self.ram = []
        self.count = 0

    def counters(self):
        c = {"t": time.monotonic()}
        cpu = [int(x) for x in read("/proc/stat").split("\n", 1)[0].split()[1:9]]
        c["all"], c["idle"] = sum(cpu), cpu[3] + cpu[4]
        c["throttle"] = max((number(p) or 0 for p in self.throttles), default=None)
        for kind, line in (("cpu", "some"), ("memory", "some"), ("io", "full")):
            c[kind] = next((int(row.rsplit("=", 1)[1]) for row in read("/proc/pressure/" + kind).splitlines()
                            if row.startswith(line)), None)
        return c

    def processes(self, dt):
        """The three programs using most CPU; processes with one name count together."""
        with_ram = self.count % 5 == 0   # memory changes slowly, so it is read less often
        pids, cpu, ram = {}, {}, {}
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            stat = read(f"/proc/{pid}/stat")
            end = stat.rfind(")")
            if end < 0:
                continue   # the process ended meanwhile
            name, f = stat[stat.find("(") + 1:end], stat[end + 2:].split()
            ticks, born = int(f[11]) + int(f[12]), f[19]
            pids[pid] = (ticks, born)
            before = self.pids.get(pid)
            if before and before[1] == born and ticks > before[0]:
                cpu[name] = cpu.get(name, 0) + ticks - before[0]
            if with_ram:
                m = read(f"/proc/{pid}/statm").split()
                if len(m) > 2:   # without shared pages, or browsers would count them many times
                    ram[name] = ram.get(name, 0) + int(m[1]) - int(m[2])
        self.pids = pids
        if with_ram:
            self.ram = [[n, v * PAGE >> 20] for n, v in sorted(ram.items(), key=lambda x: -x[1])[:3]]
        return [[n, round(100 * v / TICK / dt)] for n, v in sorted(cpu.items(), key=lambda x: -x[1])[:3]]

    def sample(self):
        new, old = self.counters(), self.old
        self.old = new
        dt = new["t"] - old["t"] if old else 1
        top = self.processes(dt)
        self.count += 1
        if not old:
            return None

        def rate(key, scale):
            if new[key] is None or old[key] is None:
                return None
            return round(max(0, new[key] - old[key]) / dt / scale, 1)

        mem = {k: int(v.split()[0]) >> 10 for k, v in
               (row.split(":", 1) for row in read("/proc/meminfo").splitlines())}
        temp, khz = number(self.temp), max((number(p) or 0 for p in self.freqs), default=None)
        return {
            "time": time.time(), "gap": round(dt, 1),
            "temp": temp and temp // 1000, "mhz": khz and khz // 1000,
            "max_mhz": self.max_khz and self.max_khz // 1000,
            "cpu": round(100 * (1 - (new["idle"] - old["idle"]) / max(1, new["all"] - old["all"]))),
            "throttle": rate("throttle", 10),   # ms per second -> %
            "wait_cpu": rate("cpu", 1e4), "wait_mem": rate("memory", 1e4), "wait_io": rate("io", 1e4),
            "free": mem["MemAvailable"], "swap": mem["SwapTotal"] - mem["SwapFree"],
            "top": top, "ram": self.ram,
        }


def lock_file():
    """The recorder keeps this file locked while it runs; its process number is inside."""
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    return open(os.path.join(STATE, "recorder.lock"), "a+")


def locked(file, how):
    try:
        fcntl.flock(file, how | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True


def run():
    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGUSR1])
    lock = lock_file()   # stays open, and so locked, until the recorder ends
    if locked(lock, fcntl.LOCK_EX):
        print("The recorder is already running.", file=sys.stderr)
        return 1
    lock.truncate(0)
    lock.write(str(os.getpid()))
    lock.flush()
    recorder, samples = Recorder(), deque(maxlen=KEEP)
    due = time.monotonic()
    while True:
        if sample := recorder.sample():
            samples.append(sample)
        due = max(due + 1, time.monotonic())   # after a hang, do not try to catch up
        while (left := due - time.monotonic()) > 0:
            if signal.sigtimedwait([signal.SIGUSR1], left) and samples:
                try:
                    save(list(samples))
                except OSError as e:
                    print(e, file=sys.stderr, flush=True)


def save(samples):
    import json
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    name = time.strftime("%Y-%m-%d_%H-%M-%S.json")
    path = os.path.join(STATE, name)
    with open(path + ".part", "w") as f:
        json.dump(samples, f)
    os.replace(path + ".part", path)   # `mark` waits for it, so it must appear complete


def notify(title, body):
    import html
    import subprocess
    print(title)
    try:
        subprocess.run(["notify-send", "-a", "lag-blackbox", "--", title, html.escape(body)], timeout=5)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(e, file=sys.stderr)


# ---- verdict ----

def heat(s):
    if (s["throttle"] or 0) >= 5:
        return True
    return bool(s["temp"] and s["mhz"] and s["max_mhz"] and s["temp"] >= 95
                and s["cpu"] >= 50 and s["mhz"] < 0.7 * s["max_mhz"])


CAUSES = {   # the limits are estimates, not measured truths
    "heat": heat,
    "memory": lambda s: (s["wait_mem"] or 0) >= 10,
    "disk": lambda s: (s["wait_io"] or 0) >= 25,
    "cpu": lambda s: s["cpu"] >= 90,
}


def verdict(samples):
    """Sentences, longest lasting cause first."""
    last = [s for s in samples if s["time"] > samples[-1]["time"] - JUDGE]
    found = []

    def check(cause, sentence):
        bad = [s for s in last if CAUSES[cause](s)]
        if len(bad) >= MIN_BAD:
            found.append((len(bad), f"{sentence(bad)} ({len(bad)} s)"))

    def biggest(bad, key):
        return max((s[key][0] for s in bad if s[key]), key=lambda x: x[1], default=["?", 0])

    check("heat", lambda bad: "Heat slowed the CPU down: {} °C, {} MHz"
          .format(max(s["temp"] or 0 for s in bad), min(s["mhz"] or 0 for s in bad)))
    check("memory",
          lambda bad: "Memory ran short: {} MB free, biggest {} {} MB"
          .format(min(s["free"] for s in bad), *biggest(bad, "ram")))
    check("disk",
          lambda _: "Programs waited for the disk")
    check("cpu",
          lambda bad: "The CPU was full, biggest {} {} %"
          .format(*biggest(bad, "top")))
    gap = max(s["gap"] for s in last)
    if gap >= 3:
        found.append((gap, "The whole computer froze for {} s".format(gap)))
    if found:
        return [text for _, text in sorted(found, key=lambda x: -x[0])]
    hottest = max(s["temp"] or 0 for s in last)
    if hottest >= 95:
        return ["Nothing slowed the computer down, but the CPU was at {} °C".format(hottest)]
    return ["Nothing unusual found in the last minute"]


# ---- showing ----

def spark(values, low, high, worst=max, width=60):
    """One line of bars; each bar is the worst value of its time slice."""
    n = len(values)
    width = min(width, n)
    out = ""
    for i in range(width):
        part = [v for v in values[i * n // width:(i + 1) * n // width] if v is not None]
        level = (worst(part) - low) / ((high - low) or 1) if part else 0
        out += "▁▂▃▄▅▆▇█"[min(7, max(0, int(level * 8)))] if part else " "
    return out


def printable(text):
    """A program can put anything in its own name, also terminal control codes."""
    return "".join(c if c.isprintable() else "?" for c in text)


def reports():
    return sorted(glob.glob(os.path.join(glob.escape(STATE), "*.json")), reverse=True)


def load(path):
    import json
    with open(path) as f:
        return json.load(f)


def lanes(samples):
    """What the graphs show: label, key, unit, lowest, highest, which end is bad, cause."""
    return (
        ("Temperature", "temp", "°C", 40, 105, max, "heat"),
        ("CPU speed", "mhz", "MHz", 0, samples[-1]["max_mhz"] or 5000, min, "heat"),
        ("CPU load", "cpu", "%", 0, 100, max, "cpu"),
        ("Free memory", "free", "MB", 0, max(s["free"] for s in samples), min, "memory"),
        ("Memory wait", "wait_mem", "%", 0, 100, max, "memory"),
        ("Disk wait", "wait_io", "%", 0, 100, max, "disk"))


def show(path):
    samples = load(path)
    end = samples[-1]
    print(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(end["time"])))
    for line in verdict(samples):
        print("  " + printable(line))
    print("\nLast {} s, newest on the right (lowest to highest)"
          .format(round(end["time"] - samples[0]["time"]) + 1))
    for label, key, unit, low, high, worst, _ in lanes(samples):
        values = [s[key] for s in samples]
        known = [v for v in values if v is not None]
        if known:
            print(f"  {label:<14} {spark(values, low, high, worst)}  {min(known):g}–{max(known):g} {unit}")
    print("\nAverage CPU in the last minute (100 % = one core of {})".format(CPUS))
    last, total = samples[-JUDGE:], {}
    for s in last:
        for name, value in s["top"]:
            total[name] = total.get(name, 0) + value
    for name, value in sorted(total.items(), key=lambda x: -x[1])[:3]:
        print(f"  {printable(name):<16} {value / len(last):.0f} %")
    print("\nMost memory")
    for name, value in end["ram"]:
        print(f"  {printable(name):<16} {value} MB")


# ---- window: the paper strip of an old chart recorder in an orange case ----

WIDTH, HEIGHT = 940, 640
LEFT, RIGHT, TOP, LANE = 168, 800, 176, 58   # where the traces are on the paper
CASE, PAPER, GRID, INK, PEN, ALARM = "#F06A1D", "#E9F0E4", "#BCD2BC", "#18242B", "#1D4E89", "#C8102E"


HINT = "Move the mouse over the paper to look back. Left and right arrows: other reports. Esc closes."


def draw(cr, samples, cursor=None, shown=1.0, hint=HINT):
    """Draw a report. cursor: index of the pointed sample; shown: how much of the paper has come out."""
    import gi
    gi.require_version("Pango", "1.0")
    gi.require_version("PangoCairo", "1.0")
    from gi.repository import Pango, PangoCairo

    def color(name, alpha=1.0):
        cr.set_source_rgba(*(int(name[i:i + 2], 16) / 255 for i in (1, 3, 5)), alpha)

    def text(x, y, words, size=14, weight=400, ink=INK, align=0.0, width=None):
        """align: 0 puts the left edge at x, 1 the right edge. Returns the height."""
        layout = PangoCairo.create_layout(cr)
        font = Pango.FontDescription("Adwaita Sans, Inter, Cantarell, sans-serif")
        font.set_absolute_size(size * Pango.SCALE)
        font.set_weight(weight)
        layout.set_font_description(font)
        layout.set_text(printable(words), -1)
        if width:
            layout.set_width(width * Pango.SCALE)
            layout.set_height(-1)
            layout.set_ellipsize(Pango.EllipsizeMode.END)
        w, h = layout.get_pixel_size()
        color(ink)
        cr.move_to(x - w * align, y)
        PangoCairo.show_layout(cr, layout)
        return h

    end = samples[-1]["time"]
    at = samples[-1 if cursor is None else cursor]
    rows = lanes(samples)
    bottom = TOP + LANE * len(rows)

    def across(t):
        return RIGHT - (RIGHT - LEFT) * (end - t) / KEEP

    color(CASE)
    cr.paint()
    lines = verdict(samples)
    y = 26 + text(32, 26, lines[0], 27, 800, width=WIDTH - 64)
    for line in lines[1:4]:
        y += 2 + text(32, y + 2, line, 16, 500, width=WIDTH - 64)

    # paper with feed holes
    color(PAPER)
    cr.rectangle(0, TOP - 30, WIDTH, bottom - TOP + 64)
    cr.fill()
    color(CASE)
    for x in range(12, WIDTH, 24):
        for hole in (TOP - 20, bottom + 24):
            cr.arc(x, hole, 4, 0, 7)
            cr.fill()

    cr.set_line_width(1)
    for ago in range(0, KEEP + 1, 30):
        color(GRID, 1 if ago % 60 == 0 else 0.5)
        x = round(across(end - ago)) + 0.5
        cr.move_to(x, TOP)
        cr.line_to(x, bottom)
        cr.stroke()
        if ago % 60 == 0:
            text(x, bottom, f"−{ago // 60} min" if ago else "key press", 12, align=0.5)

    for i, (label, key, unit, low, high, _, cause) in enumerate(rows):
        base, tall = TOP + LANE * (i + 1) - 6, LANE - 14
        color(GRID)
        cr.move_to(0, base + 6.5)
        cr.line_to(WIDTH, base + 6.5)
        cr.stroke()
        text(32, base - tall / 2 - 11, label, 14, 600)
        value, bad = at[key], CAUSES[cause](at)
        text(WIDTH - 32, base - tall / 2 - 13, "–" if value is None else f"{value:g} {unit}", 17, 700,
             ALARM if bad else INK, align=1)

        cr.save()
        cr.rectangle(LEFT, base - tall - 4, (RIGHT - LEFT) * shown, tall + 8)
        cr.clip()
        color(ALARM, 0.2)
        for s in samples:
            if CAUSES[cause](s):
                step = (RIGHT - LEFT) / KEEP * s["gap"]
                cr.rectangle(across(s["time"]) - step, base - tall - 4, step + 0.5, tall + 8)
        cr.fill()
        color(PEN)
        cr.set_line_width(1.8)
        cr.set_line_join(1)
        down = False   # is the pen on the paper
        for s in samples:
            if s[key] is None:
                down = False
                continue
            level = min(1, max(0, (s[key] - low) / ((high - low) or 1)))
            (cr.line_to if down else cr.move_to)(across(s["time"]), base - tall * level)
            down = True
        cr.stroke()
        cr.restore()
        cr.set_line_width(1)

    color(ALARM)
    x = across(at["time"])
    cr.move_to(x, TOP - 8)
    cr.line_to(x, bottom)
    cr.stroke()
    cr.move_to(x - 6, TOP - 10)
    cr.line_to(x + 6, TOP - 10)
    cr.line_to(x, TOP)
    cr.fill()

    clock = time.strftime("%H:%M:%S", time.localtime(at["time"]))
    text(32, bottom + 46, clock, 17, 800)
    busy = ", ".join(f"{name} {value} %" for name, value in at["top"]) or "–"
    ram = ", ".join(f"{name} {value} MB" for name, value in at["ram"]) or "–"
    text(LEFT, bottom + 44, "CPU: " + busy, 14, 500, width=WIDTH - LEFT - 270)
    text(LEFT, bottom + 65, "Memory: " + ram, 14, 500, width=WIDTH - LEFT - 270)
    text(32, bottom + 91, hint, 13, width=WIDTH - 64)


def window(path):
    os.environ.setdefault("GSK_RENDERER", "cairo")   # starts faster and leaves the GPU to the game
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, Gio, Gtk
    if not Gdk.Display.get_default():   # init_check() can say yes even without one
        raise ImportError("no display")
    view = {"path": path, "samples": [], "cursor": None, "shown": 1.0, "start": None,
            "hint": HINT, "asking": False}
    area = Gtk.DrawingArea(content_width=WIDTH, content_height=HEIGHT)
    area.set_draw_func(lambda _, cr, w, h: draw(cr, view["samples"], view["cursor"], view["shown"], view["hint"]))

    def tick(_, clock):
        view["start"] = view["start"] or clock.get_frame_time()
        left = 1 - min(1, (clock.get_frame_time() - view["start"]) / 700_000)
        view["shown"] = 1 - left ** 3
        area.queue_draw()
        return left > 0

    def put(new, feed):
        view.update(path=new, samples=load(new), cursor=None, shown=1.0, start=None)
        area.update_property([Gtk.AccessibleProperty.LABEL], [". ".join(verdict(view["samples"]))])
        if feed and Gtk.Settings.get_default().props.gtk_enable_animations:
            view["shown"] = 0.0
            area.add_tick_callback(tick)
        area.queue_draw()

    def moved(_, x, y):
        t = view["samples"][-1]["time"] - KEEP * (RIGHT - x) / (RIGHT - LEFT)
        view["cursor"] = min(range(len(view["samples"])), key=lambda i: abs(view["samples"][i]["time"] - t))
        area.queue_draw()

    def left(_):
        view["cursor"] = None
        area.queue_draw()

    button = Gtk.Button(halign=Gtk.Align.END, valign=Gtk.Align.END, margin_end=32, margin_bottom=38)

    def ask(asking, hint=HINT):
        """Start or stop waiting for a new key. Meanwhile niri must not act on the keys itself."""
        view.update(asking=asking, hint=hint)
        surface = app.get_active_window().get_surface()
        if asking:
            surface.inhibit_system_shortcuts(None)
        else:
            surface.restore_system_shortcuts()
        ok, now = change_key()
        button.set_label("Press the new keys" if asking else f"Change key ({now})" if ok else "Set a key")
        area.queue_draw()

    def key(_, value, code, state):
        if view["asking"]:
            _, value, *_ = area.get_display().translate_key(code, 0, 0)   # the key without Shift, first layout
            name, held = Gdk.keyval_name(value) or "", Gdk.ModifierType
            if re.match(r"(Shift|Control|Alt|Super|Meta|Hyper)_|ISO_|Caps_Lock|Num_Lock", name):
                return True   # wait for the key itself
            if name == "Escape":
                ask(False)
            elif new := combination(name, *(bool(state & m) for m in (
                    held.CONTROL_MASK, held.ALT_MASK, held.SHIFT_MASK, held.SUPER_MASK))):
                ask(False, change_key(new)[1].split("\n")[0])
            else:
                view["hint"] = "That key is needed for typing. Hold Mod (the Windows key), Ctrl or Alt with it. Esc cancels."
                area.queue_draw()
            return True
        if value == Gdk.KEY_Escape:
            app.quit()
        elif value in (Gdk.KEY_Left, Gdk.KEY_Right):
            files = reports()   # newest first
            i = (files.index(view["path"]) if view["path"] in files else 0) + (1 if value == Gdk.KEY_Left else -1)
            if 0 <= i < len(files):
                put(files[i], False)
        else:
            return False
        return True

    def opened(_, files, count, hint):
        if not app.get_active_window():
            css = Gtk.CssProvider()
            css.load_from_data(f"""button {{ background: {INK}; color: {PAPER}; border: none; box-shadow: none;
                                   border-radius: 4px; padding: 7px 14px; font-weight: 600; }}
                                   button:hover {{ background: #000000; }}
                                   button:focus-visible {{ outline: 2px solid {PAPER}; }}""".encode())
            Gtk.StyleContext.add_provider_for_display(area.get_display(), css, 800)
            over = Gtk.Overlay(child=area)
            if key_changer():
                over.add_overlay(button)
            win = Gtk.ApplicationWindow(application=app, title="lag-blackbox", resizable=False, decorated=False, child=over)
            keys, mouse = Gtk.EventControllerKey(), Gtk.EventControllerMotion()
            keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)   # before the button sees them
            keys.connect("key-pressed", key)
            button.connect("clicked", lambda _: ask(
                not view["asking"], "Hold Mod (the Windows key), Ctrl or Alt and press a key. Esc cancels."
                if not view["asking"] else HINT))
            mouse.connect("motion", moved)
            mouse.connect("leave", left)
            win.add_controller(keys)
            area.add_controller(mouse)
        put(files[0].get_path(), True)
        app.get_active_window().present()
        ask(False)

    # one window: a second key press shows its report in the window that is already open
    app = Gtk.Application(application_id="io.github.karl9721.LagBlackbox", flags=Gio.ApplicationFlags.HANDLES_OPEN)
    app.connect("open", opened)
    return app.run(["lag-blackbox", path])


def present(path):
    try:
        return window(path)
    except (ImportError, ValueError):   # no GTK 4 here
        lines = verdict(load(path))
        notify(lines[0], "\n".join(lines[1:] + ["Details: lag-blackbox"]))
        return 0


def mark():
    def newest():
        return [(p, os.stat(p).st_mtime_ns) for p in reports()[:1]]

    before = newest()
    with lock_file() as lock:
        lock.seek(0)
        pid = lock.read()
        if not locked(lock, fcntl.LOCK_SH) or not pid:
            notify("lag-blackbox is not recording", "Start it with: lag-blackbox run")
            return 1
        os.kill(int(pid), signal.SIGUSR1)
    until = time.monotonic() + 10   # long, because the computer may be stuttering right now
    while time.monotonic() < until:
        if (now := newest()) != before:
            return present(now[0][0])
        time.sleep(0.05)
    notify("The report was not saved", "Is the disk full? See what lag-blackbox run prints.")
    return 1


# ---- the key (Wayland leaves keys to the compositor, so this edits its config) ----

BIND = re.compile(r'^(\s*)([A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*)(\s[^{}]*\{.*)$')


def same_key(key):
    other = {"super": "mod", "win": "mod", "logo": "mod", "mod4": "mod", "control": "ctrl", "mod1": "alt"}
    return frozenset(other.get(part, part) for part in key.lower().split("+"))


def niri_files(path):
    """The config and everything it includes."""
    files, todo = [], [path]
    while todo:
        path = os.path.realpath(todo.pop())
        if path in files or not os.path.isfile(path):
            continue
        files.append(path)
        for name in re.findall(r'^\s*include\s+(?:optional=true\s+)?"([^"]+)"', read(path), re.M):
            todo.append(os.path.join(os.path.dirname(path), os.path.expanduser(name)))
    return files


def niri_config():
    return os.environ.get("NIRI_CONFIG") or config_dir("niri", "config.kdl")


def combination(name, ctrl, alt, shift, mod):
    """A pressed key as "Mod+Shift+G", or None if it would get in the way of normal typing."""
    if not (ctrl or alt or mod or re.fullmatch(r"F\d+|XF86\w+|Pause|Print|Scroll_Lock", name)):
        return None
    held = [word for word, down in (("Mod", mod), ("Ctrl", ctrl), ("Alt", alt), ("Shift", shift)) if down]
    return "+".join(held + [name.upper() if len(name) == 1 else name])


def change_key(key=None):
    """Find the key (key=None) or change it. Returns (worked, the key or a message)."""
    change = key_changer()
    if not change:
        return False, "Set the key in your desktop's own settings. The command is: lag-blackbox mark"
    if key and not re.fullmatch(r"[A-Za-z0-9_]+(\+[A-Za-z0-9_]+)*", key):
        return False, "Write the key like this: Mod+Shift+G"
    try:
        return change(key)
    except (OSError, ValueError, KeyError) as e:   # a read-only config, or no answer from the compositor
        return False, f"The key was not changed: {e}"


def spell(key, words):
    """Split "Mod+Shift+G" into the compositor's own words for the held keys, and the last key."""
    *held, letter = key.split("+")
    held = same_key("+".join(held)) if held else frozenset()
    if unknown := held - {"mod", "ctrl", "alt", "shift"}:
        raise ValueError(f"{', '.join(unknown)} is not Mod, Ctrl, Alt or Shift")
    return [word for name, word in zip(("mod", "ctrl", "alt", "shift"), words) if name in held], letter


def key_changer():
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return change_hyprland
    if os.environ.get("SWAYSOCK"):
        return change_sway
    if os.path.isfile(niri_config()):
        return lambda key: change_niri(niri_config(), key)
    return None


def output(*command):
    import subprocess
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        raise OSError(f"{command[0]} did not answer") from None
    return done.returncode == 0, (done.stdout + done.stderr).strip()


def config_dir(*names):
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), *names)


def own_file(main, name, comment, include, line, accepted):
    """Keep our key in a small file of its own, included from the main config.

    accepted() makes the compositor load it and returns what went wrong; then everything is put back."""
    path = os.path.join(os.path.dirname(main), name)
    before, size = None, os.path.getsize(main)
    if os.path.exists(path):
        with open(path, "rb") as f:
            before = f.read()
    text = read(main)
    try:
        with open(path, "w") as f:
            f.write(f"{comment} Written by lag-blackbox\n{line}\n")
        if include not in text.split("\n"):
            with open(main, "a") as f:
                f.write(("" if text.endswith("\n") or not text else "\n") + include + "\n")
        problem = accepted()
    except Exception as e:   # whatever went wrong, the user's config must be put back
        problem = str(e) or repr(e)
    if problem:
        os.truncate(main, size)   # we only ever add to the end
        if before is not None:
            with open(path, "wb") as f:
                f.write(before)
        elif os.path.exists(path):
            os.remove(path)
        try:
            accepted()   # load the old state again
        except (OSError, ValueError):
            pass
    return problem


def by_hand(path, text):
    """A line the user wrote for us. We leave it alone, and two keys would only confuse."""
    if re.search(r"^(?!\s*(#|--)).*lag[-_]blackbox(\.py)?\W+mark\b", text, re.M):
        return f"The key is set by hand in {path}. Change it there, or delete that line and try again."
    return None


def change_hyprland(key):
    import json
    import shlex
    main = os.environ.get("HYPRLAND_CONFIG") or next(
        (p for p in (config_dir("hypr", "hyprland.lua"), config_dir("hypr", "hyprland.conf")) if os.path.isfile(p)), "")
    if not os.path.isfile(main):
        return False, "The Hyprland config was not found."
    lua = main.endswith(".lua")
    name = "lag-blackbox.lua" if lua else "lag-blackbox.conf"
    own = read(os.path.join(os.path.dirname(main), name))
    found = re.search(r'^hl\.bind\("([^"]+)"', own, re.M) if lua else re.search(r"^bind = ([^,]*, [^,]+),", own, re.M)
    names = {"SUPER": "Mod", "CTRL": "Ctrl", "ALT": "Alt", "SHIFT": "Shift"}
    now = "+".join(names.get(w, w) for w in re.split(r"[\s+,]+", found[1].strip(" ,"))) if found else None
    if key is None:
        return bool(now), now or "No key yet. Set one with: lag-blackbox key Mod+Shift+G"
    folder = os.path.dirname(main)
    for path in glob.glob(os.path.join(glob.escape(folder), "**", "*" + os.path.splitext(main)[1]), recursive=True):
        if path != os.path.join(folder, name) and (problem := by_hand(path, read(path))):
            return False, problem
    held, letter = spell(key, ("SUPER", "CTRL", "ALT", "SHIFT"))
    mask = sum({"SHIFT": 1, "CTRL": 4, "ALT": 8, "SUPER": 64}[h] for h in held)

    def bound():
        ok, said = output("hyprctl", "binds", "-j")
        if not ok or not said.startswith("["):
            raise OSError(said or "Hyprland did not answer")
        return any(b["modmask"] == mask and b["key"].lower() == letter.lower() and not b["submap"]
                   for b in json.loads(said))

    if bound() and not (now and same_key(now) == same_key(key)):
        return False, f"{key} is already used in Hyprland."
    command = shlex.quote(os.path.abspath(__file__)) + " mark"

    def accepted():
        output("hyprctl", "reload")
        for _ in range(20):
            if bound():
                return ""
            time.sleep(0.1)
        return output("hyprctl", "configerrors")[1] or "the key did not appear"

    if lua:
        problem = own_file(main, name, "--", 'pcall(require, "lag-blackbox")',
                           f'hl.bind("{" + ".join(held + [letter])}", hl.dsp.exec_cmd({json.dumps(command)}))', accepted)
    else:
        problem = own_file(main, name, "#", "source = ./lag-blackbox.conf",
                           f"bind = {' '.join(held)}, {letter}, exec, {command}", accepted)
    if problem:
        return False, f"Hyprland did not accept {key}, so nothing was changed.\n{problem}"
    return True, f"{key} now opens the report."


def sway_lines(path, values, seen):
    """(file, words) of every line outside `mode` blocks, with $variables filled in and includes followed."""
    if os.path.realpath(path) in seen:
        return
    seen.add(os.path.realpath(path))
    blocks = []
    for line in read(path).replace("\\\n", " ").split("\n"):
        start, rest = re.match(r"(\s*set\s+\S+)?(.*)", line).groups()   # the name being set stays as it is
        for name in sorted(values, key=len, reverse=True):
            rest = rest.replace(name, values[name])
        words = ((start or "") + rest).split()
        if not words or words[0].startswith("#"):
            continue
        if words[-1] == "{":
            blocks.append(words[0])
        elif words[0] == "}":
            del blocks[-1:]
        elif "mode" in blocks:
            continue
        elif words[0] == "set" and len(words) > 2:
            values[words[1]] = " ".join(words[2:]).strip("\"'")
        elif words[0] == "include":
            if "$(" in line or "`" in line:
                yield path, ["unchecked"]   # Sway would run a command here; we do not
                continue
            pattern = os.path.expandvars(os.path.expanduser(" ".join(words[1:]).strip("\"'")))
            for file in sorted(glob.glob(os.path.join(os.path.dirname(path), pattern))):
                yield from sway_lines(file, values, seen)
        else:
            yield path, blocks[-1:] + words if blocks else words


def change_sway(key):
    import json
    import shlex
    main = json.loads(output("swaymsg", "-t", "get_version", "-r")[1]).get("loaded_config_file_name") or config_dir("sway", "config")
    own, now, taken, hand = os.path.join(os.path.dirname(main), "lag-blackbox.conf"), None, None, None
    note = ""
    for path, words in sway_lines(main, {}, set()):
        words = [w for w in words if not w.startswith("--")]
        if words[0] == "unchecked":
            note = f"\nCould not check whether an include with a command in {path} uses it too."
        if words[0] != "bindsym" or len(words) < 3:
            continue
        if os.path.realpath(path) == os.path.realpath(own):
            now = "+".join({"Mod4": "Mod", "Mod1": "Alt"}.get(w, w.upper() if len(w) == 1 else w) for w in words[1].split("+"))
            continue
        hand = hand or by_hand(path, " ".join(words))
        if key and same_key(words[1]) == same_key(key):
            taken = " ".join(words)
    if key is None:
        return bool(now), now or "No key yet. Set one with: lag-blackbox key Mod+Shift+G"
    if hand or taken:
        return False, hand or f"{key} is already used: {taken}"
    if not os.access(main, os.W_OK):
        return False, f"{main} cannot be changed. Copy it to {config_dir('sway', 'config')}, log in again and retry."
    held, letter = spell(key, ("Mod4", "Ctrl", "Mod1", "Shift"))
    combo = "+".join(held + [letter.lower() if len(letter) == 1 else letter])

    def accepted():
        # reload does not report mistakes in included files, so our own file is checked by itself first
        if os.path.isfile(own):
            ok, said = output("env", "WLR_BACKENDS=headless", "sway", "-C", "-c", own)
            if not ok:
                return said or "the key is not valid"
        ok, said = output("swaymsg", "reload")
        return "" if ok else said or "reload failed"

    problem = own_file(main, "lag-blackbox.conf", "#", "include lag-blackbox.conf",
                       f"bindsym {combo} exec {shlex.quote(os.path.abspath(__file__))} mark", accepted)
    if problem:
        return False, f"Sway did not accept {key}, so nothing was changed.\n{problem}"
    return True, f"{key} now opens the report." + note


def change_niri(config, key=None):
    import subprocess
    texts = {path: read(path) for path in niri_files(config)}
    if not texts:
        return False, f"No niri config at {config}. In another compositor, bind a key to: lag-blackbox mark"
    ours, taken = None, None
    for path, text in texts.items():
        for i, line in enumerate(text.split("\n")):
            if not (m := BIND.match(line)):
                continue
            if re.search(r'lag[-_]blackbox(\.py)?"?\s+"?mark\b', line):
                ours = (path, i, m)
            elif key and same_key(m[2]) == same_key(key):
                taken = line.strip()
    if key is None:
        return bool(ours), ours[2][2] if ours else "No key yet. Set one with: lag-blackbox key Mod+Shift+G"
    if not re.fullmatch(r"[A-Za-z0-9_]+(\+[A-Za-z0-9_]+)*", key):
        return False, "Write the key like this: Mod+Shift+G"
    if taken:
        return False, f"{key} is already used: {taken}"
    if ours:
        path, i, m = ours
        lines = texts[path].split("\n")
        lines[i] = m[1] + key + m[3]
    else:
        path, i = next(((p, i) for p, t in texts.items() for i, line in enumerate(t.split("\n"))
                        if re.match(r"\s*binds\s*\{\s*$", line)), (None, 0))
        if not path:
            return False, "No binds section found in the niri config."
        lines = texts[path].split("\n")
        lines.insert(i + 1, f'    {key} {{ spawn "{os.path.abspath(__file__)}" "mark"; }}')
    with open(path, "w") as f:
        f.write("\n".join(lines))
    try:
        check = subprocess.run(["niri", "validate", "-c", config], capture_output=True, text=True)
        problem = check.stderr.strip() if check.returncode else ""
    except OSError as e:
        problem = str(e)
    if problem:
        with open(path, "w") as f:
            f.write(texts[path])
        return False, f"niri did not accept {key}, so nothing was changed.\n{problem}"
    return True, f"{key} now opens the report."


def main(args):
    if args == ["run"]:
        return run()
    elif args == ["mark"]:
        return mark()
    elif args[:1] == ["key"] and len(args) <= 2:
        ok, message = change_key(*args[1:])
        print(message)
        return 0 if ok else 1
    elif args == ["list"]:
        for i, path in enumerate(reports(), 1):
            print(f"{i:>3}  {os.path.basename(path)[:-5].replace('_', ' ')}  {printable(verdict(load(path))[0])}")
    elif not args or (args[0] in ("show", "window") and (len(args) == 1 or len(args) == 2 and args[1].isdigit())):
        files, n = reports(), int(args[1]) if len(args) == 2 else 1
        if not 1 <= n <= len(files):
            print("No such report. Save one with: lag-blackbox mark")
            return 1
        if args[:1] == ["window"]:
            return present(files[n - 1])
        show(files[n - 1])
    else:
        print(__doc__.strip())
        return 0 if args in (["-h"], ["--help"]) else 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
