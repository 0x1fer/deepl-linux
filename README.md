# deepl-linux

DeepL'in Windows masaüstü uygulamasının (v26.9.1) Linux için yeniden yazılmış sürümü.
Python + GTK4/libadwaita ile yazıldı; Omarchy/Hyprland (Wayland) için ayarlandı.

Windows uygulaması REA ile statik olarak incelendi (`DeepL.dll` ve ~300 .NET derlemesi).
DeepL kodu kopyalanmadı; yalnızca davranışı yeniden yazıldı. Çeviri, DeepL'in iç (gizli)
API'si yerine resmi DeepL API'si ve deepl.com web sayfası üzerinden yapılır.

| Windows özelliği (derleme) | Linux karşılığı |
| --- | --- |
| Quick Translate / Ctrl+C+C (`ViewModels.MiniDeepL.QuickTranslate`, `SharpHook`) | Hızlı çeviri penceresi + Hyprland kısayolu, seçim `wl-paste --primary` ile okunur |
| Ekrandan çeviri (`Models.Ocr`, `Tesseract.dll`) | `slurp` + `grim` + `tesseract` |
| CefSharp ana pencere (`/translator-windows`, `/write-windows`) | Chromium `--app` penceresi, ayrı profil |
| Tepsi simgesi (`Hardcodet.NotifyIcon.Wpf`) | StatusNotifierItem + dbusmenu (D-Bus) |
| `deepl://` adresleri, otomatik başlatma | `x-scheme-handler/deepl`, XDG autostart |
| Çeviri geçmişi (`Persistence.TranslationHistory`, LiteDB) | SQLite, `~/.local/share/deepl-linux/` |
| Ayarlar (`ViewModels.Preferences`) | libadwaita ayarlar penceresi |

Taşınmayanlar: tarayıcı eklentisi için native messaging, sesli çeviri, OIDC ile giriş
(deepl.com penceresinde zaten giriş yapılabilir), telemetri/A-B testleri.

## Kurulum

```sh
./install.sh            # ~/.local/bin, .desktop, simge, deepl:// işleyicisi, otomatik başlatma
```

Gerekenler: `python-gobject`, `gtk4`, `libadwaita`, `wl-clipboard`, `grim`, `slurp`,
`tesseract` (+ `tesseract-data-tur` vb.), `chromium`.

Hızlı çeviri için ücretsiz bir DeepL API anahtarı gerekir (ayda 500.000 karakter):
https://www.deepl.com/pro-api → Ayarlar → API anahtarı. `DEEPL_AUTH_KEY` ortam değişkeni de olur.

## Kullanım

| Kısayol | Komut | İşlev |
| --- | --- | --- |
| Super+Alt+D | `deepl-linux --quick` | Seçili metni çevir |
| Super+Alt+O | `deepl-linux --ocr` | Ekranda alan seç, içindeki metni çevir |
| Super+Alt+T | `deepl-linux` | Boş hızlı çeviri penceresi |
| | `deepl-linux --show` / `--write` | deepl.com Translator / Write |
| | `deepl-linux --history` / `--settings` | Geçmiş / ayarlar |
| | `deepl-linux --text "..."` | Verilen metni çevir |

Hızlı çeviri penceresinde: Ctrl+Enter çeviriyi kopyalar, Esc kapatır.

Dil listesi uygulamayla birlikte gelir. API anahtarı varsa en çok haftada bir arka planda
güncellenir (`~/.cache/deepl-linux/languages.json`); yeni diller bir sonraki açılışta görünür.
Ekrandan çeviride küçük yazılar daha doğru okunsun diye görüntü OCR'dan önce 2 kat büyütülür
(çok büyük alanlar hariç).

## Test

```sh
python3 -m unittest discover -s tests
```
