#!/usr/bin/env python3
"""Langkah 5a: pengundi tiket berbobot + filter anti-split.

Angka tiket dipilih di sini, oleh kode, bukan oleh LLM.

Pemakaian:
    python draw.py --decision decision.json     # pakai bobot dan filter dari agents.py
    python draw.py --k 2                        # tanpa decision.json: bobot rata, filter standar
"""
import argparse
import json
import random
from collections import Counter

POOL, PICK = 49, 6
DEFAULT_FILTER = {"hindari_semua_di_bawah_32": True, "maks_kelipatan_5": 2,
                  "hindari_berurutan_3": True, "hindari_deret_aritmetika_4": True}


def popular_reason(ticket, filt):
    """Kembalikan alasan penolakan, atau None kalau tiket lolos filter."""
    f = {**DEFAULT_FILTER, **(filt or {})}
    s = set(ticket)
    if f["hindari_semua_di_bawah_32"] and all(n <= 31 for n in ticket):
        return "semua angka <= 31"
    if sum(1 for n in ticket if n % 5 == 0) > f["maks_kelipatan_5"]:
        return "terlalu banyak kelipatan 5"
    if f["hindari_berurutan_3"] and any(a + 1 in s and a + 2 in s for a in ticket):
        return "tiga angka berurutan"
    if f["hindari_deret_aritmetika_4"] and any(
            a + d in s and a + 2 * d in s and a + 3 * d in s
            for a in ticket for d in range(1, 17)):
        return "deret aritmetika 4 angka"
    return None


def clean_weights(weights):
    out = {}
    for k, v in (weights or {}).items():
        try:
            n, w = int(k), float(v)
        except (TypeError, ValueError):
            continue
        if 1 <= n <= POOL and w > 0:
            out[n] = w
    return out


def weighted_sample(weights, rng):
    """6 angka berbeda; tiap pengambilan sebanding dengan bobot angka yang tersisa."""
    pool = list(range(1, POOL + 1))
    w = [weights.get(n, 1.0) for n in pool]
    out = []
    for _ in range(PICK):
        i = rng.choices(range(len(pool)), weights=w)[0]
        out.append(pool.pop(i))
        w.pop(i)
    return sorted(out)


def draw_tickets(k, weights=None, filt=None, rng=None, max_tries=20000):
    """Undi k tiket berbeda yang lolos filter. Kembalikan (tiket, statistik)."""
    rng = rng or random.SystemRandom()
    weights = clean_weights(weights)
    tickets, rejected, tries = [], Counter(), 0
    while len(tickets) < k and tries < max_tries:
        tries += 1
        t = weighted_sample(weights, rng)
        reason = popular_reason(t, filt)
        if reason:
            rejected[reason] += 1
        elif t in tickets:
            rejected["duplikat"] += 1
        else:
            tickets.append(t)
    return tickets, {"percobaan": tries, "ditolak": dict(rejected)}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--decision", help="decision.json dari agents.py")
    ap.add_argument("--k", type=int, default=2)
    a = ap.parse_args()
    weights, filt, k = {}, DEFAULT_FILTER, a.k
    if a.decision:
        d = json.load(open(a.decision, encoding="utf-8"))
        weights, filt, k = d.get("bobot", {}), d.get("filter", DEFAULT_FILTER), d["jumlah_tiket"]
    tickets, stats = draw_tickets(k, weights, filt)
    for i, t in enumerate(tickets, 1):
        print(f"{i}) " + " ".join(f"{n:02d}" for n in t))
    print(f"({stats['percobaan']} percobaan, ditolak: {stats['ditolak'] or 'tidak ada'})")


if __name__ == "__main__":
    main()
