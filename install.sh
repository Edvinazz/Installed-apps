#!/bin/sh
# Adds "Installed Apps" to your app grid.
# Needs python3-gi with GTK 4 and libadwaita (preinstalled on Ubuntu 24.04 and later).
here=$(cd "$(dirname "$0")" && pwd)
apps="$HOME/.local/share/applications"
mkdir -p "$apps"
cat > "$apps/io.github.edvinazz.InstalledApps.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Installed Apps
GenericName=App Inventory
Comment=See everything installed on this computer: apt, snaps, Flatpaks, AppImages, Steam games and more
Exec=python3 $here/app.py
Icon=system-software-install
Terminal=false
Categories=System;Utility;
Keywords=apps;installed;uninstall;appimage;snap;flatpak;packages;disk;
StartupNotify=true
DESKTOP
update-desktop-database "$apps" 2>/dev/null || true
echo "Done. Look for \"Installed Apps\" in your apps."
