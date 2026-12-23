#!/usr/bin/env python3
"""Income/expense log: SQLite (offline source) + two-way Google Sheets mirror via the
Apps Script bridge. Unsynced rows (synced=0) are the retry queue."""

from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edge_db  # noqa: E402

MAX_AMOUNT = 1_000_000_000
CATEGORIES = {
    "keluar": (
        ("makan", r"makan|nasi|ayam|bakso|mie|warteg|sarapan|lauk|jajan|snack|roti"),
        ("minum", r"kopi|teh|es |minum|jus|boba|susu"),
        ("transport", r"bensin|ojek|ojol|gojek|grab|parkir|tol|angkot|kereta|krl|bus|tiket"),
        ("kos", r"kos|kost|listrik|token|air|wifi|sewa"),
        ("kuliah", r"buku|print|fotokopi|ukt|spp|kuliah|praktikum|alat tulis"),
        ("pulsa", r"pulsa|kuota|paket data"),
        ("belanja", r"belanja|sabun|shampo|odol|deterjen|laundry|baju"),
        ("hiburan", r"nonton|game|langganan|spotify|netflix|youtube"),
        ("kesehatan", r"obat|dokter|apotek|vitamin"),
    ),
    "masuk": (
        ("uang saku", r"uang saku|kiriman|ortu|orang tua|bapak|ibu"),
        ("proyek", r"proyek|project|freelance|client|klien|jasa"),
        ("gaji", r"gaji|honor|upah"),
        ("beasiswa", r"beasiswa"),
    ),
}


def parse_amount(text: str) -> int | None:
    """'22rb' '15k' '1,5jt' '1.5 juta' 'Rp 15.000' '15000' -> rupiah int."""
    m = re.fullmatch(r"(?:rp\.?\s*)?(\d+(?:[.,]\d+)*)\s*(rb|ribu|k|jt|juta|m)?",
                     text.strip().lower())
    if not m:
        return None
    num, unit = m.group(1), m.group(2)
    if unit:
        # "1,5jt" / "1.5 juta" = decimal; "1.250rb" = thousands separator.
        value = float(num.replace(",", ".")) if re.fullmatch(r"\d+[.,]\d{1,2}", num) \
            else float(num.replace(".", "").replace(",", ""))
        value *= {"rb": 1e3, "ribu": 1e3, "k": 1e3, "jt": 1e6, "juta": 1e6, "m": 1e6}[unit]
    else:
        value = float(num.replace(".", "").replace(",", ""))
    amount = int(round(value))
    return amount if 0 < amount <= MAX_AMOUNT else None


def guess_category(kind: str, note: str) -> str:
    low = note.lower()
    for name, pattern in CATEGORIES.get(kind, ()):
        if re.search(rf"\b(?:{pattern.replace('es ', 'es')})\b", low):  # whole words: "tes" is not "es"
            return name
    return "lainnya"


def _now() -> datetime:
    return datetime.now().astimezone()


def rupiah(n: int) -> str:
    return "Rp" + f"{int(n):,}".replace(",", ".")


def add(kind: str, amount: int, note: str, category: str | None = None, env=None,
        when: datetime | None = None) -> dict:
    if kind not in ("masuk", "keluar") or not 0 < int(amount) <= MAX_AMOUNT:
        raise ValueError("transaksi tidak valid")
    note = " ".join(str(note).split())[:120]
    category = (category or guess_category(kind, note)).strip().lower()[:30] or "lainnya"
    ts = (when or _now()).isoformat(timespec="seconds")
    with edge_db.connect(env) as conn:
        ident = edge_db.new_id(conn, "transactions")
        conn.execute("INSERT INTO transactions (id, ts, type, category, amount, note, updated) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)", (ident, ts, kind, category, int(amount), note,
                                                     _now().isoformat(timespec="seconds")))
    return {"id": ident, "type": kind, "amount": int(amount), "category": category, "note": note}


def describe(tx: dict) -> str:
    sign = "➕" if tx["type"] == "masuk" else "➖"
    return f"{sign} {rupiah(tx['amount'])} {tx['note'] or tx['category']} [{tx['category']}] #{tx['id']}"


def edit(ident: str, field: str, value: str, env=None) -> str:
    column = {"nominal": "amount", "kategori": "category", "keterangan": "note",
              "tipe": "type"}.get(field)
    if not column:
        return "Field bisa: nominal, kategori, keterangan, tipe."
    if column == "amount":
        parsed = parse_amount(value)
        if parsed is None:
            return "Nominal tidak valid. Contoh: edit transaksi #abc123 nominal 25rb"
        new = parsed
    elif column == "type":
        if value not in ("masuk", "keluar"):
            return "Tipe harus masuk atau keluar."
        new = value
    else:
        new = " ".join(value.split())[: 30 if column == "category" else 120]
        new = new.lower() if column == "category" else new
        if not new:
            return "Nilai kosong."
    with edge_db.connect(env) as conn:
        row = conn.execute("SELECT * FROM transactions WHERE id = ? AND status = 'aktif'",
                           (ident,)).fetchone()
        if not row:
            return f"Transaksi #{ident} tidak ditemukan."
        conn.execute(f"UPDATE transactions SET {column} = ?, updated = ?, synced = 0 WHERE id = ?",
                     (new, _now().isoformat(timespec="seconds"), ident))
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (ident,)).fetchone()
    return "✏️ Diubah: " + describe(dict(row))


def void(ident: str, env=None) -> str:
    with edge_db.connect(env) as conn:
        row = conn.execute("SELECT * FROM transactions WHERE id = ? AND status = 'aktif'",
                           (ident,)).fetchone()
        if not row:
            return f"Transaksi #{ident} tidak ditemukan."
        conn.execute("UPDATE transactions SET status = 'dihapus', updated = ?, synced = 0 "
                     "WHERE id = ?", (_now().isoformat(timespec="seconds"), ident))
    return "🗑 Dihapus: " + describe(dict(row))


def recent(env=None, limit: int = 10) -> str:
    with edge_db.connect(env) as conn:
        rows = conn.execute("SELECT * FROM transactions WHERE status = 'aktif' "
                            "ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    if not rows:
        return "Belum ada transaksi. Contoh: keluar 22rb makan siang"
    return "🧾 Mutasi terakhir:\n" + "\n".join(
        f"  {r['ts'][5:10].replace('-', '/')} {r['ts'][11:16]}  {describe(dict(r))}" for r in rows)


def _totals(conn, since: str | None = None) -> tuple[int, int]:
    q = "SELECT type, COALESCE(SUM(amount), 0) s FROM transactions WHERE status='aktif'"
    args: tuple = ()
    if since:
        q, args = q + " AND ts >= ?", (since,)
    sums = {r["type"]: r["s"] for r in conn.execute(q + " GROUP BY type", args)}
    return sums.get("masuk", 0), sums.get("keluar", 0)


def balance(env=None, now: datetime | None = None) -> str:
    now = now or _now()
    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
    with edge_db.connect(env) as conn:
        masuk, keluar = _totals(conn)
        m_in, m_out = _totals(conn, month)
    return (f"💰 Saldo: {rupiah(masuk - keluar)}\n"
            f"Bulan ini: masuk {rupiah(m_in)}, keluar {rupiah(m_out)}, "
            f"selisih {rupiah(m_in - m_out)}")


def summary(scope: str, env=None, now: datetime | None = None) -> str:
    now = now or _now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if scope == "week":
        start -= timedelta(days=start.weekday())
    elif scope in ("month", "category"):
        start = start.replace(day=1)
    label = {"today": "hari ini", "week": "minggu ini", "month": "bulan ini",
             "category": "bulan ini per kategori"}[scope]
    with edge_db.connect(env) as conn:
        masuk, keluar = _totals(conn, start.isoformat())
        cats = conn.execute(
            "SELECT category, SUM(amount) s, COUNT(*) n FROM transactions WHERE status='aktif' "
            "AND type='keluar' AND ts >= ? GROUP BY category ORDER BY s DESC",
            (start.isoformat(),)).fetchall()
    lines = [f"📊 Rekap {label}", f"  ➕ Masuk  {rupiah(masuk)}", f"  ➖ Keluar {rupiah(keluar)}",
             f"  = Selisih {rupiah(masuk - keluar)}"]
    if cats:
        lines.append("Pengeluaran per kategori:")
        lines += [f"  • {c['category']}: {rupiah(c['s'])} ({c['n']}x)" for c in cats[:10]]
    return "\n".join(lines)


# --- Google Sheets two-way sync (Apps Script bridge) --------------------------------

def _row(tx) -> dict:
    return {"id": tx["id"], "tanggal": tx["ts"][:10], "waktu": tx["ts"][11:16],
            "tipe": tx["type"], "kategori": tx["category"], "nominal": tx["amount"],
            "keterangan": tx["note"], "status": tx["status"], "diubah": tx["updated"]}


def _parse_ts(value: str):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.astimezone()
    except Exception:
        return None


def sync_sheets(env=None, pull: bool = True, timeout: float = 20.0) -> str:
    """Push the retry queue (synced=0), then pull rows edited in Sheets (newest wins)."""
    import gcal

    if not gcal.configured(env):
        return "skip (bridge off)"
    with edge_db.connect(env) as conn:
        queue = [dict(r) for r in conn.execute("SELECT * FROM transactions WHERE synced = 0")]
    pushed = pulled = 0
    if queue:
        gcal._call("sheet_upsert", env, timeout=timeout, rows=[_row(t) for t in queue])
        with edge_db.connect(env) as conn:
            for t in queue:  # only mark what was sent and not edited meanwhile
                conn.execute("UPDATE transactions SET synced = 1 WHERE id = ? AND updated = ?",
                             (t["id"], t["updated"]))
        pushed = len(queue)
    if pull:
        rows = gcal._call("sheet_pull", env, timeout=timeout).get("rows") or []
        with edge_db.connect(env) as conn:
            for r in rows:
                pulled += _merge_remote(conn, r)
    return f"pushed {pushed}, pulled {pulled}"


def _merge_remote(conn, r: dict) -> int:
    ident = str(r.get("id") or "")
    remote_ts = _parse_ts(r.get("diubah"))
    amount = parse_amount(str(r.get("nominal") or ""))
    kind = str(r.get("tipe") or "").strip().lower()
    status = str(r.get("status") or "aktif").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{6}", ident) or remote_ts is None or amount is None \
            or kind not in ("masuk", "keluar") or status not in ("aktif", "dihapus"):
        return 0
    ts = f"{r.get('tanggal') or ''}T{(r.get('waktu') or '00:00')}:00"
    when = _parse_ts(ts)
    local = conn.execute("SELECT * FROM transactions WHERE id = ?", (ident,)).fetchone()
    if local and (_parse_ts(local["updated"]) or remote_ts) >= remote_ts:
        return 0
    values = ((when or _now()).isoformat(timespec="seconds"), kind,
              str(r.get("kategori") or "lainnya").strip().lower()[:30] or "lainnya", amount,
              " ".join(str(r.get("keterangan") or "").split())[:120], status,
              remote_ts.isoformat(timespec="seconds"))
    if local:
        conn.execute("UPDATE transactions SET ts=?, type=?, category=?, amount=?, note=?, "
                     "status=?, updated=?, synced=1 WHERE id=?", (*values, ident))
    else:
        conn.execute("INSERT INTO transactions (ts, type, category, amount, note, status, "
                     "updated, synced, id) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)", (*values, ident))
    return 1
