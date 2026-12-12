"""Build summary.html: one scrollable row per card (photos | details | proposed price).

Usage: uv run summary.py
Reads inventory.csv, prices.csv, tcgplayer_listings.csv, sold.csv, keep.csv and listings/listings.json; writes summary.html and summary_thumbs/.
`uv run summary.py --public DIR` writes a self-contained copy for a static host instead: DIR/index.html plus DIR/thumbs/,
with every picture (lightbox included) served from the thumbnails, since the full-size scans stay local.
"""
import argparse
import csv
import html
import json
import math
import re
from urllib.parse import quote_plus
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from PIL import Image

import trend

ROOT = Path(__file__).parent
THUMBS = ROOT / "summary_thumbs"
BASE = ROOT            # image paths in the page are relative to this folder
PUBLIC = False         # --public: lightbox uses thumbnails, page goes to BASE/index.html
THUMB_H = 360
LANG = {"en": "English", "ja": "Japanese", "ko": "Korean"}


def thumb(job):
    src, dst = job
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        im = im.convert("RGB")
        im.thumbnail((THUMB_H * 2, THUMB_H))
        im.save(dst, quality=82)


def search_url(r):
    """TCGplayer search link for cards the pricer could not tie to one product."""
    line = "pokemon-japan" if r["language"] == "ja" else "pokemon"
    name = re.sub(r"\s*\(.*?\)", "", r["name"]).strip()
    return f"https://www.tcgplayer.com/search/{line}/product?productLineName={line}&q={quote_plus(name)}"


def page_info(page, jobs):
    """Thumbnail of the page's front scan plus each slot's box, so a row can show where its card sits."""
    d = ROOT / "work" / page
    src, meta, cards = d / "front.jpg", d / "page.json", d / "cards.json"
    if not (src.exists() and meta.exists() and cards.exists()):
        return None
    dst = THUMBS / "_pages" / f"{page}.jpg"
    jobs.append((src, dst))
    w, h = json.loads(meta.read_text())["front"]["preview_size"]
    boxes = {c["slot"]: c["front"]["box"] for c in json.loads(cards.read_text())["cards"] if c.get("front")}
    return {"thumb": str(dst.relative_to(BASE)), "full": str(dst.relative_to(BASE) if PUBLIC else src.relative_to(ROOT)),
            "w": w, "h": h, "boxes": boxes}


def scan_spot(info, slot):
    if not info:
        return None
    box = info["boxes"].get(int(slot))
    pct = None
    if box:
        x0, y0, x1, y1 = box
        pct = [round(100 * x0 / info["w"], 2), round(100 * y0 / info["h"], 2),
               round(100 * (x1 - x0) / info["w"], 2), round(100 * (y1 - y0) / info["h"], 2)]
    return {"thumb": info["thumb"], "full": info["full"], "box": pct, "ratio": info["w"] / info["h"]}


def finish(r, p):
    """One finish label per card: the matched TCGplayer printing when there is one, else the agent's words."""
    v, sub = (r["variant"] or "").lower(), p.get("tcg_subtype") or ""
    if re.search(r"(master|pok[eé])\s*ball", v):
        return "Ball pattern"
    if "1st" in v or sub.startswith("1st Edition"):
        return "1st Edition"
    if "reverse" in v or sub == "Reverse Holofoil":
        return "Reverse holo"
    if re.search(r"full.?art|art rare|illustration|alt", v):
        return "Full / alt art"
    if sub in ("Normal", "Unlimited") or "non-holo" in v or "non holo" in v:
        return "Non-holo"
    if "holo" in v or "foil" in v or sub in ("Holofoil", "Unlimited Holofoil"):
        return "Holo"
    return "Other"


RARITY_TIERS = ["Common", "Uncommon", "Rare", "Holo rare", "Ultra / special", "Promo", "Other"]


def rarity_tier(r):
    x = (r["rarity"] or "").strip()
    xl = x.lower()
    if re.fullmatch(r"c|common", xl):
        return "Common"
    if re.fullmatch(r"u|uncommon", xl):
        return "Uncommon"
    if "promo" in xl:
        return "Promo"
    if re.search(r"\b(ar|sar|sr|chr|ur|rrr?|ssr|ace|k)\b|illustration|gallery|shiny|ultra|secret|radiant|ex\b", xl):
        return "Ultra / special"
    if "holo" in xl:
        return "Holo rare"
    if xl.startswith("rare") or xl == "r":
        return "Rare"
    return "Other"


def history(p, r):
    """A year of weekly sales for the card's printing, language and condition (from price.py's cache; no
    downloads), with the 12-month trendline and next month's forecast from trend.py."""
    m = re.search(r"/product/(\d+)", p.get("tcg_url") or "")
    f = ROOT / "cache" / "history" / f"{m[1]}-annual.json" if m else None
    if not (f and f.exists() and p.get("tcg_subtype") and r["condition"] in trend.price.CONDITION_RANK):
        return None
    pts = trend.series(json.loads(f.read_text()), p["tcg_subtype"],
                       trend.price.LISTING_LANG.get(r["language"]), r["condition"])
    if not pts:
        return None
    fit = trend.fit(pts)
    pts = fit.get("kept", pts)                  # outliers trend.py ignored stay off the chart too
    out = {"pts": [[round(w, 1), round(math.exp(lp), 2), t] for w, lp, t in pts],
           "why": fit.get("why", ""), "conf": fit.get("confidence"), "monthly": fit.get("monthly"),
           "level": fit.get("level"), "forecast": fit.get("forecast"), "median12": fit.get("median12")}
    if fit.get("slope12") is not None:
        s, b = trend.theil_sen(pts)
        out["line"] = [[-52, math.exp(b - 52 * s)], [0, math.exp(b)]]
    return out


def fnum(v):
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return None


def main():
    global THUMBS, BASE, PUBLIC
    ap = argparse.ArgumentParser()
    ap.add_argument("--public", metavar="DIR", help="write a static-host copy to DIR (index.html + thumbs/)")
    args = ap.parse_args()
    if args.public:
        BASE = Path(args.public).resolve()
        THUMBS, PUBLIC = BASE / "thumbs", True
    inv = {r["id"]: r for r in csv.DictReader(open(ROOT / "inventory.csv"))}
    prices = {r["id"]: r for r in csv.DictReader(open(ROOT / "prices.csv"))}
    keep = {e["card_id"]: e for e in csv.DictReader(open(ROOT / "keep.csv"))} if (ROOT / "keep.csv").exists() else {}
    plan_file = ROOT / "listings" / "listings.json"       # eBay bulk lots (uv run listings.py)
    ebay = json.load(open(plan_file)) if plan_file.exists() else {"listings": [], "manual": []}
    lot_of = {c: l for l in ebay["listings"] for c in l["cards"]}
    held = {m["id"]: m["why"] for m in ebay["manual"]}
    sold = {e["card_id"]: e for e in csv.DictReader(open(ROOT / "sold.csv"))} if (ROOT / "sold.csv").exists() else {}
    # Where each card is on TCGplayer, from tcgplayer_listings.csv (run tcgplayer_sheet.py first).
    tcg = {}
    sheet = ROOT / "tcgplayer_listings.csv"
    for t in (csv.DictReader(open(sheet)) if sheet.exists() else []):
        for cid in t["card_ids"].split():
            tcg[cid] = t

    jobs, rows, pages = [], [], {}
    for cid, r in inv.items():
        if r["page"] not in pages:
            pages[r["page"]] = page_info(r["page"], jobs)
        p = prices.get(cid, {})
        imgs = {}
        for side in ("front", "back"):
            src = ROOT / "agent_output" / "cards" / cid / f"{side}.jpg"
            if src.exists():
                dst = THUMBS / cid / f"{side}.jpg"
                jobs.append((src, dst))
                imgs[side] = [str(dst.relative_to(BASE)), str(dst.relative_to(BASE) if PUBLIC else src.relative_to(ROOT))]
        st = tcg.get(cid, {})
        if st.get("status") == "duplicate":
            plan = {"kind": "dup", "why": st["note"]}
        elif cid in sold:
            s = sold[cid]
            plan = {"kind": "sold", "price": fnum(s["price"]), "why": f"Sold {s['date']} on {s['channel']}"
                    + (f" for ${float(s['price']):.2f}" if fnum(s["price"]) else "") + (f", order {s['order']}" if s["order"] else "")}
        elif cid in keep:
            plan = {"kind": "keep", "why": keep[cid]["reason"]}
        elif st.get("status") in ("listed", "yours", "reprice"):
            plan = {"kind": "live", "price": fnum(st["live_price"]), "row": st["row"]}
        elif cid in lot_of:
            l = lot_of[cid]
            plan = {"kind": "lot", "why": f"{l['sku']}: {len(l['cards'])} cards, lot asks ${l['price']:.2f}"}
        else:
            plan = {"kind": "off", "why": held.get(cid) or st.get("note") or "not listed"}
        flags = (p.get("flags") or "").split()
        rows.append({
            "id": cid, "page": r["page"], "name": r["name"],
            "lang": LANG.get(r["language"], r["language"]),
            "set": r["set_name"], "number": r["number"], "rarity": r["rarity"],
            "variant": r["variant"], "cond": r["condition"],
            "cond_notes": r["condition_notes"], "notes": r["notes"],
            "conf": fnum(r["confidence"]), "imgs": imgs,
            "tcg": fnum(p.get("tcg_usd")), "cm": fnum(p.get("cm_usd")),
            "nm": fnum(p.get("nm_price_usd")), "est": fnum(p.get("est_price_usd")),
            "basis": p.get("price_basis", ""), "triage": p.get("triage", ""),
            "review": p.get("needs_review") == "True", "flags": flags,
            "url": p.get("tcg_url") or search_url(r), "url_exact": bool(p.get("tcg_url")),
            "alts": p.get("alt_printings", ""), "finish": finish(r, p), "rtier": rarity_tier(r),
            "sold": fnum(p.get("sold_median_usd")), "listed": fnum(p.get("listing_low_usd")),
            "fallback": next((f.split("-")[-1] for f in flags if f.startswith("tcgplayer-variant-fallback")), ""),
            "plan": plan, "scan": scan_spot(pages[r["page"]], r["slot"]), "hist": history(p, r),
        })

    with ProcessPoolExecutor() as ex:
        list(ex.map(thumb, jobs, chunksize=16))

    total = sum(r["est"] or 0 for r in rows if r["plan"]["kind"] != "dup")
    n = lambda k: [r for r in rows if r["plan"]["kind"] == k]
    page = TEMPLATE.replace("__DATA__", json.dumps(rows, ensure_ascii=False).replace("</", "<\\/"))
    page = page.replace("__RTIERS__", json.dumps(RARITY_TIERS))
    page = page.replace("__STATS__", html.escape(
        f"{len(rows) - len(n('dup'))} cards · {len(n('live'))} live on TCGplayer (${sum(r['plan']['price'] or 0 for r in n('live')):,.0f}) · "
        f"{len(n('sold'))} sold (${sum(r['plan']['price'] or 0 for r in n('sold')):,.0f}) · {len(n('keep'))} keeping · "
        f"{len(n('lot'))} in eBay lots · {len(n('off'))} not listed · est. ${total:,.0f} market"))
    out = BASE / "index.html" if PUBLIC else ROOT / "summary.html"
    out.write_text(page)
    print(f"wrote {out} ({len(rows)} cards, {len(jobs)} thumbnails)")


TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Card Summary</title>
<style>
:root{--bg:#f6f5f2;--panel:#fff;--ink:#1d1d1f;--muted:#6b6b70;--line:#e3e1dc;--accent:#2d5bd7;
--good:#1f8a4c;--warn:#c86a00;--warn-bg:#fff3e2;--chip:#efeee9}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#141416;--panel:#1d1d20;--ink:#ececee;
--muted:#9a9aa2;--line:#2e2e33;--accent:#7a9cff;--good:#4cc27e;--warn:#f0a040;--warn-bg:#3a2a12;--chip:#2a2a2f}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
header{position:sticky;top:0;z-index:5;background:var(--bg);border-bottom:1px solid var(--line);padding:14px 20px}
h1{margin:0 0 2px;font-size:20px}
.stats{color:var(--muted);font-size:13px}
.controls{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px;align-items:center}
.controls button{font:inherit;padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--accent);cursor:pointer}
.controls select{max-width:100%;min-width:0;text-overflow:ellipsis}
.controls input,.controls select{font:inherit;padding:6px 10px;border:1px solid var(--line);border-radius:8px;
background:var(--panel);color:var(--ink)}
.controls input[type=search]{min-width:240px;flex:1;max-width:420px}
.controls label{color:var(--muted);font-size:13px;display:flex;gap:5px;align-items:center}
#count{color:var(--muted);font-size:13px;margin-left:auto}
main{padding:14px 20px 60px;display:flex;flex-direction:column;gap:10px}
.row{display:grid;grid-template-columns:auto 1fr 210px;gap:18px;background:var(--panel);border:1px solid var(--line);
border-radius:12px;padding:12px;align-items:start}
.row.review{border-left:4px solid var(--warn)}
.pics{display:flex;gap:6px}
.pics a{display:block;width:120px;height:168px;border-radius:6px;overflow:hidden;background:var(--chip)}
.pics img{width:100%;height:100%;object-fit:contain;display:block}
.pics a.scan{position:relative;width:auto;aspect-ratio:var(--r);background:var(--chip)}
.pics a.scan img{object-fit:fill}
.pics a.scan i{position:absolute;border:2px solid #e5322d;border-radius:3px;box-shadow:0 0 0 999px rgba(0,0,0,.35)}
.pics figure{margin:0;display:flex;flex-direction:column;gap:3px}
.pics figcaption{font-size:11px;color:var(--muted);text-align:center;white-space:nowrap}
.pics .none{display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:12px}
.details h2{margin:0;font-size:16px}
.sub{color:var(--muted);margin:2px 0 8px}
.chips{display:flex;flex-wrap:wrap;gap:5px;margin-bottom:8px}
.chip{background:var(--chip);border-radius:999px;padding:2px 9px;font-size:12px}
.chip.warn{background:var(--warn-bg);color:var(--warn)}
.note{color:var(--muted);font-size:12.5px;margin:3px 0 0}
.note b{color:var(--ink);font-weight:600}
.note.warnline,.note.warnline b{color:var(--warn)}.note a{color:var(--accent)}
.price{text-align:right;border-left:1px solid var(--line);padding-left:16px;height:100%}
.big{font-size:26px;font-weight:700;letter-spacing:-.5px}
.kind{font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.5px;color:var(--good)}
.kind.dup{color:var(--muted)}.kind.lot{color:var(--accent)}.kind.keep{color:var(--accent)}.kind.off{color:var(--warn)}.kind.sold{color:var(--muted)}
.legs{margin-top:8px;font-size:12.5px;color:var(--muted);display:grid;grid-template-columns:1fr auto;gap:1px 10px;text-align:left}
.legs span:nth-child(even){text-align:right;color:var(--ink);font-variant-numeric:tabular-nums}
.tcg{display:inline-block;margin-top:10px;padding:5px 10px;border:1px solid var(--accent);border-radius:8px;color:var(--accent);font-size:12.5px;font-weight:600;text-decoration:none}
.tcg:hover{background:var(--accent);color:var(--panel)}
.name{color:inherit;text-decoration:none}.name:hover{color:var(--accent);text-decoration:underline}
.row>*{min-width:0}.details{overflow-wrap:anywhere}
.lotline{font-size:12px;color:var(--muted);margin-top:4px}
#lb{position:fixed;inset:0;background:rgba(0,0,0,.88);display:none;z-index:10;grid-template-columns:minmax(0,1fr) 380px}
#lb.open{display:grid}
#stage{position:relative;display:flex;flex-direction:column;align-items:center;justify-content:center;min-width:0;min-height:0;padding:16px 64px;cursor:zoom-out}
#stage img{max-width:100%;max-height:calc(100vh - 90px);object-fit:contain;cursor:default;border-radius:4px}
#stage .cap{color:#ddd;font-size:13px;margin-top:10px;text-align:center}
#stage .cap kbd{border:1px solid #666;border-radius:4px;padding:0 5px;font:11px/1.6 inherit;color:#bbb}
.nav{position:absolute;top:50%;transform:translateY(-50%);width:44px;height:44px;border-radius:50%;border:0;
background:rgba(255,255,255,.14);color:#fff;font-size:22px;cursor:pointer}.nav:hover{background:rgba(255,255,255,.28)}
.nav.prev{left:12px}.nav.next{right:12px}
#lbclose{position:absolute;top:10px;right:12px;width:36px;height:36px;border:0;border-radius:50%;background:rgba(255,255,255,.14);color:#fff;font-size:20px;cursor:pointer}
#side{background:var(--panel);color:var(--ink);overflow-y:auto;padding:18px 18px 40px;border-left:1px solid var(--line)}
#side h3{margin:0;font-size:17px}#side h3 a{color:inherit;text-decoration:none}#side h3 a:hover{color:var(--accent)}
#side .sub{margin-bottom:10px}
#side h4{margin:16px 0 6px;font-size:12px;text-transform:uppercase;letter-spacing:.5px;color:var(--muted)}
#side .big{font-size:28px}#side .tcg{margin:4px 0 6px}
#side .ttl{font-weight:600;line-height:1.35}
#side dl{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;margin:0;font-size:13px}
#side dt{color:var(--muted)}#side dd{margin:0;text-align:right;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
#side ol{margin:0;padding-left:20px;font-size:13px}#side li{margin:2px 0}
#side li.me{font-weight:700;color:var(--accent)}#side li span{color:var(--muted)}
#side p{font-size:13px;margin:4px 0}#side p.muted{color:var(--muted)}
.chart{width:100%;height:auto;display:block}.chart text{font-size:9px;fill:var(--muted)}
.chart .grid{stroke:var(--line)}.chart .sale{fill:var(--accent);fill-opacity:.55}
.chart .trend{stroke:var(--ink);stroke-width:1.5;stroke-opacity:.6}.chart .fc{stroke:var(--warn);stroke-width:2;stroke-dasharray:4 3}
.chart .fcd{fill:var(--warn)}.chart .ours{stroke:var(--good);stroke-dasharray:2 3}.chart .ourst{fill:var(--good)}
.legs .up{color:var(--good)}.legs .down{color:var(--warn)}
@media (max-width:760px){header,main{padding-left:16px;padding-right:16px}header{position:static}
.controls input[type=search]{min-width:0;max-width:none;width:100%}
.row{grid-template-columns:1fr}.price{border-left:0;border-top:1px solid var(--line);padding:10px 0 0;text-align:left}
.pics a{flex:1;width:auto;max-width:150px;height:auto;aspect-ratio:5/7}
#lb{grid-template-columns:minmax(0,1fr);grid-template-rows:55vh minmax(0,1fr)}#stage{padding:10px 48px}#stage img{max-height:calc(55vh - 50px)}
#side{border-left:0;border-top:1px solid var(--line)}.nav{width:36px;height:36px;font-size:18px}.nav.prev{left:6px}.nav.next{right:6px}
.pics figure{flex:1;max-width:150px}.pics figure a.scan{max-width:none;width:100%;height:auto;flex:none}}
</style></head><body>
<header>
<h1>Pokémon card summary</h1>
<div class="stats">__STATS__</div>
<div class="controls">
<input type="search" id="q" placeholder="Search name, set, number, id…">
<select id="sort" title="Sort by"><option value="est">Value: high → low</option><option value="est-asc">Value: low → high</option>
<option value="id">Scan order</option><option value="name">Name</option><option value="set">Set, then number</option>
<option value="number">Collector number</option><option value="rtier">Rarity</option><option value="finish">Finish</option>
<option value="cond">Condition: best first</option><option value="cond-desc">Condition: worst first</option>
<option value="lang">Language</option><option value="conf">ID confidence: lowest first</option></select>
<select id="kind" title="Status"><option value="">All statuses</option><option value="live">Live on TCGplayer</option>
<option value="sold">Sold</option><option value="keep">Keeping</option><option value="lot">In eBay lot</option><option value="off">Not listed</option><option value="dup">Duplicate scan</option></select>
<select id="f-set" title="Set"><option value="">All sets</option></select>
<select id="f-rtier" title="Rarity"><option value="">All rarities</option></select>
<select id="f-finish" title="Finish"><option value="">All finishes</option></select>
<select id="f-cond" title="Condition"><option value="">All conditions</option></select>
<select id="f-lang" title="Language"><option value="">All languages</option></select>
<select id="f-min" title="Minimum value"><option value="">Any value</option><option value="1">$1+</option><option value="5">$5+</option>
<option value="10">$10+</option><option value="25">$25+</option><option value="50">$50+</option><option value="100">$100+</option></select>
<button id="reset" type="button">Reset</button>
<label><input type="checkbox" id="rev"> Needs review only</label>
<span id="count"></span>
</div></header>
<main id="list"></main>
<div id="lb" role="dialog" aria-modal="true" aria-label="Card photo">
<div id="stage"><button class="nav prev" type="button" aria-label="Previous picture">‹</button>
<img alt=""><div class="cap"></div>
<button class="nav next" type="button" aria-label="Next picture">›</button>
<button id="lbclose" type="button" aria-label="Close">×</button></div>
<aside id="side"></aside></div>
<script>
const DATA = __DATA__;
const STATUS = {live:"Live on TCGplayer", sold:"Sold", keep:"Keeping", lot:"In eBay lot", off:"Not listed", dup:"Duplicate scan"};
const priced = p => p.kind === "live" || p.kind === "sold";
const BY_ID = Object.fromEntries(DATA.map(c => [c.id, c]));
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const usd = v => v == null ? "—" : "$" + v.toFixed(2);
const COND = {NM:"Near Mint",LP:"Lightly Played",MP:"Moderately Played",HP:"Heavily Played",DMG:"Damaged"};

function pic(c, side){
  const i = c.imgs[side];
  return i ? `<a href="${esc(i[1])}" data-full="${esc(i[1])}"><img loading="lazy" src="${esc(i[0])}" alt="${side} of ${esc(c.name)}"></a>`
           : `<a class="none">no ${side}</a>`;
}
function scan(c){
  const s = c.scan;
  if (!s) return "";
  const b = s.box ? `<i style="left:${s.box[0]}%;top:${s.box[1]}%;width:${s.box[2]}%;height:${s.box[3]}%"></i>` : "";
  return `<figure><a class="scan" style="--r:${s.ratio}" href="${esc(s.full)}" data-full="${esc(s.full)}" title="Scanned page ${esc(c.page)}">` +
    `<img loading="lazy" src="${esc(s.thumb)}" alt="scanned page ${esc(c.page)}">${b}</a>` +
    `<figcaption>Page ${esc(c.page.replace(/^S0*/, "S"))} · card ${esc(c.id.split("-")[1].replace(/^0/, ""))}</figcaption></figure>`;
}
function row(c){
  const p = c.plan;
  const head = `<div class="kind ${p.kind}">${STATUS[p.kind]}</div>`, big = usd(priced(p) ? p.price : c.est);
  const extra = p.why ? `<div class="lotline">${esc(p.why)}</div>` : "";
  const chips = [c.lang, c.variant, c.rarity, COND[c.cond] || c.cond].filter(Boolean).map(x => `<span class="chip">${esc(x)}</span>`);
  if (c.review) chips.push(`<span class="chip warn">check price</span>`);
  if (c.conf != null && c.conf < 0.8) chips.push(`<span class="chip warn">ID ${Math.round(c.conf*100)}%</span>`);
  return `<article class="row${c.review ? " review" : ""}" data-id="${esc(c.id)}">
  <div class="pics">${pic(c,"front")}${pic(c,"back")}${scan(c)}</div>
  <div class="details">
    <h2><a class="name" href="${esc(c.url)}" target="_blank" rel="noopener" title="Open on TCGplayer">${esc(c.name)}</a></h2>
    <div class="sub">${esc(c.set)}${c.number ? " · " + esc(c.number) : ""} · <span title="scan page">${esc(c.id)}</span></div>
    <div class="chips">${chips.join("")}</div>
    ${c.cond_notes ? `<p class="note"><b>Condition:</b> ${esc(c.cond_notes)}</p>` : ""}
    ${c.alts ? `<p class="note warnline"><b>Lookalike printing:</b> ${c.alts.split("; ").map(a => { const m = a.match(/^(.*) (https:\S+)$/); return m ? `<a href="${esc(m[2])}" target="_blank" rel="noopener">${esc(m[1])}</a>` : esc(a); }).join("; ")}. Same name and number, different finish: check which one you have.</p>` : ""}
    ${c.fallback ? `<p class="note warnline"><b>Finish check:</b> TCGplayer has no ${esc(c.variant)} version of this card, so it's priced as ${esc(c.fallback.replace(/([a-z])([A-Z])/g, "$1 $2"))}.</p>` : ""}
    <p class="note"><b>Price basis:</b> ${esc(c.basis || "none")}${c.flags.length ? " · " + esc(c.flags.join(", ")) : ""}</p>
  </div>
  <div class="price">${head}<div class="big">${big}</div>${extra}
    <div class="legs"><span>TCGplayer (NM)</span><span>${usd(c.tcg)}</span>
    <span>Cardmarket (NM)</span><span>${usd(c.cm)}</span>
    <span>NM value used</span><span>${usd(c.nm)}</span>
    ${c.listed != null ? `<span>Cheapest ${esc(c.cond)}+ listing</span><span>${usd(c.listed)}</span>` : ""}
    ${c.sold != null ? `<span>Recent ${esc(c.cond)}+ sales</span><span>${usd(c.sold)}</span>` : ""}
    <span>Price used</span><span>${usd(c.est)}</span>
    ${c.hist && c.hist.monthly != null ? `<span>12-mo trend</span><span class="${c.hist.monthly >= 0 ? "up" : "down"}">${c.hist.monthly >= 0 ? "▲" : "▼"} ${Math.abs(c.hist.monthly*100).toFixed(0)}%/mo</span>` : ""}</div>
    <a class="tcg" href="${esc(c.url)}" target="_blank" rel="noopener">${c.url_exact ? "View on TCGplayer ↗" : "Search TCGplayer ↗"}</a>
  </div></article>`;
}
const COND_ORDER = ["NM","LP","MP","HP","DMG"];
const RTIERS = __RTIERS__;
const FINISHES = ["Non-holo","Holo","Reverse holo","1st Edition","Full / alt art","Ball pattern","Other"];
const FILTERS = [
  ["#f-set", c => c.set, null],
  ["#f-rtier", c => c.rtier, RTIERS],
  ["#f-finish", c => c.finish, FINISHES],
  ["#f-cond", c => c.cond, COND_ORDER, v => COND[v] || v],
  ["#f-lang", c => c.lang, null],
];
// Fill each filter from the data, with counts, in a natural order where there is one.
for (const [sel, get, order, label] of FILTERS){
  const n = {}; DATA.forEach(c => { const v = get(c) || "—"; n[v] = (n[v] || 0) + 1; });
  const keys = Object.keys(n).sort((a,b) => order ? (order.indexOf(a)+1 || 99) - (order.indexOf(b)+1 || 99) : a.localeCompare(b));
  $(sel).insertAdjacentHTML("beforeend", keys.map(k => `<option value="${esc(k)}">${esc(label ? label(k) : k)} (${n[k]})</option>`).join(""));
}
const num = c => { const m = String(c.number || "").match(/\d+/); return m ? +m[0] : 1e9; };
const rank = (arr, v) => { const i = arr.indexOf(v); return i < 0 ? 99 : i; };
const val = c => priced(c.plan) ? c.plan.price : (c.est ?? -1);
const by = (...fs) => (a,b) => { for (const f of fs){ const d = f(a,b); if (d) return d; } return 0; };
const str = g => (a,b) => String(g(a) || "").localeCompare(String(g(b) || ""));
const SORTS = {
  est: (a,b) => val(b)-val(a), "est-asc": (a,b) => val(a)-val(b), id: str(c => c.id), name: by(str(c => c.name), (a,b) => val(b)-val(a)),
  set: by(str(c => c.set), (a,b) => num(a)-num(b)), number: by((a,b) => num(a)-num(b), str(c => c.set)),
  rtier: by((a,b) => rank(RTIERS,a.rtier)-rank(RTIERS,b.rtier), (a,b) => val(b)-val(a)),
  finish: by((a,b) => rank(FINISHES,a.finish)-rank(FINISHES,b.finish), (a,b) => val(b)-val(a)),
  cond: by((a,b) => rank(COND_ORDER,a.cond)-rank(COND_ORDER,b.cond), (a,b) => val(b)-val(a)),
  "cond-desc": by((a,b) => rank(COND_ORDER,b.cond)-rank(COND_ORDER,a.cond), (a,b) => val(b)-val(a)),
  lang: by(str(c => c.lang), (a,b) => val(b)-val(a)), conf: by((a,b) => (a.conf ?? 1)-(b.conf ?? 1), (a,b) => val(b)-val(a)),
};
let SHOWN = [];
function render(){
  const q = $("#q").value.trim().toLowerCase(), kind = $("#kind").value, rev = $("#rev").checked, min = +$("#f-min").value || 0;
  const active = FILTERS.map(([sel, get]) => [get, $(sel).value]).filter(([, v]) => v);
  let r = DATA.filter(c => (!kind || c.plan.kind === kind) && (!rev || c.review) && (!min || val(c) >= min) &&
    active.every(([get, v]) => (get(c) || "—") === v) &&
    (!q || [c.id,c.name,c.set,c.number,c.variant,c.lang,c.rarity].join(" ").toLowerCase().includes(q)));
  r.sort(SORTS[$("#sort").value]);
  SHOWN = r;
  $("#list").innerHTML = r.map(row).join("");
  $("#count").textContent = `${r.length} shown · ${usd(r.reduce((t,c)=>t+(c.est||0),0))} est.`;
}
const CONTROLS = ["#q","#sort","#kind","#rev","#f-min", ...FILTERS.map(f => f[0])];
CONTROLS.forEach(id => $(id).addEventListener("input", render));
$("#reset").addEventListener("click", () => { CONTROLS.forEach(id => { const e = $(id); if (e.type === "checkbox") e.checked = false; else e.selectedIndex !== undefined && e.tagName === "SELECT" ? e.selectedIndex = 0 : e.value = ""; }); render(); });
// ---- magnified view: arrows move between pictures (left/right) and cards (up/down)
function pictures(c){
  const out = [];
  if (c.imgs.front) out.push({src: c.imgs.front[1], label: "Front"});
  if (c.imgs.back) out.push({src: c.imgs.back[1], label: "Back"});
  if (c.scan) out.push({src: c.scan.full, label: `Scanned page ${c.page.replace(/^S0*/, "S")}`});
  return out;
}
const LB = {ri: 0, pi: 0};
const kv = (k, v) => v == null || v === "" ? "" : `<dt>${esc(k)}</dt><dd>${v}</dd>`;
function trendText(t){
  if (t.monthly == null) return `${t.pts.length} sale weeks · ${t.why || "too few sales for a trend"}`;
  return `${t.monthly >= 0 ? "▲" : "▼"} ${(t.monthly*100).toFixed(0)}%/month · confidence ${Math.round((t.conf||0)*100)}% · next month ~${usd(t.forecast)}` +
    (t.why.startsWith("spike") ? " · looks like a spike" : "");
}
function chart(t, ours){
  const W = 300, H = 140, L = 34, R = 8, T = 8, B = 18;
  const ys = t.pts.map(p => p[1]).concat(t.line ? t.line.map(p => p[1]) : [], t.forecast ? [t.forecast] : [], ours ? [ours] : []);
  let lo = Math.min(...ys), hi = Math.max(...ys); const pad = (hi - lo) * 0.08 || hi * 0.1 || 1; lo = Math.max(0, lo - pad); hi += pad;
  const x = w => L + (w + 52) / 57 * (W - L - R), y = v => T + (hi - v) / (hi - lo) * (H - T - B);
  const maxN = Math.max(...t.pts.map(p => p[2]));
  let s = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="sale prices over the last year">`;
  for (const v of [lo, (lo + hi) / 2, hi]) s += `<line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" class="grid"/><text x="${L-4}" y="${y(v)+3}" text-anchor="end">${usd(v).replace(".00","")}</text>`;
  s += `<text x="${x(-52)}" y="${H-4}">12 mo ago</text><text x="${x(0)-3}" y="${H-4}" text-anchor="end">now</text><text x="${W-R}" y="${H-4}" text-anchor="end">+1 mo</text>`;
  if (ours) s += `<line x1="${L}" x2="${W-R}" y1="${y(ours)}" y2="${y(ours)}" class="ours"/><text x="${W-R}" y="${y(ours)-3}" text-anchor="end" class="ourst">our price</text>`;
  if (t.line) s += `<line x1="${x(t.line[0][0])}" y1="${y(t.line[0][1])}" x2="${x(0)}" y2="${y(t.line[1][1])}" class="trend"/>`;
  if (t.forecast && t.level) s += `<line x1="${x(0)}" y1="${y(t.level)}" x2="${x(4.33)}" y2="${y(t.forecast)}" class="fc"/><circle cx="${x(4.33)}" cy="${y(t.forecast)}" r="3" class="fcd"/>`;
  for (const [w, v, n] of t.pts) s += `<circle cx="${x(w)}" cy="${y(v)}" r="${2 + 2.5 * Math.sqrt(n / maxN)}" class="sale"><title>${usd(v)} × ${n}</title></circle>`;
  return s + `</svg>`;
}
function side(c){
  const p = c.plan;
  let h = `<h3><a href="${esc(c.url)}" target="_blank" rel="noopener">${esc(c.name)}</a></h3>
    <div class="sub">${esc(c.set)}${c.number ? " · " + esc(c.number) : ""} · ${esc(c.id)}</div>
    <div class="kind ${p.kind}">${STATUS[p.kind]}</div>
    <div class="big">${usd(priced(p) ? p.price : c.est)}</div>`;
  h += `<a class="tcg" href="${esc(c.url)}" target="_blank" rel="noopener">${c.url_exact ? "View on TCGplayer ↗" : "Search TCGplayer ↗"}</a>`;
  if (p.why) h += `<p>${esc(p.why)}</p>`;
  h += `<h4>Pricing</h4><dl>` + kv("Finish", esc(c.finish)) + kv("Condition", esc(COND[c.cond] || c.cond)) +
    kv("TCGplayer market (NM)", usd(c.tcg)) + kv("Cardmarket (NM)", usd(c.cm)) +
    (c.listed != null ? kv(`Cheapest ${c.cond}+ listing`, usd(c.listed)) : "") +
    (c.sold != null ? kv(`Recent ${c.cond}+ sales`, usd(c.sold)) : "") + kv("Price used", usd(c.est)) + `</dl>
    <p>${esc(c.basis || "")}</p>`;
  if (c.hist) h += `<h4>Sales, last 12 months (${esc(c.cond)} terms)</h4>${chart(c.hist, priced(p) ? p.price : c.est)}
    <p class="muted">${esc(trendText(c.hist))}</p>`;
  if (c.cond_notes) h += `<h4>Condition notes</h4><p>${esc(c.cond_notes)}</p>`;
  if (c.review || c.flags.length) h += `<h4>Review</h4><p class="${c.review ? "warnline" : ""}">${c.review ? "Check this card's price. " : ""}${esc(c.flags.join(", "))}</p>`;
  return h;
}
function show(){
  const c = SHOWN[LB.ri], pics = pictures(c);
  LB.pi = Math.max(0, Math.min(LB.pi, pics.length - 1));
  const pic = pics[LB.pi];
  $("#stage img").src = pic.src;
  $("#stage img").alt = `${pic.label} of ${c.name}`;
  $("#stage .cap").innerHTML = `${esc(pic.label)} · picture ${LB.pi + 1} of ${pics.length} · card ${LB.ri + 1} of ${SHOWN.length}
    &nbsp; <kbd>←</kbd><kbd>→</kbd> pictures &nbsp;<kbd>↑</kbd><kbd>↓</kbd> cards &nbsp;<kbd>Esc</kbd> close`;
  $("#side").innerHTML = side(c);
  $("#side").scrollTop = 0;
  const el = document.querySelector(`article[data-id="${CSS.escape(c.id)}"]`);
  if (el) el.scrollIntoView({block: "nearest"});
}
const isOpen = () => $("#lb").classList.contains("open");
function openLB(ri, pi){ LB.ri = ri; LB.pi = pi; $("#lb").classList.add("open"); document.body.style.overflow = "hidden"; show(); }
function closeLB(){ $("#lb").classList.remove("open"); document.body.style.overflow = ""; }
function step(dp, dr){
  if (dr){ LB.ri = Math.max(0, Math.min(SHOWN.length - 1, LB.ri + dr)); }
  else { const n = pictures(SHOWN[LB.ri]).length; LB.pi = (LB.pi + dp + n) % n; }
  show();
}
$("#list").addEventListener("click", e => {
  const a = e.target.closest("a[data-full]"); if (!a) return;
  e.preventDefault();
  const art = a.closest("article"), ri = SHOWN.findIndex(c => c.id === art.dataset.id);
  const pi = [...art.querySelectorAll(".pics a[data-full]")].indexOf(a);
  openLB(ri, Math.max(0, pi));
});
$("#stage").addEventListener("click", e => { if (e.target.id === "stage") closeLB(); });
$("#lbclose").addEventListener("click", closeLB);
$(".nav.prev").addEventListener("click", () => step(-1, 0));
$(".nav.next").addEventListener("click", () => step(1, 0));
document.addEventListener("keydown", e => {
  if (!isOpen()) return;
  const k = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[e.key];
  if (k){ e.preventDefault(); step(...k); }
  else if (e.key === "Escape") closeLB();
});
render();
</script></body></html>
"""

if __name__ == "__main__":
    main()
