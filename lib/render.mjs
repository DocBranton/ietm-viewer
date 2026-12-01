// AFRL / 711 HPW / RHW
// November 2026
// Distribution C: U.S. Government Agencies and their Contractors

import { parseXml } from './xml.mjs';

export const DMC_FIELDS = [
  'modelIdentCode', 'systemDiffCode', 'systemCode', 'subSystemCode', 'subSubSystemCode',
  'assyCode', 'disassyCode', 'disassyCodeVariant', 'infoCode', 'infoCodeVariant', 'itemLocationCode',
];
export const PM_FIELDS = ['modelIdentCode', 'pmIssuer', 'pmNumber', 'pmVolume'];

export const esc = (value) => String(value ?? '').replace(/[&<>"']/gu, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[c]));

const classToken = (name) => String(name).replace(/[^\w-]/gu, '_');
export const collapse = (value) => value.replace(/[ \t\r\n]+/gu, ' ');
export const isNode = (value) => value && typeof value === 'object';

export function findChild(node, local) {
  return node?.children.find((c) => isNode(c) && c.local === local);
}
export function findDescendant(node, local) {
  if (!node) return null;
  for (const c of node.children) {
    if (!isNode(c)) continue;
    if (c.local === local) return c;
    const found = findDescendant(c, local);
    if (found) return found;
  }
  return null;
}
export function textOf(node) {
  if (node == null) return '';
  if (typeof node === 'string') return node;
  return node.children.map(textOf).join('');
}
export const cleanText = (node) => collapse(textOf(node)).trim();

export function tagAttrs(node) {
  return node?.attrs ?? {};
}
export function dmcFields(node) {
  const code = findChild(node, 'dmCode') ?? findDescendant(node, 'dmCode');
  if (!code) return null;
  return Object.fromEntries(DMC_FIELDS.map((k) => [k, code.attrLocal[k] ?? '']));
}
export function pmFields(node) {
  const code = findChild(node, 'pmCode') ?? findDescendant(node, 'pmCode');
  if (!code) return null;
  return Object.fromEntries(PM_FIELDS.map((k) => [k, code.attrLocal[k] ?? '']));
}
export function dmcKey(f) {
  return f ? DMC_FIELDS.map((k) => f[k] ?? '').join('|') : null;
}
export function pmKey(f) {
  return f ? PM_FIELDS.map((k) => f[k] ?? '').join('|') : null;
}
export function formatDmc(f) {
  if (!f) return '';
  return [
    f.modelIdentCode,
    f.systemDiffCode,
    `${f.systemCode}`,
    `${f.subSystemCode}${f.subSubSystemCode}`,
    f.assyCode,
    `${f.disassyCode}${f.disassyCodeVariant}`,
    `${f.infoCode}${f.infoCodeVariant}`,
    f.itemLocationCode,
  ].join('-');
}
export function formatPmc(f) {
  return f ? [f.modelIdentCode, f.pmIssuer, f.pmNumber, f.pmVolume].join('-') : '';
}
export function issueOf(node) {
  const issue = findChild(node, 'issueInfo') ?? findDescendant(node, 'issueInfo');
  return issue ? { ...tagAttrs(issue) } : {};
}
export function languageOf(node) {
  const lang = findChild(node, 'language') ?? findDescendant(node, 'language');
  return lang ? { ...tagAttrs(lang) } : {};
}

/* ------------------------------------------------------------------ */
/* Rendering                                                            */
/* ------------------------------------------------------------------ */

export const INLINE = new Set([
  'emphasis', 'bold', 'subscript', 'superscript', 'underlined', 'underline', 'acronym',
  'abbrev', 'symbol', 'techName', 'infoName', 'partNumber', 'shortName',
  'usableOnCode', 'usableOnCodeModel',
]);
export const SKIP = new Set([
  'referencedApplicGroup', 'colspec', 'spanspec', 'indexFlag', 'applicCrossRefTableRef', 'brexDmRef',
  'qualityAssurance', 'firstVerification', 'secondVerification', 'security', 'responsiblePartnerCompany',
  'originator', 'applic', 'assert', 'evaluate', 'expression', 'identAndStatusSection',
]);
export const BLOCK = new Set([
  'content', 'description', 'levelledPara', 'para', 'simplePara', 'notePara', 'warningAndCautionPara',
  'trim.para', 'proceduralStep', 'mainProcedure', 'preliminaryRqmts', 'closeRqmts', 'reqCondGroup',
  'reqTechInfoGroup', 'reqSupportEquipDescrGroup', 'reqPersEquipDescrGroup', 'reqSuppliesGroup',
  'spareDescrGroup', 'figure', 'table', 'tgroup', 'thead', 'tbody', 'row', 'randomList', 'sequentialList',
  'orderedList', 'simpleList', 'listItem', 'refs', 'warning', 'caution', 'note', 'attention', 'title',
  'caption', 'stepPara', 'step1Para', 'step2Para', 'step3Para', 'step4Para', 'step5Para', 'stepNote',
  'dataModule', 'content', 'partSegment', 'partLocationSegment', 'applicabilitySegment', 'itemIdentData',
  'locationRcmdSegment', 'catalogSeqNumber', 'figureGroup', 'tableGroup', 'dmodule',
]);

export function isBlock(node) {
  if (!isNode(node)) return false;
  if (BLOCK.has(node.local)) return true;
  // Unknown container: block if it has element children, inline if it is text-only.
  return node.children.some(isNode);
}

function renderText(value) {
  const text = collapse(value);
  return text.trim() ? esc(text) : (text ? ' ' : '');
}

function renderChildren(node, ctx, skip = null) {
  let step = 0;
  let out = '';
  for (const child of node?.children ?? []) {
    if (!isNode(child)) { out += renderText(child); continue; }
    if (skip?.includes(child.local)) continue;
    if (SKIP.has(child.local) && child.local !== 'applic') continue;
    const childCtx = child.local === 'proceduralStep' ? { ...ctx, stepNumber: ++step } : ctx;
    out += renderElement(child, childCtx);
  }
  return out;
}

export function elementTitle(node) {
  const title = findChild(node, 'title') ?? findChild(node, 'pmEntryTitle');
  return title ? cleanText(title) : '';
}

function renderListItems(node, ctx, ordered, cls = '') {
  const tag = ordered ? 'ol' : 'ul';
  const items = node.children.filter((c) => isNode(c) && c.local === 'listItem');
  const body = items.length
    ? items.map((item) => `<li>${renderChildren(item, ctx)}</li>`).join('')
    : renderChildren(node, ctx);
  return `<${tag}${cls ? ` class="${cls}"` : ''}>${body}</${tag}>`;
}

function renderTable(node, ctx) {
  const title = findChild(node, 'title');
  return `<div class="table-wrap">${title ? `<div class="table-title">${renderChildren(title, ctx)}</div>` : ''}<table>${renderChildren(node, ctx)}</table></div>`;
}

function renderFigure(node, ctx) {
  const title = findChild(node, 'title');
  const caption = findChild(node, 'caption');
  return `<figure>${title ? `<figcaption class="figure-title">${renderChildren(title, ctx)}</figcaption>` : ''}${renderChildren(node, ctx, ['title', 'caption'])}${caption ? `<figcaption>${renderChildren(caption, ctx)}</figcaption>` : ''}</figure>`;
}

export function graphicIcn(node) {
  return node.attrLocal.infoEntityIdent || node.attrLocal.infoEntityIdentRef || node.attrLocal.boardno || '';
}

function renderGraphic(node, ctx) {
  const icn = graphicIcn(node);
  const title = node.attrs['xlink:title'] || node.attrLocal.title || '';
  const asset = icn ? ctx.resolveAsset?.(icn) : null;
  const rel = asset?.path ?? null;
  const previewable = rel && /\.(png|jpe?g|gif|svg|webp)$/iu.test(rel);
  const caption = title ? `<div class="graphic-title">${esc(title)}</div>` : '';
  if (rel && /\.cgm$/iu.test(rel)) {
    const src = `/api/cgm?path=${encodeURIComponent(rel)}`;
    return `<div class="graphic"><a href="${src}" target="_blank" rel="noopener"><img loading="lazy" src="${src}" alt="${esc(title || icn)}"></a>${caption}<a class="download" href="/api/asset?path=${encodeURIComponent(rel)}&download=1">Download source CGM</a></div>`;
  }
  if (previewable) {
    return `<div class="graphic"><a href="/api/asset?path=${encodeURIComponent(rel)}" target="_blank" rel="noopener"><img loading="lazy" src="/api/asset?path=${encodeURIComponent(rel)}" alt="${esc(title || icn)}"></a>${caption}</div>`;
  }
  return `<div class="graphic"><div class="graphic-placeholder"><div class="graphic-icon">▧</div><div class="graphic-icn">${esc(icn || 'Graphic')}</div><div class="muted">${rel ? 'Graphic preview unavailable' : 'Graphic file not found in corpus'}</div>${rel ? `<a class="download" href="/api/asset?path=${encodeURIComponent(rel)}&download=1">Download source file</a>` : ''}</div>${caption}</div>`;
}

function renderCallout(node, ctx) {
  const label = node.local.charAt(0).toUpperCase() + node.local.slice(1);
  const body = renderChildren(node, ctx);
  return `<div class="callout callout-${classToken(node.local)}"><div class="callout-label">${label}</div><div class="callout-body">${body}</div></div>`;
}

export function refTitle(node, ctx) {
  const refIdent = findChild(node, 'dmRefIdent') ?? findChild(node, 'pmRefIdent');
  const addressItem = findChild(refIdent ?? node, 'dmRefAddressItems') ?? findChild(node, 'dmRefAddressItems') ?? findChild(node, 'pmRefAddressItems');
  const tech = addressItem ? cleanText(findChild(addressItem, 'dmTitle')) : '';
  return node.attrs['xlink:title'] || tech || '';
}

function renderDmRef(node, ctx) {
  const refIdent = findChild(node, 'dmRefIdent') ?? node;
  const fields = dmcFields(refIdent);
  if (!fields) return renderChildren(node, ctx);
  const language = languageOf(refIdent);
  const issue = issueOf(refIdent);
  const target = ctx.resolveDm?.(fields, { language: languageOf(refIdent), issue: issue });
  const title = refTitle(node, ctx) || target?.entry?.title || `DMC ${formatDmc(fields)}`;
  const dmc = formatDmc(fields);
  if (!target?.entry) {
    return `<span class="xref xref-missing" title="Target not found: ${esc(dmc)}">${esc(title)} <span class="xref-code">${esc(dmc)}</span></span>`;
  }
  const rel = target.entry.path;
  return `<a class="xref xref-dm" href="#/dm?path=${encodeURIComponent(rel)}" title="${esc(dmc)}">${esc(title)} <span class="xref-code">${esc(dmc)}</span>${target.count > 1 ? ` <span class="xref-count" title="${target.count} occurrences in corpus">×${target.count}</span>` : ''}</a>`;
}

function renderPmRef(node, ctx) {
  const refIdent = findChild(node, 'pmRefIdent') ?? node;
  const fields = pmFields(refIdent);
  const title = refTitle(node, ctx);
  if (!fields) return renderChildren(node, ctx);
  const target = ctx.resolvePm?.(fields, { language: languageOf(refIdent), issue: issueOf(refIdent) });
  const pmc = formatPmc(fields);
  const label = title || target?.entry?.title || `PMC ${pmc}`;
  if (!target?.entry) return `<span class="xref xref-missing">${esc(label)} <span class="xref-code">${esc(pmc)}</span></span>`;
  return `<a class="xref xref-pm" href="#/pm?path=${encodeURIComponent(target.entry.path)}" title="${esc(pmc)}">${esc(label)} <span class="xref-code">${esc(pmc)}</span></a>`;
}

function renderInternalRef(node, ctx) {
  const fragment = node.attrLocal.internalRefId || node.attrs['xlink:href']?.replace(/^#/u, '') || '';
  const body = renderChildren(node, ctx) || node.attrs['xlink:title'] || fragment;
  if (!fragment) return `<span class="xref">${body}</span>`;
  return `<a class="xref xref-internal" href="#/dm?path=${encodeURIComponent(ctx.sourcePath)}&anchor=${encodeURIComponent(fragment)}" data-anchor="${esc(fragment)}">${body}</a>`;
}

function renderRefs(node, ctx) {
  return `<div class="refs"><div class="refs-label">References</div>${renderChildren(node, ctx)}</div>`;
}

function renderElement(node, ctx) {
  const name = node.local || node.name;
  if (ctx.depth > 200) return '';
  const childCtx = { ...ctx, depth: ctx.depth + 1 };
  switch (name) {
    case 'content':
    case 'description':
    case 'tgroup':
      return renderChildren(node, childCtx);
    case 'levelledPara': {
      const title = findChild(node, 'title');
      const heading = title && cleanText(title)
        ? `<div class="lv-title">${renderChildren(title, childCtx)}</div>` : '';
      return `<section class="lv"${node.id ? ` id="${esc(node.id)}"` : ''}>${heading}${renderChildren(node, childCtx, ['title'])}</section>`;
    }
    case 'proceduralStep': {
      const title = findChild(node, 'title');
      const heading = title && cleanText(title)
        ? `<div class="step-title">${renderChildren(title, childCtx)}</div>` : '';
      const marker = ctx.stepNumber ? `${ctx.stepNumber}` : '';
      return `<div class="step"${node.id ? ` id="${esc(node.id)}"` : ''}><div class="step-marker">${marker}</div><div class="step-body">${heading}${renderChildren(node, childCtx, ['title'])}</div></div>`;
    }
    case 'mainProcedure':
    case 'preliminaryRqmts':
    case 'closeRqmts':
    case 'reqCondGroup':
    case 'reqTechInfoGroup':
      return `<div class="procedure-section procedure-${classToken(name)}">${renderChildren(node, childCtx)}</div>`;
    case 'title':
      return `<div class="elem-title">${renderChildren(node, childCtx)}</div>`;
    case 'para':
    case 'simplePara':
    case 'notePara':
    case 'warningAndCautionPara':
    case 'trim.para':
    case 'stepPara':
    case 'step1Para':
    case 'step2Para':
    case 'step3Para':
    case 'step4Para':
    case 'step5Para':
    case 'stepNote':
      return `<p${node.id ? ` id="${esc(node.id)}"` : ''}>${renderChildren(node, childCtx)}</p>`;
    case 'randomList':
      return renderListItems(node, childCtx, false, 'list-random');
    case 'sequentialList':
    case 'orderedList':
      return renderListItems(node, childCtx, true, 'list-ordered');
    case 'simpleList':
      return renderListItems(node, childCtx, false, 'list-simple');
    case 'listItem':
      return `<li>${renderChildren(node, childCtx)}</li>`;
    case 'table':
      return renderTable(node, childCtx);
    case 'thead':
      return `<thead>${renderChildren(node, { ...childCtx, inHead: true })}</thead>`;
    case 'tbody':
    case 'tfoot':
      return `<${name}>${renderChildren(node, { ...childCtx, inHead: false })}</${name}>`;
    case 'row':
      return `<tr>${renderChildren(node, childCtx)}</tr>`;
    case 'entry': {
      const tag = ctx.inHead ? 'th' : 'td';
      const head = node.attrLocal.name ? ` data-col="${esc(node.attrLocal.name)}"` : '';
      return `<${tag}${head}>${renderChildren(node, childCtx)}</${tag}>`;
    }
    case 'colspec':
    case 'spanspec':
      return '';
    case 'figure':
      return renderFigure(node, childCtx);
    case 'graphic':
      return renderGraphic(node, childCtx);
    case 'caption':
      return `<figcaption>${renderChildren(node, childCtx)}</figcaption>`;
    case 'warning':
    case 'caution':
    case 'note':
    case 'attention':
      return renderCallout(node, childCtx);
    case 'refs':
      return renderRefs(node, childCtx);
    case 'dmRef':
      return renderDmRef(node, childCtx);
    case 'pmRef':
      return renderPmRef(node, childCtx);
    case 'internalRef':
      return renderInternalRef(node, childCtx);
    case 'externalPubRef': {
      const label = node.attrs['xlink:title'] || cleanText(node) || 'External publication';
      return `<span class="xref xref-external">${esc(label)}</span>`;
    }
    case 'catalogSeqNumber': {
      const item = node.attrLocal.item;
      const figure = node.attrLocal.figureNumber;
      const head = [figure ? `Fig ${esc(figure)}` : '', item ? `Item ${esc(item)}` : ''].filter(Boolean).join(' · ');
      return `<div class="part-entry"${node.id ? ` id="${esc(node.id)}"` : ''}>${head ? `<div class="part-entry-head">${head}</div>` : ''}${renderChildren(node, childCtx)}</div>`;
    }
    case 'itemSeqNumber': {
      const item = node.attrLocal.itemSeqNumberValue;
      return `<div class="part-variant">${item ? `<span class="part-item">${esc(item)}</span>` : ''}<div class="part-variant-body">${renderChildren(node, childCtx)}</div></div>`;
    }
    case 'partRef': {
      const pn = node.attrLocal.partNumberValue;
      const manufacturer = node.attrLocal.manufacturerCodeValue;
      if (!pn && !manufacturer) return '';
      return `<span class="part-number">${pn ? `<b>${esc(pn)}</b>` : ''}${manufacturer ? ` <span class="part-mfr">mfr ${esc(manufacturer)}</span>` : ''}</span>`;
    }
    case 'catalogSeqNumberRef': {
      const figure = node.attrLocal.figureNumber;
      const item = node.attrLocal.item;
      return `<span class="part-ref">→ Fig ${esc(figure ?? '?')} · Item ${esc(item ?? '?')}</span>`;
    }
    case 'notIllustrated':
      return '<span class="chip warn">Not illustrated</span>';
    case 'quantityPerNextHigherAssy': {
      const text = cleanText(node);
      return text ? `<span class="part-qty">Qty <b>${esc(text)}</b></span>` : '';
    }
    case 'descrForPart':
      return `<span class="part-desc">${renderChildren(node, childCtx)}</span>`;
    case 'usableOnCodeAssy':
      return `<span class="part-applic">${renderChildren(node, childCtx)}</span>`;
    case 'itemIdentData':
    case 'partSegment':
    case 'partLocationSegment':
    case 'locationRcmdSegment':
    case 'applicabilitySegment':
      return `<div class="part-segment">${renderChildren(node, childCtx)}</div>`;
    case 'locationRcmd':
      return `<span class="part-location">${renderChildren(node, childCtx)}</span>`;
    case 'sourceMaintRecoverability':
    case 'service':
      return `<span class="part-code">${renderChildren(node, childCtx)}</span>`;
    case 'referTo':
      return `<span class="part-refer">${renderChildren(node, childCtx)}</span>`;
    case 'emphasis': return `<em>${renderChildren(node, childCtx)}</em>`;
    case 'bold': return `<strong>${renderChildren(node, childCtx)}</strong>`;
    case 'underlined':
    case 'underline': return `<u>${renderChildren(node, childCtx)}</u>`;
    case 'subscript': return `<sub>${renderChildren(node, childCtx)}</sub>`;
    case 'superscript': return `<sup>${renderChildren(node, childCtx)}</sup>`;
    case 'acronym':
    case 'abbrev': return `<abbr>${renderChildren(node, childCtx)}</abbr>`;
    case 'symbol': return `<span class="symbol">${renderChildren(node, childCtx)}</span>`;
    case 'applic': {
      const display = findChild(node, 'displayText');
      const text = display ? cleanText(display) : '';
      return text ? `<span class="applic" title="Applicability">${esc(text)}</span>` : '';
    }
    default: {
      if (INLINE.has(name)) return `<span class="el el-${classToken(name)}">${renderChildren(node, childCtx)}</span>`;
      if (isBlock(node)) {
        return `<div class="el el-${classToken(name)}"${node.id ? ` id="${esc(node.id)}"` : ''}>${renderChildren(node, childCtx)}</div>`;
      }
      return `<span class="el el-${classToken(name)}"${node.id ? ` id="${esc(node.id)}"` : ''}>${renderChildren(node, childCtx)}</span>`;
    }
  }
}

/* ------------------------------------------------------------------ */
/* Metadata helpers                                                     */
/* ------------------------------------------------------------------ */

function metaFromRecord(record) {
  return {
    path: record?.path ?? null,
    kind: record?.kind ?? null,
    dmc: record?.dmc ?? null,
    pmc: record?.pmc ?? null,
    title: record?.title ?? 'Untitled',
    techName: record?.techName ?? '',
    infoName: record?.infoName ?? '',
    chapter: record?.chapter ?? null,
    issue: record?.issue ?? {},
    language: record?.language ?? {},
    date: record?.date ?? {},
  };
}

function getStatusMeta(root) {
  const ias = findChild(root, 'identAndStatusSection');
  const status = findChild(ias, 'dmStatus') ?? findChild(ias, 'pmStatus');
  const security = findDescendant(status, 'security');
  const partner = findDescendant(status, 'responsiblePartnerCompany');
  const originator = findDescendant(status, 'originator');
  const statusApplic = findChild(status, 'applic');
  const display = statusApplic ? findDescendant(statusApplic, 'displayText') : null;
  return {
    issueType: status?.attrLocal.issueType ?? null,
    security: security?.attrLocal.securityClassification ?? null,
    caveat: security?.attrLocal.caveat ?? null,
    partner: partner ? cleanText(findDescendant(partner, 'enterpriseName')) : '',
    originator: originator ? cleanText(findDescendant(originator, 'enterpriseName')) : '',
    applicability: display ? cleanText(display) : '',
  };
}

function buildToc(content) {
  const out = [];
  const walk = (node, depth) => {
    for (const child of node?.children ?? []) {
      if (!isNode(child)) continue;
      let nextDepth = depth;
      if (['levelledPara', 'proceduralStep', 'figure', 'table'].includes(child.local)) {
        const title = elementTitle(child) || (child.local === 'figure' ? cleanText(findDescendant(child, 'caption')) : '');
        if (title) {
          out.push({ depth, text: title, id: child.id });
          nextDepth = depth + 1;
        }
      }
      if (!SKIP.has(child.local)) walk(child, nextDepth);
    }
  };
  walk(content, 0);
  return out;
}

export function renderDm(bytes, ctx) {
  const { root, error } = parseXml(bytes);
  if (!root) throw new Error(error || 'No XML document element');
  const ias = findChild(root, 'identAndStatusSection');
  const address = findChild(ias, 'dmAddress');
  const addressItems = findChild(address, 'dmAddressItems');
  const ident = findChild(address, 'dmIdent');
  const fields = dmcFields(ident);
  const langNode = findChild(ident, 'language');
  const issueNode = findChild(ident, 'issueInfo');
  const dateNode = findChild(addressItems, 'issueDate');
  const titleNode = findChild(addressItems, 'dmTitle');
  const content = findChild(root, 'content');
  const techName = titleNode ? cleanText(findChild(titleNode, 'techName')) : '';
  const infoName = titleNode ? cleanText(findChild(titleNode, 'infoName')) : '';
  const title = [techName, infoName].filter(Boolean).join(' — ') || 'Untitled data module';
  const meta = {
    ...metaFromRecord(ctx.record),
    kind: 'dm',
    dmc: formatDmc(fields) || ctx.record?.dmc || '',
    title,
    techName,
    infoName,
    issue: issueNode ? { ...tagAttrs(issueNode) } : {},
    language: langNode ? { ...tagAttrs(langNode) } : {},
    date: dateNode ? { ...tagAttrs(dateNode) } : {},
    ...getStatusMeta(root),
  };
  const renderCtx = { ...ctx, depth: 0, sourcePath: ctx.record?.path };
  const html = content
    ? renderChildren(content, renderCtx)
    : '<p class="empty">This data module has no content section to display.</p>';
  return { meta, html, toc: content ? buildToc(content) : [], parseError: error };
}

function renderPmContent(entry, ctx) {
  const titleNode = findChild(entry, 'pmEntryTitle');
  const title = titleNode ? cleanText(titleNode) : '';
  const parts = [];
  const subs = [];
  for (const child of entry.children) {
    if (!isNode(child)) continue;
    if (child.local === 'pmEntryTitle') continue;
    if (child.local === 'pmEntry') subs.push(renderPmContent(child, ctx));
    else if (['dmRef', 'pmRef', 'externalPubRef'].includes(child.local)) {
      parts.push(`<div class="pm-ref">${renderElement(child, { ...ctx, depth: 1 })}</div>`);
    }
  }
  return `<li class="pm-entry">${title ? `<div class="pm-entry-title">${esc(title)}</div>` : ''}${parts.length ? `<div class="pm-refs">${parts.join('')}</div>` : ''}${subs.length ? `<ul class="pmtoc">${subs.join('')}</ul>` : ''}</li>`;
}

export function renderPm(bytes, ctx) {
  const { root, error } = parseXml(bytes);
  if (!root) throw new Error(error || 'No XML document element');
  const ias = findChild(root, 'identAndStatusSection');
  const address = findChild(ias, 'pmAddress');
  const addressItems = findChild(address, 'pmAddressItems');
  const ident = findChild(address, 'pmIdent');
  const fields = pmFields(ident);
  const langNode = findChild(ident, 'language');
  const issueNode = findChild(ident, 'issueInfo');
  const dateNode = findChild(addressItems, 'issueDate');
  const titleNode = findChild(addressItems, 'pmTitle');
  const title = titleNode ? cleanText(titleNode) : (ctx.record?.title ?? 'Untitled publication');
  const meta = {
    ...metaFromRecord(ctx.record),
    kind: 'pm',
    pmc: formatPmc(fields) || ctx.record?.pmc || '',
    title,
    techName: title,
    infoName: '',
    issue: issueNode ? { ...tagAttrs(issueNode) } : {},
    language: langNode ? { ...tagAttrs(langNode) } : {},
    date: dateNode ? { ...tagAttrs(dateNode) } : {},
    ...getStatusMeta(root),
  };
  const content = findChild(root, 'content');
  const entries = content ? content.children.filter((c) => isNode(c) && c.local === 'pmEntry') : [];
  const renderCtx = { ...ctx, depth: 0, sourcePath: ctx.record?.path };
  const html = entries.length
    ? `<ul class="pmtoc">${entries.map((entry) => renderPmContent(entry, renderCtx)).join('')}</ul>`
    : '<p class="empty">This publication module has no entries.</p>';
  return { meta, html, toc: [], parseError: error };
}
