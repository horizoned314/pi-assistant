# HANDOFF — Edge Assistant (Raspberry Pi 3B)

Status per 2026-12-24: Phase 0-3 selesai dan live (dikonfirmasi user); mode maintenance (debugging + fitur baru). Baca bersama `AGENTS.md` (aturan), `SESSION.md` (status singkat),
`docs/CONTRACTS.md` (skema/payload), `docs/DECISIONS.md` (alasan arsitektur), `docs/VERIFY.md`
(langkah verifikasi). Repo git: `origin git@github.com:horizoned314/pi-assistant.git` (branch master); sumber kebenaran = folder laptop
`~/Documents/edge-assistant-rpi`, di-deploy dengan `rsync` ke Pi.

## 1. Akses & lingkungan

- Pi: `pi@192.168.1.30` (WiFi `wlan0`, hostname `pi3b-edge`), Tailscale `100.126.77.3`.
  SSH: `ssh -o HostKeyAlias=pi3b-edge.local pi@192.168.1.30` (DNS `.local` kadang gagal).
  Key `~/.ssh/id_ed25519` punya passphrase: setelah reboot laptop jalankan `ssh-add`.
- Laptop: Fedora, Python 3.14; Pi: Debian trixie, Python 3.13. `tailscaled` laptop sering off.
- Deploy: `rsync -a --exclude=__pycache__ scripts systemd agent gcal docs pi@192.168.1.30:/home/pi/edge-assistant-rpi/`
  lalu `sudo cp systemd/<unit> /etc/systemd/system/ && sudo systemctl daemon-reload` bila unit berubah,
  dan `sudo systemctl restart edge-telegram edge-voice` bila kode Python bot/voice berubah.
- Tes: `for t in scripts/test_*.py; do python3 $t; done` (126 test, semua OK lokal & Pi 2026-12-24; `test_netwatch.py` pakai fake ip/ping/nmcli).
  Pakai `PYTHONDONTWRITEBYTECODE=1`; test harus terisolasi dari `var/` & `/run` asli (pola: env
  `CALENDAR_PATH`/`NOTIFY_STATE_DIR` ke tempdir).
- Secret hanya di `/home/pi/edge-assistant-rpi/.env` (600): `ICS_URL`, `TELEGRAM_BOT_TOKEN`,
  `TELEGRAM_CHAT_ID`, `GROQ_API_KEY`, `GCAL_URL`, `GCAL_SECRET`, `MQTT_PASSWORD`. Jangan dicetak.
  Password perangkat MQTT di `var/agents/<nama>.json` (600). Edit `.env` dengan grep -v + printf, tanpa echo nilai.

## 2. Layanan di Pi (systemd)

| Unit | Jenis | Isi |
|---|---|---|
| `edge-sync.timer` | 15 mnt | `sync_ics.py`: Google Calendar via bridge (fallback ICS) -> `var/calendar.json` (tulis hanya bila berubah) + retry/pull Sheets |
| `edge-alarm.timer` | 1 mnt | `pomodoro.py` tick + `alarm.py` (lead/due, wake escalation, snooze, briefing alarm pertama, notif terjadwal ke perangkat) |
| `edge-healthcheck.timer` | 5 mnt | disk/RAM/swap/systemd/Tailscale(`warn`)/daya (`vcgencmd`) -> TTS + Telegram, cooldown |
| `edge-stocks.timer` | hari kerja 08:15 & 16:30 WIB | `stocks.py --send --force`: berita saham hari ini -> Telegram (tidak kirim saat fokus pomodoro / libur BEI dari kalender libur Google + 31 Des) |
| `edge-watch.timer` | 10 mnt | `watch.py`: uptime/TLS/diff situs (alert saat transisi) |
| `edge-netwatch.timer` | 2 mnt, root | `netwatch.sh`: reconnect WiFi -> radio -> restart NM -> reboot (>20 mnt down, uptime>30 mnt); log `var/netwatch.log` |
| `edge-telegram.service` | daemon | bot long-polling, tombol inline, LLM, voice note |
| `edge-voice.service` | daemon | mic USB (Jieli, `plughw:1,0`), wake word, percakapan, barge-in |
| `mosquitto` | daemon | MQTT 127.0.0.1:1883 + 8883 TLS, ACL `%u` |
| `edge-bt*.service` | on demand | speaker Bluetooth (polkit: user pi boleh start/stop) |
| `raspotify.service` | daemon (~13 MB) | Spotify Connect "Pi Assistant" -> 3.5mm (`scripts/setup_spotify.sh`, port 4070 LAN) |

Tambahan 2026-12-24: AdGuard Home (DNS :53, UI :3000), ufw aktif, Piper TTS offline, tool CLI; detail + rollback di `docs/STACK.md`. RAM available ~625 MB. State volatil di `/run/edge-assistant/` (tmpfs). Journald Pi OS volatile.

## 3. Fitur & modul (`scripts/`)

- **Parser/handler**: `command_parser.py` (grammar Indonesia deterministik), `command_handler.py`
  (dispatch, `Reply` + tombol, konfirmasi `ya`/`batal`, riwayat percakapan, resync background).
- **LLM** `llm.py`: Groq `openai/gpt-oss-120b` hanya menerjemahkan kalimat bebas -> <=3 perintah
  grammar, divalidasi ulang parser; aksi berisiko (hapus, kunci/sleep, pairing) butuh konfirmasi;
  dilarang mengarang fakta (cuaca/jadwal/saldo -> perintahnya).
- **Kalender** `gcal.py` + `gcal/Code.gs` (Apps Script web app, SECRET): list/add/delete; event berulang
  tidak bisa dihapus dari bot; all-day tidak membunyikan alarm. Hapus cocokkan judul fuzzy + tanggal/jam.
- **Alarm** `alarm.py`, `calendar_store.py` (aturan `repeat: weekdays`, ekspansi 14 hari).
- **Briefing** `briefing.py`: hari ini / `briefing besok`, cuaca per jam Open-Meteo (`cuaca [besok]`),
  lokasi dari Telegram Location / `lokasi <kota>` (`var/location.json`).
- **Mode bacakan** `mode bacakan on|off` (`var/read_aloud.json`): jawaban info Telegram (`SPEAKABLE` di
  `command_handler.py`) dapat tombol 🔊 Bacakan; mode on = juga dibacakan di speaker Pi (sekali per perintah).
- **Saham** `stocks.py`: RSS CNBC Indonesia Market, Kontan Investasi, Liputan6 Saham, IDX Channel (Bisnis/Investor.id/IDX = 403);
  hanya terbit hari ini WIB; Groq JSON divalidasi (ticker harus ada di sumber, level entry/TP/CL dibuang bila angkanya
  tidak tertulis); cache `stock_briefs` 14 hari; `watchlist` SQLite. `brief [audio]` = briefing + highlight saham.
- **Pomodoro** `pomodoro.py` (25/5/15, `+10m`, DND warn).
- **Catatan/keuangan** `edge_db.py`, `notes.py`, `finance.py`: SQLite `var/edge.db`; Sheets 2 arah via
  bridge (`sheet_upsert`/`sheet_pull`, trigger `stampEdit`), retry `synced=0`.
- **Perangkat** `mqtt_lite.py`, `devices.py`, `agent/edge_agent.py`: laptop Fedora terdaftar (systemd user
  `edge-agent.service`, config `~/.config/edge-agent/`); `hp` = perangkat Telegram (`TELEGRAM_DEVICES`,
  notif saja). Study bridge `study.py` + agent `open_study` (URL hardcode claude/gemini + clipboard).
- **Suara**: `voice_stt.py` (Groq `whisper-large-v3`, prompt + konteks), `voice_prompt.py` (MicStream thread,
  VAD, wake word fuzzy "halo pi/pai/pii...", jendela 20 s, barge-in -25 dBFS, kata stop, filter gema,
  `speakable()` buang emoji/id), `tts_worker.py` (Edge TTS persisten -> mpg123 streaming), `alarm.speak`
  (fallback espeak-ng). Volume `var/volume.json` (50%).
- **Lain**: `bt_speaker.py`, `watch.py`, `buttons.py` (token sekali pakai), `mic_test.py`, `sd_writes.sh`.

## 4. Sudah terverifikasi live (2026-12-23)

Telegram teks + tombol; LLM split transaksi & riwayat percakapan; Google Calendar list/add/delete;
Sheets push/pull (3 baris uji Rp1.000 berstatus `dihapus` di tab Transaksi); briefing hari ini/besok;
cuaca per jam; laptop agent (status/notif); hp via Telegram; MQTT TLS/ACL/last will; watcher; hash-skip SD;
mic Jieli level OK + wake word; netwatch jalur sehat.

## 5. Catatan terbuka

- 2026-12-24: user konfirmasi semua fitur berfungsi (tombol HP, alarm/snooze, suara, Code.gs baru, agent laptop).
- Kualitas STT kalimat panjang kadang salah dengar; perbaiki lewat prompt/konteks Whisper bila user lapor.
- Alarm salah dengar `#b88f3f` ("Prih") mungkin masih ada: tanyakan user sebelum menghapus.
- Angka tulis SD idle bersih belum didapat (pengukuran selalu tercampur SSH/deploy).
- Netwatch saat WiFi benar-benar putus baru dites dengan fake ip/ping/nmcli.

## 6. Masalah hardware (prioritas)

- **Under-voltage berulang** (`throttled=0x50000`): Pi sempat lepas WiFi dan tidak bisa diakses sampai
  di-restart; hub USB sempat putus (`error -71`). User perlu adaptor 5V 2.5A + kabel pendek.
- Adaptor headset USB lama: mic tidak masuk (~-65 dBFS) -> diganti mic Jieli USB.

## 7. Jebakan yang pernah terjadi

- Mengganti nama fungsi dengan replace massal: `_resync_soon` sempat memanggil dirinya sendiri (thread tak
  terbatas). Selalu grep call site setelah replace.
- Test bocor ke lingkungan Pi (volume.json, vcgencmd, location.json): mock/env tempdir.
- udev hot-plug + `StartLimitBurst` mematikan `edge-voice` (`start-limit-hit`); sekarang `StartLimitIntervalSec=0`.
- Python 3.13 TLS strict: CA MQTT wajib `keyUsage`/AKI (sudah di `setup_mqtt.sh`).
- Apps Script: izin Sheets baru muncul bila fungsi (`setupFinance`) dijalankan manual dari editor;
  trigger simple `onEdit` tidak jalan di script standalone.
- Jangan kirim perintah perangkat yang mengganggu (sleep/lock) saat tes tanpa izin user.
- Test dengan waktu tetap (`NOW`) harus memberi `now_ts` ke `buttons.consume`; kalau tidak, test gagal
  setelah TTL tombol lewat dari tanggal `NOW` (terjadi 2026-12-24 di `test_capture`).

## 8. Langkah berikutnya yang disarankan

1. Tanya user bug atau fitur berikutnya; satu langkah terverifikasi per sesi (lihat `SESSION.md`).
2. Fitur baru: tambah grammar di `command_parser.py` + `help_text()`, dispatch di `command_handler.py`,
   daftar perintah di `llm.SYSTEM`, test di `scripts/test_*.py`, dan `docs/CONTRACTS.md` bila ada skema baru.
3. Konfirmasi adaptor daya diganti; cek `vcgencmd get_throttled` = `0x0` setelah boot bersih.
4. Commit hanya bila user minta; cek `git ls-files` tidak memuat `.env`, `var/`, `.venv*`.
