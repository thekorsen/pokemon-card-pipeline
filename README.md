# Pokémon Card Pipeline

Scan a binder of ~700 Pokémon cards, have AI agents crop and identify every card, price each one from live
market data, list them for sale with their own photos, and keep the store in sync with what's actually in hand.

**[Open the interactive dashboard →](https://thekorsen.github.io/pokemon-card-pipeline/)**
Every card with its scans, identification, price sources, a one-year sales chart and where it went
(live, sold, kept, bulk lot). Filter, sort, and click any card for the magnified view.

| | |
|---|---|
| Cards scanned | 704 scans → **701 cards** on 87 binder pages (3 were rescans) |
| Listed on TCGplayer | **125 cards** as individual photo listings, priced from live competitor listings |
| Sold | **34 cards, $695**, most within the first 24 hours of the store going live |
| Bulk | 551 cards under $5 grouped into 43 eBay lots |
| Kept | 20 full-art cards pulled back for a display frame |

<p>
<img src="docs/samples/S020-page-front.jpg" width="49%" alt="A scanned binder page, fronts">
<img src="docs/samples/S020-page-back.jpg" width="49%" alt="The same page, backs">
</p>

## How it works

```mermaid
flowchart LR
  A[600-dpi page scans<br/>front + back] --> B[agent_tools.py prep<br/>grid detection]
  B --> C[card-pages workflow<br/>one Claude agent per page]
  C --> D[crops + IDs<br/>inventory.csv]
  D --> E[price.py<br/>TCGplayer · Cardmarket · eBay comps]
  E --> F[tcgplayer_sheet.py<br/>what to list, reprice, pull]
  F --> G[Seller portal via<br/>Claude in Chrome]
  F --> H[listings.py<br/>eBay bulk lots]
  E --> I[summary.py<br/>dashboard]
  G --> J[orders + reconciliation<br/>sold.csv]
  J --> F
```

1. **Scan and crop.** Each binder page is scanned front and back. `agent_tools.py` finds the 9-card grid and
   pairs every front with its back (cards are flipped in place, so a back sits in the same slot).
2. **Identify with agents.** The `card-pages` workflow (`.claude/workflows/`) runs one Claude agent per page,
   following `agent_instructions.md`: tight crops, name, set, number, rarity, finish and condition, with a
   confidence score. Results merge into `inventory.csv`.
3. **Price.** `price.py` matches each card to a TCGplayer product and pulls live listings and a year of weekly
   sales. The default rule prices at 90% of the cheapest comparable listing, falling back to recent sales when
   listings sit far above them. Cardmarket and eBay sold comps act as cross-checks; disagreements are flagged
   for a human look.
4. **Decide.** `tcgplayer_sheet.py` turns prices into actions: list, reprice anything >10% off the model, pull
   cards under $5 into bulk lots, skip what can't be matched.
5. **List and maintain.** Claude drives TCGplayer's seller portal in Chrome (`tcgplayer_helpers.js`): one photo
   listing per card with its real scans, every save read back after a reload. Orders are logged in `sold.csv`
   and the store is periodically reconciled product-by-product against the scans.
6. **Review.** `summary.py` builds the dashboard; `--public` writes the static copy served here.

<p>
<img src="docs/samples/S020-04-front.jpg" width="23%" alt="Magikarp art rare, front">
<img src="docs/samples/S020-04-back.jpg" width="23%" alt="Magikarp art rare, back">
<img src="docs/samples/S005-04-front.jpg" width="23%" alt="Deoxys reverse holo, front">
<img src="docs/samples/S005-04-back.jpg" width="23%" alt="Deoxys reverse holo, back">
</p>

## Things learned along the way

- **Orient card backs by the Poké Ball, not the logo.** The "Pokémon" logo is printed both ways up on the back;
  the first pass turned 571 backs upside down. The red half of the ball is always on top.
- **Report the finish you can see.** A ★ and a low set number don't mean holo: deck and blister exclusives
  reprint holo rares as non-holo. Early EX sets print reverse holos without the set stamp that later ones carry.
- **Scans miss microscratches.** Anything printed before 2020 is graded Lightly Played at best.
- **Momentum doesn't predict card prices.** Trendline forecasts were backtested at 3 and 6 months: projected
  risers mostly fell back, so the trend model runs with momentum off and isn't used for live prices.
- **Reconcile the store against reality.** After going live, every product page was read back and matched to a
  distinct scanned card. That caught rescanned duplicates before a card that didn't exist could sell.

## Repository layout

| Path | What it is |
|---|---|
| `agent_tools.py`, `extract.py`, `merge_pages.py` | Scan grid detection, cropping, back orientation, merge |
| `agent_instructions.md`, `.claude/workflows/`, `.claude/skills/` | The agent-per-page workflow and the two project skills that drive the process |
| `price.py`, `sell90.py`, `trend.py`, `ebay.py` | Pricing: plain rule, 90-day sell-through model, trend backtest, eBay comps |
| `tcgplayer_sheet.py`, `tcgplayer_helpers.js` | Listing decisions and the seller-portal page helpers |
| `listings.py` | eBay bulk-lot builder (Seller Hub CSV) |
| `summary.py` → `docs/` | The dashboard (GitHub Pages) |
| `*.csv`, `*.json` | Real project data: inventory, prices, listing logs, sales |
| `CLAUDE.md` | The working notes the agents read: how the whole project runs |

Run with [uv](https://docs.astral.sh/uv/): `uv run summary.py`, `uv run price.py --ids S020-04`, and so on.
Full-size scans, crops and caches aren't included; the dashboard and `docs/samples/` carry reduced images.

## Privacy

This is a scrubbed export of a private working repo. Store identity, order numbers, buyer details, local paths
and account identifiers were removed, and a leak check runs on every push (`.github/workflows/leak-check.yml`).
The private status log is not included.

## License

Code: MIT. Card images are scans of cards owned by the author; Pokémon card artwork and names are © Nintendo,
Creatures and GAME FREAK, shown here for identification only.
