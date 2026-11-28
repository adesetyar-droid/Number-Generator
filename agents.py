#!/usr/bin/env python3
"""Langkah 4: debat empat agent LLM (DeepSeek + Gemini), lalu keputusan yang dijaga kode.

Pemakaian:
    pip install openai google-genai
    export DEEPSEEK_API_KEY=...
    export GEMINI_API_KEY=...
    python agents.py --budget-left 24
    python agents.py                        # default: DeepSeek untuk semua agent
    python agents.py --single both          # dibagi DeepSeek + Gemini (+ fallback)
    python agents.py --dry-run              # cetak prompt saja, tanpa memanggil API

Default: semua agent dijawab DeepSeek. Dengan --single both, Pencari Pola dan Anti-split dijawab
DeepSeek dan Skeptis serta Pemutus dijawab Gemini (keluarga model berbeda); kalau satu penyedia
gagal, agent yang sama dialihkan ke penyedia lain (jika kuncinya ada).
Catatan: Gemini API tidak tersedia di semua wilayah; cek dulu sebelum memakainya.
Nama model bisa diganti: MARKSIX_DEEPSEEK_MODEL, MARKSIX_GEMINI_MODEL.

Masukan : features.json (features.py) dan patterns.json (patterns.py)
Keluaran: decision.json -> bobot, jumlah tiket, filter, penjelasan, catatan pagar pengaman.

Prinsip: LLM hanya memberi bobot dan pengaturan. Angka tiket dipilih kode (draw.py).
Pagar pengaman di apply_guard() memastikan LLM tidak bisa menyuntikkan bobot tanpa dasar.
"""
import argparse
import json
import os
import re
from datetime import datetime, timezone

import prompts

W_MIN, W_MAX = 0.8, 1.25
MAX_TICKETS = 3
DEFAULT_FILTER = {"hindari_semua_di_bawah_32": True, "maks_kelipatan_5": 2,
                  "hindari_berurutan_3": True, "hindari_deret_aritmetika_4": True}


# ---------- penyedia LLM (tiap kelas: dipanggil dengan (system, user) -> teks) ----------
class DeepSeekLLM:
    name = "deepseek"

    def __init__(self, model=None):
        from openai import OpenAI          # DeepSeek memakai API yang kompatibel dengan OpenAI
        self.client = OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"],
                             base_url="https://api.deepseek.com")
        self.model = model or os.environ.get("MARKSIX_DEEPSEEK_MODEL", "deepseek-chat")

    def __call__(self, system, user, max_tokens=2000):
        r = self.client.chat.completions.create(
            model=self.model, max_tokens=max_tokens, temperature=0.3,
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}])
        return r.choices[0].message.content or ""


class GeminiLLM:
    name = "gemini"

    def __init__(self, model=None):
        from google import genai           # SDK google-genai; kunci dibaca dari GEMINI_API_KEY
        self.client = genai.Client()
        self.model = model or os.environ.get("MARKSIX_GEMINI_MODEL", "gemini-3.1-flash-lite")

    def __call__(self, system, user, max_tokens=4000):
        r = self.client.models.generate_content(
            model=self.model, contents=user,
            config={"system_instruction": system,
                    "response_mime_type": "application/json",
                    "max_output_tokens": max_tokens})
        return r.text or ""


class WithFallback:
    """Coba penyedia utama; kalau error, pakai cadangan (jika ada)."""

    def __init__(self, primary, backup=None):
        self.primary, self.backup, self.used = primary, backup, primary.name

    def __call__(self, system, user):
        try:
            self.used = self.primary.name
            return self.primary(system, user)
        except Exception:
            if self.backup is None:
                raise
            self.used = self.backup.name
            return self.backup(system, user)


FACTORIES = {"deepseek": DeepSeekLLM, "gemini": GeminiLLM}
DEFAULT_ROUTE = {"pencari": "deepseek", "skeptis": "gemini",
                 "antisplit": "deepseek", "pemutus": "gemini"}


def make_llms(route=None, fallback=True):
    """Bangun satu pemanggil LLM per agent sesuai pembagian penyedia."""
    route = {**DEFAULT_ROUTE, **(route or {})}
    cache = {}

    def get(name):
        if name not in cache:
            cache[name] = FACTORIES[name]()
        return cache[name]

    llms = {}
    for agent, prov in route.items():
        if prov not in FACTORIES:
            raise SystemExit(f"Penyedia tidak dikenal: {prov} (pilih: {', '.join(FACTORIES)})")
        try:
            primary = get(prov)
        except KeyError as e:
            raise SystemExit(f"Kunci API belum diatur untuk {prov}: variabel {e} tidak ada.")
        except ImportError:
            raise SystemExit("Library belum terpasang. Jalankan: python -m pip install openai google-genai")
        except Exception as e:                  # mis. kunci Gemini belum diatur
            raise SystemExit(f"Gagal menyiapkan penyedia {prov}: {e}")
        backup = None
        if fallback:
            other = next(n for n in FACTORIES if n != prov)
            try:
                backup = get(other)
            except Exception:
                backup = None
        llms[agent] = WithFallback(primary, backup)
    return llms


def llms_from_choice(choice="deepseek", fallback=True):
    """choice: 'deepseek', 'gemini' (satu penyedia untuk semua agent) atau 'both' (dibagi + fallback)."""
    if choice == "both":
        return make_llms(None, fallback=fallback)
    return make_llms({k: choice for k in DEFAULT_ROUTE}, fallback=False)


# ---------- ringkasan untuk agent ----------
def build_digest(features, patterns):
    zs = sorted((r["windows"][w]["z"], r["number"], int(w))
                for r in features["numbers"] for w in r["windows"])

    def pick(rows):
        return [{"angka": n, "jendela": w, "z": z} for z, n, w in rows]

    ds = features.get("draw_stats", {})
    keep = ("odd_count_share_recent", "odd_count_theory", "sum_recent_mean_sd",
            "sum_theory_mean_sd", "all_le31_share_all")
    return {
        "meta": features["meta"],
        "z_tertinggi": pick(zs[::-1][:5]),
        "z_terendah": pick(zs[:5]),
        "draw_stats": {k: ds[k] for k in keep if k in ds},
        "uji_pola": {
            "n_hipotesis": patterns.get("n_hipotesis"),
            "p_di_bawah_005_diharapkan_karena_kebetulan":
                patterns.get("diharapkan_p_di_bawah_005_karena_kebetulan"),
            "p_di_bawah_005_nyata": patterns.get("p_di_bawah_005_nyata"),
            "temuan_terkonfirmasi": [
                {k: f[k] for k in ("hipotesis", "key", "sign", "q_bh") if k in f}
                for f in patterns.get("temuan_terkonfirmasi", [])],
            "lolos_tapi_tidak_terulang": [
                f["hipotesis"] for f in patterns.get("temuan_tidak_terkonfirmasi", [])[:5]],
            "paling_menonjol_tapi_tidak_lolos":
                patterns.get("paling_menonjol_tapi_tidak_lolos", [])[:3],
        },
    }


# ---------- panggil agent + parse JSON ----------
def extract_json(text):
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", t, re.S)
        if not m:
            raise
        return json.loads(m.group(0))


def ask(llm, system, payload):
    user = json.dumps(payload, ensure_ascii=False)
    last = None
    for attempt in range(2):
        try:
            text = llm(system, user if attempt == 0 else
                       user + "\n\nBalasan sebelumnya bukan JSON valid. Balas dengan JSON saja.")
        except Exception as e:                      # error jaringan, kunci, kuota, dll.
            last = f"API: {type(e).__name__}: {e}"
            continue
        try:
            return extract_json(text)
        except (json.JSONDecodeError, TypeError) as e:
            last = f"JSON tidak valid: {e}"
    return {"_error": last}


def run_debate(llms, digest, budget, mode):
    def pick(name):
        return llms[name] if isinstance(llms, dict) else llms

    out = {"pencari": ask(pick("pencari"), prompts.PENCARI, {"digest": digest})}
    out["skeptis"] = ask(pick("skeptis"), prompts.SKEPTIS,
                         {"digest": digest, "pencari": out["pencari"]})
    out["antisplit"] = ask(pick("antisplit"), prompts.ANTISPLIT, {"digest": digest})
    out["pemutus"] = ask(pick("pemutus"), prompts.PEMUTUS, {
        "digest": digest, "pencari": out["pencari"], "skeptis": out["skeptis"],
        "antisplit": out["antisplit"], "anggaran": budget, "mode": mode})
    return out


# ---------- pagar pengaman (kode, bukan LLM) ----------
def clean_filter(raw):
    f = dict(DEFAULT_FILTER)
    if isinstance(raw, dict):
        for k in ("hindari_semua_di_bawah_32", "hindari_berurutan_3", "hindari_deret_aritmetika_4"):
            if isinstance(raw.get(k), bool):
                f[k] = raw[k]
        try:
            f["maks_kelipatan_5"] = min(max(int(raw.get("maks_kelipatan_5", 2)), 0), 6)
        except (TypeError, ValueError):
            pass
    return f


def apply_guard(pemutus, patterns, budget, mode):
    notes = []
    if not isinstance(pemutus, dict) or "_error" in pemutus:
        notes.append("Pemutus gagal menjawab; memakai keputusan netral.")
        pemutus = {}
    allowed = {}
    for f in patterns.get("temuan_terkonfirmasi", []):
        key = f.get("key")
        if key and key[0] == "num":
            allowed[int(key[1])] = f.get("sign", 0)

    weights = {}
    raw_w = pemutus.get("bobot", {})
    for n_str, w in (raw_w.items() if isinstance(raw_w, dict) else []):
        try:
            n, w = int(n_str), float(w)
        except (TypeError, ValueError):
            continue
        if not 1 <= n <= 49:
            continue
        w = min(max(w, W_MIN), W_MAX)
        if mode == "strict":
            if n not in allowed:
                notes.append(f"Bobot angka {n} dibuang: tidak ada temuan terkonfirmasi.")
                continue
            if (w - 1) * allowed[n] < 0:
                notes.append(f"Bobot angka {n} dibuang: arahnya berlawanan dengan temuan.")
                continue
        if w != 1.0:
            weights[n] = round(w, 3)

    cap = min(MAX_TICKETS, int(budget.get("maks_per_undian", MAX_TICKETS)),
              int(budget.get("sisa_entri", 0)))
    try:
        k = int(pemutus.get("jumlah_tiket", 2))
    except (TypeError, ValueError):
        k = 2
    k = max(0, min(k, cap))

    expl = pemutus.get("penjelasan", [])
    expl = [str(x) for x in expl][:4] if isinstance(expl, list) else []
    if mode == "free" and weights:
        expl.append("Catatan: bobot mode bebas ini tidak punya dasar statistik, hanya gaya memilih.")
    return {
        "mode": mode, "jumlah_tiket": k, "bobot": {str(n): w for n, w in weights.items()},
        "filter": clean_filter(pemutus.get("filter")), "penjelasan": expl,
        "keyakinan_ada_pola": pemutus.get("keyakinan_ada_pola", "tidak ada"),
        "catatan_pagar": notes,
    }


def decide(llms, features, patterns, budget, mode="strict"):
    digest = build_digest(features, patterns)
    debate = run_debate(llms, digest, budget, mode)
    decision = apply_guard(debate["pemutus"], patterns, budget, mode)
    for agent, out in debate.items():
        if isinstance(out, dict) and "_error" in out:
            decision["catatan_pagar"].append(f"Agent {agent} gagal: {out['_error']}")
    decision["debat"] = debate
    decision["dibuat"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return decision


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--features", default="features.json")
    ap.add_argument("--patterns", default="patterns.json")
    ap.add_argument("--out", default="decision.json")
    ap.add_argument("--mode", choices=["strict", "free"], default="strict")
    ap.add_argument("--budget-left", type=int, default=30, help="sisa entri bulan ini")
    ap.add_argument("--max-per-draw", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true", help="cetak prompt, tanpa API")
    ap.add_argument("--single", choices=list(FACTORIES) + ["both"], default="deepseek",
                    help="penyedia untuk semua agent (default deepseek); 'both' = dibagi DeepSeek+Gemini")
    ap.add_argument("--route", help="mis. pencari=gemini,skeptis=deepseek (menimpa default)")
    ap.add_argument("--no-fallback", action="store_true", help="matikan pengalihan ke penyedia lain")
    a = ap.parse_args()

    features = json.load(open(a.features, encoding="utf-8"))
    patterns = json.load(open(a.patterns, encoding="utf-8"))
    budget = {"sisa_entri": a.budget_left, "maks_per_undian": a.max_per_draw}

    if a.dry_run:
        digest = build_digest(features, patterns)
        print("=== PROMPT PENCARI POLA ===\n" + prompts.PENCARI)
        print("=== MASUKAN ===\n" + json.dumps({"digest": digest}, ensure_ascii=False, indent=2))
        return

    if a.route:
        route = {k: (DEFAULT_ROUTE[k] if a.single == "both" else a.single) for k in DEFAULT_ROUTE}
        route.update(dict(x.split("=", 1) for x in a.route.split(",")))
        llms = make_llms(route, fallback=(a.single == "both" and not a.no_fallback))
    else:
        llms = llms_from_choice(a.single, fallback=not a.no_fallback)
    decision = decide(llms, features, patterns, budget, a.mode)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(decision, f, ensure_ascii=False, indent=2)
    print(f"Keyakinan ada pola: {decision['keyakinan_ada_pola']}")
    print(f"Jumlah tiket: {decision['jumlah_tiket']}, bobot: {decision['bobot'] or 'semua 1.0'}")
    for line in decision["penjelasan"]:
        print(f"  - {line}")
    for n in decision["catatan_pagar"]:
        print(f"  [pagar] {n}")
    print("Penyedia dipakai: " + ", ".join(f"{k}={v.used}" for k, v in llms.items()))
    print(f"Ditulis ke {a.out}")


if __name__ == "__main__":
    main()
