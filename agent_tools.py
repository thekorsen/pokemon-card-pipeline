"""Tools for the per-page card agents (see agent_instructions.md).

    uv run agent_tools.py prep [S45 ...]   make preview images an agent can read (all pages if none given)
    uv run agent_tools.py crop S45         crop cards using the agent's boxes in work/S045/cards.json
    uv run agent_tools.py fix-backs [S45]  turn existing back crops the right way up (Poké Ball red half on top)
    uv run agent_tools.py scans            report pages with no back scan and backs with no front

pages.json maps misnumbered scans, e.g. {"S12": {"back": "S13B.jpeg"}}.

Backs are oriented automatically after cropping: the red half of the Poké Ball goes on top.

Previews are 1500 px on the long side so the agent sees them unscaled; boxes are given in
preview pixels and mapped back to the full-resolution scan, then snapped to the card's edges.
"""

import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

import extract as ex

ROOT = Path(__file__).parent
SCANS = Path.home() / "Pictures"
# CARD_RUN=<name> keeps a separate copy of an agent run (e.g. to compare models) in runs/<name>/.
RUN = os.environ.get("CARD_RUN")
WORK = ROOT / "runs" / RUN / "work" if RUN else ROOT / "work"
OUT = (ROOT / "runs" / RUN / "agent_output" if RUN else ROOT / "agent_output") / "cards"
PREVIEW_LONG = 1500


def page_key(name):
    return f"S{int(name.lstrip('Ss')):03d}"


def all_pages():
    overrides_file = ROOT / "pages.json"
    overrides = json.loads(overrides_file.read_text()) if overrides_file.exists() else {}
    return ex.find_pages(SCANS, overrides)


def scan_report():
    """Warn about scans that won't pair up: a page with no back (its cards get no back photo) and a back
    with no front (usually a misnumbered back: map it in pages.json, e.g. {"S12": {"back": "S13B.jpeg"}})."""
    import re
    raw = {}
    for f in SCANS.glob("S*.jpeg"):
        m = re.fullmatch(r"S(\d+)([FB])\.jpeg", f.name)
        if m:
            raw.setdefault(page_key(m[1]), set()).add(m[2])
    pages = all_pages()
    used = {Path(v["back"]).name for v in pages.values() if v.get("back")}
    no_back = [k for k, v in pages.items() if not v.get("back")]
    orphans = [f"S{int(k[1:])}B.jpeg" for k, sides in sorted(raw.items())
               if sides == {"B"} and f"S{int(k[1:])}B.jpeg" not in used]
    if no_back:
        print(f"WARNING no back scan (cards get no back photo): {' '.join(no_back)}")
    if orphans:
        print(f"WARNING back scans with no front (misnumbered? map them in pages.json): {' '.join(orphans)}")
    return no_back, orphans


def grid(img, step=100):
    """Overlay a labelled pixel grid so coordinates can be read off the image."""
    g = img.copy()
    h, w = g.shape[:2]
    for x in range(0, w, step):
        cv2.line(g, (x, 0), (x, h), (255, 0, 255), 1)
        cv2.putText(g, str(x), (x + 2, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 0, 255), 1)
        cv2.putText(g, str(x), (x + 2, h - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 0, 255), 1)
    for y in range(0, h, step):
        cv2.line(g, (0, y), (w, y), (255, 0, 255), 1)
        cv2.putText(g, str(y), (2, y - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 0, 255), 1)
        cv2.putText(g, str(y), (w - 34, y - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 0, 255), 1)
    return g


def prep(names):
    pages = all_pages()
    keys = [page_key(n) for n in names] if names else list(pages)
    for key in keys:
        files = pages[key]
        d = WORK / key
        d.mkdir(parents=True, exist_ok=True)
        info = {"page": key}
        for side in ("front", "back"):
            path = files.get(side)
            if not path:
                info[side] = None
                continue
            img, dpi = ex.load(path)
            scale = PREVIEW_LONG / max(img.shape[:2])
            small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            cv2.imwrite(str(d / f"{side}.jpg"), small, [cv2.IMWRITE_JPEG_QUALITY, 88])
            cv2.imwrite(str(d / f"{side}_grid.jpg"), grid(small), [cv2.IMWRITE_JPEG_QUALITY, 88])
            info[side] = {"file": str(path), "dpi": dpi, "scale": scale,
                          "preview_size": [small.shape[1], small.shape[0]]}
        (d / "page.json").write_text(json.dumps(info, indent=1))
        print(f"{key}: front={info['front'] and Path(info['front']['file']).name} "
              f"back={info['back'] and Path(info['back']['file']).name}")
    scan_report()


@lru_cache(maxsize=2)
def load_scan(path):
    return ex.load(Path(path))


def snap_task(args):
    path, box, scale, use_snap = args
    img, dpi = load_scan(path)
    return snap(img, dpi, box, scale, use_snap)


def snap(img, dpi, box, scale, use_snap=True):
    """Map a preview box to full resolution and nudge it onto the card outline if one is clearly
    there. Agents' boxes are usually within a few preview px, so snapping may only move ~1.5 mm;
    further than that it tends to latch onto toploader rims or neighbouring cards."""
    x0, y0, x1, y1 = [v / scale for v in box]
    cx, cy, bw, bh = (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0
    landscape = bw > bh
    cw, chh = ex.card_dims(dpi)
    if use_snap:
        fit = ex.refine(img, cx, cy, 0.0, landscape, cw, chh, factors=(0.98, 0.99, 1.0),
                        slack=35, angle_span=1.8)
        moved = float(np.hypot(fit["cx"] - cx, fit["cy"] - cy))
        size_ok = abs(max(fit["w"], fit["h"]) - max(bw, bh)) < 0.04 * max(bw, bh)
        if fit["score"] >= 0.55 and size_ok:
            return fit | {"snapped": True, "moved_px": round(moved)}
    else:
        fit = {"score": 0.0}
    # Outline not found: trust the agent's box as drawn.
    return {"cx": cx, "cy": cy, "angle": 0.0, "w": round(bw), "h": round(bh), "score": fit["score"],
            "landscape": landscape, "snapped": False, "moved_px": 0}


def draw_boxes(preview, fits, scale, labels):
    out = preview.copy()
    for f, label in zip(fits, labels):
        if f is None:
            continue
        pts = cv2.boxPoints(((f["cx"] * scale, f["cy"] * scale), (f["w"] * scale, f["h"] * scale), -f["angle"]))
        cv2.polylines(out, [pts.astype(np.int32)], True, (0, 0, 255) if f["snapped"] else (0, 165, 255), 2)
        cv2.putText(out, label, (int(f["cx"] * scale) - 15, int(f["cy"] * scale)), cv2.FONT_HERSHEY_SIMPLEX,
                    1.2, (0, 0, 255), 3)
    return out


def contact_sheet(rows, path, h=360):
    tiles = []
    for label, imgs in rows:
        ims = [cv2.resize(i, (int(i.shape[1] * h / i.shape[0]), h)) for i in imgs if i is not None]
        t = np.hstack(ims)
        cv2.putText(t, label, (6, 30), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 255), 3)
        tiles.append(t)
    W = max(t.shape[1] for t in tiles)
    tiles = [cv2.copyMakeBorder(t, 5, 5, 5, W - t.shape[1] + 5, cv2.BORDER_CONSTANT, value=(255, 255, 255)) for t in tiles]
    per_row = 3
    blank = np.full_like(tiles[0], 255)
    grid_rows = [np.hstack(tiles[i:i + per_row] + [blank] * (per_row - len(tiles[i:i + per_row])))
                 for i in range(0, len(tiles), per_row)]
    cv2.imwrite(str(path), np.vstack(grid_rows), [cv2.IMWRITE_JPEG_QUALITY, 85])


def back_orientation(img):
    """Which way up a card back is, from its Poké Ball: the red half belongs on top (English, modern
    Japanese and vintage Japanese backs alike; the "Pokémon" logo is printed twice, once each way, so it
    can't tell). Returns "upright", "upside-down" or "unclear" (too little red near the centre, e.g. World
    Championships backs, or red evenly split)."""
    h, w = img.shape[:2]
    win = img[int(h * 0.25):int(h * 0.75), int(w * 0.2):int(w * 0.8)].astype(int)
    b, g, r = win[..., 0], win[..., 1], win[..., 2]
    red = (r > 140) & (r - g > 60) & (r - b > 50)
    mid = red.shape[0] // 2
    top, bottom = int(red[:mid].sum()), int(red[mid:].sum())
    if top + bottom < 0.005 * red.size:
        return "unclear"
    if top > BACK_RATIO * bottom:
        return "upright"
    if bottom > BACK_RATIO * top:
        return "upside-down"
    return "unclear"


BACK_RATIO = 1.3


def fix_backs(names):
    """Re-orient existing back crops in agent_output by the Poké Ball check (all cards if no pages given)."""
    keys = {page_key(n) for n in names}
    flipped, unclear = [], []
    for f in sorted(OUT.glob("*/back.jpg")):
        cid = f.parent.name
        if keys and cid.split("-")[0] not in keys:
            continue
        img = cv2.imread(str(f))
        o = back_orientation(img)
        if o == "upside-down":
            cv2.imwrite(str(f), cv2.rotate(img, cv2.ROTATE_180), [cv2.IMWRITE_JPEG_QUALITY, 92])
            flipped.append(cid)
        elif o == "unclear":
            unclear.append(cid)
    print(f"turned {len(flipped)} backs the right way up; {len(unclear)} unclear (check by eye): {' '.join(unclear)}")


def crop(name):
    key = page_key(name)
    d = WORK / key
    info = json.loads((d / "page.json").read_text())
    spec = json.loads((d / "cards.json").read_text())
    imgs = {s: ex.load(Path(info[s]["file"])) if info.get(s) else (None, None) for s in ("front", "back")}

    # Snap every box in parallel; each worker loads the scan once.
    tasks = [(info[side]["file"], card[side]["box"], info[side]["scale"], card[side].get("snap", True))
             for card in spec["cards"] for side in ("front", "back") if card.get(side) and info.get(side)]
    with ProcessPoolExecutor(3) as pool:
        snapped = dict(zip([(t[0], tuple(t[1])) for t in tasks], pool.map(snap_task, tasks)))

    results, sheet, fits = [], [], {"front": [], "back": []}
    for card in spec["cards"]:
        cid = f"{key}-{int(card['slot']):02d}"
        cdir = OUT / cid
        cdir.mkdir(parents=True, exist_ok=True)
        rec, shown = {"id": cid, "slot": card["slot"]}, []
        for side in ("front", "back"):
            s = card.get(side)
            img, dpi = imgs[side]
            if not s or img is None:
                fits[side].append(None)
                shown.append(None)
                continue
            fit = snapped[(info[side]["file"], tuple(s["box"]))]
            upright = ex.rot(ex.crop_card(img, fit), int(s.get("rotation", 0)) % 360)
            auto = ""
            if side == "back":                   # the agent's back rotation is advisory: the Poké Ball decides
                o = back_orientation(upright)
                if o == "upside-down":
                    upright, auto = cv2.rotate(upright, cv2.ROTATE_180), "turned 180 by Poke Ball check"
                elif o == "unclear":
                    auto = "Poke Ball check unclear: confirm rotation by eye"
            cv2.imwrite(str(cdir / f"{side}.jpg"), upright, [cv2.IMWRITE_JPEG_QUALITY, 92])
            fits[side].append(fit)
            shown.append(upright)
            rec[side] = {k: fit[k] for k in ("cx", "cy", "angle", "w", "h", "score", "snapped", "moved_px")} | \
                        {"rotation": int(s.get("rotation", 0)) % 360, "auto": auto}
        sheet.append((str(card["slot"]), shown))
        results.append(rec)

    for side in ("front", "back"):
        if info.get(side):
            preview = cv2.imread(str(d / f"{side}.jpg"))
            labels = [str(c["slot"]) for c in spec["cards"]]
            cv2.imwrite(str(d / f"check_{side}.jpg"), draw_boxes(preview, fits[side], info[side]["scale"], labels))
    contact_sheet(sheet, d / "contact.jpg")
    (d / "crops.json").write_text(json.dumps(results, indent=1))
    for r in results:
        parts = []
        for side in ("front", "back"):
            if side in r:
                f = r[side]
                parts.append(f"{side}: {'snapped' if f['snapped'] else 'your box used as is'} "
                             f"score={f['score']:.2f} moved={f['moved_px']}px" + (f" ({f['auto']})" if f.get("auto") else ""))
        print(f"slot {r['slot']}: " + "; ".join(parts))
    print(f"Check: {d / 'check_front.jpg'}, {d / 'check_back.jpg'}, {d / 'contact.jpg'}")


if __name__ == "__main__":
    cmd, *rest = sys.argv[1:] or ["help"]
    if cmd == "prep":
        prep(rest)
    elif cmd == "crop" and rest:
        crop(rest[0])
    elif cmd == "scans":
        scan_report()
    elif cmd == "fix-backs":
        fix_backs(rest)
    else:
        print(__doc__)
