"""Stage 3: match each card in inventory.csv to a card database and look up its price.

    uv run price.py                  # price every card -> prices.csv
    uv run price.py --ids S036-05 S001-04 S030-02
    uv run price.py --sample 30      # spread-out sample for testing
    uv run price.py --sell90 --out prices_sell90.csv   # price to sell within ~13 weeks (sell90.py)
    uv run price.py --trend --out prices_trend.csv     # nudge toward next month's forecast (trend.py)

Prices come from independent "legs" and are cross-checked (see pricing_research.json for why):
  tcg  TCGplayer market price for the exact printing, via tcgcsv.com's daily dump (English + Japanese).
  cm   Cardmarket 30-day average (EUR -> USD): pokemontcg.io for English, TCGdex for Japanese.
  pc   PriceCharting (eBay-sales based), only if PRICECHARTING_TOKEN is set (paid API).
pokemontcg.io's own TCGplayer copy (~2 weeks stale) is used only when tcgcsv has no match.
Legs within 25% of each other are averaged; otherwise TCGplayer is used and the card is flagged.
Cards worth $1+ are then priced from live TCGplayer data in the same finish and condition or better:
90% of the cheapest current listing, unless that listing is over 50% above the median recent sale, in
which case median sale + 20%. Sales come from TCGplayer's price history (last 90 days, or a year if
fewer than 3 sales); the market estimate stands in when there are none. Cached 12 h in cache/.
eBay sold comps from ebay_sold.csv (see ebay.py) are an extra check: they stand in for TCGplayer sales when
there are none in the card's condition, and a price >1.4x off the eBay median is flagged ebay-disagrees.
price_overrides.csv (id, nm_price_usd, note) sets a card's NM price by hand; it wins over every source.
Set POKEMONTCG_API_KEY for higher pokemontcg.io rate limits. Responses are cached in cache/http/.
"""

import argparse
import csv
import hashlib
import json
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).parent
CACHE = ROOT / "cache" / "http"

# Typical sold-price ratio to Near Mint for raw cards; tune as real sales come in.
CONDITION_MULT = {"NM": 1.0, "LP": 0.8, "MP": 0.6, "HP": 0.4, "DMG": 0.25, "unknown": 0.7}
# eBay fees + postage make cheap singles lose money; see the triage column.
INDIVIDUAL_MIN, LOT_MIN = 10.0, 2.0

# Vintage Japanese sets have no printed collector number; agents name the set instead.
JA_VINTAGE_SETS = [
    # The two Gym sets share a symbol and agents often can't tell them apart: search both.
    (("leaders' stadium", "gym heroes", "gym 1", "challenge from the darkness", "gym challenge", "gym 2", "gym"),
     ["PMCG5", "PMCG6"]),
    (("rocket gang", "team rocket"), ["PMCG4"]),
    (("fossil", "mystery of the fossils"), ["PMCG3"]),
    (("jungle",), ["PMCG2"]),
    (("expansion pack", "base set"), ["PMCG1"]),
    (("gold, silver", "neo genesis"), ["neo1"]),
    (("crossing the ruins", "neo discovery"), ["neo2"]),
    (("awakening legends", "neo revelation"), ["neo3"]),
    (("darkness, and to light", "neo destiny"), ["neo4"]),
    (("vs",), ["VS1"]),
]


# ---------------------------------------------------------------- http with cache

def get_json(url, headers=None, retries=6):
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / (hashlib.sha1(url.encode()).hexdigest() + ".json")
    if f.exists():
        return json.loads(f.read_text())
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "card-pricer/0.1", **(headers or {})})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read())
            f.write_text(json.dumps(data))
            return data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                f.write_text("null")
                return None
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(2 ** attempt * 2)
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt < retries - 1:
                time.sleep(2 ** attempt * 2)
                continue
            raise


def ptcg(q, select="id,name,number,set,rarity,tcgplayer,cardmarket"):
    key = os.environ.get("POKEMONTCG_API_KEY")
    url = "https://api.pokemontcg.io/v2/cards?" + urllib.parse.urlencode({"q": q, "select": select, "pageSize": 50})
    data = get_json(url, {"X-Api-Key": key} if key else None)
    return (data or {}).get("data", [])


def tcgdex(path):
    return get_json("https://api.tcgdex.net/v2/" + path)


def eur_to_usd():
    try:
        d = get_json("https://api.frankfurter.dev/v1/latest?base=EUR&symbols=USD")
        return float(d["rates"]["USD"])
    except Exception:
        return 1.08


# ---------------------------------------------------------------- matching helpers

def norm(s):
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = s.replace("♀", " f").replace("♂", " m").replace("é", "e")
    s = re.sub(r"\(.*?\)", " ", s)
    return re.sub(r"[^a-z0-9 ]+", " ", s).strip()


def sim(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        # "Koga" is inside "Koga's Ditto": still a candidate, but the exact name must win the tie.
        return 0.85 + 0.1 * min(len(a), len(b)) / max(len(a), len(b))
    return SequenceMatcher(None, a, b).ratio()


def parse_number(num):
    """'19/115' -> ('19', '115'); 'SWSH256' -> ('SWSH256', None); 'TG07/TG30' -> ('TG07', 'TG30')."""
    num = unicodedata.normalize("NFKC", num or "").strip()
    m = re.match(r"^([A-Za-z]{0,4}\d+[a-z]?)\s*/\s*([A-Za-z]{0,4}\d+)", num)
    if m:
        return m[1], m[2]
    m = re.match(r"^([A-Za-z!?])\s*/\s*(\d+)$", num)        # Unown letters: 'V/28', '!/28'
    if m:
        return m[1], m[2]
    m = re.match(r"^(SWSH|SVP|SV|SM|XY|BW|DP|HGSS)\s*0*(\d+)$", num, re.I)
    if m:
        return m[1].upper() + m[2].zfill(3 if m[1].upper() == "SWSH" else 2), None
    m = re.match(r"^([A-Za-z]{0,4}\d+[a-z]?)$", num)
    return (m[1], None) if m else (None, None)


def strip_zeros(n):
    m = re.match(r"^([A-Za-z]*)0*(\d+[a-z]?)$", n)
    return (m[1] + m[2]) if m else n


def tcgplayer_variant_key(variant, prices):
    v = (variant or "").lower()
    keys = list(prices)
    order = []
    if "1st" in v:
        order += ["1stEditionHolofoil", "1stEditionNormal", "1stEdition"]
    elif "reverse" in v:
        order += ["reverseHolofoil"]
    elif "holo" in v or "full art" in v or "promo" in v or "secret" in v or "gold" in v:
        order += ["holofoil", "unlimitedHolofoil"]
    else:
        order += ["normal", "unlimited", "unlimitedNormal"]
    order += ["holofoil", "normal", "unlimitedHolofoil", "unlimited", "reverseHolofoil"]
    for k in order:
        if k in keys and prices[k].get("market"):
            return k, ("1st" in v and not k.startswith("1st"))
    return (keys[0], True) if keys else (None, True)


# ---------------------------------------------------------------- English

PROMO_SETS = [("wizards", "basep"), ("nintendo", "np"), ("dp black star", "dpp"), ("hgss", "hsp"),
              ("bw black star", "bwp"), ("xy black star", "xyp"), ("sm black star", "smp"),
              ("swsh black star", "swshp"), ("scarlet & violet black star", "svp"), ("sv black star", "svp")]


def match_en(row):
    local, total = parse_number(row["number"])
    m = re.match(r"^\s*([A-Z!?])\s*/\s*(\d+)", row["number"] or "")    # Unown letters, e.g. V/28
    if not local and m:
        local, total = m[1], m[2]
    if not local:
        return None, ["no-collector-number"]
    qs = []
    loc = strip_zeros(local)
    set_text = row["set_name"].lower()
    promo = next((sid for key, sid in PROMO_SETS if key in set_text), None)
    if promo:
        qs.append(f'number:"{loc}" set.id:{promo}')
    if total and total.isdigit():
        qs.append(f'number:"{loc}" set.printedTotal:{int(total)}')
    qs.append(f'number:"{loc}"')
    if loc != local:
        qs.append(f'number:"{local}"')
    best = None
    for q in qs:
        for c in ptcg(q):
            ns = sim(row["name"], c["name"])
            ss = max(sim(row["set_name"], c["set"]["name"]), sim(row["set_code"], c["set"].get("ptcgoCode", "")))
            tot_ok = 1.0 if (total and total.isdigit() and int(total) == c["set"].get("printedTotal")) else 0.0
            score = 0.55 * ns + 0.3 * ss + 0.15 * tot_ok
            if ns >= 0.7 and (best is None or score > best[0]):
                best = (score, c)
        if best and best[0] >= 0.75:
            break
    if not best:
        return None, ["no-match"]
    score, c = best
    prices = (c.get("tcgplayer") or {}).get("prices") or {}
    key, variant_fallback = tcgplayer_variant_key(row["variant"], prices)
    flags = ["low-match-score"] if score < 0.7 else []
    if key:
        p = prices[key]
        if variant_fallback:
            flags.append(f"variant-price-missing-used-{key}")
        price, basis = p.get("market") or p.get("mid"), f"tcgplayer {key} market"
        url = (c.get("tcgplayer") or {}).get("url", "")
    else:
        cm = (c.get("cardmarket") or {}).get("prices") or {}
        price = cm.get("trendPrice") or cm.get("averageSellPrice")
        price = price * eur_to_usd() if price else None
        basis, url = "cardmarket trend (EUR->USD)", (c.get("cardmarket") or {}).get("url", "")
        flags += ["no-tcgplayer-price", "price-verify"]
    cmp = (c.get("cardmarket") or {}).get("prices") or {}
    v = (row["variant"] or "").lower()
    # Cardmarket lumps 1st Edition with Unlimited for vintage cards, so it can't price that variant.
    cm_eur = None if "1st" in v else (cmp.get("reverseHoloAvg30") if "reverse" in v else cmp.get("avg30"))
    a7, a30 = ((cmp.get("reverseHoloAvg7"), cmp.get("reverseHoloAvg30")) if "reverse" in v else
               (cmp.get("avg7"), cmp.get("avg30")))
    return {"source": "pokemontcg.io", "match_id": c["id"], "match_name": c["name"], "match_set": c["set"]["name"],
            "match_number": c["number"], "match_score": round(score, 2), "ptcg_tcg_usd": price if key else None,
            "cm_usd": round(cm_eur * eur_to_usd(), 2) if cm_eur else None,
            "cm_trend": round(a7 / a30, 3) if a7 and a30 and "1st" not in v else None,
            "price_basis": basis, "url": url}, flags


# ---------------------------------------------------------------- Japanese

_ja_sets = None


def ja_set_ids():
    global _ja_sets
    if _ja_sets is None:
        _ja_sets = {s["id"].lower(): s["id"] for s in (tcgdex("ja/sets") or [])}
    return _ja_sets


def ja_names(row):
    text = " ".join([row["name"], row.get("notes", "")])
    return [m for m in re.findall(r"[぀-ヿ一-鿿・ー♀♂]+", text) if len(m) >= 2]


def match_ja(row):
    flags = []
    local, _ = parse_number(row["number"])
    card = None
    sid = ja_set_ids().get((row["set_code"] or "").strip().lower())
    if not sid:
        m = re.search(r"\b(s\d+[a-z]?|sv\d+[a-z]?|sm\d+[a-z+]?)\b", (row["set_name"] + " " + row["notes"]).lower())
        sid = ja_set_ids().get(m[1]) if m else None
    if sid and local and local.isdigit():
        for lid in (local.zfill(3), local, str(int(local))):
            card = tcgdex(f"ja/cards/{sid}-{lid}")
            if card:
                break
    if not card:
        # Vintage: no collector number. Find the Japanese name in the likely sets.
        names = ja_names(row)
        set_text = (row["set_name"] + " " + row["notes"]).lower()
        cands = next((ids for keys, ids in JA_VINTAGE_SETS if any(k in set_text for k in keys)), [])
        for s in cands:
            data = tcgdex(f"ja/sets/{s}") or {}
            for c in data.get("cards", []):
                if any(n == c["name"] or (len(n) >= 3 and n in c["name"]) for n in names):
                    card = tcgdex(f"ja/cards/{c['id']}")
                    break
            if card:
                break
    if not card:
        return None, flags + (["tcgdex-no-match"] if ja_names(row) or local else ["tcgdex-needs-japanese-name"])
    cm = ((card.get("pricing") or {}).get("cardmarket")) or {}
    holo = "holo" in (row["variant"] or "").lower() and "non-holo" not in (row["variant"] or "").lower()
    eur = cm.get("avg30-holo") if holo else None
    eur = eur or cm.get("avg30") or cm.get("avg")     # 'trend' swings wildly on thin cards
    return {"source": "tcgdex", "match_id": card["id"], "match_name": card["name"],
            "match_set": (card.get("set") or {}).get("name", ""), "match_number": card.get("localId", ""),
            "match_score": "", "cm_usd": round(eur * eur_to_usd(), 2) if eur else None,
            "cm_trend": (lambda a7, a30: round(a7 / a30, 3) if a7 and a30 else None)(
                *((cm.get("avg7-holo"), cm.get("avg30-holo")) if holo and cm.get("avg30-holo") else
                  (cm.get("avg7"), cm.get("avg30")))),
            "price_basis": "cardmarket avg30 (EUR->USD)",
            "url": f"https://www.cardmarket.com/en/Pokemon/Products?idProduct={cm['idProduct']}" if cm.get("idProduct") else ""}, flags


# ---------------------------------------------------------------- TCGplayer via tcgcsv.com

TCGCSV_CATEGORY = {"en": 3, "ja": 85}
# Our promo set names -> TCGplayer's promo group names.
TCG_PROMO_GROUPS = [("swsh", "SWSH: Sword & Shield Promo Cards"), ("scarlet", "SV: Scarlet & Violet Promo Cards"),
                    ("sv black", "SV: Scarlet & Violet Promo Cards"), ("sm black", "SM Promos"), ("xy black", "XY Promos"),
                    ("bw black", "Black and White Promos"), ("hgss", "HGSS Promos"), ("dp black", "Diamond and Pearl Promos"),
                    ("wizards", "WoTC Promo"), ("nintendo", "Nintendo Promos")]


# Groups that reprint main-set cards under the same name and number with a different finish or stamp
# (theme-deck non-holos of holo rares, Cosmos holos, league stamps, World Championship decks). A scan
# alone often can't tell these from the main-set card, so any main-set match with a twin here is flagged.
TWIN_GROUPS = {1840: ("deck exclusive", "theme deck"), 2289: ("blister",), 1539: ("league", "championship stamp"),
               2282: ("world championship",)}
# Only finish-based twins are checked automatically: league stamps and World Championship borders/backs
# are visible on a scan, and flagging every card ever reprinted in a WC deck would bury the real cases.
TWIN_CHECK = (1840, 2289)


def num_parts(num):
    return tuple(strip_zeros(x).lower() for x in (num or "").split("/"))


def twins(row, group, product):
    """Products in TWIN_GROUPS with the same name and number as the main-set product we matched."""
    if group["groupId"] in TWIN_GROUPS or not card_number(product):
        return []
    want, base = num_parts(card_number(product)), re.sub(r"\s*\(.*?\)", "", product["name"]).split(" - ")[0]
    out = []
    for gid in TWIN_CHECK:
        prices = None
        for p in tcgcsv(f"3/{gid}/products") if row["language"] == "en" else []:
            if num_parts(card_number(p)) != want or sim(base, p["name"].split(" - ")[0]) < 0.85:
                continue
            tag = re.findall(r"\(([^)]*)\)", p["name"])
            if tag and sim(tag[-1], group["name"]) < 0.6 and not re.search(r"holo", tag[-1], re.I):
                continue                       # same name and number but from another set
            prices = prices or tcgcsv(f"3/{gid}/prices")
            mkt = next((x["marketPrice"] for x in prices if x["productId"] == p["productId"] and x.get("marketPrice")), None)
            out.append({"group": next(g["name"] for g in tcgcsv("3/groups") if g["groupId"] == gid),
                        "name": p["name"], "usd": mkt, "url": f"https://www.tcgplayer.com/product/{p['productId']}"})
    return out


def tcgcsv(path):
    return (get_json("https://tcgcsv.com/tcgplayer/" + path) or {}).get("results", [])


def clean_group(name):
    return re.sub(r"^[A-Za-z]{1,5}\d*[a-z]?\s*:\s*", "", name)          # "SWSH11: Lost Origin" -> "Lost Origin"


def card_number(p):
    return next((e["value"] for e in p.get("extendedData", []) if e["name"] == "Number"), "")


def first_edition(variant):
    """True for "1st Edition ..." but not for agent notes like "no 1st Edition stamp seen"."""
    v = (variant or "").lower()
    return "1st" in v and not re.search(r"\b(no|not|without|unlimited)\b[^,;)]*\b1st", v)


def tcg_subtypes(variant):
    v = (variant or "").lower()
    if first_edition(v):
        want = ["1st Edition Holofoil", "1st Edition", "1st Edition Normal"]
    elif "reverse" in v:
        want = ["Reverse Holofoil"]
    elif "holo" in v.replace("non-holo", "") or any(k in v for k in ("full art", "promo", "secret", "art rare", "gold")):
        want = ["Holofoil", "Unlimited Holofoil"]
    else:
        want = ["Normal", "Unlimited"]
    return want


def match_tcgcsv(row, hint_set=""):
    """Find the card in TCGplayer's catalog (via tcgcsv) and return its market price for the printing."""
    cat = TCGCSV_CATEGORY.get(row["language"])
    if not cat:
        return None, []
    groups = tcgcsv(f"{cat}/groups")
    code = (row["set_code"] or "").strip().lower()
    set_l = row["set_name"].lower()
    promo_group = next((gname for key, gname in TCG_PROMO_GROUPS if key in set_l), None) if "promo" in set_l else None

    said = f"{row['set_name']} {row['variant']}".lower()
    forced = next((gid for gid, keys in TWIN_GROUPS.items() if any(k in said for k in keys)), None) \
        if row["language"] == "en" else None

    def gscore(g):
        if forced:
            return 2.0 if g["groupId"] == forced else 0.0
        if promo_group and row["language"] == "en":
            return 2.0 if g["name"] == promo_group else 0.0
        gname = clean_group(g["name"])
        s1 = max(sim(row["set_name"], gname), sim(hint_set, gname) if hint_set else 0)
        # Agents often put the set in parentheses: "Gym expansion (Leaders' Stadium or ...)".
        gl = re.sub(r"[.…]+$", "", gname.lower()).strip()
        if len(gl) >= 6 and gl in unicodedata.normalize("NFKC", row["set_name"]).lower():
            s1 = max(s1, 0.9)
        abbr = (g.get("abbreviation") or "").lower()
        return s1 + (0.5 if code and abbr and (abbr == code or abbr.split(":")[0].strip() == code) else 0)

    ranked = sorted(groups, key=gscore, reverse=True)[:4]
    local, _ = parse_number(row["number"])
    # Vintage Japanese cards print a Pokedex number ("No. 054"), not a collector number: match by name.
    pokedex_no = bool(re.match(r"^\s*No\.?\s*\d", row["number"] or "", re.I))
    want_num = strip_zeros(local).lower() if local and not pokedex_no else None
    names = [re.sub(r"\s*\(.*?\)", "", row["name"])] + re.findall(r"\(([^)]*)\)", row["name"])
    # Japanese SV sets (151, Terastal Fest, ...) list Poke Ball / Master Ball mirror printings as separate products.
    ball = re.search(r"(master|pok[eé])\s*ball", row["variant"] or "", re.I)
    want_ball = ("Master Ball" if ball.group(1).lower() == "master" else "Poke Ball") if ball else None
    best = None
    for g in ranked:
        if gscore(g) < 0.5:
            continue
        for p in tcgcsv(f"{cat}/{g['groupId']}/products"):
            num = card_number(p)
            pname = re.sub(r"\s*-\s*[A-Za-z]*\d+/\w+$|\s*\(.*?\)$", "", p["name"])
            ns = max(sim(n, pname) for n in names)
            if want_num:
                pl = strip_zeros(num.split("/")[0]).lower() if num else ""
                if pl != want_num or ns < 0.5:
                    continue
                score = gscore(g) + ns
            else:
                if ns < 0.85:
                    continue
                score = gscore(g) + ns - 0.3
            pat = re.search(r"\((Master Ball|Poke Ball) Pattern\)", p["name"])
            score += 1.0 if (pat.group(1) if pat else None) == want_ball else -1.0
            if best is None or score > best[0]:
                best = (score, g, p)
    if not best:
        return None, ["tcgplayer-no-match"]
    _, g, p = best
    prices = {x["subTypeName"]: x for x in tcgcsv(f"{cat}/{g['groupId']}/prices") if x["productId"] == p["productId"]}
    want = ["Holofoil"] if re.search(r"Ball Pattern\)", p["name"]) else tcg_subtypes(row["variant"])
    sub = next((w for w in want if w in prices and prices[w].get("marketPrice")), None)
    flags = []
    if not sub:
        sub = next((k for k, x in prices.items() if x.get("marketPrice")), None)
        # TCGplayer's Japanese catalog files many one-printing cards (vintage holos included) under "Normal":
        # with only one printing listed there is nothing to mismatch.
        if sub and not (row["language"] == "ja" and len(prices) == 1):
            flags.append(f"tcgplayer-variant-fallback-{sub.replace(' ', '')}")
    if not sub:
        return {"tcg_product": p["productId"], "tcg_group": g["name"]}, flags + ["tcgplayer-no-price"]
    x = prices[sub]
    if x.get("lowPrice") and x["lowPrice"] > 1.5 * x["marketPrice"]:
        flags.append("tcgplayer-thin-market")        # cheapest listing far above "market": stale/few sales
    tw = twins(row, g, p)
    if tw:
        flags.append("alt-printing-exists")
    return {"tcg_usd": x["marketPrice"], "tcg_low_usd": x.get("lowPrice"), "tcg_subtype": sub,
            "tcg_product": p["productId"], "tcg_group": g["name"], "twins": tw,
            "tcg_url": f"https://www.tcgplayer.com/product/{p['productId']}"}, flags


# ---------------------------------------------------------------- PriceCharting (optional, paid)

def match_pricecharting(row):
    token = os.environ.get("PRICECHARTING_TOKEN")
    if not token:
        return None
    lang = "japanese " if row["language"] == "ja" else ""
    q = f"pokemon {lang}{row['set_name']} {row['name']} {row['number']}"
    d = get_json("https://www.pricecharting.com/api/product?" + urllib.parse.urlencode({"t": token, "q": q}))
    if not d or d.get("status") != "success" or not d.get("loose-price"):
        return None
    return round(d["loose-price"] / 100, 2)                      # 'loose' = ungraded, in pennies


# ---------------------------------------------------------------- current TCGplayer listings

# Market price trails falling prices, so the price is set from what comparable copies are listed for
# right now: UNDERCUT x the cheapest listing in the card's condition or better. Market data is only the
# fallback when nothing comparable is listed.
# This is the (unofficial, no sign-in) endpoint TCGplayer's own product pages use.
LISTINGS_URL = "https://mp-search-api.tcgplayer.com/v1/product/{}/listings"
LISTINGS_TTL = 12 * 3600
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
LISTINGS_MIN = 1.0    # bulk under this isn't worth a lookup
UNDERCUT = 0.90       # ask 10% under the cheapest comparable listing
OUR_SHIPPING = 1.00   # roughly what an eBay Standard Envelope buyer pays; competitors' shipping above this counts as price
FAR_BELOW = 0.5       # a floor under half the market estimate gets a human look (stale market or wrong product)
CONDITIONS = ["Near Mint", "Lightly Played", "Moderately Played", "Heavily Played", "Damaged"]
CONDITION_RANK = {"NM": 0, "LP": 1, "MP": 2, "HP": 3, "DMG": 4}
LISTING_LANG = {"en": "English", "ja": "Japanese"}
OUR_STORE = os.environ.get("TCG_STORE_NAME", "")   # our own TCGplayer listings aren't competition


def tcg_listings(product, printing, language, conditions):
    """Cheapest live listings for one printing in the given conditions, sorted by price + shipping."""
    key = hashlib.sha1(f"v2|{product}|{printing}|{language}|{','.join(conditions)}".encode()).hexdigest()
    f = ROOT / "cache" / "listings" / f"{key}.json"
    if f.exists() and time.time() - f.stat().st_mtime < LISTINGS_TTL:
        return json.loads(f.read_text())
    term = {"sellerStatus": "Live", "channelId": 0, "printing": [printing], "condition": conditions}
    if language:
        term["language"] = [language]
    body = {"filters": {"term": term, "range": {"quantity": {"gte": 1}}, "exclude": {"channelExclusion": 0}},
            "from": 0, "size": 25, "sort": {"field": "price+shipping", "order": "asc"},
            "context": {"shippingCountry": "US", "cart": {}}, "aggregations": ["listingType"]}
    req = urllib.request.Request(LISTINGS_URL.format(product), data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Origin": "https://www.tcgplayer.com",
                                          "Referer": "https://www.tcgplayer.com/", "User-Agent": BROWSER_UA})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                res = json.loads(r.read())["results"][0]
            break
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt * 2)
    out = {"total": res["totalResults"],
           "listings": [{"price": l["price"], "shipping": l.get("shippingPrice") or 0, "condition": l["condition"],
                         "quantity": int(l.get("quantity") or 1), "seller": l.get("sellerName", ""),
                         "seller_sales": l.get("sellerSales", "")}
                        for l in res["results"] if l.get("sellerName") != OUR_STORE]}
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(out))
    return out


def listing_floor(t, row):
    """Cheapest copy in the card's condition or better (a buyer would take those first), with the
    competitor's shipping beyond ours folded into the price. Returns (floor, number of such listings)."""
    if not (t.get("tcg_product") and t.get("tcg_subtype")):
        return None, 0
    conds = CONDITIONS[:CONDITION_RANK.get(row["condition"], 1) + 1]
    r = tcg_listings(int(t["tcg_product"]), t["tcg_subtype"], LISTING_LANG.get(row["language"]), conds)
    if not r["listings"]:
        return None, 0
    return min(l["price"] + max(0.0, l["shipping"] - OUR_SHIPPING) for l in r["listings"]), r["total"]


HISTORY_URL = "https://infinite-api.tcgplayer.com/price/history/{}/detailed?range={}"
HISTORY_MIN_SALES = 3   # fewer sales than this in the last quarter: look at the last year instead
LISTED_TOO_HIGH = 1.5   # cheapest listing this far above recent sales is ignored ...
OVER_SOLD = 1.20        # ... and we price at recent sales + 20% instead


def tcg_history(product, rng):
    """TCGplayer's sales history for a product: one entry per finish x condition x language, in date buckets."""
    f = ROOT / "cache" / "history" / f"{product}-{rng}.json"
    if f.exists() and time.time() - f.stat().st_mtime < LISTINGS_TTL:
        return json.loads(f.read_text())
    req = urllib.request.Request(HISTORY_URL.format(product, rng),
                                 headers={"Origin": "https://www.tcgplayer.com", "User-Agent": BROWSER_UA})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                res = json.loads(r.read()).get("result") or []
            break
        except (urllib.error.URLError, TimeoutError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt * 2)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(res))
    return res


def sold_value(t, row):
    """Median recent sale price (weighted by copies sold) for the card's finish and language, in its
    condition or better. Returns (price, number of sales, window) or (None, 0, "")."""
    if not (t.get("tcg_product") and t.get("tcg_subtype")):
        return None, 0, ""
    conds = CONDITIONS[:CONDITION_RANK.get(row["condition"], 1) + 1]
    lang = LISTING_LANG.get(row["language"])
    for rng, label in (("quarter", "90 days"), ("annual", "year")):
        sales = []
        for sku in tcg_history(int(t["tcg_product"]), rng):
            if sku["variant"] != t["tcg_subtype"] or sku["condition"] not in conds or (lang and sku["language"] != lang):
                continue
            for b in sku["buckets"]:
                q = int(b["quantitySold"] or 0)
                if q:
                    sales.append(((float(b["lowSalePrice"]) + float(b["highSalePrice"])) / 2, q))
        n = sum(q for _, q in sales)
        if n >= HISTORY_MIN_SALES:
            sales.sort()
            half, acc = n / 2, 0
            for price, q in sales:
                acc += q
                if acc >= half:
                    return price, n, label
    return None, 0, ""


# ---------------------------------------------------------------- trend (optional: --trend)

TREND = False
SELL90 = False          # --sell90: price to sell within ~13 weeks (sell90.py); replaces the 10% undercut
TREND_UNDERCUT = 0.98   # when the forecast is above the cheapest listing, ask just under it instead of 10% under
TREND_FALLING = -0.03   # a forecast fall at least this steep (per month) may price below the plain 10% undercut
TREND_CAP = 0.25        # the trend moves a price at most this far from the plain rule's price
TREND_FLOOR = 0.70      # never below this share of the yearly median ...
TREND_FLOOR_CONF = 0.5  # ... unless a confident fall in both the 3- and 12-month lines says so
CM_RISING = 0.10        # a forecast rise this big (per month) ...
CM_DISAGREE = 0.97      # ... with Cardmarket's 7-day average below this share of its 30-day one: halve the trend's weight


def trend_price(t, row, rule, floor, sold, cm_trend, flags):
    """Move the plain rule's price toward next month's forecast (trend.py), by the forecast's confidence,
    inside the guardrails above. Returns (price, details)."""
    import trend
    hist = tcg_history(int(t["tcg_product"]), "annual")
    f = trend.fit(trend.series(hist, t["tcg_subtype"], LISTING_LANG.get(row["language"]), row["condition"]))
    if "level" not in f or not f.get("confidence"):
        return rule, {"note": "trend: " + f.get("why", "no recent sales")}
    conf = f["confidence"]
    if f["monthly"] >= CM_RISING and cm_trend and cm_trend < CM_DISAGREE:
        conf /= 2
        flags.append("trend-cardmarket-disagrees")
    if f["why"].startswith("spike"):
        flags.append("trend-spike")
    # Shrink the forecast toward the last 13 weeks' median sale by confidence. Both are in this card's own
    # condition (better-condition sales scaled down), unlike `sold`, which pools better conditions as-is.
    base = f["median13"]
    ref = base * (f["forecast"] / base) ** conf
    if floor is None:
        p = ref
    elif floor > LISTED_TOO_HIGH * ref:
        p = ref * OVER_SOLD
    elif ref > floor:
        p = floor * TREND_UNDERCUT                            # rising past the cheapest copy: just undercut it
    elif f["monthly"] <= TREND_FALLING:
        p = min(ref, floor * UNDERCUT)                        # falling: down to the forecast if that's lower
    else:
        p = floor * UNDERCUT                                  # flat/rising but still under listings: the plain rule
    lo, hi = rule * (1 - TREND_CAP), rule * (1 + TREND_CAP)
    falling = conf >= TREND_FLOOR_CONF and (f["slope3"] or 0) < 0 and (f["slope12"] or 0) < 0
    if not falling:
        lo = max(lo, TREND_FLOOR * f["median12"])
    if f.get("high13"):
        hi = min(hi, max(f["high13"], rule))                  # never above the best recent sale (unless the rule is)
    capped = min(max(p, lo), max(lo, hi))
    if floor is not None and floor <= LISTED_TOO_HIGH * ref:
        capped = min(capped, floor * TREND_UNDERCUT)          # never above the cheapest comparable copy: this wins
    if abs(capped - p) > 0.005:
        flags.append("trend-capped")
    note = f"trend {f['why']}, confidence {conf:.2f}, next month ~${f['forecast']:.2f}"
    return round(capped, 2), {"monthly": f["monthly"], "confidence": round(conf, 2), "forecast": f["forecast"],
                              "note": note}


# ---------------------------------------------------------------- combine

AGREE = 1.25          # legs within 25% count as agreeing
REVIEW_MIN = 5.0      # disagreements on cards under $5 aren't worth a human look


def load_overrides():
    f = ROOT / "price_overrides.csv"
    return {r["id"]: r for r in csv.DictReader(open(f))} if f.exists() else {}


OVERRIDES = load_overrides()

EBAY_MIN_COMPS = 3      # eBay sold comps (ebay.py) needed before eBay counts as a price reference
EBAY_DISAGREE = 1.4     # our price this far above or below the eBay median gets a human look


def load_ebay():
    f = ROOT / "ebay_sold.csv"
    return {r["id"]: r for r in csv.DictReader(open(f)) if r["ebay_median_usd"] and int(r["comps"]) >= EBAY_MIN_COMPS} \
        if f.exists() else {}


EBAY = load_ebay()


def price_row(row):
    flags, m, t, pc = [], None, None, None
    try:
        if row["language"] == "en":
            m, f = match_en(row)
            flags += f
        elif row["language"] == "ja":
            m, f = match_ja(row)
            flags += f
        else:
            flags.append(f"no-price-source-for-{row['language']}")
        t, f = match_tcgcsv(row, (m or {}).get("match_set", ""))
        flags += f
        pc = match_pricecharting(row)
    except Exception as e:
        flags.append(f"error:{type(e).__name__}")
    m, t = m or {}, t or {}

    legs = {}
    if t.get("tcg_usd"):
        legs["tcg"] = t["tcg_usd"]
    elif m.get("ptcg_tcg_usd"):
        legs["tcg"] = m["ptcg_tcg_usd"]
        flags.append("tcgplayer-via-pokemontcg-stale")
    if m.get("cm_usd"):
        legs["cm"] = m["cm_usd"]
    if pc:
        legs["pc"] = pc

    vals = sorted(legs.values())
    if not vals:
        nm, basis = None, ""
    elif len(vals) == 1:
        nm, basis = vals[0], f"single source ({next(iter(legs))})"
        if vals[0] >= REVIEW_MIN:
            flags.append("single-source")
    elif vals[-1] <= AGREE * vals[0]:
        nm, basis = sum(vals) / len(vals), "sources agree: mean of " + "+".join(legs)
    else:
        # We sell to US buyers, and in spot checks against eBay sold prices TCGplayer was the
        # closer leg when they disagreed (Cardmarket runs far lower on vintage English cards).
        if "tcg" in legs:
            nm, basis = legs["tcg"], "sources disagree: using TCGplayer"
        else:
            mid = vals[len(vals) // 2] if len(vals) % 2 else (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) / 2
            nm, basis = mid, "sources disagree: median of " + "+".join(legs)
        if vals[-1] >= REVIEW_MIN:
            flags.append("sources-disagree")

    ov = OVERRIDES.get(row["id"])
    if ov and ov.get("nm_price_usd"):
        nm, basis = float(ov["nm_price_usd"]), f"manual override: {ov.get('note', '')}"
        flags = [f for f in flags if f not in ("sources-disagree", "single-source")] + ["manual-price"]
        if nm >= REVIEW_MIN and "confirmed" not in ov.get("note", "").lower():
            flags.append("single-source")          # an agent's lookup, not yet checked by a person

    out = {k: row[k] for k in ("id", "name", "language", "set_name", "number", "variant", "condition", "confidence")}
    out.update({
        "match_id": m.get("match_id", ""), "match_name": m.get("match_name", ""),
        "match_set": m.get("match_set", "") or t.get("tcg_group", ""), "tcg_group": t.get("tcg_group", ""),
        "tcg_subtype": t.get("tcg_subtype", ""),
        "tcg_usd": legs.get("tcg", ""), "tcg_low_usd": t.get("tcg_low_usd", "") or "",
        "cm_usd": legs.get("cm", ""), "pc_usd": legs.get("pc", ""),
        "nm_price_usd": round(nm, 2) if nm else "", "price_basis": basis,
    })
    mult = CONDITION_MULT.get(row["condition"], 0.7)
    est = round(nm * mult, 2) if nm else None
    floor, n, sold, sold_n = None, 0, None, 0
    if est is not None and est >= LISTINGS_MIN and not (ov and ov.get("nm_price_usd")):
        try:
            floor, n = listing_floor(t, row)
            sold, sold_n, window = sold_value(t, row)
        except Exception as e:
            flags.append(f"listings-error:{type(e).__name__}")
        cond = f"{row['condition']}-or-better"
        eb = EBAY.get(row["id"])
        ref = sold if sold is not None else float(eb["ebay_median_usd"]) if eb else est
        ref_txt = (f"median {cond} sale ${sold:.2f} ({sold_n} sold, last {window})" if sold is not None
                   else f"eBay median sale ${float(eb['ebay_median_usd']):.2f} ({eb['comps']} sold, 90 days; "
                        f"no recent TCGplayer {cond} sales)" if eb
                   else f"market estimate ${est:.2f} (no recent {cond} sales)")
        if floor is not None and floor < FAR_BELOW * est:
            flags.append("listings-far-below-market")
        if floor is None:
            if not any(f.startswith("listings-error") for f in flags):
                out["price_basis"] = f"no {cond} listing; {ref_txt}"
                est = round(ref, 2)
        elif floor > LISTED_TOO_HIGH * ref:
            out["price_basis"] = (f"cheapest {cond} listing ${floor:.2f} is over {LISTED_TOO_HIGH - 1:.0%} above "
                                  f"{ref_txt}, so {ref_txt.split(' (')[0]} + {OVER_SOLD - 1:.0%}")
            est = round(ref * OVER_SOLD, 2)
            flags.append("listings-above-sales")
        else:
            out["price_basis"] = f"{UNDERCUT:.0%} of cheapest {cond} listing ${floor:.2f}; {ref_txt}"
            est = round(floor * UNDERCUT, 2)
    out["rule_price_usd"], tr = est if est is not None else "", {}
    if TREND and est is not None and est >= LISTINGS_MIN and not (ov and ov.get("nm_price_usd")):
        try:
            est, tr = trend_price(t, row, est, floor, sold, m.get("cm_trend"), flags)
        except Exception as e:
            flags.append(f"trend-error:{type(e).__name__}")
        if tr.get("note"):
            out["price_basis"] += "; " + tr["note"]
    out["trend_monthly"] = f"{tr['monthly']:+.3f}" if tr.get("monthly") is not None else ""
    out["trend_confidence"] = tr.get("confidence", "")
    out["trend_forecast_usd"] = round(tr["forecast"], 2) if tr.get("forecast") else ""
    sv = {}
    if SELL90 and est is not None and est >= LISTINGS_MIN and not (ov and ov.get("nm_price_usd")) \
            and t.get("tcg_product") and t.get("tcg_subtype") and row["condition"] in CONDITION_RANK:
        import sell90
        try:
            est, sv = sell90.sell_price(t, row, est, flags)
        except Exception as e:
            flags.append(f"sell90-error:{type(e).__name__}")
        if sv.get("note"):
            out["price_basis"] = sv["note"]
    out["demand_per_week"] = round(sv["rate"], 3) if sv.get("rate") is not None else ""
    out["copies_ahead"] = round(sv["ahead"] / __import__("sell90").REFILL, 1) if sv.get("ahead") is not None else ""
    out["sell_prob"] = round(sv["prob"], 2) if sv.get("prob") is not None else ""
    out["sell_by_weeks"] = round(sv["weeks"], 1) if sv.get("weeks") is not None else ""
    eb = EBAY.get(row["id"])
    out["ebay_usd"], out["ebay_comps"] = (float(eb["ebay_median_usd"]), int(eb["comps"])) if eb else ("", "")
    if eb and est and not (1 / EBAY_DISAGREE <= est / float(eb["ebay_median_usd"]) <= EBAY_DISAGREE):
        flags.append("ebay-disagrees")
    out["listing_low_usd"], out["listing_count"] = (floor if floor is not None else ""), n
    out["sold_median_usd"], out["sold_count"] = (round(sold, 2) if sold is not None else ""), sold_n
    out["condition_mult"] = mult
    out["est_price_usd"] = est if est is not None else ""
    out["triage"] = ("unpriced" if est is None else "individual" if est >= INDIVIDUAL_MIN
                     else "small-lot" if est >= LOT_MIN else "bulk")
    if float(row["confidence"] or 0) < 0.75:
        flags.append("low-id-confidence")
    if ov and ov.get("nm_price_usd"):
        flags = [f for f in flags if f != "low-id-confidence"]
    out["needs_review"] = any(f in flags for f in ("sources-disagree", "low-id-confidence", "low-match-score", "ebay-disagrees",
                                                    "listings-far-below-market", "alt-printing-exists")) or \
        ("manual-price" in flags and "single-source" in flags) or \
        (est is None) or ("tcgplayer-thin-market" in flags and (est or 0) >= REVIEW_MIN) or \
        (any(f.startswith("tcgplayer-variant-fallback") for f in flags) and (est or 0) >= REVIEW_MIN)
    out["tcg_url"] = t.get("tcg_url", "")
    out["alt_printings"] = "; ".join(f"{w['group']}: {w['name']} ${w['usd'] or '?'} {w['url']}" for w in t.get("twins", []))
    out["flags"] = " ".join(flags)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--sample", type=int)
    ap.add_argument("--out", type=Path, default=ROOT / "prices.csv")
    ap.add_argument("--trend", action="store_true", help="adjust prices toward next month's forecast (trend.py)")
    ap.add_argument("--sell90", action="store_true",
                    help="price each card to sell within ~13 weeks from demand and the listing queue (sell90.py)")
    args = ap.parse_args()
    global TREND, SELL90
    TREND, SELL90 = args.trend and not args.sell90, args.sell90
    rows = list(csv.DictReader(open(ROOT / "inventory.csv")))
    if args.ids:
        rows = [r for r in rows if r["id"] in set(args.ids)]
    elif args.sample:
        step = max(1, len(rows) // args.sample)
        rows = rows[::step][:args.sample]
    if not rows:
        raise SystemExit(f"no inventory rows match --ids {' '.join(args.ids)} (pass ids as separate arguments)")
    with ThreadPoolExecutor(4) as pool:
        out = list(pool.map(price_row, rows))
    fields = list(out[0])
    if args.ids and args.out.exists():          # repricing a few cards: keep everyone else's rows
        new = {o["id"]: o for o in out}
        old = list(csv.DictReader(open(args.out)))
        out = [new.pop(r["id"], r) for r in old] + list(new.values())
    with open(args.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore", restval="")
        w.writeheader()
        w.writerows(out)
    out = [o for o in out if not args.ids or o["id"] in set(args.ids)]
    priced = [o for o in out if o["est_price_usd"] != ""]
    total = sum(o["est_price_usd"] for o in priced)
    tri = {t: sum(1 for o in out if o["triage"] == t) for t in ("individual", "small-lot", "bulk", "unpriced")}
    print(f"{len(out)} cards, {len(priced)} priced, est. total ${total:,.2f}  {tri}  -> {args.out}")


if __name__ == "__main__":
    main()
