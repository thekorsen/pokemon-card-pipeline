"""Build tcgplayer_listings.csv: one row per TCGplayer product x printing x condition to enter in the
Seller Portal (Inventory -> product page /admin/product/manage/<product_id>).

Usage: uv run tcgplayer_sheet.py      (after price.py; reads inventory.csv and prices.csv)

Columns:
  status       listed   saved by us (tcgplayer_entered.csv), price matches the model
               yours    the owner's own photo listing (tcgplayer_existing.csv), price matches the model
               reprice  live (ours or his) but >10% off the model's current price, or off a person's
                        settled price in tcgplayer_reprice.csv
               ready    can be listed;  review  check flags first;  pulled  saved, then set to qty 0
                        (tcgplayer_pulled.csv);  skip  can't or shouldn't list here;
               keep     in keep.csv: The owner is keeping it, not for sale
               duplicate  in duplicate_scans.csv: a second scan of a card, not a card
               sold     in sold.csv (any channel): no longer stock;  unlist  sold elsewhere but its
                        TCGplayer listing may still be up: set it to qty 0
  product_id   TCGplayer product; manage_url opens its Seller Portal page
  row          the row label on that page: condition + printing ("Lightly Played Reverse Holofoil",
               "Near Mint" for plain cards); Japanese rows end in " - Japanese" on the page
  qty, price   what to type in that row; price is per card
  payout_each  rough payout per card after TCGplayer's commission and payment processing, before the
               per-order $0.30 fee and postage (FEE_RATE below; check your seller fee page)
"""
import csv
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).parent
CONDITION = {"NM": "Near Mint", "LP": "Lightly Played", "MP": "Moderately Played", "HP": "Heavily Played",
             "DMG": "Damaged"}
FEE_RATE = 0.1075 + 0.025   # marketplace commission + payment processing (approximate, Level 1-3 sellers)
STALE = 0.10               # a live store price this far from the model's price gets status "reprice"
MIN_PRICE = 0.25            # below this a sale nets almost nothing; listed as skip so you can choose
# Cards whose price flags were looked at by hand and accepted (tcgplayer_reviewed.csv: id, note).
REVIEWED = ROOT / "tcgplayer_reviewed.csv"
# Cards whose matched product is known not to be the card (price set by hand from another source).
NOT_ON_TCGPLAYER = {"S084-06": "non-holo Battle Stadium printing has no TCGplayer product"}


LIVE = ("% of cheapest", "median ")   # price_basis wording when the price came from live listings / sales


def needs_review(p):
    """Price review flags, minus TCGplayer-vs-Cardmarket disagreement once the price comes from live
    TCGplayer listings or sales (the Cardmarket figure no longer feeds the price then)."""
    if p["needs_review"] != "True":
        return False
    flags = set(p["flags"].split())
    if any(k in p["price_basis"] for k in LIVE):
        flags.discard("sources-disagree")
    return bool(flags & {"sources-disagree", "low-id-confidence", "low-match-score", "listings-far-below-market",
                         "alt-printing-exists", "listings-above-sales", "tcgplayer-thin-market", "ebay-disagrees"}
                ) or "manual-price" in flags or any(f.startswith("tcgplayer-variant-fallback") for f in flags)


def unconfirmed_foil(p, r):
    """Older-era holo / reverse holo calls the owner hasn't confirmed: the scan agents got most of these wrong."""
    if r["language"] != "en" or p["tcg_subtype"] not in ("Holofoil", "Reverse Holofoil", "1st Edition Holofoil"):
        return False
    if re.search(r"(owner|scan) confirmed", r["notes"], re.I):
        return False
    modern = (re.search(r"full.?art|art rare|promo|secret|trainer gallery", f"{r['variant']} {r['rarity']} {r['set_name']}", re.I) or
              re.search(r"\b(VSTAR|VMAX|V|GX)\b|\bex\b", r["name"]))      # "Darkrai VSTAR", "Gardevoir ex"
    return not modern


def main():
    inv = {r["id"]: r for r in csv.DictReader(open(ROOT / "inventory.csv"))}
    reviewed = {e["id"] for e in csv.DictReader(open(REVIEWED))} if REVIEWED.exists() else set()
    groups = defaultdict(list)
    skipped = []
    # Cards that have sold (sold.csv, any channel) are no longer stock: they get status "sold" and nothing else.
    sold = {e["card_id"]: e for e in csv.DictReader(open(ROOT / "sold.csv"))} if (ROOT / "sold.csv").exists() else {}
    sold_rows = []
    # Single cards taken off TCGplayer on request (tcgplayer_removed.csv). Per card, because tcgplayer_pulled.csv is per
    # product x row and would also take down other copies that stay live.
    rm_log = ROOT / "tcgplayer_removed.csv"
    removed = {e["card_id"]: e for e in csv.DictReader(open(rm_log))} if rm_log.exists() else {}
    removed_rows = []
    # Cards the owner is keeping (keep.csv): not for sale anywhere, whatever their price.
    keep = {e["card_id"]: e for e in csv.DictReader(open(ROOT / "keep.csv"))} if (ROOT / "keep.csv").exists() else {}
    keep_rows = []
    # The same physical card scanned twice (duplicate_scans.csv): not stock, the other scan's row stands for the card.
    dup = {e["card_id"]: e for e in csv.DictReader(open(ROOT / "duplicate_scans.csv"))} if (ROOT / "duplicate_scans.csv").exists() else {}
    dup_rows = []
    for p in csv.DictReader(open(ROOT / "prices.csv")):
        r = inv[p["id"]]
        if p["id"] in dup:
            dup_rows.append(p)
            continue
        if p["id"] in sold:
            sold_rows.append(p)
            continue
        if p["id"] in keep:
            keep_rows.append(p)
            continue
        if p["id"] in removed:
            removed_rows.append(p)
            continue
        m = re.search(r"/product/(\d+)", p["tcg_url"] or "")
        why = (NOT_ON_TCGPLAYER.get(p["id"]) or
               ("TCGplayer doesn't list Korean cards" if r["language"] == "ko" else None) or
               ("no exact TCGplayer product match" if not (m and p["tcg_subtype"]) else None) or
               ("no price" if not p["est_price_usd"] else None) or
               ("condition unknown" if r["condition"] not in CONDITION else None))
        if why:
            skipped.append((p, why))
            continue
        row = CONDITION[r["condition"]] + ("" if p["tcg_subtype"] == "Normal" else " " + p["tcg_subtype"])
        groups[(m[1], row, r["language"])].append(p)

    out = []
    for (pid, row, lang), ps in groups.items():
        price = min(float(p["est_price_usd"]) for p in ps)
        review = [p["id"] for p in ps if (needs_review(p) and p["id"] not in reviewed) or unconfirmed_foil(p, inv[p["id"]])]
        status = "skip" if price < MIN_PRICE else "review" if review else "ready"
        note = (f"under ${MIN_PRICE:.2f}" if status == "skip" else
                "check: " + "; ".join(f"{p['id']} {p['flags']}" + (" finish-unconfirmed" if unconfirmed_foil(p, inv[p["id"]]) else "")
                               for p in ps if p["id"] in review) if review else "")
        out.append({
            "status": status, "product_id": pid, "name": ps[0]["name"], "set": ps[0]["set_name"],
            "number": ps[0]["number"], "language": lang, "row": row + (" - Japanese" if lang == "ja" else ""),
            "qty": len(ps), "price": f"{price:.2f}", "payout_each": f"{price * (1 - FEE_RATE):.2f}",
            "card_ids": " ".join(p["id"] for p in ps), "price_basis": ps[0]["price_basis"], "note": note,
            "manage_url": f"https://store.tcgplayer.com/admin/product/manage/{pid}",
        })
    for p, why in skipped:
        out.append({"status": "skip", "product_id": "", "name": p["name"], "set": p["set_name"],
                    "number": p["number"], "language": p["language"], "row": "", "qty": 1,
                    "price": p["est_price_usd"], "payout_each": "", "card_ids": p["id"],
                    "price_basis": p["price_basis"], "note": why, "manage_url": ""})
    log = ROOT / "tcgplayer_entered.csv"
    entered = {(e["product_id"], e["row"]): e["price"] for e in csv.DictReader(open(log))} if log.exists() else {}
    for o in out:
        key = (o["product_id"], o["row"].removesuffix(" - Japanese"))
        if key in entered:
            o["status"], o["note"] = "listed", ("already on TCGplayer; " + o["note"]).rstrip("; ")
            o["live_price"] = entered[key]
    # Listings saved earlier and later set to quantity 0 on TCGplayer (e.g. cards under $5 kept for bulk lots).
    pulled_log = ROOT / "tcgplayer_pulled.csv"
    pulled = {(e["product_id"], e["row"]): e["reason"] for e in csv.DictReader(open(pulled_log))} if pulled_log.exists() else {}
    for o in out:
        key = (o["product_id"], o["row"].removesuffix(" - Japanese"))
        if o["status"] == "listed" and key in pulled:
            o["status"], o["note"] = "pulled", f"on TCGplayer at quantity 0 ({pulled[key]})"
    # Products you already stock from before this sheet (your own listings, often with photos): don't add a second copy.
    mine = ROOT / "tcgplayer_existing.csv"
    existing = {e["product_id"]: e for e in csv.DictReader(open(mine)) if e.get("in_stock", "1") != "0"} \
        if mine.exists() else {}
    for o in out:
        if o["status"] != "listed" and o["product_id"] in existing:
            e = existing[o["product_id"]]
            o["status"], o["note"] = "yours", f"already in your TCGplayer inventory ({e['note']})"
            o["live_price"] = e.get("price", "")
    # Store prices go stale: compare every live listing (ours and yours) with what the model says now, or with
    # the price a person settled on in tcgplayer_reprice.csv (status applied/keep) for that card.
    rp = ROOT / "tcgplayer_reprice.csv"
    settled = {r["card_id"]: r["proposed"] for r in csv.DictReader(open(rp))
               if r["status"] in ("applied", "keep") and re.match(r"^[\d.]+$", r["proposed"])} if rp.exists() else {}
    for o in out:
        if o["status"] not in ("listed", "yours"):
            continue
        want = next((float(settled[c]) for c in o["card_ids"].split() if c in settled), float(o["price"]))
        o["price"] = f"{want:.2f}"
        o["payout_each"] = f"{want * (1 - FEE_RATE):.2f}"
        live = float(o.get("live_price") or 0)
        if not live or abs(live - want) > STALE * want:
            o["note"] = (f"live price ${live:.2f} vs model ${want:.2f}; " if live else "live price unknown; ") + o["note"]
            o["status"] = "reprice"
    for p in sold_rows:
        s = sold[p["id"]]
        m = re.search(r"/product/(\d+)", p["tcg_url"] or "")
        pid = m[1] if m else ""
        cond = CONDITION.get(inv[p["id"]]["condition"], "")
        row = cond + ("" if p["tcg_subtype"] in ("Normal", "") else " " + p["tcg_subtype"])
        note = f"sold {s['date']} on {s['channel']}, order {s['order']}"
        status = "sold"
        # Sold on another channel while our TCGplayer listing may still be up: flag it so it gets set to 0 there.
        if s["channel"].strip().lower() != "tcgplayer" and pid and (
                ((pid, row) in entered and (pid, row) not in pulled) or pid in existing):
            status, note = "unlist", note + "; may still be live on TCGplayer: set its listing to qty 0"
        out.append({"status": status, "product_id": pid, "name": p["name"], "set": p["set_name"],
                    "number": p["number"], "language": p["language"], "row": row, "qty": 1,
                    "price": s["price"], "payout_each": "", "card_ids": p["id"], "price_basis": "",
                    "note": note, "manage_url": f"https://store.tcgplayer.com/admin/product/manage/{pid}" if pid else ""})
    for p in dup_rows:
        e = dup[p["id"]]
        out.append({"status": "duplicate", "product_id": "", "name": p["name"], "set": p["set_name"],
                    "number": p["number"], "language": p["language"], "row": "", "qty": 1,
                    "price": "", "payout_each": "", "card_ids": p["id"], "price_basis": "",
                    "note": f"same card as {e['same_as']} ({e['reason']})", "manage_url": ""})
    for p in keep_rows:
        e = keep[p["id"]]
        m = re.search(r"/product/(\d+)", p["tcg_url"] or "")
        out.append({"status": "keep", "product_id": m[1] if m else "", "name": p["name"], "set": p["set_name"],
                    "number": p["number"], "language": p["language"], "row": "", "qty": 1,
                    "price": p["est_price_usd"], "payout_each": "", "card_ids": p["id"], "price_basis": "",
                    "note": f"{e['reason']}, {e['date']}", "manage_url": ""})
    for p in removed_rows:
        e = removed[p["id"]]
        out.append({"status": "pulled", "product_id": e["product_id"], "name": p["name"], "set": p["set_name"],
                    "number": p["number"], "language": p["language"], "row": e["row"], "qty": 1,
                    "price": p["est_price_usd"], "payout_each": f"{float(p['est_price_usd'] or 0) * (1 - FEE_RATE):.2f}",
                    "card_ids": p["id"], "price_basis": p["price_basis"],
                    "note": f"on TCGplayer at quantity 0 ({e['reason']}, {e['date']})",
                    "manage_url": f"https://store.tcgplayer.com/admin/product/manage/{e['product_id']}"})
    rank = {"unlist": -1, "listed": 0, "yours": 1, "reprice": 2, "ready": 3, "review": 4, "pulled": 5, "skip": 6, "keep": 7, "sold": 8, "duplicate": 9}
    out.sort(key=lambda o: (rank[o["status"]], -float(o["price"] or 0)))
    with open(ROOT / "tcgplayer_listings.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for o in out for k in o)), restval="")
        w.writeheader()
        w.writerows(out)

    for s in ("unlist", "listed", "yours", "reprice", "ready", "review", "pulled", "skip", "keep", "sold", "duplicate"):
        rows = [o for o in out if o["status"] == s]
        cards = sum(int(o["qty"]) for o in rows)
        value = sum(float(o["price"] or 0) * int(o["qty"]) for o in rows)
        pay = sum(float(o["payout_each"] or 0) * int(o["qty"]) for o in rows)
        print(f"{s:7} {len(rows):4} listings, {cards:4} cards, ${value:,.2f} asking, ~${pay:,.2f} payout")
    print(f"-> {ROOT / 'tcgplayer_listings.csv'}")


if __name__ == "__main__":
    main()
