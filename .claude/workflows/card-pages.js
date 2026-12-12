export const meta = {
  name: 'card-pages',
  description: 'One agent per scanned front/back page: box, pair, crop and identify every Pokemon card',
  phases: [{ title: 'Pages', detail: 'one agent per front/back scan pair' }],
}

const CARD = {
  type: 'object',
  properties: {
    slot: { type: 'integer' },
    name: { type: 'string' },
    language: { type: 'string' },
    set_name: { type: 'string' },
    set_code: { type: 'string', description: 'printed set code or abbreviation, empty if none' },
    number: { type: 'string', description: 'collector number as printed, e.g. 19/115, SWSH256, No.132' },
    rarity: { type: 'string' },
    variant: { type: 'string', description: 'holo / reverse holo / non-holo / full art / 1st edition / shadowless / promo etc.' },
    condition: { type: 'string', enum: ['NM', 'LP', 'MP', 'HP', 'DMG', 'unknown'] },
    condition_notes: { type: 'string' },
    confidence: { type: 'number', description: '0-1 confidence in the identification' },
    crop_ok: { type: 'boolean', description: 'final front and back crops are whole, upright, correctly paired' },
    notes: { type: 'string' },
  },
  required: ['slot', 'name', 'language', 'set_name', 'number', 'variant', 'condition', 'confidence', 'crop_ok'],
}
const PAGE = {
  type: 'object',
  properties: {
    page: { type: 'string' },
    card_count: { type: 'integer' },
    pairing_confident: { type: 'boolean' },
    crop_rounds: { type: 'integer' },
    problems: { type: 'string', description: 'anything unresolved, empty if none' },
    cards: { type: 'array', items: CARD },
  },
  required: ['page', 'card_count', 'pairing_confident', 'crop_rounds', 'problems', 'cards'],
}

const pages = args.pages
log(`Processing ${pages.length} pages: ${pages.join(', ')}`)
const results = await pipeline(pages, page => agent(
  `Process scanned card page ${page}. Read agent_instructions.md first and follow it exactly. ` +
  `Your page folder is work/${page}/ under that project. Do only this page; don't touch other pages' files. ` +
  `Finish with the structured output describing every card.`,
  { label: page, phase: 'Pages', schema: PAGE, model: 'sonnet', effort: 'medium' }))
return results.filter(Boolean)
