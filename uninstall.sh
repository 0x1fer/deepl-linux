#!/usr/bin/env bash
# Removes what install.sh added. Settings and history in ~/.config and ~/.local/share/deepl-linux are kept.
set -euo pipefail
data="${XDG_DATA_HOME:-$HOME/.local/share}"
"$HOME/.local/bin/deepl-linux" --quit 2>/dev/null || true
rm -f "$HOME/.local/bin/deepl-linux" "$data/applications/io.github.deepl_linux.desktop" \
      "$data/icons/hicolor/scalable/apps/deepl-linux.svg" \
      "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/deepl-linux.desktop"
update-desktop-database "$data/applications" 2>/dev/null || true
echo "Kaldırıldı. Ayarlar/geçmiş için: rm -rf ~/.config/deepl-linux ~/.local/share/deepl-linux"
