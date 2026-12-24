## Mandatory Read Order (DO THIS FIRST)
- Baca `SESSION.md` sebelum menulis/mengedit kode.
- Baca `docs/CONTRACTS.md` jika menyentuh skema JSON, payload alert, atau kontrak file/IPC.
- Baca `docs/DECISIONS.md` hanya jika akan mengubah keputusan arsitektur.
- Jangan baca `MASTER_PLAN.md` secara penuh kecuali ada requirement yang ambigu.
- Wajib laporkan di awal respons (maks 2 baris): file yang baru dibaca, fase aktif, `Allowed write scope`, dan `Next Step`. Lalu kerjakan HANYA langkah tersebut.

## Runtime & Scope
- Target tunggal: Raspberry Pi 3B headless (1 GB RAM, SD card). Tanpa Mac mini atau server eksternal.
- Jaringan: LAN lokal + Tailscale. Dilarang public port forwarding.
- Phase 0-3 selesai dan live di Pi (dikonfirmasi user 2026-12-24): sync Google Calendar/iCal, alarm + wake escalation + briefing, Telegram teks/voice/tombol, mic lokal + STT Groq, LLM penerjemah, pomodoro, MQTT + agent perangkat, catatan/keuangan (SQLite + Sheets), study bridge, watcher, netwatch, healthcheck, stack tambahan (`docs/STACK.md`).
- Mode sekarang: **maintenance**. Kerjaan = debugging dari tes live user + fitur baru yang diminta user. Fitur baru wajib ikut guardrail di bawah dan, bila mengubah skema/payload, update `docs/CONTRACTS.md`.
- Out of scope: Wake-on-LAN, smart plug/ESP32 (belum ada alat; topik `edge/sensor/` disiapkan), voice-to-prompt ke LLM/OpenCode, side hustle.

## Hard Guardrails
- Dilarang mengeksekusi raw/unvalidated shell string dari output LLM ke Pi/PC.
- Secrets (URL `.ics`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `GROQ_API_KEY`, `MQTT_PASSWORD`, password perangkat) hanya di `.env`/file secret. Jangan hardcode, commit, atau print ke log.
- Hemat RAM & SD card: Python stdlib/dependensi ringan, `tmpfs` untuk state volatil, atomic write, batasi journald (`SystemMaxUse=`), cegah overlap proses (lockfile/singleton systemd).

## Session Handoff Rule
- `SESSION.md` maksimal 35 baris; update hanya `Completed`, `In Progress`, `Last Verified`, `Next Step`, `Read Gate`.
- Mode maintenance (sejak 2026-12-24): kerjakan permintaan user sampai tuntas dalam satu sesi (boleh banyak file), SSH/deploy ke Pi tanpa tanya dulu; tetap jalankan semua test + verifikasi live, lalu perbarui `SESSION.md`.
