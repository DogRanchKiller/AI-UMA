"""将体检、规则的 Markdown 报告排成网页。"""
from __future__ import annotations

import re
from datetime import datetime

SIGNED_PCT = re.compile(r'([+-])(\d+(?:\.\d+)?%)')
NUMERIC_CELL = re.compile(r'[+\-\d.%\s/]+')


def _md_cell(text: str) -> str:
    """规则 / 体检表格里的一格。只由数字组成的格子（如「+0.78% / -0.14%」），每个带正负号的百分数各自上色。"""
    from .web import _inline

    html = _inline(text)
    if not NUMERIC_CELL.fullmatch(text):
        return html

    def color(m):
        if float(m.group(2)[:-1]) == 0:
            return m.group(0)
        return f'<span class="{"up" if m.group(1) == "+" else "down"}">{m.group(0)}</span>'
    return SIGNED_PCT.sub(color, html)


def md_html(md: str) -> tuple[str, str, list[tuple[str, str]]]:
    """把 checkup / rules 写的 Markdown 转成 HTML。只认它们用到的：# 标题、段落、- 列表（两格缩进续行）、
    | 表格 |、**粗体**、`代码`。返回（第一个 # 标题，正文 HTML，[(锚点, 二级标题)]）。"""
    from .web import _inline

    title, out, toc = '', [], []
    para: list[str] = []
    items: list[str] = []
    table: list[str] = []

    def flush():
        if para:
            out.append(f'<p>{_inline(" ".join(para))}</p>')
            para.clear()
        if items:
            out.append('<ul>' + ''.join(f'<li>{_inline(x)}</li>' for x in items) + '</ul>')
            items.clear()
        if table:
            cells = [[c.strip() for c in line.strip().strip('|').split('|')] for line in table]
            body = [r for r in cells[1:] if not all(set(c) <= set('-: ') for c in r)]
            head = ''.join(f'<th scope="col"{" class=name" if i == 0 else ""}>{_inline(c)}</th>' for i, c in enumerate(cells[0]))
            trs = ''.join('<tr>' + ''.join(f'<td{" class=name" if i == 0 else ""}>{_md_cell(c)}</td>'
                                           for i, c in enumerate(r)) + '</tr>' for r in body)
            kind = ' audit-checks' if cells[0] == ['模块','结果','明细'] else ''
            out.append(f'<div class="tbl{kind}"><table><thead><tr>{head}</tr></thead><tbody>{trs}</tbody></table></div>')
            table.clear()

    for line in md.splitlines():
        if line.startswith('|'):
            if not table:
                flush()
            table.append(line)
            continue
        if table:
            flush()
        if not line.strip():
            flush()
        elif line.startswith('# ') and not title:
            title = line[2:].strip()
        elif line.startswith(('## ', '### ')):
            flush()
            level = 2 if line.startswith('## ') else 3
            text = line[level + 1:].strip()
            if level == 2:
                toc.append((f's{len(toc) + 1}', text))
                out.append(f'<h2 id="s{len(toc)}">{_inline(text)}</h2>')
            else:
                out.append(f'<h3>{_inline(text)}</h3>')
        elif line.startswith('- '):
            if para:
                flush()
            items.append(line[2:].strip())
        elif line.startswith('  ') and items:
            items[-1] += ' ' + line.strip()
        else:
            if items:
                flush()
            para.append(line.strip())
    flush()
    return title, '\n'.join(out), toc


DOC_NOTE = {'体检': '四种买点 2019 年以来按固定规则买卖的历史表现。历史统计，不是买入信号。',
            '规则': '每笔扣 0.3% 成本，低吸要穿价。「待验证」指历史初筛达标；「观察对象」单独跟踪，不代表达标。'}


def doc_page(kind: str, md: str, generated: datetime) -> str:
    """复盘/体检.html、复盘/规则.html：checkup 写的 Markdown 换成网页，内容一字不改；二级标题进侧边栏的「本页」。"""
    from .web import _doc, _e, nav

    if kind == '自动运行':
        md = md.replace('\n### ', '\n## ')
    title, html, toc = md_html(md)
    title = title or kind
    if kind == '体检' and toc:
        intro, marker, results = html.partition('<h2 id="s1">')
        date_line, _, method = intro.partition('\n')
        html = (date_line + '<details class="doc-method"><summary>买卖规则与样本口径</summary>'
                + method + '</details>' + marker + results)
    body = (f'<header class="top"><div><h1>{_e(title)}</h1><p>{_e(DOC_NOTE.get(kind, ""))}</p></div>'
            f'<p class="meta">网页生成于 {generated:%m-%d %H:%M}</p></header>'
            f'<article class="doc">{html}</article>')
    return _doc(title, nav(kind, toc=toc) + f'<main class="wrap">\n{body}\n</main>\n')
