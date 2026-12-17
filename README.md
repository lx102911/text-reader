# 文本阅读器 · text-reader

一个给 AI 智能体用的文本阅读 skill。解决一个很具体的问题：**让模型读本地文本文件时，不浪费 token、不超出上下文、不把中文读成乱码。**

它是一条命令 + 一份说明书的组合。说明书（`SKILL.md`）告诉智能体"什么时候该用它、参数怎么传"，脚本（`scripts/reader.py`）负责真正把文件读出来。

## 它解决什么痛点

| 痛点 | 不加处理直接读 | 用 text-reader |
| --- | --- | --- |
| 文件 20 万行 | 直接撑爆上下文 | `--start 1 --count 100` 只取需要的一段 |
| GBK 编码的旧文件 | 满屏乱码 | 自动识别 GB18030 / UTF-16 / BOM |
| 想知道某个词在哪 | 整篇扫一遍 | `--search "错误" --context 2` 直接给行号 |
| 读完不知道读到哪 | 靠猜 | stderr 明确提示"后面还有 19990 行，用 --start 11 继续" |
| 想接进程序 | 得自己写解析 | `--json` 输出结构化结果 |

## 特性

- **编码自动识别**：UTF-8 / UTF-8-BOM / UTF-16（含无 BOM）/ UTF-32 / GB18030（兼容 GBK、GB2312）/ Big5 / Shift-JIS / Latin-1，逐级回退并在失败时给出可操作的报错。
- **流式读取**：按行迭代，内存占用恒定，读 200 MB 日志不会把机器拖死。
- **字符预算**：单次输出默认上限 8000 字符，超出自动截断在行边界，并打印下一条续读命令。
- **零依赖**：只用 Python 3.8+ 标准库。
- **只读**：不修改源文件。

## 安装

### 方式一：装进智能体（当作 skill 用）

把仓库克隆到智能体的 skills 目录，目录名即 skill 名：

```bash
# Claude Code
git clone https://github.com/lx102911/text-reader.git ~/.claude/skills/text-reader

# 豆包 / Doubao 工作模式
git clone https://github.com/lx102911/text-reader.git \
  ~/.doubao/agent_mode/workspace/.user_skills/text-reader
```

之后对智能体说"读一下 report.txt 讲什么"或"在 app.log 里搜 ERROR"，它就会自己调用。

### 方式二：只当命令行工具

```bash
git clone https://github.com/lx102911/text-reader.git
python3 text-reader/scripts/reader.py 你的文件.txt
```

## 快速上手

```bash
# 先摸清规模：多少行、什么编码、多少中文字
python3 scripts/reader.py news.txt --stat

# 看结构，挑出要读的章节
python3 scripts/reader.py news.txt --outline

# 精确读第 101-150 行
python3 scripts/reader.py news.txt --start 101 --count 50

# 分页翻，每页 80 行
python3 scripts/reader.py news.txt --page 2 --page-size 80

# 看日志最后 30 行
python3 scripts/reader.py app.log --start -30

# 搜关键词，带 3 行上下文
python3 scripts/reader.py app.log --search "ERROR" --context 3

# 输出 JSON 给程序用
python3 scripts/reader.py news.txt --page 1 --page-size 50 --json
```

实际输出长这样（`·` 开头的行是元信息，走 stderr）：

```
   1  # 计算机系统导论 第一章 概述
   2
   3  计算机系统由硬件和软件组成。
   4  本章将介绍 CPU、内存、I/O 设备的基本工作原理。
· 编码 utf-8，共 408 行，本次显示第 1-4 行
· 后面还有 404 行，继续请用：--start 5
```

## 参数

| 参数 | 说明 |
| --- | --- |
| `path` | 文件路径，`-` 表示从标准输入读 |
| `-n, --numbered` | 显示行号（默认开） |
| `--no-number` | 关闭行号 |
| `--start N` | 起始行（1-based），负数表示从末尾倒数 |
| `--count N` | 读取行数，默认读到末尾 |
| `--page N` / `--page-size S` | 按页读取，优先级高于 `--start` |
| `--max-chars N` | 单次输出字符上限，默认 8000，`0` 为不限制 |
| `--stat` | 只输出统计信息 |
| `--outline` | 输出大纲：Markdown 标题，无标题时退回章节行 |
| `--search PAT` | 检索，默认按正则，`--fixed` 改为字面匹配 |
| `--context N` | 检索上下文行数，默认 2 |
| `--ignore-case` | 检索忽略大小写 |
| `--limit N` | 最多返回多少条匹配，默认 50 |
| `--encoding ENC` | 强制指定编码，跳过自动探测 |
| `--json` | 结构化输出 |
| `--out FILE` | 结果写入文件而非打印 |

## 输出约定

- **stdout** 只有文件内容本体，可以安全地管道给 `grep`、`less` 或别的程序。
- **stderr** 是元信息：识别到的编码、总行数、本次显示范围、剩余行数、续读命令。
- **退出码**：`0` 成功；`1` 无匹配 / 起始行越界；`2` 输入有误（不存在、是目录、是二进制、正则非法）。因此可以用 `if reader.py f.txt --search x; then ...` 判断。

`--json` 的字段：

```json
{
  "path": "/abs/path/news.txt",
  "encoding": "utf-8",
  "total_lines": 408,
  "start_line": 101,
  "end_line": 150,
  "truncated": false,
  "text": "101  ..."
}
```

检索模式额外返回 `matches`（每条含 `line_no`、`text`、`before`、`after`）与 `match_count`；`--stat` 模式返回 `stat` 对象。

## 实现要点

1. **编码探测**分三步：先看 BOM（最可靠）；再判断是否含 NUL 字节——含的话用"奇数位/偶数位零字节比例"区分 UTF-16-LE / BE 与真二进制；最后按 UTF-8 → GB18030 → Big5 → Shift-JIS → Latin-1 顺序试解码。
2. **采样截断容错**：从文件头取 64 KB 做探测，若正好切在多字节字符中间会解码失败，因此失败时回退去掉末尾 1~4 字节重试，避免误判。
3. **流式**：`count_lines`、`slice_lines`、`search_lines` 都是逐行迭代，不 `read()` 整个文件。
4. **截断止损**：先渲染再按字符数截断，且尽量停在换行处，行号范围按实际输出重算。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

覆盖：UTF-8 / GBK / BOM / UTF-16 无 BOM 识别、分页与负索引、检索上下文、JSON 结构、二进制与缺失文件的错误路径。24 个用例，全部通过，不需要任何第三方依赖。

## 目录结构

```
text-reader/
├── SKILL.md              # 给智能体看的说明书（触发条件 + 用法）
├── README.md             # 给人看的说明
├── agents/               # 不同平台的显示名配置
├── scripts/reader.py     # 核心实现
├── tests/                # 单元测试
└── examples/             # 示例文本
```

## License

MIT
