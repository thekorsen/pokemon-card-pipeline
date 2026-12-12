// Page helpers for TCGplayer's Seller Portal product page (store.tcgplayer.com/admin/product/manage/<id>),
// run through Claude in Chrome. Store each in localStorage once (same origin), then call with
//   await eval(localStorage.getItem('cl_pl_open'))({cond, price, qty, title})
// Used for the per-card photo listings (2026-11-02); see CLAUDE.md and the price-and-list skill.
// Photos can't be set from page JS: after cl_pl_open, use the Chrome `find` tool for the "Main photo" and
// "Additional photo 1" file inputs and `file_upload` the card's front/back (tcgplayer_photos/<id>-front.jpg).

// Open "+Add Listing With Photo", pick the condition by its exact option text (Japanese products end in
// " - Japanese", printings read e.g. "Lightly Played Unlimited"), fill price, quantity and title.
const cl_pl_open = async (t) => {
  const vis = () => [...document.querySelectorAll('[role=dialog], .modal')].filter(e => e.offsetParent !== null).pop();
  let btn;                                   // the page may still be loading: wait up to 15 s for the button
  for (let k = 0; k < 60 && !(btn = [...document.querySelectorAll('input.add-listos-btn')].find(b => b.offsetParent !== null)); k++) await new Promise(r => setTimeout(r, 250));
  if (!btn) return 'NO_ADD_BUTTON';
  btn.click();
  for (let k = 0; k < 20 && !(vis() && /Add Listing with Photos/.test(vis().textContent)); k++) await new Promise(r => setTimeout(r, 200));
  const m = vis(); if (!m) return 'NO_DIALOG';
  const sel = m.querySelector('select'); const opts = [...sel.options].map(o => o.text.trim());
  const opt = [...sel.options].find(o => o.text.trim() === t.cond);
  if (!opt) return 'NO_OPTION ' + JSON.stringify(opts);
  sel.value = opt.value; sel.dispatchEvent(new Event('change', {bubbles: true}));
  const set = (e, v) => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(e, v); ['input', 'change', 'blur'].forEach(x => e.dispatchEvent(new Event(x, {bubbles: true}))); };
  const txt = [...m.querySelectorAll('input[type=text]')];
  set(txt[0], t.price); set(txt[1], String(t.qty)); set(txt[2], t.title);
  return 'READY ' + opt.text + ' | ' + txt.map(i => i.value).join(' | ');
};

// Fill the description (a medium-editor contenteditable, not a textarea).
const cl_pl_desc = (text) => {
  const m = [...document.querySelectorAll('[role=dialog], .modal')].filter(e => e.offsetParent !== null).pop();
  const d = m.querySelector('.medium-editor-element'); if (!d) return 'no-desc';
  d.focus(); d.innerHTML = '<p>' + text.replace(/</g, '&lt;') + '</p>';
  ['input', 'keyup', 'blur', 'change'].forEach(x => d.dispatchEvent(new Event(x, {bubbles: true})));
  return 'desc ' + d.innerText.length;
};

// Publish once `expected` photos show in the dialog (uploads register a moment after file_upload returns;
// publishing early loses the back photo), then wait for the dialog to close. Works for the Add and the Edit
// dialog. The new listing only shows on the page after a reload.
const cl_pl_pub = async (expected) => {
  const vis = () => [...document.querySelectorAll('[role=dialog], .modal')].filter(e => e.offsetParent !== null).pop();
  const m = vis(); if (!m) return 'NO_DIALOG';
  const count = () => [...m.querySelectorAll('button[aria-label^=Remove]')].filter(b => b.offsetParent !== null).length;
  for (let k = 0; k < 60 && count() < expected; k++) await new Promise(r => setTimeout(r, 250));
  const shown = count();
  if (shown < expected) return 'NOT_READY photos=' + shown + ' of ' + expected + ' (not published)';
  [...m.querySelectorAll('button')].find(b => /Publish to Live Inventory|Save/.test(b.textContent.trim()) && b.offsetParent !== null).click();
  for (let k = 0; k < 40 && vis(); k++) await new Promise(r => setTimeout(r, 250));
  const still = vis();
  return (still ? 'DIALOG_STILL_OPEN: ' + still.innerText.replace(/\s+/g, ' ').slice(0, 200) : 'PUBLISHED') + ' photos=' + shown;
};

// Open the edit dialog (pencil) of the photo listing whose row text starts with `title`.
const cl_pl_edit = async (title) => {
  const tr = [...document.querySelectorAll('input[aria-label^="Price for"]')].map(i => i.closest('tr')).find(tr => tr.innerText.trim().startsWith(title));
  if (!tr) return 'NO_LISTING';
  tr.querySelector('button[title^="Update images"]').click();
  for (let k = 0; k < 20 && ![...document.querySelectorAll('[role=dialog], .modal')].some(e => e.offsetParent !== null); k++) await new Promise(r => setTimeout(r, 200));
  return 'EDITING ' + title;
};

// Change an existing photo listing's title and description (photos, price and quantity untouched).
const cl_pl_retitle = async (oldTitle, title, desc) => {
  const tr = [...document.querySelectorAll('input[aria-label^="Price for"]')].map(i => i.closest('tr')).find(tr => tr.innerText.trim().startsWith(oldTitle));
  if (!tr) return 'NO_LISTING';
  tr.querySelector('button[title^="Update images"]').click();
  const vis = () => [...document.querySelectorAll('[role=dialog], .modal')].filter(e => e.offsetParent !== null).pop();
  for (let k = 0; k < 20 && !vis(); k++) await new Promise(r => setTimeout(r, 200));
  const m = vis(); if (!m) return 'NO_DIALOG';
  const count = () => [...m.querySelectorAll('button[aria-label^=Remove]')].filter(b => b.offsetParent !== null).length;
  for (let k = 0; k < 20 && count() < 1; k++) await new Promise(r => setTimeout(r, 250));
  const n = count();
  const t = m.querySelectorAll('input[type=text]')[2];
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(t, title);
  ['input', 'change', 'blur'].forEach(x => t.dispatchEvent(new Event(x, {bubbles: true})));
  const d = m.querySelector('.medium-editor-element');
  if (d) { d.focus(); d.innerHTML = desc ? '<p>' + desc + '</p>' : ''; ['input', 'keyup', 'blur', 'change'].forEach(x => d.dispatchEvent(new Event(x, {bubbles: true}))); }
  [...m.querySelectorAll('button')].find(b => /Publish to Live Inventory/.test(b.textContent)).click();
  for (let k = 0; k < 40 && vis(); k++) await new Promise(r => setTimeout(r, 250));
  return (vis() ? 'DIALOG_STILL_OPEN' : 'RETITLED') + ' photos=' + n;
};

// Set a plain (non-photo) condition row to 0 and Save (the page navigates; the change can take a few
// seconds to show after a reload).
const cl_pl_zero = (row) => {
  const q = [...document.querySelectorAll('input[aria-label^="Quantity for"]')].find(i => i.getAttribute('aria-label').endsWith(' - ' + row) && !/listing with photos/.test(i.getAttribute('aria-label')));
  if (!q) return 'ROW_NOT_FOUND';
  const was = q.value;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(q, '0');
  ['input', 'change', 'blur'].forEach(t => q.dispatchEvent(new Event(t, {bubbles: true})));
  const b = [...document.querySelectorAll('input[type=button],input[type=submit],button')].filter(b => (b.value || b.textContent).trim() === 'Save');
  setTimeout(() => b[b.length - 1].click(), 300);
  return 'ZEROED (was ' + was + ')';
};

// Set the photo listing whose row reads "<title> <cond> ..." to 0 and Save (e.g. the old listing after a
// condition change). Returns the zeroed listing's aria-label, or NO_LISTING.
const cl_pl_zero_photo = (title, cond) => {
  const tr = [...document.querySelectorAll('input[aria-label^="Price for"]')].map(i => i.closest('tr')).find(tr => tr.innerText.replace(/\s+/g, ' ').trim().startsWith(title + ' ' + cond + ' '));
  if (!tr) return 'NO_LISTING';
  const q = tr.querySelector('input[aria-label^="Quantity for"]'); const was = q.value;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(q, '0');
  ['input', 'change', 'blur'].forEach(t => q.dispatchEvent(new Event(t, {bubbles: true})));
  const b = [...document.querySelectorAll('input[type=button],input[type=submit],button')].filter(b => (b.value || b.textContent).trim() === 'Save');
  setTimeout(() => b[b.length - 1].click(), 300);
  return 'ZEROED (was ' + was + ') ' + q.getAttribute('aria-label').slice(0, 120);
};

// Read back a product page: photo listings (title, price, qty) and plain rows with stock.
const cl_read = () => [
  [...document.querySelectorAll('input[aria-label^="Price for"]')].map(i => i.closest('tr').innerText.replace(/\s+/g, ' ').trim().slice(0, 120) + ' | $' + i.value + ' qty ' + i.closest('tr').querySelector('input[aria-label^="Quantity for"]').value),
  [...document.querySelectorAll('input[aria-label^="Quantity for"]')].filter(q => !/listing with photos/.test(q.getAttribute('aria-label')) && q.value && q.value !== '0').map(q => q.getAttribute('aria-label').slice(13, 90) + ' qty ' + q.value),
];

// Reprice the live (qty > 0) photo listing whose row reads "<title> <cond> ..." and Save (the page
// navigates). Returns the old price and the input's aria-label, or NO_LISTING.
const cl_pl_setprice = (title, cond, price) => {
  const tr = [...document.querySelectorAll('input[aria-label^="Price for"]')].map(i => i.closest('tr')).find(tr => tr.innerText.replace(/\s+/g, ' ').trim().startsWith(title + ' ' + cond + ' ') && tr.querySelector('input[aria-label^="Quantity for"]').value !== '0');
  if (!tr) return 'NO_LISTING';
  const p = tr.querySelector('input[aria-label^="Price for"]'); const was = p.value;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(p, price);
  ['input', 'change', 'blur'].forEach(t => p.dispatchEvent(new Event(t, {bubbles: true})));
  const b = [...document.querySelectorAll('input[type=button],input[type=submit],button')].filter(b => (b.value || b.textContent).trim() === 'Save');
  setTimeout(() => b[b.length - 1].click(), 300);
  return 'PRICED ' + was + ' -> ' + price + ' ' + p.getAttribute('aria-label').slice(0, 110);
};
