// AFRL / 711 HPW / RHW
// November 2026
// Distribution C: U.S. Government Agencies and their Contractors

import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { decodeXml } from './xml.mjs';
import { dmcKey, pmKey, formatDmc, formatPmc, DMC_FIELDS, PM_FIELDS } from './render.mjs';

const CACHE_VERSION = 4;
const HEAD_BYTES = 384 * 1024;
const XML_RE = /\.xml$/iu;
const GRAPHIC_RE = /\.(cgm|png|jpe?g|gif|svg|tiff?|webp)$/iu;
const FINGERPRINT_CONCURRENCY = 32;
const GRAPHIC_PRIORITY = ['.png', '.svg', '.jpg', '.jpeg', '.gif', '.webp', '.tif', '.tiff', '.cgm'];
const MAX_RESULTS = 1000;

/* ------------------------------- helpers ------------------------------- */

const DECODE = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ' };
function decodeEntities(value) {
  return String(value).replace(/&(#x?[0-9a-f]+|[a-z]+);/giu, (match, code) => {
    if (code[0] === '#') {
      const n = code[1].toLowerCase() === 'x' ? parseInt(code.slice(2), 16) : parseInt(code.slice(1), 10);
      return Number.isFinite(n) ? String.fromCodePoint(n) : match;
    }
    return DECODE[code.toLowerCase()] ?? match;
  });
}
const cleanXmlText = (value) => decodeEntities(String(value).replace(/<[^>]*>/gu, ' ').replace(/\s+/gu, ' ').trim());

function attrsOf(tag) {
  const out = {};
  const re = /([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/gu;
  let m;
  while ((m = re.exec(tag))) out[m[1]] = decodeEntities(m[2] ?? m[3] ?? '');
  return out;
}
function firstTag(text, name) {
  const m = new RegExp(`<${name}\\b([^>]*?)\\/?>`, 'iu').exec(text);
  return m ? attrsOf(m[1]) : null;
}
function firstText(text, name) {
  const m = new RegExp(`<${name}\\b[^>]*>([\\s\\S]*?)<\\/${name}>`, 'iu').exec(text);
  return m ? cleanXmlText(m[1]) : null;
}
const pad2 = (v) => String(v ?? '').padStart(2, '0');
const isoDate = (date) => (date?.year ? `${date.year}-${pad2(date.month)}-${pad2(date.day)}` : '');
const numeric = (v) => (/^\d+$/u.test(v ?? '') ? Number(v) : -1);
const versionRank = (entry) => [numeric(entry.issue?.issueNumber), numeric(entry.issue?.inWork)];

function compareVersion(a, b) {
  const ra = versionRank(a), rb = versionRank(b);
  return rb[0] - ra[0] || rb[1] - ra[1];
}

function within(parent, child) {
  const rel = path.relative(parent, child);
  return rel === '' || (!rel.startsWith(`..${path.sep}`) && rel !== '..' && !path.isAbsolute(rel));
}

async function* walk(dir) {
  let entries;
  try {
    entries = await fs.readdir(dir, { withFileTypes: true });
  } catch {
    return;
  }
  entries.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  for (const entry of entries) {
    if (entry.isSymbolicLink()) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === '.cache' || entry.name === 'node_modules' || entry.name.startsWith('.')) continue;
      yield* walk(full);
    } else if (entry.isFile()) {
      yield full;
    }
  }
}

async function readHead(full, size) {
  const length = Math.min(size, HEAD_BYTES);
  if (length <= 0) return '';
  const handle = await fs.open(full, 'r');
  try {
    const buffer = Buffer.allocUnsafe(length);
    const { bytesRead } = await handle.read(buffer, 0, length, 0);
    return decodeXml(buffer.subarray(0, bytesRead));
  } finally {
    await handle.close();
  }
}

async function mapLimit(items, limit, fn) {
  let next = 0;
  const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (true) {
      const index = next++;
      if (index >= items.length) return;
      await fn(items[index], index);
    }
  });
  await Promise.all(workers);
}

function assetPriority(rel) {
  const ext = path.extname(rel).toLowerCase();
  const rank = GRAPHIC_PRIORITY.indexOf(ext);
  return rank < 0 ? 99 : rank;
}

/* ------------------------------- index -------------------------------- */

export class CorpusIndex {
  constructor({ root, name, cacheDir, onProgress }) {
    this.root = root;
    this.name = name;
    this.cacheDir = cacheDir;
    this.cachePath = path.join(cacheDir, `${name.replace(/[^\w.-]/gu, '_')}.index.json`);
    this.onProgress = onProgress ?? (() => {});
    this.entries = [];
    this.byPath = new Map();
    this.byDmcKey = new Map();
    this.byPmKey = new Map();
    this.assetsByStem = new Map();
    this.assetCount = 0;
    this.duplicates = 0;
    this.builtAt = null;
  }

  /**
   * Load the cached index only when the corpus fingerprint still matches.
   * The fingerprint is a sha1 over the relative path, size, whole-second
   * mtime, and inode of every indexed file, so replacing the corpus (even
   * with identical filenames) forces a rebuild.
   */
  async fingerprint() {
    const files = [];
    for await (const full of walk(this.root)) {
      const rel = path.relative(this.root, full).split(path.sep).join('/');
      if (XML_RE.test(rel) || GRAPHIC_RE.test(rel)) files.push(rel);
    }
    files.sort();
    const rows = new Array(files.length);
    await mapLimit(files, FINGERPRINT_CONCURRENCY, async (rel, index) => {
      try {
        const stat = await fs.stat(path.join(this.root, rel));
        rows[index] = `${rel}\0${stat.size}\0${Math.trunc(stat.mtimeMs / 1000)}\0${stat.ino}\n`;
      } catch {
        rows[index] = `${rel}\0missing\n`;
      }
    });
    const hash = crypto
      .createHash('sha1')
      .update(`v${CACHE_VERSION}\n${rows.join('')}`)
      .digest('hex');
    return { hash, fileCount: files.length };
  }

  async ensure({ force = false } = {}) {
    const startedAt = Date.now();
    const { hash, fileCount } = await this.fingerprint();
    const fingerprintMs = Date.now() - startedAt;
    const cached = force ? null : await this.loadCache(hash);
    if (cached) {
      this.adopt(cached.entries, cached.assets);
      this.builtAt = cached.builtAt;
      return { cached: true, fingerprint: hash, fileCount, fingerprintMs };
    }
    const { entries, assets, unreadable } = await this.build();
    this.adopt(entries, assets);
    this.builtAt = new Date().toISOString();
    await this.saveCache({ entries, assets, fingerprint: hash });
    return { cached: false, fingerprint: hash, fileCount, fingerprintMs, unreadable };
  }

  adopt(entries, assets) {
    this.entries = entries;
    this.byPath.clear();
    this.byDmcKey.clear();
    this.byPmKey.clear();
    this.assetsByStem.clear();
    for (const entry of entries) {
      this.byPath.set(entry.path, entry);
      if (entry.kind === 'dm' && entry.dmcKey) appendMap(this.byDmcKey, entry.dmcKey, entry);
      else if (entry.kind === 'pm' && entry.pmKey) appendMap(this.byPmKey, entry.pmKey, entry);
    }
    this.assetCount = 0;
    for (const [stem, paths] of Object.entries(assets ?? {})) {
      const list = [...paths].sort((a, b) => assetPriority(a) - assetPriority(b) || a.localeCompare(b));
      this.assetsByStem.set(stem, list);
      this.assetCount += list.length;
    }
    this.duplicates = [...this.byDmcKey.values()].filter((list) => list.length > 1).length;
  }

  async loadCache(fingerprint) {
    try {
      const raw = JSON.parse(await fs.readFile(this.cachePath, 'utf8'));
      if (raw.version !== CACHE_VERSION || raw.corpus !== this.name) return null;
      if (!fingerprint || raw.fingerprint !== fingerprint) return null;
      return raw;
    } catch {
      return null;
    }
  }

  async saveCache({ entries, assets, fingerprint }) {
    try {
      await fs.mkdir(this.cacheDir, { recursive: true });
      const tmp = `${this.cachePath}.tmp`;
      await fs.writeFile(tmp, JSON.stringify({
        version: CACHE_VERSION,
        corpus: this.name,
        fingerprint,
        builtAt: new Date().toISOString(),
        entries,
        assets,
      }));
      await fs.rename(tmp, this.cachePath);
    } catch (err) {
      console.error('Could not write index cache:', err.message);
    }
  }

  async build() {
    const xmlFiles = [];
    const graphicFiles = [];
    for await (const full of walk(this.root)) {
      const rel = path.relative(this.root, full).split(path.sep).join('/');
      if (XML_RE.test(rel)) xmlFiles.push(rel);
      else if (GRAPHIC_RE.test(rel)) graphicFiles.push(rel);
    }
    xmlFiles.sort();
    const total = xmlFiles.length;
    let done = 0;
    let unreadable = 0;
    const entries = [];
    this.onProgress({ phase: 'indexing', done, total });
    await mapLimit(xmlFiles, 24, async (rel) => {
      try {
        const entry = await this.indexXml(rel);
        if (entry) entries.push(entry);
      } catch {
        // Unreadable file: leave it out of the browse index.
        unreadable += 1;
      }
      done += 1;
      if (done % 100 === 0 || done === total) this.onProgress({ phase: 'indexing', done, total });
    });
    entries.sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));

    const assets = {};
    for (const rel of graphicFiles) {
      const stem = path.parse(rel).name;
      if (!assets[stem]) assets[stem] = [];
      assets[stem].push(rel);
      const upper = stem.toUpperCase();
      if (upper !== stem) {
        if (!assets[upper]) assets[upper] = [];
        assets[upper].push(rel);
      }
    }
    this.onProgress({ phase: 'assets', done: graphicFiles.length, total: graphicFiles.length });
    return { entries, assets, unreadable };
  }

  async indexXml(rel) {
    const full = path.join(this.root, rel);
    const stat = await fs.stat(full);
    const text = await readHead(full, stat.size);
    if (!text) return null;
    const rootMatch = /<(dmodule|pm)\b/iu.exec(text);
    if (!rootMatch) return null;
    const kind = rootMatch[1].toLowerCase() === 'pm' ? 'pm' : 'dm';
    if (kind === 'dm') {
      const code = firstTag(text, 'dmCode');
      if (!code) return null;
      const fields = Object.fromEntries(DMC_FIELDS.map((k) => [k, code[k] ?? '']));
      const language = firstTag(text, 'language') ?? {};
      const issue = firstTag(text, 'issueInfo') ?? {};
      const date = firstTag(text, 'issueDate') ?? {};
      const techName = firstText(text, 'techName') ?? '';
      const infoName = firstText(text, 'infoName') ?? '';
      return {
        path: rel,
        kind: 'dm',
        dmc: formatDmc(fields),
        dmcKey: dmcKey(fields),
        chapter: fields.systemCode || null,
        title: [techName, infoName].filter(Boolean).join(' — ') || `DMC ${formatDmc(fields)}`,
        techName,
        infoName,
        language,
        issue,
        date,
        issueDate: isoDate(date),
        size: stat.size,
      };
    }
    const code = firstTag(text, 'pmCode');
    if (!code) return null;
    const fields = Object.fromEntries(PM_FIELDS.map((k) => [k, code[k] ?? '']));
    const language = firstTag(text, 'language') ?? {};
    const issue = firstTag(text, 'issueInfo') ?? {};
    const date = firstTag(text, 'issueDate') ?? {};
    const title = firstText(text, 'pmTitle') ?? '';
    return {
      path: rel,
      kind: 'pm',
      pmc: formatPmc(fields),
      pmKey: pmKey(fields),
      title: title || `PMC ${formatPmc(fields)}`,
      techName: title,
      infoName: '',
      language,
      issue,
      date,
      issueDate: isoDate(date),
      size: stat.size,
    };
  }

  /* ----------------------------- lookup ------------------------------ */

  entryByPath(rel) {
    return this.byPath.get(rel) ?? null;
  }

  choose(list, { language = {}, issue = {} } = {}) {
    if (!list?.length) return null;
    let candidates = list;
    const langValue = language.languageIsoCode;
    if (langValue) {
      const match = candidates.filter((e) => e.language?.languageIsoCode === langValue
        && (!language.countryIsoCode || e.language?.countryIsoCode === language.countryIsoCode));
      if (match.length) candidates = match;
    }
    const issueNumber = issue.issueNumber;
    if (issueNumber) {
      const match = candidates.filter((e) => e.issue?.issueNumber === issueNumber);
      if (match.length) candidates = match;
    }
    return candidates
      .slice()
      .sort((a, b) => compareVersion(a, b) || a.path.localeCompare(b.path))[0];
  }

  resolveDm(fields, options) {
    const list = this.byDmcKey.get(dmcKey(fields));
    if (!list?.length) return null;
    return { entry: this.choose(list, options), count: list.length };
  }

  resolvePm(fields, options) {
    const list = this.byPmKey.get(pmKey(fields));
    if (!list?.length) return null;
    return { entry: this.choose(list, options), count: list.length };
  }

  resolveAsset(identifier) {
    if (!identifier) return null;
    const list = this.assetsByStem.get(identifier) ?? this.assetsByStem.get(String(identifier).toUpperCase());
    if (!list?.length) return null;
    return { path: list[0] };
  }

  /* --------------------------- browse/search ------------------------- */

  stats() {
    const dms = this.entries.filter((e) => e.kind === 'dm');
    const pms = this.entries.filter((e) => e.kind === 'pm');
    const chapters = new Set(dms.map((e) => e.chapter).filter(Boolean));
    return {
      corpus: this.name,
      builtAt: this.builtAt,
      dataModules: dms.length,
      publications: pms.length,
      chapters: chapters.size,
      graphics: this.assetCount,
      duplicateIdentities: this.duplicates,
    };
  }

  publications() {
    return this.entries
      .filter((e) => e.kind === 'pm')
      .map((e) => ({
        path: e.path,
        pmc: e.pmc,
        title: e.title,
        issue: e.issue,
        issueDate: e.issueDate,
        language: e.language,
      }))
      .sort((a, b) => a.title.localeCompare(b.title));
  }

  chapters() {
    const map = new Map();
    for (const entry of this.entries) {
      if (entry.kind !== 'dm') continue;
      const code = entry.chapter || '??';
      if (!map.has(code)) map.set(code, { code, count: 0, sample: entry.techName || entry.title });
      map.get(code).count += 1;
    }
    return [...map.values()].sort((a, b) => a.code.localeCompare(b.code));
  }

  search({ q = '', chapter = '', limit = 100, offset = 0 } = {}) {
    const max = Math.max(1, Math.min(MAX_RESULTS, Number(limit) || 100));
    const start = Math.max(0, Number(offset) || 0);
    const tokens = String(q).toLowerCase().split(/\s+/u).filter(Boolean);
    const chapterFilter = String(chapter || '').trim();
    const matches = [];
    for (const entry of this.entries) {
      if (entry.kind !== 'dm') continue;
      if (chapterFilter && entry.chapter !== chapterFilter) continue;
      if (tokens.length) {
        const haystack = `${entry.title} ${entry.dmc} ${entry.path} ${entry.issueDate}`.toLowerCase();
        if (!tokens.every((token) => haystack.includes(token))) continue;
      }
      matches.push(entry);
    }
    matches.sort((a, b) => {
      if (tokens.length) {
        const q0 = String(q).toLowerCase();
        const aStarts = a.title.toLowerCase().startsWith(q0) ? 0 : 1;
        const bStarts = b.title.toLowerCase().startsWith(q0) ? 0 : 1;
        if (aStarts !== bStarts) return aStarts - bStarts;
      }
      return a.title.localeCompare(b.title) || a.path.localeCompare(b.path);
    });
    return {
      total: matches.length,
      offset: start,
      limit: max,
      results: matches.slice(start, start + max).map((e) => ({
        path: e.path,
        dmc: e.dmc,
        title: e.title,
        techName: e.techName,
        infoName: e.infoName,
        chapter: e.chapter,
        issue: e.issue,
        issueDate: e.issueDate,
      })),
    };
  }
}

function appendMap(map, key, value) {
  if (!map.has(key)) map.set(key, []);
  map.get(key).push(value);
}

export { within };
