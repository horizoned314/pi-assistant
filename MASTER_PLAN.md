# MASTER_PLAN.md — Personal Edge Assistant, Routine & PC Control (Pure Raspberry Pi 3B)

## 1. Objective
Bangun asisten harian, alarm + briefing jadwal, kontrol *routine* kuliah/deep work, serta *command/monitoring bridge* ke PC dan perangkat lokal menggunakan **pure Raspberry Pi 3B (headless, 1 GB RAM)** sebagai satu-satunya *host* pusat (tanpa Mac mini/Debian), dengan **PC RTX 3060** sebagai *execution target* opsional.

Proyek ini dikembangkan menggunakan **OpenCode dengan *context window* terbatas**, sehingga seluruh memori kerja wajib disimpan secara persisten di file repo berukuran kecil dan dikerjakan bertahap (1 *deliverable* terverifikasi per sesi). Side hustle **tidak masuk scope** fase ini.

## 2. Architecture & Trust Boundaries
- **Transport:** LAN kos + Tailscale (tanpa *port forwarding* publik).
- **Raspberry Pi 3B (Single Host):**
  - *Calendar sync* (`.ics` -> `calendar.json` via *atomic write*) & *morning briefing* generator.
  - Alarm bertahap, TTS ringan (speaker 3.5mm, mis. `espeak-ng`), Pomodoro timer, *wake-up escalation* (lokal).
  - *Self-healthcheck* (disk, RAM/swap, *service* `systemd`, Tailscale) + *mirror*/fallback notifikasi ke Telegram dengan *cooldown*.
  - *Lightweight* MQTT broker/client lokal (opsional di Phase 2; *disable* di Phase 1 agar RAM 1 GB tetap lega).
- **PC RTX 3060 (Target Opsional — Phase 2):** Wake-on-LAN (start dari LAN/Tailscale) + *daemon* eksekusi berbasis **allowlist ketat beserta validasi argumen** (bukan *shell* bebas dari LLM).

## 3. Core Features (Prioritized)
1. **Alarm + Google Calendar Briefing:** Tarik *Secret iCal* (`.ics`) via `systemd` timer/`cron` -> `calendar.json` (*atomic write*). Alarm bertahap + TTS di Pi 3B + *mirror*/fallback ke Telegram.
2. **Wake-Up Verification (Phase 3):** Kombinasi sinyal (ack suara/tombol + aktivitas/kehadiran/sensor atau *ping* perangkat) dengan **debounce & cooldown** untuk mencegah *false positive*; eskalasi jika belum ada respons setelah 5–10 menit.
3. **Kuliah & Deep Work:**
   - Pomodoro lokal (25/5 atau 50/10) + *chime* audio + *mute* notifikasi non-darurat.
   - Voice-to-prompt untuk LLM/OpenCode (Phase 3): **wajib tahap transkrip & konfirmasi/draft** sebelum eksekusi perintah.
4. **Device & Power Control:** *Smart plug* / ESP32-MQTT untuk beban 220V (hindari bongkar sakelar permanen kos). PC: WoL untuk nyala; *agent allowlist* untuk `lock`/`sleep`/profil audio/workspace (hindari potong daya AC).
5. **Pi 3B Self-Monitoring & Auto-Recovery:** Cek disk, RAM/swap, *unit* `systemd`/Docker (jika ada), dan Tailscale; kirim *alert* ber-cooldown ke Telegram/TTS sebelum tumbang.

## 4. Phased Execution Plan
- **Phase 0 (Repo & Memory Bootstrap):** Buat `AGENTS.md`, `SESSION.md`, `docs/CONTRACTS.md`, `docs/DECISIONS.md`, `.env.example`, `.gitignore`, dan kerangka direktori (`scripts/`, `systemd/`, `docs/`).
- **Phase 1 (Fondasi di Pi 3B — Active Scope):** `.ics` sync (`calendar.json` *atomic write*) + alarm/TTS + Telegram *mirror*/fallback + *self-healthcheck* disk/RAM/swap/`systemd`/Tailscale ber-cooldown + template `systemd` unit/timer & langkah verifikasi lokal.
- **Phase 2 (PC & Bus — Out of Scope Sekarang):** MQTT broker ringan di Pi 3B (opsional) + PC *allowlist agent* (2–3 aksi dengan validasi argumen ketat) + WoL.
- **Phase 3 (Voice & Hardware — Out of Scope Sekarang):** Mic USB + speaker 3.5mm + *wake-up escalation* (dengan *debounce*) + 1 *smart plug*/MQTT *node* + *draft-only* voice bridge ke OpenCode.

## 5. Memory & Context Hygiene (OpenCode Small Context Window)
Agar agen tetap konsisten tanpa membuang token pada *context window* kecil, memori proyek dipisah menjadi file ringkas di disk:
- **`AGENTS.md` (< 80 baris):** Wajib selalu dibaca pertama. Diawali section `## Mandatory Read Order (DO THIS FIRST)`, aturan *scope*, *Hard Guardrails*, dan `Session Handoff Rule`.
- **`SESSION.md` (<= 35 baris):** Status sesi aktif (`Phase`, `Goal`, `Completed`, `In Progress`, `Key Files`, `Last Verified`, `Next Step`, `Blockers / Notes`) + section `## Read Gate` (`Required before edit`, `Allowed write scope this turn`, `Verification command`).
- **`docs/CONTRACTS.md`:** *Single source of truth* untuk skema JSON `calendar.json` dan payload *alert* (wajib dibaca jika menyentuh skema/payload).
- **`docs/DECISIONS.md`:** *ADR* singkat 1–2 baris per keputusan arsitektur (dibaca hanya jika akan mengubah keputusan lama).
- **`.env.example` & `.gitignore`:** Daftar variabel konfigurasi tanpa nilai rahasia; pastikan `.env`, `__pycache__/`, dan state runtime tidak ter-commit.
- **Disiplin Sesi:**
  - Jangan membaca `MASTER_PLAN.md` secara penuh di tiap sesi kecuali ada *requirement* yang ambigu.
  - Batasi `Allowed write scope` ke 1–2 file per *turn* + 1 perintah verifikasi lokal.
  - Setelah *step* selesai dan `SESSION.md` diperbarui, lakukan `/clear` atau buka sesi baru.

## 6. Non-Negotiable Guardrails & Technical Controls
- **No Raw Shell:** Dilarang menjalankan *raw/unvalidated shell string* dari output LLM ke Pi/PC. Di Phase 2, *allowlist* PC wajib membatasi nama aksi sekaligus argumennya.
- **Secret Isolation:** URL `.ics`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, dan kredensial lain hanya boleh di `.env` / file *secret* terpisah—jangan pernah di-hardcode, di-commit, atau dicetak ke log.
- **1 GB RAM & SD Card Protection:**
  - Prioritaskan Python *stdlib* / dependensi ringan; pisahkan *compute* berat (OCR, *browser automation*, LLM besar) dari Pi 3B.
  - Gunakan *atomic write* (`temp file` di filesystem yang sama + `os.replace`) untuk file state/JSON.
  - Gunakan `tmpfs` untuk state volatil dan batasi `journald` (`SystemMaxUse=`).
  - Cegah penumpukan proses (*overlap*) pada *timer* `.ics`/TTS/*healthcheck* (gunakan *lockfile* / perilaku singleton `systemd`).

## 7. Data Contracts Summary (Detail di `docs/CONTRACTS.md`)
- **`calendar.json`:** `synced_at`, `source_hash`, `events[]` (`uid`, `title`, `start`, `end`, `alarm_lead_minutes`).
- **Health / Fallback Alert Payload:** `host`, `severity` (`warn|crit`), `component` (`disk|ram_swap|systemd|tailscale|tts|ics_sync`), `message`, `cooldown_sec`, `timestamp`.

## 8. OpenCode Execution Prompts (Copy-Paste)

### 8A. Bootstrap Prompt (Sesi 1 — Jalankan Sekali)
> Baca `MASTER_PLAN.md` dan jalankan **Phase 0 (Repo & Memory Bootstrap)** saja. Jangan langsung menulis kode implementasi Phase 1 di sesi ini.
> - Target runtime: pure Raspberry Pi 3B (headless, 1 GB RAM). Tanpa dependensi Mac mini/Debian.
> - Buat file berikut sesuai bagian 5, 6, dan 7 `MASTER_PLAN.md`:
>   1. `AGENTS.md` (< 80 baris) dengan `## Mandatory Read Order (DO THIS FIRST)` di paling atas (wajib baca `SESSION.md`, baca `docs/CONTRACTS.md` jika menyentuh skema/payload, lapor 1–2 baris file yang dibaca + fase + `Allowed write scope` + `Next Step` sebelum edit, dan `Session Handoff Rule`).
>   2. `SESSION.md` (<= 35 baris) lengkap dengan `## Read Gate` (`Required before edit`, `Allowed write scope this turn`, `Verification command`) dan `Next Step` menunjuk ke langkah pertama Phase 1: `scripts/sync_ics.py`.
>   3. `docs/CONTRACTS.md` berisi skema lengkap `calendar.json` dan payload *alert*.
>   4. `docs/DECISIONS.md` berisi catatan keputusan singkat (single host Pi 3B, *atomic write* + `tmpfs`, MQTT ditunda ke Phase 2, *secret* di `.env`).
>   5. `.env.example`, `.gitignore`, serta direktori `scripts/`, `systemd/`, `docs/`.
> - Verifikasi semua file rapi dan `SESSION.md` <= 35 baris, lalu laporkan daftar file yang dibuat.

### 8B. Routine Session Prompt (Sesi 2+ / Setelah `/clear`)
> Follow `AGENTS.md` Mandatory Read Order strictly.
> 1. Read `SESSION.md` (and `docs/CONTRACTS.md` if required by Read Gate).
> 2. Reply first with max 2 lines: files read, active phase, and `Allowed write scope`.
> 3. Execute ONLY `SESSION.md` `Next Step` within `Allowed write scope`. Do not refactor unrelated files or add Phase 2/3 features.
> 4. Run the `Verification command` in Read Gate, report pass/fail + touched files, then update `SESSION.md` (keep <= 35 lines) with the next single step.
