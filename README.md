# lag-blackbox

A black box recorder for a Linux desktop. When the computer stutters, press a key and it tells you why.

![The report window: an orange recorder with a paper strip of graphs](window.png)

The picture shows made-up data. Red marks the seconds when something was wrong. Move the mouse over the paper to see any second of the last five minutes and which programs were busy then.

It measures once a second and keeps the last five minutes in memory. Nothing is written to disk until you press the key, and nothing is ever sent anywhere. On a 2015 laptop the recorder used about 13 MB of memory and 2 % of one CPU core.

## Install

Needs Linux and Python 3.8 or newer. The window needs GTK 4 with PyGObject and pycairo (Arch: `gtk4 python-gobject python-cairo`); without them you get a notification through `notify-send`. No root.

```sh
install -Dm755 lag_blackbox.py ~/.local/bin/lag-blackbox
```

Then let the recorder start with your session.

With systemd:

```sh
install -Dm644 lag-blackbox.service ~/.config/systemd/user/lag-blackbox.service
systemctl --user daemon-reload
systemctl --user enable --now lag-blackbox
```

Without systemd, add it to the autostart of your desktop. In the niri config (use your own home folder):

```kdl
spawn-at-startup "/home/you/.local/bin/lag-blackbox" "run"
```

In Hyprland: `exec-once = ~/.local/bin/lag-blackbox run`. In Sway: `exec ~/.local/bin/lag-blackbox run`.

Then choose a key. In niri, Hyprland and Sway:

```sh
lag-blackbox key Mod+Shift+G
```

`Mod` is the Windows key. To change the key later, click "Change key" in the report window and press the new keys, or run the command again. A key that is already used in the compositor is refused, and if the compositor does not accept the new key, your config is put back as it was.

What it changes:

- niri: one line in your `binds` section.
- Hyprland: a file `lag-blackbox.lua` (or `lag-blackbox.conf` in old versions) beside your config, and one line at the end of your config that loads it.
- Sway: the same with `lag-blackbox.conf`.

In another desktop (GNOME, KDE), bind a key to `lag-blackbox mark` in its own settings.

## Use

| Command | What it does |
|---|---|
| `lag-blackbox mark` | save a report and open it |
| `lag-blackbox window` | open the newest report; add a number for an older one |
| `lag-blackbox` | the newest report as text in the terminal |
| `lag-blackbox list` | list all reports |
| `lag-blackbox key` | show the key; add a key to change it |
| `lag-blackbox show 3` | report 3 from the list as text |

Reports are in `~/.local/state/lag-blackbox`. They contain the names of running programs, so look before you share one. Old reports are not deleted automatically.

## Limits

- It measures once a second, so it cannot see a hitch of a single frame.
- It does not measure GPU load. If the GPU is the limit, it finds nothing.
- The limits behind the verdict are estimates. The graphs show the measurements themselves.
- Memory and disk waiting need a kernel with PSI (`/proc/pressure`). The exact heat counter is Intel only; elsewhere heat is judged from temperature and clock speed.

## Test

```sh
python3 test_lag_blackbox.py
```

## License

MIT
