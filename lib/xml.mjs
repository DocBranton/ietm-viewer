// AFRL / 711 HPW / RHW
// November 2026
// Distribution C: U.S. Government Agencies and their Contractors

import sax from 'sax';

/** Decode XML bytes without altering the archived original. */
export function decodeXml(bytes) {
  if (typeof bytes === 'string') return bytes.replace(/^\ufeff/u, '');
  let encoding = 'utf-8';
  if (bytes.length >= 4) {
    if (bytes[0] === 0xff && bytes[1] === 0xfe) encoding = 'utf-16le';
    else if (bytes[0] === 0xfe && bytes[1] === 0xff) encoding = 'utf-16be';
    else if (bytes[0] === 0x3c && bytes[1] === 0 && bytes[2] === 0x3f && bytes[3] === 0) encoding = 'utf-16le';
    else if (bytes[0] === 0 && bytes[1] === 0x3c && bytes[2] === 0 && bytes[3] === 0x3f) encoding = 'utf-16be';
    else {
      const decl = bytes.subarray(0, 512).toString('latin1').match(/<\?xml\b[^>]*encoding\s*=\s*["']([^"']+)["']/iu);
      if (decl) encoding = decl[1];
    }
  }
  let text;
  try {
    text = new TextDecoder(encoding, { fatal: false }).decode(bytes);
  } catch {
    text = new TextDecoder('utf-8').decode(bytes);
  }
  return text.replace(/^\ufeff/u, '');
}

/**
 * Ordered, lossy-enough element/text tree for display.
 * Returns { root, error } where root.children preserve document order.
 */
export function parseXml(input, { maxDepth = 512, maxNodes = 2_000_000 } = {}) {
  const text = typeof input === 'string' ? input : decodeXml(input);
  const parser = sax.parser(true, {
    xmlns: true,
    trim: false,
    normalize: false,
    strictEntities: true,
  });
  const document = { local: '#document', name: '#document', attrs: {}, attrLocal: {}, children: [] };
  const stack = [document];
  let error = null;
  let nodeCount = 0;

  parser.onerror = (err) => {
    if (!error) error = err.message || String(err);
    // Keep going so partially valid documents still render.
  };

  parser.onopentag = (tag) => {
    if (stack.length > maxDepth || ++nodeCount > maxNodes) {
      if (!error) error = 'XML depth/node limit exceeded';
      return;
    }
    const node = {
      name: tag.name,
      local: tag.local,
      uri: tag.uri,
      attrs: Object.create(null),
      attrLocal: Object.create(null),
      children: [],
    };
    for (const a of Object.values(tag.attributes)) {
      node.attrs[a.name] = a.value;
      if (!Object.hasOwn(node.attrLocal, a.local)) node.attrLocal[a.local] = a.value;
    }
    node.id = node.attrLocal.id || node.attrs['xml:id'] || null;
    stack.at(-1).children.push(node);
    stack.push(node);
  };

  parser.onclosetag = () => {
    if (stack.length > 1) stack.pop();
  };

  const appendText = (value) => {
    const parent = stack.at(-1);
    if (!parent) return;
    const last = parent.children.at(-1);
    if (typeof last === 'string') parent.children[parent.children.length - 1] = last + value;
    else parent.children.push(value);
  };
  parser.ontext = appendText;
  parser.oncdata = appendText;
  parser.oncomment = () => {};
  parser.onprocessinginstruction = () => {};
  parser.ondoctype = () => {};
  parser.onsgmldeclaration = () => {
    if (!error) error = 'SGML declaration unsupported';
  };

  try {
    parser.write(text).close();
  } catch (err) {
    if (!error) error = err.message || String(err);
  }

  const root = document.children.find((c) => typeof c !== 'string') ?? null;
  return { root, error };
}
