# Stack tambahan di pi3b-edge (2026-12-24)

Semua on-demand kecuali AdGuard Home (satu-satunya daemon baru, ~35-65 MB RSS). RAM tersedia
setelah semua: ~625 MB.

| Komponen | Status | Perubahan | Rollback |
|---|---|---|---|
| tmux, screen, jq, sqlite3 | terpasang | `~/.tmux.conf` minimal (`tmux new -A -s main`) | `sudo apt purge tmux screen jq sqlite3; rm ~/.tmux.conf` |
| glances | CLI on-demand | paket Debian menyalakan `glances.service` (web) -> `disable --now` | `sudo apt purge glances` |
| lm-sensors, vcgencmd | jalan sbg `pi` (grup `video`) | healthcheck sudah cek `get_throttled` (komponen `power`) | `sudo apt purge lm-sensors` |
| tcpdump, tshark | on-demand, bukan service; tshark tanpa setuid (capture pakai `sudo`) | - | `sudo apt purge tcpdump tshark` |
| mosquitto + clients | sudah ada: anon off, password, 1883 hanya 127.0.0.1, 8883 TLS dibatasi ufw | tambah `mosquitto-clients` | `sudo apt purge mosquitto-clients` |
| zram | **pakai `rpi-swap` bawaan** (zram0 904M zstd + writeback harian idle ke `/var/swap`) | tidak pasang `zram-tools` (akan dobel zram) | - |
| journald | `Storage=volatile` bawaan Pi OS (log di RAM, `RuntimeMaxUse` default 10% /run) | `SystemMaxUse=50M` tetap (berlaku bila persistent) | - |
| log2ram | **tidak dipasang**: journal sudah di RAM, /var/log hampir tak ditulis (wtmp/apt) | - | - |
| Piper TTS | `.venv-tts/bin/piper` + `tts/id_ID-news_tts-medium.onnx` (61 MB, md5 OK) | rantai TTS `edge -> piper -> espeak` (`TTS_BACKEND`), CLI per panggilan (~8-9 s warm), timeout 30 s | `.venv-tts/bin/pip uninstall -y piper-tts onnxruntime; rm -rf tts/` (rantai otomatis kembali edge->espeak) |
| AdGuard Home | `/opt/AdGuardHome`, `AdGuardHome.service`, DNS :53, UI :3000 | query log RAM-only (`file_enabled: false`), retensi 24 h, stats 24 h, filter default; password `.env` `ADGUARD_PASSWORD` | `sudo /opt/AdGuardHome/AdGuardHome -s uninstall && sudo rm -rf /opt/AdGuardHome` |
| ufw | aktif, default deny in / allow out | allow dari `192.168.1.0/24` + `in on tailscale0`: 22, 8883, 53 tcp/udp, 3000; LAN 5353/udp (mDNS); 41641/udp (Tailscale) | `sudo ufw disable` (atau `sudo ufw reset`) |

## Verifikasi

```bash
free -h; sudo zramctl                       # available ~600 MB, zram0 [SWAP]
sudo ufw status verbose
vcgencmd get_throttled; vcgencmd measure_temp
set -a; . ./.env; set +a
mosquitto_sub -h 127.0.0.1 -u "$MQTT_USER" -P "$MQTT_PASSWORD" -t edge/test/# -C 1 &
mosquitto_pub -h 127.0.0.1 -u "$MQTT_USER" -P "$MQTT_PASSWORD" -t edge/test/ping -m pong
unset MQTT_PASSWORD
systemctl is-active AdGuardHome
dig @192.168.1.30 example.com; dig @192.168.1.30 doubleclick.net   # yang kedua -> 0.0.0.0
echo "Tes Piper." | .venv-tts/bin/piper -m tts/id_ID-news_tts-medium.onnx -f /tmp/p.wav && aplay /tmp/p.wav
sudo tcpdump -i wlan0 -c 20 port 53          # on-demand, Ctrl+C
glances                                      # CLI, q untuk keluar
```

## AdGuard: sebelum mengubah DNS klien

1. Login UI `http://192.168.1.30:3000` (user `admin`, password: `grep ADGUARD_PASSWORD ~/edge-assistant-rpi/.env` di Pi).
2. Dari satu perangkat dulu: `dig @192.168.1.30 example.com` harus menjawab, `doubleclick.net` -> `0.0.0.0`.
3. Baru set DNS perangkat itu ke `192.168.1.30` (atau Tailscale admin -> DNS -> nameserver `100.126.77.3`).
   Jangan set DNS router kos dulu: jika Pi mati/WiFi putus, semua klien kehilangan DNS.
4. DNS milik Pi sendiri tetap Tailscale MagicDNS (`/etc/resolv.conf` dikelola tailscaled), tidak diubah.
