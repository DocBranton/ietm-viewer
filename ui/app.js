// AFRL / 711 HPW / RHW
// November 2026
// Distribution C: U.S. Government Agencies and their Contractors

const $ = (sel) => document.querySelector(sel);
const view = $('#view');
const statusBanner = $('#statusBanner');
const statusCopy = $('#statusCopy');
const progressBar = $('#progressBar');
const searchInput = $('#searchInput');
const searchResults = $('#searchResults');
const searchHint = $('#searchHint');

const state = {
  corpus: 'From_KC46',
  ready: false,
  stats: null,
  publications: [],
  chapters: [],
  pollTimer: null,
  searchTimer: null,
};

const esc = (value) => String(value ?? '').replace(/[&<>"']/gu, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[c]));

async function api(url) {
  const response = await fetch(url);
  let data = null;
  try { data = await response.json(); } catch { /* non-JSON */ }
  if (!response.ok) throw new Error(data?.error || `HTTP ${response.status}`);
  return data;
}

/* ------------------------------ boot ------------------------------ */

async function pollStatus() {
  let status;
  try {
    status = await api('/api/status');
  } catch (err) {
    statusBanner.hidden = false;
    statusCopy.textContent = `Cannot reach server: ${err.message}`;
    state.pollTimer = setTimeout(pollStatus, 1200);
    return;
  }
  state.corpus = status.corpus || state.corpus;
  $('#corpusName').textContent = state.corpus;

  if (status.status === 'ready') {
    state.ready = true;
    statusBanner.hidden = true;
    await loadSidebar(status.stats);
    route();
    return;
  }
  statusBanner.hidden = false;
  if (status.status === 'error') {
    statusCopy.textContent = `Indexing failed: ${status.error || 'unknown error'}`;
    progressBar.style.width = '0%';
    return;
  }
  const progress = status.progress || {};
  const done = Number(progress.done) || 0;
  const total = Number(progress.total) || 0;
  statusCopy.textContent = total
    ? `Indexing corpus… ${done.toLocaleString()} / ${total.toLocaleString()} XML files`
    : 'Starting corpus index…';
  progressBar.style.width = total ? `${Math.round((done / total) * 100)}%` : '4%';
  state.pollTimer = setTimeout(pollStatus, 700);
}

async function loadSidebar(stats) {
  state.stats = stats;
  const [publications, chapters] = await Promise.all([
    api('/api/publications').then((d) => d.publications).catch(() => []),
    api('/api/chapters').then((d) => d.chapters).catch(() => []),
  ]);
  state.publications = publications;
  state.chapters = chapters;
  renderTopStats(stats);
  renderPublications(publications);
  renderChapters(chapters);
}

function renderTopStats(stats) {
  if (!stats) return;
  $('#topStats').innerHTML = [
    `<span><b>${stats.dataModules.toLocaleString()}</b> data modules</span>`,
    `<span><b>${stats.publications.toLocaleString()}</b> publications</span>`,
    `<span><b>${stats.graphics.toLocaleString()}</b> graphics</span>`,
  ].join('');
}

function renderPublications(publications) {
  $('#pubCount').textContent = publications.length ? `(${publications.length})` : '';
  $('#publicationList').innerHTML = publications.map((p) => `
    <li><a href="#/pm?path=${encodeURIComponent(p.path)}">${esc(p.title)}
      <span class="nav-meta">${esc(p.pmc)} · ${esc(issueLabel(p.issue))}</span></a></li>
  `).join('') || '<li class="muted">No publication modules found.</li>';
}

function renderChapters(chapters) {
  $('#chapterCount').textContent = chapters.length ? `(${chapters.length})` : '';
  $('#chapterList').innerHTML = chapters.map((c) => `
    <li><a href="#/chapter?code=${encodeURIComponent(c.code)}" title="${esc(c.sample)}">
      <span>${esc(c.code)}</span><span class="count">${c.count.toLocaleString()}</span></a></li>
  `).join('') || '<li class="muted">No chapters found.</li>';
}

/* ----------------------------- routing ---------------------------- */

function parseHash() {
  const raw = (location.hash || '#/').slice(1);
  const at = raw.indexOf('?');
  const path = (at < 0 ? raw : raw.slice(0, at)).replace(/^\/+$/u, '');
  const params = new URLSearchParams(at < 0 ? '' : raw.slice(at + 1));
  return { path: path || '', params };
}

function route() {
  if (!state.ready) return;
  const { path, params } = parseHash();
  if (path === 'dm') return showDm(params.get('path'), params.get('anchor'));
  if (path === 'pm') return showPm(params.get('path'));
  if (path === 'chapter') return showChapter(params.get('code'));
  if (path === 'search') return showSearchPage(params.get('q') || '');
  if (path === 'browse') return showBrowse();
  return showHome();
}

view.addEventListener('click', (event) => {
  const anchor = event.target.closest('a[data-anchor]');
  if (!anchor) return;
  const id = anchor.getAttribute('data-anchor');
  const target = id ? document.getElementById(id) : null;
  if (target) {
    event.preventDefault();
    scrollToAnchor(id);
  }
});

function scrollToAnchor(id) {
  const target = document.getElementById(id);
  if (!target) return;
  target.scrollIntoView({ behavior: 'smooth', block: 'start' });
  target.classList.remove('flash');
  // restart the animation
  void target.offsetWidth;
  target.classList.add('flash');
  setTimeout(() => target.classList.remove('flash'), 1500);
}

function setView(html) {
  view.innerHTML = html;
}

/* ------------------------------ pages ----------------------------- */

function issueLabel(issue) {
  if (!issue || !issue.issueNumber) return 'issue ?';
  return `iss ${issue.issueNumber}${issue.inWork ? `-${issue.inWork}` : ''}`;
}
function languageLabel(language) {
  if (!language || !language.languageIsoCode) return '';
  return `${language.languageIsoCode}-${language.countryIsoCode || ''}`.replace(/-$/u, '');
}
function dateLabel(meta) {
  const d = meta.date || {};
  if (!d.year) return '';
  return [d.year, String(d.month ?? '').padStart(2, '0'), String(d.day ?? '').padStart(2, '0')].filter(Boolean).join('-');
}

function chip(label, value, cls = '') {
  if (!value) return '';
  return `<span class="chip ${cls}">${esc(label)} <b>${esc(value)}</b></span>`;
}

function docHead(meta, { kind, parseError } = {}) {
  const isPm = kind === 'pm';
  const title = meta.techName || meta.title || 'Untitled';
  const subtitle = !isPm && meta.infoName && meta.infoName !== title ? meta.infoName : '';
  const chips = [
    isPm ? chip('PMC', meta.pmc, 'dmc') : chip('DMC', meta.dmc, 'dmc'),
    chip('Issue', issueLabel(meta.issue)),
    chip('Date', dateLabel(meta)),
    chip('Language', languageLabel(meta.language)),
    !isPm ? chip('Chapter', meta.chapter) : '',
    chip('Type', meta.issueType),
    chip('Classification', meta.security),
    chip('Partner', meta.partner),
    chip('Originator', meta.originator),
    meta.applicability ? chip('Applicability', meta.applicability) : '',
  ].filter(Boolean).join('');
  return `
    <header class="doc-head">
      <div class="kicker">${isPm ? 'PUBLICATION MODULE' : 'DATA MODULE'}</div>
      <h1>${esc(title)}</h1>
      ${subtitle ? `<div class="subtitle">${esc(subtitle)}</div>` : ''}
      <div class="chips">${chips}</div>
      <div class="doc-path">${esc(meta.path || '')}</div>
      ${parseError ? `<div class="parse-warning">Parse warning: ${esc(parseError)}</div>` : ''}
    </header>`;
}

function tocCard(toc, path) {
  if (!toc || !toc.length) return '';
  const items = toc.map((item) => {
    const depth = Math.min(4, item.depth);
    const label = esc(item.text);
    if (!item.id) return `<li class="depth-${depth}"><span class="muted">${label}</span></li>`;
    return `<li class="depth-${depth}"><a href="#/dm?path=${encodeURIComponent(path)}&anchor=${encodeURIComponent(item.id)}" data-anchor="${esc(item.id)}">${label}</a></li>`;
  }).join('');
  return `<details class="toc-card"><summary>Contents (${toc.length})</summary><ul class="toc-list">${items}</ul></details>`;
}

async function showDm(path, anchor) {
  if (!path) return showHome();
  setView('<div class="loading">Loading data module…</div>');
  try {
    const data = await api(`/api/dm?path=${encodeURIComponent(path)}`);
    setView(`${docHead(data.meta, { kind: 'dm', parseError: data.parseError })}
      ${tocCard(data.toc, data.path)}
      <article class="article">${data.html || '<p class="empty">No content.</p>'}</article>`);
    if (anchor) requestAnimationFrame(() => scrollToAnchor(anchor));
  } catch (err) {
    setView(`<div class="error-box">Could not load data module.<br>${esc(err.message)}</div>`);
  }
}

async function showPm(path) {
  if (!path) return showHome();
  setView('<div class="loading">Loading publication…</div>');
  try {
    const data = await api(`/api/pm?path=${encodeURIComponent(path)}`);
    setView(`${docHead(data.meta, { kind: 'pm', parseError: data.parseError })}
      <article class="article">${data.html || '<p class="empty">No entries.</p>'}</article>`);
  } catch (err) {
    setView(`<div class="error-box">Could not load publication.<br>${esc(err.message)}</div>`);
  }
}

async function showChapter(code) {
  if (!code) return showHome();
  setView('<div class="loading">Loading chapter…</div>');
  try {
    const data = await api(`/api/search?chapter=${encodeURIComponent(code)}&limit=1000`);
    setView(resultList(`Chapter ${esc(code)}`, data, `#/chapter?code=${encodeURIComponent(code)}`));
  } catch (err) {
    setView(`<div class="error-box">Could not load chapter.<br>${esc(err.message)}</div>`);
  }
}

async function showBrowse() {
  setView('<div class="loading">Loading data modules…</div>');
  try {
    const data = await api('/api/search?limit=1000');
    setView(resultList('All data modules', data, '#/browse'));
  } catch (err) {
    setView(`<div class="error-box">Could not load modules.<br>${esc(err.message)}</div>`);
  }
}

async function showSearchPage(query) {
  if (!query) return showHome();
  setView('<div class="loading">Searching…</div>');
  try {
    const data = await api(`/api/search?q=${encodeURIComponent(query)}&limit=500`);
    setView(resultList(`Search: ${esc(query)}`, data, `#/search?q=${encodeURIComponent(query)}`));
  } catch (err) {
    setView(`<div class="error-box">Search failed.<br>${esc(err.message)}</div>`);
  }
}

function resultList(heading, data, href) {
  const rows = data.results.map((r) => `
    <li><a class="result-row" href="#/dm?path=${encodeURIComponent(r.path)}">
      <div class="rr-title">${esc(r.title)}</div>
      <div class="rr-meta">${esc(r.dmc)} · chapter ${esc(r.chapter ?? '??')} · ${esc(issueLabel(r.issue))}${r.issueDate ? ` · ${esc(r.issueDate)}` : ''}</div>
    </a></li>`).join('');
  const truncated = data.total > data.results.length
    ? `<div class="result-header">Showing ${data.results.length} of ${data.total.toLocaleString()} matches.</div>` : '';
  return `<h1 style="font-size:22px;margin:4px 0 6px">${heading}</h1>
    <div class="result-header">${data.total.toLocaleString()} data module${data.total === 1 ? '' : 's'}</div>
    ${truncated}
    <ul class="result-list">${rows || '<li class="loading">No matches.</li>'}</ul>`;
}

function showHome() {
  const stats = state.stats || {};
  const cards = [
    ['Data modules', stats.dataModules],
    ['Publications', stats.publications],
    ['Chapters', stats.chapters],
    ['Graphics', stats.graphics],
  ].map(([label, value]) => `
    <div class="stat"><div class="value">${Number(value || 0).toLocaleString()}</div><div class="label">${label}</div></div>`).join('');

  const latest = state.publications.slice(0, 12).map((p) => `
    <a class="pub-card" href="#/pm?path=${encodeURIComponent(p.path)}">
      <div class="pc-title">${esc(p.title)}</div>
      <div class="pc-meta">${esc(p.pmc)} · ${esc(issueLabel(p.issue))}${p.issueDate ? ` · ${esc(p.issueDate)}` : ''}</div>
    </a>`).join('');

  setView(`
    <section class="hero">
      <div class="kicker">TECHNICAL INTELLIGENCE WORKSPACE</div><h1>Discover authoritative technical knowledge</h1>
      <p>Browse the <b>${esc(state.corpus)}</b> corpus by publication, ATA chapter, or search.
      Explore source XML, publication relationships and technical illustrations. Search currently matches indexed metadata; verify applicability and revision against the authorized source.</p>
    </section>
    <div class="stat-grid">${cards}</div>
    <p style="margin:-10px 0 26px"><a href="#/browse">Browse all ${Number(stats.dataModules || 0).toLocaleString()} data modules →</a></p>
    <h2 class="section-title">Publications</h2>
    <div class="pub-grid">${latest}</div>
  `);
}

/* ------------------------------ search ---------------------------- */

function debounceSearch() {
  clearTimeout(state.searchTimer);
  const query = searchInput.value.trim();
  if (query.length < 2) {
    searchResults.innerHTML = '';
    searchHint.hidden = false;
    return;
  }
  searchHint.hidden = true;
  state.searchTimer = setTimeout(async () => {
    try {
      const data = await api(`/api/search?q=${encodeURIComponent(query)}&limit=60`);
      searchResults.innerHTML = data.results.map((r) => `
        <a class="search-result" href="#/dm?path=${encodeURIComponent(r.path)}">
          <div class="sr-title">${highlight(r.title, query)}</div>
          <div class="sr-meta">${esc(r.dmc)} · ch ${esc(r.chapter ?? '??')}</div>
        </a>`).join('') || '<div class="search-hint">No matches.</div>';
    } catch (err) {
      searchResults.innerHTML = `<div class="search-hint">Search failed: ${esc(err.message)}</div>`;
    }
  }, 220);
}

function highlight(text, query) {
  const safe = esc(text);
  const tokens = query.split(/\s+/u).filter(Boolean).map((t) => t.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&'));
  if (!tokens.length) return safe;
  try {
    return safe.replace(new RegExp(`(${tokens.join('|')})`, 'giu'), '<mark>$1</mark>');
  } catch {
    return safe;
  }
}

searchInput.addEventListener('input', debounceSearch);
searchInput.addEventListener('keydown', (event) => {
  if (event.key === 'Enter') {
    const query = searchInput.value.trim();
    if (query.length >= 2) location.hash = `#/search?q=${encodeURIComponent(query)}`;
  }
});

window.addEventListener('hashchange', () => { searchResults.innerHTML = ''; route(); });

pollStatus();

/* TO Navigator workspace enhancements */
document.querySelector('#focusSearch').addEventListener('click', () => searchInput.focus());
function updateNavigator() {
  document.querySelectorAll('.navigator a').forEach(a => {
    if (a.getAttribute('href') === (location.hash || '#/')) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
}
window.addEventListener('hashchange', updateNavigator);
updateNavigator();
const dialog = document.createElement('dialog');
dialog.className = 'figure-dialog';
dialog.setAttribute('aria-label', 'Technical illustration viewer');
dialog.innerHTML = '<div class="figure-tools"><strong>Technical illustration</strong><button type="button" data-zoom="-25" aria-label="Zoom out">−</button><span class="zoom-value">100%</span><button type="button" data-zoom="25" aria-label="Zoom in">+</button><button type="button" data-reset>Fit</button><button type="button" class="close-figure">Close</button></div><div class="figure-stage"><img alt=""></div>';
document.body.append(dialog);
let figureZoom = 100;
const figureImage = dialog.querySelector('img');
function setFigureZoom(value) {
  figureZoom = Math.max(50, Math.min(400, value));
  figureImage.style.width = figureZoom + '%';
  dialog.querySelector('.zoom-value').textContent = figureZoom + '%';
}
function openFigure(img) {
  if (!img.complete || !img.naturalWidth) return;
  figureImage.src = img.currentSrc || img.src;
  figureImage.alt = img.alt || 'Source technical illustration';
  setFigureZoom(100);
  dialog.showModal();
}
view.addEventListener('click', event => {
  const img = event.target.closest('.graphic img');
  if (img && !img.closest('a')) openFigure(img);
});
view.addEventListener('keydown', event => {
  if ((event.key === 'Enter' || event.key === ' ') && event.target.matches('.graphic img')) {
    event.preventDefault(); openFigure(event.target);
  }
});
new MutationObserver(() => {
  view.querySelectorAll('.graphic img:not([tabindex])').forEach(img => {
    if (!img.closest('a')) { img.tabIndex = 0; img.setAttribute('aria-label', (img.alt || 'Technical illustration') + ' — open viewer'); }
  });
}).observe(view, {childList:true, subtree:true});
dialog.querySelectorAll('[data-zoom]').forEach(button => button.addEventListener('click', () => setFigureZoom(figureZoom + Number(button.dataset.zoom))));
dialog.querySelector('[data-reset]').addEventListener('click', () => setFigureZoom(100));
dialog.querySelector('.close-figure').addEventListener('click', () => dialog.close());
dialog.addEventListener('close', () => figureImage.removeAttribute('src'));
