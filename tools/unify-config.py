#!/usr/bin/env python3
"""把两台机器的 config.yaml 收敛到同一份「已知良态」，不碰其它任何东西。

为什么需要它：config.yaml 故意不过桥（路径、密钥、机器特性本来就该不同），
于是两边会慢慢长出无关紧要却让人困惑的差异——模型别名少一条、语音识别语言不同、
新手提示一边关一边没关。这些不是「机器特性」，是应该一致的个人偏好。

做法：ruamel 的 round-trip 模式改值，保留注释、顺序、引号；写完按原换行（CRLF/LF）落盘；
写前备份，写后用同一套解析器自检，并把 diff 打出来让人看一眼。

用法：
  python3 tools/unify-config.py --config <config.yaml> --dry-run
  python3 tools/unify-config.py --config <config.yaml> --apply
"""
import argparse
import difflib
import shutil
import sys
import time
from pathlib import Path

try:
    from ruamel.yaml import YAML
except ImportError:
    sys.exit("需要 ruamel.yaml（Hermes 自带的 venv 里有）")

# ── 期望的共享状态。只放「两边都应该长这样」的键；
#    路径、密钥、模型默认值、_config_version 一律不进这里。
TARGET = [
    ("model.aliases.grok", "xai-oauth/grok-4.7"),
    ("stt.language", ""),            # 空 = 让 STT 自动判语言（中/俄都用得上）
    ("stt.provider", "deepseek"),
    ("tts.provider", "deepseek"),
    ("display.in_app_tips", False),  # 新手提示：关
    ("display.in_app_tours", False), # 新手导览：关
]


def get_path(data, dotted):
    cur = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None, False
        cur = cur[part]
    return cur, True


def set_path(data, dotted, value):
    parts = dotted.split(".")
    cur = data
    for part in parts[:-1]:
        if part not in cur or cur[part] is None:
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = value


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--apply", action="store_true", help="真写盘（默认只看）")
    ap.add_argument("--dry-run", action="store_true", help="显式表示只看不改（默认行为）")
    args = ap.parse_args()

    p = Path(args.config).expanduser()
    if not p.exists():
        sys.exit(f"找不到 {p}")
    # newline="" 必须写上：默认的 universal newlines 会把 CRLF 折成 LF，
    # 于是既判错换行、又会在写回时把 Windows 的 CRLF 弄丢。
    with p.open(encoding="utf-8", newline="") as fh:
        orig = fh.read()
    nl = "\r\n" if "\r\n" in orig else "\n"

    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)   # Hermes 用 4 空格缩进列表

    with p.open(encoding="utf-8", newline="") as f:
        data = y.load(f)
    if not isinstance(data, dict):
        sys.exit(f"{p} 不是一个 YAML 映射，不动它")

    changes = []
    for dotted, want in TARGET:
        have, exists = get_path(data, dotted)
        if exists and have == want:
            continue
        set_path(data, dotted, want)
        changes.append(f"{dotted}: {have!r} → {want!r}" if exists else f"{dotted}: （缺）→ {want!r}")

    if not changes:
        print(f"{p.name}: 已是目标状态，无需改动。")
        return 0

    import io
    buf = io.StringIO()
    y.dump(data, buf)
    new = buf.getvalue()
    if nl == "\r\n":
        new = new.replace("\r\n", "\n").replace("\n", "\r\n")

    # 自检
    try:
        check = YAML(typ="safe").load(new)
        for dotted, want in TARGET:
            have, exists = get_path(check, dotted)
            if not exists or have != want:
                sys.exit(f"! 自检失败：{dotted} 写进去不是 {want!r}（得到 {have!r}），没写盘")
    except Exception as e:
        sys.exit(f"! 生成的 YAML 解析失败，没写盘：{e}")

    a = orig.replace("\r\n", "\n").splitlines(keepends=True)
    b = new.replace("\r\n", "\n").splitlines(keepends=True)
    diff = [l for l in difflib.unified_diff(a, b, "before", "after", n=1)]
    body = [l for l in diff if l.startswith(("+", "-")) and not l.startswith(("+++", "---"))]

    print(f"config : {p}")
    print(f"换行   : {'CRLF' if nl == chr(13)+chr(10) else 'LF'}  ({len(orig)} → {len(new)} 字节)")
    print(f"改动   : {len(changes)} 处 / diff {len(body)} 行")
    for c in changes:
        print(f"  + {c}")
    print()
    for line in diff:
        print("   ", line.rstrip("\n"))

    if not args.apply:
        print("\n[dry-run] 什么都没写。加 --apply 真改。")
        return 0

    ts = time.strftime("%Y%m%dT%H%M%S")
    bak = p.with_name(f"{p.name}.bak-unify-{ts}")
    shutil.copy2(p, bak)
    p.write_bytes(new.encode("utf-8"))
    print(f"\n已备份 → {bak.name}")
    print(f"已写入 → {p}")
    print("重启 Hermes / 网关后生效（display.* 与 stt.* 都是启动时读的）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
