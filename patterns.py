#!/usr/bin/env python3
"""Langkah 3: uji pola dengan koreksi multiple testing dan konfirmasi data baru.

Pemakaian:
    python patterns.py run          # data asli -> patterns.json
    python patterns.py null         # kalibrasi: pipeline di data acak (harus ~0 temuan)
    python patterns.py control      # kontrol positif: bias yang sengaja ditanam
    python patterns.py strategies   # tiket 'panas/dingin/overdue' vs acak (walk-forward)

Alur 'run':
  1. Undian dibagi dua: data penemuan (lama) dan data konfirmasi (400 undian terakhir).
  2. Ribuan hipotesis diuji di data penemuan. Koreksi Benjamini-Hochberg (FDR 5%).
  3. Hanya temuan yang lolos DAN terulang (arah sama, p<0.05) di data konfirmasi
     yang dianggap pola. Daftar kosong adalah hasil sah dan yang paling mungkin.
"""
import argparse
import json
import random
import sqlite3
from collections import Counter, deque
from datetime import datetime, timezone
from itertools import combinations
from math import comb, erfc, exp, lgamma, log, sqrt

from features import load_draws

POOL, PICK = 49, 6
P_NUM = PICK / POOL
P_PAIR = PICK * (PICK - 1) / (POOL * (POOL - 1))
P_LE31 = comb(31, PICK) / comb(POOL, PICK)
HOLDOUT = 400            # undian terakhir untuk konfirmasi
GAP_T = 14               # 'absen lama' = tidak muncul >= 14 undian (2x rata-rata teoretis)
ALPHA = 0.05


# ---------- statistik dasar ----------
def binom_p(k, n, p):
    """p-value dua sisi uji binomial (pendekatan normal bila n cukup besar)."""
    if n == 0:
        return 1.0
    mu, var = n * p, n * p * (1 - p)
    if mu >= 10 and n * (1 - p) >= 10:
        z = max(abs(k - mu) - 0.5, 0) / sqrt(var)
        return min(1.0, erfc(z / sqrt(2)))
    lp, lq = log(p), log(1 - p)
    lg = lgamma(n + 1)

    def lpmf(i):
        return lg - lgamma(i + 1) - lgamma(n - i + 1) + i * lp + (n - i) * lq

    ref = lpmf(k)
    total = 0.0
    for i in range(n + 1):
        v = lpmf(i)
        if v <= ref + 1e-9:
            total += exp(v)
    return min(1.0, total)


def mean_p(mean_obs, n, mu, var):
    """p-value dua sisi uji-z untuk rata-rata dengan mean dan varians teoretis diketahui."""
    if n < 2:
        return 1.0
    z = (mean_obs - mu) / sqrt(var / n)
    return min(1.0, erfc(abs(z) / sqrt(2)))


def hyper_var(k, K, N):
    return k * (K / N) * (1 - K / N) * (N - k) / (N - 1)


def bh_q(pvals):
    """Nilai q Benjamini-Hochberg untuk dict {kunci: p}."""
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    m, q, prev = len(items), {}, 1.0
    for rank in range(m, 0, -1):
        key, p = items[rank - 1]
        prev = min(prev, p * m / rank)
        q[key] = prev
    return q


# ---------- hitung statistik mentah sekali jalan ----------
def compute_stats(draws):
    S = {"n": len(draws), "num": Counter(), "pair": Counter(),
         "ov_cond": Counter(), "ov_hit": Counter(),
         "odd": 0, "low": 0, "sum": 0, "le31": 0, "rep": 0, "n_rep": 0}
    last, prev = {}, None
    for i, d in enumerate(draws):
        m = d["main"]
        ms = set(m)
        for n in range(1, POOL + 1):
            if n in last and i - last[n] - 1 >= GAP_T:
                S["ov_cond"][n] += 1
                if n in ms:
                    S["ov_hit"][n] += 1
        for n in m:
            S["num"][n] += 1
            last[n] = i
        S["pair"].update(combinations(m, 2))
        S["odd"] += sum(1 for n in m if n % 2)
        S["low"] += sum(1 for n in m if n <= 24)
        S["sum"] += sum(m)
        S["le31"] += 1 if all(n <= 31 for n in m) else 0
        if prev is not None:
            S["rep"] += len(ms & prev)
            S["n_rep"] += 1
        prev = ms
    return S


def all_keys():
    keys = [("num", n) for n in range(1, POOL + 1)]
    keys += [("overdue", n) for n in range(1, POOL + 1)]
    keys += [("pair", a, b) for a, b in combinations(range(1, POOL + 1), 2)]
    keys += [("odd",), ("low",), ("sum",), ("le31",), ("repeat",)]
    return keys


def test(S, key):
    """Hitung (obs, exp, p, sign) untuk satu hipotesis."""
    n, kind = S["n"], key[0]
    if kind == "num":
        obs, exp_ = S["num"][key[1]], n * P_NUM
        p = binom_p(obs, n, P_NUM)
    elif kind == "overdue":
        c = S["ov_cond"][key[1]]
        obs, exp_ = S["ov_hit"][key[1]], c * P_NUM
        p = binom_p(obs, c, P_NUM)
    elif kind == "pair":
        obs, exp_ = S["pair"].get((key[1], key[2]), 0), n * P_PAIR
        p = binom_p(obs, n, P_PAIR)
    elif kind == "le31":
        obs, exp_ = S["le31"], n * P_LE31
        p = binom_p(obs, n, P_LE31)
    else:
        if kind == "odd":
            tot, cnt, mu, var = S["odd"], n, PICK * 25 / POOL, hyper_var(PICK, 25, POOL)
        elif kind == "low":
            tot, cnt, mu, var = S["low"], n, PICK * 24 / POOL, hyper_var(PICK, 24, POOL)
        elif kind == "sum":
            tot, cnt, mu = S["sum"], n, 150.0
            var = PICK * ((POOL ** 2 - 1) / 12) * (POOL - PICK) / (POOL - 1)
        else:  # repeat
            tot, cnt, mu = S["rep"], S["n_rep"], PICK * PICK / POOL
            var = hyper_var(PICK, PICK, POOL)
        obs = tot / cnt if cnt else 0.0
        exp_ = mu
        p = mean_p(obs, cnt, mu, var) if cnt else 1.0
    sign = 1 if obs > exp_ else (-1 if obs < exp_ else 0)
    return {"key": key, "obs": obs, "exp": exp_, "p": p, "sign": sign}


def describe(r):
    k, o, e = r["key"], r["obs"], r["exp"]
    if k[0] == "num":
        return f"angka {k[1]} muncul {o} kali (diharapkan {e:.1f})"
    if k[0] == "overdue":
        return f"angka {k[1]} setelah absen >= {GAP_T} undian: muncul {o} kali (diharapkan {e:.1f})"
    if k[0] == "pair":
        return f"pasangan {k[1]}-{k[2]} muncul {o} kali (diharapkan {e:.1f})"
    if k[0] == "le31":
        return f"tiket dengan semua angka <= 31: {o} undian (diharapkan {e:.1f})"
    names = {"odd": "rata-rata jumlah angka ganjil", "low": "rata-rata jumlah angka 1-24",
             "sum": "rata-rata total jumlah 6 angka",
             "repeat": "rata-rata angka yang terulang dari undian sebelumnya"}
    return f"{names[k[0]]}: {o:.3f} (teori {e:.3f})"


# ---------- pipeline penemuan + konfirmasi ----------
def find_patterns(draws, holdout=HOLDOUT):
    disc, conf = draws[:-holdout], draws[-holdout:]
    Sd, Sc = compute_stats(disc), compute_stats(conf)
    keys = all_keys()
    res = {k: test(Sd, k) for k in keys}
    q = bh_q({k: r["p"] for k, r in res.items()})
    m = len(keys)
    discoveries = []
    for k in keys:
        if q[k] < ALPHA:
            r, c = res[k], test(Sc, k)
            same = c["sign"] == r["sign"] and c["sign"] != 0
            p1 = c["p"] / 2 if same else 1 - c["p"] / 2
            discoveries.append({
                "key": list(k), "sign": r["sign"], "obs": r["obs"], "exp": r["exp"],
                "hipotesis": describe(r), "p_penemuan": r["p"], "q_bh": q[k],
                "bonferroni_lolos": r["p"] * m < ALPHA,
                "konfirmasi": describe(c), "p_konfirmasi_satu_sisi": p1,
                "terkonfirmasi": bool(same and p1 < ALPHA)})
    near = sorted(keys, key=lambda k: res[k]["p"])[:5]
    return {
        "n_draws": len(draws), "n_penemuan": len(disc), "n_konfirmasi": len(conf),
        "n_hipotesis": m,
        "diharapkan_p_di_bawah_005_karena_kebetulan": round(m * 0.05, 1),
        "p_di_bawah_005_nyata": sum(1 for r in res.values() if r["p"] < 0.05),
        "temuan_terkonfirmasi": [d for d in discoveries if d["terkonfirmasi"]],
        "temuan_tidak_terkonfirmasi": [d for d in discoveries if not d["terkonfirmasi"]],
        "paling_menonjol_tapi_tidak_lolos": [
            {"hipotesis": describe(res[k]), "p": res[k]["p"], "q_bh": q[k]} for k in near],
    }


def synthetic_draws(n, rng, weights=None):
    out = []
    for i in range(n):
        if weights is None:
            s = rng.sample(range(1, POOL + 1), PICK + 1)
        else:
            s = []
            while len(s) < PICK + 1:
                x = rng.choices(range(1, POOL + 1), weights=weights)[0]
                if x not in s:
                    s.append(x)
        out.append({"id": f"S/{i}", "date": f"d{i:05d}", "main": sorted(s[:PICK]), "extra": s[PICK]})
    return out


# ---------- strategi walk-forward ----------
def p_at_least(k0):
    return sum(comb(PICK, k) * comb(POOL - PICK, PICK - k) for k in range(k0, PICK + 1)) / comb(POOL, PICK)


def strategies_walkforward(draws, test_n=1000, seed=1):
    rng = random.Random(seed)
    N = len(draws)
    test_n = min(test_n, N // 2)
    start = N - test_n
    cnt = {100: [0] * 50, 365: [0] * 50}
    last = [-1] * 50
    names = ["hot100", "hot365", "cold100", "overdue", "random"]
    hits = {k: [] for k in names}
    for t, d in enumerate(draws):
        if t >= start:
            nums = range(1, POOL + 1)
            tickets = {
                "hot100": sorted(nums, key=lambda n: (-cnt[100][n], n))[:PICK],
                "hot365": sorted(nums, key=lambda n: (-cnt[365][n], n))[:PICK],
                "cold100": sorted(nums, key=lambda n: (cnt[100][n], n))[:PICK],
                "overdue": sorted(nums, key=lambda n: (last[n], n))[:PICK],
                "random": rng.sample(range(1, POOL + 1), PICK),
            }
            for k, tk in tickets.items():
                hits[k].append(len(set(tk) & set(d["main"])))
        for w in (100, 365):
            for n in d["main"]:
                cnt[w][n] += 1
            if t - w >= 0:
                for n in draws[t - w]["main"]:
                    cnt[w][n] -= 1
        for n in d["main"]:
            last[n] = t
    mu = PICK * PICK / POOL
    var = hyper_var(PICK, PICK, POOL)
    exp3 = p_at_least(3)
    rows = []
    for k in names:
        h = hits[k]
        mean = sum(h) / len(h)
        z = (mean - mu) / sqrt(var / len(h))
        rows.append({"strategi": k, "n_tiket": len(h), "rata_rata_cocok": round(mean, 3),
                     "acak_murni": round(mu, 3), "z": round(z, 2),
                     "cocok_3_atau_lebih": round(sum(1 for x in h if x >= 3) / len(h), 4),
                     "acak_murni_3_atau_lebih": round(exp3, 4)})
    return rows


# ---------- CLI ----------
def print_report(r):
    print(f"{r['n_draws']} undian: {r['n_penemuan']} untuk penemuan, "
          f"{r['n_konfirmasi']} untuk konfirmasi.")
    print(f"{r['n_hipotesis']} hipotesis diuji. Yang p < 0.05 secara nominal: "
          f"{r['p_di_bawah_005_nyata']} (kebetulan saja diharapkan ~"
          f"{r['diharapkan_p_di_bawah_005_karena_kebetulan']}).")
    tc, tn = r["temuan_terkonfirmasi"], r["temuan_tidak_terkonfirmasi"]
    print(f"Lolos koreksi di data penemuan: {len(tc) + len(tn)}. "
          f"Terkonfirmasi di data baru: {len(tc)}.")
    for d in tc[:8]:
        print(f"  POLA: {d['hipotesis']}  (q={d['q_bh']:.4f}, konfirmasi p={d['p_konfirmasi_satu_sisi']:.3f})")
    if len(tc) > 8:
        print(f"  ...dan {len(tc) - 8} temuan terkonfirmasi lainnya (lihat patterns.json)")
    for d in tn[:4]:
        print(f"  tidak terulang: {d['hipotesis']}  (q={d['q_bh']:.4f}, konfirmasi p={d['p_konfirmasi_satu_sisi']:.3f})")
    if len(tn) > 4:
        print(f"  ...dan {len(tn) - 4} yang tidak terulang lainnya")
    if not tc:
        print("Tidak ada pola yang layak. Itu hasil yang diharapkan untuk undian acak.")
        print("Paling menonjol (tapi tidak lolos koreksi):")
        for x in r["paling_menonjol_tapi_tidak_lolos"][:3]:
            print(f"  {x['hipotesis']}  p={x['p']:.4f}, q={x['q_bh']:.2f}")


def cmd_run(a):
    draws = load_draws(sqlite3.connect(a.db))
    if len(draws) < 1500:
        raise SystemExit(f"Data baru {len(draws)} undian. Jalankan backfill dulu (perlu >1500).")
    r = find_patterns(draws, a.holdout)
    r["dibuat"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=2)
    print_report(r)
    print(f"\nDitulis ke {a.out}")


def cmd_null(a):
    rng = random.Random(a.seed)
    disc = conf = runs_with = 0
    for _ in range(a.sims):
        r = find_patterns(synthetic_draws(a.n, rng), a.holdout)
        d = len(r["temuan_terkonfirmasi"]) + len(r["temuan_tidak_terkonfirmasi"])
        disc += d
        conf += len(r["temuan_terkonfirmasi"])
        runs_with += 1 if d else 0
    print(f"{a.sims} simulasi data acak murni ({a.n} undian tiap simulasi):")
    print(f"  simulasi dengan >=1 temuan di data penemuan: {runs_with}")
    print(f"  total temuan lolos koreksi: {disc}")
    print(f"  total temuan terkonfirmasi di data baru: {conf}")
    print("Harapan: terkonfirmasi ~0. Pipeline yang jujur tidak 'menemukan' pola di data acak.")


def cmd_control(a):
    rng = random.Random(a.seed)
    w = [1.0] * POOL
    w[6] = 1.6                 # angka 7 sengaja dibuat 1.6x lebih mungkin
    r = find_patterns(synthetic_draws(a.n, rng, w), a.holdout)
    print("Kontrol positif: angka 7 sengaja ditanam lebih sering muncul.")
    print_report(r)


def cmd_strategies(a):
    draws = load_draws(sqlite3.connect(a.db))
    rows = strategies_walkforward(draws, a.test_n)
    print(f"Walk-forward pada {rows[0]['n_tiket']} undian terakhir, 1 tiket per undian:")
    for x in rows:
        print(f"  {x['strategi']:8s} cocok rata-rata {x['rata_rata_cocok']:.3f} "
              f"(acak {x['acak_murni']:.3f}), z={x['z']:+.2f}; "
              f">=3 angka {x['cocok_3_atau_lebih'] * 100:.2f}% (acak {x['acak_murni_3_atau_lebih'] * 100:.2f}%)")
    print("|z| < 2 berarti tidak bisa dibedakan dari tiket acak.")
    print("Baris 'random' adalah tiket acak sungguhan sebagai pembanding. Kalau ia pun menyimpang,")
    print("itu ukuran besarnya kebisingan sampel ini, bukan tanda strategi lain berhasil.")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("run", cmd_run), ("null", cmd_null),
                     ("control", cmd_control), ("strategies", cmd_strategies)):
        p = sub.add_parser(name)
        p.add_argument("--db", default="marksix.db")
        p.add_argument("--out", default="patterns.json")
        p.add_argument("--holdout", type=int, default=HOLDOUT)
        p.add_argument("--sims", type=int, default=20)
        p.add_argument("--n", type=int, default=3600)
        p.add_argument("--seed", type=int, default=11)
        p.add_argument("--test-n", type=int, default=1000)
        p.set_defaults(fn=fn)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
