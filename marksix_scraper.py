#!/usr/bin/env python3
"""Penarik data Mark Six dari lottery.hk ke SQLite.

Pemakaian:
    pip install requests beautifulsoup4
    python marksix_scraper.py backfill      # sekali di awal: 2002 sampai sekarang
    python marksix_scraper.py update        # setelah tiap undian
    python marksix_scraper.py summary       # cek isi database

Format 6 dari 49 berlaku sejak 2002, jadi data sebelum itu tidak diambil.
"""
import argparse
import re
import sqlite3
import time
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

BASE = "https://lottery.hk/en/mark-six/results/"
DB_PATH = "marksix.db"
FIRST_YEAR = 2002
DRAW_RE = re.compile(r"^\d{2}/\d{1,3}$")           # contoh: 26/120
HEADERS = {"User-Agent": "marksix-personal-research/0.1 (pemakaian pribadi)"}
PAUSE_SECONDS = 2.0                                  # jeda sopan antar halaman


def init_db(conn):
    conn.execute(
        """CREATE TABLE IF NOT EXISTS draws (
            draw_id    TEXT PRIMARY KEY,
            draw_date  TEXT NOT NULL,
            b1 INTEGER, b2 INTEGER, b3 INTEGER, b4 INTEGER, b5 INTEGER, b6 INTEGER,
            extra      INTEGER NOT NULL,
            source_url TEXT,
            fetched_at TEXT
        )"""
    )
    conn.commit()


def fetch(url, tries=3):
    last = None
    for attempt in range(tries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            if r.status_code == 200:
                return r.text
            last = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            last = str(e)
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"Gagal mengambil {url}: {last}")


def valid_numbers(nums):
    return len(nums) == 7 and all(1 <= n <= 49 for n in nums) and len(set(nums)) == 7


def parse_results_html(html):
    """Ambil baris undian dari tabel: nomor undian, tanggal (DD/MM/YYYY),
    lalu 7 angka (6 utama berurutan naik + 1 angka tambahan di akhir)."""
    soup = BeautifulSoup(html, "html.parser")
    rows, skipped = [], 0
    for tr in soup.select("table tr"):
        tds = tr.find_all("td")
        if len(tds) < 3:
            continue
        draw_id = tds[0].get_text(strip=True)
        if not DRAW_RE.match(draw_id):
            continue                                  # baris judul bulan, dll.
        try:
            d = datetime.strptime(tds[1].get_text(strip=True), "%d/%m/%Y").date()
        except ValueError:
            skipped += 1
            continue
        nums = [int(x) for x in re.findall(r"\d+", tds[2].get_text(" ", strip=True))]
        if not valid_numbers(nums):
            print(f"  PERINGATAN: baris {draw_id} tidak valid {nums}, dilewati")
            skipped += 1
            continue
        rows.append({"draw_id": draw_id, "draw_date": d.isoformat(),
                     "main": sorted(nums[:6]), "extra": nums[6]})
    return rows, skipped


def save(conn, rows, url):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    before = conn.total_changes
    for r in rows:
        conn.execute(
            "INSERT OR IGNORE INTO draws VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (r["draw_id"], r["draw_date"], *r["main"], r["extra"], url, now),
        )
    conn.commit()
    return conn.total_changes - before


def backfill(conn, from_year):
    this_year = datetime.now().year
    for year in range(from_year, this_year + 1):
        url = f"{BASE}{year}"
        rows, skipped = parse_results_html(fetch(url))
        added = save(conn, rows, url)
        flag = ""
        if year < this_year and not (100 <= len(rows) <= 160):
            flag = "  <-- jumlah tidak biasa, cek manual"
        print(f"{year}: {len(rows)} baris terbaca, {added} baru, {skipped} dilewati{flag}")
        time.sleep(PAUSE_SECONDS)


def update(conn):
    rows, skipped = parse_results_html(fetch(BASE))
    added = save(conn, rows, BASE)
    print(f"Halaman terbaru: {len(rows)} baris terbaca, {added} undian baru.")
    if not rows:
        print("PERINGATAN: tidak ada baris terbaca. Struktur halaman mungkin berubah.")


def summary(conn):
    total, first, last = conn.execute(
        "SELECT COUNT(*), MIN(draw_date), MAX(draw_date) FROM draws").fetchone()
    print(f"Total undian: {total} (dari {first} sampai {last})")
    for y, n in conn.execute(
        "SELECT substr(draw_date,1,4), COUNT(*) FROM draws GROUP BY 1 ORDER BY 1"):
        print(f"  {y}: {n}")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["backfill", "update", "summary"])
    p.add_argument("--from-year", type=int, default=FIRST_YEAR)
    p.add_argument("--db", default=DB_PATH)
    a = p.parse_args()
    conn = sqlite3.connect(a.db)
    init_db(conn)
    if a.command == "backfill":
        backfill(conn, a.from_year)
    elif a.command == "update":
        update(conn)
    summary(conn)


if __name__ == "__main__":
    main()
