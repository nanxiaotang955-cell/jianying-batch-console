import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path


BASE = Path(__file__).resolve().parent
LOCAL_APP_DATA = Path(os.getenv("LOCALAPPDATA", str(Path.home())))
DEFAULT_ROOT = LOCAL_APP_DATA / "JianyingPro" / "User Data" / "Projects" / "com.lveditor.draft"
DEFAULT_APP = LOCAL_APP_DATA / "JianyingPro" / "Apps" / "JianyingPro.exe"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class HomeUnavailable(RuntimeError):
    pass


def bridge_command():
    return ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
            "-File", str(BASE / "render.ps1")]


def probe_home():
    result = subprocess.run(bridge_command() + ["-Probe"], capture_output=True,
                            timeout=15, creationflags=HIDDEN)
    message = result.stderr if result.returncode else result.stdout
    return message.decode("utf-8", "replace").strip() or "未取得剪映窗口状态"


def read_json(path):
    try:
        with path.open("r", encoding="utf-8-sig") as f:
            value = json.load(f)
            return value if isinstance(value, dict) else {}
    except (UnicodeError, OSError, ValueError):
        return {}


def content_file(folder):
    for name in ("draft_content.json", "draft_info.json"):
        if (folder / name).is_file():
            return folder / name


def signature(folder):
    # Include timeline edits, including changes within nested timeline directories.
    values = []
    for name in ("draft_content.json", "draft_info.json", "draft_meta_info.json"):
        for p in [folder / name, *folder.glob("Timelines/*/" + name)]:
            if p.is_file():
                s = p.stat()
                values.append((str(p.relative_to(folder)), s.st_size, s.st_mtime_ns))
    return hashlib.sha256(repr(sorted(values)).encode()).hexdigest()


def episode(name):
    for regex in (r"第\s*(\d{1,4})\s*[集话]", r"(?i)\bEP\s*0*(\d{1,4})\b", r"[·•]\s*(\d{1,4})$", r"^(\d{1,4})$"):
        if m := re.search(regex, name):
            return int(m[1])


def parse_episode_range(text):
    match = re.fullmatch(r"\s*(\d{1,4})\s*[-至–]\s*(\d{1,4})\s*", text or "")
    if not match or int(match[1]) > int(match[2]):
        raise ValueError("请输入有效范围，例如 47-60")
    return int(match[1]), int(match[2])


def audit_episodes(episodes, start, end):
    counts = Counter(episodes)
    known = {number for number in counts if number is not None}
    expected = set(range(start, end + 1))
    return {
        "total": sum(counts.values()),
        "missing": sorted(expected - known),
        "duplicates": sorted(number for number in known if counts[number] > 1),
        "outside": sorted(number for number in known if number not in expected),
        "unconfirmed": counts[None],
    }


def format_audit(report):
    def show(numbers):
        return "、".join(str(number) for number in numbers) or "无"

    return (
        f"参与核对 {report['total']} 条\n"
        f"缺集：{show(report['missing'])}\n"
        f"重集：{show(report['duplicates'])}\n"
        f"范围外：{show(report['outside'])}\n"
        f"集号待确认：{report['unconfirmed']} 条"
    )


def audit_has_issues(report):
    return bool(report["missing"] or report["duplicates"] or report["outside"] or report["unconfirmed"])


def scan(root):
    result = []
    for f in sorted(root.iterdir()):
        if f.name.startswith(".") or not f.is_dir() or not content_file(f):
            continue
        meta = read_json(f / "draft_meta_info.json")
        name = str(meta.get("draft_name") or f.name)
        result.append((str(f), name, episode(name), signature(f)))
    return result


def component(value):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value.strip()).strip(" .")[:80].rstrip(" .")
    if not value:
        raise ValueError("请填写剧名或交付名称")
    if re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", value):
        value = "_" + value
    return value


def subtitles(content):
    materials = {t.get("id"): t for t in content.get("materials", {}).get("texts", [])}
    rows = []
    tracks = content.get("tracks", [])
    for track in tracks:
        if track.get("type") != "text":
            continue
        for seg in track.get("segments", []):
            obj = materials.get(seg.get("material_id"), {})
            raw = obj.get("content", "")
            try:
                raw = json.loads(raw)["text"]
            except (TypeError, ValueError, KeyError):
                pass
            span = seg.get("target_timerange", {})
            if isinstance(raw, str) and raw.strip() and span.get("duration", 0) > 0:
                rows.append((span["start"], span["start"] + span["duration"], raw.strip()))
    def stamp(us):
        sec, ms = divmod(round(us / 1000), 1000)
        return f"{sec//3600:02}:{sec//60%60:02}:{sec%60:02},{ms:03}"
    return "\n\n".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{t}" for i,(a,b,t) in enumerate(sorted(rows), 1))


def ffmpeg(app):
    for p in [shutil.which("ffmpeg"), *sorted(Path(app).parent.glob("*/ffmpeg.exe"), reverse=True)]:
        if p and Path(p).is_file():
            return str(p)
    raise ValueError("未找到 FFmpeg，请选择剪映 Apps 目录下的启动程序，或将 ffmpeg 加入 PATH")


def verify(path, binary, expected_us, audio):
    result = subprocess.run([binary, "-nostdin", "-hide_banner", "-xerror", "-i", str(path),
                             "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-"],
                            capture_output=True, creationflags=HIDDEN, timeout=3600)
    log = result.stderr.decode("utf-8", "replace")
    if result.returncode or not re.search(r"frame=\s*[1-9]", log):
        raise ValueError("视频解码失败：" + log[-450:])
    match = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", log)
    if not match:
        raise ValueError("无法读取成片时长")
    seconds = int(match[1])*3600 + int(match[2])*60 + float(match[3])
    if expected_us and abs(seconds - expected_us / 1e6) > 1:
        raise ValueError(f"时长不符：成片 {seconds:.2f} 秒，草稿 {expected_us / 1e6:.2f} 秒")
    if audio and not re.search(r"Stream #0:\d+[^\n]*Audio:", log):
        raise ValueError("成片缺少要求的音轨")
    return seconds


def database(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, folder TEXT, sig TEXT, title TEXT,
      series TEXT, ep INTEGER, dest TEXT UNIQUE, options TEXT, status TEXT, detail TEXT DEFAULT '',
      seconds REAL, imported TEXT);
    CREATE TABLE IF NOT EXISTS mapping(folder TEXT PRIMARY KEY, ep INTEGER);
    """)
    return db


def reserve(db, folder, sig, title, series, ep, output, options, imported=""):
    destdir = Path(output) / component(series)
    stem = f"第{ep:03}集" if ep is not None else component(title)
    version = 1
    while True:
        name = stem if version == 1 else f"{stem}_v{version}"
        dest = destdir / (name + ".mp4")
        if not dest.exists() and not dest.with_suffix(".srt").exists() and not db.execute("SELECT 1 FROM tasks WHERE dest=?", (str(dest),)).fetchone():
            break
        version += 1
    db.execute("INSERT INTO tasks(folder,sig,title,series,ep,dest,options,status,imported) VALUES(?,?,?,?,?,?,?,?,?)",
               (folder,sig,title,series,ep,str(dest),json.dumps(options,ensure_ascii=False),"待处理",str(imported)))


def process(task):
    folder = Path(task["folder"])
    if signature(folder) != task["sig"]:
        raise ValueError("排队后草稿已修改，请重新加入队列")
    opts = json.loads(task["options"])
    binary = ffmpeg(opts["app"])
    dest = Path(task["dest"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    multi = (folder / "Timelines").is_dir() and sum(p.is_dir() for p in (folder / "Timelines").iterdir()) > 1
    if multi and not task["imported"]:
        raise ValueError("检测到多时间线，请在剪映选中所需时间线导出，再使用导入已有 MP4")
    content = {} if multi else read_json(content_file(folder))
    subtitle = subtitles(content) if opts["srt"] else ""
    if opts["srt"] and not subtitle:
        raise ValueError("未读到文本轨，请关闭 SRT 选项或使用可读文本草稿")
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".render-") as tmp:
        video = Path(tmp) / "render.mp4"
        if task["imported"]:
            shutil.copyfile(task["imported"], video)
        else:
            env = dict(os.environ, JY_TITLE=task["title"], JY_DEST=str(video),
                       JY_APP=opts["app"], JY_RES=opts["res"], JY_FPS=opts["fps"])
            run = subprocess.run(bridge_command(),
                                 env=env,capture_output=True,timeout=opts["timeout"],creationflags=HIDDEN)
            if run.returncode == 20:
                raise HomeUnavailable(run.stderr.decode("utf-8","replace").strip())
            if run.returncode:
                raise ValueError(run.stderr.decode("utf-8","replace").strip()[-900:] or "剪映未完成导出")
        seconds = verify(video, binary, content.get("duration",0), opts["audio"])
        if signature(folder) != task["sig"]:
            raise ValueError("处理期间草稿已修改，请重新加入队列")
        srt_path = dest.with_suffix(".srt")
        if dest.exists() or srt_path.exists():
            raise ValueError("交付文件名已被占用，请重新加入队列")
        made_srt = False
        try:
            if subtitle:
                staged = Path(tmp) / "sub.srt"
                staged.write_text(subtitle+"\n", encoding="utf-8-sig")
                staged.rename(srt_path)
                made_srt = True
            video.rename(dest)  # Windows refuses to replace an existing destination.
        except Exception:
            if made_srt:
                srt_path.unlink(missing_ok=True)
            raise
    return seconds


def manifest(db, target, ids):
    with open(target,"w",newline="",encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["剧名","集号","草稿","成片路径","字幕路径","秒数","状态","说明"])
        for ident in ids:
            t = db.execute("SELECT * FROM tasks WHERE id=?", (ident,)).fetchone()
            p = Path(t["dest"])
            srt = p.with_suffix(".srt")
            writer.writerow([t["series"],t["ep"],t["title"],p,srt if srt.exists() else "",t["seconds"],t["status"],t["detail"]])


def _cell(value):
    return str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="engine.py",
        description="扫描剪映草稿目录并核对集数。只读取草稿名称，不启动剪映，不点击界面，不导出成片。",
        epilog=(
            "示例：py -3 engine.py \"草稿目录\" --range 1-12 --name 剧名\n"
            "不加 --range 时只列出扫描结果，退出码为 0。\n"
            "核对通过时退出码为 0。存在缺集、重集、范围外集号或无法识别的集号时退出码为 1。\n"
            "目录或范围无效时退出码为 2。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("root", help="剪映草稿根目录（每个草稿一个子文件夹）")
    parser.add_argument("--range", dest="span", help="预计交付的集号范围，例如 1-12、47-60 或 47至60")
    parser.add_argument("--name", default="", help="只保留草稿名称中包含这段文字的条目")
    args = parser.parse_args(argv)
    span = None
    if args.span:
        try:
            span = parse_episode_range(args.span)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    root = Path(args.root)
    if not root.is_dir():
        print("请提供存在的剪映草稿目录", file=sys.stderr)
        return 2
    try:
        rows = scan(root)
    except OSError as exc:
        print(f"扫描失败：{exc}", file=sys.stderr)
        return 2
    needle = args.name.casefold()
    if needle:
        rows = [row for row in rows if needle in row[1].casefold()]
    print("集号\t草稿名称\t目录")
    for folder, name, number, _signature in rows:
        shown = "—" if number is None else str(number)
        print(f"{shown}\t{_cell(name)}\t{_cell(folder)}")
    print(f"扫描到 {len(rows)} 个草稿")
    if span is None:
        return 0
    report = audit_episodes([row[2] for row in rows], span[0], span[1])
    print(format_audit(report))
    return 1 if audit_has_issues(report) else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            pass
    sys.exit(main())


