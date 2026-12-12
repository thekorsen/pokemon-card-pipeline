# Pokémon card selling project

The owner's collection (~704 cards) is being scanned, identified, priced and sold on TCGplayer. eBay is for bulk lots of cards under $5 (nothing uploaded yet) and as a price reference; no eBay singles. `HANDOFF.md` is the running status/decision log for the owner; this file is
how the project works.

**Flow:** new scans → skill `ingest-cards` (`.claude/skills/ingest-cards/`) → skill `price-and-list`
(`.claude/skills/price-and-list/`). Follow those skills step by step; they point back here for details.

## Pipeline

| Step | Command | Output |
|---|---|---|
| Scans | `~/Pictures/S<n>F.jpeg` (front) / `S<n>B.jpeg` (back), 600 dpi | |
| Crop + identify | `uv run agent_tools.py prep <PAGES>`, then Workflow `card-pages` (`.claude/workflows/card-pages.js`, one Sonnet-medium agent per page following `agent_instructions.md`, which runs `agent_tools.py crop`) | `agent_output/cards/<id>/front.jpg, back.jpg` |
| Merge | `uv run merge_pages.py results.json` | `inventory.csv`, `inventory_pages.json` |
| Fix backs | `uv run agent_tools.py fix-backs [PAGES]` (also automatic in `crop`) | backs turned so the Poké Ball's red half is on top |
| Price | `uv run price.py` (`--ids a b c` reprices just those rows; `--trend`, `--sell90` modes with `--out`) | `prices.csv` (plain rule = live TCGplayer prices) |
| eBay comps | sold searches in the owner's Chrome, rules in `ebay.py` | `ebay_sold.csv` |
| eBay bulk lots | `uv run listings.py` (after the sheet) | `listings/` (Seller Hub CSV, photos, preview); only cards off TCGplayer, under $5, not kept, sold, duplicate or taken down by hand |
| Review page | `uv run summary.py` | `summary.html` (filters, sort, lightbox with sidebar and 1-year sales chart) |
| TCGplayer sheet | `uv run tcgplayer_sheet.py` | `tcgplayer_listings.csv` (status listed/yours/reprice/ready/review/pulled/skip/keep/sold/duplicate) |
| Sales | log each sold card in `sold.csv` (card_id, channel, order, date, price) | sheet: status sold (status unlist if sold elsewhere while live on TCGplayer: set it to 0); `summary.html` shows Sold |
| Keeping | `keep.csv` (the owner's frame, 2026-11-06) | status keep, never list these |
| Duplicate scans | `duplicate_scans.csv` (same physical card scanned twice) | status duplicate, not counted as cards |
| Trend / backtest | `uv run trend.py --backtest`, `--show <id>` | |

Card ids are `S<page>-<slot>` (e.g. `S026-05`). Images, caches and thumbnails are git-ignored and regenerate.

## Scans and backs
- Each card's back is in the same grid position as its front (cards flipped in place). Flipping top-to-
  bottom leaves backs upside down, so orientation comes from the Poké Ball (red half on top), never from
  the "Pokémon" logo, which is printed both ways. `agent_tools.py` does this automatically.
- Misnumbered scans are mapped in `pages.json` (S12's back is S13B.jpeg). `agent_tools.py scans` (also
  run by `prep`) warns about pages with no back scan and backs with no front.
- Known exceptions: S28 and S56 have no back scan (15 cards without back photos);
  S085 slots 1, 2 and 6 are World Championships 2004 deck cards (yellow WC backs, no big Poké Ball).

## Pricing (price.py)
- Market legs: TCGplayer via tcgcsv.com (EN category 3, JA 85), Cardmarket avg30 (pokemontcg.io EN, TCGdex JA),
  PriceCharting optional (`PRICECHARTING_TOKEN`; the owner declined the paid API). On disagreement use TCGplayer.
- Live data, no sign-in: listings `POST mp-search-api.tcgplayer.com/v1/product/{id}/listings` (needs Origin
  header + full browser User-Agent, filters printing/condition/language; size 25, keeps quantity and seller,
  excludes our store); sales history `GET infinite-api.tcgplayer.com/price/history/{id}/detailed?range=annual`
  (52 weekly buckets per printing x condition x language; nothing longer than a year exists). Cached 12 h in `cache/`.
- Plain rule (default): 90% of the cheapest listing in the card's condition or better (competitor shipping over
  $1 counts as price); if that listing is >1.5x recent sales, recent sales +20%; no listing: recent sales.
- `--sell90` (sell90.py): highest price with 80% odds of selling within 13 weeks minus weeks listed, from
  per-condition demand and the queue of cheaper copies. `hold_cards.csv` lists cards to price high instead.
- `--trend` (trend.py): recency-weighted level, Theil-Sen trendlines, confidence; momentum is OFF (PHI=0)
  because 3/6-month backtests showed prices revert (projected risers mostly fell back).
- eBay sold comps (`ebay_sold.csv`, from `ebay.py` + a search per card in the owner's Chrome; cards > $15,
  2026-11-02): extra leg `ebay_usd`, fallback reference when TCGplayer has no sales in the condition (sell90
  counts half of eBay's sales as demand), flag `ebay-disagrees` when our price is >1.4x off the eBay median.
  eBay sold search works in the owner's Chrome without sign-in; space requests 4-8 s apart.
- `price_overrides.csv` = hand-set NM-equivalent prices; `tcgplayer_reviewed.csv` = cards whose flags were
  checked by hand.
- Live TCGplayer prices follow `prices.csv` (plain rule) plus settled reviews (`tcgplayer_reprice.csv`,
  `price_overrides.csv`). `--sell90` / `--trend` are evaluated in `prices_sell90.csv` / `prices_trend.csv`
  and haven't been applied to live listings.
- Commit before re-running pricing; `--ids` updates rows in place.

## Identification lessons
- Report the finish you can see. A ★ and low number don't mean holo: Deck Exclusives / Blister Exclusives
  reprint holo rares as non-holo (twin detection in price.py checks groups 1840 and 2289).
- EX-era set-logo stamp on the art = reverse holo (EX Deoxys onward). Metal-type frames have printed
  diagonal lines that aren't foil.
- Early EX sets (Ruby & Sapphire to Hidden Legends) print reverse holos without a stamp: agents missed
  several (the owner corrected 2026-11-03). EX Deoxys onward have the stamp.
- Condition: anything from a set released before 2020 is LP or worse (microscratches the scans miss).
- "unlimited" not "no 1st Edition" (the word "1st Edition" anywhere used to trigger the 1st Ed price).
- The owner's corrections are recorded in inventory notes ("owner confirmed ...").

## TCGplayer seller portal (driven through Claude in Chrome)
- Level 3 seller: no CSV import, no free-shipping-over-$5 (Level 4). Shipping: one flat rate per size
  (Small $0.99); TCGplayer forces $1.49 min on orders under $5. Inventory went Live 2026-11-05 (dashboard Inventory Status [Edit]).
- Product page `store.tcgplayer.com/admin/product/manage/{productId}`: one row per condition x printing;
  quantity input aria-label ends " - <Condition>[ <Printing>][ - Japanese]"; price input aria-label starts
  "Marketplace price"; the Save `input` navigates away. Bulk edits: a same-origin hidden iframe loop stored in
  localStorage, run from the catalog page, then a second iframe pass to read back every value.
- Chrome tool results truncate around 1-2 KB: summarize in the page and read back in small pieces.
- Every save batch needs the owner's explicit approval. Log saves in `tcgplayer_entered.csv`, quantity-0 pulls
  in `tcgplayer_pulled.csv` (cards under $5 were pulled 2026-11-02, for eBay bulk lots). Taking down one card while other
  copies stay live: `tcgplayer_removed.csv` (per card; the pulled log is per product x row and would hit every copy).
- The owner's own photo listings (`tcgplayer_existing.csv`: product, photo listing title, live price) are old
  store prices that were never updated, not deliberate choices: price them with the same model as ours.
  `tcgplayer_sheet.py` compares every live price (ours from `tcgplayer_entered.csv`, his from
  `tcgplayer_existing.csv`) with the model's current price, or a person-settled price in
  `tcgplayer_reprice.csv`, and marks anything >10% off as status "reprice". Photo listings have a
  "Price for <title> listing with photos ..." input instead of "Marketplace price".
- Photo listings: the pencil button ("Update images and details of this listing") edits price, quantity,
  title, main photo (.jpg, at least 750 px wide, max 15 MB), up to 4 more photos and description, then
  "Publish to Live Inventory". Condition can't be edited: to change it, "+Add Listing With Photo" (has a
  condition dropdown, e.g. "Moderately Played Reverse Holofoil"), upload photos with the Chrome
  `file_upload` tool from `agent_output/cards/<id>/front.jpg` and `back.jpg` (resized to 1200 px wide), then
  set the old listing to 0 (`cl_pl_zero_photo(title, cond)` in `tcgplayer_helpers.js`). After "Publish" the dialog closes but the list only shows the new listing after
  a reload; uploaded photos show in the editor as background images (static.tcgplayer.com/100x100/...).
  Done for Deoxys 84759 on 2026-11-02.
- **Our listings are photo listings (2026-11-02):** one per card, qty 1, title = just the card name (no
  number, no Japanese/romaji in brackets), description = "Card scan images" and nothing more (the owner doesn't
  want text that invites fussy buyers), main photo = front scan, additional photo 1 = back scan
  (`tcgplayer_photos/<id>-front.jpg`, 1200 px wide). The plain condition rows are at 0. Task list:
  `tcgplayer_photo_tasks.json`; log: `tcgplayer_photo_listings.csv`. Helpers in `tcgplayer_helpers.js`
  (store them in localStorage; `cl_pl_pub(n)` waits for n photos to register, since publishing right after
  an upload drops the back photo). Bulk: workflow `.claude/workflows/tcgplayer-photo-listings.js`
  (sequential agents, one Chrome tab; args {chunks, file}; groups {pid, row, mode create|retitle, cards}).
  To reprice a photo listing, edit its "Price for <title> listing with photos" input and Save
  (`cl_pl_setprice(title, cond, price)` picks the live qty>0 listing; set them one product page at a time).
- Orders: sellerportal.tcgplayer.com/orders (new UI; order page /orders/<order#> lists products). Log sales in
  `sold.csv`, then rebuild the sheet, listings and summary. Inventory check: catalog: set page size 250 first (it resets the filter), then tick "My Inventory Only" and Search; gives productId + In Stock; read each product page in hidden iframes for listing rows (see the
  2026-11-05 reconciliation in HANDOFF.md).
- Never enter credentials, tax IDs or SSNs; the owner does sign-ins and the W-9.

## Conventions
- Small, broad test samples before full runs. Sonnet medium for sub-agents (Haiku too weak for card ID).
- zsh doesn't split unquoted variables: pass card ids to `--ids` as separate words (`xargs`, `${=IDS}`).
- Don't list, post, save or upload anything without the owner's go-ahead.
