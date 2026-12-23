# SESSION

Phase: 3 live (tombol inline, catatan/keuangan, study bridge, watcher, SD hash-skip); mic menunggu hardware
Goal: Personal Edge Assistant, Routine & PC Control di Raspberry Pi 3B headless.

Completed:
- Phase 1-2: Google Calendar (bridge Apps Script), alarm + wake escalation + briefing (cuaca per jam, lokasi via Telegram), pomodoro, TTS cloud Edge (volume 50%), LLM Groq (penerjemah + konfirmasi), MQTT TLS + agent, Bluetooth speaker.
- Phase 3 kode: `buttons.py` (token sekali pakai tmpfs), callback di `telegram_bot.py`, snooze alarm, pomodoro `+10m`; `edge_db.py`/`notes.py`/`finance.py` (SQLite + Sheets 2 arah, retry `synced=0`), `study.py` + agent `open_study` (URL hardcode + clipboard), `watch.py` + `edge-watch.timer`, `write_json_if_changed`, `sd_writes.sh`, healthcheck `power` (vcgencmd).
- Tests: 90 OK lokal & Pi (`test_buttons`, `test_capture`, `test_study`, `test_watch` baru; `voice_prompt` wake-word tanda baca + sapaan `"Halo, saya siap membantu."`).
- Deploy Pi 2026-12-23: `edge-voice.service` aktif (`plughw:1,0`), `mosquitto` & semua timer aktif; hash-skip OK (mtime `17:25:28` tetap); `sd_writes.sh 1` = `92 KB/min (~129 MB/day)`.

- Netwatch (`edge-netwatch.timer`, WiFi powersave off) + alert Tailscale `warn`; voice barge-in/stop/riwayat + `cuaca [besok]`; briefing besok; laptop agent (systemd user) + hp via Telegram; 2026-12-24: AdGuard+ufw+Piper+tools (`docs/STACK.md`); 107 test OK.
In Progress:
- User: deploy versi baru `gcal/Code.gs` (Deploy > Manage > New version) agar Sheets aktif; copy ulang agent ke laptop.

Key Files:
- `scripts/command_handler.py` (dispatch, tombol, konfirmasi), `scripts/buttons.py`.
- `scripts/finance.py`, `scripts/notes.py`, `scripts/edge_db.py`, `gcal/Code.gs`.
- `scripts/watch.py`, `scripts/study.py`, `agent/edge_agent.py`.
- `docs/VERIFY.md` §14-18.

Last Verified: 2026-12-23 - 90 unittest OK lokal & Pi; `sd_writes.sh 1` = 92 KB; `sheet_pull` masih `bad op` (Code.gs belum deploy).

Next Step: user deploy `gcal/Code.gs` baru, update agent laptop (`open_study`), tes suara mic `"halo pi"` & tombol HP.

Blockers / Notes:
- SD: hash-skip + `TS_NO_LOGS_NO_SUPPORT=true` (tailscaled); sisa tulis = jbd2/wtmp/ssh; zram swap (RAM).
- `throttled=0x50000`: under-voltage sejak boot -> crash/reboot; adaptor 5V 2.5A wajib.
- Mic: adaptor headset USB lama = sinyal ~-65 dBFS (hardware, mic tidak masuk); mic Jieli USB OK (-26 dBFS). Wake word `halo pi/pai`; udev+StartLimit fix (dulu `start-limit-hit`).
- Pairing Bluetooth & voice note HP belum dites; passphrase SSH belum diganti; repo belum `git init`.

## Read Gate
- Required before edit: `SESSION.md`, `docs/CONTRACTS.md`.
- Allowed write scope this turn: perbaikan bug dari tes live user.
- Verification command: `for t in scripts/test_*.py; do python3 $t; done`
