// markdown.js — a small, dependency-free Markdown -> HTML renderer.
//
// Deliberately self-contained (no CDN / npm) to keep the app fully local. It is
// XSS-safe: all model text is HTML-escaped before any markup is added, and links
// are restricted to http(s). Handles the common cases a chat answer uses:
// headings, bold/italic, inline code, fenced code blocks, ordered/unordered
// lists, blockquotes, horizontal rules, links, and paragraphs.

(function () {
  function esc(s) {
    return s
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function inline(s) {
    let t = esc(s);
    t = t.replace(/`([^`]+)`/g, (_, c) => `<code>${c}</code>`);
    t = t.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    t = t.replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>");
    t = t.replace(/(^|[^_])_([^_]+)_/g, "$1<em>$2</em>");
    t = t.replace(
      /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
    );
    return t;
  }

  const BLOCK_START = /^(#{1,6}\s|```|\s*[-*+]\s|\s*\d+\.\s|\s*>\s)/;

  function firstNonSpace(s) {
    const m = s.match(/\S/);
    return m ? m.index : s.length;
  }

  // Parse one whole list block (ordered or unordered) starting at line `i`.
  // Keeps items together across blank lines and folds indented continuation /
  // nested lines into each item, rendered recursively. Returns {html, next}.
  function parseList(lines, i, ordered) {
    const marker = ordered ? /^(\s*)\d+\.\s+(.*)$/ : /^(\s*)[-*+]\s+(.*)$/;
    let html = ordered ? "<ol>" : "<ul>";
    while (i < lines.length) {
      const m = lines[i].match(marker);
      if (!m) {
        // A blank line continues the list only if more items follow.
        if (/^\s*$/.test(lines[i])) {
          let j = i + 1;
          while (j < lines.length && /^\s*$/.test(lines[j])) j++;
          if (j < lines.length && marker.test(lines[j])) { i = j; continue; }
        }
        break;
      }
      const indent = m[1].length;
      const content = m[2];
      i++;
      const sub = [];
      while (i < lines.length) {
        if (marker.test(lines[i])) break; // next sibling item
        if (/^\s*$/.test(lines[i])) {
          let j = i + 1;
          while (j < lines.length && /^\s*$/.test(lines[j])) j++;
          if (j < lines.length && firstNonSpace(lines[j]) > indent && !marker.test(lines[j])) {
            sub.push(""); i++; continue;
          }
          break;
        }
        if (firstNonSpace(lines[i]) > indent) { sub.push(lines[i].slice(indent)); i++; continue; }
        break; // de-dented non-marker line ends the list
      }
      let itemHtml = inline(content);
      if (sub.some((s) => s.trim() !== "")) itemHtml += renderMarkdown(sub.join("\n"));
      html += `<li>${itemHtml}</li>`;
    }
    html += ordered ? "</ol>" : "</ul>";
    return { html, next: i };
  }

  // Some models wrap their ENTIRE answer in a ```markdown / ```md / ```text
  // fence. Rendered literally that turns the whole answer into one code block
  // (monospace, visible ** markers, a stray copy button). When the entire source
  // is one such prose-tagged fence — or a bare ``` fence whose body clearly looks
  // like Markdown — unwrap it and render the contents. Real code fences
  // (```python, ```js, a bare fence wrapping code) are left untouched.
  const LOOKS_MD = /(^|\n)\s*(#{1,6}\s|[-*+]\s|\d+\.\s|>\s)|\*\*|\[[^\]]+\]\(/;
  function unwrapWholeAnswerFence(src) {
    // Prose-language fence at the very start — high confidence it's a wrapper.
    // Closing fence is optional so this also works mid-stream.
    const open = src.match(/^\s*```(?:markdown|md|text|txt)[ \t]*\n/i);
    if (open) return src.slice(open[0].length).replace(/\n?```\s*$/, "");
    // Bare ``` wrapping the whole answer, only if the body reads as Markdown.
    const bare = src.match(/^\s*```[ \t]*\n([\s\S]*?)\n?```\s*$/);
    if (bare && LOOKS_MD.test(bare[1])) return bare[1];
    return src;
  }

  function renderMarkdown(src) {
    if (!src) return "";
    src = unwrapWholeAnswerFence(src);
    const lines = src.replace(/\r\n/g, "\n").split("\n");
    let html = "";
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      // fenced code block
      const fence = line.match(/^```(\w*)\s*$/);
      if (fence) {
        i++;
        const buf = [];
        while (i < lines.length && !/^```\s*$/.test(lines[i])) {
          buf.push(lines[i]);
          i++;
        }
        i++; // skip closing fence (may be absent while still streaming)
        html += `<pre><code>${esc(buf.join("\n"))}</code></pre>`;
        continue;
      }

      if (/^\s*$/.test(line)) { i++; continue; }

      const h = line.match(/^(#{1,6})\s+(.*)$/);
      if (h) {
        const lvl = h[1].length;
        html += `<h${lvl}>${inline(h[2])}</h${lvl}>`;
        i++;
        continue;
      }

      if (/^(\s*[-*_]){3,}\s*$/.test(line)) { html += "<hr>"; i++; continue; }

      if (/^\s*>\s?/.test(line)) {
        const buf = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          buf.push(lines[i].replace(/^\s*>\s?/, ""));
          i++;
        }
        html += `<blockquote>${renderMarkdown(buf.join("\n"))}</blockquote>`;
        continue;
      }

      if (/^\s*[-*+]\s+/.test(line) || /^\s*\d+\.\s+/.test(line)) {
        const ordered = /^\s*\d+\.\s+/.test(line);
        const res = parseList(lines, i, ordered);
        html += res.html;
        i = res.next;
        continue;
      }

      // paragraph: gather until a blank line or the start of another block
      const buf = [line];
      i++;
      while (i < lines.length && !/^\s*$/.test(lines[i]) && !BLOCK_START.test(lines[i])) {
        buf.push(lines[i]);
        i++;
      }
      html += `<p>${inline(buf.join(" "))}</p>`;
    }
    return html;
  }

  window.renderMarkdown = renderMarkdown;
})();
