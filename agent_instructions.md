# Card page agent: instructions

You are processing ONE scanned page of a Pokémon card collection that is being prepared for sale.
A page is a flatbed scan of up to 9 cards (front side) plus a second scan of the same cards turned
over (back side). Your job: find every card, give its boundary on both scans, say how to rotate it
upright, pair each front with its back, identify the card, and note visible condition.

Project folder: `.` (run commands from there).
Your page's files are in `work/<PAGE>/` (PAGE is like `S045`):

| file | what |
|---|---|
| `front.jpg`, `back.jpg` | the scans, shrunk to 1500 px on the long side. **All coordinates you give are in these pixels.** |
| `front_grid.jpg`, `back_grid.jpg` | the same with a magenta grid every 100 px, labelled on all edges. Use these to read coordinates. |
| `page.json` | scan file names and scale. `back` is `null` when there is no back scan. |

## Steps

1. **Look** at `front_grid.jpg` and `back_grid.jpg` (and the clean versions for detail).
2. **Find every card on the front.** Number them in reading order (top row left→right, then the next row), starting at 1.
   - Count carefully: pages hold 1–9 cards. Ignore empty glass, toploader plastic, and paper.
   - The box is the **card's own edge**, not the toploader (clear plastic sleeve) around it. Toploader cards
     have a visible plastic rim a few mm outside the card.
   - Give `[x0, y0, x1, y1]` = left, top, right, bottom in preview pixels. Aim for ±5 px. Read the grid
     lines on both sides of each edge, don't guess from the middle of the image.
3. **Find each card's back** on the back scan and pair it with its front. How the user turned cards
   over varies page to page; do not assume. Usually each card was flipped where it lay (back at roughly
   the same position), but check the evidence:
   - Back design must match the card: English cards have the blue "Pokémon" back; modern Japanese cards
     have a back with a gold/brown border; vintage Japanese cards (1996–2001 era) have the dark blue
     "POCKET MONSTERS CARD GAME" back.
   - Orientation (portrait/landscape) and the card count per row must match.
   - Wear marks, dents, or whitening on a corner can help when backs are identical.
   - If the pairing can't be confirmed (e.g. 9 identical blue backs on a symmetric grid), use same-position
     and set `pairing_confident: false`.
4. **Rotation**: for each front and each back, give the clockwise rotation (0, 90, 180 or 270) that makes
   it upright: card name at the top for fronts. For backs, the **red half of the Poké Ball goes on top**
   (English, modern Japanese and vintage "Pocket Monsters" backs alike). Don't use the "Pokémon" logo: it's
   printed twice, once each way up. Cards flipped top-to-bottom on the scanner come out upside down, so
   most backs need 180 more than their front. The crop tool checks the Poké Ball and turns any back that's
   still upside down (it says so in its output); World Championships backs have no big Poké Ball, so check
   those by the "WORLD CHAMPIONSHIPS" text.
   **Pairing:** each back is normally in the same grid position as its front (cards flipped in place).
   Confirm with back designs where they differ (English blue, modern Japanese gold border, vintage
   Japanese navy, World Championships yellow border); if the backs only line up mirrored or shuffled,
   pair by design and say so in `pairing_note`.
5. **Write** `work/<PAGE>/cards.json` (format below) and run:
   ```
   uv run agent_tools.py crop <PAGE>
   ```
   It maps your boxes to the full-resolution scan, nudges each onto the card's edge when a clear edge
   is within ~1.5 mm, crops (with a margin), rotates, and writes:
   `check_front.jpg` / `check_back.jpg` (final boxes: red = nudged to an edge, orange = your box as is)
   and `contact.jpg` (every crop, front then back, labelled with its slot).
   If a nudge makes a box worse, add `"snap": false` to that box to use it exactly as you drew it.
   Don't offset boxes to "trick" the snapper; fix the box or turn snapping off.
6. **Check** `check_front.jpg`, `check_back.jpg` and `contact.jpg`. Every crop must show one whole card,
   upright, with a little background around it, and the back next to each front must belong to it.
   If anything is wrong (cut-off edge, wrong rotation, wrong pairing, missed card), fix `cards.json`
   and run the crop again. At most 3 rounds. A thin sliver of a neighbouring card at the crop's
   margin is fine; the card itself must be whole.
7. **Identify** each card from the crops in `agent_output/cards/<PAGE>-<NN>/front.jpg` (full resolution, open
   them to read small print) and report in your final structured output.

## cards.json format

```json
{
  "page": "S045",
  "pairing_confident": true,
  "pairing_note": "backs flipped in place; Japanese gold backs confirm",
  "cards": [
    {"slot": 1,
     "front": {"box": [30, 40, 355, 492], "rotation": 180},
     "back":  {"box": [35, 38, 360, 490], "rotation": 0, "snap": false}},
    {"slot": 2,
     "front": {"box": [370, 40, 695, 492], "rotation": 180},
     "back":  {"box": [375, 38, 700, 490], "rotation": 0}}
  ]
}
```
Use `"back": null` when the page has no back scan or the card's back can't be found.

## Identifying cards: reference guidance

- **Collector number** is printed in a bottom corner: `12/102`, `012/172`, promo codes like `SWSH256`,
  `SM60`, `XY121`, `BW45`. Vintage Japanese cards (1996–2001) have no collector number; use the
  Pokédex-style `No. 147` instead, and report the card as e.g. "Koga's Ditto (Gym Challenge, Japanese)".
- **Set symbol** is a small icon near the bottom right of the art (vintage) or bottom left (modern).
  Modern cards also print a set code: `s12a`, `sv4a`, `SV2a`, etc. (Japanese) or `SVI`, `PAL`, `OBF`,
  or a regulation letter + set abbreviation (English).
- **Vintage English sets** have no set symbol in Base Set; Jungle (flower), Fossil (amber),
  Team Rocket (R), Gym Heroes/Challenge (gym badge symbol), Neo (various), e-Reader era (Expedition,
  Aquapolis, Skyridge). EX-era cards say e.g. "EX Unseen Forces" via symbol + number like `19/115`.
- **Variants that change price, look for them**:
  - **1st Edition** stamp (black circle "Edition 1") on the left below the art (vintage English).
  - **Shadowless** (Base Set, no drop shadow on the right of the art frame).
  - **Holo** (art window is foil) vs **reverse holo** (foil everywhere *except* the art) vs non-holo.
    On flat scans foil looks speckled, rainbow, or metallic.
  - **Report the finish you can see, not the one the number implies.** A ★ rarity mark and a low
    collector number do *not* mean holo: theme decks and blister packs reprinted many holo rares as
    non-holo (or as Cosmos holo) with the same name and number (TCGplayer "Deck Exclusives" /
    "Blister Exclusives"). EX-era art frames have a printed speckle pattern that is not foil. Call it
    holo only if the art window itself shows foil (rainbow sheen, glare, a metallic grain different from
    the card body). If you can't tell, write `holo? (unsure)` and lower `confidence`.
  - A **set logo stamped on the art** (e.g. "EX Deoxys", "EX Unseen Forces", "Legend Maker" printed
    over the picture) marks the **reverse holo** printing of EX-era cards from EX Deoxys on: report
    `reverse holo (set-logo stamp)`, never non-holo. These are often worth many times the plain card.
  - **Early EX sets (EX Ruby & Sapphire through EX Hidden Legends, 2003-2004) have no set-logo stamp on
    reverse holos**: the foil covers the whole card body except the art. Look for sheen/glare on the text
    box and borders; if unsure, write `reverse holo? (unsure)` rather than non-holo.
  - Write "1st Edition" in `variant` only when you see the stamp; to say it's absent, write `unlimited`.
  - Full art, alternate art (AR, SAR, CHR), secret rare (number above set total, e.g. `256/172`),
    gold cards, promo stamps ("PROMO", black star, "Prerelease", set logo stamps).
  - Rarity marks: ● common, ◆ uncommon, ★ rare; modern Japanese prints rarity letters (C, U, R, RR, RRR,
    AR, SR, SAR, UR, CHR) next to the number.
- **Language**: say `en`, `ja`, or other. Japanese vintage cards have a Japanese name and "LV." / "HP" text.
- **Condition** (look at both sides, especially back edges/corners where wear shows best):
  NM = no visible wear; LP = slight edge whitening or a tiny scratch; MP = clear whitening, scuffs,
  minor creases; HP = heavy wear, creases; DMG = tears, water damage, bends. Note specific issues.
  Be conservative: when in doubt, choose the lower grade. **Cards from sets released before 2020 are LP at
  best** (the owner: they all carry microscratches the scans don't show), never NM. Toploaders can hide surface detail; say so.
- If you can't read something, say so and lower `confidence` rather than guessing.
