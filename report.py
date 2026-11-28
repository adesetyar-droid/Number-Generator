#!/usr/bin/env python3
"""Langkah 6a: susun laporan undian dan kirim ke Telegram.

Pengaturan Telegram (opsional; tanpa ini laporan hanya dicetak di layar):
    1. Di Telegram, chat @BotFather -> /newbot -> salin token.
    2. Kirim satu pesan apa saja ke bot barumu.
    3. Buka https://api.telegram.org/bot<TOKEN>/getUpdates dan cari angka "chat":{"id":...}.
    4. export TELEGRAM_BOT_TOKEN=...   export TELEGRAM_CHAT_ID=...

Uji kirim:  python report.py --test
"""
import argparse
import os
from datetime import date

HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
BULAN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
LIMIT = 4000                                   # batas pesan Telegram 4096 karakter


def fmt_date(iso):
    d = date.fromisoformat(iso)
    return f"{HARI[d.weekday()]} {d.day} {BULAN[d.month - 1]} {d.year}"


def fmt_ticket(nums):
    return " ".join(f"{int(n):02d}" for n in nums)


def prize_label(div):
    if div == 0:
        return "tidak ada hadiah"
    return f"divisi {div}" + (" (hadiah tetap HK$40)" if div == 7 else "")


def build_report(target, tickets, decision, status, previous, warnings):
    """tickets: [(id, [6 angka])]; status: {used,left,spent,cap};
    previous: [(tanggal, angka_str, cocok, ada_tambahan, divisi)]."""
    L = [f"UNDIAN: {fmt_date(target)}", ""]
    if tickets:
        L.append("TIKET UNTUK DIPASANG")
        for i, (tid, nums) in enumerate(tickets, 1):
            L.append(f"{i}) {fmt_ticket(nums)}   (#{tid})")
    else:
        L.append("TIDAK ADA TIKET untuk undian ini (jatah habis atau dibatasi).")
    L += ["", "MODAL",
          f"Bulan ini: terpakai HK${status['spent']} dari HK${status['cap']}. "
          f"Sisa {status['left']} entri."]

    L += ["", "ALASAN SINGKAT"]
    L.append(f"Keyakinan ada pola: {decision.get('keyakinan_ada_pola', 'tidak dinilai')}.")
    for line in decision.get("penjelasan", [])[:4]:
        L.append(f"- {line}")
    notes = decision.get("catatan_pagar", [])
    if notes:
        L.append(f"Catatan sistem: {len(notes)} (lihat file decision).")

    if previous:
        L += ["", "HASIL TIKET SEBELUMNYA"]
        for d, nums, m, e, div in previous[:6]:
            L.append(f"{fmt_date(d)}  {nums}  cocok {m}{' + tambahan' if e else ''}: {prize_label(div)}")

    if warnings:
        L += ["", "PERINGATAN"] + [f"- {w}" for w in warnings]
    L += ["", "Semua kombinasi berpeluang sama. Pasang di aplikasi HKJC, lalu jalankan:",
          "python budget.py bought --all"]
    text = "\n".join(L)
    return text if len(text) <= LIMIT else text[:LIMIT - 20] + "\n...(dipotong)"


def send_telegram(text, token=None, chat_id=None, post=None):
    """Kembalikan True kalau terkirim. Tanpa token/chat id: False (tidak error)."""
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False
    if post is None:
        import requests
        post = requests.post
    r = post(f"https://api.telegram.org/bot{token}/sendMessage",
             json={"chat_id": chat_id, "text": text[:LIMIT],
                   "disable_web_page_preview": True}, timeout=20)
    ok = bool(getattr(r, "ok", False)) and r.json().get("ok", False)
    if not ok:
        raise RuntimeError(f"Telegram menolak pesan: {getattr(r, 'text', '')[:200]}")
    return True


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--test", action="store_true", help="kirim pesan uji")
    a = ap.parse_args()
    if a.test:
        sent = send_telegram("Uji Mark Six bot: koneksi Telegram berhasil.")
        print("Terkirim." if sent else "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID belum diatur.")
