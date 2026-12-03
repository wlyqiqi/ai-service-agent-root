"""出站文案的确定性整形：把 Markdown 表格降级成逐行排布。

Chatwoot Widget 只渲染 Markdown 的一个子集（粗体、列表、链接、行内代码），**不渲染表格**。
表格里的 ``|`` 被丢弃后列间距消失，订单号与日期会粘成 ``ORD-2026-100522026-09-12``，
金额与状态粘成 ``26,195.4 THB已送达``——不是模型答错，是「渲染能力」和「输出格式」不匹配。

``prompts.READ_SYSTEM_PROMPT`` 已要求列表逐行输出，但提示词是概率性的；
这里给一道确定性兜底：只要最终文案里出现表格，就拆成「一行一条」，不看模型是否听话。

降级规则（只降级、不丢信息）：

- 表头保留为一行加粗，列名用 `` ｜ `` 连接，读者仍能对上每列含义；
- 数据行一行一条，行首 ``- ``，首列加粗（订单号 / 字段名都便于扫读）；
- 空单元格补 ``—``，保持列数与表头对齐；分隔行（``|---|``）丢弃；
- ```` ``` ```` / ```` ~~~ ```` 围栏内的内容原样保留（代码块里的表格不是表格）。

作用范围：``outbound_gate.decide_delivery`` 的文案（``/chat`` 落库 + AgentBot 出站）。
SSE 逐 token 流式输出不过本层——表格要到行尾才成形，逐 token 改写会切坏 JSON 事件；
自有 landing 页如需同样观感，应在客户端渲染层处理。
"""

import re

# 列分隔符：全角竖线，避免与 Markdown 表格的 ``|`` 混淆，也更适合中文气泡宽度。
CELL_SEPARATOR = " ｜ "
# 空单元格占位，保持与表头列对齐。
EMPTY_CELL = "—"

_FENCE_RE = re.compile(r"^(```|~~~)")
_ALIGN_CELL_RE = re.compile(r"^:?-{1,}:?$")
# 只按未转义的 ``|`` 切分，``\|`` 是单元格内的字面竖线。
_CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")


def flatten_markdown_tables(text: str | None) -> str | None:
    """把文案里的 Markdown 表格拆成逐行格式；没有表格时原样返回。

    幂等：已降级的逐行输出不含对的齐分隔行，再次调用不会再变。
    """
    if not text or "|" not in text:
        return text

    lines = text.split("\n")
    out: list[str] = []
    in_fence = False
    flattened = False
    index = 0

    while index < len(lines):
        line = lines[index]
        if _FENCE_RE.match(line.strip()):
            in_fence = not in_fence
            out.append(line)
            index += 1
            continue

        if not in_fence and _is_table_start(lines, index):
            end = _table_end(lines, index)
            out.extend(_render_table(lines[index:end]))
            flattened = True
            index = end
            continue

        out.append(line)
        index += 1

    if not flattened:
        return text
    return "\n".join(out)


def _is_table_start(lines: list[str], index: int) -> bool:
    """表头行 + 对齐分隔行才算表格。只有 ``|`` 的普通句子不动。"""
    header = lines[index]
    if "|" not in header:
        return False
    next_line = lines[index + 1] if index + 1 < len(lines) else ""
    return _is_align_row(next_line)


def _is_align_row(line: str) -> bool:
    if "|" not in line:
        return False
    cells = _split_cells(line)
    if len(cells) < 2 or not any(cells):
        return False
    return all(not cell or _ALIGN_CELL_RE.match(cell) for cell in cells)


def _table_end(lines: list[str], start: int) -> int:
    end = start
    while end < len(lines) and lines[end].strip() and "|" in lines[end]:
        end += 1
    return end


def _split_cells(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    return [cell.strip().replace("\\|", "|") for cell in _CELL_SPLIT_RE.split(text)]


def _render_table(block: list[str]) -> list[str]:
    header = _split_cells(block[0])
    rows = [_split_cells(line) for line in block[2:]]
    rows = [row for row in rows if any(row)]
    if not rows:
        # 只有表头 + 分隔线，没有数据：交给模型原本的措辞，不凭空造行。
        return block

    width = max([len(header), *(len(row) for row in rows)])
    rendered: list[str] = []

    header_cells = _pad(header, width)
    while len(header_cells) > 1 and header_cells[-1] == EMPTY_CELL:
        header_cells.pop()
    if any(cell and cell != EMPTY_CELL for cell in header_cells):
        rendered.append(f"**{CELL_SEPARATOR.join(header_cells)}**")

    for row in rows:
        cells = _pad(row, width)
        if not cells[0].startswith("**"):
            cells[0] = f"**{cells[0]}**"
        rendered.append(f"- {CELL_SEPARATOR.join(cells)}")

    return rendered


def _pad(cells: list[str], width: int) -> list[str]:
    padded = [cell or EMPTY_CELL for cell in cells[:width]]
    padded += [EMPTY_CELL] * (width - len(padded))
    return padded
