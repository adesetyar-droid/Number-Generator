#!/usr/bin/env python3
"""Langkah 5b: Penjaga Modal + pencatat tiket + penghitung hasil (semua kode biasa, tanpa LLM).

Pemakaian:
    python budget.py status [--json]
    python budget.py plan --decision decision.json --date 2026-11-19
    python budget.py bought --all            # tandai tiket rencana sebagai sudah dibeli
    python budget.py cancel --id 7
    python budget.py add --date 2026-11-19 --numbers 3 11 19 27 36 44 [--force]
    python budget.py settle                  # cocokkan tiket dengan hasil undian di database

Aturan keras: tiket berstatus 'direncanakan' dan 'dibeli' sama-sama memakai jatah.
Membatalkan tiket yang belum dibeli mengembalikan jatah.
"""
import argparse
import json
import sqlite3
from datetime import date, datetime

import draw

MONTHLY_CAP = 300        # HK$ per bulan
UNIT = 10                # HK$ per entri
MAX_PER_DRAW = 3
ACTIVE = ("direncanakan", "dibeli")


class BudgetError(Exception):
    pass


def init(conn):
    conn.execute(
        """CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            target_date TEXT NOT NULL,
            numbers TEXT NOT NULL,
            cost INTEGER NOT NULL,
            status TEXT NOT NULL,
            result_matches INTEGER,
            result_extra INTEGER,
            result_division INTEGER
        )""")
    conn.commit()


def month_used(conn, ym):
    return conn.execute(
        "SELECT COUNT(*) FROM tickets WHERE status IN (?,?) AND substr(target_date,1,7)=?",
        (*ACTIVE, ym)).fetchone()[0]


def draw_used(conn, target):
    return conn.execute(
        "SELECT COUNT(*) FROM tickets WHERE status IN (?,?) AND target_date=?",
        (*ACTIVE, target)).fetchone()[0]


def month_left(conn, ym, cap=MONTHLY_CAP):
    return max(0, cap // UNIT - month_used(conn, ym))


def reserve(conn, tickets, target, status="direncanakan", cap=MONTHLY_CAP, force=False):
    """Simpan tiket. Menolak keras kalau melewati jatah bulanan atau jatah per undian."""
    ym = target[:7]
    if not force:
        if len(tickets) > month_left(conn, ym, cap):
            raise BudgetError(f"Jatah bulan {ym} tidak cukup (sisa {month_left(conn, ym, cap)} entri).")
        if len(tickets) + draw_used(conn, target) > MAX_PER_DRAW:
            raise BudgetError(f"Melebihi {MAX_PER_DRAW} entri untuk undian {target}.")
    now = datetime.now().isoformat(timespec="seconds")
    ids = []
    for t in tickets:
        cur = conn.execute(
            "INSERT INTO tickets (created_at,target_date,numbers,cost,status) VALUES (?,?,?,?,?)",
            (now, target, " ".join(map(str, t)), UNIT, status))
        ids.append(cur.lastrowid)
    conn.commit()
    return ids


def division(m, e):
    if m == 6:
        return 1
    if m == 5:
        return 2 if e else 3
    if m == 4:
        return 4 if e else 5
    if m == 3:
        return 6 if e else 7
    return 0


def settle(conn):
    rows = conn.execute(
        "SELECT id,target_date,numbers FROM tickets WHERE status='dibeli' AND result_matches IS NULL"
    ).fetchall()
    out = []
    for tid, target, nums in rows:
        r = conn.execute(
            "SELECT b1,b2,b3,b4,b5,b6,extra FROM draws WHERE draw_date=?", (target,)).fetchone()
        if not r:
            continue
        mine, main = set(map(int, nums.split())), set(r[:6])
        m, e = len(mine & main), 1 if r[6] in mine else 0
        d = division(m, e)
        conn.execute("UPDATE tickets SET result_matches=?,result_extra=?,result_division=? WHERE id=?",
                     (m, e, d, tid))
        out.append((tid, target, nums, m, e, d))
    conn.commit()
    return out


# ---------- perintah ----------
def ym_now():
    return date.today().strftime("%Y-%m")


def cmd_status(conn, a):
    ym = a.month or ym_now()
    used = month_used(conn, ym)
    left = month_left(conn, ym, a.cap)
    if a.json:
        print(json.dumps({"bulan": ym, "sisa_entri": left, "maks_per_undian": MAX_PER_DRAW}))
        return
    print(f"Bulan {ym}: terpakai {used} entri (HK${used * UNIT}) dari batas HK${a.cap}. Sisa {left} entri.")
    for tid, t, nums, st, m, d in conn.execute(
            "SELECT id,target_date,numbers,status,result_matches,result_division "
            "FROM tickets WHERE substr(target_date,1,7)=? ORDER BY target_date,id", (ym,)):
        res = "" if m is None else f"  -> cocok {m}, divisi {d or 'tidak ada'}"
        print(f"  #{tid} {t}  {nums}  [{st}]{res}")


def cmd_plan(conn, a):
    datetime.strptime(a.date, "%Y-%m-%d")
    dec = json.load(open(a.decision, encoding="utf-8"))
    ym = a.date[:7]
    allowed = min(dec["jumlah_tiket"], month_left(conn, ym, a.cap),
                  MAX_PER_DRAW - draw_used(conn, a.date))
    if allowed <= 0:
        print(f"Tidak ada jatah untuk undian {a.date}. Tidak ada tiket dibuat.")
        return
    tickets, stats = draw.draw_tickets(allowed, dec.get("bobot"), dec.get("filter"))
    ids = reserve(conn, tickets, a.date, cap=a.cap)
    print(f"Tiket untuk undian {a.date}:")
    for tid, t in zip(ids, tickets):
        print(f"  #{tid}  " + " ".join(f"{n:02d}" for n in t))
    print(f"Biaya HK${len(tickets) * UNIT}. Sisa bulan ini: {month_left(conn, ym, a.cap)} entri.")
    print("Setelah memasang di aplikasi HKJC: python budget.py bought --all")


def cmd_bought(conn, a):
    if a.all:
        cur = conn.execute("UPDATE tickets SET status='dibeli' WHERE status='direncanakan'")
    else:
        cur = conn.execute("UPDATE tickets SET status='dibeli' WHERE id=? AND status='direncanakan'", (a.id,))
    conn.commit()
    print(f"{cur.rowcount} tiket ditandai sudah dibeli.")


def cmd_cancel(conn, a):
    cur = conn.execute("UPDATE tickets SET status='dibatalkan' WHERE id=? AND status='direncanakan'", (a.id,))
    conn.commit()
    print("Dibatalkan, jatah dikembalikan." if cur.rowcount else
          "Tidak ada tiket berstatus 'direncanakan' dengan id itu (tiket yang sudah dibeli tidak bisa dibatalkan).")


def cmd_add(conn, a):
    nums = sorted(a.numbers)
    if len(nums) != 6 or len(set(nums)) != 6 or not all(1 <= n <= 49 for n in nums):
        raise SystemExit("Perlu 6 angka berbeda antara 1 dan 49.")
    ids = reserve(conn, [nums], a.date, status="dibeli", cap=a.cap, force=a.force)
    print(f"Tercatat sebagai #{ids[0]} (dibeli). Sisa bulan ini: {month_left(conn, a.date[:7], a.cap)} entri.")


def cmd_settle(conn, a):
    res = settle(conn)
    if not res:
        print("Tidak ada tiket baru yang bisa dicocokkan (belum ada hasil undian di database).")
    for tid, target, nums, m, e, d in res:
        label = "tidak ada hadiah" if d == 0 else f"divisi {d}" + (" (hadiah tetap HK$40)" if d == 7 else "")
        print(f"#{tid} {target}  {nums}  -> cocok {m}{' + tambahan' if e else ''}: {label}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="marksix.db")
    ap.add_argument("--cap", type=int, default=MONTHLY_CAP, help="batas HK$ per bulan")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status"); p.add_argument("--month"); p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_status)
    p = sub.add_parser("plan"); p.add_argument("--decision", required=True)
    p.add_argument("--date", required=True); p.set_defaults(fn=cmd_plan)
    p = sub.add_parser("bought"); p.add_argument("--id", type=int); p.add_argument("--all", action="store_true")
    p.set_defaults(fn=cmd_bought)
    p = sub.add_parser("cancel"); p.add_argument("--id", type=int, required=True); p.set_defaults(fn=cmd_cancel)
    p = sub.add_parser("add"); p.add_argument("--date", required=True)
    p.add_argument("--numbers", type=int, nargs=6, required=True)
    p.add_argument("--force", action="store_true"); p.set_defaults(fn=cmd_add)
    p = sub.add_parser("settle"); p.set_defaults(fn=cmd_settle)
    a = ap.parse_args()
    conn = sqlite3.connect(a.db)
    init(conn)
    try:
        a.fn(conn, a)
    except BudgetError as e:
        raise SystemExit(f"DITOLAK: {e}")


if __name__ == "__main__":
    main()
