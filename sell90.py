"""Price each card to sell within about 13 weeks (price.py --sell90).

Model (a markdown / queue model, the way retailers clear stock by a date):
  demand   buyers per week for this printing, language and exact condition: transactions in the last
           13 weeks of TCGplayer's sales history (the last 52 when that's under 3), divided by weeks.
  queue    buyers mostly take the cheapest copy (price + shipping), so before ours sells, every cheaper
           comparable copy (same printing and language, our condition or better) has to go first, and
           competitors relist as they sell, so each copy ahead counts REFILL times. A
           share SHARE of the demand follows price order; the rest buys on seller reputation, Direct, etc.
  odds     buyers arrive as a Poisson stream at demand x SHARE; ours sells by week T if at least
           (copies ahead + 1) arrive: P = 1 - PoissonCDF(copies ahead; rate x T).
  price    the highest price just under a competitor's total that still sells with P >= TARGET by the
           deadline. T = 13 weeks minus the weeks the card has already been listed (at least MIN_WEEKS),
           so an unsold card is repriced more aggressively each run: that is the markdown schedule.

Guardrails:
  - Never above OVER_SOLD x the recent median sale in this condition: demand was measured at those prices,
    and buyers don't follow a listing far above them (TCGplayer listings far above sales sit unsold).
  - Never below FLOOR_SHARE x that median: when cheap copies are piled up ahead, we wait (flag
    "sell90-crowded") rather than dump; the shrinking deadline lowers the price over time anyway.
  - Spikes (trend.py: recent level far above the year's median, rising fast) get a SPIKE_WEEKS deadline:
    in the backtest, cards that had just jumped mostly fell back, so sell them while they're high.
  - Too little demand to reach TARGET even as the cheapest copy: price just under the cheapest and flag
    "sell90-slow" (a deeper cut doesn't help in this model; a lot or an auction might).
  - hold_cards.csv (id, note): cards you choose to wait on are listed at the top of the competitive range
    instead (max of just under the cheapest copy and OVER_SOLD x recent sales), with no deadline.
  Not validated yet: SHARE and the queue order can only be calibrated from our own sales once the store
  is live (compare predicted weeks-to-sell with actual).
"""
import csv
import datetime as dt
import math

import price
import trend

TARGET = 0.80         # chance of selling by the deadline
WEEKS = 13            # deadline from first listing (about 3 months)
MIN_WEEKS = 3         # an overdue card still gets this long at its new price
SPIKE_WEEKS = 6       # deadline for cards that just spiked
SHARE = 0.5           # share of buyers who take the cheapest copy (a new store has no reputation yet)
OUR_SHIP = 0.99       # what buyers pay us for shipping on orders of $5+
OVER_SOLD = 1.20      # price cap: recent median sale x this
FLOOR_SHARE = 0.70    # price floor: recent median sale x this
REFILL = 2.0          # competitors relist as copies sell: count each cheaper copy ahead of us this many times
EBAY_DEMAND_SHARE = 0.5  # eBay buyers aren't TCGplayer buyers: count half of eBay's sales as our demand
DEMAND_MIN_TX = 3     # fewer recent transactions than this: use the year's rate

HOLD = {r["id"]: r.get("note", "") for r in csv.DictReader(open(price.ROOT / "hold_cards.csv"))} \
    if (price.ROOT / "hold_cards.csv").exists() else {}


def _listed_since():
    f = price.ROOT / "tcgplayer_entered.csv"
    out = {}
    for e in csv.DictReader(open(f)) if f.exists() else []:
        for cid in e["card_ids"].split():
            out[cid] = dt.datetime.fromisoformat(e["saved_at"]).date()
    return out


LISTED = _listed_since()


def demand(hist, variant, language, condition):
    """Buyers per week for this exact condition, and the window it was measured over."""
    cond = {v: k for k, v in trend.COND_CODE.items()}[condition]
    tx = []
    for s in hist:
        if s["variant"] != variant or s["condition"] != cond or (language and s["language"] != language):
            continue
        dates = sorted(b["bucketStartDate"][:10] for b in s["buckets"])
        newest = dt.date.fromisoformat(dates[-1]) if dates else None
        for b in s["buckets"]:
            n = int(b.get("transactionCount") or 0) or int(b.get("quantitySold") or 0)
            if n:
                tx.append(((newest - dt.date.fromisoformat(b["bucketStartDate"][:10])).days / 7, n))
    recent = sum(n for age, n in tx if age < 13)
    if recent >= DEMAND_MIN_TX:
        return recent / 13, "13 weeks"
    return sum(n for _, n in tx) / 52, "52 weeks"


def p_sell(rate, ahead, weeks):
    """Chance at least ahead+1 buyers arrive in `weeks` at `rate` per week."""
    mu = rate * weeks
    term = cdf = math.exp(-mu)
    for k in range(1, int(ahead) + 1):
        term *= mu / k
        cdf += term
    return max(0.0, 1 - cdf)


def competitors(listings):
    """(total cost to the buyer minus our shipping, copies) for each visible competing listing, cheapest first.
    A listing at cost c beats ours unless our price is below c."""
    return sorted((l["price"] + l["shipping"] - OUR_SHIP, l.get("quantity", 1)) for l in listings)


def ahead_of(comp, total_listings, p):
    """Competing copies cheaper than (or tied with) price p. Past the visible listings, assume the rest
    are at least as many copies again (conservative)."""
    n = sum(q for c, q in comp if c <= p)
    if comp and p > comp[-1][0] and total_listings > len(comp):
        n += (total_listings - len(comp)) * (sum(q for _, q in comp) / len(comp))
    return n * REFILL


def sell_price(t, row, rule, flags):
    """Returns (price, details) for one card. `rule` is price.py's plain-rule price (used when there's no data)."""
    hist = price.tcg_history(int(t["tcg_product"]), "annual")
    lang = price.LISTING_LANG.get(row["language"])
    f = trend.fit(trend.series(hist, t["tcg_subtype"], lang, row["condition"]))
    med = f.get("median13") or f.get("level")
    rate, window = demand(hist, t["tcg_subtype"], lang, row["condition"])
    eb = price.EBAY.get(row["id"])
    if eb and not (rate and med):            # no TCGplayer sales in this condition: lean on eBay's last 90 days
        med = med or float(eb["ebay_median_usd"])
        rate, window = rate or int(eb["comps"]) / 13 * EBAY_DEMAND_SHARE, window if rate else "eBay, 90 days"
        flags.append("sell90-ebay-demand")
    conds = price.CONDITIONS[:price.CONDITION_RANK[row["condition"]] + 1]
    lst = price.tcg_listings(int(t["tcg_product"]), t["tcg_subtype"], lang, conds)
    comp = competitors(lst["listings"])
    since = LISTED.get(row["id"])
    listed_weeks = (dt.date.today() - since).days / 7 if since else 0.0
    weeks = max(MIN_WEEKS, WEEKS - listed_weeks)
    if f.get("why", "").startswith("spike"):
        weeks = min(weeks, SPIKE_WEEKS)
        flags.append("sell90-spike")
    info = {"rate": rate, "weeks": weeks, "listed_weeks": listed_weeks}
    cap = OVER_SOLD * med if med else None
    low = FLOOR_SHARE * med if med else 0.0

    if row["id"] in HOLD:
        flags.append("hold")
        opts = ([comp[0][0] - 0.01] if comp else []) + ([cap] if cap else [])
        p = max(opts) if opts else rule
        return round(p, 2),{**info, "note": f"hold ({HOLD[row['id']]}): listed at the top of the market, no deadline"}
    if not rate or not med:
        flags.append("sell90-no-demand-data")
        return rule, {**info, "note": "sell90: no sales in this condition this year; plain rule"}
    if not comp:
        p = cap
        info.update(prob=p_sell(rate * SHARE, 0, weeks), ahead=0)
        return round(p, 2), {**info, "note": f"sell90: no competing listing; recent sales ${med:.2f} + 20%"}

    # Candidates: a cent under each competitor's cost, plus the cap; keep the highest that clears TARGET.
    cands = sorted({round(c - 0.01, 2) for c, _ in comp if c - 0.01 > 0} | ({round(cap, 2)} if cap else set()),
                   reverse=True)
    best = None
    for p in cands:
        if cap and p > cap + 1e-9:
            continue
        a = ahead_of(comp, lst["total"], p)
        pr = p_sell(rate * SHARE, a, weeks)
        if pr >= TARGET:
            best = (p, a, pr)
            break
    cheapest = round(comp[0][0] - 0.01, 2)
    if best is None:
        p = min(cheapest, cap) if cap else cheapest
        a = ahead_of(comp, lst["total"], p)
        best = (p, a, p_sell(rate * SHARE, a, weeks))
        flags.append("sell90-slow")
    p, a, pr = best
    if p < low:
        flags.append("sell90-crowded")
        p = low
        a = ahead_of(comp, lst["total"], p)
        pr = p_sell(rate * SHARE, a, weeks)
    info.update(prob=pr, ahead=a)
    note = (f"sell90: {rate:.2f} buyers/week ({window}), {a / REFILL:.0f} cheaper copies ahead, "
            f"{pr:.0%} to sell within {weeks:.0f} weeks")
    return round(max(p, 0.01), 2), {**info, "note": note}
