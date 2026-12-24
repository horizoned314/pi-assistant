# Contracts

## 1. `calendar.json`

Lokasi default runtime: `var/calendar.json` (di bawah root repo; boleh dipindah ke `tmpfs`).

```json
{
  "synced_at": "2026-12-23T08:00:00+07:00",
  "source_hash": "sha256-hex-of-raw-ics",
  "events": [
    {
      "uid": "event-uid@example.com",
      "title": "Standup",
      "start": "2026-12-23T09:00:00+07:00",
      "end": "2026-12-23T09:30:00+07:00",
      "alarm_lead_minutes": 15
    }
  ]
}
```

### Field rules
- `synced_at` (string): waktu isi terakhir berubah (ISO 8601). File hanya ditulis bila isi (tanpa `synced_at`) berbeda (SHA-256); waktu sync sukses terakhir ada di `/run/edge-assistant/sync_status.json` (`last_attempt`, `last_ok`, `ok`).
- `source_hash` (string): SHA-256 hex dari body `.ics` mentah yang di-fetch.
- `events` (array): hanya event yang valid (punya `uid`, `start`, `end`, `title`).
  - `uid` (string): `UID` iCal, fallback hash deterministik jika kosong.
  - `title` (string): `SUMMARY`, fallback `"(no title)"`.
  - `start`, `end` (string): ISO 8601 dengan offset timezone. `end` = `DTEND` atau `DURATION`/default 1 jam jika tidak ada.
  - `alarm_lead_minutes` (integer >= 0): default dari config (mis. 15); boleh dioverride `VALARM` trigger relatif.
  - `kind` (string, opsional): `event` | `deadline` | `alarm`; hanya event lokal yang mengisi, default `event`.
- Event lokal (ditambah via Telegram/voice) memakai `uid` = `local-<id 6 hex>`; jadwal ICS remote tidak diubah.
- Sumber Google Calendar (bridge `gcal/Code.gs`): `uid` = `gcal-<6 hex sha1(gcal_id|start)>`, field tambahan `gcal_id`, `all_day`, `location`, `calendar`, `recurring`; `alarm_lead_minutes` = popup reminder terkecil (default `ALARM_LEAD_MINUTES`). Event `all_day` tidak membunyikan alarm. Tambah/hapus jadwal & deadline lewat bridge; event `recurring` tidak bisa dihapus dari bot.
- Alarm berulang: `uid` = `local-<id>-<YYYYMMDD>`, `kind=alarm`, `alarm_lead_minutes=0`, durasi 30 menit; dijabarkan hari ini s.d. +14 hari setiap rebuild.
- Urutan `events` stabil: `start` ascending, lalu `uid` ascending.
- Event yang sudah lewat (end < `synced_at`) boleh disimpan atau dibuang; kontrak tidak mewajibkan. Konsumen jangan asumsi sudah difilter.

### Local overlay
- `var/local_events.json`: `{"version": 1, "events": [...]}`. Sumber jadwal yang bisa ditambah/hapus:
  - sekali: `{"id", "title", "start", "end", "alarm_lead_minutes", "kind", "created_at"}`
  - aturan alarm: `{"id", "title", "kind": "alarm", "time": "HH:MM", "repeat": "weekdays", "created_at"}` (Senin-Jumat).
- `var/ics_events.json`: snapshot event remote (`synced_at`, `source_hash`, `events`) agar perubahan lokal langsung me-rebuild `calendar.json` tanpa fetch ulang.
- `calendar.json` = gabungan `ics_events.json` + `local_events.json`; semua penulisan memakai atomic write dan lock `var/.calendar.lock`.
- Hapus hanya berlaku untuk event lokal. Event dari ICS remote tetap read-only.
- Bila sync ICS gagal: `ics_events.json` tidak disentuh; `calendar.json` di-rebuild dari snapshot lama (data ICS sama) agar alarm berulang tetap bergulir.

### Atomic write
- Tulis ke temp file di **direktori yang sama**: `write -> flush -> os.fsync -> os.replace(tmp, target)`.
- Temp file dihapus saat gagal. Tidak boleh meninggalkan file setengah jadi.
- Jika fetch/parse gagal: file lama TIDAK disentuh; exit code non-zero; error ke stderr tanpa memuat URL `.ics`/token.

## 2. Alert payload (healthcheck & alarm fallback)

Dipakai oleh `scripts/healthcheck.py` (disk/ram_swap/systemd/tailscale), alarm TTS fallback (`tts`), dan sync iCal (`ics_sync`). Dikirim oleh `scripts/notify.py`.

```json
{
  "host": "pi3b-edge",
  "severity": "warn",
  "component": "disk",
  "message": "root usage 87% (threshold 85%)",
  "cooldown_sec": 900,
  "timestamp": "2026-12-23T08:05:00+07:00"
}
```

### Field rules
- `host` (string): hostname Pi (mis. `socket.gethostname()`).
- `severity` (string enum): `warn` | `crit`.
- `component` (string enum): `disk` | `ram_swap` | `systemd` | `tailscale` | `tts` | `ics_sync` | `uptime` | `ssl` | `page` | `power`.
- `message` (string): ringkas, tanpa secret/token/URL `.ics`.
- `cooldown_sec` (integer >= 0): 0 untuk `crit`; state dedup di `tmpfs` (`/run/edge-assistant/`).
- `timestamp` (string): ISO 8601 dengan offset timezone.
- Cooldown kunci per `(host, component, severity)`; alert dalam jendela cooldown tidak dikirim ulang.
- Fallback Telegram: payload sama, bentuk pesan text deterministik (`[severity] component: message`).

## 3. Command prompt (Telegram / voice)
- Input teks Telegram atau hasil STT (Groq Whisper, `language=id`) dari voice note/mic dipetakan ke intent tervalidasi:
  `{"action": "add", "kind": "event|deadline", "title", "start", "end", "lead"}`,
  `{"action": "delete", "local_id"|"query"}`, `{"action": "list", "scope"}`, `{"action": "help"}`.
- Tanggal/jam diterima dalam pola Indonesia: `besok`, `hari ini`, `lusa`, nama hari, `DD-MM-YYYY`, `25 desember`, `jam 9`, `pukul 14:30`, `jam 7 pagi/malam`.
- `selama N menit/jam` = durasi; `ingatkan N menit sebelum` = `alarm_lead_minutes`; default dari `ALARM_LEAD_MINUTES` (15).
- Default jam: event `09:00`, deadline `23:59`; deadline dikirim dengan `kind=deadline` dan alarm due tepat waktu.
- Tidak ada eksekusi shell dari teks prompt; teks hanya dipakai sebagai judul tervalidasi/terbatas 120 karakter.
- `notif <perangkat> <waktu> <teks>`: event lokal dengan `notify_device`, lead 0; saat `due` alarm mengirim MQTT `notify` ke perangkat.
- LLM fallback (Groq `openai/gpt-oss-120b`, JSON mode) hanya bila parser gagal: output `{"commands": [<=3 string grammar>], "reply"}`; tiap string di-parse ulang oleh parser. `delete`, `device lock|sleep`, `bluetooth pair` -> `/run/edge-assistant/llm_pending.json` (TTL 180 s), jalan setelah `ya`; `batal` membatalkan; `ya`/`batal` tanpa pending tidak pernah ke LLM.

- `var/location.json`: `{"lat", "lon", "name", "updated"}` dari Location Telegram atau `lokasi <kota>` (geocoding Open-Meteo); prioritas di atas `WEATHER_LAT/LON`.
- `var/read_aloud.json`: `{"on": bool}` dari `mode bacakan on|off`; tidak ada/rusak = mati.

- `var/volume.json`: `{"level": 0-100}` (skala `amixer -M`); diterapkan sebelum tiap TTS; stage `escalate` selalu 100.

## 4. State volatil (`/run/edge-assistant/`, tmpfs)
- `alarms.json`: `{"fired": {key: ts}, "wake": {key: {"fired", "level", "last", "title"}}, "briefed": "YYYY-MM-DD", "brief_spoken": "YYYY-MM-DD"}`.
- `wake_ack.json`: `{"ts"}` ditulis saat user bilang `bangun`; alarm dengan `fired <= ts` berhenti.
- Eskalasi: level 1 saat bunyi; level 2 (lebih keras + Telegram) setelah `WAKE_STEP_MIN` (5); level 3 (`escalate`, 3x keras + Telegram tiap ~2 mnt) setelah 2x; stop otomatis `WAKE_MAX_MIN` (30).
- Briefing: dikirim Telegram saat alarm pertama hari itu, dibacakan TTS setelah `bangun`.
- `pomodoro.json`: `{"phase": "focus|short|long", "ends_at", "count", "focus", "short", "long"}`; long break tiap 4 fokus; alert healthcheck `warn` ditunda saat `focus`.

## 4b. Tombol inline Telegram
- `callback_data` = `b:<8 hex>`; aksi + argumen disimpan di `/run/edge-assistant/buttons.json` `{token: {action, args, group, exp, label}}` (maks 200).
- Menekan satu tombol mengonsumsi seluruh grup (sekali pakai, anti-replay); TTL: konfirmasi 180 s, alarm 30 mnt, pomodoro 4 jam, catatan/transaksi 24 jam, belajar 1 jam.
- Bot hanya memproses callback dengan `message.chat.id` dan `from.id` = `TELEGRAM_CHAT_ID`; selalu `answerCallbackQuery` lalu `editMessageReplyMarkup` (keyboard dikosongkan).
- Aksi: `confirm{commands}`, `cancel`, `wake_ack`, `snooze{minutes}`, `pomo_stop`, `pomo_extend{minutes}`, `note_done{id}`, `note_delete{id}`, `tx_delete{id}`, `study_open{device,target,text}`, `study_here{text}`. Teks `ya`/`batal`/`snooze N` tetap jadi fallback.
- Snooze: `wake_snooze.json` `{"ts", "until"}`; alarm diam (TTS + Telegram) sampai `until`, lalu berbunyi ulang dari level 1.

## 4c. SQLite `var/edge.db` (journal `DELETE`, `synchronous=NORMAL`, commit hanya saat mutasi)
- `notes(id 6hex, kind note|todo, text<=500, done, created, done_at)`.
- `transactions(id 6hex, ts, type masuk|keluar, category, amount int>0 <=1e9, note<=120, status aktif|dihapus, updated, synced 0|1)`; `synced=0` = antrean retry Sheets.
- Google Sheets (bridge `sheet_upsert` / `sheet_pull`): tab `Transaksi` kolom `id, tanggal, waktu, tipe, kategori, nominal, keterangan, status, diubah`; tab `Ringkasan` rumus bulanan/saldo/kategori. Push setelah tiap mutasi + tiap `edge-sync`; pull saat `edge-sync`, `diubah` terbaru menang; baris manual tanpa id diberi id oleh bridge.

## 4c2. Saham (`scripts/stocks.py`, `edge-stocks.timer` hari kerja 08:15 & 16:30 WIB)
- SQLite `watchlist(ticker 4 huruf PK, added)` maks 30; `stock_briefs(day YYYY-MM-DD, scope all|TICKER, created, data JSON)` retensi 14 hari; cache dipakai bila umur < `STOCK_CACHE_MIN` (180 mnt) atau sumber offline.
- Ingestion: RSS (default CNBC Indonesia Market, Kontan Investasi, Liputan6 Saham, IDX Channel), hanya item `pubDate` = hari ini WIB, link https di domain feed yang sama, dedup SHA-256 URL (tanpa query) dan judul ternormalisasi; isi artikel `<p>` hanya untuk <= `STOCK_MAX_ARTICLES` item relevan (maks 600 KB/halaman).
- `data`: `{"day", "scope", "created", "llm", "errors": [domain], "market", "watch_missing": [ticker], "articles": [{"id", "title", "domain", "link", "published", "tickers"}], "stocks": [{"ticker", "in_watchlist", "headlines_count", "sentiment" positif|netral|negatif|campuran|null, "analyst_view", "upside_thesis", "risks", "levels_from_news": {"entry", "tp", "cl"}, "source_domains", "confidence" rendah|sedang|tinggi}]}`.
- Anti-halusinasi: `in_watchlist`, `headlines_count`, `source_domains` dihitung kode; ticker harus muncul di sumber; level dibuang (`null`, tampil "tidak disebut di berita hari ini") bila ada angka yang tidak tertulis di teks sumber ticker itu. Tanpa Groq: hanya judul + hitungan. Setiap output memuat disclaimer DYOR.
- Perintah: `saham [TICKER] [audio|update]`, `watchlist [add|del] TICKER...`; `brief [besok] [audio]` menambah 1 baris highlight saham (alarm pagi: cache saja, tanpa jaringan). Timer tidak mengirim saat fokus pomodoro (DND).

## 4d. Watcher (`edge-watch.timer`, 10 mnt)
- Config `var/watch.json` `{"version": 1, "targets": [{"id", "url" http|https tanpa userinfo <=300, "diff", "added"}]}` (maks 20, ditulis hanya saat berubah).
- State tmpfs `watch_state.json` `{id: {up, code, ms, hash, cert_band, cert_alert, checked}}`.
- Alert saat transisi: DOWN `crit`, pulih `warn`, lambat > 5 s `warn` (cooldown 1 jam), TLS `warn` < 14 hari / `crit` < 7 hari / tidak valid (ulang tiap 24 jam), konten berubah `warn` (hanya bila `diff`). Pesan memuat host+path saja (tanpa query). `warn` ditunda saat fokus pomodoro.

## 5. MQTT (Mosquitto di Pi)
- Listener: `127.0.0.1:1883` (service Pi, user `edge`), `0.0.0.0:8883` TLS (perangkat). Tanpa anonymous; `persistence false`.
- Topik per perangkat `<name>` (`^[a-z0-9][a-z0-9-]{0,23}$`, = username MQTT):
  - `edge/dev/<name>/cmd` (Pi -> device): `{"id": "8 hex", "action": "notify|lock|sleep|mute|volume|open|status|open_study", "args": {...}, "ts": epoch}`; args: `notify {"text" <=200}`, `volume {"level" 0-100}`, `open {"name" [a-z0-9_-]{1,32}}`, `open_study {"target" claude|gemini, "text" <=8000}` (URL hardcode di agent: `https://claude.ai/new`, `https://gemini.google.com/app`; teks ke clipboard via stdin/env).
  - `edge/dev/<name>/state` (retained, + last will `{"online": false}`): `{"online": true, "os", "battery", "ts", "actions"}`.
  - `edge/dev/<name>/result`: `{"id", "ok", "message"}`.
  - `edge/sensor/<name>/#`: cadangan ESP32/sensor (write-only untuk device).
- Perangkat di `TELEGRAM_DEVICES` (default `hp`) tidak lewat MQTT: hanya `notify`, dikirim sebagai pesan bot Telegram `🔔 <teks>`.
- Agent menolak `ts` yang selisih > 120 detik dan aksi di luar `actions` config.

## 6. Secret & config
- Semua secret dari `.env` (atau environment systemd `EnvironmentFile=`).
- Variabel wajib: `ICS_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.
- Secret opsional: `GROQ_API_KEY` (STT voice; tanpa key voice dibalas "belum siap", teks tetap jalan).
- Optional: `ALARM_LEAD_MINUTES` (default 15), `TZ`, `HEALTH_COOLDOWN_SEC` (default 900), `WEATHER_LAT/LON`, `WAKE_STEP_MIN/WAKE_MAX_MIN`, `VOICE_WAKE_WORDS`, `VOICE_MAX_STT_PER_HOUR`.
- `MQTT_PASSWORD` (secret) ditulis oleh `scripts/setup_mqtt.sh`; password perangkat hanya di `var/agents/<name>.json` (600) dan config perangkat.
- Tidak ada nilai secret di source code atau log.
