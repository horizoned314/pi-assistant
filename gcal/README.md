# Google Calendar bridge (gratis, tanpa kartu, tanpa OAuth di Pi)

Pi berbicara ke Google Calendar lewat Google Apps Script yang berjalan di akun Google-mu.
Hasil: jadwal dari Google Calendar (termasuk event berulang, lokasi, nama kalender,
pengingat popup) tampil rapi di bot, dan `tambah jadwal` / `tambah deadline` / `hapus`
dari Telegram/mic langsung masuk ke Google Calendar.

Keamanan: web app hanya menjawab request yang membawa `SECRET` (48 hex, hanya di
Script Properties dan `.env` Pi). Event berulang tidak bisa dihapus dari bot.

## Langkah (sekali, ~5 menit)

1. Buka https://script.google.com -> **New project**. Beri nama `Edge Assistant`.
2. Hapus isi `Code.gs`, tempel seluruh isi `gcal/Code.gs` dari repo ini, **Save**.
3. **Project Settings** (ikon gerigi) -> Time zone: `(GMT+07:00) Jakarta`.
4. Di terminal laptop jalankan (biarkan terbuka, nanti minta URL):
   ```bash
   ssh -t pi@192.168.1.30 'bash ~/edge-assistant-rpi/scripts/setup_gcal.sh'
   ```
   Script menampilkan `SECRET`. Di **Project Settings > Script Properties > Add script
   property**: Property `SECRET`, Value = teks tadi -> **Save**.
   (Opsional: property `CALENDARS` = nama kalender dipisah koma, mis. `Kuliah,Pribadi`;
   kosong = semua kalender yang terlihat.)
5. **Deploy > New deployment** -> type **Web app**:
   - Execute as: **Me**
   - Who has access: **Anyone**
   -> **Deploy** -> **Authorize access** -> pilih akun -> *Advanced* -> *Go to Edge Assistant
   (unsafe)* -> **Allow** (ini script milikmu sendiri).
6. Salin **Web app URL** (`https://script.google.com/macros/s/.../exec`), tempel ke terminal
   langkah 4. Harus muncul `OK: Google Calendar tersambung`.

Tes di Telegram: `daftar jadwal`, `tambah jadwal tes besok jam 9`, cek di Google Calendar,
lalu `hapus jadwal tes`.

## Keuangan (Google Sheets)

Bridge yang sama menulis tab `Transaksi` + `Ringkasan` di spreadsheet "Edge Finance" (dibuat
otomatis; atau isi Script Property `SHEET_ID` dengan ID spreadsheet milikmu, tab baru akan
ditambahkan tanpa mengubah tab lain). Setelah update ke versi yang memuat fitur ini, Google
meminta izin tambahan sekali (Sheets + trigger) saat deploy. Edit manual di tab `Transaksi`
(nominal/kategori/keterangan/status `dihapus`) ditarik ke Pi tiap 15 menit; baris baru yang
diketik manual (isi tipe + nominal) otomatis diberi id.

Aktivasi Sheets (sekali): tempel `Code.gs` terbaru, **Save**, pilih fungsi `setupFinance` di
toolbar lalu **Run** -> izinkan akses (Sheets + trigger). Log menampilkan URL spreadsheet. Lalu
**Deploy > Manage deployments > Edit > New version**.

## Update script

Setelah mengubah `Code.gs`: **Deploy > Manage deployments > Edit (pensil) > Version: New
version > Deploy**. URL tetap sama.
