import csv
import importlib.util
import io
import json
import py_compile
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

import engine


ROOT = Path(__file__).resolve().parents[1]


def legacy_audit_message(episodes, start, end):
    counts = Counter(episodes)
    expected = set(range(start, end + 1))

    def fmt(nums):
        return "、".join(map(str, sorted(nums))) or "无"

    return (
        f"参与核对 {len(episodes)} 条\n"
        f"缺集：{fmt(expected - counts.keys())}\n"
        f"重集：{fmt(n for n in counts if n is not None and counts[n] > 1)}\n"
        f"范围外：{fmt(n for n in counts if n is not None and n not in expected)}\n"
        f"集号待确认：{counts[None]} 条"
    )


def write_draft(root, folder, name=None, filename="draft_content.json", meta=True, body="{}"):
    path = root / folder
    path.mkdir()
    (path / filename).write_text(body, encoding="utf-8")
    if meta and name is not None:
        (path / "draft_meta_info.json").write_text(
            json.dumps({"draft_name": name}, ensure_ascii=False), encoding="utf-8")
    return path


class EpisodeRules(unittest.TestCase):
    def test_episode_patterns(self):
        cases = {
            "第01集": 1,
            "第 12 话": 12,
            "剧名 第3集 成片": 3,
            "第2集·15": 2,
            "EP03": 3,
            "ep 004": 4,
            "名字·15": 15,
            "名字•7": 7,
            "8": 8,
            "封面": None,
            "第10000集": None,
            "10000": None,
            "EP": None,
        }
        for name, expected in cases.items():
            self.assertEqual(engine.episode(name), expected, name)

    def test_range_matches_console_rules(self):
        self.assertEqual(engine.parse_episode_range("47-60"), (47, 60))
        self.assertEqual(engine.parse_episode_range("47至60"), (47, 60))
        self.assertEqual(engine.parse_episode_range("47–60"), (47, 60))
        self.assertEqual(engine.parse_episode_range(" 1 - 2 "), (1, 2))
        self.assertEqual(engine.parse_episode_range("0-0"), (0, 0))
        for text in ("60-47", "1", "1-2-3", "", None, "a-b", "1~2", "10000-10001"):
            with self.assertRaises(ValueError):
                engine.parse_episode_range(text)

    def test_audit_text_matches_previous_console_wording(self):
        samples = [
            ([1, 1, 3, None, 9], 1, 4),
            ([], 1, 2),
            ([1, 2, 3], 1, 3),
            ([0, 0], 0, 1),
        ]
        for episodes, start, end in samples:
            report = engine.audit_episodes(episodes, start, end)
            self.assertEqual(engine.format_audit(report), legacy_audit_message(episodes, start, end))
            self.assertEqual(report["total"], len(episodes))


class ScanAndCli(unittest.TestCase):
    def test_scan_reads_names_and_skips_non_drafts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            named = write_draft(root, "uuid-b", "示例短剧 第02集")
            write_draft(root, "第04集", None, filename="draft_info.json", meta=False)
            write_draft(root, "broken-meta", None, meta=False)
            (root / "broken-meta" / "draft_meta_info.json").write_text("{", encoding="utf-8")
            nested = write_draft(root, "with-timelines", "示例短剧 第01集")
            (nested / "Timelines" / "tl1").mkdir(parents=True)
            (nested / "Timelines" / "tl1" / "draft_content.json").write_text("{}", encoding="utf-8")
            hidden = root / ".hidden"
            hidden.mkdir()
            (hidden / "draft_content.json").write_text("{}", encoding="utf-8")
            (root / "notes.txt").write_text("x", encoding="utf-8")
            (root / "empty-dir").mkdir()

            with patch.object(engine.subprocess, "run", side_effect=AssertionError("scan must not spawn")):
                rows = engine.scan(root)

            by_folder = {Path(folder).name: (name, number) for folder, name, number, _sig in rows}
            self.assertEqual(set(by_folder), {"uuid-b", "第04集", "broken-meta", "with-timelines"})
            self.assertEqual(by_folder["uuid-b"], ("示例短剧 第02集", 2))
            self.assertEqual(by_folder["第04集"], ("第04集", 4))
            self.assertEqual(by_folder["broken-meta"][0], "broken-meta")
            self.assertIsNone(by_folder["broken-meta"][1])
            self.assertTrue((named / "draft_content.json").is_file())

    def test_signature_changes_when_draft_bytes_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = write_draft(Path(tmp), "draft", "第01集", body="{}")
            before = engine.signature(folder)
            (folder / "draft_content.json").write_text('{"duration": 1}', encoding="utf-8")
            self.assertNotEqual(before, engine.signature(folder))

    def test_cli_reports_missing_and_duplicates_without_driving_jianying(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_draft(root, "a-one", "甲剧 第01集")
            write_draft(root, "b-one-again", "甲剧\t第01集")
            write_draft(root, "c-three", "甲剧 第03集")
            write_draft(root, "d-other", "乙剧 第02集")
            write_draft(root, "e-cover", "甲剧 封面", meta=True)
            with patch.object(engine, "probe_home", side_effect=AssertionError("probe")), \
                 patch.object(engine, "process", side_effect=AssertionError("process")), \
                 patch.object(engine.subprocess, "run", side_effect=AssertionError("run")):
                with redirect_stdout(io.StringIO()):
                    code = engine.main([str(root), "--range", "1-3", "--name", "甲剧"])
            self.assertEqual(code, 1)
            completed = self.run_cli(root, "--range", "1-3", "--name", "甲剧")
        self.assertEqual(completed.returncode, 1)
        lines = completed.stdout.splitlines()
        self.assertEqual(lines[0], "集号\t草稿名称\t目录")
        self.assertEqual(lines[1].split("\t")[0:2], ["1", "甲剧 第01集"])
        self.assertEqual(lines[2].split("\t")[0:2], ["1", "甲剧 第01集"])
        self.assertNotIn("\t", lines[2].split("\t")[1])
        self.assertEqual(lines[3].split("\t")[0:2], ["3", "甲剧 第03集"])
        self.assertEqual(lines[4].split("\t")[0:2], ["—", "甲剧 封面"])
        self.assertIn("扫描到 4 个草稿", lines)
        self.assertIn("缺集：2", completed.stdout)
        self.assertIn("重集：1", completed.stdout)
        self.assertIn("范围外：无", completed.stdout)
        self.assertIn("集号待确认：1 条", completed.stdout)
        self.assertNotIn("乙剧", completed.stdout)

    def test_cli_clean_range_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_draft(root, "ep1", "示例 EP01")
            write_draft(root, "ep2", "示例 第02集")
            write_draft(root, "ep3", "示例·3")
            completed = self.run_cli(root, "--range", "1-3", "--name", "示例")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("缺集：无", completed.stdout)
        self.assertIn("重集：无", completed.stdout)
        self.assertIn("范围外：无", completed.stdout)
        self.assertIn("集号待确认：0 条", completed.stdout)

    def test_cli_list_only_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_draft(root, "only", "第01集")
            listed = self.run_cli(root)
            self.assertEqual(listed.returncode, 0)
            self.assertIn("扫描到 1 个草稿", listed.stdout)
            self.assertNotIn("参与核对", listed.stdout)
            bad_range = self.run_cli(root, "--range", "5-1")
            self.assertEqual(bad_range.returncode, 2)
            self.assertIn("请输入有效范围，例如 47-60", bad_range.stderr)
            self.assertNotIn("扫描到", bad_range.stdout)
        missing = self.run_cli(root / "missing-draft-root")
        self.assertEqual(missing.returncode, 2)
        self.assertIn("请提供存在的剪映草稿目录", missing.stderr)
        help_text = subprocess.run(
            [sys.executable, str(ROOT / "engine.py"), "--help"],
            capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(help_text.returncode, 0)
        self.assertIn("不启动剪映", help_text.stdout)
        bare = subprocess.run(
            [sys.executable, str(ROOT / "engine.py")],
            capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(bare.returncode, 2)

    def run_cli(self, root, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "engine.py"), str(root), *args],
            capture_output=True, text=True, encoding="utf-8", check=False)


class ExistingDeliveryBehavior(unittest.TestCase):
    def test_names_subtitles_manifest_and_bridge(self):
        self.assertEqual(engine.component(" 剧名 "), "剧名")
        self.assertEqual(engine.component("a/b"), "a_b")
        self.assertEqual(engine.component("CON"), "_CON")
        with self.assertRaises(ValueError):
            engine.component("   ")

        content = {
            "materials": {"texts": [{"id": "t1", "content": json.dumps({"text": "你好"}, ensure_ascii=False)}]},
            "tracks": [{
                "type": "text",
                "segments": [{"material_id": "t1", "target_timerange": {"start": 0, "duration": 1_500_000}}],
            }],
        }
        self.assertEqual(engine.subtitles(content), "1\n00:00:00,000 --> 00:00:01,500\n你好")

        command = engine.bridge_command()
        self.assertEqual(command[0], "powershell.exe")
        self.assertEqual(command[-1], str(ROOT / "render.ps1"))
        self.assertIn("-File", command)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = engine.database(root / "queue.sqlite")
            options = {"app": "JianyingPro.exe", "audio": True, "srt": False, "res": "", "fps": "", "timeout": 1200}
            engine.reserve(db, "folder", "sig", "示例 第01集", "示例", 1, str(root / "out"), options)
            engine.reserve(db, "folder", "sig", "示例 第01集", "示例", 1, str(root / "out"), options)
            db.commit()
            saved = db.execute("SELECT dest, status FROM tasks ORDER BY id").fetchall()
            self.assertTrue(saved[0]["dest"].endswith("第001集.mp4"))
            self.assertTrue(saved[1]["dest"].endswith("第001集_v2.mp4"))
            self.assertEqual([row["status"] for row in saved], ["待处理", "待处理"])
            target = root / "剧集交付清单.csv"
            engine.manifest(db, target, [1, 2])
            with target.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(rows[0], ["剧名", "集号", "草稿", "成片路径", "字幕路径", "秒数", "状态", "说明"])
            self.assertEqual(rows[1][0], "示例")
            self.assertEqual(rows[1][1], "1")
            self.assertEqual(rows[1][2], "示例 第01集")
            self.assertEqual(rows[1][6], "待处理")
            self.assertEqual(rows[1][4], "")
            db.close()

    def test_sources_compile(self):
        py_compile.compile(str(ROOT / "engine.py"), doraise=True)
        py_compile.compile(str(ROOT / "console.pyw"), doraise=True)
        source = (ROOT / "console.pyw").read_text(encoding="utf-8")
        self.assertIn("e.parse_episode_range(value)", source)
        self.assertIn("e.audit_episodes", source)
        self.assertIn("e.format_audit(report)", source)
        self.assertNotIn("from collections import Counter", source)


class ConsoleAudit(unittest.TestCase):
    def test_library_scan_and_audit_dialog(self):
        try:
            import tkinter as tk
            window = tk.Tk()
            window.withdraw()
        except Exception as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        state = Path(tempfile.mkdtemp(prefix="jy-state-"))
        drafts = Path(tempfile.mkdtemp(prefix="jy-drafts-"))
        (state / "settings.json").write_text(
            json.dumps({"root": str(state / "missing-drafts")}), encoding="utf-8")
        for folder, name in (("a", "甲剧 第01集"), ("b", "甲剧 第01集"), ("c", "甲剧 封面")):
            write_draft(drafts, folder, name)
        loader = SourceFileLoader("jy_console", str(ROOT / "console.pyw"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        console = importlib.util.module_from_spec(spec)
        loader.exec_module(console)
        app = console.Console(window, state)
        try:
            app.events.put(("scan", engine.scan(drafts)))
            app.poll()
            shown = [app.lib.item(iid, "values") for iid in app.lib.get_children()]
            self.assertEqual([row[1:3] for row in shown], [("1", "甲剧 第01集"), ("1", "甲剧 第01集"), ("—", "甲剧 封面")])
            app.checked = set(app.lib.get_children())
            with patch.object(console.simpledialog, "askstring", return_value="1-2"), \
                 patch.object(console.messagebox, "showinfo") as info:
                app.audit()
            self.assertEqual(info.call_args[0], (
                "集数核对",
                "参与核对 3 条\n缺集：2\n重集：1\n范围外：无\n集号待确认：1 条",
            ))
            with patch.object(console.simpledialog, "askstring", return_value=None), \
                 patch.object(console.messagebox, "showinfo") as cancelled:
                app.audit()
            self.assertEqual(cancelled.call_count, 0)
            with patch.object(console.simpledialog, "askstring", return_value="9-1"):
                with self.assertRaises(ValueError):
                    app.audit()
        finally:
            app.close()


if __name__ == "__main__":
    unittest.main()
