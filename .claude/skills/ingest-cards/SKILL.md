---
name: ingest-cards
description: Turn new Pokémon card scans (~/Pictures/S<n>F.jpeg / S<n>B.jpeg) into inventory rows with front/back crops and identifications. Use when the owner says he scanned or uploaded more cards, or asks to re-run a page.
---

# Ingest new card scans

Read `CLAUDE.md` first. Work from `~/Claude-Local/Selling/Pokemon-cards`; commit before and after.

1. **Find the new pages.** `uv run agent_tools.py scans` warns about pages with no back scan and backs
   with no front. Map a misnumbered back in `pages.json` (e.g. `{"S12": {"back": "S13B.jpeg"}}`) and ask
   the owner to rescan missing backs before going on: a page without a back gets no back photos. Backs belong in
   the same grid position as their fronts (cards flipped in place).
2. **Prep:** `uv run agent_tools.py prep S89 S90 ...` (makes `work/<PAGE>/` previews and grids).
3. **Test first.** the owner wants a small, varied sample before a full run: run 1-2 pages, show them the
   `work/<PAGE>/contact.jpg` sheets, then the rest.
4. **Run the workflow** `card-pages` (`.claude/workflows/card-pages.js`) with
   `args: {pages: ["S089", ...]}`: one Sonnet-medium agent per page, following `agent_instructions.md`.
   (the owner asked for this agent-per-page approach; don't swap in a pure OpenCV pipeline.)
5. **Merge:** save the workflow's returned list as JSON, then `uv run merge_pages.py results.json`.
6. **Backs:** the crop tool turns backs by the Poké Ball (red half on top). Re-check any page with
   `uv run agent_tools.py fix-backs S089`; it lists backs it couldn't judge (World Championships backs) for
   a look by eye.
7. **Check the identifications** before pricing: low `confidence`, `crop_ok: false`, EX-era holo/reverse
   holo calls (agents often get finish wrong: see "Identification lessons" in CLAUDE.md), unreadable
   numbers. Ask the owner about anything you can't settle from the crops.
8. Continue with the `price-and-list` skill for the new card ids.
