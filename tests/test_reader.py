#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""text-reader 的单元测试。只依赖标准库，直接运行：

    python3 -m unittest discover -s tests -v
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "reader.py")

sys.path.insert(0, os.path.join(ROOT, "scripts"))
import reader  # noqa: E402


def run(*args, **kwargs):
    """以子进程方式调用 CLI，返回 (退出码, stdout, stderr)。"""
    proc = subprocess.run(
        [sys.executable, SCRIPT, *args],
        capture_output=True, text=True, encoding="utf-8", **kwargs
    )
    return proc.returncode, proc.stdout, proc.stderr


class BaseCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = cls.tmp.name

        cls.md = os.path.join(cls.dir, "doc.md")
        with open(cls.md, "w", encoding="utf-8") as fh:
            fh.write("# 标题一\n\n正文第一段。\n## 小节 A\nalpha 关键句 one\n")
            fh.write("".join(f"第 {i} 行 filler\n" for i in range(1, 201)))
            fh.write("结尾含 关键句 two\n")

        cls.gbk = os.path.join(cls.dir, "gbk.txt")
        with open(cls.gbk, "w", encoding="gbk") as fh:
            fh.write("中文 GBK 文件\n第二行内容\n")

        cls.bom = os.path.join(cls.dir, "bom.txt")
        with open(cls.bom, "w", encoding="utf-8-sig") as fh:
            fh.write("带 BOM\n第二行\n")

        cls.u16 = os.path.join(cls.dir, "u16.txt")
        with open(cls.u16, "wb") as fh:
            fh.write("UTF-16 无 BOM 测试\n第二行\n".encode("utf-16-le"))

        cls.binary = os.path.join(cls.dir, "bin.dat")
        with open(cls.binary, "wb") as fh:
            fh.write(b"\x00\x01\x02binary" * 200)

        cls.empty = os.path.join(cls.dir, "empty.txt")
        open(cls.empty, "w").close()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()


class TestEncoding(BaseCase):
    def test_utf8(self):
        enc, bom, text = reader.detect_encoding(self.md)
        self.assertEqual(enc, "utf-8")
        self.assertFalse(bom)
        self.assertIn("标题一", text)

    def test_gbk(self):
        enc, _, text = reader.detect_encoding(self.gbk)
        self.assertIn(enc, ("gb18030", "gbk"))
        self.assertIn("中文 GBK 文件", text)

    def test_bom(self):
        enc, bom, text = reader.detect_encoding(self.bom)
        self.assertEqual(enc, "utf-8-sig")
        self.assertTrue(bom)
        self.assertTrue(text.startswith("带 BOM"))

    def test_utf16_without_bom(self):
        enc, bom, text = reader.detect_encoding(self.u16)
        self.assertEqual(enc, "utf-16-le")
        self.assertFalse(bom)
        self.assertIn("UTF-16", text)

    def test_binary_rejected(self):
        with self.assertRaises(reader.ReadError):
            reader.detect_encoding(self.binary)


class TestReading(BaseCase):
    def test_read_head(self):
        code, out, err = run(self.md)
        self.assertEqual(code, 0)
        self.assertIn("标题一", out)
        self.assertIn("utf-8", err)

    def test_start_count(self):
        code, out, _ = run(self.md, "--start", "5", "--count", "3")
        self.assertEqual(code, 0)
        lines = out.strip().split("\n")
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].strip().startswith("5"))

    def test_negative_start(self):
        code, out, _ = run(self.md, "--start", "-2")
        self.assertEqual(code, 0)
        self.assertIn("关键句 two", out)

    def test_no_number(self):
        code, out, _ = run(self.bom, "--no-number")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("带 BOM"))

    def test_page(self):
        code, out, _ = run(self.md, "--page", "2", "--page-size", "10")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.strip().split("\n")), 10)

    def test_truncation_reports_continue_hint(self):
        code, out, err = run(self.md, "--max-chars", "80")
        self.assertEqual(code, 0)
        self.assertLessEqual(len(out), 80)
        self.assertIn("--start", err)

    def test_start_beyond_end(self):
        code, out, err = run(self.md, "--start", "99999")
        self.assertEqual(code, 1)
        self.assertIn("超出", err)

    def test_empty_file(self):
        code, _, err = run(self.empty)
        self.assertEqual(code, 0)
        self.assertIn("空的", err)


class TestStatAndOutline(BaseCase):
    def test_stat(self):
        code, out, _ = run(self.md, "--stat")
        self.assertEqual(code, 0)
        self.assertIn("行数", out)
        self.assertIn("编码", out)

    def test_stat_json(self):
        code, out, _ = run(self.md, "--stat", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["encoding"], "utf-8")
        self.assertGreater(data["stat"]["lines"], 200)

    def test_outline_uses_markdown_headings(self):
        code, out, _ = run(self.md, "--outline")
        self.assertEqual(code, 0)
        self.assertIn("标题一", out)
        self.assertIn("小节 A", out)
        # 正文的 "第 N 行 filler" 不应被当成大纲条目
        self.assertNotIn("filler", out)


class TestSearch(BaseCase):
    def test_search_with_context(self):
        code, out, err = run(self.md, "--search", "关键句", "--context", "1")
        self.assertEqual(code, 0)
        self.assertIn("关键句 one", out)
        self.assertIn("关键句 two", out)
        self.assertIn("命中 2 处", err)

    def test_search_json(self):
        code, out, _ = run(self.md, "--search", "关键句", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["match_count"], 2)
        self.assertEqual(data["matches"][0]["text"], "alpha 关键句 one")

    def test_search_no_match(self):
        code, _, err = run(self.md, "--search", "不存在的词")
        self.assertEqual(code, 1)
        self.assertIn("没有找到", err)

    def test_search_fixed_mode(self):
        code, _, _ = run(self.md, "--search", "a.p", "--fixed")
        self.assertEqual(code, 1)  # 字面匹配不该命中 "alpha"

    def test_bad_regex(self):
        code, _, err = run(self.md, "--search", "[")
        self.assertEqual(code, 2)
        self.assertIn("正则", err)


class TestErrors(BaseCase):
    def test_missing_file(self):
        code, _, err = run(os.path.join(self.dir, "nope.txt"))
        self.assertEqual(code, 2)
        self.assertIn("不存在", err)

    def test_directory(self):
        code, _, err = run(self.dir)
        self.assertEqual(code, 2)
        self.assertIn("目录", err)

    def test_binary_file(self):
        code, _, err = run(self.binary)
        self.assertEqual(code, 2)
        self.assertIn("二进制", err)


if __name__ == "__main__":
    unittest.main()
