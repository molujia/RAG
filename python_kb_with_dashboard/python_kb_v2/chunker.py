"""
Markdown 智能 Chunking 模块
核心策略：
  1. 按标题层级分割（H1/H2/H3）
  2. 表格必须完整保留在同一个 chunk 中（不跨 chunk 拆分）
  3. 超长 chunk 按段落二次分割，但表格段落不拆
  4. 相邻过短 chunk 合并，避免上下文碎片化
"""

import re
from typing import List, Dict, Any


# ── 配置 ──────────────────────────────────────────────────────────────
MAX_CHUNK_CHARS   = 1500   # 单个 chunk 最大字符数
MIN_CHUNK_CHARS   = 150    # 低于此长度时尝试与相邻 chunk 合并
HEADING_PATTERN   = re.compile(r'^(#{1,3})\s+(.+)', re.MULTILINE)
TABLE_ROW_PATTERN = re.compile(r'^\|.*\|', re.MULTILINE)

# ── 工具函数 ──────────────────────────────────────────────────────────

def _is_table_line(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith('|') and stripped.endswith('|')


def _split_into_blocks(text: str) -> List[str]:
    """
    将 Markdown 文本拆分成"语义块"：
      - 连续的表格行 → 一个表格块（不可再拆）
      - 其他内容 → 按空行分段
    """
    lines = text.splitlines()
    blocks: List[str] = []
    buf: List[str] = []
    in_table = False

    for line in lines:
        is_table = _is_table_line(line)

        if is_table:
            if not in_table:
                # 切出之前的普通段落
                if buf:
                    blocks.append('\n'.join(buf))
                    buf = []
                in_table = True
            buf.append(line)
        else:
            if in_table:
                # 表格结束，作为一个整体块输出
                blocks.append('\n'.join(buf))
                buf = []
                in_table = False
            # 普通行：按空行切段
            if line.strip() == '' and buf:
                blocks.append('\n'.join(buf))
                buf = []
            elif line.strip() != '':
                buf.append(line)

    if buf:
        blocks.append('\n'.join(buf))

    return [b for b in blocks if b.strip()]


def _is_table_block(block: str) -> bool:
    """判断块是否为 Markdown 表格（超过半数行以 | 开头结尾）"""
    lines = [l for l in block.splitlines() if l.strip()]
    if not lines:
        return False
    table_lines = sum(1 for l in lines if _is_table_line(l))
    return table_lines / len(lines) >= 0.5


def _pack_blocks_into_chunks(
    blocks: List[str],
    heading_prefix: str,
    source_file: str
) -> List[Dict[str, Any]]:
    """
    将语义块打包成不超过 MAX_CHUNK_CHARS 的 chunk。
    规则：
      - 表格块不可被切断
      - 普通块若超长，按句子/段落二次切割
      - 过短 chunk 合并到下一个
    """
    chunks: List[Dict[str, Any]] = []
    current_parts: List[str] = []
    current_len: int = 0

    def flush():
        nonlocal current_parts, current_len
        if current_parts:
            content = '\n\n'.join(current_parts).strip()
            if content:
                full_content = f"{heading_prefix}\n\n{content}" if heading_prefix else content
                chunks.append({
                    'content': full_content,
                    'source': source_file,
                    'has_table': any(_is_table_block(p) for p in current_parts),
                })
            current_parts = []
            current_len = 0

    for block in blocks:
        blen = len(block)

        if _is_table_block(block):
            # 表格：无论多大都必须整体放入一个 chunk
            if current_len + blen > MAX_CHUNK_CHARS and current_parts:
                flush()
            current_parts.append(block)
            current_len += blen
            # 表格后立即 flush，让其独占或与少量上下文共存
            if current_len > MAX_CHUNK_CHARS * 0.8:
                flush()

        elif blen > MAX_CHUNK_CHARS:
            # 超长普通块：按句子切割
            flush()
            sentences = re.split(r'(?<=[.!?])\s+', block)
            sub_buf = []
            sub_len = 0
            for sent in sentences:
                slen = len(sent)
                if sub_len + slen > MAX_CHUNK_CHARS and sub_buf:
                    sub_content = ' '.join(sub_buf).strip()
                    full_content = f"{heading_prefix}\n\n{sub_content}" if heading_prefix else sub_content
                    chunks.append({'content': full_content, 'source': source_file, 'has_table': False})
                    sub_buf = [sent]
                    sub_len = slen
                else:
                    sub_buf.append(sent)
                    sub_len += slen
            if sub_buf:
                sub_content = ' '.join(sub_buf).strip()
                full_content = f"{heading_prefix}\n\n{sub_content}" if heading_prefix else sub_content
                chunks.append({'content': full_content, 'source': source_file, 'has_table': False})

        else:
            if current_len + blen > MAX_CHUNK_CHARS:
                flush()
            current_parts.append(block)
            current_len += blen

    flush()

    # 合并过短 chunk（非表格）
    merged: List[Dict[str, Any]] = []
    for chunk in chunks:
        if (merged
                and len(merged[-1]['content']) < MIN_CHUNK_CHARS
                and not merged[-1]['has_table']
                and not chunk['has_table']):
            merged[-1]['content'] += '\n\n' + chunk['content']
            merged[-1]['has_table'] = merged[-1]['has_table'] or chunk['has_table']
        else:
            merged.append(chunk)

    return merged


def chunk_markdown(text: str, source_file: str = '') -> List[Dict[str, Any]]:
    """
    主入口：对一整篇 Markdown 文本进行 chunking。

    返回 list of dict，每项包含：
      - content   : chunk 文本内容（含标题前缀）
      - source    : 来源文件名
      - has_table : 是否包含 Markdown 表格
    """
    # 去除嵌套代码块包裹（如 ```markdown ... ```），但保留内容
    text = re.sub(r'```(?:markdown)?\s*\n([\s\S]*?)```', r'\1', text)

    # 按一级/二级/三级标题拆分节（section）
    sections: List[tuple] = []  # (heading_prefix, section_body)
    pos = 0
    current_heading = ''

    for match in HEADING_PATTERN.finditer(text):
        body = text[pos:match.start()].strip()
        if body:
            sections.append((current_heading, body))
        current_heading = match.group(0).strip()
        pos = match.end()

    # 最后一节
    tail = text[pos:].strip()
    if tail:
        sections.append((current_heading, tail))

    all_chunks: List[Dict[str, Any]] = []
    for heading_prefix, body in sections:
        blocks = _split_into_blocks(body)
        chunks = _pack_blocks_into_chunks(blocks, heading_prefix, source_file)
        all_chunks.extend(chunks)

    return all_chunks


# ── CLI 测试入口 ───────────────────────────────────────────────────────
if __name__ == '__main__':
    import sys, json
    path = sys.argv[1] if len(sys.argv) > 1 else None
    if path:
        with open(path, encoding='utf-8') as f:
            md = f.read()
        result = chunk_markdown(md, source_file=path)
        print(f"Total chunks: {len(result)}")
        for i, c in enumerate(result):
            print(f"\n{'='*60}")
            print(f"Chunk {i+1} | has_table={c['has_table']} | len={len(c['content'])}")
            print(c['content'][:300])
