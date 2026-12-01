/* BodhSetu — the one place the frontend talks to the NiyamSetu API.
 *
 * The pages are served by the FastAPI application itself, so `/api/...` is
 * same-origin: no CORS, no second port, no proxy. `API_BASE` is still a
 * variable rather than a literal, because opening a page straight off the
 * filesystem (file://) has no origin to be relative to, and falling back to
 * the loopback dev server keeps that case working.
 *
 * Three rules this module exists to enforce, because every page needs them
 * and none of them should be reimplemented per page:
 *
 *  1. The API's error envelope (CLAUDE.md §12.1) is surfaced, not swallowed.
 *     `ApiError` carries the real `code` and `message` so a page can show
 *     what actually went wrong instead of "something went wrong".
 *  2. A stale response can never win. `Sequencer` hands out monotonic ids;
 *     a render guarded by `seq.isCurrent(id)` cannot be overwritten by an
 *     earlier request that happened to land later.
 *  3. Document text is never handed to the browser as markup. `highlight()`
 *     builds DOM nodes from the API's `[[hl]]` sentinels; the text itself
 *     only ever reaches the page through `textContent`.
 */

const API_BASE = (function () {
  if (window.location.protocol === 'file:') return 'http://127.0.0.1:8000';
  return '';
})();

class ApiError extends Error {
  constructor(code, message, status, details) {
    super(message);
    this.name = 'ApiError';
    this.code = code || 'UNKNOWN';
    this.status = status || 0;
    this.details = details || {};
  }
}

/**
 * Call the API and return parsed JSON, or throw an ApiError.
 *
 * A non-2xx carrying the documented envelope keeps its code and message. A
 * non-2xx that does not (a proxy error page, say) still throws something
 * legible rather than a JSON parse failure three frames away.
 */
function readAuthToken() {
  return localStorage.getItem('bodhsetu_token') || sessionStorage.getItem('bodhsetu_token') || null;
}

function clearAuthState() {
  localStorage.removeItem('bodhsetu_token');
  localStorage.removeItem('bodhsetu_user');
  localStorage.removeItem('bodhsetu_login_contact');
  sessionStorage.removeItem('bodhsetu_token');
  sessionStorage.removeItem('bodhsetu_user');
}

async function api(path, options) {
  const opts = Object.assign({}, options || {});
  const headers = new Headers(opts.headers || {});
  const token = readAuthToken();

  if (token) {
    headers.set('Authorization', 'Bearer ' + token);
    headers.set('x-auth-token', token);
  }

  if (opts.body && !(opts.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  opts.headers = headers;

  let response;
  try {
    response = await fetch(API_BASE + '/api' + path, opts);
  } catch (err) {
    throw new ApiError(
      'BACKEND_UNREACHABLE',
      'Could not reach the NiyamSetu backend. Is the application running?',
      0,
      { cause: String(err && err.message) }
    );
  }

  const type = response.headers.get('Content-Type') || '';
  let body = null;
  if (type.includes('json')) {
    try { body = await response.json(); } catch (err) { body = null; }
  }

  if (!response.ok) {
    const envelope = body && body.error;
    throw new ApiError(
      envelope ? envelope.code : 'HTTP_' + response.status,
      envelope ? envelope.message : `The API returned ${response.status}.`,
      response.status,
      envelope ? envelope.details : {}
    );
  }
  if (body === null) {
    throw new ApiError('BAD_RESPONSE', 'The API returned a non-JSON body.', response.status, {});
  }
  return body;
}

function apiGet(path, params) {
  const query = new URLSearchParams();
  Object.keys(params || {}).forEach((key) => {
    const value = params[key];
    if (value === null || value === undefined || value === '') return;
    if (Array.isArray(value)) value.forEach((v) => query.append(key, v));
    else query.append(key, value);
  });
  const qs = query.toString();
  return api(path + (qs ? '?' + qs : ''));
}

function apiPost(path, payload) {
  return api(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

/** DELETE a resource. The backend answers with a JSON body, which `api` requires. */
function apiDelete(path) {
  return api(path, { method: 'DELETE' });
}

/* ------------------------------------------------------------------ sequencing */

/** Monotonic request ids, so a slow earlier response cannot overwrite a newer one. */
class Sequencer {
  constructor() { this.current = 0; }
  next() { return ++this.current; }
  isCurrent(id) { return id === this.current; }
  /** Invalidate everything in flight — used when the selection itself changes. */
  invalidate() { this.current += 1; }
}

/* ----------------------------------------------------------------------- DOM */

const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function clear(node) { while (node && node.firstChild) node.removeChild(node.firstChild); }

/**
 * Render the API's `[[hl]]`…`[[/hl]]` snippet sentinels as <mark> elements.
 *
 * The sentinels are plain text on purpose (see the API docstring for
 * /api/search/clauses): the surrounding content came out of a PDF, and
 * assembling HTML from document text is how a document becomes a script.
 * Everything between the sentinels goes in through textContent.
 */
function highlight(snippet) {
  const fragment = document.createDocumentFragment();
  const parts = String(snippet == null ? '' : snippet).split(/(\[\[hl\]\]|\[\[\/hl\]\])/);
  let on = false;
  parts.forEach((part) => {
    if (part === '[[hl]]') { on = true; return; }
    if (part === '[[/hl]]') { on = false; return; }
    if (!part) return;
    if (on) fragment.appendChild(el('mark', null, part));
    else fragment.appendChild(document.createTextNode(part));
  });
  return fragment;
}

/** A dashed note in the supplied design, used for every empty and error state. */
function noteNode(kind, heading, body) {
  const node = el('div', 'note' + (kind ? ' ' + kind : ''));
  node.appendChild(el('h2', null, heading));
  if (body) node.appendChild(el('p', null, body));
  return node;
}

/** Replace a container's contents with an error state built from an ApiError. */
function showError(container, err, what) {
  clear(container);
  const heading = err && err.code === 'BACKEND_UNREACHABLE'
    ? 'The backend is not responding'
    : `Could not load ${what}`;
  const detail = err && err.message ? err.message : 'Unknown error.';
  const node = noteNode('bad', heading, detail);
  if (err && err.code && err.code !== 'BACKEND_UNREACHABLE') {
    node.appendChild(el('p', 'meta', 'Error code: ' + err.code));
  }
  container.appendChild(node);
}

/** Loading placeholder rows, in the paper palette. */
function showSkeleton(container, rows) {
  clear(container);
  for (let i = 0; i < (rows || 3); i += 1) {
    const card = el('div', 'card');
    card.appendChild(el('div', 'skeleton wide'));
    card.appendChild(el('div', 'skeleton half'));
    card.appendChild(el('div', 'skeleton half'));
    container.appendChild(card);
  }
}

/* -------------------------------------------------------------------- format */

function fmtDate(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

function plural(n, one, many) { return `${n} ${n === 1 ? one : (many || one + 's')}`; }

/**
 * A human label for a stored segment: "Section 3.2" when the detected number
 * really looks like a section number, otherwise just "Passage".
 *
 * The segmenter records any number at the start of a line as a candidate
 * clause number. In a press backgrounder that means figures -- "998.7 lakh
 * applications", "46.1 per cent", "55.08 lakh" -- which a reader then saw as
 * "998.7. clause". A real section number is small, has no leading zero, and
 * is not immediately followed by a unit.
 */
function sectionLabel(clauseNumber, text, heading) {
  const n = String(clauseNumber || '').trim().replace(/\.$/, '');
  const head = heading ? String(heading).trim() : '';
  const looksLikeSection = (() => {
    if (!n) return false;
    if (/^\(?[a-z]{1,3}\)?$/i.test(n)) return true;                 // (a), (iv)
    if (!/^\d+(\.\d+){0,3}$/.test(n)) return false;
    const parts = n.split('.');
    if (parts.some((p) => p.length > 2 || (p.length > 1 && p[0] === '0'))) return false;
    if (parts.some((p) => Number(p) > 60)) return false;
    const after = String(text || '').trim().slice(n.length).trim().toLowerCase();
    if (/^(\.|\s)*(per\s*cent|percent|%|lakh|crore|million|billion|thousand|km|kg|years?|days?|months?)\b/.test(after)) return false;
    return true;
  })();
  if (looksLikeSection) return 'Section ' + n + (head ? ' — ' + head : '');
  return head || 'Passage';
}

/** "page 3" or "pages 3–5". */
function pageLabel(start, end) {
  return start === end || !end ? `page ${start}` : `pages ${start}–${end}`;
}

function orDash(value) {
  if (value === null || value === undefined || value === '') return 'Not stated';
  return String(value);
}

/* ------------------------------------------------------------------- session */

/**
 * The signed-in profile, as stored by the sign-in page.
 *
 * This only decorates the header and never decides what anyone may see: the
 * server does that from the session token.
 */
function currentUser() {
  try {
    const raw = localStorage.getItem('bodhsetu_user') || sessionStorage.getItem('bodhsetu_user');
    if (!raw) return null;
    const user = JSON.parse(raw);
    return user && typeof user === 'object' ? user : null;
  } catch (err) {
    return null;
  }
}

function userInitial() {
  const user = currentUser();
  const name = (user && user.full_name) || localStorage.getItem('bodhsetu_registered_name') || '';
  return name.trim() ? name.trim().charAt(0).toUpperCase() : 'C';
}

/* ---------------------------------------------------------------------- saved */

/**
 * The saved list, kept in this browser.
 *
 * Only identifiers are stored locally; every saved item's title, pages and
 * text are re-read from the API when the Saved page renders, so nothing on
 * that page is a cached copy of document content. There is no `saved_items`
 * table: saved references stay in this browser.
 */
const SAVED_KEY = 'bodhsetu_saved_v1';

/* Recently opened documents: a per-browser convenience, nothing else. */
const RECENT_KEY = 'bodhsetu_recent_documents';
function recentDocuments() {
  try { return JSON.parse(localStorage.getItem(RECENT_KEY) || '[]') || []; } catch (err) { return []; }
}
function rememberDocument(documentId, title) {
  try {
    const list = recentDocuments().filter((d) => d.document_id !== documentId);
    list.unshift({ document_id: documentId, title: title, opened_at: new Date().toISOString() });
    localStorage.setItem(RECENT_KEY, JSON.stringify(list.slice(0, 10)));
  } catch (err) { /* private mode or quota: nothing to remember */ }
}

function savedItems() {
  try {
    const raw = localStorage.getItem(SAVED_KEY);
    const list = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) ? list : [];
  } catch (err) {
    return [];
  }
}

function savedKeyOf(item) {
  return item.kind === 'clause' ? 'clause:' + item.clause_id : 'document:' + item.document_id;
}

function isSaved(item) {
  const key = savedKeyOf(item);
  return savedItems().some((entry) => savedKeyOf(entry) === key);
}

function toggleSaved(item) {
  const key = savedKeyOf(item);
  const list = savedItems().filter((entry) => savedKeyOf(entry) !== key);
  const added = list.length === savedItems().length;
  if (added) list.unshift(Object.assign({ saved_at: new Date().toISOString() }, item));
  try { localStorage.setItem(SAVED_KEY, JSON.stringify(list.slice(0, 200))); } catch (err) { /* quota */ }
  return added;
}

function removeSaved(item) {
  const key = savedKeyOf(item);
  const list = savedItems().filter((entry) => savedKeyOf(entry) !== key);
  try { localStorage.setItem(SAVED_KEY, JSON.stringify(list)); } catch (err) { /* quota */ }
}

/* ---------------------------------------------------------------------- shell */

// Ordered by BodhSetu's purpose: what changed, and what it means for you.
const NAV = [
  { href: 'user_home.html', label: 'Briefing', key: 'home' },
  { href: 'updates.html', label: 'What changed', key: 'updates' },
  { href: 'explore.html', label: 'Library', key: 'explore' },
  { href: 'chat.html', label: 'Ask', key: 'ask' },
  { href: 'persona.html', label: 'My profile', key: 'persona' },
];

/**
 * Build the header the supplied pages use, with one entry marked active.
 *
 * The markup mirrors user_home.html's header exactly — same nav, same
 * language select, same avatar circle — so a page built here is
 * indistinguishable from the ones that shipped with the design.
 */
function mountHeader(activeKey) {
  const header = el('header', 'site');

  const brand = el('a', 'brand');
  brand.href = 'user_home.html';
  brand.setAttribute('aria-label', 'BodhSetu briefing');
  brand.appendChild(el('span', 'brand-mark', 'ब'));
  brand.appendChild(el('span', 'brand-name', 'BodhSetu'));
  header.appendChild(brand);

  const nav = el('nav');
  nav.setAttribute('aria-label', 'Main navigation');
  NAV.forEach((entry) => {
    const link = el('a', entry.key === activeKey ? 'active' : null, entry.label);
    link.href = entry.href;
    if (entry.key === activeKey) link.setAttribute('aria-current', 'page');
    nav.appendChild(link);
  });

  const right = el('div', 'right');
  const select = el('select');
  select.setAttribute('aria-label', 'Select language');
  select.appendChild(el('option', null, 'English'));
  select.appendChild(el('option', null, 'हिन्दी'));
  select.classList.add('compact');
  // Hindi output is Open Decision D-3 and is paused: the control is part of
  // the supplied design and stays, but it must not pretend to translate.
  // The notice is inline rather than a dialog — a modal would block the page
  // and says nothing an inline line cannot.
  select.addEventListener('change', (event) => {
    if (event.target.selectedIndex === 1) {
      event.target.selectedIndex = 0;
      const existing = document.getElementById('lang-notice');
      if (existing) existing.remove();
      const notice = el('p', 'meta', 'हिन्दी अनुवाद अभी उपलब्ध नहीं है — Hindi output is not implemented yet.');
      notice.id = 'lang-notice';
      notice.style.width = '100%';
      notice.style.textAlign = 'right';
      header.appendChild(notice);
      setTimeout(() => { const n = document.getElementById('lang-notice'); if (n) n.remove(); }, 6000);
    }
  });

  const user = currentUser();
  const accountWrap = el('div', 'account-wrap');

  if (user) {
    const button = el('button', 'account-pill');
    button.type = 'button';
    button.setAttribute('aria-expanded', 'false');
    button.title = 'Account menu';

    const avatar = el('span', 'avatar', userInitial());
    const label = el('span', 'account-label', user.full_name || 'Citizen account');
    button.appendChild(avatar);
    button.appendChild(label);

    const menu = el('div', 'account-menu');
    menu.hidden = true;

    const summary = el('div', 'account-item account-summary');
    summary.appendChild(el('div', 'account-summary-name', user.full_name || 'Citizen account'));
    summary.appendChild(el('div', 'account-summary-meta', user.primary_occupation || 'Occupation not stated'));
    menu.appendChild(summary);

    const profile = el('button', 'account-item', 'Profile / account');
    profile.type = 'button';
    profile.addEventListener('click', () => { window.location.href = 'persona.html'; });
    menu.appendChild(profile);
    // Admins only (decided by the server): the Supervisor log.
    api('/admin/whoami').then((who) => {
      if (!who || !who.admin) return;
      const log = el('button', 'account-item', 'Supervisor log');
      log.type = 'button';
      log.addEventListener('click', () => { window.location.href = 'admin.html'; });
      profile.after(log);
    }).catch(() => {});

    const about = el('div', 'account-item account-detail', user.about || user.residence_area || 'About information not added yet');
    menu.appendChild(about);

    const logout = el('button', 'account-item danger', 'Logout');
    logout.type = 'button';
    logout.addEventListener('click', async () => {
      try {
        await api('/logout', { method: 'POST' });
      } catch (err) {
        console.warn('Logout failed on the server; clearing local auth anyway.', err);
      }
      clearAuthState();
      window.location.href = 'login.html';
    });
    menu.appendChild(logout);

    const toggle = () => {
      const open = !menu.hidden;
      menu.hidden = open;
      button.setAttribute('aria-expanded', String(!open));
    };
    button.addEventListener('click', (event) => {
      event.preventDefault();
      toggle();
    });
    document.addEventListener('click', (event) => {
      if (!accountWrap.contains(event.target)) {
        menu.hidden = true;
        button.setAttribute('aria-expanded', 'false');
      }
    });

    accountWrap.appendChild(button);
    accountWrap.appendChild(menu);
  } else {
    const account = el('a', 'account-pill');
    account.href = 'login.html';
    account.title = 'Sign in';
    const avatar = el('span', 'avatar', 'C');
    const label = el('span', 'account-label', 'Citizen account');
    account.appendChild(avatar);
    account.appendChild(label);
    accountWrap.appendChild(account);
  }

  const add = el('a', 'header-cta' + (activeKey === 'add' ? ' active' : ''), '+ Add a policy');
  add.href = 'discover.html';
  right.appendChild(add);
  right.appendChild(select);
  right.appendChild(accountWrap);
  header.appendChild(nav);
  header.appendChild(right);
  document.body.insertBefore(header, document.body.firstChild);
  return header;
}

function mountFooter(text) {
  const footer = el('footer', 'site', text || 'Answers grounded in official sources.');
  document.body.appendChild(footer);
  return footer;
}

/** Read a query-string parameter. */
function param(name) {
  return new URLSearchParams(window.location.search).get(name);
}

/* ------------------------------------------------------------- change table */

const CHANGE_FIRST_ROWS = 12;

function changeSource(label, ref) {
  if (!ref) return null;
  const link = el('a', 'src-link', label + ' · ' + pageLabel(ref.page_start, ref.page_end));
  link.href = 'document.html?' + new URLSearchParams({
    document_id: ref.document_id, version_id: ref.version_id, clause_id: ref.clause_id,
  }).toString();
  link.target = '_blank';
  link.rel = 'noopener';
  return link;
}

function changeCell(label, value, context) {
  const cell = el('td');
  cell.setAttribute('data-label', label);
  cell.appendChild(el('div', 'ct-value', value));
  // The sentence around the value, for reading it in place.
  if (context && context !== value) cell.appendChild(el('div', 'ct-context', context));
  return cell;
}

/**
 * Render the rows of POST /api/compare/table. Everything is set as text.
 * Used by Compare and by Policy Watch alerts, so they cannot drift apart.
 */
function renderChangeTable(container, rows, options) {
  const opts = options || {};
  clear(container);
  if (!rows.length) {
    container.appendChild(noteNode(null, 'No substantive changes', 'Only spacing or headings differ.'));
    return;
  }
  const categories = [...new Set(rows.map((r) => r.category))];
  const chips = el('div', 'ct-chips');
  const table = el('table', 'change-table');
  const head = el('tr');
  ['What changed', 'Before', 'After', 'About you?', 'Source'].forEach((t) => head.appendChild(el('th', null, t)));
  const thead = el('thead');
  thead.appendChild(head);
  table.appendChild(thead);
  const body = el('tbody');
  table.appendChild(body);
  const more = el('button', 'ghost', '');
  more.type = 'button';
  let chosen = null;
  let showAll = false;

  const draw = () => {
    clear(body);
    const matching = rows.filter((r) => !chosen || r.category === chosen);
    const shown = showAll ? matching : matching.slice(0, opts.limit || CHANGE_FIRST_ROWS);
    shown.forEach((row) => {
      const tr = el('tr');
      const what = el('td');
      what.setAttribute('data-label', 'What changed');
      what.appendChild(el('span', 'ct-cat', row.category));
      what.appendChild(el('div', 'ct-topic', row.topic));
      if (row.uncertain_match) what.appendChild(el('span', 'tag modified', 'check this match'));
      if (row.found_elsewhere) {
        what.appendChild(el('span', 'tag unchanged', 'probably moved'));
        tr.classList.add('ct-doubtful');
      }
      tr.appendChild(what);
      const before = changeCell('Before', row.before, row.before_context);
      const after = changeCell('After', row.after, row.after_context);
      before.classList.add('ct-before');
      after.classList.add('ct-after');
      tr.appendChild(before);
      tr.appendChild(after);
      const about = el('td');
      about.setAttribute('data-label', 'About you?');
      const level = row.relevance && row.relevance.level;
      const badge = el('span', level === 'mentions_you' ? 'tag strong' : 'tag unchanged',
        level === 'mentions_you' ? 'Mentions you' : level === 'not_specific' ? 'Not specific' : '—');
      badge.title = (row.relevance && row.relevance.reason) || 'Not checked';
      about.appendChild(badge);
      tr.appendChild(about);
      const source = el('td');
      source.setAttribute('data-label', 'Source');
      [changeSource('Older', row.old_source), changeSource('Newer', row.new_source)]
        .forEach((link) => { if (link) source.appendChild(link); });
      source.appendChild(el('div', 'ct-context', '✓ checked against the page'));
      tr.appendChild(source);
      body.appendChild(tr);
    });
    more.hidden = matching.length <= shown.length;
    more.textContent = `Show all ${matching.length}`;
    Array.from(chips.children).forEach((chip) => {
      chip.setAttribute('aria-pressed', String((chip.dataset.category || null) === chosen));
    });
  };

  [[null, `All (${rows.length})`]]
    .concat(categories.map((c) => [c, `${c} (${rows.filter((r) => r.category === c).length})`]))
    .forEach(([category, label]) => {
      const chip = el('button', 'pill', label);
      chip.type = 'button';
      if (category) chip.dataset.category = category;
      chip.addEventListener('click', () => { chosen = category; showAll = false; draw(); });
      chips.appendChild(chip);
    });
  more.addEventListener('click', () => { showAll = true; draw(); });
  container.appendChild(chips);
  container.appendChild(table);
  container.appendChild(more);
  draw();
}

/** The model-written summary, always labelled, with what the checker did. */
function summaryNode(summary) {
  if (!summary || !summary.text) return null;
  const box = el('div', 'ct-summary');
  box.appendChild(el('div', 'ct-summary-head', 'In plain words (written by the AI model)'));
  String(summary.text).split('\n').filter((l) => l.trim()).forEach((line) => {
    box.appendChild(el('p', null, line.replace(/\*\*/g, '')));
  });
  const rejected = (summary.rejected_figures || []).join(', ');
  box.appendChild(el('div', 'ct-context',
    'Only figures are checked automatically, not the wording. Rely on the table and its source pages.'));
  box.appendChild(el('div', 'ct-context',
    summary.status === 'verified'
      ? 'Every figure above was found in the verified table'
        + (rejected ? ` (a first draft was rejected for: ${rejected}).` : '.')
      : summary.status === 'trimmed'
        ? `Sentences with figures not in the table were removed (${rejected}).`
        : 'Check the table below.'));
  return box;
}

/* -------------------------------------------------------------- eligibility */

const ELIGIBILITY_WORDS = {
  meets_checked: ['All checked conditions met', 'tag strong'],
  needs_info: ['Need more details', 'tag modified'],
  not_eligible: ['Not eligible', 'tag removed'],
};

/** One scheme's rule-by-rule verdict, each condition with its quoted source. */
function eligibilityCard(result) {
  const card = el('div', 'card elig');
  const top = el('div', 'elig-top');
  top.appendChild(el('h3', null, result.short));
  const [word, cls] = ELIGIBILITY_WORDS[result.status] || [result.status, 'tag'];
  top.appendChild(el('span', cls, word));
  card.appendChild(top);
  card.appendChild(el('p', 'meta', result.summary));
  const list = el('ul', 'elig-list');
  result.checks.forEach((check) => {
    const item = el('li', 'elig-' + check.outcome);
    const mark = check.outcome === 'met' ? '✓' : check.outcome === 'not_met' ? '✕' : '?';
    item.appendChild(el('span', 'elig-mark', mark));
    const text = el('div');
    text.appendChild(el('div', 'elig-label', check.label));
    if (check.your_value) {
      text.appendChild(el('div', 'ct-context', `Yours: ${check.your_value} (${check.value_from})`));
    }
    const why = el('details');
    why.appendChild(el('summary', null, `Source, page ${check.page}`));
    why.appendChild(el('blockquote', null, check.quote));
    if (check.caveat) why.appendChild(el('div', 'ct-context', check.caveat));
    text.appendChild(why);
    item.appendChild(text);
    list.appendChild(item);
  });
  card.appendChild(list);
  const also = el('details');
  also.appendChild(el('summary', null, 'What these rules cannot check'));
  result.unchecked.forEach((line) => also.appendChild(el('p', 'ct-context', '• ' + line)));
  card.appendChild(also);
  const foot = el('p', 'meta', result.as_of + ' ');
  const link = el('a', null, 'Official document ↗');
  link.href = result.url;
  link.target = '_blank';
  link.rel = 'noopener';
  foot.appendChild(link);
  card.appendChild(foot);
  return card;
}

