#!/usr/bin/env python3
"""Find everything installed on an Ubuntu machine.

Covers apt packages, snaps, Flatpaks, AppImages, Steam games, browser web apps,
manual installs (/opt, hand-made launchers) and command-line tools you added yourself.

Run directly for a JSON dump:  python3 inventory.py [--all]
"""
import glob
import gzip
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio  # noqa: E402

HOME = os.path.expanduser("~")
C_LOCALE = {**os.environ, "LC_ALL": "C"}  # stable, parseable command output

SOURCES = {
    "apt": "Ubuntu packages",
    "snap": "Snap",
    "flatpak": "Flatpak",
    "appimage": "AppImage",
    "steam": "Steam games",
    "webapp": "Web apps",
    "manual": "Manual installs",
    "cli": "Command-line tools",
}


@dataclass
class Item:
    key: str                  # unique, e.g. "snap:firefox"
    name: str
    source: str               # a key of SOURCES
    builtin: bool = False     # part of Ubuntu, a runtime or a helper rather than something you installed
    version: str = ""
    size: int = -1            # bytes on disk, -1 when unknown
    installed: float = 0      # epoch seconds, best guess
    path: str = ""            # file or folder to reveal in Files
    icon: str = ""            # Gio icon string: themed name or file path
    desktop_id: str = ""      # launcher to start it with
    exec_path: str = ""       # or a program to run directly (AppImages)
    launch_uri: str = ""      # or a URI to open (Steam games without a launcher)
    remove: list = field(default_factory=list)  # uninstall command, if any
    trash: str = ""           # otherwise: a file that removing moves to the Trash
    summary: str = ""
    extra: str = ""           # short detail shown under the name


# Helpers

def run(cmd, timeout=60):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=C_LOCALE).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def read_text(path):
    try:
        with (gzip.open(path, "rt") if path.endswith(".gz") else open(path)) as f:
            return f.read()
    except OSError:
        return ""


def mtime(*paths):
    for p in paths:
        try:
            return os.stat(p).st_mtime
        except OSError:
            pass
    return 0


def file_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return -1


def du(path):
    try:
        return int(run(["du", "-sb", path]).split()[0])
    except (ValueError, IndexError):
        return -1


def parse_size(text):
    """'1.2 GB' -> bytes."""
    m = re.match(r"([\d.,]+)\s*([kMGT]?B|bytes)", text.strip())
    if not m:
        return -1
    units = {"bytes": 1, "B": 1, "kB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}
    return int(float(m.group(1).replace(",", ".")) * units[m.group(2)])


def short(path):
    return path.replace(HOME, "~", 1) if path.startswith(HOME) else path


def dpkg_owners(paths):
    """{path: package} for the paths that belong to an installed package."""
    owners = {}
    paths = list(paths)
    for i in range(0, len(paths), 200):
        for line in run(["dpkg", "-S", *paths[i:i + 200]]).splitlines():
            if ": " in line:
                pkgs, path = line.split(": ", 1)
                owners[path] = pkgs.split(",")[0].split(":")[0].strip()
    return owners


def opt_dirs():
    return sorted(os.path.join("/opt", d) for d in os.listdir("/opt")) if os.path.isdir("/opt") else []


def desktop_entries():
    """Every launcher the desktop knows about."""
    entries = []
    for info in Gio.AppInfo.get_all():
        if not isinstance(info, Gio.DesktopAppInfo):
            continue
        icon = info.get_icon()
        entries.append({
            "id": info.get_id() or "",
            "file": info.get_filename() or "",
            "name": info.get_display_name() or "",
            "icon": icon.to_string() if icon else "",
            "exec": info.get_string("Exec") or "",
            "hidden": info.get_nodisplay() or not info.should_show(),
            "summary": info.get_description() or "",
        })
    return entries


def pick_launcher(entries, prefer=""):
    """The launcher that best represents an app: visible ones first, then one whose id mentions `prefer`."""
    if not entries:
        return None
    visible = [e for e in entries if not e["hidden"]] or entries
    return next((e for e in visible if prefer and prefer in e["id"].lower()), visible[0])


# apt

UBUNTU_METAPACKAGES = ["ubuntu-desktop", "ubuntu-desktop-minimal", "ubuntu-standard", "ubuntu-minimal",
                       "ubuntu-server"]
SYSTEM_PACKAGE = re.compile(
    r"^(language-pack-|gnome-user-docs-|hunspell-|hyphen-|mythes-|wamerican|wbritish|grub|shim|linux-|"
    r"efibootmgr|os-prober|ubuntu-|init$|systemd|snapd$|flatpak$|apt|dpkg|ca-certificates)")


def apt_history():
    """(packages the installer added on day one, packages a user explicitly asked apt for)."""
    def rotation(path):  # history.log, history.log.1.gz, … -> oldest first
        m = re.search(r"\.log\.(\d+)", path)
        return -int(m.group(1)) if m else 0

    text = "\n\n".join(read_text(p) for p in sorted(glob.glob("/var/log/apt/history.log*"), key=rotation))
    installer, requested = set(), set()
    first_day = None
    for block in text.split("\n\n"):
        date = re.search(r"Start-Date: (\S+)", block)
        install = re.search(r"^Install: (.*)$", block, re.M)
        if not date:
            continue
        first_day = first_day or date.group(1)
        if not install:
            continue
        pkgs = re.findall(r"([^\s,()]+?)(?::\w+)? \(([^)]*)\)", install.group(1))
        if "Requested-By:" in block:
            requested.update(name for name, note in pkgs if "automatic" not in note)
        elif date.group(1) == first_day:
            installer.update(name for name, _ in pkgs)
    return installer, requested


def ubuntu_defaults():
    out = run(["apt-cache", "depends", "--no-suggests", "--no-conflicts", "--no-breaks", "--no-replaces",
               "--no-enhances", *UBUNTU_METAPACKAGES])
    return set(re.findall(r"(?:Depends|Recommends): <?([\w.+-]+)", out))


def scan_apt(entries, items):
    """Apt apps and tools. Returns system launchers that no package owns (handled as manual installs)."""
    fmt = "${Package}\t${Version}\t${Installed-Size}\t${db:Status-Abbrev}\t${Priority}\t${Essential}\t${binary:Summary}\n"
    pkgs = {}
    for line in run(["dpkg-query", "-W", "-f", fmt]).splitlines():
        name, version, kib, status, priority, essential, summary = (line.split("\t") + [""] * 7)[:7]
        if status.startswith("ii"):
            pkgs[name] = {"version": version, "size": int(kib or 0) * 1024, "summary": summary,
                          "core": priority in ("required", "important", "standard") or essential == "yes"}
    installer, requested = apt_history()
    defaults = ubuntu_defaults()
    manual = set(run(["apt-mark", "showmanual"]).split())

    def builtin(pkg):
        return (pkg in defaults or pkgs.get(pkg, {}).get("core") or bool(SYSTEM_PACKAGE.match(pkg))
                or (pkg in installer and pkg not in requested))

    def installed_at(pkg):
        return mtime(*glob.glob(f"/var/lib/dpkg/info/{pkg}.list") + glob.glob(f"/var/lib/dpkg/info/{pkg}:*.list"))

    # Some packages (Chrome, Warp, Docker Desktop…) put almost everything in /opt and under-report their size.
    for path, pkg in dpkg_owners(opt_dirs()).items():
        if pkg in pkgs and pkgs[pkg]["size"] < 5_000_000:
            pkgs[pkg]["size"] = max(pkgs[pkg]["size"], du(path))

    system = [e for e in entries if e["file"].startswith(("/usr/share/applications/", "/usr/local/share/applications/"))]
    owners = dpkg_owners(e["file"] for e in system)
    by_pkg, unowned = {}, []
    for e in system:
        pkg = owners.get(e["file"])
        if pkg:
            by_pkg.setdefault(pkg, []).append(e)
        else:
            unowned.append(e)

    for pkg, launchers in by_pkg.items():
        main = pick_launcher(launchers, prefer=pkg)
        more = len([e for e in launchers if not e["hidden"]]) - 1
        info = pkgs.get(pkg, {})
        items.append(Item(
            key=f"apt:{pkg}", name=main["name"], source="apt", builtin=builtin(pkg) or main["hidden"],
            version=info.get("version", ""), size=info.get("size", -1), installed=installed_at(pkg),
            path=main["file"], icon=main["icon"], desktop_id=main["id"],
            remove=["pkexec", "apt-get", "remove", "-y", pkg], summary=info.get("summary") or main["summary"],
            extra=f"package {pkg}" + (f" · {more} more launchers" if more > 0 else "")))

    # Packages you asked for that have no launcher are command-line tools.
    for pkg in sorted((manual | requested) - set(by_pkg)):
        if pkg not in pkgs or builtin(pkg):
            continue
        if pkg.startswith("lib") or pkg.endswith(("-dev", "-doc", "-common", "-data", "-dkms")):
            continue
        info = pkgs[pkg]
        items.append(Item(
            key=f"apt:{pkg}", name=pkg, source="cli", version=info["version"], size=info["size"],
            installed=installed_at(pkg), summary=info["summary"], icon="utilities-terminal",
            remove=["pkexec", "apt-get", "remove", "-y", pkg], extra="apt package"))
    return unowned


# Snap

SNAP_RUNTIME = re.compile(r"^(core\d*|bare|snapd|gtk-common-themes|gnome-\d+(-\d+)*|kde-frameworks.*|"
                          r"mesa-.*|gpu-.*|cups|.*-themes)$")


def scan_snap(entries, items):
    launchers = {}
    for e in entries:
        if e["file"].startswith("/var/lib/snapd/desktop/applications/"):
            launchers.setdefault(os.path.basename(e["file"]).split("_")[0], []).append(e)

    revisions = {}  # name -> [{version, rev, active, notes}]
    for line in run(["snap", "list", "--all"]).splitlines()[1:]:
        cols = line.split()
        if len(cols) >= 4:
            revisions.setdefault(cols[0], []).append(
                {"version": cols[1], "rev": cols[2], "active": "disabled" not in cols[-1], "notes": cols[-1]})

    for name, revs in revisions.items():
        active = next((r for r in revs if r["active"]), revs[0])
        snap_file = f"/var/lib/snapd/snaps/{name}_{active['rev']}.snap"
        size = sum(max(file_size(f"/var/lib/snapd/snaps/{name}_{r['rev']}.snap"), 0) for r in revs) or -1
        # Content snaps (kf6-core24, gnome-46-2404, …) ship no apps of their own.
        has_apps = re.search(r"^apps:", read_text(f"/snap/{name}/current/meta/snap.yaml"), re.M) is not None
        runtime = (bool(SNAP_RUNTIME.match(name)) or active["notes"] in ("base", "snapd", "gadget", "kernel")
                   or (not has_apps and name not in launchers))
        main = pick_launcher(launchers.get(name, []))
        old = len(revs) - 1
        items.append(Item(
            key=f"snap:{name}", name=main["name"] if main else name,
            source="snap" if main or runtime else "cli", builtin=runtime,
            version=active["version"], size=size, installed=mtime(snap_file), path=f"/snap/{name}/current",
            icon=main["icon"] if main else ("package-x-generic" if runtime else "utilities-terminal"),
            desktop_id=main["id"] if main else "", remove=[] if runtime else ["pkexec", "snap", "remove", name],
            summary=main["summary"] if main else "",
            extra=f"snap {name}" + (f" · incl. {old} old version{'s' * (old > 1)}" if old else "")))


# Flatpak

def scan_flatpak(entries, items):
    launchers = {e["id"].removesuffix(".desktop"): e for e in entries
                 if "/flatpak/exports/share/applications/" in e["file"]}
    out = run(["flatpak", "list", "--app", "--columns=application,name,version,size,installation"])
    for line in out.splitlines():
        cols = line.split("\t")
        if len(cols) < 5:
            continue
        app, name, version, size, installation = cols[:5]
        folder = f"{HOME}/.local/share/flatpak/app/{app}" if installation == "user" else f"/var/lib/flatpak/app/{app}"
        e = launchers.get(app)
        items.append(Item(
            key=f"flatpak:{app}", name=e["name"] if e else name, source="flatpak", version=version,
            size=parse_size(size), installed=mtime(folder), path=folder,
            icon=e["icon"] if e else app, desktop_id=e["id"] if e else "",
            remove=["flatpak", "uninstall", "-y", "--noninteractive", f"--{installation}", app],
            summary=e["summary"] if e else "", extra=f"flatpak {app} ({installation})"))


# AppImages

APPIMAGE_DIRS = [HOME, f"{HOME}/Applications", f"{HOME}/Downloads", f"{HOME}/Desktop", f"{HOME}/bin",
                 f"{HOME}/.local/bin", f"{HOME}/Apps", f"{HOME}/AppImages"]


def is_appimage(path):
    if path.lower().endswith(".appimage"):
        return True
    try:
        with open(path, "rb") as f:
            head = f.read(11)
    except OSError:
        return False
    return head[:4] == b"\x7fELF" and head[8:10] == b"AI"  # AppImage magic


def appimage_name(filename):
    """'FreeCAD_26.3-Linux-x86_64.AppImage' -> 'FreeCAD'."""
    n = re.sub(r"\.appimage$", "", filename, flags=re.I)
    n = re.sub(r"[-_ ]?(x86[_-]64|amd64|arm64|aarch64|linux|ubuntu)[\w.-]*", "", n, flags=re.I)
    n = re.sub(r"[-_ ]v?\d[\w.+-]*$", "", n)
    n = re.sub(r"\s*\(\d+\)$", "", n)
    return n.replace("_", " ").replace("-", " ").strip() or filename


def candidate_files():
    """Top-level files of the usual AppImage folders, plus /opt up to three levels deep."""
    for d in APPIMAGE_DIRS:
        try:
            yield from (e.path for e in os.scandir(d) if e.is_file())
        except OSError:
            pass
    for root, dirs, files in os.walk("/opt"):
        if root.count(os.sep) >= 3:
            dirs.clear()
        yield from (os.path.join(root, f) for f in files)


def scan_appimages(entries, items):
    launchers = {}
    for e in entries:
        m = re.search(r"(/\S+?\.appimage)", e["exec"].replace('"', ""), re.I)
        if m:
            real = os.path.realpath(m.group(1))
            if real not in launchers or launchers[real]["hidden"]:
                launchers[real] = e

    seen = set()
    for path in candidate_files():
        real = os.path.realpath(path)
        if real in seen or file_size(real) < 1_000_000 or not is_appimage(real):
            continue
        seen.add(real)
        e = launchers.get(real)
        items.append(Item(
            key=f"appimage:{real}", name=e["name"] if e else appimage_name(os.path.basename(real)),
            source="appimage", size=file_size(real), installed=mtime(real), path=real,
            icon=e["icon"] if e else "application-x-executable", desktop_id=e["id"] if e else "",
            exec_path=real, trash=real, summary=e["summary"] if e else "",
            extra=short(real) + ("" if e else " · no launcher")))


# Steam

STEAM_ROOTS = [f"{HOME}/.local/share/Steam", f"{HOME}/.steam/steam",
               f"{HOME}/snap/steam/common/.local/share/Steam",
               f"{HOME}/.var/app/com.valvesoftware.Steam/.local/share/Steam"]


def vdf_value(text, key, default=""):
    m = re.search(rf'"{key}"\s+"([^"]*)"', text)
    return m.group(1) if m else default


def scan_steam(entries, items):
    libraries = set()
    for root in STEAM_ROOTS:
        vdf = read_text(f"{root}/steamapps/libraryfolders.vdf")
        libraries.update(re.findall(r'"path"\s+"([^"]*)"', vdf))
        if os.path.isdir(f"{root}/steamapps"):
            libraries.add(os.path.realpath(root))
    launchers = {}
    for e in entries:
        m = re.search(r"steam://rungameid/(\d+)", e["exec"])
        if m:
            launchers[m.group(1)] = e

    seen = set()
    for lib in libraries:
        for manifest in glob.glob(f"{lib}/steamapps/appmanifest_*.acf"):
            acf = read_text(manifest)
            appid = vdf_value(acf, "appid")
            if not appid or appid in seen:
                continue
            seen.add(appid)
            name = vdf_value(acf, "name", appid)
            tool = bool(re.search(r"Proton|Steam Linux Runtime|Steamworks Common|Redistributable", name))
            e = launchers.get(appid)
            items.append(Item(
                key=f"steam:{appid}", name=name, source="steam", builtin=tool,
                size=int(vdf_value(acf, "SizeOnDisk", "-1")), installed=float(vdf_value(acf, "LastUpdated", "0")),
                path=f"{lib}/steamapps/common/{vdf_value(acf, 'installdir')}",
                icon=e["icon"] if e else ("applications-system" if tool else "steam"),
                desktop_id=e["id"] if e else "", launch_uri=f"steam://rungameid/{appid}",
                remove=["xdg-open", f"steam://uninstall/{appid}"],
                extra=f"Steam app {appid}" + (" · compatibility tool" if tool else "")))


# Manual installs, web apps and your own tools

def exec_target(entry):
    """The program a launcher runs, as an absolute real path, or ''."""
    tokens = entry["exec"].replace('"', "").split()
    while tokens and (tokens[0] == "env" or "=" in tokens[0]):
        tokens.pop(0)
    target = os.path.expanduser(tokens[0]) if tokens else ""
    return os.path.realpath(target) if target.startswith("/") else ""


def app_folder(path):
    """For a program inside an app folder (/opt/x, ~/.local/share/x, ~/Applications/x), that folder."""
    for base in ("/opt/", f"{HOME}/.local/share/", f"{HOME}/Applications/"):
        if path.startswith(base):
            return base + path[len(base):].split("/")[0]
    return ""


def own_folder_size(folder, fallback_file):
    """Size of an app's own folder (not /opt, already counted elsewhere), else of its program file."""
    if folder and not folder.startswith("/opt/") and os.path.isdir(folder):
        return du(folder)
    return file_size(fallback_file) if fallback_file else -1


def scan_local(entries, items, unowned_launchers):
    claimed_ids = {i.desktop_id for i in items if i.desktop_id}
    appimages = {i.path for i in items if i.source == "appimage"}

    owned = dpkg_owners(opt_dirs())
    folders = {d: Item(key=f"opt:{d}", name=os.path.basename(d), source="manual", installed=mtime(d), path=d,
                       icon="folder", extra=f"{d} · installed without a package")
               for d in opt_dirs() if d not in owned and os.path.isdir(d)}
    claimed_programs = set()

    local = [e for e in entries if e["file"].startswith(f"{HOME}/.local/share/applications/")]
    for e in local + unowned_launchers:
        if e["id"] in claimed_ids or "steam://rungameid" in e["exec"]:
            continue
        target = exec_target(e)
        if target in appimages:
            continue
        helper = e["hidden"] or "url-handler" in e["id"].lower() or "URL Handler" in e["name"]
        web = re.search(r"--app-id=|chrome-\w+-|msedge-|brave-|--profile-directory", e["exec"] + e["id"])
        folder = app_folder(target) if target else ""
        if folder in folders and not helper:  # the launcher of an /opt app: describe that folder with it
            f = folders[folder]
            f.name, f.icon, f.desktop_id, f.summary = e["name"], e["icon"], e["id"], e["summary"]
            continue
        if target and not helper:
            claimed_programs.add(target)
        items.append(Item(
            key=f"local:{e['id']}", name=e["name"], source="webapp" if web else "manual", builtin=helper,
            size=own_folder_size(folder, target), installed=mtime(e["file"]), path=folder or target or e["file"],
            icon=e["icon"], desktop_id=e["id"], trash=e["file"] if e["file"].startswith(HOME) else "",
            summary=e["summary"], extra="browser web app" if web else (short(target) or e["exec"][:60])))
    for f in folders.values():
        f.size = du(f.path)
        items.append(f)

    # Programs you put on your PATH yourself.
    for d in (f"{HOME}/.local/bin", "/usr/local/bin", f"{HOME}/bin"):
        if not os.path.isdir(d):
            continue
        paths = [os.path.join(d, n) for n in sorted(os.listdir(d))]
        owned = dpkg_owners(paths + [os.path.realpath(p) for p in paths])
        for p in paths:
            real = os.path.realpath(p)
            if (p in owned or real in owned or real in claimed_programs or real in appimages or os.path.isdir(real)
                    or not os.access(real, os.X_OK) or is_appimage(real)):
                continue
            items.append(Item(
                key=f"bin:{p}", name=os.path.basename(p), source="cli",
                size=own_folder_size(app_folder(real), real), installed=mtime(p), path=real,
                icon="utilities-terminal", trash=p if p.startswith(HOME) else "",
                extra=short(p) + (f" → {short(real)}" if real != p else "")))


def scan(progress=print):
    """Everything installed, as a list of Items (built-in ones included; filter on .builtin)."""
    progress("Reading launchers…")
    entries = desktop_entries()
    items, unowned = [], []
    for label, scanner in [("Ubuntu packages", scan_apt), ("snaps", scan_snap), ("Flatpaks", scan_flatpak),
                           ("AppImages", scan_appimages), ("Steam games", scan_steam)]:
        progress(f"Looking for {label}…")
        try:
            unowned += scanner(entries, items) or []
        except Exception as e:  # one broken source shouldn't hide the others
            print(f"{label}: scan failed: {e}", file=sys.stderr)
    progress("Looking for manual installs…")
    try:
        scan_local(entries, items, unowned)
    except Exception as e:
        print(f"manual installs: scan failed: {e}", file=sys.stderr)

    unique = {}
    for item in items:
        unique.setdefault(item.key, item)
    return list(unique.values())


if __name__ == "__main__":
    found = scan(lambda msg: print(msg, file=sys.stderr))
    if "--all" not in sys.argv:
        found = [i for i in found if not i.builtin]
    json.dump([asdict(i) for i in found], sys.stdout, indent=1)
