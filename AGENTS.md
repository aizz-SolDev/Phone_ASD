# AGENTS.md — SolDev Mirror

Panduan untuk agent (Cline / Antigravity) yang bekerja di repo ini.

## Ringkas

Aplikasi desktop Windows untuk mirroring layar Android (dan nanti iOS), dengan
shell UI bergaya 2 kolom + dark mode. Bagian dari hub **Project I Soldev**
(Mirroring / Bot Genshin / Aerobus). Catatan pusat hub:
`C:\Users\diori\.gemini\antigravity\scratch\HEAD_PROJECT_NOTES.md`.

## Perintah penting

```powershell
# bootstrap (idempotent): adb, scrcpy-server, pip deps
powershell -ExecutionPolicy Bypass -File scripts\setup-vendor.ps1

python run.py                 # jalankan app (API + window 2 proses)
python run.py --browser       # tanpa WebView (debug UI di browser)
python run.py --headless      # API saja, tanpa window
python run.py --mock          # tanpa HP: pakai mock device
python build_exe.py           # jadikan SolDevMirror.exe (aplikasi mandiri)

# uji REST API aplikasi yang sedang jalan (HP nyata)
python scripts\\smoke_api.py
# Wi-Fi: aktifkan adb-TCP, connect, buktikan mirroring lewat Wi-Fi
python scripts\\wireless_test.py
# device "hilang" setelah adb tcpip? scan LAN port 5555
python scripts\\find_adb_wifi.py --connect
# acceptance test di HP asli (lihat bagian protokol kalau gagal)
python tests\\test_device_real.py

# cek cepat
python -m py_compile (Get-ChildItem -Recurse -Filter *.py).FullName
python -c "from app.server import app; print(len(app.routes))"
```

Catatan: di mesin ini **execution policy memblokir script**, jadi selalu pakai
`powershell -ExecutionPolicy Bypass -File <script>`.

## Konvensi

* Python 3.12, `from __future__ import annotations`, type hints, dataclass untuk
  config/state. Tanpa dependency baru tanpa alasan jelas.
* Komentar & string user-facing: **Indonesia**, identifier/docstring modul: Inggris.
* Semua perintah eksternal (adb, scrcpy) lewat `engine/adb.py` / `engine/scrcpy.py`,
  jangan `subprocess` langsung dari `app/`.
* UI: HTML/CSS/JS vanilla, tanpa framework, tanpa build step. State di `state`
  object di `app/static/app.js`.
* Jangan taruh kredensial/token di repo. `vendor/` tidak di-commit.

## Peta file

| File | Isi |
|---|---|
| `run.py` | entry point, uvicorn + window pywebview, `WindowBridge` (js_api) |
| `app/server.py` | REST + WS. `POST /api/session/start` = mulai mirroring |
| `app/static/*` | shell UI; `app.js` menarik `/ws/stream` (biner JPEG) |
| `engine/adb.py` | wrapper adb + helper input (`input_tap`, `input_swipe`, ...) |
| `engine/scrcpy.py` | `ScrcpyServer`: push jar, forward, baca paket video |
| `engine/encoder.py` | `H264ToJpeg`: PyAV decode → JPEG, `last_dimensions` untuk rotasi |
| `engine/control.py` | protokol biner kontrol scrcpy: serializer (`inject_touch`, ...) + `parse_message` |
| `engine/session.py` | `MirrorSession` singleton: start/stop, fan-out, input, status |
| `engine/airplay.py` | receiver AirPlay (uxplay) -> stream H.264/HEVC untuk iOS |
| `engine/ios_native.py` | iOS 27+ over USB/Wi-Fi: pymobiledevice3 (tunnel Xcode) |
| `engine/rtp.py` | depacketizer RTP -> Annex-B (H.264/H.265), + packetizer untuk tes |
| `engine/paths.py` | resolusi path yang jalan di source **dan** di exe frozen |
| `scripts/make_icon.py` | generate `assets/soldev-mirror.ico` (reproducible) |
| `scripts/mock_airplay.py` | mock receiver AirPlay (tes jalur iOS tanpa iPhone) |
| `scripts/introspect_pmd3.py` | cetak API pymobiledevice3 yang kita pakai |
| `scripts/introspect_screen_stream.py` | cetak signature screen_stream & hid_service |
| `build_exe.py` | build `SolDevMirror.exe` via PyInstaller (+ copy vendor) |
| `SolDevMirror.spec` | spec PyInstaller: hidden imports uvicorn/webview, datas |
| `scripts/mock_device.py` | mock scrcpy-server: tes seluruh pipeline tanpa HP |
| `scripts/probe_tunnel.py` | probe handshake byte-level + hexdump (debugging protokol) |
| `scripts/smoke_api.py` | uji REST API aplikasi yang sedang jalan (pakai HP nyata) |
| `scripts/wireless_test.py` | aktifkan adb-TCP + connect + buktikan mirroring lewat Wi-Fi |
| `scripts/find_adb_wifi.py` | scan LAN port 5555 (pengganti mDNS untuk Android 9) |
| `tests/` | `test_control_vectors.py`, `test_pipeline_mock.py`, `test_session_mock.py`, `test_ui_wiring.py`, `test_device_real.py` |

## Detail protokol scrcpy (jangan ditebak-tebak)

Semua di bawah diambil dari sumber resmi scrcpy; jangan "kira-kira" lagi.

* jar: `vendor/scrcpy/scrcpy-server`, versi di `vendor/scrcpy/version.txt`
  (argumen pertama `app_process`; **harus sama** dengan jar).
* `tunnel_forward=true` → server membuka **satu** `LocalServerSocket` bernama
  `scrcpy` dan `accept()` **3x berurutan: video → audio → control**. Semua pakai
  nama abstract socket yang sama (`localabstract:scrcpy`); beda port TCP lokal
  karena tiap `adb forward` punya koneksi sendiri. **Tidak ada** `scrcpy_control`.
* ⚠️ **DEADLOCK**: server baru menulis dummy byte + nama device setelah SEMUA
  accept selesai. Klien WAJIB membuka video (+audio) DAN control dulu, baru
  membaca. Membaca nama device dulu = hang selamanya. Ini bug nyata yang ketemu
  hanya saat tes di HP asli; jangan "perbaiki" urutannya.
* **Dummy byte**: server `write(0)` di socket pertama → client harus membuang
  1 byte SEBELUM membaca 64 B nama device.
* header video: `1 B dummy` → `64 B nama device` → **`16 B stream meta`**
  (`codec id` 4 B + `flags` 4 B + `width` 4 B + `height` 4 B) → paket
  `[uint64 pts|flags][uint32 size]` + payload Annex-B.
* ⚠️ **Flag paket scrcpy >= 4 bergeser 1 bit** (dari `Streamer.PACKET_FLAG_*`):
  `SESSION = 1<<63`, `CONFIG = 1<<62`, `KEY_FRAME = 1<<61`, PTS = 61 bit signed.
  Urutan lama (CONFIG 63 / KEY_FRAME 62) bikin semua paket salah baca.
  `flags` di stream meta = `SESSION >> 32` = `0x80000000`, bit 0 = client resize.
* codec id `0` = stream dinonaktifkan, `1` = configuration error.
* **Log server ada di logcat**, bukan stdout (`Ln.disableSystemStreams()`).
  Pakai `engine/scrcpy.py:logcat_tail()`; file `soldev-scrcpy.log` selalu kosong.
* kontrol: `engine/control.py`. Ukuran pesan: touch 32 B, keycode 14 B,
  scroll 21 B, text `5+n`, set_clipboard `14+n`, resize_display 5 B, empty 1 B.
  Vector byte-exact-nya di `tests/test_control_vectors.py` (dari test suite scrcpy).
* kontrol itu **dua arah**: jalankan `start_control_reader()` atau device ngeblok.
* Opsi server dipisah spasi `key=value`, mis. `max_size=1280 max_fps=60`.

## Jebakan yang sudah pernah kena

1. **Execution policy** memblokir `.ps1` → pakai `-ExecutionPolicy Bypass -File`.
2. Terminal Cline kadang tidak melaporkan output; tulis hasil ke file lalu baca
   file itu (`read_files`) daripada mengandalkan stdout.
3. `pythonnet` (dependensi pywebview) di-compile dari sdist `proxy_tools` —
   butuh beberapa menit pada install pertama.
4. `adb forward` harus di-`--remove` saat teardown, kalau tidak port tertinggal
   dan sesi berikutnya gagal (sudah ditangani di `ScrcpyServer.stop`).
5. **Klaim "RAM 40–79 MB"** di referensi itu karena native Rust. Build Python ini
   realistis 90–150 MB — jangan janjikan angka referensi.
6. **`socket.create_connection(host, port, timeout)` menempelkan timeout ke
   socket.** Ini bikin reader control mati `TimeoutError` setelah 2 detik idle →
   clipboard/input diam-diam rusak. Selalu `sock.settimeout(None)` setelah connect
   (lihat `ScrcpyServer.connect`). Ada tes regresinya di `test_pipeline_mock.py`.
7. **Nama socket kontrol BUKAN `scrcpy_control`** — pernah bikin kode salah di
   iterasi awal. Nama abstract socket-nya sama untuk video/audio/control.
8. **stderr pywebview berisik**: `CoreWebView2 ... only be accessed from the UI
   thread` / `AccessibilityObject.Bounds.Empty.Empty...`. Itu bug pywebview +
   pythonnet saat enumerasi properti .NET, **tidak memengaruhi fungsi**. Jangan
   kejar-kejar ini; cukup diabaikan.
9. **DEADLOCK connect (ketemu di HP asli, bukan di mock!).** Server menunggu
   accept control sebelum mengirim nama device, jadi klien harus buka video +
   control dulu lalu baca. Gejalanya: python blocked, CPU ~0, log server bersih,
   `app_process` jalan dengan state `__skb_recv_datagram`. Mock device sekarang
   meniru urutan ini (`control_wait`) supaya regresi langsung tertangkap.
10. **Handshake TIDAK BOLEH pakai blocking read tanpa timeout.** `connect()`
    memakai `HANDSHAKE_TIMEOUT` supaya hang jadi error yang jelas; hanya fase
    streaming yang `settimeout(None)`.
11. **Output python lewat pipeline PowerShell bisa HILANG** kalau prosesnya
    di-kill (`python ... | Out-File`). Untuk tes panjang: `Start-Process cmd.exe
    /c "python -u ... > file 2>&1"` supaya anak proses menulis langsung ke file
    dan bisa dipantau live.
12. **pythonnet/pywebview men-starve uvicorn** kalau keduanya di proses yang
    sama: message loop WebView2 bikin thread API kelaparan, HTTP menggantung
    sampai timeout (gejala: `curl` ke 127.0.0.1 hang, padahal port listening).
    Solusinya `run.py` memisahkan API (proses induk) dan window (proses anak,
    `--window`). **Jangan gabungkan kembali.**
13. **`urllib`/`Invoke-WebRequest` bisa hang saat memanggil 127.0.0.1** kalau
    ada proxy sistem/env. `scripts/smoke_api.py` memakai
    `ProxyHandler({})` untuk mem-bypass; `curl.exe` juga tidak menghormati proxy.
    Kalau HTTP lokal "hang", tes dulu dengan `curl.exe -m 10`.
14. **`adb tcpip <port>` MEMUTUS koneksi USB** (adbd restart ke mode TCP), jadi
    serial USB langsung hilang. Karena itu `adb.device_ip()` harus dipanggil
    **sebelum** `adb tcpip` (lihat `enable_wireless`) — kalau dibalik, IP tidak
    pernah terdeteksi dan device jadi "tersesat" (tidak ada USB, IP tidak tahu).
    Jalan keluarnya: `python scripts\find_adb_wifi.py --connect` (scan LAN port
    5555). mDNS adb hanya ada di Android 11+, jadi Android 9 wajib scan manual.
15. **PowerShell 5.1 membuang kutip ganda** di argumen native, jadi
    `curl.exe -d '{"a":"b"}'` sampai ke curl sebagai `{a:b}` → FastAPI balas
    `JSON decode error` dengan `"input":{}`. Untuk JSON, pakai Python
    (`scripts/smoke_api.py`, `scripts/wireless_test.py`) atau `-d '@file'`.
16. **pywebview >= 6**: parameter `icon` ada di **`webview.start()`**, BUKAN di
    `create_window()` (kalau salah: `TypeError: unexpected keyword argument
    'icon'` dan window tidak pernah muncul). Set juga
    `SetCurrentProcessExplicitAppUserModelID` supaya taskbar tidak menampilkan
    ikon Python.
17. **Frozen build: proses anak window harus dijalankan TANPA path script.**
    `[sys.executable, str(__file__), "--window", ...]` benar saat source, tapi
    saat frozen `sys.executable` sudah aplikasinya → argparse menolak path itu →
    anak mati → induk ikut mati **tanpa pesan** (build `--windowed` tidak punya
    stdout). Lihat `run.py`; gunakan `paths.is_frozen()`.
18. **Path harus lewat `engine/paths.py`**, jangan `Path(__file__).parent` yang
    di-hardcode: frozen app punya `_internal/` (bundle) dan folder exe
    (yang terlihat user) — `vendor/` ada di folder exe, `assets/`+`app/static`
    di bundle. `vendor/` sengaja tidak di-bundle (adb tidak boleh
    diredistribusi) dan disalin oleh `build_exe.py`; override: `SOLDEV_VENDOR`.
19. **Build `--windowed` → `sys.stdout` is None** sehingga setiap
    `print(..., flush=True)` meledak. `run._ensure_streams()` mengarahkannya ke
    os.devnull. Saat debug, build `python build_exe.py --console`.
20. **iOS/AirPlay**: uxplay itu **GPL-3.0** → dijalankan sebagai proses terpisah
    dan **tidak** dibundel ke exe (`build_exe.py` tidak menyalinnya). AirPlay
    **tidak punya kanal input** (tap/swipe tidak berlaku); kontrol butuh jalur
    USB. String sink GStreamer (`-vs`) bisa berbeda antar build uxplay → jangan
    hardcode, pakai `SOLDEV_AIRPLAY_SINK`. Streaming pymobiledevice3 (jalur USB)
    butuh **iOS 27+**, Developer Mode, dan DDI ter-mount — bukan sesuatu yang
    bisa diasumsikan ada.
21. **iOS 27+ sengaja TIDAK ditulis ulang.** Di `pymobiledevice3` sudah ada
    tunnel RSD, depacketizer RTP/HEVC (`screen_stream.depacketize_hevc`),
    pembentuk hvcC, dan injektor HID (`UniversalHIDServiceService.send_touchscreen`,
    koordinat **0..65535**). Menulis ulang itu tanpa iPhone = kode tak terverifikasi,
    jadi `engine/ios_native.py` menjalankan viewer `display serve-web` sebagai
    proses anak dan UI meng-embed-nya lewat iframe. **Konsekuensi: proyek jadi
    GPL-3.0** karena pymobiledevice3 GPL-3.0. `engine/rtp.py` tetap ditulis dan
    diuji (round-trip HEVC/H.264) sebagai fondasi kalau nanti mau baca stream-nya
    in-process (butuh tunnel via `pymobiledevice3 tunneld`).
22. **Batasan nyata iOS** yang sudah dikonfirmasi sumbernya: video butuh **iOS 27+**
    (`display_service.VIDEO_STREAM_MIN_VERSION = Version("27.0")`); iOS 26 ke bawah
    menerima input tapi tidak mengirim frame; dan iOS menolak mulai mirroring kalau
    ada app foreground yang memakai kamera/mikrofon. Jangan janjikan lebih dari ini.

## Fase berikutnya

0. ✅ **Fase 2 (kontrol latensi rendah) SELESAI & TERUJI DI HP ASLI.**
   Device uji: **ASUS_X01BDA (Android 9, SDK 28, arm64-v8a, 1080x2280)**, stream
   606x1280 h264, input via control socket, teardown bersih. Dua bug protokol
   ditemukan di sini (deadlock ordering + meta/flag scrcpy 5) — lihat bagian
   protokol di atas sebelum menyentuh `engine/scrcpy.py`.
   Catatan: layar diam = fps rendah; itu normal (MediaCodec hanya kirim saat ada
   perubahan), makanya `tests/test_device_real.py` menggerakkan layar saat ukur.
1. **Audio**: scrcpy `audio=true` + OPUS decode (PyAV) → `sounddevice` (sudah
   terpasang). Ingat: socket audio di-accept **setelah video dan sebelum
   control**, jadi urutan connect harus video → audio → control.
2. **iOS**: jalur Wi-Fi (AirPlay via uxplay) sudah diimplementasi + teruji dengan
   mock (`tests/test_ios_pipeline.py`). **Sisa: uji dengan iPhone asli** — kalau
   gagal, cek `soldev-airplay.log` dan sesuaikan `SOLDEV_AIRPLAY_SINK` (string
   sink GStreamer berbeda antar build uxplay). Jalur USB (pymobiledevice3) belum
   di-wire; dia yang bisa memberi kontrol input untuk iOS.
3. **Recording** (`--record`), **virtual display**, **clipboard ke device**.
4. **Virtual webcam**: Windows 11 `MFCreateVirtualCamera` (tanpa driver).
5. **Gateway UI**: tambah entry "Mirroring / Bot Genshin / Aerobus" sebelum app
   di-embed ke website `Project I Soldev`.
