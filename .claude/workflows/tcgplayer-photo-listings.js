export const meta = {
  name: 'tcgplayer-photo-listings',
  description: 'Create one TCGplayer photo listing per card (our scans) and zero the plain rows, one chunk at a time in the shared Chrome tab',
  phases: [{ title: 'Chunks', detail: 'sequential agents, one Chrome tab, ~12 listings each' }],
}

const RESULT = {
  type: 'object',
  properties: {
    cards: { type: 'array', items: { type: 'object', properties: {
      card: { type: 'string' }, pid: { type: 'string' },
      status: { type: 'string', enum: ['published', 'exists', 'error', 'not_attempted'] },
      note: { type: 'string' } }, required: ['card', 'pid', 'status', 'note'] } },
    groups: { type: 'array', items: { type: 'object', properties: {
      pid: { type: 'string' }, row: { type: 'string' }, zeroed: { type: 'boolean' },
      verified: { type: 'string', description: 'what the reloaded page showed: photo listings (title, price, qty) and plain row qty' } },
      required: ['pid', 'row', 'zeroed', 'verified'] } },
    stopped_early: { type: 'boolean' },
    problem: { type: 'string' },
  },
  required: ['cards', 'groups', 'stopped_early', 'problem'],
}

const PROCEDURE = `
You are maintaining "listings with photos" on TCGplayer's Seller Portal for the owner, who approved this work. Use ONLY the
Claude in Chrome tools (mcp__claude-in-chrome__*; load them with ToolSearch, e.g.
"select:mcp__claude-in-chrome__browser_batch,mcp__claude-in-chrome__javascript_tool,mcp__claude-in-chrome__find,mcp__claude-in-chrome__file_upload,mcp__claude-in-chrome__navigate,mcp__claude-in-chrome__computer").
Work ONLY in Chrome tab <tab-id>. Never create, close or switch tabs or browsers, never call select_browser/switch_browser,
never touch any other part of the site, never sign in or enter credentials. Prefer browser_batch to save round trips.
After every navigate, wait for the page with:
  for (let k=0;k<40 && !document.querySelector('input[aria-label^="Quantity for"]');k++) await new Promise(r=>setTimeout(r,250))

Helpers already stored in the page's localStorage (call them exactly like this):
  await eval(localStorage.getItem('cl_pl_open'))({cond, price, qty: 1, title})  opens "+Add Listing With Photo", selects the
        condition option whose text is exactly cond, fills price/qty/title. Returns "READY ..." or an error string.
  eval(localStorage.getItem('cl_pl_desc'))(text)        fills the description of the open dialog.
  await eval(localStorage.getItem('cl_pl_pub'))(n)      waits until n photos have registered in the open dialog, then publishes.
        Returns "PUBLISHED photos=n", or "NOT_READY ..." (nothing published).
  await eval(localStorage.getItem('cl_pl_retitle'))(oldTitle, newTitle, desc)  opens the first photo listing whose row text starts
        with oldTitle, sets its title and description, publishes. Photos, price and quantity are untouched. Returns
        "RETITLED photos=N" or "NO_LISTING".
  eval(localStorage.getItem('cl_pl_zero'))(row)         sets the plain (non-photo) row ending " - " + row to 0 and clicks Save
        (the page navigates; the change can take ~10 s to show after a reload).
  eval(localStorage.getItem('cl_read'))()               returns [photo listings "title condition | \ qty n", plain rows with stock].

Each GROUP has pid, row (the condition label), mode, and cards [{card, price, title, old_title, desc, photos}].
Titles are now just the card name, and every card's desc is "Card scan images".

mode "retitle" (the photo listings already exist with old_title):
  navigate to https://store.tcgplayer.com/admin/product/manage/<pid>; for each card, run
  cl_pl_retitle(card.old_title, card.title, card.desc), then navigate again (fresh page) before the next one.
  NO_LISTING is fine if cl_read already shows a listing titled exactly card.title with qty 1 for that card
  (status "exists"); otherwise "error". Several cards may share an old title (copies of one card): retitle one per card.
  Also make sure the plain row is 0 (cl_read's second list should not show it; if it does, run cl_pl_zero(row)).

mode "create" (nothing exists yet): for each card:
   a. navigate to the product page; await cl_pl_open({cond: row, price, qty: 1, title}); then cl_pl_desc(desc). Must be READY,
      otherwise cancel the dialog (its Cancel button), mark "error" and skip to the next group.
   b. find query: "Main photo file input and Additional photo 1 file input in the visible Add Listing with Photos dialog".
   c. file_upload photos[0] to the Main photo input; if photos[1] exists, file_upload it to Additional photo 1.
   d. await cl_pl_pub(number of photos). If NOT_READY, run it once more; still not ready: Cancel, "error", stop the group.
  Before creating, check cl_read: if a listing titled exactly card.title in this condition already exists for as many cards
  as you've accounted for, don't duplicate it (status "exists").
  When every card of the group is published or exists: cl_pl_zero(row), wait 5 s, reload, and confirm with cl_read: one photo
  listing per card (title, price, qty 1) and no plain stock for the row (if the plain row still shows, wait 8 s and reload once
  more). zeroed=true only if that is what you see; put what you saw in "verified".

If two cards in a row fail, or you see a login page, an error page, a CAPTCHA or anything unexpected, stop: set
stopped_early=true, describe it in "problem", mark untouched cards "not_attempted", and return. Don't improvise.
Card status values: "published" (created or retitled successfully), "exists", "error", "not_attempted".

Return the structured result for every card and group you were given.`

const N = args.chunks
const all = { cards: [], groups: [] }
for (let i = 0; i < N; i++) {
  const r = await agent(
    `${PROCEDURE}\n\nYour groups: chunk ${i + 1} of ${N}. Read the JSON file ${args.file} (a list of chunks); ` +
    `your groups are element [${i}] (0-based), in that order. Each group has pid, row and cards (card, price, title, desc, photos).`,
    { label: `chunk ${i + 1} of ${N}`, phase: 'Chunks', schema: RESULT })
  if (!r) { log(`chunk ${i + 1} returned nothing; stopping`); all.stopped = `chunk ${i + 1} returned nothing`; break }
  all.cards.push(...r.cards); all.groups.push(...r.groups)
  const errs = r.cards.filter(c => c.status === 'error').length
  log(`chunk ${i + 1}: ${r.cards.filter(c => c.status === 'published').length} published, ${errs} errors, ${r.groups.filter(g => g.zeroed).length}/${r.groups.length} groups zeroed`)
  if (r.stopped_early || errs > 2) { all.stopped = `chunk ${i + 1}: ${r.problem}`; break }
}
return all