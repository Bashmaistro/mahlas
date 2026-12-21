// A small Markdown renderer that builds DOM nodes. Text never becomes HTML: everything Claude
// writes is put on the page with textContent, so no markup in it can run (ARCHITECTURE §10.6).
"use strict";

function mdInline(parent, text) {
  const re = /(`[^`\n]+`|\*\*[^*\n]+\*\*|__[^_\n]+__|\*[^*\s][^*\n]*\*)/g;
  let at = 0;
  for (const m of text.matchAll(re)) {
    if (m.index > at) parent.append(text.slice(at, m.index));
    const s = m[0];
    let el;
    if (s.startsWith("`")) { el = document.createElement("code"); el.textContent = s.slice(1, -1); }
    else if (s.startsWith("**") || s.startsWith("__")) { el = document.createElement("strong"); el.textContent = s.slice(2, -2); }
    else { el = document.createElement("em"); el.textContent = s.slice(1, -1); }
    parent.append(el);
    at = m.index + s.length;
  }
  if (at < text.length) parent.append(text.slice(at));
}

function renderMarkdown(src) {
  const root = document.createElement("div");
  root.className = "msg-text";
  const lines = String(src).replace(/\r\n/g, "\n").split("\n");
  let i = 0;
  let para = [];
  const flush = () => {
    if (!para.length) return;
    const p = document.createElement("p");
    para.forEach((l, k) => { if (k) p.append(document.createElement("br")); mdInline(p, l); });
    root.append(p);
    para = [];
  };
  while (i < lines.length) {
    const line = lines[i];
    const fence = line.match(/^\s*(```|~~~)/);
    if (fence) {
      flush();
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      const body = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith(fence[1])) body.push(lines[i++]);
      i++;
      code.textContent = body.join("\n");
      pre.append(code);
      root.append(pre);
      continue;
    }
    const h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) {
      flush();
      const el = document.createElement(`h${Math.min(3, h[1].length)}`);
      mdInline(el, h[2]);
      root.append(el);
      i++;
      continue;
    }
    const li = line.match(/^\s*([-*+]|\d+[.)])\s+(.*)$/);
    if (li) {
      flush();
      const ordered = /\d/.test(li[1]);
      const list = document.createElement(ordered ? "ol" : "ul");
      while (i < lines.length) {
        const m = lines[i].match(/^\s*([-*+]|\d+[.)])\s+(.*)$/);
        if (!m || /\d/.test(m[1]) !== ordered) break;
        const item = document.createElement("li");
        mdInline(item, m[2]);
        list.append(item);
        i++;
      }
      root.append(list);
      continue;
    }
    if (!line.trim()) { flush(); i++; continue; }
    para.push(line);
    i++;
  }
  flush();
  return root;
}
