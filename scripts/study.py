#!/usr/bin/env python3
"""Study bridge: Groq writes a deep study prompt; a laptop/PC agent opens Claude/Gemini
web (allowlisted URL) and puts the prompt on its clipboard. No browser on the Pi."""

from __future__ import annotations

import json
import os
import re
import urllib.request

TARGETS = {"claude": "Claude", "gemini": "Gemini"}
MAX_PROMPT = 6000

SYSTEM = """Kamu menyusun PROMPT (bukan materinya) yang akan ditempel mahasiswa ke {target}.
Prompt harus membuat {target} mengajar topik secara terstruktur dan mendalam dalam Bahasa
Indonesia, dengan bagian:
1. Tujuan belajar (3-5 poin terukur)
2. Prasyarat singkat
3. Ringkasan konsep inti, bertahap dari intuisi ke formal
4. Rumus/definisi inti beserta arti tiap simbol (pakai LaTeX)
5. 3 contoh soal bertingkat (mudah, sedang, sulit) + pembahasan langkah demi langkah
6. Kesalahan umum dan cara menghindarinya
7. 5 soal cek pemahaman tanpa jawaban, lalu minta user menjawab dulu
Akhiri dengan instruksi agar {target} menanyakan bagian mana yang ingin diperdalam.
Tulis HANYA teks prompt, maksimal 2500 karakter."""


def template(topic: str, target: str) -> str:
    name = TARGETS[target]
    return (f"Kamu adalah dosen yang sabar. Ajari saya topik \"{topic}\" dalam Bahasa Indonesia, "
            "terstruktur dan mendalam:\n1. Tujuan belajar\n2. Prasyarat\n3. Konsep inti dari "
            "intuisi ke formal\n4. Rumus inti + arti simbol (LaTeX)\n5. 3 contoh soal bertingkat "
            "+ pembahasan langkah demi langkah\n6. Kesalahan umum\n7. 5 soal cek pemahaman tanpa "
            f"jawaban; tunggu jawaban saya.\nTanyakan bagian mana yang ingin diperdalam. ({name})")


def build_prompt(topic: str, target: str = "claude", env=None, timeout: float = 30.0) -> str:
    """Groq-written study prompt; deterministic template when Groq is unavailable."""
    env = os.environ if env is None else env
    topic = re.sub(r"\s+", " ", topic).strip()[:200]
    if target not in TARGETS or not topic:
        raise ValueError("topik/target tidak valid")
    key = (env.get("GROQ_API_KEY") or "").strip()
    if not key:
        return template(topic, target)
    body = json.dumps({
        "model": (env.get("LLM_MODEL") or "openai/gpt-oss-120b").strip(),
        "temperature": 0.3, "max_completion_tokens": 1500, "reasoning_effort": "low",
        "messages": [{"role": "system", "content": SYSTEM.format(target=TARGETS[target])},
                     {"role": "user", "content": f"Topik: {topic}"}],
    }).encode()
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/chat/completions", data=body, method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "User-Agent": "edge-assistant/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = json.loads(resp.read(1024 * 1024))["choices"][0]["message"]["content"]
    except Exception as exc:
        print(f"study prompt fallback: {type(exc).__name__}")
        return template(topic, target)
    text = str(text or "").strip()
    return text[:MAX_PROMPT] if len(text) > 50 else template(topic, target)
