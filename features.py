#!/usr/bin/env python3
"""Langkah 2: hitung fitur dari marksix.db dan simpan sebagai features.json.

Pemakaian:
    python features.py                       # baca marksix.db, tulis features.json
    python features.py --db marksix.db --out features.json

Desain anti-bocor: semua fungsi hanya melihat daftar undian yang diberikan.
Untuk uji walk-forward (langkah 3), kirim draws[:t], jangan seluruh data.
"""
import argparse
import json
import math
import sqlite3
from collections import Counter
from itertools import combinations
from math import comb

POOL, PICK = 49, 6
P_NUM = PICK / POOL                          # peluang satu angka muncul per undian
P_PAIR = (PICK * (PICK - 1)) / (POOL * (POOL - 1))
WINDOWS = (30, 100, 365)
PAIR_WINDOW = 500


def load_draws(conn):
    cur = conn.execute(
        "SELECT draw_id, draw_date, b1, b2, b3, b4, b5, b6, extra "
        "FROM draws ORDER BY draw_date, draw_id")
    return [{"id": r[0], "date": r[1], "main": list(r[2:8]), "extra": r[8]}
            for r in cur]


def number_features(draws, windows=WINDOWS):
    """Per angka 1..49: frekuensi, jarak sejak terakhir muncul, z-score per jendela."""
    n_draws = len(draws)
    out = []
    for n in range(1, POOL + 1):
        idx = [i for i, d in enumerate(draws) if n in d["main"]]
        hits = len(idx)
        gap_now = (n_draws - 1 - idx[-1]) if idx else n_draws
        edges = [-1] + idx + [n_draws]
        max_gap = max(b - a - 1 for a, b in zip(edges, edges[1:]))
        row = {
            "number": n,
            "freq_total": hits,
            "expected_total": round(n_draws * P_NUM, 2),
            "gap_now": gap_now,
            "gap_expected": round(1 / P_NUM - 1, 2),   # rata-rata jeda teoretis
            "max_gap": max_gap,
            "extra_total": sum(1 for d in draws if d["extra"] == n),
            "windows": {},
        }
        for w in windows:
            w_eff = min(w, n_draws)
            obs = sum(1 for i in idx if i >= n_draws - w_eff)
            exp = w_eff * P_NUM
            sd = math.sqrt(w_eff * P_NUM * (1 - P_NUM))
            row["windows"][str(w)] = {
                "observed": obs, "expected": round(exp, 2),
                "z": round((obs - exp) / sd, 2) if sd else 0.0}
        out.append(row)
    return out


def _odd_theory():
    odd, even = (POOL + 1) // 2, POOL // 2
    total = comb(POOL, PICK)
    return {k: comb(odd, k) * comb(even, PICK - k) / total for k in range(PICK + 1)}


def _draw_metrics(d):
    m = d["main"]
    return {
        "odd": sum(1 for n in m if n % 2),
        "low": sum(1 for n in m if n <= 24),
        "sum": sum(m),
        "consec": sum(1 for a, b in zip(m, m[1:]) if b == a + 1),
        "le31": sum(1 for n in m if n <= 31),
    }


def draw_stats(draws, recent=100):
    """Komposisi tiap undian dibandingkan dengan nilai teoretis (acak murni)."""
    if not draws:
        return {}
    allm = [_draw_metrics(d) for d in draws]
    rec = allm[-recent:]

    def dist(rows, key):
        c = Counter(r[key] for r in rows)
        return {str(k): round(v / len(rows), 4) for k, v in sorted(c.items())}

    def mean_sd(rows, key):
        v = [r[key] for r in rows]
        mu = sum(v) / len(v)
        sd = math.sqrt(sum((x - mu) ** 2 for x in v) / len(v))
        return round(mu, 2), round(sd, 2)

    sigma2 = (POOL ** 2 - 1) / 12
    return {
        "odd_count_share_all": dist(allm, "odd"),
        "odd_count_share_recent": dist(rec, "odd"),
        "odd_count_theory": {str(k): round(v, 4) for k, v in _odd_theory().items()},
        "sum_all_mean_sd": mean_sd(allm, "sum"),
        "sum_recent_mean_sd": mean_sd(rec, "sum"),
        "sum_theory_mean_sd": (PICK * (POOL + 1) / 2,
                               round(math.sqrt(PICK * sigma2 * (POOL - PICK) / (POOL - 1)), 2)),
        "consecutive_pairs_share_all": dist(allm, "consec"),
        "all_le31_share_all": round(sum(1 for r in allm if r["le31"] == PICK) / len(allm), 4),
        "recent_window": min(recent, len(draws)),
    }


def pair_features(draws, window=PAIR_WINDOW, top=10):
    recent = draws[-window:]
    c = Counter()
    for d in recent:
        c.update(combinations(d["main"], 2))
    exp = len(recent) * P_PAIR
    return {"window": len(recent), "expected_each": round(exp, 2),
            "top": [{"pair": list(p), "count": k} for p, k in c.most_common(top)]}


def snapshot(draws):
    """Semua fitur dalam satu dict yang siap dibaca agent."""
    n_tests = POOL * len(WINDOWS)
    return {
        "meta": {
            "n_draws": len(draws),
            "first": draws[0]["date"] if draws else None,
            "last": draws[-1]["date"] if draws else None,
            "last_draw_id": draws[-1]["id"] if draws else None,
            "p_number": round(P_NUM, 5),
            "windows": list(WINDOWS),
            "n_z_tests": n_tests,
            "expected_abs_z_gt_2_by_chance": round(n_tests * 0.0455, 1),
        },
        "numbers": number_features(draws),
        "draw_stats": draw_stats(draws),
        "pairs": pair_features(draws),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="marksix.db")
    ap.add_argument("--out", default="features.json")
    a = ap.parse_args()

    conn = sqlite3.connect(a.db)
    draws = load_draws(conn)
    if not draws:
        raise SystemExit("Database kosong. Jalankan: python marksix_scraper.py backfill")
    snap = snapshot(draws)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=2)

    m = snap["meta"]
    print(f"{m['n_draws']} undian ({m['first']} sampai {m['last']}) -> {a.out}")
    zs = [(r["windows"][str(w)]["z"], r["number"], w)
          for r in snap["numbers"] for w in WINDOWS]
    zs.sort()
    print("\nAngka paling 'panas' (z tertinggi):")
    for z, n, w in zs[::-1][:5]:
        print(f"  angka {n:2d}, jendela {w:3d}: z = {z:+.2f}")
    print("Angka paling 'dingin' (z terendah):")
    for z, n, w in zs[:5]:
        print(f"  angka {n:2d}, jendela {w:3d}: z = {z:+.2f}")
    big = sum(1 for z, _, _ in zs if abs(z) > 2)
    print(f"\n{big} dari {m['n_z_tests']} uji punya |z| > 2. "
          f"Karena kebetulan saja, kira-kira {m['expected_abs_z_gt_2_by_chance']} diharapkan begitu.")


if __name__ == "__main__":
    main()
