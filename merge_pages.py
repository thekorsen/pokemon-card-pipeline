"""Merge card-pages workflow results into inventory.csv and inventory_pages.json.

Usage: uv run merge_pages.py results.json      (the workflow's returned list of pages, saved as JSON)

Pages in the results replace any existing rows for those pages (re-running a page is safe). Card ids are
<page>-<slot>. Git is the backup: commit before merging.
"""
import csv
import html
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent


def main(path):
    text = Path(path).read_text()
    new = json.loads(html.unescape(text) if "&quot;" in text else text)    # workflow output may be HTML-escaped
    new_pages = {p["page"] for p in new}
    inv = ROOT / "inventory.csv"
    rows = list(csv.DictReader(inv.open()))
    fields = list(rows[0].keys())
    kept = [r for r in rows if r["page"] not in new_pages]
    added = []
    for p in sorted(new, key=lambda p: p["page"]):
        for c in sorted(p["cards"], key=lambda c: c["slot"]):
            cid = f"{p['page']}-{c['slot']:02d}"
            d = ROOT / "agent_output" / "cards" / cid
            added.append({
                "id": cid, "page": p["page"], "pairing_confident": p["pairing_confident"], "slot": c["slot"],
                "name": c["name"], "language": c["language"], "set_name": c["set_name"],
                "set_code": c.get("set_code", ""), "number": c["number"], "rarity": c.get("rarity", ""),
                "variant": c["variant"], "condition": c["condition"], "condition_notes": c.get("condition_notes", ""),
                "confidence": c["confidence"], "crop_ok": c["crop_ok"], "notes": c.get("notes", ""),
                "front": f"agent_output/cards/{cid}/front.jpg",
                "back": f"agent_output/cards/{cid}/back.jpg" if (d / "back.jpg").exists() else "",
            })
    with inv.open("w", newline="") as f:
        w = csv.DictWriter(f, fields)
        w.writeheader()
        w.writerows(sorted(kept + added, key=lambda r: r["id"]))
    pj = ROOT / "inventory_pages.json"
    d = json.loads(pj.read_text())
    d["pages"] = sorted([p for p in d["pages"] if p["page"] not in new_pages] + new, key=lambda p: p["page"])
    pj.write_text(json.dumps(d, indent=1, ensure_ascii=False))
    print(f"replaced {len(rows) - len(kept)} rows, added {len(added)}; inventory now {len(kept) + len(added)} cards")
    print("new ids:", " ".join(r["id"] for r in added))


if __name__ == "__main__":
    main(sys.argv[1])
