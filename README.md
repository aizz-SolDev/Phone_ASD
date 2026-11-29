# SolDev Mirror

Mirroring **Android + iOS** (iOS masih rencana) ke Windows, dengan shell desktop
bergaya aplikasi modern: 2 kolom, dark mode, aksen biru, panel settings
collapsible, dan gesture bar.

Proyek ini bagian dari hub **Project I Soldev**. Referensi desain ada di
`C:\Users\diori\.gemini\antigravity\scratch\ProjectI_Soldev_Assets` dan catatan
pusatnya di `HEAD_PROJECT_NOTES.md`.

## Status implementasi

| Fitur | Status |
|---|---|
| Deteksi device (adb, USB + Wi-Fi) | ✅ jalan |
| Wireless debugging (tcpip, pair, connect, mDNS discover) | ✅ jalan |
| Streaming Android USB/Wi-Fi via scrcpy-server | ✅ jalan |
| **Input latensi rendah (protokol biner `scrcpy_control`)** | ✅ jalan (fallback `adb shell input`) |
| Tap, drag/swipe, gesture bar (Home/Back/Recent/Swipe) | ✅ jalan |
| Device → PC: clipboard & `DeviceMessage` reader | ✅ jalan |
| Panel settings (theme, fit, crop, video, preview tuning) | ✅ jalan |
| Log drawer, toast, Always On Top, minim/close, mode ringkas | ✅ jalan |
| Mock device + 3 suite tes otomatis (tanpa HP) | ✅ jalan |
| Audio sink (audio forwarding) | ⛔ belum (UI placeholder) |
| Auto-rotate game | ⛔ belum (UI placeholder) |
| Virtual webcam | ⛔ belum |
| iOS (AirPlay / USB) | ⛔ belum — lihat bagian iOS |

## Cara pakai

```powershell
# 1. sekali saja: unduh adb + scrcpy-server + dependency python
powershell -ExecutionPolicy Bypass -File scripts\setup-vendor.ps1

# 2. jalankan
python run.py                 # window WebView2 (pywebview)
python run.py --browser       # fallback: buka di browser default
python run.py --port 9000     # ganti port API

# 3. tanpa HP sama sekali: pakai mock device
python run.py --mock          # UI streaming video sintetis 720x1280
python scripts\mock_device.py # mock device saja (buat debugging)

# 4. jadikan aplikasi mandiri (.exe)
python build_exe.py           # -> dist\SolDevMirror\SolDevMirror.exe
```

### Jadi aplikasi sendiri (`.exe`)

```powershell
python build_exe.py            # tanpa console, ikon sendiri, nama proses sendiri
python build_exe.py --console  # versi debug (ada console untuk lihat error)
python build_exe.py --clean    # hapus build/ dist/ dulu
```

Hasil: `dist\SolDevMirror\` berisi `SolDevMirror.exe`, `_internal\` (kode +
asset), dan `vendor\` (adb + scrcpy-server). Double-click exe-nya: jalan sebagai
aplikasi biasa — prosesnya bernama `SolDevMirror.exe`, bukan `python.exe`, dan
ikonnya milik sendiri.

* Ikon dibuat oleh `scripts/make_icon.py` (reproducible, bukan biner misterius)
  dan di-embed ke exe oleh PyInstaller.
* `vendor/` **tidak** di-bundle ke dalam exe: adb tidak boleh diredistribusi
  menurut terms Google, jadi `build_exe.py` menyalinnya **di sebelah** exe.
  Butuh lokasi lain? set `SOLDEV_VENDOR`.
* Ukuran total ±174 MB (sebagian besar dari FFmpeg/PyAV + WebView2 runtime).

### Tes otomatis (tidak butuh HP)

```powershell
python tests\test_control_vectors.py   # byte-level, vector resmi scrcpy
python tests\test_pipeline_mock.py     # protokol + decode + input mapping
python tests\test_session_mock.py      # MirrorSession end-to-end
```

`test_control_vectors.py` membandingkan keluaran serializer kita dengan byte
array dari test suite milik scrcpy sendiri
(`app/tests/test_control_msg_serialize.c`), jadi lulus di situ berarti
serializer kita identik dengan punya scrcpy.

## Publish ke GitHub

Repo ini sudah siap di-push: `vendor/` (adb + scrcpy-server) dan artefak runtime
sudah masuk `.gitignore`, jadi yang ter-commit murni kode + dokumentasi.

```powershell
git init -b main
git add .
git commit -m "feat: mirroring shell + protokol kontrol scrcpy latensi rendah"
git remote add origin https://github.com/<user>/<repo>.git
git push -u origin main
```

Bikin dulu repo **kosong** di github.com (jangan centang README/gitignore/license
supaya tidak bentrok).

Setelah di-clone di mesin lain:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup-vendor.ps1   # unduh adb + scrcpy-server
python run.py --mock                                                # cek tanpa HP
python tests\test_control_vectors.py
```

Siapkan HP Android: **Settings → Developer options → USB debugging ON**, colok
kabel, tekan **Refresh**, pilih device, tekan **Start**.

### Tanpa kabel (mirroring lewat Wi-Fi)

**Android 11+** — ada menu *Wireless debugging*:
1. Aktifkan **Wireless debugging** di Developer options.
2. Buka tab **Wi-Fi** di panel → **Cari perangkat** (mDNS) untuk mengisi host +
   *pair port* otomatis, masukkan **code** 6 digit dari layar HP → **Pair**.
3. Isi host/port koneksi → **Connect**.

**Android 9 / 10** — tidak ada menu itu, pakai `adb tcpip`:
1. Colok USB (sekali saja), buka tab **Wi-Fi** → **Aktifkan Wi-Fi ADB dari USB**
   (menjalankan `adb tcpip 5555`; **IP diisi otomatis**).
2. Kabel boleh dicabut. Isi host = IP HP, port `5555` → **Connect**.
3. Kalau IP tidak terisi (HP belum di Wi-Fi) atau device "hilang" setelah
   `adb tcpip`: pakai `python scripts\find_adb_wifi.py --connect`.

Cek cepat seluruh alur + bukti mirroring benar-benar lewat Wi-Fi:

```powershell
python run.py --headless                       # atau GUI-nya
python scripts\wireless_test.py                # auto: device USB
python scripts\wireless_test.py 192.168.0.100  # langsung ke IP tertentu
python scripts\find_adb_wifi.py --connect      # cari device adb-over-TCP di LAN
```

⚠️ **Catatan penting**
* `adb tcpip` **memutus koneksi USB** (adbd restart ke mode TCP) dan serial USB
  hilang — karena itu IP harus dibaca **sebelum** menjalankannya.
* Mode TCP **hilang saat HP reboot**; ulangi langkah 1 setelah reboot.
* HP dan PC harus **satu jaringan** dan **AP isolation / guest network off**,
  kalau tidak `adb connect` akan gagal walau port terlihat terbuka.
* Wi-Fi biasanya lebih lambat/bergetar dari USB; turunkan `max_size`/`bitrate`
  kalau lag.

## Arsitektur

```
run.py                     # entry: proses API (uvicorn) + spawn proses window
app/server.py              # FastAPI: REST + /ws/stream (JPEG) + /ws/events
app/static/                # shell UI (index.html, style.css, app.js)
engine/adb.py              # wrapper adb (devices, tcpip, pair, forward, input)
engine/scrcpy.py           # push + jalankan scrcpy-server, baca framed H.264
engine/encoder.py          # H.264 -> JPEG (PyAV + Pillow), downscale + fps cap
engine/control.py          # protokol biner kontrol scrcpy (serializer + parser)
engine/session.py          # orkestrasi sesi + fan-out frame ke subscriber
engine/ios.py              # deteksi kesiapan jalur iOS (belum diimplementasi)
scripts/setup-vendor.ps1   # bootstrap vendor/ + pip install
scripts/mock_device.py     # mock scrcpy-server (tes tanpa HP)
scripts/probe_tunnel.py    # probe handshake byte-level (debugging)
scripts/smoke_api.py       # uji REST API aplikasi yang sedang jalan
tests/                     # 4 suite tes + acceptance test HP asli
vendor/                    # adb (platform-tools) + scrcpy-server (tidak di-commit)
```

**Arsitektur 2 proses (penting).** `run.py` menjalankan **API di proses sendiri**
dan **window pywebview di proses anak**. Alasannya: backend `pythonnet` milik
pywebview sangat rakus GIL — kalau message loop WebView2 dan uvicorn ada di
proses yang sama, thread API kelaparan dan request HTTP menggantung sampai
timeout. Memisahkannya menyelesaikan masalah itu sepenuhnya.

Aliran frame: `scrcpy-server` → socket TCP (adb forward) → `engine/scrcpy.py`
→ PyAV decode → JPEG → WebSocket biner → `<canvas>` di WebView.

### Detail protokol scrcpy

Diambil dari sumber resmi scrcpy (bukan tebakan):

* server dijalankan: `adb shell CLASSPATH=/data/local/tmp/... app_process / com.genymobile.scrcpy.Server <versi> tunnel_forward=true ...`
* `tunnel_forward=true` → server membuka **satu** `LocalServerSocket` bernama
  `scrcpy` dan `accept()` tiga kali **berurutan: video → audio → control**.
  Jadi ketiganya memakai nama abstract socket yang sama; port TCP lokal yang
  berbeda tetap berbeda karena tiap `adb forward` membuka koneksinya sendiri.
* ⚠️ **Server baru mengirim dummy byte + nama device setelah SEMUA accept
  selesai.** Jadi klien wajib membuka socket video (+audio) **dan control dulu**,
  baru membaca. Kalau klien membaca nama device dulu lalu baru membuka control,
  keduanya saling tunggu — **deadlock**. Ini bug nyata yang ketemu saat tes di
  HP asli (lihat `ScrcpyServer.connect`).
* server menulis **1 dummy byte** di socket pertama → client **wajib** membuang
  byte itu sebelum membaca 64 byte nama device.
* urutan baca video socket: `1 B dummy` → `64 B nama device` → **`16 B stream
  meta`** = `codec id` 4 B + `flags` 4 B (`0x80000000`, bit 0 = client resize)
  + `width` 4 B + `height` 4 B → paket berulang `[uint64 pts|flags][uint32 size][payload]`.
* ⚠️ **scrcpy ≥ 4 menggeser flag paket 1 bit**: `SESSION = 1<<63`,
  `CONFIG = 1<<62`, `KEY_FRAME = 1<<61`, PTS = 61 bit signed. Klien yang ditulis
  untuk scrcpy ≤ 3.x akan salah baca setiap paket. Paket ber-flag `SESSION`
  bukan data video → jangan di-feed ke decoder.
* codec id `0` = stream dinonaktifkan device, `1` = configuration error.
* log server masuk **logcat**, bukan stdout (`Ln.disableSystemStreams()`) —
  pakai `engine/scrcpy.py:logcat_tail()`, jangan buang waktu membaca file log.
* kontrol: socket biner **dua arah**; device bisa mendorong `DeviceMessage`
  (clipboard). Kalau tidak dibaca, thread penulis di device akhirnya ngeblok —
  makanya `ScrcpyServer.start_control_reader()` wajib dijalankan.
* versi jar **harus** sama dengan argumen versi; tersimpan di `vendor/scrcpy/version.txt`

## iOS (lewat Wi-Fi, AirPlay)

Semua aplikasi yang bisa mirror iPhone ke Windows memakai cara yang sama:
iPhone di-**Screen Mirroring** ke sebuah **receiver AirPlay**. Apple tidak
menyediakan API resminya, jadi ini protokol reverse-engineered — persis seperti
yang dipakai aplikasi referensi.

### iOS 27+ lewat USB / Wi-Fi (video + kontrol penuh)

Ini jalur "kontrol penuh": mouse, keyboard, tombol, dan (di viewer) sentuh.
Transportnya tunnel RemoteXPC milik Apple — sama seperti Xcode Device Hub.
`pymobiledevice3` yang menanganinya, dan viewer-nya kami embed di preview.

Syarat:

1. `python -m pip install pymobiledevice3` (GPL-3.0, sudah ada di `requirements.txt`)
2. iPhone **iOS 27+** (versi lama menerima input tapi **tidak mengirim frame** —
   batasan Apple, bukan bug kita)
3. **Developer Mode** aktif + DDI ter-mount → tombol **Mount DDI** di panel
4. Untuk USB: driver Apple (Apple Devices / iTunes)

Pakai: panel **Connection → iOS 27+ → Start**. Viewer muncul di area preview dan
sudah punya kontrol sentuh + keyboard sendiri.

```powershell
# alat bantu kalau perlu cek manual
pymobiledevice3 usbmux list                     # iPhone terdeteksi?
pymobiledevice3 mounter auto-mount              # DDI
pymobiledevice3 developer core-device display serve-web --http-port 8788
```

### iOS 17-26 lewat Wi-Fi (AirPlay, video saja)

**Yang sudah ada di sini**

* `engine/airplay.py` menjalankan **uxplay** sebagai proses terpisah dan mengambil
  stream H.264/HEVC-nya lewat GStreamer TCP sink, lalu masuk ke pipeline preview
  yang sama dengan Android (decode → JPEG → WebSocket → canvas).
* Auto-deteksi codec: iPhone umumnya HEVC, scrcpy H.264 (`detect_codec()`).
* UI: panel **Connection → iOS (AirPlay)** → **Start**, lalu di iPhone pilih nama
  receiver di *Screen Mirroring*. Kartu *iOS* menampilkan kesiapan host.
* Terverifikasi end-to-end tanpa iPhone memakai `scripts/mock_airplay.py` +
  `tests/test_ios_pipeline.py` (codec detection, decode, fan-out, teardown).

**Yang perlu kamu siapkan sekali**

1. **GStreamer** runtime 1.x untuk Windows (installer MSVC dari gstreamer.freedesktop.org).
2. **uxplay** untuk Windows — taruh di `vendor/uxplay/uxplay.exe` atau set
   `SOLDEV_UXPLAY` ke path binary-nya.
3. Jalankan aplikasi → Connection → **iOS (AirPlay)** → Start.

**Catatan jujur**

* ⚠️ **Belum pernah diuji dengan iPhone asli** (tidak ada perangkat iOS saat
  pengembangan). Pipeline + mock lulus sepenuhnya; sisa risikonya ada di sisi
  uxplay/GStreamer, termasuk string sink GStreamer yang bisa beda antar build —
  override dengan `SOLDEV_AIRPLAY_SINK`.
* **AirPlay hanya mengirim video**: tidak ada kanal input, jadi tap/swipe/gesture
  bar tidak berlaku untuk iOS. Kontrol iPhone butuh jalur USB
  (`pymobiledevice3`, GPL-3.0; butuh iOS 27+, Developer Mode, DDI ter-mount).
* **Lisensi**: uxplay itu **GPL-3.0**. Di sini dia dijalankan sebagai proses
  terpisah dan **tidak** dibundel ke `.exe`. Kalau kamu ikut mendistribusikannya,
  karya turunannya harus ikut GPL.

## Lisensi

**SolDev Mirror sendiri sekarang GPL-3.0**, bukan MIT lagi. Alasannya: jalur
iOS 27+ memakai `pymobiledevice3`, yang GPL-3.0 — sama seperti Pane dan
iPhone Link. Ini keputusan sadar, bukan kecelakaan.

| Komponen | Lisensi | Aman untuk closed source? |
|---|---|---|
| **SolDev Mirror** | **GPL-3.0** | ❌ (harus ikut GPL) |
| scrcpy / scrcpy-server | Apache-2.0 | ✅ |
| Android platform-tools (adb) | Google SDK terms | ⚠️ redistribusi terbatas |
| PyAV / FFmpeg | LGPL-2.1 / (build) | ✅ dengan syarat |
| **pymobiledevice3** | **GPL-3.0** | ❌ |
| uxplay | GPL-3.0 | ❌ |
| libimobiledevice | LGPL-2.1 | ✅ |

Catatan: `vendor/` tidak masuk git — jalankan `setup-vendor.ps1` di mesin baru.
