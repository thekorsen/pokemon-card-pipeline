---
name: price-and-list
description: Price Pokémon cards from live TCGplayer data (plus eBay sold comps), review flags, and enter or reprice TCGplayer listings through Claude in Chrome. Use after ingesting cards, when the owner asks to reprice, refresh prices, check eBay, or list cards.
---

# Price, review and list

Read `CLAUDE.md` first (pricing rules, data sources, seller-portal mechanics). Commit before and after.

1. **Price.** New cards: `uv run price.py --ids <ids...>` (separate arguments; updates those rows in
   `prices.csv`). Full refresh: `uv run price.py`. `prices.csv` is the plain rule and is what live TCGplayer
   prices follow. `--sell90` (90-day sell-through) and `--trend` write elsewhere with `--out`; they are
   not applied to live listings unless the owner says so.
2. **eBay check** (price reference) for cards over $15 that are new or stale (> ~30 days): one sold search per card in
   the owner's Chrome (eBay blocks bots), filter and summarize in the page with the rules in `ebay.py`, write
   `ebay_sold.csv`, then re-run `price.py --ids` for those cards. Space searches 4-8 s apart.
3. **Build the sheet:** `uv run tcgplayer_sheet.py` → `tcgplayer_listings.csv`.
   - `review`: settle each flag (finish unconfirmed, sources/eBay disagree, thin market). Record decisions
     in `tcgplayer_reviewed.csv`, `price_overrides.csv` or `tcgplayer_reprice.csv`.
   - `reprice`: a live listing (ours or the owner's photo listings) >10% off the model. The owner's old listings are
     stale prices, not choices: propose the model price.
   - `ready`: can be listed. Cards under $5 stay off TCGplayer (eBay bulk lots); `pulled` rows are at qty 0.
4. **Ask before every save batch** (show count, cards, total). New cards go up as photo listings (one per
   card, our front/back scans; see CLAUDE.md, `tcgplayer_helpers.js` and the `tcgplayer-photo-listings`
   workflow). Read every value back after a reload, and log: `tcgplayer_entered.csv` (price per row),
   `tcgplayer_photo_listings.csv` (our photo listings), `tcgplayer_existing.csv` (the owner's photo listings),
   `tcgplayer_pulled.csv` (qty 0).
5. **Rebuild outputs:** `uv run listings.py` (eBay bulk lots) and `uv run summary.py`
   (`summary.html`). Update `HANDOFF.md` with what changed and what the owner still has to do, then commit.
