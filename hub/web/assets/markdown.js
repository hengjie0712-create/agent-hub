/* Agent Hub v0.7 zero-dependency XSS-safe Markdown renderer */
window.AgentHubMD = (function () {
  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }

  function renderInline(rawEscaped) {
    let s = rawEscaped;
    const codes = [];
    s = s.replace(/`([^`\n]+)`/g, (_, code) => {
      const idx = codes.length;
      codes.push(`<code>${code}</code>`);
      return `\u0000C${idx}\u0000`;
    });
    s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/\*([^*\n]+)\*/g, '<em>$1</em>');
    s = s.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
    s = s.replace(/\u0000C(\d+)\u0000/g, (_, idx) => codes[Number(idx)] || '');
    return s;
  }

  function splitTableRow(line) {
    return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
  }

  function isTableSep(line) {
    return /^\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?$/.test(line.trim());
  }

  function render(src) {
    const text = String(src ?? '').replace(/\r\n/g, '\n');
    if (!text.trim()) return '';

    // Extract fenced code blocks before escaping/line parsing
    const blocks = [];
    const safeText = text.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
      const idx = blocks.length;
      const safeCode = esc(code.replace(/\n$/, ''));
      const langLbl = lang ? `<span class="md-code-lang">${esc(lang)}</span>` : '<span></span>';
      blocks.push(
        `<div class="md-pre-wrap"><div class="md-pre-head">${langLbl}` +
        `<button class="md-copy-btn" data-copy-code="${idx}" onclick="window.AgentHubApp.copyCodeBlock(this)">复制</button></div>` +
        `<pre><code>${safeCode}</code></pre></div>`
      );
      return `\n\u0000B${idx}\u0000\n`;
    });

    const lines = safeText.split('\n');
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];
      const trimmed = line.trim();

      if (!trimmed) { i++; continue; }

      const bm = trimmed.match(/^\u0000B(\d+)\u0000$/);
      if (bm) {
        out.push(blocks[Number(bm[1])] || '');
        i++;
        continue;
      }

      if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
        out.push('<hr />');
        i++;
        continue;
      }

      const hm = trimmed.match(/^(#{1,4})\s+(.+)$/);
      if (hm) {
        const lvl = hm[1].length;
        out.push(`<h${lvl}>${renderInline(esc(hm[2]))}</h${lvl}>`);
        i++;
        continue;
      }

      // Markdown table
      if (trimmed.includes('|') && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        const headers = splitTableRow(lines[i]);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].trim().includes('|') && lines[i].trim() !== '') {
          rows.push(splitTableRow(lines[i]));
          i++;
        }
        const thead = '<thead><tr>' + headers.map(h => `<th>${renderInline(esc(h))}</th>`).join('') + '</tr></thead>';
        const tbody = '<tbody>' + rows.map(r => '<tr>' + r.map(c => `<td>${renderInline(esc(c))}</td>`).join('') + '</tr>').join('') + '</tbody>';
        out.push(`<div class="md-table-wrap"><table>${thead}${tbody}</table></div>`);
        continue;
      }

      // Blockquote
      if (trimmed.startsWith('>')) {
        const qLines = [];
        while (i < lines.length && lines[i].trim().startsWith('>')) {
          qLines.push(lines[i].trim().replace(/^>\s?/, ''));
          i++;
        }
        out.push(`<blockquote>${qLines.map(l => renderInline(esc(l))).join('<br />')}</blockquote>`);
        continue;
      }

      // Unordered list
      if (/^[-*+]\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
          items.push(lines[i].trim().replace(/^[-*+]\s+/, ''));
          i++;
        }
        out.push('<ul>' + items.map(it => `<li>${renderInline(esc(it))}</li>`).join('') + '</ul>');
        continue;
      }

      // Ordered list
      if (/^\d+\.\s+/.test(trimmed)) {
        const items = [];
        while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
          items.push(lines[i].trim().replace(/^\d+\.\s+/, ''));
          i++;
        }
        out.push('<ol>' + items.map(it => `<li>${renderInline(esc(it))}</li>`).join('') + '</ol>');
        continue;
      }

      // Paragraph
      const pLines = [];
      while (i < lines.length) {
        const cur = lines[i].trim();
        if (!cur || /^\u0000B\d+\u0000$/.test(cur) || /^(#{1,4})\s+/.test(cur) || cur.startsWith('>')
            || /^[-*+]\s+/.test(cur) || /^\d+\.\s+/.test(cur) || /^(-{3,}|\*{3,}|_{3,})$/.test(cur)
            || (cur.includes('|') && i + 1 < lines.length && isTableSep(lines[i + 1]))) {
          break;
        }
        pLines.push(renderInline(esc(cur)));
        i++;
      }
      if (pLines.length) out.push(`<p>${pLines.join('<br />')}</p>`);
    }

    return `<div class="md-prose">${out.join('')}</div>`;
  }

  return { render, esc };
})();
