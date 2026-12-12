"""Image helpers used by agent_tools.py (edge snapping, straight crops, rotation).

Its standalone mode below was the first, pure-OpenCV pipeline; it was replaced by one agent per page
(see the ingest-cards skill and agent_instructions.md) and its old output is in archive/. Don't use it to
ingest cards.

Original description: find every card on each scanned page, crop it straight, turn it upright,
and pair each front with its back.

Usage:
    uv run extract.py                      # process new pages in ~/Pictures
    uv run extract.py --pages S45 S46      # only these pages
    uv run extract.py --force              # redo pages already processed

Scans are expected as S<n>F.jpeg / S<n>B.jpeg (front / back of the same sheet).
`pages.json` can override which files make up a page, e.g. {"S12": {"back": "S13B.jpeg"}}.

Output (under --out, default ./output):
    cards/<page>-<nn>/front.jpg, back.jpg   upright crops with a small margin around the card
    pages/<page>.json                       per-page detection results
    pages/<page>_F.jpg, <page>_B.jpg        downscaled scans with detections drawn on
    manifest.json                           all cards, merged
    review.html                             contact sheet for eyeballing the crops
"""

import argparse
import json
import re
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

# Standard Pokemon card: 63.5 x 88.9 mm. Scans measured ~63.6 x 88.5 mm.
CARD_W_MM, CARD_H_MM = 63.5, 88.5
COARSE_SCALE = 0.25
FINE_SCALE = 0.5
MIN_SCORE = 0.45          # fraction of the card outline that must lie on image edges
MARGIN = 0.06             # crop margin around the card, as a fraction of card width


# ---------------------------------------------------------------- detection

def edge_map(gray):
    """Two edge maps: channel 0 holds edges of vertical lines, channel 1 of horizontal lines.
    Splitting by direction stops text and artwork from lining up with a card outline."""
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(blur, 20, 60) > 0
    gx = np.abs(cv2.Sobel(blur, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(blur, cv2.CV_32F, 0, 1, ksize=3))
    k = np.ones((3, 3), np.uint8)
    vert = cv2.dilate((edges & (gx > gy)).astype(np.uint8), k)
    horiz = cv2.dilate((edges & (gy >= gx)).astype(np.uint8), k)
    return np.dstack([vert, horiz]).astype(np.float32)


def outline_scores(E, w, h):
    """score[y, x] = fraction of the w x h rectangle outline with top-left (x, y) lying on edges."""
    H, W = E.shape[:2]
    ny, nx = H - h, W - w
    if ny <= 0 or nx <= 0:
        return None
    Ev, Eh = E[..., 0], E[..., 1]
    cv = np.vstack([np.zeros((1, W), np.float32), np.cumsum(Ev, axis=0)])
    vs = cv[h:, :] - cv[:-h, :]                       # vs[y, x] = E[y:y+h, x].sum()
    ch = np.hstack([np.zeros((H, 1), np.float32), np.cumsum(Eh, axis=1)])
    hs = ch[:, w:] - ch[:, :-w]                       # hs[y, x] = E[y, x:x+w].sum()
    s = vs[:ny, :nx] + vs[:ny, w:w + nx] + hs[:ny, :nx] + hs[h:h + ny, :nx]
    return s / (2 * (w + h))


def contrast_scores(E, w, h, rings, ring_weight=0.8):
    """Outline score minus the edge density on rings just outside it (cards sit on plain
    paper or plastic, while card-sized shapes inside artwork have busy surroundings).
    Index [y, x] is the card top-left offset by D = max(rings)."""
    D = max(rings)
    H, W = E.shape[:2]
    ny, nx = H - h - 2 * D, W - w - 2 * D
    if ny <= 0 or nx <= 0:
        return None, D
    s = outline_scores(E, w, h)[D:D + ny, D:D + nx]
    out = sum(outline_scores(E, w + 2 * d, h + 2 * d)[D - d:D - d + ny, D - d:D - d + nx] for d in rings)
    return s - ring_weight * out / len(rings), D


def rotate(img, angle, center):
    M = cv2.getRotationMatrix2D(center, angle, 1.0)
    return cv2.warpAffine(img, M, (img.shape[1], img.shape[0]), flags=cv2.INTER_LINEAR), M


def search(E, sizes, angles, rings, ring_weight=0.8, max_peaks=40, min_score=MIN_SCORE * 0.7):
    """Return candidate rectangles (score, cx, cy, angle, w, h) in E's coordinates."""
    H, W = E.shape[:2]
    c = (W / 2, H / 2)
    cands = []
    for a in angles:
        Er, M = rotate(E, a, c) if a else (E, cv2.getRotationMatrix2D(c, 0, 1.0))
        Minv = cv2.invertAffineTransform(M)
        for w, h in sizes:
            S, D = contrast_scores(Er, w, h, rings, ring_weight)
            if S is None:
                continue
            k = max(3, int(min(w, h) * 0.3)) | 1
            peaks = (S >= cv2.dilate(S, np.ones((k, k), np.uint8))) & (S >= min_score)
            ys, xs = np.nonzero(peaks)
            if len(ys) > max_peaks:
                top = np.argpartition(-S[ys, xs], max_peaks)[:max_peaks]
                ys, xs = ys[top], xs[top]
            for y, x in zip(ys, xs):
                rx, ry = x + D + w / 2, y + D + h / 2
                ox, oy = Minv @ np.array([rx, ry, 1.0])
                cands.append((float(S[y, x]), ox, oy, a, w, h))
    return cands


def overlap(a, b):
    """Intersection area over the smaller box (angles are small, so treat boxes as upright)."""
    ix = min(a[1] + a[4] / 2, b[1] + b[4] / 2) - max(a[1] - a[4] / 2, b[1] - b[4] / 2)
    iy = min(a[2] + a[5] / 2, b[2] + b[5] / 2) - max(a[2] - a[5] / 2, b[2] - b[5] / 2)
    return max(ix, 0) * max(iy, 0) / min(a[4] * a[5], b[4] * b[5])


def nms(cands, max_overlap=0.15):
    keep = []
    for cand in sorted(cands, reverse=True):
        if all(overlap(cand, k) <= max_overlap for k in keep):
            keep.append(cand)
    return keep


def card_dims(dpi):
    return CARD_W_MM * dpi / 25.4, CARD_H_MM * dpi / 25.4


def detect_cards(img, dpi):
    """Find card rectangles on a page. Returns dicts with full-res cx, cy, angle, w, h, score."""
    cw, chh = card_dims(dpi)

    # Coarse pass over the whole page.
    s = COARSE_SCALE
    small = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    pad = 40
    E = edge_map(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
    E = cv2.copyMakeBorder(E, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=(0, 0))
    sizes = []
    for f in (0.98, 1.0, 1.02):
        w, h = round(cw * s * f), round(chh * s * f)
        sizes += [(w, h), (h, w)]                     # portrait and landscape
    cands = search(E, sizes, np.arange(-4, 4.01, 0.5), rings=(5, 8))
    found = [c for c in nms(cands) if c[0] >= MIN_SCORE]

    # Fine pass around each hit.
    cards = []
    for score, cx, cy, a, w, h in found:
        cx, cy = (cx - pad) / s, (cy - pad) / s
        landscape = w > h
        cards.append(refine(img, cx, cy, a, landscape, cw, chh) | {"coarse_score": round(score, 3)})
    # Drop "cards" fitted to empty glass (scanner-lid texture can outline a card-sized patch).
    cards = [c for c in cards if not is_blank(img, c)]
    # All cards on a page are the same size, so refit each at the page's median size.
    if len(cards) >= 3:
        f = float(np.median([c["size_factor"] for c in cards]))
        cards = [refine(img, c["cx"], c["cy"], c["angle"], c["landscape"], cw, chh, factors=(f - 0.005, f, f + 0.005))
                 | {"coarse_score": c["coarse_score"]} for c in cards]
    return cards


def is_blank(img, card):
    patch = cv2.cvtColor(crop_card(img, card), cv2.COLOR_BGR2GRAY)
    h, w = patch.shape
    inner = cv2.resize(patch[h // 5:-h // 5, w // 5:-w // 5], None, fx=0.1, fy=0.1, interpolation=cv2.INTER_AREA)
    return float(inner.std()) < 6 and float(inner.mean()) > 200


def refine(img, cx, cy, angle, landscape, cw, chh, factors=np.arange(0.975, 1.0251, 0.005),
           slack=120, angle_span=0.6):
    s = FINE_SCALE
    # slack: how far (full-res px) the fit may move from (cx, cy)
    bw, bh = (chh, cw) if landscape else (cw, chh)
    hx, hy = int(bw / 2 + 2.5 * slack), int(bh / 2 + 2.5 * slack)
    x0, y0 = max(0, int(cx - hx)), max(0, int(cy - hy))
    crop = img[y0:int(cy + hy), x0:int(cx + hx)]
    small = cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    E = edge_map(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
    sizes = []
    for f in factors:
        w, h = round(cw * s * f), round(chh * s * f)
        sizes.append((h, w) if landscape else (w, h))
    cands = search(E, sizes, np.arange(angle - angle_span, angle + angle_span + 0.01, 0.15), rings=(10, 16), ring_weight=0.8,
                   min_score=-1.0)
    ex, ey = (cx - x0) * s, (cy - y0) * s
    near = [c for c in cands if np.hypot(c[1] - ex, c[2] - ey) <= slack * s]
    if not near:                                      # nothing to snap to: keep the estimate
        w, h = sizes[len(sizes) // 2]
        near = [(0.0, ex, ey, angle, w, h)]
    score, fx, fy, a, w, h = max(near)
    return {
        "cx": round(fx / s + x0, 1), "cy": round(fy / s + y0, 1), "angle": round(float(a), 2),
        "w": round(w / s), "h": round(h / s), "score": round(score, 3),
        "size_factor": round(max(w, h) / s / chh, 4),
        "landscape": bool(landscape),
    }


def crop_card(img, card):
    """Cut the card out straight, with a margin, at native resolution."""
    w, h = card["w"], card["h"]
    m = int(min(w, h) * MARGIN)
    ow, oh = w + 2 * m, h + 2 * m
    M = cv2.getRotationMatrix2D((card["cx"], card["cy"]), card["angle"], 1.0)
    M[0, 2] += ow / 2 - card["cx"]
    M[1, 2] += oh / 2 - card["cy"]
    return cv2.warpAffine(img, M, (ow, oh), flags=cv2.INTER_CUBIC, borderValue=(255, 255, 255))


# ---------------------------------------------------------------- orientation (macOS Vision OCR)

def ocr(img, max_side=None):
    """macOS Vision OCR. Returns (text, confidence, (dx, dy)) where (dx, dy) is the reading
    direction of the line in image coordinates (x right, y up). Vision reads rotated text
    without being told, so the direction is what reveals which way up the card is."""
    import Vision
    from Foundation import NSData

    if max_side and max(img.shape[:2]) > max_side:
        f = max_side / max(img.shape[:2])
        img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    aspect = img.shape[1] / img.shape[0]
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    data = NSData.dataWithBytes_length_(buf.tobytes(), len(buf))
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setRecognitionLanguages_(["en-US", "ja-JP"])
    req.setUsesLanguageCorrection_(True)
    req.setAutomaticallyDetectsLanguage_(True)       # without this, Japanese comes out as garbage
    handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
    handler.performRequests_error_([req], None)
    lines = []
    for obs in req.results() or []:
        cand = obs.topCandidates_(1)
        if cand:
            tl, tr = obs.topLeft(), obs.topRight()
            lines.append((str(cand[0].string()), float(cand[0].confidence()),
                          ((tr.x - tl.x) * aspect, tr.y - tl.y)))
    return lines


ROTATIONS = {0: None, 90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
# Rotation that makes text read left-to-right, keyed by the direction text currently reads.
FIX_FOR_DIRECTION = {0: 0, 180: 180, 90: 90, -90: 270}


def rot(img, deg):
    return img if deg == 0 else cv2.rotate(img, ROTATIONS[deg])


def orientation_evidence(crop, landscape):
    """Weighted vote over OCR'd lines for each rotation that turns the card portrait."""
    options = (90, 270) if landscape else (0, 180)
    votes = dict.fromkeys(options, 0.0)
    for text, conf, (dx, dy) in ocr(crop, max_side=1200):
        if conf < 0.5 or len(text) < 3:
            continue
        theta = np.degrees(np.arctan2(dy, dx))
        direction = min(FIX_FOR_DIRECTION, key=lambda d: abs((theta - d + 180) % 360 - 180))
        fix = FIX_FOR_DIRECTION[direction]
        if fix in votes:
            votes[fix] += len(text) * conf
    return votes


def choose_rotations(votes_list):
    """Each card follows its own text; cards with little text follow the page majority."""
    page = {}
    for v in votes_list:
        for d, s in v.items():
            page[d] = page.get(d, 0) + s
    out = []
    for v in votes_list:
        (d1, s1), (_, s2) = sorted(v.items(), key=lambda kv: -kv[1])
        if s1 >= 10 and s1 >= 3 * s2:
            out.append((d1, "ocr"))
        else:
            out.append((max(v, key=lambda d: page.get(d, 0)), "page-majority"))
    return out


# ---------------------------------------------------------------- pairing

CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
FLIPS = {                     # where a card's back lands, and whether its tilt changes sign
    "same": (lambda x, y, W, H: (x, y), 1),
    "mirror-lr": (lambda x, y, W, H: (W - x, y), -1),
    "mirror-tb": (lambda x, y, W, H: (x, H - y), -1),
    "rotate-180": (lambda x, y, W, H: (W - x, H - y), 1),
}


def front_language(lines):
    text = "".join(t for t, c, _ in lines if c >= 0.3)
    return "ja" if len(CJK.findall(text)) >= 4 else "en"


def back_style(crop):
    """Colour of the back's border: 'blue' (English, vintage Japanese) or 'gold' (modern Japanese)."""
    h, w = crop.shape[:2]
    m, b = int(min(h, w) * MARGIN / (1 + 2 * MARGIN)), int(min(h, w) * 0.04)
    ring = np.ones((h, w), bool)
    ring[m + b:h - m - b, m + b:w - m - b] = False
    ring[:m, :] = ring[h - m:, :] = ring[:, :m] = ring[:, w - m:] = False
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)[ring]
    hsv = hsv[hsv[:, 1] > 60]
    if len(hsv) < 100:
        return "unknown"
    blue = np.mean((hsv[:, 0] >= 90) & (hsv[:, 0] <= 135))
    gold = np.mean((hsv[:, 0] >= 8) & (hsv[:, 0] <= 35))
    return "blue" if blue > 0.5 else "gold" if gold > 0.5 else "unknown"


def style_agreement(lang, style):
    # English cards always have blue backs; modern Japanese gold, vintage Japanese blue.
    return {("en", "blue"): 1, ("en", "gold"): -2, ("ja", "gold"): 2, ("ja", "blue"): 0}.get((lang, style), 0)


def find_backs(bimg, bdpi, fronts, langs):
    """Detect cards on the back scan, then work out how the sheet was turned over: for each
    possible flip, match detected backs to where each front's back should be. More matches wins,
    then border colours that agree with the front languages, then closer positions; if still
    tied (a symmetric grid of identical backs), assume each card was turned over where it lay.
    Fronts with no detected back get one fitted at the predicted spot."""
    cw, chh = card_dims(bdpi)
    W, H = bimg.shape[1], bimg.shape[0]
    detected = detect_cards(bimg, bdpi)
    styles = [back_style(crop_card(bimg, b)) for b in detected]
    tol = min(cw, chh) * 0.5
    options = []
    for name, (fn, sign) in FLIPS.items():
        pairs = []
        for i, f in enumerate(fronts):
            px, py = fn(f["cx"], f["cy"], W, H)
            for j, b in enumerate(detected):
                d = np.hypot(px - b["cx"], py - b["cy"])
                if d < tol and b["landscape"] == f["landscape"]:
                    pairs.append((d, i, j))
        match, used = {}, set()
        for d, i, j in sorted(pairs):
            if i not in match and j not in used:
                match[i] = (j, d); used.add(j)
        agree = sum(style_agreement(langs[i], styles[j]) for i, (j, _) in match.items())
        dist = float(np.mean([d for _, d in match.values()])) if match else 1e9
        options.append({"flip": name, "match": match, "n": len(match), "agree": agree, "dist": dist})
    top_n = max(o["n"] for o in options)
    cands = [o for o in options if o["n"] == top_n]
    top_agree = max(o["agree"] for o in cands)
    cands = [o for o in cands if o["agree"] == top_agree]
    best_dist = min(o["dist"] for o in cands)
    cands = [o for o in cands if o["dist"] <= best_dist * 1.6 + 30]   # positions alone are rarely decisive
    pick = next((o for o in cands if o["flip"] == "same"), cands[0])
    ambiguous = len(cands) > 1

    fn, sign = FLIPS[pick["flip"]]
    f_med = float(np.median([c["size_factor"] for c in fronts]))
    backs, back_styles, sources = [], [], []
    for i, f in enumerate(fronts):
        if i in pick["match"]:
            j, _ = pick["match"][i]
            backs.append(detected[j]); back_styles.append(styles[j]); sources.append("detected")
        else:
            x, y = fn(f["cx"], f["cy"], W, H)
            b = refine(bimg, x, y, sign * f["angle"], f["landscape"], cw, chh, factors=(f_med - 0.005, f_med, f_med + 0.005))
            backs.append(b); back_styles.append(back_style(crop_card(bimg, b))); sources.append("predicted")
    pick = pick | {"backs": backs, "styles": back_styles, "sources": sources}
    return pick, ambiguous, options


def reading_order(cards):
    """Sort detections into rows (top to bottom), then left to right."""
    if not cards:
        return []
    rows, row_h = [], min(min(c["w"], c["h"]) for c in cards) * 0.5
    for c in sorted(cards, key=lambda c: c["cy"]):
        if rows and abs(c["cy"] - np.mean([r["cy"] for r in rows[-1]])) < row_h:
            rows[-1].append(c)
        else:
            rows.append([c])
    ordered = []
    for r, row in enumerate(rows):
        for col, c in enumerate(sorted(row, key=lambda c: c["cx"])):
            ordered.append(c | {"row": r + 1, "col": col + 1})
    return ordered


# ---------------------------------------------------------------- page processing

def load(path):
    img = cv2.imread(str(path))
    dpi = Image.open(path).info.get("dpi", (600, 600))[0]
    return img, float(dpi) if dpi and dpi >= 150 else 600.0


def draw(img, cards, labels, path):
    s = 0.2
    small = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    for c, label in zip(cards, labels):
        box = cv2.boxPoints(((c["cx"] * s, c["cy"] * s), (c["w"] * s, c["h"] * s), -c["angle"]))
        cv2.polylines(small, [box.astype(np.int32)], True, (0, 0, 255), 3)
        cv2.putText(small, label, (int(c["cx"] * s) - 30, int(c["cy"] * s)),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 0, 255), 4)
    cv2.imwrite(str(path), small, [cv2.IMWRITE_JPEG_QUALITY, 85])


def process_page(page, front_path, back_path, out):
    cards_dir, pages_dir = out / "cards", out / "pages"
    fimg, fdpi = load(front_path)
    fronts = reading_order(detect_cards(fimg, fdpi))
    fcrops = [crop_card(fimg, c) for c in fronts]
    frot = choose_rotations([orientation_evidence(c, f["landscape"]) for c, f in zip(fcrops, fronts)])
    uprights = [rot(c, r) for c, (r, _) in zip(fcrops, frot)]
    ocrs = [ocr(u, max_side=2400) for u in uprights]
    langs = [front_language(o) for o in ocrs]

    warnings, bimg, backs, pick = [], None, [], None
    if back_path and fronts:
        bimg, bdpi = load(back_path)
        pick, ambiguous, options = find_backs(bimg, bdpi, fronts, langs)
        backs = pick["backs"]
        if ambiguous:
            warnings.append(f"front/back pairing could not be confirmed (assumed '{pick['flip']}')")
    bcrops = [crop_card(bimg, b) for b in backs]
    brot = choose_rotations([orientation_evidence(c, b["landscape"]) for c, b in zip(bcrops, backs)])

    records = []
    for i, f in enumerate(fronts):
        cid = f"{page}-{i + 1:02d}"
        d = cards_dir / cid
        d.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(d / "front.jpg"), uprights[i], [cv2.IMWRITE_JPEG_QUALITY, 92])
        rec = {
            "id": cid, "page": page, "row": f["row"], "col": f["col"], "language": langs[i],
            "front": {"file": front_path.name, "rotation": frot[i][0], "rotation_source": frot[i][1],
                      **{k: f[k] for k in ("cx", "cy", "angle", "w", "h", "score")}},
            "front_ocr": [t for t, c, _ in ocrs[i] if c >= 0.3],
            "back": None, "flags": [],
        }
        if backs:
            b = backs[i]
            cv2.imwrite(str(d / "back.jpg"), rot(bcrops[i], brot[i][0]), [cv2.IMWRITE_JPEG_QUALITY, 92])
            rec["back"] = {"file": back_path.name, "rotation": brot[i][0], "rotation_source": brot[i][1],
                           "style": pick["styles"][i], "source": pick["sources"][i], **{k: b[k] for k in ("cx", "cy", "angle", "w", "h", "score")}}
            if pick["sources"][i] == "predicted":
                rec["flags"].append("back-position-predicted")
            if style_agreement(langs[i], pick["styles"][i]) < 0:
                rec["flags"].append("back-style-mismatch")
        else:
            rec["flags"].append("no-back")
        if f["score"] < 0.6:
            rec["flags"].append("weak-outline")
        if frot[i][1] != "ocr":
            rec["flags"].append("rotation-guessed")
        records.append(rec)

    draw(fimg, fronts, [f"{i + 1}" for i in range(len(fronts))], pages_dir / f"{page}_F.jpg")
    if bimg is not None:
        draw(bimg, backs, [f"{i + 1}" for i in range(len(backs))], pages_dir / f"{page}_B.jpg")

    result = {"page": page, "front": front_path.name, "back": back_path.name if back_path else None,
              "flip": pick["flip"] if pick else None, "n_front": len(fronts), "n_back": len(backs),
              "flip_options": [{k: o[k] for k in ("flip", "n", "agree", "dist")} for o in options] if pick else [],
              "warnings": warnings, "cards": records}
    (pages_dir / f"{page}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False))
    return result


def find_pages(scans, overrides):
    pages = {}
    for p in scans.glob("S*.jpeg"):
        m = re.fullmatch(r"S(\d+)([FB])\.jpeg", p.name)
        if m:
            pages.setdefault(f"S{int(m[1]):03d}", {})["front" if m[2] == "F" else "back"] = p
    for page, files in overrides.items():
        key = f"S{int(page.lstrip('S')):03d}"
        for side, name in files.items():
            pages.setdefault(key, {})[side] = scans / name if name else None
    # Pages with no front scan (e.g. a back that pages.json moved elsewhere) are skipped.
    return {k: v for k, v in sorted(pages.items()) if v.get("front")}


def write_review(out, results):
    rows = []
    for r in results:
        warn = "".join(f"<div class=warn>⚠ {w}</div>" for w in r["warnings"])
        cells = []
        for c in r["cards"]:
            back = f"<img src='cards/{c['id']}/back.jpg'>" if c["back"] else "<div class=missing>no back</div>"
            flags = " ".join(c["flags"])
            cells.append(f"<figure><div class=pair><img src='cards/{c['id']}/front.jpg'>{back}</div>"
                         f"<figcaption>{c['id']} <span class=flags>{flags}</span></figcaption></figure>")
        rows.append(f"<section><h2>{r['page']} <small>{r['front']} / {r['back']} · flip: {r['flip']} · "
                    f"{r['n_front']} front, {r['n_back']} back</small></h2>{warn}"
                    f"<div class=grid>{''.join(cells)}</div></section>")
    html = f"""<!doctype html><meta charset=utf-8><title>Card crops</title>
<style>
body{{font:14px system-ui;margin:16px;background:#f4f4f4}} h2 small{{font-weight:400;color:#666}}
.grid{{display:flex;flex-wrap:wrap;gap:12px}} figure{{margin:0;background:#fff;padding:6px;border-radius:6px}}
.pair{{display:flex;gap:4px}} img{{height:220px}} .missing{{width:157px;height:220px;display:grid;place-items:center;background:#eee;color:#999}}
.flags{{color:#c00}} .warn{{color:#c00;margin:4px 0}}
</style>{''.join(rows)}"""
    (out / "review.html").write_text(html)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scans", type=Path, default=Path.home() / "Pictures")
    ap.add_argument("--out", type=Path, default=Path(__file__).parent / "output")
    ap.add_argument("--pages", nargs="*", help="e.g. S45 S46")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    overrides_file = Path(__file__).parent / "pages.json"
    overrides = json.loads(overrides_file.read_text()) if overrides_file.exists() else {}
    pages = find_pages(args.scans, overrides)
    if args.pages:
        want = {f"S{int(p.lstrip('Ss')):03d}" for p in args.pages}
        pages = {k: v for k, v in pages.items() if k in want}
    (args.out / "pages").mkdir(parents=True, exist_ok=True)
    (args.out / "cards").mkdir(parents=True, exist_ok=True)

    todo = {k: v for k, v in pages.items() if args.force or not (args.out / "pages" / f"{k}.json").exists()}
    print(f"{len(pages)} pages found, {len(todo)} to process")
    with ProcessPoolExecutor(args.workers) as ex:
        futs = {ex.submit(process_page, k, v["front"], v.get("back"), args.out): k for k, v in todo.items()}
        for fut in as_completed(futs):
            k = futs[fut]
            try:
                r = fut.result()
                print(f"{k}: {r['n_front']} front / {r['n_back']} back, flip={r['flip']} {'; '.join(r['warnings'])}")
            except Exception as e:
                print(f"{k}: FAILED {e!r}", file=sys.stderr)

    results = [json.loads(p.read_text()) for p in sorted((args.out / "pages").glob("S*.json"))]
    cards = [c for r in results for c in r["cards"]]
    (args.out / "manifest.json").write_text(json.dumps(cards, indent=1, ensure_ascii=False))
    write_review(args.out, results)
    flagged = sum(1 for c in cards if c["flags"])
    print(f"{len(cards)} cards total, {flagged} flagged. Review: {args.out / 'review.html'}")


if __name__ == "__main__":
    main()
