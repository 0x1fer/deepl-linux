#!/usr/bin/env bash
# Removes what install.sh added. Settings and history in ~/.config and ~/.local/share/deepl-linux are kept.
set -euo pipefail
data="${XDG_DATA_HOME:-$HOME/.local/share}"
src="$(cd -- "$(dirname -- "$0")" && pwd)"
link="$HOME/.local/bin/deepl-linux"
# Run and remove the command only if it is our link; it may belong to something else.
if [[ -L $link && $link -ef $src/bin/deepl-linux ]]; then
  "$link" --quit 2>/dev/null || true
  rm -f "$link"
elif [[ -e $link || -L $link ]]; then
  echo "Uyarı: $link bu kopyaya ait bir bağ değil; dokunulmadı." >&2
fi
rm -f "$data/applications/io.github.deepl_linux.desktop" \
      "$data/icons/hicolor/scalable/apps/deepl-linux.svg" \
      "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/deepl-linux.desktop"
update-desktop-database "$data/applications" 2>/dev/null || true
echo "Kaldırıldı. Hyprland kısayolu eklediyseniz elle silin."
echo "Ayarlar, geçmiş, sözlük ve önbellek için: rm -rf ~/.config/deepl-linux ~/.local/share/deepl-linux ~/.cache/deepl-linux"
