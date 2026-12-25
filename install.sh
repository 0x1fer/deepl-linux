#!/usr/bin/env bash
# Installs deepl-linux for the current user (no root needed). Safe to run again.
#   ./install.sh                install or update
#   ./install.sh --kisayollar   print the Hyprland key bindings; changes nothing
set -euo pipefail

src="$(cd -- "$(dirname -- "$0")" && pwd)"
launcher="$src/bin/deepl-linux"
data="${XDG_DATA_HOME:-$HOME/.local/share}"
config="${XDG_CONFIG_HOME:-$HOME/.config}"

print_bindings() {
  local run=$launcher quote="'" backslash="\\" double='"' hash='#'
  local escaped="'\\''"
  # Hyprland hands the command to a shell: quote the path if it needs it.
  if [[ $run == *[!A-Za-z0-9_./+-]* ]]; then
    run=$quote${run//"$quote"/"$escaped"}$quote
  fi

  if [[ -f $config/hypr/bindings.lua ]]; then
    run=${run//"$backslash"/"$backslash$backslash"}
    run=${run//"$double"/"$backslash$double"}
    printf -- '-- %s\n' "$config/hypr/bindings.lua dosyasına ekleyin:"
    printf 'o.bind("SUPER + ALT + D", "DeepL: seçili metni çevir", "%s --quick")\n' "$run"
    printf 'o.bind("SUPER + ALT + O", "DeepL: ekrandan çevir (OCR)", "%s --ocr")\n' "$run"
    printf 'o.bind("SUPER + ALT + T", "DeepL: hızlı çeviri penceresi", "%s")\n' "$run"
  else
    run=${run//"$hash"/"$hash$hash"} # a single # starts a comment
    printf '# %s\n' "$config/hypr/hyprland.conf dosyasına ekleyin:"
    printf 'bind = SUPER ALT, D, exec, %s --quick\n' "$run"
    printf 'bind = SUPER ALT, O, exec, %s --ocr\n' "$run"
    printf 'bind = SUPER ALT, T, exec, %s\n' "$run"
  fi
}

case "$#:${1:-}" in
  0:) ;;
  1:--kisayollar)
    print_bindings
    exit 0
    ;;
  *)
    echo "Kullanım: $0 [--kisayollar]" >&2
    exit 2
    ;;
esac

link="$HOME/.local/bin/deepl-linux"
if [[ -e $link && ! -L $link ]]; then
  echo "Hata: $link sembolik bağ değil; üzerine yazılmadı. Taşıyıp yeniden çalıştırın." >&2
  exit 1
fi

desktop="$data/applications/io.github.deepl_linux.desktop"
first_install=1
# Any of these means the app was here before.
for trace in "$desktop" "$config/autostart/deepl-linux.desktop" "$config/deepl-linux/config.json"; do
  if [[ -e $trace ]]; then first_install=0; fi
done

mkdir -p "$HOME/.local/bin" "$data/applications" "$data/icons/hicolor/scalable/apps"
ln -sfn "$launcher" "$link"
cp "$src/data/icons/hicolor/scalable/apps/deepl-linux.svg" "$data/icons/hicolor/scalable/apps/"

# Start at login is turned on by the first installation only; afterwards the user decides
# (Settings). That happens before the desktop file is written, so a failed run stays "first".
PYTHONPATH="$src" python3 -P - "$src/data/io.github.deepl_linux.desktop.in" "$desktop" \
  "$launcher" "$first_install" <<'PY'
import os
import sys
from pathlib import Path

from deepl_linux.autostart import exec_quote, refresh_autostart, set_autostart

template, desktop, launcher, first_install = sys.argv[1:]
if first_install == "1":
    set_autostart(True)
else:
    refresh_autostart()  # the checkout may have moved
text = Path(template).read_text(encoding="utf-8").replace("@LAUNCHER@", exec_quote(launcher))
# Written aside and renamed: the desktop file is either complete or absent.
partial = Path(desktop + ".tmp")
partial.write_text(text, encoding="utf-8")
os.replace(partial, desktop)
PY

update-desktop-database "$data/applications" 2>/dev/null || true
xdg-mime default io.github.deepl_linux.desktop x-scheme-handler/deepl ||
  echo "Uyarı: deepl:// işleyicisi ayarlanamadı (xdg-mime)." >&2
gtk-update-icon-cache -q "$data/icons/hicolor" 2>/dev/null || true

echo "Kuruldu: $launcher"
echo "Hyprland kısayolları için: $0 --kisayollar"

missing=()
need() { # command, package
  command -v "$1" >/dev/null 2>&1 || missing+=("$1 (paket: $2)")
}
need wl-copy wl-clipboard
need grim grim
need slurp slurp
need tesseract "tesseract, tesseract-data-tur"
need wtype wtype
# A library, not a command: ask the loader (for the selection icon).
python3 -P -c 'import ctypes; ctypes.CDLL("libgtk4-layer-shell.so.0")' 2>/dev/null ||
  missing+=("gtk4-layer-shell (paket: gtk4-layer-shell)")
# The same browsers as in deepl_linux/main_window.py.
browser=
for name in chromium google-chrome-stable google-chrome brave microsoft-edge-stable vivaldi; do
  if command -v "$name" >/dev/null 2>&1; then browser=$name; fi
done
[[ -n $browser ]] || missing+=("chromium (paket: chromium)")

if ((${#missing[@]})); then
  echo "Uyarı: eksik araçlar var; bunlara bağlı özellikler çalışmaz ya da kısıtlı çalışır:" >&2
  printf '  - %s\n' "${missing[@]}" >&2
fi
