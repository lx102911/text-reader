#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文本阅读器 —— 安全地读取本地纯文本文件。

设计目标：让智能体（或命令行用户）在**不撑爆上下文**的前提下读取文本文件的
任意片段。核心能力：

1. 自动识别编码：UTF-8 / UTF-8-BOM / UTF-16 / UTF-32 / GB18030(兼容 GBK/GB2312)
   / Big5 / Shift-JIS / Latin-1，避免中文乱码。
2. 按行切片：--start / --count / --page 只取需要的行。
3. 硬性截断：--max-chars 保证单次输出不超过预算，超出部分给出续读提示。
4. 检索与统计：--search 带上下文检索，--stat 输出编码/行数/字数等信息。
5. 结构化输出：--json 供程序解析。

只依赖 Python 3.8+ 标准库，无第三方依赖。

用法示例：
    python3 reader.py notes.txt                      # 读取前 8000 字符
    python3 reader.py notes.txt --start 101 --count 50
    python3 reader.py notes.txt --stat
    python3 reader.py notes.txt --search "错误" --context 2
    python3 reader.py notes.txt --page 2 --page-size 80 --json
"""

import argparse
import codecs
import json
import os
import re
import sys

VERSION = "1.0.0"

# 单次输出字符上限的默认值。给智能体用的经验值：再大就容易挤占上下文。
DEFAULT_MAX_CHARS = 8000

# 编码探测的尝试顺序。utf-8 放第一位（现在最常用），
# gb18030 是 GBK/GB2312 的超集，放在 utf-8 之后可以覆盖绝大多数中文老文件。
ENCODING_CANDIDATES = ("utf-8", "gb18030", "big5", "shift_jis", "euc-kr", "cp1252", "latin-1")

# 判断"二进制文件"的特征字节：文本文件里几乎不会出现 NUL。
BINARY_PROBE_SIZE = 64 * 1024


class ReadError(Exception):
    """可预期的输入错误，统一由 main 捕获后输出友好提示。"""


# --------------------------------------------------------------------------
# 编码探测
# --------------------------------------------------------------------------

def _try_decode(raw: bytes, encoding: str):
    """尝试用指定编码解码。

    采样数据可能在多字节字符中间被截断，因此失败时依次去掉末尾 1~4 个字节重试，
    避免把一个正常的 UTF-8 文件误判成别的编码。
    """
    for trim in range(0, 5):
        chunk = raw[: len(raw) - trim] if trim else raw
        try:
            return chunk.decode(encoding)
        except (UnicodeError, LookupError):
            # UnicodeError 是 UnicodeDecodeError 的父类，
            # utf-16/utf-32 缺 BOM 时抛的正是父类，必须一起捕获。
            continue
    return None


def _looks_like_text(text: str) -> bool:
    """判断解码结果像不像正常文本：控制字符占比过高就认定为二进制。"""
    if not text:
        return True
    allowed = "\n\r\t"
    bad = sum(1 for ch in text if ch < " " and ch not in allowed)
    return bad / len(text) < 0.02


def detect_encoding(path: str):
    """探测文件编码，返回 (编码名, 是否带 BOM, 采样文本)。"""
    with open(path, "rb") as fh:
        raw = fh.read(BINARY_PROBE_SIZE)

    if not raw:
        return "utf-8", False, ""

    # 1) 优先看 BOM，这是最可靠的信号
    boms = (
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    )
    for bom, name in boms:
        if raw.startswith(bom):
            text = _try_decode(raw, name)
            if text is not None:
                return name, True, text

    # 2) 含 NUL 字节：可能是有 BOM 的 UTF-16，也可能是二进制
    if b"\x00" in raw:
        half = max(1, len(raw) // 2)
        # UTF-16 的 ASCII 文本，一半字节会是 0；二进制文件则没有这种规律
        le_score = raw[1::2].count(0) / half   # 奇数位为 0 → UTF-16-LE
        be_score = raw[0::2].count(0) / half   # 偶数位为 0 → UTF-16-BE
        for encoding, score in (("utf-16-le", le_score), ("utf-16-be", be_score)):
            if score < 0.3:
                continue
            text = _try_decode(raw, encoding)
            if text is not None and _looks_like_text(text):
                return encoding, False, text
        raise ReadError(
            "这个文件看起来是二进制文件（含大量 NUL 字节），不是纯文本。"
            "如果确实是文本，请用 --encoding 显式指定编码，例如 --encoding utf-16-le。"
        )

    # 3) 逐个候选编码试解码
    for encoding in ENCODING_CANDIDATES:
        text = _try_decode(raw, encoding)
        if text is not None:
            return encoding, False, text

    # latin-1 理论上不会失败，走到这里说明确实有问题
    raise ReadError("无法识别文件编码，请用 --encoding 手动指定，例如 --encoding gb18030。")


def count_lines(path: str, encoding: str) -> int:
    """流式统计总行数，避免把大文件读进内存。"""
    total = 0
    with open(path, "r", encoding=encoding, errors="replace", newline=None) as fh:
        for _ in fh:
            total += 1
    return total


def iter_lines(path: str, encoding: str):
    """逐行流式读取，保持内存占用恒定。"""
    with open(path, "r", encoding=encoding, errors="replace", newline=None) as fh:
        for line in fh:
            yield line.rstrip("\n")


# --------------------------------------------------------------------------
# 各功能实现
# --------------------------------------------------------------------------

def build_stat(path: str, encoding: str, has_bom: bool) -> dict:
    """统计文件基本信息：大小、行数、字符数、中英文词数、最长行等。"""
    size = os.path.getsize(path)
    lines = chars = cjk = words = 0
    blank = 0
    longest_len = 0
    longest_no = 0

    for idx, line in enumerate(iter_lines(path, encoding), start=1):
        lines += 1
        chars += len(line)
        if not line.strip():
            blank += 1
        line_cjk = len(re.findall(r"[\u4e00-\u9fff]", line))
        cjk += line_cjk
        words += len(re.findall(r"[A-Za-z0-9_]+", line))
        if len(line) > longest_len:
            longest_len, longest_no = len(line), idx

    return {
        "path": os.path.abspath(path),
        "size_bytes": size,
        "encoding": encoding,
        "has_bom": has_bom,
        "lines": lines,
        "blank_lines": blank,
        "chars": chars,
        "cjk_chars": cjk,
        "ascii_words": words,
        "longest_line": {"line_no": longest_no, "length": longest_len},
    }


def slice_lines(path: str, encoding: str, start: int, count):
    """取 [start, start+count) 行（1-based）。count 为 None 表示取到末尾。"""
    selected = []
    end = None if count is None else start + count
    for idx, line in enumerate(iter_lines(path, encoding), start=1):
        if idx < start:
            continue
        if end is not None and idx >= end:
            break
        selected.append((idx, line))
    return selected


def search_lines(path: str, encoding: str, pattern: str, context: int,
                 ignore_case: bool, fixed: bool, limit: int):
    """带上下文的关键词检索。返回 (匹配信息列表, 是否被 limit 截断)。"""
    flags = re.IGNORECASE if ignore_case else 0
    if fixed:
        regex = re.compile(re.escape(pattern), flags)
    else:
        try:
            regex = re.compile(pattern, flags)
        except re.error as exc:
            raise ReadError(f"正则表达式不合法：{exc}\n如果只想按纯文本查找，加 --fixed。")

    # 用环形缓冲记住最近 context 行，用于给命中行补"上文"
    buffer = []
    matches = []
    current = None          # 当前正在补"下文"的匹配组
    after_left = 0          # 当前组还差几行下文
    truncated = False

    for idx, line in enumerate(iter_lines(path, encoding), start=1):
        hit = len(matches) < limit and regex.search(line) is not None

        if hit:
            group = {
                "line_no": idx,
                "text": line,
                "before": [(n, t) for n, t in buffer[-context:]] if context else [],
                "after": [],
            }
            matches.append(group)
            current, after_left = group, context
        elif current is not None and after_left > 0:
            current["after"].append((idx, line))
            after_left -= 1
            if after_left == 0:
                current = None
        elif len(matches) >= limit:
            # 已经凑满上限，且最后一批上下文也补完了，可以停
            truncated = True
            break

        buffer.append((idx, line))
        if len(buffer) > context + 1:
            buffer.pop(0)

    return matches, truncated


def build_outline(path: str, encoding: str, limit: int = 80):
    """抽取文本大纲：优先用 Markdown 标题，没有标题时退回章节/编号行。"""
    md_heading = re.compile(r"^(#{1,6})\s+(.+)$")
    cn_chapter = re.compile(r"^\s*(第[一二三四五六七八九十百零0-9]+[章节篇部]|Chapter\s+\d+)", re.I)
    numbered = re.compile(r"^\s*(\d+[.、)]|[一二三四五六七八九十]+、)")

    headings = []   # Markdown 标题
    fallback = []   # 章节 / 编号行

    for idx, line in enumerate(iter_lines(path, encoding), start=1):
        stripped = line.strip()
        if not stripped or len(stripped) > 120:
            continue
        m = md_heading.match(stripped)
        if m:
            headings.append({"line_no": idx, "level": len(m.group(1)),
                             "title": m.group(2).strip()})
            continue
        if cn_chapter.match(stripped):
            if len(fallback) < limit:
                fallback.append({"line_no": idx, "level": 1, "title": stripped})
        elif numbered.match(stripped) and len(stripped) <= 60:
            if len(fallback) < limit:
                fallback.append({"line_no": idx, "level": 2, "title": stripped})

    entries = headings if headings else fallback
    truncated = len(entries) > limit
    return entries[:limit], truncated


# --------------------------------------------------------------------------
# 输出
# --------------------------------------------------------------------------

def render_lines(rows, numbered: bool, width: int) -> str:
    out = []
    for no, text in rows:
        if numbered:
            out.append(f"{no:>{width}}  {text}")
        else:
            out.append(text)
    return "\n".join(out)


def truncate_text(text: str, max_chars: int):
    """把文本截到 max_chars 以内，并尽量停在行边界。"""
    if max_chars <= 0 or len(text) <= max_chars:
        return text, False
    cut = text[:max_chars]
    pos = cut.rfind("\n")
    if pos > max_chars * 0.5:  # 行边界不太靠前才用，避免截得太短
        cut = cut[:pos]
    return cut, True


def emit(payload: dict, as_json: bool, text: str, stderr_note: str) -> None:
    """统一出口：JSON 走 stdout；纯文本走 stdout，元信息走 stderr。"""
    if as_json:
        payload["text"] = text
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if text:
            print(text)
        if stderr_note:
            print(stderr_note, file=sys.stderr)


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="reader.py",
        description="文本阅读器：自动识别编码、按行切片、检索统计，单次输出有字符上限。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python3 reader.py notes.txt\n"
            "  python3 reader.py notes.txt --start 101 --count 50\n"
            "  python3 reader.py notes.txt --stat\n"
            "  python3 reader.py notes.txt --search 'TODO' --context 3\n"
            "  python3 reader.py notes.txt --page 2 --page-size 80 --json\n"
        ),
    )
    p.add_argument("path", help="文本文件路径，'-' 表示从标准输入读取")
    p.add_argument("-n", "--numbered", action="store_true", default=True,
                   help="显示行号（默认开启）")
    p.add_argument("--no-number", dest="numbered", action="store_false",
                   help="关闭行号，输出原始内容")
    p.add_argument("--start", type=int, default=1,
                   help="起始行（1-based）；负数表示从末尾倒数，如 -20 表示最后 20 行")
    p.add_argument("--count", type=int, default=None, help="读取行数，默认读到末尾")
    p.add_argument("--page", type=int, default=None, help="页码（1-based），与 --page-size 配合")
    p.add_argument("--page-size", type=int, default=100, help="每页行数，默认 100")
    p.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS,
                   help=f"单次输出字符上限，默认 {DEFAULT_MAX_CHARS}；0 表示不限制")
    p.add_argument("--encoding", default=None, help="强制指定编码，跳过自动探测")
    p.add_argument("--stat", action="store_true", help="只输出统计信息")
    p.add_argument("--search", default=None, help="检索关键词或正则表达式")
    p.add_argument("--context", type=int, default=2, help="检索时显示的上下文行数，默认 2")
    p.add_argument("--fixed", action="store_true", help="检索按纯文本匹配，不当正则")
    p.add_argument("--ignore-case", action="store_true", help="检索忽略大小写")
    p.add_argument("--limit", type=int, default=50, help="检索最多返回多少条匹配，默认 50")
    p.add_argument("--outline", action="store_true", help="输出文档大纲（标题/章节）")
    p.add_argument("--json", action="store_true", help="以 JSON 输出，便于程序解析")
    p.add_argument("--out", default=None, help="把结果写入指定文件而不是打印")
    p.add_argument("--version", action="version", version=f"text-reader {VERSION}")
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    path = args.path
    if path == "-":
        # 标准输入：先落临时文件，后面的逻辑就可以复用
        import tempfile
        data = sys.stdin.buffer.read()
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".txt")
        tmp.write(data)
        tmp.close()
        path = tmp.name

    if not os.path.exists(path):
        raise ReadError(f"文件不存在：{path}")
    if os.path.isdir(path):
        raise ReadError(f"这是一个目录，不是文件：{path}\n可以先用 ls 看看里面的文件。")

    # 编码
    if args.encoding:
        encoding, has_bom = args.encoding, False
    else:
        encoding, has_bom, _ = detect_encoding(path)

    # 分页参数优先级：--page > --start/--count
    start, count = args.start, args.count
    if args.page is not None:
        if args.page < 1:
            raise ReadError("--page 必须 >= 1")
        start = (args.page - 1) * args.page_size + 1
        count = args.page_size

    total_lines = count_lines(path, encoding)
    if total_lines == 0:
        if args.json:
            print(json.dumps({"path": os.path.abspath(path), "encoding": encoding,
                              "total_lines": 0, "empty": True, "text": ""},
                             ensure_ascii=False, indent=2))
        else:
            print(f"文件是空的：{path}（0 行，编码 {encoding}）", file=sys.stderr)
        return 0
    if start < 0:
        # 负数：从末尾倒数
        start = max(1, total_lines + start + 1)

    payload = {
        "version": VERSION,
        "path": os.path.abspath(path),
        "encoding": encoding,
        "has_bom": has_bom,
        "total_lines": total_lines,
    }
    note_parts = [f"· 编码 {encoding}{' (BOM)' if has_bom else ''}，共 {total_lines} 行"]

    # ---------------------------------------------------------------- 统计
    if args.stat:
        stat = build_stat(path, encoding, has_bom)
        payload["stat"] = stat
        if args.json:
            emit(payload, True, "", "")
            return 0
        lines = [
            f"文件：{stat['path']}",
            f"大小：{stat['size_bytes']:,} 字节",
            f"编码：{stat['encoding']}" + ("（带 BOM）" if stat["has_bom"] else ""),
            f"行数：{stat['lines']:,}（空行 {stat['blank_lines']:,}）",
            f"字符数：{stat['chars']:,}",
            f"中文字数：{stat['cjk_chars']:,}",
            f"英文/数字词数：{stat['ascii_words']:,}",
            f"最长行：第 {stat['longest_line']['line_no']} 行，{stat['longest_line']['length']} 字符",
        ]
        emit(payload, False, "\n".join(lines), "")
        return 0

    # ---------------------------------------------------------------- 大纲
    if args.outline:
        entries, outline_truncated = build_outline(path, encoding)
        payload["outline"] = entries
        payload["truncated"] = outline_truncated
        if args.json:
            emit(payload, True, "", "")
            return 0
        if not entries:
            print("没有识别到标题或章节结构。", file=sys.stderr)
            return 0
        rows = [f"{e['line_no']:>6}  {'  ' * (e['level'] - 1)}{e['title']}" for e in entries]
        text, cut = truncate_text("\n".join(rows), args.max_chars)
        extra = "\n· 大纲条目过多，已截断" if (cut or outline_truncated) else ""
        emit(payload, False, text, "\n".join(note_parts) + extra)
        return 0

    # ---------------------------------------------------------------- 检索
    if args.search is not None:
        matches, search_truncated = search_lines(
            path, encoding, args.search, args.context, args.ignore_case,
            args.fixed, args.limit,
        )
        payload["query"] = args.search
        payload["matches"] = [
            {
                "line_no": m["line_no"],
                "text": m["text"],
                "before": [{"line_no": n, "text": t} for n, t in m["before"]],
                "after": [{"line_no": n, "text": t} for n, t in m["after"]],
            }
            for m in matches
        ]
        payload["match_count"] = len(matches)
        payload["truncated"] = search_truncated

        if args.json:
            emit(payload, True, "", "")
            return 0

        if not matches:
            print(f"没有找到匹配：{args.search}", file=sys.stderr)
            return 1

        blocks = []
        for m in matches:
            block = [f"{' ' * 4}{n:>6}  {t}" for n, t in m["before"]]
            block.append(f"  ▶ {m['line_no']:>6}  {m['text']}")
            for n, t in m["after"]:
                block.append(f"{' ' * 4}{n:>6}  {t}")
            blocks.append("\n".join(block))
        text, cut = truncate_text("\n--\n".join(blocks), args.max_chars)
        note = "\n".join(note_parts) + f"，命中 {len(matches)} 处"
        if cut or search_truncated:
            note += f"\n· 输出已截断，可用 --limit 调整匹配数或加 --json 获取全量"
        emit(payload, False, text, note)
        return 0

    # ---------------------------------------------------------------- 读取
    rows = slice_lines(path, encoding, start, count)
    if not rows:
        print(f"· 起始行 {start} 超出文件范围（共 {total_lines} 行）", file=sys.stderr)
        return 1

    width = len(str(rows[-1][0]))
    body = render_lines(rows, args.numbered, width)
    body, cut = truncate_text(body, args.max_chars)

    # 截断后实际显示的行数可能与请求的不一致，行号范围要按实际输出算
    shown = body.count("\n") + 1
    end_line = rows[0][0] + min(len(rows), shown) - 1

    payload["start_line"] = rows[0][0]
    payload["end_line"] = end_line
    payload["requested_count"] = count
    payload["truncated"] = cut

    note = "，".join(note_parts) + f"，本次显示第 {rows[0][0]}-{end_line} 行"
    if cut:
        note += (
            f"\n· 已达 {args.max_chars} 字符上限，输出被截断。"
            f"继续读取请用：--start {end_line + 1}"
        )
    elif end_line < total_lines:
        note += f"\n· 后面还有 {total_lines - end_line} 行，继续请用：--start {end_line + 1}"

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(body + "\n")
        print(f"· 已写入 {args.out}", file=sys.stderr)
        return 0

    emit(payload, args.json, body, note)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ReadError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
