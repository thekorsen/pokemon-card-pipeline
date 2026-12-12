"""One-month price forecast from TCGplayer's yearly sales history (52 weekly buckets per printing x
condition x language), with guards for thin data, outlier/bulk sales and hype spikes.

Backtest (Nov 2026, ~700 cards, forecasting 4/8/12 hidden weeks): on cards over $5 the confidence-
blended forecast cut mean error from ~14% to ~13% vs the 90-day median; median error was unchanged and
the momentum share (PHI 0 to 0.5) barely mattered, so most of the gain is from weighting recent sales.
Settings below were tuned on the 8/12-week windows and checked on the 4-week one.

Usage:
  uv run trend.py --backtest          hide the last 4 weeks (and 8, 12), forecast them, compare with naive
  uv run trend.py --show S026-05      print one card's series, trendlines and forecast

Method (per card, in the card's own condition):
  1. Every weekly bucket with sales becomes a point: mid of low/high sale price, converted to the card's
     condition (per-card condition ratios when both conditions sold, else CONDITION_MULT), weighted by
     number of transactions (not copies, so one buyer taking 20 copies counts once).
  2. Outliers more than OUTLIER_MADS robust deviations off a first-pass trendline are dropped.
  3. Theil-Sen slope (weighted median of pairwise slopes, in log price) over 12 months and 3 months.
  4. Level = weighted median of the last LEVEL_WEEKS of sales; forecast = level x exp(PHI x slope x
     weeks ahead), weeks ahead counted from the level's average age so the lag is undone.
  5. Confidence = n/(n+N_HALF) x 1/(1+(sigma/SIGMA_REF)^2): many sales and a tidy line -> near 1.
  Guards: no trend without MIN_SALES_12M sales in MIN_WEEKS_12M separate weeks (3-month slope needs
  MIN_SALES_3M in 2+ weeks); a level far above the yearly median while the 3-month slope outruns the
  12-month one is a spike, forecast to revert part-way instead of extrapolated.
"""
import argparse
import csv
import datetime as dt
import math
import re
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor

import price

COND_CODE = {"Near Mint": "NM", "Lightly Played": "LP", "Moderately Played": "MP", "Heavily Played": "HP",
             "Damaged": "DMG"}
POOL_WORSE = False      # worse-condition sales scaled *up* proved unreliable (ratios drift as prices move)
MIN_SALES_12M = 8       # transactions in the window before any 12-month trend is trusted ...
MIN_WEEKS_12M = 5       # ... spread over at least this many separate weeks
MIN_SALES_3M = 4        # same for the 3-month slope (and at least 2 separate weeks)
LEVEL_WEEKS = 4         # current value = median of this many recent weeks of sales (13 if too few)
LEVEL_MIN_SALES = 4     # ... and at least this many sales (window widens to 8, then 13 weeks)
PHI = 0.0               # share of recent momentum carried forward: 0, since the 3- and 6-month backtests
                        # showed prices revert (projected risers mostly fell back)
W3 = 0.6                # weight of the 3-month slope in the blend (rest is the 12-month slope)
HORIZON = 4.33          # weeks ahead
OUTLIER_MADS = 3.5
N_HALF = 10             # sales at which data-confidence is 50%
SIGMA_REF = 0.30        # log-price scatter at which fit-confidence is 50%
SPIKE_LEVEL = 1.5       # level this many times the yearly median ...
SPIKE_SLOPE = 2.0       # ... with the 3-month slope this many times the 12-month one (and rising) = hype spike
SPIKE_REVERT = 0.25     # forecast a spike to give back this share of its gap to the yearly median


def wmedian(pairs):
    """Weighted median of (value, weight)."""
    pairs = sorted(p for p in pairs if p[1] > 0)
    if not pairs:
        return None
    half, acc = sum(w for _, w in pairs) / 2, 0
    for v, w in pairs:
        acc += w
        if acc >= half:
            return v


def theil_sen(pts):
    """Weighted Theil-Sen slope of log price per week. pts: (week, logp, weight)."""
    slopes = [((b[1] - a[1]) / (b[0] - a[0]), a[2] * b[2])
              for i, a in enumerate(pts) for b in pts[i + 1:] if b[0] != a[0]]
    s = wmedian(slopes)
    if s is None:
        return None, None
    icpt = wmedian([(p[1] - s * p[0], p[2]) for p in pts])
    return s, icpt


def series(history, variant, language, condition, cutoff=None):
    """Weekly sale points for one printing+language, in `condition` terms. Weeks are counted back from
    the newest bucket (0) or from `cutoff` weeks ago (buckets at/after the cutoff are left out)."""
    skus = [s for s in history if s["variant"] == variant and (not language or s["language"] == language)]
    dates = sorted({b["bucketStartDate"] for s in skus for b in s["buckets"]})
    if not dates:
        return []
    newest = dt.date.fromisoformat(dates[-1][:10])
    raw = []     # (week, cond, price, tx)
    for s in skus:
        c = COND_CODE.get(s["condition"])
        if not c or (not POOL_WORSE and price.CONDITION_RANK[c] > price.CONDITION_RANK[condition]):
            continue
        for b in s["buckets"]:
            tx = int(b.get("transactionCount") or 0) or int(b.get("quantitySold") or 0)
            if not tx or not float(b["highSalePrice"] or 0) or not float(b["lowSalePrice"] or 0):
                continue
            wk = -(newest - dt.date.fromisoformat(b["bucketStartDate"][:10])).days / 7
            if cutoff is not None:
                if wk > -cutoff - 1e-9:
                    continue
                wk += cutoff
            raw.append((wk, c, (float(b["lowSalePrice"]) + float(b["highSalePrice"])) / 2, tx))
    # Per-card condition ratio vs the target condition where both sold (median price ratio), else default.
    med = {c: wmedian([(p, t) for _, cc, p, t in raw if cc == c]) for c in {r[1] for r in raw}}
    cnt = {c: sum(t for _, cc, _, t in raw if cc == c) for c in med}
    tgt = med.get(condition) if cnt.get(condition, 0) >= 3 else None

    def ratio(c):
        if c == condition:
            return 1.0
        default = price.CONDITION_MULT[condition] / price.CONDITION_MULT[c]
        if tgt and cnt[c] >= 3 and med[c]:
            return min(max(tgt / med[c], default / 2), default * 2)    # trust the card's own ratio, within reason
        return default
    return sorted((wk, math.log(p * ratio(c)), t) for wk, c, p, t in raw if p > 0)


def fit(pts):
    """Trendlines, level and one-month forecast from series() points (newest week = 0)."""
    out = {"n12": sum(p[2] for p in pts), "weeks12": len({round(p[0]) for p in pts})}
    if not pts:
        return out
    # Outliers: robust deviation from a first-pass line (or the median if the line can't be fitted).
    s, b = theil_sen(pts) if out["weeks12"] >= 3 else (0.0, wmedian([(p[1], p[2]) for p in pts]))
    s = s or 0.0
    res = [p[1] - (s * p[0] + b) for p in pts]
    mad = statistics.median(abs(r) for r in res) * 1.4826
    keep = [p for p, r in zip(pts, res) if abs(r) <= OUTLIER_MADS * max(mad, 0.15)]
    out["dropped"] = len(pts) - len(keep)
    out["kept"] = keep
    pts = keep
    out["n12"], out["weeks12"] = sum(p[2] for p in pts), len({round(p[0]) for p in pts})
    out["median12"] = math.exp(wmedian([(p[1], p[2]) for p in pts]))
    for weeks in (LEVEL_WEEKS, 8, 13):          # widen the window until it holds LEVEL_MIN_SALES sales
        recent = [p for p in pts if p[0] > -weeks]
        if sum(p[2] for p in recent) >= LEVEL_MIN_SALES:
            break
    if not recent:
        return out
    out["level"] = math.exp(wmedian([(p[1], p[2]) for p in recent]))
    last13 = [(math.exp(p[1]), p[2]) for p in pts if p[0] > -13]
    out["median13"] = wmedian(last13) if sum(t for _, t in last13) >= 3 else out["median12"]
    out["high13"] = max(math.exp(p[1]) for p in pts if p[0] > -13) if any(p[0] > -13 for p in pts) else None
    age = -sum(p[0] * p[2] for p in recent) / sum(p[2] for p in recent)
    p3 = [p for p in pts if p[0] > -13]
    slope12 = slope3 = None
    if out["n12"] >= MIN_SALES_12M and out["weeks12"] >= MIN_WEEKS_12M:
        slope12, icpt = theil_sen(pts)
        out["sigma"] = statistics.pstdev([p[1] - (slope12 * p[0] + icpt) for p in pts])
    if sum(p[2] for p in p3) >= MIN_SALES_3M and len({round(p[0]) for p in p3}) >= 2:
        slope3, _ = theil_sen(p3)
    out["slope12"], out["slope3"] = slope12, slope3
    if slope12 is None:
        out["forecast"], out["confidence"], out["why"] = out["level"], 0.0, "too few sales for a trend"
        return out
    blend = slope12 if slope3 is None else W3 * slope3 + (1 - W3) * slope12
    out["confidence"] = round(out["n12"] / (out["n12"] + N_HALF) / (1 + (out["sigma"] / SIGMA_REF) ** 2), 2)
    if (out["level"] > SPIKE_LEVEL * out["median12"] and slope3 is not None and slope3 > 0
            and slope3 > SPIKE_SLOPE * max(slope12, 0)):
        out["forecast"] = out["level"] * (out["median12"] / out["level"]) ** SPIKE_REVERT
        out["why"] = "spike: forecast to give back part of the jump"
    else:
        out["forecast"] = out["level"] * math.exp(PHI * blend * (HORIZON + age))
        out["why"] = f"trend {math.expm1(blend * HORIZON):+.0%}/month (3m {_pm(slope3)}, 12m {_pm(slope12)})"
    out["monthly"] = math.expm1(blend * HORIZON)
    return out


def _pm(s):
    return "n/a" if s is None else f"{math.expm1(s * HORIZON):+.0%}"


# ---------------------------------------------------------------- backtest

def card_keys():
    """(product, variant, language, condition, ids) for every priced inventory card with a TCGplayer match."""
    inv = {r["id"]: r for r in csv.DictReader(open(price.ROOT / "inventory.csv"))}
    keys = {}
    for p in csv.DictReader(open(price.ROOT / "prices.csv")):
        m = re.search(r"/product/(\d+)", p["tcg_url"] or "")
        r = inv[p["id"]]
        if not (m and p["tcg_subtype"]) or r["condition"] not in price.CONDITION_RANK:
            continue
        k = (int(m[1]), p["tcg_subtype"], price.LISTING_LANG.get(r["language"]), r["condition"])
        keys.setdefault(k, []).append(p["id"])
    return keys


def actual(history, variant, language, condition, cutoff):
    """Weighted median sale (in `condition` terms) in the `cutoff` weeks that were hidden."""
    pts = series(history, variant, language, condition)
    held = [(math.exp(lp), t) for wk, lp, t in pts if wk > -cutoff - 1e-9]
    return wmedian(held), sum(t for _, t in held)


def backtest():
    keys = card_keys()
    with ThreadPoolExecutor(4) as pool:
        hist = dict(zip({k[0] for k in keys}, pool.map(lambda pid: price.tcg_history(pid, "annual"),
                                                      {k[0] for k in keys})))
    rows = []
    for cutoff in (4, 8, 12):
        for k in keys:
            pid, variant, lang, cond = k
            truth, n_held = actual(hist[pid], variant, lang, cond, cutoff)
            if not truth:
                continue
            pts = series(hist[pid], variant, lang, cond, cutoff=cutoff)
            f = fit(pts)
            if "level" not in f:
                continue
            # Naive = what price.py uses today: median of the last 90 days (else the year), same condition-or-better
            # pooling aside; here: plain weighted median of the last 13 weeks of the series, else the year.
            last13 = [(math.exp(p[1]), p[2]) for p in pts if p[0] > -13]
            naive = wmedian(last13) if sum(t for _, t in last13) >= price.HISTORY_MIN_SALES else \
                wmedian([(math.exp(p[1]), p[2]) for p in pts])
            blended = naive * (f["forecast"] / naive) ** f.get("confidence", 0)
            rows.append({"cutoff": cutoff, "key": k, "truth": truth, "n_held": n_held, "naive": naive,
                         "level": f["level"], "forecast": f["forecast"], "blended": blended,
                         "conf": f.get("confidence", 0), "monthly": f.get("monthly"), "why": f.get("why", "")})
    err = lambda r, m: abs(math.log(r[m] / r["truth"]))

    def report(label, sub):
        if not sub:
            return
        print(f"\n{label}: {len(sub)} forecasts")
        for m in ("naive", "level", "forecast", "blended"):
            e = sorted(err(r, m) for r in sub)
            print(f"  {m:9} median error {math.expm1(statistics.median(e)):6.1%}   "
                  f"mean {math.expm1(statistics.mean(e)):6.1%}   "
                  f"wins vs naive {sum(err(r, m) < err(r, 'naive') for r in sub) / len(sub):5.0%}")
    report("All cards with a sale in the hidden weeks", rows)
    report("Trend usable (confidence >= 0.3)", [r for r in rows if r["conf"] >= 0.3])
    report("Strong movers (|trend| >= 10%/month, confidence >= 0.3)",
           [r for r in rows if r["conf"] >= 0.3 and r["monthly"] is not None and abs(r["monthly"]) >= 0.10])
    report("Cards >= $5", [r for r in rows if r["naive"] >= 5])
    report("Spikes", [r for r in rows if r["why"].startswith("spike")])
    return rows


def show(card_id):
    keys = card_keys()
    k = next(k for k, ids in keys.items() if card_id in ids)
    pts = series(price.tcg_history(k[0], "annual"), *k[1:])
    for wk, lp, t in pts:
        print(f"  week {wk:6.1f}  ${math.exp(lp):8.2f}  x{t}")
    print(k, {a: (round(b, 4) if isinstance(b, float) else b) for a, b in fit(pts).items()})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--backtest", action="store_true")
    ap.add_argument("--show")
    a = ap.parse_args()
    if a.backtest:
        backtest()
    elif a.show:
        show(a.show)
    else:
        ap.print_help()
        sys.exit(1)
