---
name: text-reader
display_name: "文本阅读器"
description: "在受控的字符预算内读取本地纯文本文件的内容、片段与结构。当用户要求查看、读取、打开、预览、翻页、检索、统计或总结本地文本文件（.txt/.md/.log/.csv/.json/.ini/代码等）时使用；当文件过大、编码乱码（GBK/UTF-16/BOM）或需要关键词定位行号时尤其适用。输出可纯文本展示，也可用 --json 供程序解析。不用于 PDF、Word、Excel 等二进制文档（需先用对应工具转换）。"
license: MIT
---

# 文本阅读器

## 解决什么问题

直接把整个文本文件塞进上下文有两个后果：小文件浪费 token，大文件直接超出限制报错。这个 skill 提供一条命令，让智能体**精准取用**文件里的那一段：自动猜对编码、只读需要的行、输出超过预算就自动截断并给出续读命令。

## 何时用 / 何时不用

用：

- 用户给了本地文本文件路径，要你"看看里面写了什么""总结一下""找一下哪里提到 X"
- 文件有几十万字，需要分几次读完
- 打开是乱码（GBK 的旧文件、Windows 导出的日志）
- 需要行号以便引用、修改或定位

不用：

- PDF / Word / Excel / PPT —— 先用对应工具（pdftotext、python-docx、openpyxl 等）转成文本，再交给本 skill
- 图片、音视频等二进制文件
- 网络上的内容 —— 用抓取工具，本 skill 只读本地文件

## 快速开始

脚本路径相对本 SKILL.md 所在目录：

```bash
python3 scripts/reader.py <文件路径>            # 读前 8000 字符
python3 scripts/reader.py <文件> --stat         # 先看规模和编码
python3 scripts/reader.py <文件> --outline      # 看目录结构，决定读哪里
python3 scripts/reader.py <文件> --start 101 --count 50
python3 scripts/reader.py <文件> --search "关键词" --context 2
python3 scripts/reader.py <文件> --json         # 结构化输出
```

只依赖 Python 3.8+ 标准库，无需安装任何依赖。

## 按任务选参数

| 用户意图 | 命令 |
| --- | --- |
| 这文件多大、多少行、什么编码 | `--stat` |
| 文档讲了哪几部分 | `--outline` |
| 读某一段（已知行号） | `--start N --count M` |
| 按页翻 | `--page N --page-size 100` |
| 看最后 30 行（日志尾部） | `--start -30` |
| 定位某个词出现在哪 | `--search "正则" --context 3` |
| 只按字面找，不当正则 | `--search "a.b" --fixed` |
| 输出给程序处理 | `--json` |
| 结果存成新文件 | `--out N` |

## 输出约定（很重要）

- **stdout 只有文件内容本身**，带右对齐行号，可直接引用"第 12 行"。
- **stderr 是元信息**，以 `·` 开头：识别到的编码、总行数、本次显示的行号范围、剩余行数、以及下一条该跑的命令。
- `--json` 时全部合并成一个 JSON 对象，主要字段：`encoding`、`total_lines`、`start_line`、`end_line`、`truncated`、`text`；检索模式额外有 `matches`、`match_count`；统计模式有 `stat`。
- 退出码：`0` 成功；`1` 无匹配或起始行越界；`2` 输入有误（文件不存在、是目录、是二进制、正则非法）。

## 推荐工作流

面对一个陌生的大文件，按这个顺序走，最省 token：

1. `--stat` 摸清规模与编码
2. `--outline` 看结构，挑出真正相关的章节
3. `--start / --count` 精确读取那几段
4. 需要细节时用 `--search` 定位到行号，再回到第 3 步

## 常见错误与处理

| 现象 | 处理 |
| --- | --- |
| 报"看起来是二进制文件" | 确实不是纯文本，换工具；或确认是 UTF-16 后加 `--encoding utf-16-le` |
| 中文仍是乱码 | 加 `--encoding gb18030`（覆盖 GBK/GB2312）或 `big5` |
| 输出被截断 | 按 stderr 里的 `--start` 提示续读，或调大 `--max-chars` |
| 检索没结果但肉眼能看见 | 多半是全角/半角或换行差异，改用 `--fixed` 缩短关键词重试 |
| 行数与预期不符 | 文件用单字符 `\r` 换行时按行统计会偏差，用 `--stat` 的字符数交叉核对 |

## 边界

- 只读不写：本 skill 不会修改源文件，`--out` 只写新文件。
- 单次输出默认上限 8000 字符，避免挤占上下文；`--max-chars 0` 可关闭，但大文件不建议。
