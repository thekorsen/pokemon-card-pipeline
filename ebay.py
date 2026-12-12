"""eBay sold prices for the cards worth checking by hand-sized volume (est. value > $15).

eBay's sold search needs a real browser (bots get blocked), so the raw results are collected in the owner's
Chrome with Claude in Chrome: one sold-items search per card (LH_Sold=1, graded/proxy excluded in the
query), titles/prices/dates scraped from the results page, saved to `ebay_raw.json`
({card id: {"q": query, "items": [[title, price, "Mon D, YYYY", used/new, bin/offer/auction], ...]}}).

2026-11-02 run: the Chrome tool truncates long results and a page can't post to localhost without a
Chrome prompt, so the same filters (below) and the summary were run in the page, and only the per-card
summary was written to ebay_sold.csv. With a full ebay_raw.json, this script reproduces that file.

This script filters those listings down to real comps for our exact card and writes `ebay_sold.csv`:
  - title must carry the card number (or Japanese/vintage No.) and not be a lot, pick-your-card listing,
    graded slab, proxy or a different language;
  - finish must match: reverse holo needs "reverse"; non-reverse cards drop "reverse"; non-holo cards drop
    "holo" (unless "non holo"); 1st Edition must match;
  - titles naming a condition worse than ours are dropped, better ones kept but marked; when at least
    EBAY_MIN_SAME comps name our condition (or none), only those count;
  - last 90 days; robust outlier trim (3 MADs in log price); median and count reported.
"Best offer accepted" sales show the asking price, not the accepted one: they're dropped.

Usage: uv run ebay.py           (reads ebay_raw.json, inventory.csv, prices.csv)
price.py reads ebay_sold.csv as an extra price leg (column ebay_usd) and a fallback when TCGplayer has no
sales for the card's condition.
"""
import csv
import datetime as dt
import json
import math
import re
import statistics
from pathlib import Path

ROOT = Path(__file__).parent
WINDOW_DAYS = 90
EBAY_MIN_SAME = 3
COND_WORDS = {"NM": r"\b(nm|near mint|mint)\b", "LP": r"\b(lp|lightly played|light play|excellent|ex(?:cellent)?/nm)\b",
              "MP": r"\b(mp|moderately played|moderate play|played)\b", "HP": r"\b(hp|heavily played|heavy play)\b",
              "DMG": r"\b(dmg|damaged|crease[sd]?|poor)\b"}
RANK = {"NM": 0, "LP": 1, "MP": 2, "HP": 3, "DMG": 4}
JUNK = (r"\blot\b|\blots\b|bundle|choose|pick|select|your choice|you choose|complete set|\bset of\b|playset|"
        r"\bx\s?[2-9]\b|\b[2-9]\s?x\b|proxy|custom|replica|orica|fan ?art|\bpsa\b|\bbgs\b|\bcgc\b|\bsgc\b|graded|"
        r"\bslab|booster|sealed|jumbo|oversize|binder|sleeve|empty|code card|digital|korean|chinese|french|"
        r"german|italian|spanish|portuguese")


def num_pattern(row):
    n = row["number"].strip()
    if not n:
        m = re.search(r"No\.?\s*(\d+)", row["name"] + " " + row["notes"])
        return rf"\bno\.?\s*0*{m[1]}\b" if m else None
    m = re.match(r"no\.?\s*(\d+)$", n, re.I)
    if m:
        return rf"\bno\.?\s*0*{m[1]}\b"
    if "/" in n:
        a, b = n.split("/", 1)
        a = re.escape(a.lstrip("0") or "0")
        return rf"(?<![\w/])0*{a}\s*/\s*0*{re.escape(b.lstrip('0') or b)}\b"
    return rf"(?<![\w/])(#\s*)?0*{re.escape(n.lstrip('0') or n)}\b"


def name_words(row):
    """English name words that must all appear when the card has no number to match on."""
    name = re.sub(r"\s*\([^)]*\)", "", row["name"]).lower().replace("'s", "")
    return [w for w in re.findall(r"[a-z]{3,}", name)]


def comps(row, items, today):
    v = row["variant"].lower()
    reverse = "reverse" in v
    nonholo = "non-holo" in v or "non holo" in v
    first = "1st" in v and "unlimited" not in v
    pat = num_pattern(row)
    out = []
    for title, price, sold, newused, kind in items:
        t = title.lower()
        if kind == "offer" or " to " in price or not price.startswith("$"):
            continue
        if pat and not re.search(pat, t, re.I):
            continue
        if not pat and not all(w in t for w in name_words(row)):
            continue
        if re.search(JUNK, t):
            continue
        jp = bool(re.search(r"japan|jpn|\bjp\b|japanese", t))
        if (row["language"] == "ja") != jp:
            continue
        rev = bool(re.search(r"reverse|rev\.? holo|\brh\b", t))
        if reverse != rev:
            continue
        if nonholo and re.search(r"(?<!non[ -])holo", t) and not re.search(r"non[ -]?holo", t):
            continue
        if first != bool(re.search(r"1st|first edition", t)):
            continue
        conds = [c for c, rx in COND_WORDS.items() if re.search(rx, t)]
        if conds and min(RANK[c] for c in conds) > RANK.get(row["condition"], 1):
            continue                                          # only worse conditions named
        d = dt.datetime.strptime(sold, "%b %d, %Y").date()
        if (today - d).days > WINDOW_DAYS:
            continue
        p = float(re.sub(r"[^\d.]", "", price.split()[0]))
        out.append({"title": title, "price": p, "date": d, "conds": conds})
    same = [c for c in out if not c["conds"] or row["condition"] in c["conds"]]
    use = same if len(same) >= EBAY_MIN_SAME else out
    if len(use) >= 4:                                         # trim outliers
        logs = [math.log(c["price"]) for c in use]
        med = statistics.median(logs)
        mad = statistics.median(abs(x - med) for x in logs) * 1.4826 or 0.15
        use = [c for c, x in zip(use, logs) if abs(x - med) <= 3 * mad]
    return use, len(out)


def main():
    raw = json.load(open(ROOT / "ebay_raw.json"))
    inv = {r["id"]: r for r in csv.DictReader(open(ROOT / "inventory.csv"))}
    prices = {r["id"]: r for r in csv.DictReader(open(ROOT / "prices.csv"))}
    today = dt.date.fromisoformat(raw.get("__date", dt.date.today().isoformat()))
    rows = []
    for cid, r in raw.items():
        if cid.startswith("__") or cid not in inv:
            continue
        use, n_match = comps(inv[cid], r.get("items", []), today)
        ps = sorted(c["price"] for c in use)
        rows.append({
            "id": cid, "name": inv[cid]["name"], "condition": inv[cid]["condition"], "query": r["q"],
            "results": len(r.get("items", [])), "comps": len(use), "matched": n_match,
            "ebay_median_usd": round(statistics.median(ps), 2) if ps else "",
            "ebay_low_usd": ps[0] if ps else "", "ebay_high_usd": ps[-1] if ps else "",
            "last_sold": max(c["date"] for c in use).isoformat() if use else "",
            "tcg_est_usd": prices.get(cid, {}).get("est_price_usd", ""),
            "examples": " | ".join(f"${c['price']:.2f} {c['title'][:60]}" for c in use[:4]),
        })
    with open(ROOT / "ebay_sold.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    have = [r for r in rows if r["comps"]]
    print(f"{len(rows)} cards searched, {len(have)} with eBay comps -> {ROOT / 'ebay_sold.csv'}")


if __name__ == "__main__":
    main()
