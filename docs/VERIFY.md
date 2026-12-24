# Verifikasi Lokal di Raspberry Pi 3B

Semua perintah dijalankan di Pi sebagai user `pi` (kecuali yang memakai `sudo`).
Asumsi path repo: `/home/pi/edge-assistant-rpi`. Sesuaikan bila berbeda.

## 0. Prasyarat

```bash
sudo apt-get update
sudo apt-get install -y python3 espeak-ng util-linux
# speaker 3.5mm terpasang, Tailscale aktif di Pi
sudo usermod -aG audio pi
sudo tailscale set --operator=pi   # agar `tailscale status` jalan sebagai user pi
mkdir -p /home/pi/edge-assistant-rpi/var
```

Batasi journald agar SD card awet:

```bash
sudo mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=50M\n' | sudo tee /etc/systemd/journald.conf.d/edge-assistant.conf
sudo systemctl restart systemd-journald
```

Siapkan secret:

```bash
cd /home/pi/edge-assistant-rpi
cp .env.example .env
chmod 600 .env
nano .env   # isi ICS_URL, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
```

## 1. Tes unit (tanpa jaringan/audio)

```bash
cd /home/pi/edge-assistant-rpi
python3 -m py_compile scripts/sync_ics.py scripts/notify.py scripts/healthcheck.py scripts/alarm.py
python3 scripts/test_sync_ics.py
python3 scripts/test_notify.py
python3 scripts/test_healthcheck.py
python3 scripts/test_alarm.py
python3 scripts/test_assistant.py
```

Harapan: semua lulus (`for t in scripts/test_*.py; do python3 $t; done`, saat ini 56 test OK).

## 2. Sync iCal

```bash
python3 scripts/sync_ics.py --env-file .env --output var/calendar.json
python3 -m json.tool var/calendar.json | head -n 30
```

Harapan: keluar `synced N events`, file `var/calendar.json` berisi `synced_at`, `source_hash`, `events`.
Jika URL salah: exit code non-zero, `var/calendar.json` lama tidak berubah, stderr hanya nama exception (tanpa URL/token).

## 3. Notify / Telegram

```bash
python3 scripts/notify.py --env-file .env --severity warn --component disk --message "tes" --dry-run
python3 scripts/notify.py --env-file .env --severity warn --component disk --message "tes"
python3 scripts/notify.py --env-file .env --severity warn --component disk --message "tes"
```

Harapan: dry-run mencetak `[warn] disk: tes`; panggilan pertama `sent`; panggilan kedua `suppressed` (cooldown 900s).
`crit` selalu `sent`. State cooldown ada di `/run/edge-assistant/alerts.json`.

## 4. Healthcheck

```bash
python3 scripts/healthcheck.py --env-file .env --dry-run
```

Isi `HEALTH_SYSTEMD_UNITS=edge-sync.timer,edge-alarm.timer,edge-healthcheck.timer` di `.env` setelah timer aktif.
Harapan: baris `health: ...`; `ok: no alerts` bila sehat, atau `dry-run: [warn|crit] <component>: ...` untuk alert.
Saat alert nyata: TTS berbunyi dulu, lalu Telegram dikirim; bila TTS gagal, Telegram tetap dikirim dengan status `tts=failed`.
Alert `warn` di-dedup per `(host, component, severity)` selama `HEALTH_COOLDOWN_SEC`; `crit` selalu kirim.
Alert dianggap terkirim bila salah satu kanal (TTS atau Telegram) berhasil; state cooldown di `/run/edge-assistant/alerts.json`.

## 5. Alarm + TTS

```bash
# tes audio langsung
espeak-ng -v id -a 120 "tes audio alarm"

# dry-run dari kalender nyata
python3 scripts/alarm.py --env-file .env --calendar var/calendar.json --dry-run
```

Tes alarm penuh memakai kalender sementara (event mulai 1 menit lagi, `lead=0`):

```bash
TMP=$(mktemp -d)
NOW=$(date -Iseconds)
python3 - "$TMP/calendar.json" "$NOW" <<'PY'
import json, sys
from datetime import datetime, timedelta
start = datetime.fromisoformat(sys.argv[2]).replace(microsecond=0)
end = start + timedelta(minutes=10)
json.dump({"synced_at": start.isoformat(), "source_hash": "test", "events": [{
    "uid": "test-alarm", "title": "Tes Alarm",
    "start": start.isoformat(), "end": end.isoformat(),
    "alarm_lead_minutes": 0,
}]}, open(sys.argv[1], "w"))
PY
python3 scripts/alarm.py --env-file .env --calendar "$TMP/calendar.json" --state-dir "$TMP/state"
rm -rf "$TMP"
```

Harapan: TTS berbunyi dan Telegram menerima `[warn] tts: Sekarang: Tes Alarm (pukul HH:MM)`.
Bila `espeak-ng` hilang/gagal, pesan Telegram berisi `(TTS gagal: FileNotFoundError)`.

## 6. Pasang systemd unit/timer

```bash
cd /home/pi/edge-assistant-rpi
sudo cp systemd/edge-*.service systemd/edge-*.timer /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/edge-*.service /etc/systemd/system/edge-*.timer
sudo systemctl daemon-reload
sudo systemctl enable --now edge-sync.timer edge-alarm.timer edge-healthcheck.timer
systemctl list-timers 'edge-*' --no-pager
```

Jalankan manual sekali dan cek log:

```bash
sudo systemctl start edge-sync.service edge-alarm.service edge-healthcheck.service
systemctl status edge-sync.service edge-alarm.service edge-healthcheck.service --no-pager
journalctl -u 'edge-*' -n 80 --no-pager
```

Harapan: status `active (exited)`/success; log tidak memuat `TELEGRAM_BOT_TOKEN`, URL `.ics`, atau isi `.env`.
Pastikan `.env` tidak terlacak git (`git check-ignore .env`) bila repo di-init git.

## 7. Cek akhir

```bash
stat -c '%a %n' .env                       # 600
ls -l var/calendar.json /run/edge-assistant/
systemctl is-enabled edge-sync.timer edge-alarm.timer edge-healthcheck.timer
systemctl is-active edge-sync.timer edge-alarm.timer edge-healthcheck.timer
```

Kriteria Phase 1 selesai:
- `var/calendar.json` terisi dari `.ics` dan sync otomatis tiap 15 menit.
- Alarm `lead`/`due` berbunyi lewat speaker 3.5mm + TTS, dan Telegram menerima mirror/fallback.
- Healthcheck mengirim alert disk/RAM/swap/systemd/Tailscale dengan cooldown.
- Ketiga timer `active` dan `.env` tidak pernah ter-commit.

## 8. Telegram bot + prompt jadwal

Prasyarat (stdlib saja, tanpa `.venv`):

```bash
sudo apt-get install -y ffmpeg alsa-utils
# Voice note/mic: buat API key gratis di https://console.groq.com/keys lalu isi di .env:
#   GROQ_API_KEY=gsk_...
# Tanpa key: perintah teks tetap jalan, voice dibalas "GROQ_API_KEY belum diisi".
```

Install/start bot:

```bash
sudo cp systemd/edge-telegram.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now edge-telegram.service
systemctl status edge-telegram.service --no-pager
journalctl -u edge-telegram.service -n 30 --no-pager
```

Kirim chat ke bot `@pi3b_edge_bot` (hanya `TELEGRAM_CHAT_ID` yang dilayani):

```text
bantuan
tambah jadwal rapat evaluasi besok jam 9
tambah deadline laporan 25-12-2026 jam 23:59
ingatkan saya besok jam 7 pagi minum obat
daftar jadwal
hapus jadwal <id atau judul>
```

Harapan: bot membalas `OK jadwal #<id>: ...`, `OK deadline #<id>: ...`, atau daftar; perubahan langsung terlihat di `var/calendar.json` dan ikut dibaca `edge-alarm.timer`. Bisa juga kirim voice note Telegram; bot membalas `Dengar: "..."` lalu hasil perintah.

Batasan: perintah harus pola yang dikenali (lihat `bantuan`). Hapus hanya untuk event lokal; event dari ICS remote read-only.

## 9. Voice mic prompt lokal

Pasang mic USB, cek device dan grup audio:

```bash
arecord -l
# bila perlu set device di .env: VOICE_ALSA_DEVICE=plughw:<card>,0
cd /home/pi/edge-assistant-rpi
sudo cp systemd/edge-voice.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now edge-voice.service
journalctl -u edge-voice.service -f
```

Tes pipeline tanpa mic memakai file audio:

```bash
espeak-ng -v id -w /tmp/perintah.wav "daftar jadwal besok"
python3 scripts/voice_prompt.py --env-file .env --wav /tmp/perintah.wav --no-speak
rm -f /tmp/perintah.wav
```

Saat service aktif: ucapkan perintah yang sama di dekat mic (VAD otomatis mendeteksi suara), lalu jawaban diucapkan lewat speaker dan dijalankan. Threshold noise bisa diatur lewat `VOICE_RMS_THRESHOLD` (0 = kalibrasi otomatis); `VOICE_MAX_SECONDS` default 10.

Catatan: kalau mic belum terpasang, `edge-voice.service` berhenti bersih dengan log `mic capture tidak ditemukan`. Setelah plug mic, jalankan `sudo systemctl restart edge-voice.service`.

## 10. Alarm hari kerja + wake-up escalation + briefing

```text
alarm hari kerja jam 5:30          -> OK alarm #<id> ... hari kerja pukul 05:30
alarm besok jam 6                  -> alarm sekali
daftar alarm / hapus alarm <id>
briefing                           -> ringkasan hari ini (jadwal, deadline 3 hari, cuaca, status Pi)
bangun                             -> hentikan alarm yang berbunyi + kirim briefing
```

Alur: alarm berbunyi (TTS + Telegram, briefing dikirim Telegram) -> 5 menit tanpa `bangun`: lebih keras
+ Telegram -> 10 menit: 3x keras tiap ~2 menit -> berhenti otomatis 30 menit. Setelah `bangun`, briefing
dibacakan TTS pada tick berikutnya (<= 1 menit). Lokasi cuaca: kirim Location di Telegram atau `lokasi karawang`
(cek: `lokasi`); fallback `WEATHER_LAT`/`WEATHER_LON` di `.env`.

Tes cepat tanpa menunggu pagi: `alarm hari ini jam <HH:MM 2 menit lagi>` lalu pantau
`journalctl -u edge-alarm.service -f`; balas `bangun` sebelum/after 5 menit untuk melihat eskalasi.

## 10b. Volume speaker Pi

```text
volume / volume 70 / volume naik / volume turun      (Telegram atau "halo pi volume 70")
```
Cek: `amixer -M -c Headphones sget PCM`. Alarm bangun (level 3) tetap 100% walau volume dikecilkan.

## 10c. Bluetooth speaker (HP -> Pi -> speaker 3.5mm)

```bash
bash scripts/setup_bluetooth.sh     # sekali: bluez-alsa, AutoEnable=false, polkit edge-bt*, unit
```
```text
bluetooth pair    -> 2 menit discoverable "Edge Speaker" (Just Works), lalu trusted
bluetooth on      -> radio on, hanya perangkat ter-pair yang bisa connect
bluetooth off     -> putus + radio rfkill block (default; WiFi berbagi chip dengan BT)
bluetooth         -> status + daftar ter-pair
```
Musik ikut mixer `volume` Pi (dan volume HP). Cek: `bluetoothctl show`, `journalctl -u bluealsa-aplay -f`.

## 10d. Spotify Connect (HP -> Pi Assistant -> speaker 3.5mm)

```bash
bash scripts/setup_spotify.sh       # sekali: raspotify (librespot), nama "Pi Assistant", ufw 4070/tcp LAN
```
HP di WiFi yang sama -> Spotify -> ikon perangkat -> **Pi Assistant** (akun Premium). Setelah sekali
terhubung, kredensial tersimpan dan Pi juga muncul di daftar perangkat dari luar rumah. Volume Spotify =
softvol (tidak mengubah mixer; alarm tetap 100%); TTS/alarm tercampur di atas musik (ALSA dmix).
Cek: `systemctl status raspotify`, `journalctl -u raspotify -f`,
`curl -s http://pi3b-edge.local:4070/?action=getInfo`.

Masalah dikenal (2026-12-24): bisa connect tapi semua lagu di-skip, log `error audio key 0 1` /
`Unable to load key` = Spotify menolak kunci audio untuk librespot pada sebagian akun (librespot
#1649, belum ada fix; PR #1763 retry key). Bukan konfigurasi Pi. Alternatif: `bluetooth on` (HP -> Pi A2DP).

## 11. Pomodoro

```text
pomodoro                 -> fokus 25 / istirahat 5 / long 15 tiap 4 sesi
pomodoro 50 10 20        -> durasi custom (menit)
status pomodoro / stop pomodoro
```

Pergantian fase diumumkan TTS + Telegram oleh tick `edge-alarm` (tiap menit). Selama fokus, alert
healthcheck `warn` ditunda (`alert deferred (pomodoro focus)` di log); `crit` tetap dikirim.

## 12. MQTT broker + perangkat

```bash
bash scripts/setup_mqtt.sh                 # idempoten: mosquitto, CA/TLS, ACL, MQTT_* di .env
ss -ltn | grep -E ':1883|:8883'            # 127.0.0.1:1883 dan 0.0.0.0:8883
bash scripts/mqtt_add_device.sh laptop     # -> var/agents/laptop.json (600) + var/mqtt-ca.crt
```

Pasang agent di perangkat: lihat `agent/README.md` (Linux systemd user, Windows Task Scheduler, Android).
Tes dari Telegram: `daftar perangkat`, `laptop status`, `laptop notif halo`, `laptop kunci`.
Hapus perangkat: `sudo mosquitto_passwd -D /etc/mosquitto/edge.passwd <name> && sudo systemctl reload mosquitto`.

## 13. Mic USB (persiapan)

```bash
sudo cp systemd/90-edge-mic.rules /etc/udev/rules.d/ && sudo udevadm control --reload
# colok mic -> udev me-restart edge-voice.service otomatis
arecord -l                                  # harus ada card USB
journalctl -u edge-voice.service -f         # "voice: listening on plughw:X,0"
```

Ucapkan `halo pi daftar jadwal besok` (wajib kata panggil). Saat alarm berbunyi, cukup `bangun`.
Setelah itu 20 detik percakapan tanpa kata panggil; bicara saat Pi menjawab = menyela; `stop`/`diam`/`cukup`
menghentikan suara. Lanjutan ("yang tadi jam berapa?") memakai riwayat. Log: `journalctl -u edge-voice -f`.
Bila sensitif/kurang peka: `VOICE_RMS_THRESHOLD` di `.env` (0 = kalibrasi otomatis).

## 14. Tombol inline

Kirim `pomodoro` -> muncul `[⏹ Stop Fokus] [➕ Tambah 10m]`; tekan sekali: tombol hilang, balasan
muncul; tekan ulang tidak mungkin (keyboard dikosongkan; token sekali pakai). Alarm berbunyi ->
`[⏰ Bangun] [Snooze 5m] [Snooze 10m]`. Kalimat bebas berisiko (mis. "tidurin laptop") ->
`[✅ Ya, Eksekusi] [✖ Batal]` (kedaluwarsa 3 menit). Cek token: `cat /run/edge-assistant/buttons.json`.

## 15. Catatan & keuangan

```text
catat ide skripsi IoT  ·  todo print KRS  ·  catatan  ·  cari catatan skripsi  ·  selesai #id
keluar 22rb makan siang  ·  masuk 300rb proyek  ·  "tadi beli makan 22rb sama kopi 15rb" (LLM pisah)
edit transaksi #id nominal 25rb  ·  hapus transaksi #id  ·  mutasi  ·  saldo  ·  rekap minggu ini
```
Sheets: update `gcal/Code.gs` ke versi baru (gcal/README.md "Update script"), lalu transaksi pertama
membuat spreadsheet "Edge Finance" (tab Transaksi + Ringkasan). Offline: balasan `⏳ Sheets offline`,
antrean terkirim saat `edge-sync` berikutnya (`journalctl -u edge-sync -n 5` -> `sheets: pushed N`).
DB: `sqlite3 var/edge.db 'select count(*), sum(synced=0) from transactions'` (bila sqlite3 CLI ada).

## 16. Study bridge

`materi rangkaian RLC orde dua ke claude` -> tombol `[💻 Buka di laptop]` / `[📩 Kirim Prompt ke Sini]`.
Laptop (agent versi baru + `open_study` di `actions` config + `wl-copy`/`xclip`) membuka claude.ai/new,
prompt ada di clipboard. Tanpa perangkat online, prompt dikirim langsung ke Telegram.

## 17. Watcher uptime/SSL/diff

```bash
sudo cp systemd/edge-watch.service systemd/edge-watch.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now edge-watch.timer
python3 scripts/watch.py --env-file .env --dry-run
```
Telegram: `tambah pantau https://situs.ac.id [diff]`, `daftar pantau`, `hapus pantau #id`.

## 17b. Watchdog jaringan

```bash
sudo cp systemd/edge-netwatch.service systemd/edge-netwatch.timer /etc/systemd/system/
sudo cp systemd/edge-wifi-powersave.conf /etc/NetworkManager/conf.d/
sudo systemctl daemon-reload && sudo systemctl enable --now edge-netwatch.timer
cat /run/edge-assistant/netwatch.state      # "0 0" = sehat; "<gagal> <epoch>" saat putus
cat var/netwatch.log                        # riwayat putus/pulih + throttled saat itu
```

## 18. Tulis SD card (telemetri)

```bash
bash scripts/sd_writes.sh 10      # -> "SD writes: N KB in 10 min (~M MB/day)"
```
Sumber tulis sistem di luar repo (diukur 2026-12-23): `tailscaled` menyangga log di
`/var/lib/tailscale/tailscaled.log*.txt`; matikan (support Tailscale tidak bisa lihat log):

```bash
sudo mkdir -p /etc/systemd/system/tailscaled.service.d
printf '[Service]\nEnvironment=TS_NO_LOGS_NO_SUPPORT=true\n' | sudo tee /etc/systemd/system/tailscaled.service.d/edge-nologs.conf
sudo systemctl daemon-reload && sudo systemctl restart tailscaled && tailscale status
```
Cari penulis lain: `sudo find / -xdev -type f -mmin -10 -not -path "/proc/*"`. Journald Pi OS sudah
volatile (`/run/log/journal`), root `noatime`.

Harapan saat idle (tanpa perubahan kalender): hanya journald + `edge.db` saat ada mutasi; `calendar.json`
dan `ics_events.json` tidak berubah mtime antar-sync (`stat -c %y var/calendar.json`). Volatil di
`/run/edge-assistant/` (tmpfs): cooldown, alarm, tombol, pomodoro, watcher, sync_status, TTS cache.

## Troubleshooting

- Tidak ada suara: cek `aplay -l`, pastikan user `pi` di grup `audio` (logout/login), tes `espeak-ng -v id "tes"`.
  Set `TTS_ENABLED=0` bila sengaja mau Telegram-only.
- `tailscale status` gagal permission: jalankan `sudo tailscale set --operator=pi`, atau set `TAILSCALE_CHECK=0` sementara.
- Alert systemd tidak muncul: `HEALTH_SYSTEMD_UNITS` kosong secara default; isi setelah timer aktif.
- Path berbeda dari `/home/pi/edge-assistant-rpi`: ubah `WorkingDirectory`, `EnvironmentFile`, `ExecStart`, `ReadWritePaths` di semua unit `systemd/`.
- Pesan `flock: failed to get lock`: proses sebelumnya masih jalan (normal, tick berikutnya dilewati).
