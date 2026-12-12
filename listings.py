"""Stage 4: turn priced cards into eBay listings (singles + lots) for Seller Hub bulk upload.

    uv run listings.py                       # build everything into listings/
    uv run listings.py --image-base-url https://example.com/cards/

Outputs (listings/):
    listings.json          every listing: title, item specifics, price, photos, member cards
    seller_hub_upload.csv  eBay Seller Hub Reports (File Exchange) format; Action defaults to VerifyAdd,
                           which only validates: nothing goes live until you change it to Add
    photos/<SKU>/N.jpg     web-sized photos (singles: front, back; lots: grids of fronts and backs)
    preview.html           every listing as it would read, for review

Settings marked VERIFY are best-effort from eBay's docs and should be checked against the template
you download from Seller Hub > Reports > Uploads > Download template (category: CCG Individual Cards).
"""

import argparse
import csv
import html
import json
import math
import re
import shutil
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).parent
OUT = ROOT / "listings"

SINGLE_MIN = 5.0          # lots are for cards under this; eBay singles are not planned
LOT_STATUSES = {"pulled", "ready", "review", "skip"}   # sheet statuses that mean "not on TCGplayer, not sold or kept"
LOT_SIZE = 15             # max cards per lot
LOT_DISCOUNT = 0.85       # lots sell below the sum of their parts
LOT_MIN_PRICE = 5.0

CATEGORY_SINGLE = "183454"   # Toys & Hobbies > Collectible Card Games > CCG Individual Cards
CATEGORY_LOT = "183455"      # CCG Mixed Card Lots (eBay Standard Envelope is NOT allowed here: use tracked shipping)
CONDITION_ID_UNGRADED = "4000"
# eBay's ungraded trading-card condition descriptor (name id 40001), per eBay's condition descriptor docs.
CARD_CONDITION = {
    "NM": ("400010", "Near mint or better"),
    "LP": ("400011", "Excellent"),
    "MP": ("400012", "Very good"),
    "HP": ("400013", "Poor"),
    "DMG": ("400013", "Poor"),
    "unknown": ("400012", "Very good"),
}
CONDITION_WORDS = {"NM": "NM", "LP": "LP", "MP": "MP", "HP": "HP", "DMG": "Damaged", "unknown": ""}

# Business policies you've set up in Seller Hub (Account > Business policies). Fill these in.
# Singles under $20 can use an eBay Standard Envelope policy; lots and singles $20+ need tracked shipping.
SHIPPING_PROFILE = "VERIFY: your shipping policy name"
SHIPPING_PROFILE_TRACKED = "VERIFY: your tracked shipping policy name"
RETURN_PROFILE = "VERIFY: your return policy name"
PAYMENT_PROFILE = "VERIFY: your payment policy name"
LOCATION = "VERIFY: your ZIP code"

# TCGplayer's promo set names -> what buyers search for.
PROMO_TITLES = {"Sword & Shield Promo Cards": "SWSH Black Star Promo", "Scarlet & Violet Promo Cards": "SV Black Star Promo",
                "SM Promos": "SM Black Star Promo", "XY Promos": "XY Black Star Promo", "WoTC Promo": "WOTC Black Star Promo",
                "Nintendo Promos": "Nintendo Black Star Promo", "Black and White Promos": "BW Black Star Promo"}
LOT_MIN_CARDS = 5         # smaller groups are merged into a mixed lot

WOTC_SETS = ["base set 2", "base set", "jungle", "fossil", "team rocket", "gym heroes", "gym challenge",
             "neo genesis", "neo discovery", "neo revelation", "neo destiny", "legendary collection",
             "expedition", "aquapolis", "skyridge", "wizards black star"]
JA_VINTAGE = ["leaders' stadium", "challenge from the darkness", "gym", "rocket gang", "neo", "crossing the ruins",
              "gold, silver", "expansion pack", "pocket monsters", "starter deck", "vs", "web", "e-card"]


# ---------------------------------------------------------------- helpers

def money(x):
    """Round down to a .49 / .99 price point, so we never ask more than the price we computed."""
    return max(0.99, math.floor((x + 0.01) * 2) / 2 - 0.01)


def clean(s):
    s = re.sub(r"\s*\((?:likely|probably|maybe)[^)]*\)", "", s or "", flags=re.I)
    return re.sub(r"\s+", " ", s).strip(" ,;")


def english_name(name):
    """'Magikarp (Koiking)' -> 'Magikarp'; keeps 'Nidoran ♀' etc."""
    return clean(re.sub(r"\s*\([^)]*\)", "", name)) or clean(name)


def japanese_name(row):
    m = re.search(r"[぀-ヿ一-鿿][぀-ヿ一-鿿・ー♀♂A-Za-z0-9]*", row["name"] + " " + row.get("notes", ""))
    return m[0] if m else ""


def finish(variant):
    v = (variant or "").lower()
    if "master ball" in v:
        return "Master Ball Reverse Holo"
    if "poke ball" in v or "poké ball" in v:
        return "Poke Ball Reverse Holo"
    if "reverse" in v:
        return "Reverse Holo"
    if "holo" in v.replace("non-holo", "") or any(k in v for k in ("full art", "secret", "art rare", "gold", "foil")):
        return "Holo"
    return "Regular"


def features(row):
    v = (row["variant"] + " " + row["rarity"]).lower()
    f = []
    if "1st" in v and not re.search(r"\b(no|not|without|unlimited)\b[^,;)]*\b1st", v):
        f.append("1st Edition")
    if "shadowless" in v:
        f.append("Shadowless")
    if "full art" in v or "art rare" in v or re.search(r"\b(ar|sar|sr|ur)\b", v):
        f.append("Full Art")
    if "promo" in v:
        f.append("Promo")
    if "alternate" in v or "alt art" in v:
        f.append("Alternate Art")
    return f


def set_label(row, price):
    """Short set name for titles: prefer the catalog's name over the agent's wordier one."""
    s = price.get("tcg_group") or price.get("match_set") or row["set_name"]
    s = re.sub(r"^[A-Za-z]{1,5}\d*[A-Za-z]?\s*:\s*", "", s)     # "SV2a: Pokemon Card 151" -> "Pokemon Card 151"
    s = PROMO_TITLES.get(s, s)
    s = re.sub(r"\.\.\.$|…$", "", s)
    if re.search(r"[぀-ヿ一-鿿]", s):            # Japanese set name from TCGdex: use ours
        s = re.sub(r"\s*\(.*", "", row["set_name"])
    return clean(s)


def family(row, price):
    """Which lot a cheap card goes in."""
    s = (row["set_name"] + " " + set_label(row, price)).lower()
    if row["language"] == "ja":
        if not row["set_code"] and any(k in s for k in JA_VINTAGE):
            return "Japanese Vintage"
        return "Japanese Modern"
    if row["language"] != "en":
        return f"{row['language'].upper()} Cards"
    for w in WOTC_SETS:
        if w in s:
            return "Base Set" if w == "base set" else set_label(row, price) if w != "base set 2" else "Base Set 2"
    if s.startswith("ex ") or " ex " in s and any(k in s for k in ("unseen", "ruby", "sandstorm", "dragon", "legend", "delta", "rocket returns", "deoxys")):
        return "EX Era"
    return "Modern"


def title_single(row, price):
    lang = "Japanese " if row["language"] == "ja" else "Korean " if row["language"] == "ko" else ""
    name = english_name(row["name"])
    num = row["number"].replace("No. ", "No.").strip()
    num = "" if num.lower().startswith("no.") else num          # Pokedex numbers just confuse buyers
    fin = finish(row["variant"])
    feats = [f for f in features(row) if not (f == "Promo" and "Promo" in set_label(row, price)) and f not in fin]
    rar = row["rarity"] if row["rarity"] in ("AR", "SAR", "SR", "UR", "CHR", "RRR", "RR") else ""
    bits = ["Pokemon", lang + name, num, set_label(row, price), rar, " ".join(feats),
            fin if fin != "Regular" and "Full Art" not in feats else "", CONDITION_WORDS.get(row["condition"], "")]
    t = re.sub(r"\s+", " ", " ".join(b for b in bits if b)).strip()
    if len(t) > 80 and fin.endswith("Ball Reverse Holo"):      # "Master Ball" is the search term; keep it
        t = t.replace(fin, fin.replace(" Reverse Holo", ""), 1)
        fin = fin.replace(" Reverse Holo", "")
    while len(t) > 80:                                          # eBay's limit: drop the least useful bits
        for drop in (CONDITION_WORDS.get(row["condition"], ""), fin, rar):
            if drop and len(t) > 80:
                t = re.sub(r"\s+", " ", t.replace(" " + drop, "", 1)).strip()
        if len(t) > 80:
            t = t[:80].rsplit(" ", 1)[0]
    return t


def description(row, price, lot_cards=None):
    esc = html.escape
    if lot_cards:
        items = "".join(f"<li>{esc(english_name(c['name']))} {esc(c['number'])} ({esc(set_label(c, p))}) "
                        f"&ndash; {esc(c['condition'])}</li>" for c, p in lot_cards)
        body = (f"<p>Lot of {len(lot_cards)} Pokemon cards, exactly as pictured. Card list:</p><ul>{items}</ul>"
                "<p>Conditions are listed per card (NM near mint, LP lightly played, MP moderately played, "
                "HP heavily played). Raw, ungraded cards.</p>")
    else:
        notes = clean(row["condition_notes"])
        body = (f"<p><b>{esc(title_single(row, price))}</b></p><ul>"
                f"<li>Card: {esc(english_name(row['name']))}"
                + (f" ({esc(japanese_name(row))})" if japanese_name(row) else "") + "</li>"
                f"<li>Set: {esc(set_label(row, price))}</li><li>Number: {esc(row['number'])}</li>"
                f"<li>Language: {'Japanese' if row['language'] == 'ja' else 'Korean' if row['language'] == 'ko' else 'English'}</li>"
                f"<li>Finish: {esc(finish(row['variant']))}</li>"
                f"<li>Condition: {esc(CARD_CONDITION[row['condition']][1])}"
                + (f" &ndash; {esc(notes)}" if notes else "") + "</li></ul>"
                "<p>Photos are scans of the exact card you will receive, front and back. Raw, ungraded.</p>")
    return body + "<p>Ships in a penny sleeve and toploader. Please message with any questions.</p>"


# ---------------------------------------------------------------- photos

def web_photo(src, dst, long_side=1600):
    img = cv2.imread(str(src))
    f = long_side / max(img.shape[:2])
    if f < 1:
        img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    dst.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(dst), img, [cv2.IMWRITE_JPEG_QUALITY, 88])


def grid_photo(paths, dst, cols=5, h=520, gap=12):
    tiles = []
    for p in paths:
        if not Path(p).exists():
            continue
        img = cv2.imread(str(p))
        if img is not None:
            tiles.append(cv2.resize(img, (int(img.shape[1] * h / img.shape[0]), h), interpolation=cv2.INTER_AREA))
    if not tiles:
        return False
    w = max(t.shape[1] for t in tiles)
    rows = math.ceil(len(tiles) / cols)
    canvas = np.full((rows * (h + gap) + gap, cols * (w + gap) + gap, 3), 255, np.uint8)
    for i, t in enumerate(tiles):
        r, c = divmod(i, cols)
        y, x = gap + r * (h + gap), gap + c * (w + gap)
        canvas[y:y + h, x:x + t.shape[1]] = t
    f = 2400 / max(canvas.shape[:2])
    if f < 1:
        canvas = cv2.resize(canvas, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    dst.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(dst), canvas, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return True


# ---------------------------------------------------------------- build

def build(image_base_url):
    inv = {r["id"]: r for r in csv.DictReader(open(ROOT / "inventory.csv"))}
    prices = {r["id"]: r for r in csv.DictReader(open(ROOT / "prices.csv"))}
    if (OUT / "photos").exists():
        shutil.rmtree(OUT / "photos")

    # Bulk lots only: cards off TCGplayer, per tcgplayer_listings.csv (run tcgplayer_sheet.py first). That leaves out
    # live, sold, kept (keep.csv) and duplicate cards. Cards the owner took down by hand (tcgplayer_removed.csv) stay out too.
    status = {c: t["status"] for t in csv.DictReader(open(ROOT / "tcgplayer_listings.csv")) for c in t["card_ids"].split()}
    rm_log = ROOT / "tcgplayer_removed.csv"
    removed = {e["card_id"] for e in csv.DictReader(open(rm_log))} if rm_log.exists() else set()
    listings, manual, lot_pool = [], [], defaultdict(list)
    for cid, p in prices.items():
        if status.get(cid) not in LOT_STATUSES or cid in removed:
            continue
        row = inv[cid]
        if not p["est_price_usd"]:
            manual.append({"id": cid, "name": row["name"], "set": row["set_name"], "why": p["flags"]})
            continue
        est = float(p["est_price_usd"])
        if est >= SINGLE_MIN:                              # too good for a bulk lot: The owner decides
            manual.append({"id": cid, "name": row["name"], "set": row["set_name"],
                           "why": f"Priced at ${est:.2f}, above the ${SINGLE_MIN:.0f} bulk-lot limit: your call"})
        else:
            lot_pool[family(row, p)].append((row, p))

    # Fold tiny groups into a mixed lot for their era so we don't list a "lot" of one card.
    for fam in [f for f, m in lot_pool.items() if len(m) < LOT_MIN_CARDS]:
        mixed = "Japanese Mixed" if fam.startswith("Japanese") else "Mixed" if fam in ("Modern", "EX Era") else "Vintage WOTC Mixed"
        if mixed != fam:
            lot_pool[mixed] += lot_pool.pop(fam)
    # Still too small: add to the smallest other lot group of the same language.
    for fam in [f for f, m in lot_pool.items() if len(m) < LOT_MIN_CARDS]:
        lang = lot_pool[fam][0][0]["language"]
        others = [f for f, m in lot_pool.items() if f != fam and m[0][0]["language"] == lang]
        if others:
            lot_pool[min(others, key=lambda f: len(lot_pool[f]))] += lot_pool.pop(fam)

    for fam, members in sorted(lot_pool.items()):
        members.sort(key=lambda rp: -float(rp[1]["est_price_usd"]))
        n_lots = math.ceil(len(members) / LOT_SIZE)
        for k in range(n_lots):
            chunk = members[k::n_lots]                     # deal round-robin so lots are similar in value
            total = sum(float(p["est_price_usd"]) for _, p in chunk)
            slug = re.sub(r"[^A-Za-z0-9]+", "-", fam).strip("-").upper()
            sku = f"LOT-{slug}-L{k + 1}"
            photos = []
            for side in ("front", "back"):
                srcs = [ROOT / "agent_output" / "cards" / r["id"] / f"{side}.jpg" for r, _ in chunk]
                if grid_photo(srcs, OUT / "photos" / sku / f"{len(photos) + 1}.jpg"):
                    photos.append(f"photos/{sku}/{len(photos) + 1}.jpg")
            conds = sorted({r["condition"] for r, _ in chunk}, key=list(CARD_CONDITION).index)
            worst = conds[-1]
            lang = "Japanese " if fam.startswith("Japanese") else ""
            era = "" if fam.startswith(("Japanese", "Modern", "EX", "Mixed", "Vintage")) else " Vintage WOTC"
            title = f"Pokemon {lang}{fam.replace('Japanese ', '')} Card Lot x{len(chunk)}{era} " + \
                    ("Holo Rare Mix" if any(finish(r['variant']) != 'Regular' for r, _ in chunk) else "Commons Uncommons")
            title = re.sub(r"\s+", " ", title)[:80]
            listings.append({
                "sku": sku, "type": "lot", "cards": [r["id"] for r, _ in chunk], "title": title,
                "category": CATEGORY_LOT, "price": money(max(LOT_MIN_PRICE, total * LOT_DISCOUNT)),
                "est_value": round(total, 2), "condition_id": CONDITION_ID_UNGRADED,
                "card_condition": list(CARD_CONDITION[worst]),
                "specifics": {"Game": "Pokémon TCG", "Language": "Japanese" if lang else "English",
                              "Graded": "No", "Number of Cards": str(len(chunk))},
                "description": description(None, None, chunk), "photos": photos,
                "needs_review": False, "review_reasons": "", "price_basis": f"{LOT_DISCOUNT:.0%} of summed card estimates",
            })

    for l in listings:
        l["photo_urls"] = [image_base_url.rstrip("/") + "/" + ph.removeprefix("photos/") for ph in l["photos"]]
    (OUT / "listings.json").write_text(json.dumps({"listings": listings, "manual": manual}, indent=1, ensure_ascii=False))
    return listings, manual


# ---------------------------------------------------------------- exports

def seller_hub_csv(listings, action):
    """eBay Seller Hub Reports / File Exchange flat file. VERIFY headers against your downloaded template."""
    spec_keys = ["Game", "Card Name", "Set", "Card Number", "Language", "Rarity", "Finish", "Features",
                 "Manufacturer", "Graded", "Number of Cards"]
    head = [f"*Action(SiteID=US|Country=US|Currency=USD|Version=1193|CC=UTF-8)", "CustomLabel", "*Category",
            "*Title", "*ConditionID", "CD:Card Condition - (ID: 40001)"] + \
           [f"C:{k}" for k in spec_keys] + \
           ["PicURL", "*Description", "*Format", "*Duration", "*StartPrice", "BestOfferEnabled", "*Quantity",
            "*Location", "ShippingProfileName", "ReturnProfileName", "PaymentProfileName"]
    with open(OUT / "seller_hub_upload.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(head)
        for l in listings:
            w.writerow([action, l["sku"], l["category"], l["title"], l["condition_id"], l["card_condition"][0]] +
                       [l["specifics"].get(k, "") for k in spec_keys] +
                       ["|".join(l["photo_urls"]), l["description"], "FixedPrice", "GTC", f"{l['price']:.2f}",
                        "1", "1", LOCATION,
                        SHIPPING_PROFILE if l["type"] == "single" and l["price"] < 20 else SHIPPING_PROFILE_TRACKED,
                        RETURN_PROFILE, PAYMENT_PROFILE])


def preview(listings, manual):
    esc = html.escape
    cards = []
    for l in sorted(listings, key=lambda l: (l["type"] != "single", -l["price"])):
        imgs = "".join(f"<img loading=lazy src='{ph}'>" for ph in l["photos"])
        specs = "".join(f"<tr><td>{esc(k)}</td><td>{esc(v)}</td></tr>" for k, v in l["specifics"].items() if v)
        flag = f"<div class=flag>Check before listing: {esc(l['review_reasons'])}</div>" if l["needs_review"] else ""
        cards.append(f"<article class='{l['type']}{' review' if l['needs_review'] else ''}'>"
                     f"<div class=imgs>{imgs}</div><div class=body><h3>{esc(l['title'])}</h3>"
                     f"<div class=price>${l['price']:.2f} <small>est. ${l['est_value']:.2f} · {esc(l['price_basis'])}</small></div>"
                     f"<div class=meta>{esc(l['sku'])} · {l['type']} · {esc(l['card_condition'][1])} · {len(l['title'])}/80 chars</div>"
                     f"{flag}<table>{specs}</table><details><summary>Description</summary>{l['description']}</details></div></article>")
    man = "".join(f"<li>{esc(m['id'])} {esc(m['name'])} ({esc(m['set'])}): {esc(m['why'])}</li>" for m in manual)
    singles = [l for l in listings if l["type"] == "single"]
    lots = [l for l in listings if l["type"] == "lot"]
    total = sum(l["price"] for l in listings)
    page = f"""<!doctype html><meta charset=utf-8><title>Listing preview</title><style>
body{{font:14px system-ui;margin:16px;background:#f3f3f3;color:#222}} article{{display:flex;gap:14px;background:#fff;
border-radius:8px;padding:12px;margin:10px 0}} article.review{{outline:3px solid #e8a200}} .imgs img{{height:230px;margin-right:4px}}
.imgs{{flex:0 0 auto;max-width:55%;overflow-x:auto;white-space:nowrap}} h3{{margin:0 0 6px}} .price{{font-size:20px;font-weight:600}}
.price small,.meta{{font-size:12px;color:#666;font-weight:400}} .flag{{color:#a35d00;margin:6px 0}} table{{font-size:12px;margin-top:6px}}
td:first-child{{color:#666;padding-right:10px}}</style>
<h1>{len(listings)} listings · {len(singles)} singles · {len(lots)} lots · asking ${total:,.0f}</h1>
<p>Orange outline = check before listing. Nothing here has been uploaded to eBay.</p>
{''.join(cards)}<h2>Not listed: needs a price or ID by hand ({len(manual)})</h2><ul>{man}</ul>"""
    (OUT / "preview.html").write_text(page)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image-base-url", default="https://YOUR-IMAGE-HOST/cards",
                    help="public URL where listings/photos/ will be hosted")
    ap.add_argument("--action", default="VerifyAdd", help="VerifyAdd only validates; use Add to create live listings")
    args = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    listings, manual = build(args.image_base_url)
    seller_hub_csv(listings, args.action)
    preview(listings, manual)
    singles = [l for l in listings if l["type"] == "single"]
    lots = [l for l in listings if l["type"] == "lot"]
    print(f"{len(singles)} singles (${sum(l['price'] for l in singles):,.0f}), {len(lots)} lots covering "
          f"{sum(len(l['cards']) for l in lots)} cards (${sum(l['price'] for l in lots):,.0f}), {len(manual)} need manual work")
    print(f"-> {OUT / 'preview.html'}, {OUT / 'seller_hub_upload.csv'}")


if __name__ == "__main__":
    main()
