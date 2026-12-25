# deepl-linux

DeepL'in Windows masaüstü uygulamasının (v26.9.1) Linux için yeniden yazılmış sürümü.
Python + GTK4/libadwaita ile yazıldı; Omarchy/Hyprland (Wayland) için ayarlandı.
DeepL'in resmi bir ürünü değildir.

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
(deepl.com penceresinde zaten giriş yapılabilir), telemetri/A-B testleri. Genel bir kısayol
dinleyicisi (Ctrl+C+C) yoktur; kısayollar Hyprland'e eklenir.

## Kurulum

### Kullanıcı kurulumu (root gerekmez)

```sh
./install.sh
```

`~/.local/bin` bağlantısını, `.desktop` dosyasını, simgeyi ve `deepl://` işleyicisini kurar.
Uygulama bu klasörden çalışır; klasörü taşırsanız betiği yeniden çalıştırın. Otomatik başlatma
yalnız ilk kurulumda açılır; sonradan kapattıysanız yeniden açılmaz. Eksik araçlar kurulum
sonunda listelenir. Kaldırmak için `./uninstall.sh`.

Gerekenler: `python-gobject`, `gtk4`, `libadwaita`, `wl-clipboard`. İsteğe bağlı: `grim`,
`slurp`, `tesseract` (+ `tesseract-data-tur` vb.) ekrandan çeviri için, `wtype` yerine
yapıştırmak için, `gtk4-layer-shell` seçim simgesi için, `chromium` deepl.com penceresi için.

### Arch paketi

```sh
cd packaging/arch
makepkg -si
```

`deepl-linux-git` paketini `/usr/share/deepl-linux` altına kurar. Yalnız bu depoda commit
edilmiş hâl paketlenir. Paket otomatik başlatmayı açmaz (Ayarlar'dan açılır). Daha önce
`install.sh` kullandıysanız önce `./uninstall.sh` çalıştırın: `~/.local` altındaki kopya
paketi gölgeler.

### Hyprland kısayolları

```sh
./install.sh --kisayollar
```

Hiçbir dosyayı değiştirmez; eklenecek satırları yazdırır. `~/.config/hypr/bindings.lua` varsa
Omarchy (lua) biçiminde, yoksa `hyprland.conf` biçiminde. Paket kurulumunda satırlardaki yolun
yerine `deepl-linux` yazın.

### API anahtarı

Hızlı çeviri ve belge çevirisi için bir DeepL API anahtarı gerekir. Ücretsiz planda ayda
500.000 karakter vardır: https://www.deepl.com/pro-api. Anahtar Ayarlar'a girilir;
`DEEPL_AUTH_KEY` ortam değişkeni de olur.

## Kullanım

| Kısayol | Komut | İşlev |
| --- | --- | --- |
| Super+Alt+D | `deepl-linux --quick` | Seçili metni çevir |
| Super+Alt+O | `deepl-linux --ocr` | Ekranda alan seç, içindeki metni çevir |
| Super+Alt+T | `deepl-linux` | Boş hızlı çeviri penceresi |
| | `deepl-linux --show` / `--write` | deepl.com Translator / Write |
| | `deepl-linux --history` / `--settings` | Geçmiş / ayarlar |
| | `deepl-linux --text "..."` | Verilen metni çevir |

Hızlı çeviri penceresinde: Ctrl+Enter çeviriyi kopyalar, Ctrl+Shift+Enter yerine yapıştırır,
Esc kapatır. "Belge çevir" ve "Terim sözlüğü" pencere menüsünden ve tepsi simgesinden açılır.

### Seçim simgesi

Başka bir uygulamada metin seçince farenin yanında küçük bir DeepL simgesi çıkar; simgeye
basınca seçili metin hızlı çeviri penceresinde çevrilir. Simgeye basana kadar metin DeepL'e
gönderilmez. Simge birkaç saniye sonra ya da fare uzaklaşınca kaybolur. Hyprland ve
`gtk4-layer-shell` gerekir; uygulama arka planda çalışıyor olmalıdır.

Kapatmak için: Ayarlar → Çeviri → "Metin seçilince çeviri simgesi göster".

Sınırlar: simge metnin değil farenin yanında çıkar (klavyeyle seçimde de). Seçimini
sisteme bildirmeyen uygulamalarda çıkmaz.

### Akıllı hedef dil

Kaynak "Dili algıla" iken metin zaten hedef dildeyse ikinci dile çevrilir. İkinci dil
"Otomatik" ise hedef İngilizce olduğunda Türkçe, diğer durumlarda İngilizcedir. Ayarlar'dan
kapatılabilir. Dil ilk kez algılanırken aynı metin iki kez gönderilebilir ve iki kez
kotadan düşer.

### Kota

API hesabının sınırı varsa hızlı çeviri penceresinde kullanım yüzdesi görünür; %90'dan
itibaren renklenir.

### Bağlam ve terim sözlüğü

- **Bağlam** (Ayarlar): çeviriye yön veren kısa açıklama. Çevrilmez ve kotadan düşmez.
  Belge çevirisinde kullanılmaz.
- **Terim sözlüğü:** bir terimin her zaman nasıl çevrileceğini belirler. Terimler bu
  bilgisayarda saklanır ve DeepL hesabınızdaki `deepl-linux` adlı sözlüğe gönderilir. Belge
  çevirisinde yalnız kaynak dil seçiliyken uygulanır.

### Yerine yapıştır

Seçili metni çevirdikten sonra "Yerine yapıştır" (Ctrl+Shift+Enter) çeviriyi panoya koyar,
metnin geldiği pencereye dönüp yapıştırır. Hyprland ve `wtype` gerekir. Tanınan uçbirimlerde
Ctrl+Shift+V, diğer pencerelerde Ctrl+V gönderilir.

### Belge çevirisi

Belge seçilir ya da pencereye sürüklenir; tahmini maliyet onaylanınca DeepL'e yüklenir.
Sonuç özgün dosyanın yanına `ad.HEDEF.uzantı` olarak kaydedilir. DeepL, `docx`, `doc`,
`pptx`, `xlsx`, `pdf`, `odt`, `rtf`, `jpg`, `jpeg` ve `png` dosyalarını içlerindeki metin az olsa da
**en az 50.000 karakter** sayar (ücretsiz aylık kotanın onda biri).

### Diller ve OCR

Dil listesi uygulamayla birlikte gelir. API anahtarı varsa en çok haftada bir arka planda
güncellenir (`~/.cache/deepl-linux/languages.json`); yeni diller bir sonraki açılışta görünür.
Ekrandan çeviride küçük yazılar daha doğru okunsun diye görüntü OCR'dan önce 2 kat büyütülür
(çok büyük alanlar hariç).

## Test

```sh
python3 -m unittest discover -s tests
```

GTK testleri bir ekran ister; ekran yoksa atlanır.

## Lisans

Bu projenin henüz bir lisansı yoktur.
