## Mandatory Read Order (DO THIS FIRST)
- Baca `SESSION.md` sebelum menulis/mengedit kode.
- Baca `docs/CONTRACTS.md` jika menyentuh skema JSON, payload alert, atau kontrak file/IPC.
- Baca `docs/DECISIONS.md` hanya jika akan mengubah keputusan arsitektur.
- Jangan baca `MASTER_PLAN.md` secara penuh kecuali ada requirement yang ambigu.
- Wajib laporkan di awal respons (maks 2 baris): file yang baru dibaca, fase aktif, `Allowed write scope`, dan `Next Step`. Lalu kerjakan HANYA langkah tersebut.

## Runtime & Scope
- Target tunggal: Raspberry Pi 3B headless (1 GB RAM, SD card). Tanpa Mac mini atau server eksternal.
- Jaringan: LAN lokal + Tailscale. Dilarang public port forwarding.
- Phase 0 selesai (repo & memori bootstrap).
- Phase 1 aktif: sync iCal -> `calendar.json` (atomic write), alarm bertahap + TTS + fallback Telegram, self-healthcheck (disk/RAM/swap/systemd/Tailscale) + alert cooldown, template systemd unit/timer.
- Phase 1.5 aktif (disetujui user 2026-12-23): prompt jadwal via Telegram teks/voice note + mic USB lokal (STT Groq Whisper cloud) -> intent `add/delete/list/help` deterministik (lihat `docs/CONTRACTS.md` §3).
- Phase 2 aktif (disetujui user 2026-12-23): alarm hari kerja + wake-up escalation, briefing pagi, pomodoro, MQTT broker + agent perangkat (Linux/Windows/Android) allowlist, persiapan mic.
- Phase 3 aktif (2026-12-23): tombol inline, catatan/keuangan (SQLite + Sheets), study bridge, watcher uptime/SSL/diff, optimasi tulis SD.
- Out of scope: Wake-on-LAN, smart plug/ESP32 (belum ada alat; topik `edge/sensor/` disiapkan), voice-to-prompt ke LLM/OpenCode, side hustle.

## Hard Guardrails
- Dilarang mengeksekusi raw/unvalidated shell string dari output LLM ke Pi/PC.
- Secrets (URL `.ics`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `GROQ_API_KEY`, `MQTT_PASSWORD`, password perangkat) hanya di `.env`/file secret. Jangan hardcode, commit, atau print ke log.
- Hemat RAM & SD card: Python stdlib/dependensi ringan, `tmpfs` untuk state volatil, atomic write, batasi journald (`SystemMaxUse=`), cegah overlap proses (lockfile/singleton systemd).

## Session Handoff Rule
- `SESSION.md` maksimal 35 baris; update hanya `Completed`, `In Progress`, `Last Verified`, `Next Step`, `Read Gate`.
- Satu sesi = satu langkah terverifikasi; `Allowed write scope` maks 1–2 file + 1 perintah verifikasi.
- Setelah step selesai dan `SESSION.md` diperbarui, mulai sesi baru atau `/clear`.
