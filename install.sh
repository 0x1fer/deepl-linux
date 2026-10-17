#!/usr/bin/env bash
# Installs deepl-linux for the current user (no root needed).
set -euo pipefail

src="$(cd "$(dirname "$0")" && pwd)"
launcher="$src/bin/deepl-linux"
data="${XDG_DATA_HOME:-$HOME/.local/share}"

mkdir -p "$HOME/.local/bin" "$data/applications" "$data/icons/hicolor/scalable/apps"
ln -sf "$launcher" "$HOME/.local/bin/deepl-linux"
cp "$src/data/icons/hicolor/scalable/apps/deepl-linux.svg" "$data/icons/hicolor/scalable/apps/"

cat > "$data/applications/io.github.deepl_linux.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=DeepL
GenericName=Çevirmen
Comment=DeepL ile metin, seçim ve ekran görüntüsü çevirisi
Exec=$launcher %U
Icon=deepl-linux
Terminal=false
Categories=Office;Utility;
Keywords=translate;çeviri;deepl;ocr;
MimeType=x-scheme-handler/deepl;
StartupWMClass=io.github.deepl_linux
Actions=quick;ocr;web;history;settings;

[Desktop Action quick]
Name=Seçili metni çevir
Exec=$launcher --quick

[Desktop Action ocr]
Name=Ekrandan çevir (OCR)
Exec=$launcher --ocr

[Desktop Action web]
Name=deepl.com'u aç
Exec=$launcher --show

[Desktop Action history]
Name=Çeviri geçmişi
Exec=$launcher --history

[Desktop Action settings]
Name=Ayarlar
Exec=$launcher --settings
DESKTOP

update-desktop-database "$data/applications" 2>/dev/null || true
xdg-mime default io.github.deepl_linux.desktop x-scheme-handler/deepl
gtk-update-icon-cache -q "$data/icons/hicolor" 2>/dev/null || true

# Start in the background at login (can be turned off in Settings).
PYTHONPATH="$src" python3 -c "from deepl_linux.autostart import set_autostart; set_autostart(True)"

echo "Kuruldu: $launcher"
