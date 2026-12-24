# SESSION

Phase: maintenance (Phase 0-3 selesai, live di Pi, dikonfirmasi user 2026-12-24)
Goal: Personal Edge Assistant, Routine & PC Control di Raspberry Pi 3B headless.

Completed:
- Phase 1-3 semua fitur live: Google Calendar (bridge Apps Script) + ICS fallback, alarm + wake escalation + snooze + briefing, Telegram teks/voice/tombol inline, mic lokal (wake word, barge-in), LLM Groq penerjemah + konfirmasi, pomodoro, MQTT TLS + agent laptop + hp via Telegram, catatan/keuangan SQLite + Sheets 2 arah, study bridge, watcher, netwatch, healthcheck daya, Bluetooth speaker.
- Stack 2026-12-24: AdGuard + ufw + Piper TTS offline + tools (`docs/STACK.md`).
- 2026-12-24: fix routing `pi status`/`cek status pi`/`pi health` -> `pi_health` (`PI_HEALTH_RE` sebelum parser perangkat; dulu jadi perangkat MQTT "pi"); `status pi` di `llm.SYSTEM`; healthcheck tiap cek terisolasi (`<komponen>_error` + alert warn).
- 2026-12-24: saham (`stocks.py`: RSS CNBC/Kontan/Liputan6/IDX Channel hari ini, Groq JSON tervalidasi, cache SQLite, `watchlist`, `saham [TICKER] [audio|update]`, `edge-stocks.timer` 08:15/16:30); brief composer (`brief [audio]` + saham + status Pi RAM/daya, seharian); watchlist awal BBCA, INCO.
- 2026-12-24: saham skip libur BEI; `mode bacakan on|off` + tombol 🔊; Spotify Connect "Pi Assistant" (`scripts/setup_spotify.sh`).

In Progress:
- Tidak ada. Tunggu bug / fitur berikutnya dari user.

Key Files:
- `scripts/command_parser.py` (grammar + `help_text`), `scripts/command_handler.py` (dispatch, tombol, konfirmasi).
- `scripts/alarm.py`, `scripts/calendar_store.py`, `scripts/voice_prompt.py`, `scripts/telegram_bot.py`.
- `docs/CONTRACTS.md` (skema), `HANDOFF.md` (akses, deploy, jebakan).

Last Verified: 2026-12-24 - 126 unittest OK lokal & Pi; live `pi status`, `saham`, `brief audio`, `mode bacakan`, skip libur bursa OK; RAM avail 676 MB (`for t in scripts/test_*.py; do python3 $t; done`).

Next Step: cek pesan saham 16:30 di Telegram; lanjut bug/fitur dari user (tanpa batas 1 langkah/sesi).

Blockers / Notes:
- Daya: `throttled=0x50000` = under-voltage sejak boot; adaptor 5V 2.5A + kabel pendek wajib. Cek `vcgencmd get_throttled` = `0x0`.
- SD: hash-skip + `TS_NO_LOGS_NO_SUPPORT=true`; journald volatile; sisa tulis = jbd2/wtmp/ssh.
- Mic: pakai mic Jieli USB (`plughw:1,0`); adaptor headset USB lama rusak (~-65 dBFS).
- Test yang pakai waktu tetap (`NOW`) harus kirim `now_ts` ke `buttons.consume`/`make`.
- Passphrase SSH belum diganti. Commit hanya bila user minta.

## Read Gate
- Required before edit: `SESSION.md`; `docs/CONTRACTS.md` bila menyentuh skema/payload/IPC.
- Allowed write scope this turn: file yang terkait bug/fitur yang diminta user (maks 1-2 file + test-nya).
- Verification command: `for t in scripts/test_*.py; do python3 $t; done`
