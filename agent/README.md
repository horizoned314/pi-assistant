# Edge Agent (PC / laptop / Android)

Device agent untuk perintah Telegram/voice seperti `pc kunci`, `laptop sleep`, `pc volume 30`,
`hp notif makan`, `pc buka youtube`, `pc status`, `daftar perangkat`.

Keamanan: koneksi MQTT TLS (CA milik Pi), password unik per perangkat, ACL broker hanya
mengizinkan perangkat `X` membaca `edge/dev/X/cmd` dan menulis `edge/dev/X/{state,result}`.
Agent hanya menjalankan aksi di `actions` config dengan argumen tervalidasi (argv tetap,
tanpa shell); `buka` hanya URL dari `urls` di config lokal. Perintah > 120 detik ditolak.

## Update agent (fitur belajar `open_study`)

Salin ulang `edge_agent.py` + `mqtt_lite.py` ke perangkat, tambahkan `"open_study"` ke `actions`
di `config.json`, lalu restart agent. Butuh clipboard tool: Linux `wl-copy` (Wayland, paket
`wl-clipboard`) atau `xclip` (X11); Windows bawaan (PowerShell `Set-Clipboard`). URL yang boleh
dibuka hanya `https://claude.ai/new` dan `https://gemini.google.com/app` (hardcode di agent).

## 1. Buat kredensial perangkat (di Pi)

```bash
cd ~/edge-assistant-rpi
bash scripts/mqtt_add_device.sh laptop          # nama: a-z 0-9 -, max 24
# opsional host broker selain IP Tailscale Pi:  bash scripts/mqtt_add_device.sh laptop 192.168.1.30
```

Hasil: `var/agents/laptop.json` (berisi password, chmod 600) dan `var/mqtt-ca.crt`.
Nama perangkat = nama di perintah Telegram (`laptop kunci`). Jalankan ulang = rotasi password.

## 2. Linux (PC/laptop)

Butuh: Python 3.9+, `notify-send` (libnotify), `pactl` (PipeWire/PulseAudio), `loginctl`.

```bash
PI=pi@192.168.1.30          # atau IP Tailscale Pi
mkdir -p ~/.config/edge-agent ~/.local/share/edge-agent ~/.config/systemd/user
scp $PI:edge-assistant-rpi/var/agents/laptop.json ~/.config/edge-agent/config.json
scp $PI:edge-assistant-rpi/var/mqtt-ca.crt ~/.config/edge-agent/
scp $PI:edge-assistant-rpi/agent/edge_agent.py $PI:edge-assistant-rpi/scripts/mqtt_lite.py ~/.local/share/edge-agent/
scp $PI:edge-assistant-rpi/agent/edge-agent.service ~/.config/systemd/user/
chmod 600 ~/.config/edge-agent/config.json
systemctl --user daemon-reload
systemctl --user enable --now edge-agent.service
journalctl --user -u edge-agent -f      # harus: "edge-agent: connected as laptop"
```

## 3. Windows (PC/laptop)

Butuh: Python 3.9+ (python.org, centang "Add to PATH").

1. Buat folder `%APPDATA%\edge-agent\` lalu salin ke sana: `config.json` (dari
   `var/agents/<nama>.json`), `mqtt-ca.crt`, `edge_agent.py`, `mqtt_lite.py`.
   Contoh via PowerShell:
   ```powershell
   $d="$env:APPDATA\edge-agent"; mkdir $d -Force
   scp pi@192.168.1.30:edge-assistant-rpi/var/agents/pc.json "$d\config.json"
   scp pi@192.168.1.30:edge-assistant-rpi/var/mqtt-ca.crt "$d\"
   scp pi@192.168.1.30:edge-assistant-rpi/agent/edge_agent.py "$d\"
   scp pi@192.168.1.30:edge-assistant-rpi/scripts/mqtt_lite.py "$d\"
   ```
2. Tes manual: `pythonw "$env:APPDATA\edge-agent\edge_agent.py"` lalu kirim `pc status` ke bot.
3. Autostart saat login (Task Scheduler):
   ```powershell
   $a = New-ScheduledTaskAction -Execute "pythonw.exe" -Argument "`"$env:APPDATA\edge-agent\edge_agent.py`""
   $t = New-ScheduledTaskTrigger -AtLogOn
   Register-ScheduledTask -TaskName "EdgeAgent" -Action $a -Trigger $t -RunLevel Limited
   ```
Catatan Windows: `volume N` belum didukung (pakai `mute`); `sleep` bisa jadi hibernate bila
hibernate aktif.

## 4. Android

Cara mudah (aktif default): HP tidak perlu aplikasi. `hp notif <teks>` dan pengingat
terjadwal `notif hp <waktu> <teks>` dikirim sebagai pesan bot Telegram (`TELEGRAM_DEVICES=hp`).
Cara penuh (status baterai, aksi lain) di bawah ini butuh Tasker + plugin MQTT.

Tidak ada kode di HP; pakai aplikasi MQTT + Tasker (atau "MQTT Dash"/"IoT MQTT Panel" untuk
notifikasi sederhana).

- Broker: `ssl://<IP Tailscale/LAN Pi>:8883`, username/password dari `var/agents/hp.json`,
  CA: impor `var/mqtt-ca.crt` (Settings > Security > Install certificate > CA, atau CA di app).
- Hostname verifikasi: `pi3b-edge` (field `server_name`); bila app memakai IP, IP itu sudah
  ada di sertifikat (LAN + Tailscale saat setup).
- Topik:
  - subscribe `edge/dev/hp/cmd` -> JSON `{"id","action","args","ts"}`
  - publish `edge/dev/hp/state` retained -> `{"online": true, "os": "android", "battery": 80}`
  - last will `edge/dev/hp/state` retained -> `{"online": false}`
  - publish `edge/dev/hp/result` -> `{"id": "<id dari cmd>", "ok": true, "message": "..."}`
- Tasker (contoh `hp notif`): Profile Event "MQTT message" topik `edge/dev/hp/cmd` ->
  Task: JavaScriptlet/Variable Split ambil `action`; bila `notify` -> Notify dengan
  `args.text`; lalu MQTT Publish `edge/dev/hp/result` dengan `id` yang sama.
