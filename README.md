# Edge Assistant RPi (Pi Assistant)

Asisten pribadi, pengatur rutinitas, dan pengontrol perangkat berbasis **Raspberry Pi 3B headless (1 GB RAM)** yang ringan, hemat tulis SD card, dan berjalan penuh dengan Python stdlib + layanan sistem Linux (`systemd`, `mosquitto`, ALSA).

---

## Fitur Utama

### 1. Kalender & Alarm Cerdas
- **Sinkronisasi Google Calendar & iCal (`sync_ics.py`, `gcal.py`):** Mengambil jadwal dari Google Calendar lewat bridge Google Apps Script (`gcal/Code.gs`) atau fallback URL `.ics`, digabung dengan jadwal/alarm lokal (`var/local_events.json`) secara atomik ke `var/calendar.json`.
- **Alarm Hari Kerja & Wake-Up Escalation (`alarm.py`, `calendar_store.py`):** Mendukung alarm sekali jalan maupun berulang hari kerja (`repeat: weekdays`, dijabarkan 14 hari ke depan). Jika belum dibalas `bangun`, volume dan frekuensi peringatan meningkat bertahap hingga berhenti otomatis sesuai `WAKE_MAX_MIN`.
- **Snooze & Briefing Pagi (`briefing.py`):** Tombol snooze 5/10 menit; saat alarm pertama hari itu (dan dibacakan TTS setelah `bangun`), Pi mengirim ringkasan jadwal, deadline 3 hari ke depan, prakiraan cuaca per jam (Open-Meteo, tanpa API key), dan status Pi.

### 2. Telegram Bot, Suara Lokal & LLM
- **Bot Telegram (`telegram_bot.py`):** Long-polling khusus `TELEGRAM_CHAT_ID` (allowlist) untuk perintah teks, voice note (Groq Whisper STT), lokasi cuaca, dan **tombol inline sekali pakai** (`buttons.py`, disimpan di `tmpfs`).
- **Voice Mic Lokal (`voice_prompt.py`, `voice_stt.py`):** Mendengarkan mic USB secara kontinu dengan VAD, kata panggil fuzzy (`halo pi`, `hai pi`, `asisten`), jendela percakapan lanjutan, filter anti-halusinasi (`VOICE_MIN_PEAK_DBFS`), serta *barge-in* / kata `stop` saat Pi sedang berbicara.
- **TTS & Volume (`tts_worker.py`, `alarm.py`):** TTS cloud Edge (streaming `mpg123`) dengan fallback Piper offline lalu `espeak-ng`, serta kontrol volume ALSA (`volume 70`, `volume naik/turun`) kecuali level eskalasi bangun yang selalu 100%.
- **LLM Penerjemah (`llm.py`):** Menggunakan Groq (`openai/gpt-oss-120b`) hanya sebagai penerjemah kalimat bebas ke maksimal 3 perintah grammar tervalidasi. Aksi berisiko (`hapus`, `kunci`/`sleep`, `bluetooth pair`) selalu meminta konfirmasi (`ya` / tombol `[Ya, Eksekusi]`).

### 3. Saham Harian (IDX), Brief & Mode Bacakan
- **Berita Saham Hari Ini (`stocks.py`):** RSS CNBC Indonesia Market, Kontan Investasi, Liputan6 Saham, dan IDX Channel (hanya terbitan hari ini WIB, dedup SHA-256), dirangkum Groq ke JSON ketat: sentimen, pandangan analis, potensi, risiko, dan level *entry/TP/cut loss* **hanya bila angkanya tertulis di berita hari ini**. Watchlist diprioritaskan (`watchlist add BBCA`), cache SQLite, `saham [TICKER] [audio|update]`, terkirim otomatis hari kerja 08:15 & 16:30 WIB (dilewati saat libur bursa dari kalender libur Google + 31 Des, dan saat fokus pomodoro). Tanpa LLM tetap tampil judul berita. Bukan saran finansial (DYOR).
- **Brief Composer (`brief [besok] [audio]`):** satu ringkasan jadwal, cuaca, status Pi (RAM, daya), dan highlight saham; `audio`/tombol 🔊 membacakannya di speaker Pi (~45-60 detik).
- **Mode Bacakan (`mode bacakan on|off`):** jawaban info dari Telegram (jadwal, cuaca, saham, brief, saldo, catatan, status Pi) dapat tombol 🔊 Bacakan; saat mode on, jawaban itu juga langsung dibacakan di speaker Pi (konfirmasi/aksi perangkat tidak dibacakan). Status mode tersimpan di `var/read_aloud.json`.

### 4. Produktivitas, Catatan, Keuangan & Study Bridge
- **Pomodoro (`pomodoro.py`):** Siklus fokus/istirahat/istirahat panjang (default `25/5/15`) dengan tombol `[Stop Fokus]` dan `[Tambah 10m]`. Alert healthcheck `warn` ditunda selama fase fokus.
- **Catatan & Keuangan (`edge_db.py`, `notes.py`, `finance.py`):** Disimpan offline di SQLite (`var/edge.db`). Mendukung `todo`, `catat`, pencarian, serta pencatatan pemasukan/pengeluaran (termasuk pemisahan multi-transaksi via LLM) dengan **sinkronisasi 2-arah ke Google Sheets** ("Edge Finance") dan antrean retry otomatis (`synced=0`).
- **Study Bridge (`study.py`):** Perintah `materi <topik> ke claude/gemini` menyusun prompt via Groq lalu membuka `claude.ai/new` atau `gemini.google.com/app` di laptop/PC lewat MQTT + menyalin prompt ke clipboard (fallback ke Telegram jika perangkat offline).

### 5. Kontrol Perangkat, Bluetooth & Spotify
- **MQTT Broker TLS + Agent (`mqtt_lite.py`, `devices.py`, `agent/edge_agent.py`):** Broker Mosquitto lokal + TLS (port `8883`) dengan ACL per perangkat (`%u`). Mendukung agent Linux/Windows (`status`, `notif`, `lock`, `sleep`, `mute`, `volume`, `open`, `open_study`) serta notifikasi perangkat Telegram (`TELEGRAM_DEVICES`).
- **Speaker Bluetooth (`bt_speaker.py`):** Menggunakan `bluez-alsa` A2DP sink (`bluetooth pair/on/off`) dengan radio default nonaktif saat tidak dipakai agar tidak mengganggu WiFi.
- **Spotify Connect (`scripts/setup_spotify.sh`):** `raspotify` (librespot, ~13 MB RAM) membuat Pi muncul sebagai speaker **Pi Assistant** di aplikasi Spotify HP (butuh Premium, WiFi yang sama). Volume HP memakai softvol (alarm tetap 100%), TTS/alarm tetap terdengar di atas musik (ALSA dmix), cache audio mati, port 4070 hanya dari LAN.

### 6. Pemantauan Sistem & Keawetan SD Card
- **Healthcheck (`healthcheck.py`):** Cek berkala tiap 5 menit untuk penggunaan disk, RAM/swap, status semua unit/timer `edge*`, Tailscale, dan *under-voltage* daya (`vcgencmd get_throttled`) dengan cooldown alert. Tersedia juga perintah langsung `status pi` (juga `pi status`, `cek status pi`, `pi health`, `status assistant`) dengan tombol 🔄 Cek Ulang; probe yang gagal dilaporkan sebagai alert, bukan error.
- **Site Watcher (`watch.py`):** Pantau uptime HTTP/HTTPS, masa berlaku sertifikat TLS (< 14 / < 7 hari), dan perubahan konten halaman (`diff`) tiap 10 menit (0 RAM saat idle, alert saat transisi).
- **WiFi Netwatch (`netwatch.sh`):** Memulihkan koneksi WiFi secara bertahap bila putus.
- **Jaringan & Keamanan (`docs/STACK.md`):** `ufw` hanya membuka port untuk LAN + `tailscale0`; AdGuard Home sebagai DNS lokal.
- **Hemat SD Card (`sd_writes.sh`, `tmpfs`):** State volatil (cooldown, alarm, tombol, pomodoro, watcher, status sync) ditempatkan di `/run/edge-assistant/` (`tmpfs`), penulisan `calendar.json` dan `ics_events.json` dilewati jika hash isi tidak berubah, dan SQLite hanya commit saat mutasi.

---

## Arsitektur Layanan di Pi (`systemd/`)

| Unit | Jadwal / Tipe | Fungsi |
|---|---|---|
| `edge-sync.timer` | 15 menit | Sync Google Calendar / ICS -> `var/calendar.json` + retry/pull Sheets |
| `edge-alarm.timer` | 1 menit | Tick Pomodoro + cek alarm, wake escalation, snooze, dan briefing |
| `edge-healthcheck.timer` | 5 menit | Cek disk, RAM/swap, unit systemd, Tailscale, daya (`vcgencmd`) |
| `edge-stocks.timer` | Hari kerja 08:15 & 16:30 | Ringkasan berita saham hari ini ke Telegram (skip libur bursa) |
| `edge-watch.timer` | 10 menit | Cek uptime, TLS expiry, dan diff halaman target |
| `edge-netwatch.timer` | 2 menit (root) | Pemulihan koneksi WiFi otomatis |
| `edge-telegram.service` | Daemon | Bot Telegram long-polling, tombol inline, LLM, voice note |
| `edge-voice.service` | Daemon | Listener mic USB lokal, VAD, Groq STT, TTS balasan |
| `mosquitto.service` | Daemon | Broker MQTT lokal (`127.0.0.1:1883`) & TLS perangkat (`8883`) |
| `edge-bt*.service` | On-demand | Penerima audio Bluetooth (`bluez-alsa`) |
| `raspotify.service` | Daemon ringan | Spotify Connect "Pi Assistant" (librespot, butuh Premium) |

---

## Contoh Perintah (Telegram / Suara)

- **Jadwal & Alarm:** `tambah jadwal rapat besok jam 9`, `tambah deadline laporan 25-12-2026`, `alarm hari kerja jam 5:30`, `daftar jadwal`, `hapus jadwal <id>`, `bangun`, `snooze 5`
- **Briefing & Cuaca:** `brief`, `brief audio`, `brief besok`, `cuaca`, `lokasi karawang`
- **Saham:** `watchlist add BBCA INCO`, `watchlist del BBCA`, `watchlist`, `saham`, `saham BBCA audio`, `saham update`
- **Mode Bacakan:** `mode bacakan on`, `mode bacakan off`, `mode bacakan` (atau tombol 🔊 Bacakan)
- **Spotify:** buka Spotify di HP -> ikon perangkat -> **Pi Assistant**
- **Pomodoro:** `pomodoro`, `pomodoro 50 10 20`, `status pomodoro`, `stop pomodoro`
- **Catatan & Keuangan:** `todo print KRS`, `catat ide proyek`, `selesai #id`, `keluar 22rb makan siang`, `masuk 300rb proyek`, `saldo`, `rekap minggu ini`
- **Perangkat & Belajar:** `daftar perangkat`, `laptop status`, `laptop notif istirahat`, `laptop kunci`, `materi rangkaian RLC ke claude`
- **Sistem & Pantau:** `status pi`, `volume 70`, `bluetooth pair`, `tambah pantau https://contoh.ac.id diff`, `daftar pantau`, `bantuan`

---

## Setup & Pengujian Singkat

1. **Siapkan konfigurasi di Pi:**
   ```bash
   cp .env.example .env
   chmod 600 .env
   # isi TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, ICS_URL / GCAL_*, GROQ_API_KEY
   ```
   Opsional: `bash scripts/setup_spotify.sh` (Spotify Connect), `bash scripts/setup_bluetooth.sh` (speaker Bluetooth), `bash scripts/setup_firewall.sh` (ufw).
   Detail instalasi penuh (paket OS, journald, systemd, MQTT, Bluetooth, Spotify, Google Apps Script, dan agent perangkat) ada di [docs/VERIFY.md](docs/VERIFY.md), [agent/README.md](agent/README.md), dan [gcal/README.md](gcal/README.md).

2. **Jalankan seluruh unit test (tanpa jaringan/perangkat keras):**
   ```bash
   PYTHONDONTWRITEBYTECODE=1 bash -c 'for t in scripts/test_*.py; do python3 "$t"; done'
   ```

---

## Keamanan & Dokumentasi Terkait
- **Tanpa eksekusi shell liar:** Input user maupun output LLM hanya dipetakan ke intent/grammar tervalidasi dan argumen `argv` tetap.
- **Secret terisolasi:** Seluruh kredensial hanya berada di `.env` (`600`) dan `var/agents/*.json` (`600`), tidak pernah di-commit (`.gitignore`).
- **Jaringan privat:** Tidak ada port forwarding publik; akses jarak jauh memakai Tailscale dan MQTT TLS.
- Spesifikasi lengkap: [docs/CONTRACTS.md](docs/CONTRACTS.md) · Keputusan arsitektur: [docs/DECISIONS.md](docs/DECISIONS.md) · Panduan verifikasi: [docs/VERIFY.md](docs/VERIFY.md)
