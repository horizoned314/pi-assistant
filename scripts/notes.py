#!/usr/bin/env python3
"""Quick notes and todos (SQLite), with optional Markdown export."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edge_db  # noqa: E402


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def add(kind: str, text: str, env=None) -> dict:
    text = " ".join(str(text).split())[:500]
    if not text:
        raise ValueError("isi catatan kosong")
    with edge_db.connect(env) as conn:
        ident = edge_db.new_id(conn, "notes")
        conn.execute("INSERT INTO notes (id, kind, text, created) VALUES (?, ?, ?, ?)",
                     (ident, "todo" if kind == "todo" else "note", text, _now()))
    return {"id": ident, "kind": kind, "text": text}


def _line(row) -> str:
    box = ("☑" if row["done"] else "☐") if row["kind"] == "todo" else "📝"
    return f"  {box} #{row['id']} {row['text']}"


def listing(env=None, query: str | None = None, limit: int = 15) -> str:
    with edge_db.connect(env) as conn:
        if query:
            rows = conn.execute(
                "SELECT * FROM notes WHERE text LIKE ? ESCAPE '\\' ORDER BY created DESC LIMIT ?",
                ("%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%",
                 limit)).fetchall()
            if not rows:
                return f"Tidak ada catatan berisi '{query}'."
            return f"🔎 Catatan '{query}':\n" + "\n".join(_line(r) for r in rows)
        todos = conn.execute("SELECT * FROM notes WHERE kind='todo' AND done=0 "
                             "ORDER BY created LIMIT ?", (limit,)).fetchall()
        notes = conn.execute("SELECT * FROM notes WHERE kind='note' "
                             "ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
    if not todos and not notes:
        return "Belum ada catatan. Contoh: catat ide judul skripsi / todo print KRS"
    parts = []
    if todos:
        parts.append("✅ Todo:\n" + "\n".join(_line(r) for r in todos))
    if notes:
        parts.append("📝 Catatan terbaru:\n" + "\n".join(_line(r) for r in notes))
    return "\n\n".join(parts)


def mark_done(ident: str, env=None) -> str:
    with edge_db.connect(env) as conn:
        row = conn.execute("SELECT * FROM notes WHERE id = ?", (ident,)).fetchone()
        if not row:
            return f"Catatan #{ident} tidak ditemukan."
        if row["done"]:
            return f"#{ident} sudah selesai."
        conn.execute("UPDATE notes SET done = 1, done_at = ? WHERE id = ?", (_now(), ident))
    return f"☑ Selesai #{ident}: {row['text']}"


def delete(ident: str, env=None) -> str:
    with edge_db.connect(env) as conn:
        row = conn.execute("SELECT * FROM notes WHERE id = ?", (ident,)).fetchone()
        if not row:
            return f"Catatan #{ident} tidak ditemukan."
        conn.execute("DELETE FROM notes WHERE id = ?", (ident,))
    return f"🗑 Catatan #{ident} dihapus: {row['text']}"


def export_markdown(env=None) -> Path:
    path = edge_db.db_path(env).parent / "notes.md"
    with edge_db.connect(env) as conn:
        rows = conn.execute("SELECT * FROM notes ORDER BY kind DESC, done, created").fetchall()
    lines = ["# Catatan Edge Assistant", ""]
    for r in rows:
        mark = f"[{'x' if r['done'] else ' '}] " if r["kind"] == "todo" else ""
        lines.append(f"- {mark}{r['text']} (#{r['id']}, {r['created'][:10]})")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")  # on-demand export only
    return path
