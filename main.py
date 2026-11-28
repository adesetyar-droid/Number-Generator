#!/usr/bin/env python3
"""Langkah 6b: jalankan seluruh alur untuk satu undian.

Urutan: perbarui data -> cocokkan tiket lama -> fitur -> uji pola -> debat agent
        -> undi tiket -> jaga modal -> laporan (layar + Telegram).

Pemakaian:
    python main.py                          # undian berikutnya (tebakan Selasa/Kamis/Sabtu)
    python main.py --date 2026-11-22        # tanggal undian sebenarnya (mis. Minggu)
    python main.py --no-llm                 # tanpa API LLM: tiket acak berfilter saja
    python main.py --no-scrape              # jangan ambil data baru dari situs

Aman dijalankan ulang untuk tanggal yang sama: tiket yang sudah direncanakan dipakai lagi.

Jadwal otomatis (laptop menyala), contoh cron, Selasa/Kamis/Sabtu jam 15:00:
    0 15 * * 2,4,6  cd /folder/proyek && python main.py
"""
import argparse
import json
import os
import sqlite3
from datetime import date, timedelta

from dotenv import load_dotenv
load_dotenv()

import agents
import budget
import draw
import features
import marksix_scraper as scraper
import patterns
import report

MIN_DRAWS = 1500
MODES = ("strict", "free")


def next_draw_guess(today):
    """Tebakan: Selasa, Kamis, atau Sabtu berikutnya. Undian bisa pindah ke Minggu atau
    tanggal khusus, jadi tanggal asli sebaiknya dipastikan dengan --date."""
    for i in range(8):
        d = today + timedelta(days=i)
        if d.weekday() in (1, 3, 5):
            return d
    return today


def neutral_decision(k, note):
    return {"jumlah_tiket": k, "bobot": {}, "filter": dict(draw.DEFAULT_FILTER),
            "penjelasan": [note], "keyakinan_ada_pola": "tidak dinilai",
            "catatan_pagar": [], "mode": "tanpa-llm"}


def previous_results(conn, target, limit=6):
    rows = conn.execute(
        "SELECT target_date,numbers,result_matches,result_extra,result_division FROM tickets "
        "WHERE status='dibeli' AND result_matches IS NOT NULL AND target_date<? "
        "ORDER BY target_date DESC,id DESC LIMIT ?", (target, limit)).fetchall()
    return rows


def run_pipeline(a, llms=None, send=None):
    os.makedirs(a.outdir, exist_ok=True)
    conn = sqlite3.connect(a.db)
    scraper.init_db(conn)
    budget.init(conn)
    warnings = []

    if not a.no_scrape:
        try:
            rows, _ = scraper.parse_results_html(scraper.fetch(scraper.BASE))
            added = scraper.save(conn, rows, scraper.BASE)
            if not rows:
                warnings.append("Halaman hasil terbaca 0 baris; struktur situs mungkin berubah.")
            print(f"Data: {len(rows)} baris terbaca, {added} undian baru.")
        except Exception as e:
            warnings.append(f"Gagal memperbarui data undian: {e}")

    draws = features.load_draws(conn)
    if len(draws) < MIN_DRAWS:
        raise SystemExit(f"Data baru {len(draws)} undian (perlu >= {MIN_DRAWS}). "
                         "Jalankan: python marksix_scraper.py backfill")

    target = a.date or next_draw_guess(date.today()).isoformat()
    date.fromisoformat(target)
    if not a.date:
        warnings.append(f"Tanggal undian ditebak {target}. Pastikan, atau pakai --date.")

    budget.settle(conn)
    ym = target[:7]
    existing = conn.execute(
        "SELECT id,numbers FROM tickets WHERE target_date=? AND status IN ('direncanakan','dibeli') "
        "ORDER BY id", (target,)).fetchall()
    audit = os.path.join(a.outdir, f"decision_{target}.json")

    if existing:                                    # dijalankan ulang: pakai rencana lama
        tickets = [(i, list(map(int, n.split()))) for i, n in existing]
        decision = (json.load(open(audit, encoding="utf-8")) if os.path.exists(audit)
                    else neutral_decision(len(tickets), "Rencana sudah ada untuk undian ini."))
        warnings.append("Rencana untuk undian ini sudah ada; tidak ada tiket baru dibuat.")
    else:
        left = budget.month_left(conn, ym, a.cap)
        draw_left = budget.MAX_PER_DRAW - budget.draw_used(conn, target)
        allowed = max(0, min(a.tickets, left, draw_left))
        if allowed == 0:
            tickets = []
            decision = neutral_decision(0, "Jatah bulan ini habis.")
        else:
            snap = features.snapshot(draws)
            pats = patterns.find_patterns(draws)
            json.dump(snap, open(os.path.join(a.outdir, "features.json"), "w", encoding="utf-8"),
                      ensure_ascii=False)
            json.dump(pats, open(os.path.join(a.outdir, "patterns.json"), "w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
            if a.no_llm:
                decision = neutral_decision(allowed, "Mode tanpa LLM: tiket acak dengan filter anti-split.")
            else:
                llms = llms or agents.llms_from_choice(getattr(a, "providers", "deepseek"))
                decision = agents.decide(
                    llms, snap, pats,
                    {"sisa_entri": left, "maks_per_undian": min(budget.MAX_PER_DRAW, draw_left)},
                    a.mode)
            k = min(decision["jumlah_tiket"], allowed)
            nums, _stats = draw.draw_tickets(k, decision["bobot"], decision["filter"])
            ids = budget.reserve(conn, nums, target, cap=a.cap) if nums else []
            tickets = list(zip(ids, nums))
            with open(audit, "w", encoding="utf-8") as f:
                json.dump(decision, f, ensure_ascii=False, indent=2)

    used = budget.month_used(conn, ym)
    status = {"used": used, "left": budget.month_left(conn, ym, a.cap),
              "spent": used * budget.UNIT, "cap": a.cap}
    text = report.build_report(target, tickets, decision, status,
                               previous_results(conn, target), warnings)
    print("\n" + text + "\n")
    if not a.no_telegram:
        try:
            sent = (send or report.send_telegram)(text)
            print("Laporan terkirim ke Telegram." if sent else
                  "Telegram belum diatur (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID); laporan hanya di layar.")
        except Exception as e:
            print(f"Gagal kirim Telegram: {e}")
    return text


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="marksix.db")
    ap.add_argument("--date", help="tanggal undian YYYY-MM-DD")
    ap.add_argument("--tickets", type=int, default=2, help="tiket per undian (maks 3)")
    ap.add_argument("--cap", type=int, default=budget.MONTHLY_CAP)
    ap.add_argument("--mode", choices=MODES, default="strict")
    ap.add_argument("--outdir", default="runs")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--providers", choices=["deepseek", "gemini", "both"], default="deepseek",
                    help="penyedia LLM untuk semua agent (default deepseek)")
    ap.add_argument("--no-scrape", action="store_true")
    ap.add_argument("--no-telegram", action="store_true")
    run_pipeline(ap.parse_args())


if __name__ == "__main__":
    main()
