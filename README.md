# Installed Apps

See everything installed on your Ubuntu machine in one window. That includes apps App Center doesn't show.

Ubuntu spreads installs across a lot of places, and no single tool lists them all. **Installed Apps** gathers them:

| Source | What it finds |
|---|---|
| Ubuntu packages | apt/deb apps you installed (Ubuntu's own defaults are hidden unless you ask) |
| Snap | snaps, with old revisions counted in the size |
| Flatpak | system and user Flatpaks |
| AppImage | `.AppImage` files in `~`, `~/Applications`, `~/Downloads`, `~/Desktop`, `~/.local/bin`, `/opt`, … |
| Steam games | every Steam library, with real size on disk |
| Web apps | browser "install as app" shortcuts |
| Manual installs | `/opt` folders no package owns, and hand-made launchers |
| Command-line tools | packages you asked for that have no launcher, plus programs in `~/.local/bin` and `/usr/local/bin` |

For each item you get its size, when it was installed, and buttons to **open** it, **show it in Files**, or **remove** it. Removing asks first: packages uninstall through `pkexec`, Steam games through Steam, and loose files (AppImages, launchers) go to the Trash.

## Run it

Needs Python 3 with GTK 4 and libadwaita. Ubuntu 24.04 and later ship them; otherwise run `sudo apt install python3-gi gir1.2-adw-1`.

```sh
git clone https://github.com/Edvinazz/Installed-apps.git
cd Installed-apps
./install.sh        # adds "Installed Apps" to your app grid
# or just: python3 app.py
```

To get a JSON dump instead of the window, run `python3 inventory.py` (add `--all` to include built-in items).

## How "built-in" is decided

A package counts as part of Ubuntu if any of these is true:
- it's a dependency of the `ubuntu-desktop` / `ubuntu-minimal` / `ubuntu-standard` metapackages
- it has `required`, `important` or `standard` priority
- the installer put it there on day one and you never asked for it

Runtime snaps (`core*`, `gnome-*`, `kf6-core24`, …) and Steam's Proton/runtime tools count as built-in too. Turn on **Show built-in** in the sidebar to see them.

## License

MIT
