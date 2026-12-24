#!/usr/bin/env python3
"""Free-text -> canonical bot commands via Groq LLM (translator only, never executes).

The LLM may only answer with command strings from the bot grammar; every string is then
parsed and validated by command_parser exactly like typed input.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime

API_URL = "https://api.groq.com/openai/v1/chat/completions"
MODELS = ("openai/gpt-oss-120b", "openai/gpt-oss-20b")
MAX_COMMANDS = 3
DAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")

SYSTEM = """Kamu penerjemah perintah untuk asisten Raspberry Pi milik mahasiswa di Indonesia.
Ubah pesan user (bahasa santai) menjadi perintah dari DAFTAR, persis formatnya.

DAFTAR:
- tambah jadwal <judul> <DD-MM-YYYY> jam <HH:MM> [selama <N> menit] [ingatkan <N> menit sebelum]
- tambah deadline <judul> <DD-MM-YYYY> jam <HH:MM>
- alarm <DD-MM-YYYY> jam <HH:MM> [judul]
- alarm hari kerja jam <HH:MM> [judul]
- notif <perangkat> <DD-MM-YYYY> jam <HH:MM> <teks>      (pengingat terjadwal ke perangkat)
- <perangkat> notif <teks>          (notifikasi sekarang)
- <perangkat> kunci | <perangkat> sleep | <perangkat> mute | <perangkat> status
- <perangkat> volume <0-100> | <perangkat> buka <shortcut>
- daftar jadwal | daftar jadwal hari ini | daftar jadwal besok | daftar jadwal semua
- daftar alarm | daftar perangkat
- hapus jadwal <judul> | hapus deadline <judul> | hapus alarm <id>
- lokasi <kota> | bangun | cuaca | cuaca besok
- status pi        (kesehatan Raspberry Pi ini; BUKAN perintah perangkat "pi status")
- saham | saham audio | saham <TICKER> | saham update   (berita saham hari ini; JANGAN jawab sendiri)
- watchlist | watchlist add <TICKER> | watchlist del <TICKER>
- mode bacakan on | mode bacakan off | mode bacakan   (jawaban Telegram juga dibacakan di speaker Pi)
- brief | brief audio | brief besok      (ringkasan pagi: jadwal, cuaca, Pi, saham)
- pomodoro | pomodoro <fokus> <istirahat> <panjang> | stop pomodoro | status pomodoro
- volume <0-100> | volume naik | volume turun        (speaker Pi)
- bluetooth on | bluetooth off | bluetooth pair
- catat <teks> | todo <teks> | catatan | cari catatan <kata> | selesai #<id> | hapus catatan #<id>
- keluar <nominal> <keterangan> [kategori <k>] | masuk <nominal> <keterangan> [kategori <k>]
  (SATU perintah per item; nominal angka rupiah penuh, mis. 22000)
- edit transaksi #<id> nominal|kategori|keterangan <nilai> | hapus transaksi #<id>
- mutasi | saldo | rekap hari ini | rekap minggu ini | rekap bulan ini | rekap kategori
- materi <topik> ke claude | materi <topik> ke gemini   (bahan belajar)

ATURAN:
- Sekarang: {now}. Zona waktu WIB.
- Selalu tulis tanggal absolut DD-MM-YYYY dan jam HH:MM 24 jam.
- Bila jam tidak disebut: pagi 07:00, siang 12:00, habis zuhur 12:30, sore 16:00,
  habis maghrib 18:30, malam 19:00. Deadline tanpa jam: 23:59.
- Perangkat yang dikenal: {devices}. Jangan mengarang nama perangkat atau shortcut.
- "hp", "handphone", "ponsel" = perangkat "hp" bila ada.
- tidur/tidurin/sleep/istirahatkan = sleep; kunci/lock/gembok = kunci; senyapkan/diamkan = mute.
- Maksimal {max} perintah. Judul singkat, tanpa tanggal/jam di dalamnya.
- Pesan bisa melanjutkan percakapan sebelumnya ("yang tadi", "jam berapa?", "ganti jadi jam 8")
  atau ganti topik: pakai riwayat untuk memahami maksudnya. Ucapan suara bisa salah dengar:
  tafsirkan kata yang mirip (mis. "tambahin jadwal", "hapusin", "jadwalin").
- JANGAN mengarang fakta (cuaca, jadwal, saldo, jam): pakai perintahnya (cuaca, cuaca besok,
  daftar jadwal besok, saldo). Isi "reply" hanya untuk obrolan atau pengetahuan umum.
- Bila pesan bukan perintah (pertanyaan/obrolan), "commands" kosong dan isi "reply"
  dengan jawaban singkat (maks 3 kalimat) dalam Bahasa Indonesia.

- Kategori pengeluaran: makan, minum, transport, kos, kuliah, pulsa, belanja, hiburan,
  kesehatan, lainnya. Pemasukan: uang saku, proyek, gaji, beasiswa, lainnya.

Jawab HANYA JSON: {{"commands": ["..."], "reply": ""}}"""


class LlmError(RuntimeError):
    pass


def enabled(env=None) -> bool:
    env = os.environ if env is None else env
    off = str(env.get("LLM_ENABLED", "1")).strip().lower() in ("0", "false", "no", "off")
    return bool((env.get("GROQ_API_KEY") or "").strip()) and not off


def _now_text(now: datetime) -> str:
    return f"{DAYS[now.weekday()]}, {now:%d-%m-%Y %H:%M}"


def _post(model: str, messages: list, key: str, timeout: float, max_tokens: int = 600) -> dict:
    body = json.dumps({
        "model": model, "messages": messages, "temperature": 0,
        "response_format": {"type": "json_object"}, "max_completion_tokens": max_tokens,
        "reasoning_effort": "low",
    }).encode()
    req = urllib.request.Request(API_URL, data=body, method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
        "User-Agent": "edge-assistant/1.0",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read(1024 * 1024))
    return json.loads(data["choices"][0]["message"]["content"])


def translate(text: str, now: datetime, devices: list[str] | None = None, env=None,
              timeout: float = 20.0, history: list | None = None) -> dict:
    """Returns {"commands": [str, ...], "reply": str}. Raises LlmError."""
    env = os.environ if env is None else env
    key = (env.get("GROQ_API_KEY") or "").strip()
    system = SYSTEM.format(now=_now_text(now), devices=", ".join(devices or []) or "(tidak ada)",
                           max=MAX_COMMANDS)
    turns = [{"role": r, "content": str(t)[:300]} for r, t in (history or [])[-8:]
             if r in ("user", "assistant")]
    messages = [{"role": "system", "content": system}, *turns,
                {"role": "user", "content": text[:1000]}]
    out, last = None, "no model"
    for model in ((env.get("LLM_MODEL") or "").strip() or MODELS[0], *MODELS[1:]):
        try:
            out = _post(model, messages, key, timeout)
            break
        except urllib.error.HTTPError as exc:
            last = {401: "auth failed", 429: "rate limited"}.get(exc.code, f"HTTP {exc.code}")
            if exc.code == 401:
                break
        except Exception as exc:
            last = type(exc).__name__
    if out is None:
        raise LlmError(f"llm {last}")
    commands = out.get("commands") if isinstance(out, dict) else None
    commands = [c.strip()[:200] for c in commands if isinstance(c, str) and c.strip()] \
        if isinstance(commands, list) else []
    reply = out.get("reply") if isinstance(out, dict) and isinstance(out.get("reply"), str) else ""
    return {"commands": commands[:MAX_COMMANDS], "reply": reply.strip()[:600]}
