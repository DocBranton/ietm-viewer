#!/usr/bin/env node
// AFRL / 711 HPW / RHW
// November 2026
// Distribution C: U.S. Government Agencies and their Contractors

import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { execFile } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { CorpusIndex, within } from './lib/corpus.mjs';
import { renderDm, renderPm } from './lib/render.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const CORPUSES_DIR = path.resolve(process.env.CORPUSES_DIR || path.join(__dirname, 'corpuses'));
const CORPUS_DIR = process.env.CORPUS_DIR ? path.resolve(process.env.CORPUS_DIR) : null;
const CACHE_DIR = path.resolve(process.env.CACHE_DIR || path.join(__dirname, '.cache'));
const UI_DIR = path.join(__dirname, 'ui');
const CGM_CACHE_DIR = path.join(CACHE_DIR, 'cgm');
const CGM_CACHE_VERSION = 1;
const PYTHON = process.env.PYTHON || 'python3';
// Databricks Apps exposes the listening port via DATABRICKS_APP_PORT (also
// substituted into the app.yaml command as $PORT). Honored in that order.
const PORT = Number(process.env.PORT) || Number(process.env.DATABRICKS_APP_PORT) || 8000;
const DEFAULT_CORPUS = process.env.CORPUS_NAME
  || process.env.CORPUS
  || (CORPUS_DIR ? path.basename(CORPUS_DIR) : 'From_KC46');
const FORCE_REINDEX = /^(1|true|yes)$/iu.test(process.env.FORCE_REINDEX || '');

const ALLOWED_ASSET_EXT = new Set(['.cgm', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.tif', '.tiff', '.webp']);
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.tif': 'image/tiff',
  '.tiff': 'image/tiff',
};

const state = {
  corpus: DEFAULT_CORPUS,
  status: 'starting',
  progress: { phase: '', done: 0, total: 0 },
  error: null,
};

let index = null;

function sendJson(res, status, body) {
  const data = JSON.stringify(body);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    'Content-Length': Buffer.byteLength(data),
  });
  res.end(data);
}

function sendText(res, status, text, type = 'text/plain; charset=utf-8') {
  res.writeHead(status, {
    'Content-Type': type,
    'Cache-Control': 'no-store',
    'Content-Length': Buffer.byteLength(text),
  });
  res.end(text);
}

async function sendFile(res, filePath) {
  const data = await fs.readFile(filePath);
  res.writeHead(200, {
    'Content-Type': MIME[path.extname(filePath).toLowerCase()] ?? 'application/octet-stream',
    'Cache-Control': 'no-cache',
    'Content-Length': data.length,
  });
  res.end(data);
}

/* ------------------------------------------------------------------ */
/* CGM → SVG/PNG conversion (delegates to the cgmkit Python package)    */
/* ------------------------------------------------------------------ */

const cgmInFlight = new Map();

function runPython(args) {
  return new Promise((resolve, reject) => {
    execFile(
      PYTHON,
      args,
      { cwd: __dirname, timeout: 90_000, maxBuffer: 16 << 20 },
      (err, _stdout, stderr) => {
        if (err) {
          const detail = (stderr || err.message || '').trim().split('\n').slice(-1)[0] || 'conversion failed';
          reject(new Error(detail.slice(0, 300)));
          return;
        }
        resolve();
      },
    );
  });
}

/**
 * Convert a corpus-relative .cgm to SVG or PNG, caching by file identity.
 * Throws when the converter cannot produce an output file (no pictures,
 * unreadable input, missing Python, timeout).
 */
async function renderCgm(relPath, { format, picture, width }) {
  const abs = path.resolve(index.root, relPath);
  if (!within(index.root, abs)) throw new Error('path escapes the corpus');
  const stat = await fs.stat(abs);
  const key = crypto
    .createHash('sha1')
    .update([CGM_CACHE_VERSION, relPath, stat.mtimeMs, stat.size, format, picture, width ?? ''].join('\n'))
    .digest('hex');
  const ext = format === 'png' ? '.png' : '.svg';
  const cachePath = path.join(CGM_CACHE_DIR, key + ext);

  try {
    return { data: await fs.readFile(cachePath), mime: format === 'png' ? 'image/png' : 'image/svg+xml' };
  } catch {
    /* not cached yet */
  }

  const pending = cgmInFlight.get(key);
  if (pending) return pending;

  const job = (async () => {
    await fs.mkdir(CGM_CACHE_DIR, { recursive: true });
    const args = ['-m', 'cgmkit', abs, '--picture', String(picture), `--${format}`, cachePath];
    if (width) args.push('--width', String(width));
    await runPython(args);
    return { data: await fs.readFile(cachePath), mime: format === 'png' ? 'image/png' : 'image/svg+xml' };
  })();
  cgmInFlight.set(key, job);
  try {
    return await job;
  } finally {
    cgmInFlight.delete(key);
  }
}

function xmlEscape(value) {
  return String(value).replace(/[&<>"']/gu, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

function cgmFallbackSvg(relPath, message) {
  const label = xmlEscape(path.basename(relPath));
  const detail = xmlEscape(String(message || 'conversion failed').slice(0, 200));
  return '<?xml version="1.0" encoding="UTF-8"?>\n'
    + '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="170" viewBox="0 0 480 170">'
    + '<rect width="480" height="170" fill="#f7f7f7" stroke="#d8d8d8"/>'
    + '<text x="240" y="66" text-anchor="middle" font-family="sans-serif" font-size="15" fill="#555">CGM preview unavailable</text>'
    + `<text x="240" y="92" text-anchor="middle" font-family="monospace" font-size="12" fill="#888">${label}</text>`
    + `<text x="240" y="118" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#b23">${detail}</text>`
    + '</svg>\n';
}

function sendSvg(res, status, text) {
  res.writeHead(status, {
    'Content-Type': 'image/svg+xml; charset=utf-8',
    'Cache-Control': 'no-store',
    'Content-Length': Buffer.byteLength(text),
  });
  res.end(text);
}

async function listCorpuses() {
  if (CORPUS_DIR) return [state.corpus];
  try {
    const entries = await fs.readdir(CORPUSES_DIR, { withFileTypes: true });
    return entries.filter((e) => e.isDirectory()).map((e) => e.name).sort();
  } catch {
    return [];
  }
}

function corpusPath(name = state.corpus) {
  return CORPUS_DIR || path.join(CORPUSES_DIR, name);
}

function renderContext(record) {
  return {
    record,
    sourceLanguage: record?.language ?? {},
    resolveDm: (fields, options) => index.resolveDm(fields, options),
    resolvePm: (fields, options) => index.resolvePm(fields, options),
    resolveAsset: (identifier) => index.resolveAsset(identifier),
  };
}

async function handleApi(req, res, url) {
  const route = url.pathname;

  if (route === '/api/corpuses') {
    return sendJson(res, 200, { corpuses: await listCorpuses(), current: state.corpus });
  }

  if (route === '/api/status') {
    return sendJson(res, 200, {
      corpus: state.corpus,
      status: state.status,
      progress: state.progress,
      error: state.error,
      stats: index?.stats() ?? null,
    });
  }

  if (state.status !== 'ready' || !index) {
    return sendJson(res, 503, {
      error: state.status === 'error' ? state.error : 'Corpus index is still being built',
      status: state.status,
      progress: state.progress,
    });
  }

  if (route === '/api/stats') return sendJson(res, 200, index.stats());
  if (route === '/api/publications') return sendJson(res, 200, { publications: index.publications() });
  if (route === '/api/chapters') return sendJson(res, 200, { chapters: index.chapters() });

  if (route === '/api/search') {
    const result = index.search({
      q: url.searchParams.get('q') ?? '',
      chapter: url.searchParams.get('chapter') ?? '',
      limit: url.searchParams.get('limit') ?? 100,
      offset: url.searchParams.get('offset') ?? 0,
    });
    return sendJson(res, 200, result);
  }

  if (route === '/api/dm') {
    const rel = url.searchParams.get('path') ?? '';
    const record = index.entryByPath(rel);
    if (!record || record.kind !== 'dm') return sendJson(res, 404, { error: 'Data module not found' });
    let bytes;
    try {
      bytes = await fs.readFile(path.join(index.root, record.path));
    } catch {
      return sendJson(res, 404, { error: 'Source file is no longer readable' });
    }
    const result = renderDm(bytes, renderContext(record));
    return sendJson(res, 200, { ...result, path: record.path });
  }

  if (route === '/api/pm') {
    const rel = url.searchParams.get('path') ?? '';
    const record = index.entryByPath(rel);
    if (!record || record.kind !== 'pm') return sendJson(res, 404, { error: 'Publication module not found' });
    let bytes;
    try {
      bytes = await fs.readFile(path.join(index.root, record.path));
    } catch {
      return sendJson(res, 404, { error: 'Source file is no longer readable' });
    }
    const result = renderPm(bytes, renderContext(record));
    return sendJson(res, 200, { ...result, path: record.path });
  }

  if (route === '/api/cgm') {
    const rel = url.searchParams.get('path') ?? '';
    if (path.extname(rel).toLowerCase() !== '.cgm') {
      return sendJson(res, 400, { error: 'Not a CGM asset' });
    }
    const abs = path.resolve(index.root, rel);
    if (!within(index.root, abs)) return sendJson(res, 403, { error: 'Path escapes the corpus' });

    const format = (url.searchParams.get('format') ?? 'svg').toLowerCase() === 'png' ? 'png' : 'svg';
    const picture = Math.max(0, Math.trunc(Number(url.searchParams.get('picture')) || 0));
    const rawWidth = Number(url.searchParams.get('width'));
    const width = Number.isFinite(rawWidth) && rawWidth > 0
      ? Math.min(Math.max(Math.trunc(rawWidth), 40), 8000)
      : undefined;

    let out;
    try {
      out = await renderCgm(rel, { format, picture, width });
    } catch (err) {
      console.error(`CGM conversion failed for ${rel}: ${err.message}`);
      return sendSvg(res, 200, cgmFallbackSvg(rel, err.message));
    }
    res.writeHead(200, {
      'Content-Type': out.mime,
      'Cache-Control': 'max-age=3600',
      'Content-Length': out.data.length,
    });
    return res.end(out.data);
  }

  if (route === '/api/asset') {
    const rel = url.searchParams.get('path') ?? '';
    const ext = path.extname(rel).toLowerCase();
    if (!ALLOWED_ASSET_EXT.has(ext)) return sendJson(res, 403, { error: 'Asset type not allowed' });
    const abs = path.resolve(index.root, rel);
    if (!within(index.root, abs)) return sendJson(res, 403, { error: 'Path escapes the corpus' });
    let data;
    try {
      data = await fs.readFile(abs);
    } catch {
      return sendJson(res, 404, { error: 'Asset not found' });
    }
    const headers = {
      'Content-Type': MIME[ext] ?? 'application/octet-stream',
      'Cache-Control': 'max-age=3600',
      'Content-Length': data.length,
    };
    if (url.searchParams.get('download') || !MIME[ext]) {
      headers['Content-Disposition'] = `attachment; filename="${path.basename(abs).replace(/"/gu, '')}"`;
    }
    res.writeHead(200, headers);
    return res.end(data);
  }

  return sendJson(res, 404, { error: 'Unknown API route' });
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, `http://${req.headers.host ?? 'localhost'}`);
  try {
    if (url.pathname === '/healthz') {
      const ok = state.status === 'ready';
      return sendJson(res, ok ? 200 : 503, {
        status: state.status,
        corpus: state.corpus,
        progress: state.progress,
        error: state.error,
        stats: index?.stats() ?? null,
      });
    }
    if (url.pathname.startsWith('/api/')) return await handleApi(req, res, url);

    if (req.method !== 'GET' && req.method !== 'HEAD') {
      return sendText(res, 405, 'Method not allowed');
    }
    if (url.pathname === '/' || url.pathname === '/index.html') {
      return sendFile(res, path.join(UI_DIR, 'index.html'));
    }
    if (url.pathname === '/app.js') return sendFile(res, path.join(UI_DIR, 'app.js'));
    if (url.pathname === '/styles.css') return sendFile(res, path.join(UI_DIR, 'styles.css'));
    if (url.pathname === '/favicon.ico') {
      res.writeHead(204);
      return res.end();
    }
    return sendText(res, 404, 'Not found');
  } catch (err) {
    console.error(err);
    return sendJson(res, 500, { error: err.message || 'Internal server error' });
  }
});

async function boot() {
  const root = corpusPath();
  console.log(`Corpus root: ${root}`);
  console.log(`Cache directory: ${CACHE_DIR}`);
  try {
    const stat = await fs.stat(root);
    if (!stat.isDirectory()) throw new Error('Not a directory');
  } catch {
    state.status = 'error';
    state.error = CORPUS_DIR
      ? `Corpus directory not found: ${root} — mount the S1000D dump at ${CORPUS_DIR} and restart the container`
      : `Corpus directory not found: ${root}`;
    console.error(state.error);
    return;
  }
  try {
    await fs.mkdir(CACHE_DIR, { recursive: true });
    const probe = path.join(CACHE_DIR, `.write-test-${process.pid}`);
    await fs.writeFile(probe, '');
    await fs.rm(probe, { force: true });
  } catch {
    console.warn(`Cache directory is not writable: ${CACHE_DIR} — the index will be rebuilt on every start.`);
  }
  state.status = 'indexing';
  const idx = new CorpusIndex({
    root,
    name: state.corpus,
    cacheDir: CACHE_DIR,
    onProgress: (progress) => { state.progress = progress; },
  });
  try {
    const result = await idx.ensure({ force: FORCE_REINDEX });
    index = idx;
    state.status = 'ready';
    state.progress = { phase: 'ready', done: 1, total: 1 };
    console.log(`Index ${result.cached ? 'loaded from cache' : 'built'} for ${state.corpus}: `
      + `${idx.stats().dataModules} data modules, ${idx.stats().publications} publications, ${idx.assetCount} graphics.`);
    console.log(`Fingerprint ${result.fingerprint.slice(0, 12)} over ${result.fileCount} files in ${result.fingerprintMs} ms.`);
    if (result.unreadable) console.warn(`${result.unreadable} unreadable XML file(s) skipped.`);
    if (FORCE_REINDEX) console.log('FORCE_REINDEX set: cache bypassed.');
  } catch (err) {
    state.status = 'error';
    state.error = err.message || String(err);
    console.error('Indexing failed:', err);
  }
}

console.log('AFRL / 711 HPW / RHW');
console.log('November 2026');
console.log('Distribution C: U.S. Government Agencies and their Contractors');
console.log('');

server.listen(PORT, () => {
  console.log(`S1000D viewer listening on http://localhost:${PORT}`);
  console.log(`Corpus: ${state.corpus}`);
  boot();
});
