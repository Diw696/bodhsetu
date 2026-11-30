/**
 * The Ask page's answer presentation, executed outside a browser.
 *
 * Run it:  node frontend/check_answer_ux.mjs
 *
 * The functions are lifted out of chat.html itself (not copied), then run
 * against a minimal fake DOM. It checks what the redesign promises:
 * sources are folded by default and counted exactly, an empty source list
 * draws nothing, section labels and lists render, and a comparison shows its
 * important rows first with the rest folded.
 */

import { readFileSync } from 'node:fs';

const html = readFileSync(new URL('./chat.html', import.meta.url), 'utf8');
let failures = 0;
const check = (name, ok, detail) => {
  console.log(`  ${ok ? 'ok  ' : 'FAIL'} ${name}${ok ? '' : '  -> ' + detail}`);
  if (!ok) failures += 1;
};

/* ---------------------------------------------------------------- fake DOM */

class Node {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {}; this.className = '';
    this._text = ''; this.open = false; this.listeners = {};
    const self = this;
    this.classList = {
      add: (c) => { self.className = (self.className + ' ' + c).trim(); },
      contains: (c) => self.className.split(/\s+/).includes(c),
      toggle: () => true,
    };
    this.style = {};
  }
  appendChild(child) { this.children.push(child); return child; }
  insertBefore(child) { this.children.unshift(child); return child; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  addEventListener(type, fn) { this.listeners[type] = fn; }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(''); }
  all(pred) { return [this, ...this.children.flatMap((c) => (c.all ? c.all(pred) : []))].filter(pred); }
}
class Text { constructor(t) { this.textContent = String(t); } }
globalThis.document = {
  createElement: (tag) => new Node(tag),
  createTextNode: (t) => new Text(t),
};

/* --------------------------------------------- lift the page's own code */

function lift(name) {
  const start = html.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`function ${name} not found in chat.html`);
  let depth = 0;
  for (let i = html.indexOf('{', start); i < html.length; i += 1) {
    if (html[i] === '{') depth += 1;
    if (html[i] === '}') { depth -= 1; if (depth === 0) return html.slice(start, i + 1); }
  }
  throw new Error(`unbalanced ${name}`);
}
function liftArrow(name) {
  const start = html.indexOf(`const ${name} = (`);
  if (start < 0) throw new Error(`const ${name} not found`);
  let depth = 0;
  for (let i = html.indexOf('{', start); i < html.length; i += 1) {
    if (html[i] === '{') depth += 1;
    if (html[i] === '}') { depth -= 1; if (depth === 0) return html.slice(start, i + 1) + ';'; }
  }
  throw new Error(`unbalanced ${name}`);
}
function liftConst(name) {
  const m = html.match(new RegExp(`const ${name} = [\\s\\S]*?;\\n`));
  if (!m) throw new Error(`const ${name} not found`);
  return m[0];
}

const source = [
  liftArrow('el'), liftConst('LABEL_LINE'), liftConst('TIER_WORDS'),
  ...['clear', 'docHref', 'partLabel', 'appendBold', 'appendInline', 'renderWithCitations', 'renderAnswer', 'fold',
      'renderSources', 'sourceRows', 'versionName', 'changeLine', 'renderComparison']
    .filter((n) => html.includes(`function ${n}(`)).map(lift),
].join('\n');
const page = new Function(`${source}
  return { renderAnswer, renderSources, renderComparison };`)();

/* ------------------------------------------------------------------ checks */

const cls = (c) => (n) => n.classList && n.classList.contains(c);
const tag = (t) => (n) => n.tagName === t;

const citation = (i) => ({
  marker: 'S' + i, document_id: 'DOC-1', version_id: 'VER-1', clause_id: 'CLS-' + i,
  document_title: 'PM-KISAN Guidelines', page_start: i, page_end: i, quote: 'Quoted text ' + i,
  verification_status: 'STRICT_VERBATIM',
});

{
  const bubble = new Node('div');
  page.renderSources(bubble, [citation(1), citation(2), citation(3)]);
  const folds = bubble.all(cls('fold'));
  check('sources are one folded panel', folds.length === 1 && folds[0].tagName === 'DETAILS', folds.length);
  check('the panel is closed by default', folds[0].open === false && !('open' in folds[0].attrs), folds[0].open);
  const summary = folds[0].all(tag('SUMMARY'))[0];
  check('the summary counts the verified sources exactly', summary.textContent === '📄 View sources (3)', summary.textContent);
  check('opening it shows every citation', folds[0].all(cls('srcrow')).length === 3, folds[0].all(cls('srcrow')).length);
  check('each source keeps its page and quote',
    folds[0].textContent.includes('page 2') && folds[0].textContent.includes('Quoted text 2'), '');
  folds[0].open = true; folds[0].open = false;
  check('it can be closed again', folds[0].open === false, '');
}
{
  const bubble = new Node('div');
  page.renderSources(bubble, []);
  check('no sources: no panel and no invented count', bubble.children.length === 0, bubble.children.length);
}
{
  const bubble = new Node('div');
  page.renderAnswer(bubble, 'You get Rs 6,000 a year [S1].\n\n**What this means for you:**\nAs a farmer you may qualify.\n\n'
    + '**Important to know:** Families paying income tax are excluded.\n- First condition\n- Second condition', {});
  const labels = bubble.all(cls('ans-label')).map((n) => n.textContent);
  check('section labels render as labels', JSON.stringify(labels) === JSON.stringify(['What this means for you', 'Important to know']), labels);
  check('bullets become one list', bubble.all(tag('UL')).length === 1 && bubble.all(tag('LI')).length === 2, '');
  check('no markdown asterisks reach the page', !bubble.textContent.includes('**'), bubble.textContent);
}
{
  const bubble = new Node('div');
  const row = (tier, h) => ({ tier, headline: h, category: 'Dates', before: 'a', after: 'b', states: [],
    old_source: { document_id: 'D', version_id: 'V1', clause_id: 'C1', page_start: 1 }, new_source: null });
  page.renderComparison(bubble, { status: 'compared', base_version: { version_id: 'VER-1', version_label: 'VER-5a1d66c706320b78' },
    compare_version: { version_id: 'VER-2', publication_date: '2020-03-29' },
    rows: [row('important', 'Date changed A'), row('minor', 'Spelling'), row('needs_review', 'Wording B'), row('minor', 'URL')] });
  const shown = bubble.children.filter(tag('UL'))[0].all(tag('LI')).map((n) => n.children[0].textContent);
  check('important and needs-review rows are shown first', JSON.stringify(shown) === JSON.stringify(['Date changed A', 'Wording B']), shown);
  const fold = bubble.all(cls('fold'))[0];
  check('the rest are folded and counted', fold && fold.all(tag('SUMMARY'))[0].textContent.includes('(2)') && !fold.open, '');
  check('internal version ids are never shown', !bubble.textContent.includes('VER-5a1d66c706320b78'), bubble.textContent.slice(0, 80));
}

console.log(failures ? `\n${failures} check(s) failed` : '\nall checks passed');
process.exit(failures ? 1 : 0);
