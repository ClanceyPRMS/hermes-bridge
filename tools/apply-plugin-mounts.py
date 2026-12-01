#!/usr/bin/env python3
"""把插件挂进 Hermes 的 config.yaml —— 只加缺的，其余一个字节都不动。

为什么需要它：桥会同步 plugins/ 里的代码，但 config.yaml 故意不同步（两台机器的
模型/路径本来就该不同）。于是插件文件到了，config 里却没有挂载点——插件物理存在
却完全不工作。

这个脚本只做「补挂载点」这一件事：
  · plugins.enabled 加一行
  · platform_toolsets 下每个平台各加一行
  · 可选：tts.provider / web.search_backend / web.extract_backend

不重排格式、不丢注释、保留 CRLF。写之前一定先备份。

用法：
  python3 apply-plugin-mounts.py --config <config.yaml> --plugin deepseek-suite --dry-run
  python3 apply-plugin-mounts.py --config <config.yaml> --plugin deepseek-suite --apply

  # 顺带把语音/联网后端的 provider 也指向它
  python3 apply-plugin-mounts.py --config <...> --plugin deepseek-suite --voice --web --apply
"""
import argparse
import re
import shutil
import sys
import time
from pathlib import Path

SUBKEY = re.compile(r"^  ([A-Za-z0-9_]+):\s*$")
ITEM = re.compile(r"^    - +(.*?)\s*$")


def detect_nl(text):
    return "\r\n" if "\r\n" in text else "\n"


def strip_nl(line):
    return line.rstrip("\r\n")


def already(items, name):
    return any(i.strip() == name for i in items)


def add_plugin_enabled(lines, plugin):
    """plugins: → enabled: 列表里补一行"""
    out = []
    i, n = 0, len(lines)
    found_block = found_key = done = False
    while i < n:
        line = lines[i]
        if not found_block and re.match(r"^plugins:\s*$", strip_nl(line)):
            found_block = True
            out.append(line)
            i += 1
            continue
        if found_block and not found_key:
            s = strip_nl(line)
            if re.match(r"^  enabled:\s*\[\s*\]\s*$", s):
                # 空列表：展开成块列表
                out.append("  enabled:" + (detect_nl(line)))
                out.append("    - " + plugin + detect_nl(line))
                found_key = done = True
                i += 1
                continue
            if re.match(r"^  enabled:\s*$", s):
                found_key = True
                out.append(line)
                i += 1
                # 收集已经在这个列表里的项
                items = []
                while i < n and ITEM.match(strip_nl(lines[i])):
                    items.append(ITEM.match(strip_nl(lines[i])).group(1))
                    out.append(lines[i])
                    i += 1
                if not already(items, plugin):
                    out.append("    - " + plugin + detect_nl(line))
                    done = True
                continue
            if re.match(r"^\S", s):
                found_block = False   # 出了 plugins 块（顶层键才算出块）
        out.append(line)
        i += 1
    return out, done


def add_platform_toolsets(lines, plugin):
    """platform_toolsets: 下每个平台子键各补一行"""
    out = []
    i, n = 0, len(lines)
    touched = []
    while i < n:
        line = lines[i]
        if re.match(r"^platform_toolsets:\s*$", strip_nl(line)):
            nl = detect_nl(line)
            out.append(line)
            i += 1
            while i < n:
                m = SUBKEY.match(strip_nl(lines[i]))
                if not m:
                    break
                sub = m.group(1)
                out.append(lines[i])
                i += 1
                # 收集这个子键的列表项（允许中间夹注释/空行）
                items, buf = [], []
                while i < n:
                    s = strip_nl(lines[i])
                    if ITEM.match(s):
                        items.append(ITEM.match(s).group(1))
                        out.extend(buf)
                        buf = []
                        out.append(lines[i])
                        i += 1
                        continue
                    if re.match(r"^\s*(#|$)", s):
                        j, tmp = i, []
                        while j < n and re.match(r"^\s*(#|$)", strip_nl(lines[j])):
                            tmp.append(lines[j])
                            j += 1
                        if j < n and ITEM.match(strip_nl(lines[j])):
                            buf = tmp          # 注释后面还有列表项：留着
                            i = j
                            continue
                        break                  # 真的结束了
                    break
                if not already(items, plugin):
                    out.append("    - " + plugin + nl)
                    touched.append(sub)
                out.extend(buf)
            continue
        out.append(line)
        i += 1
    return out, touched


def add_scalar(lines, block, key, value):
    """block: → key: value（没有才加；block 整个不存在时追加到文件末尾）"""
    nl = "\r\n" if any("\r\n" in l for l in lines) else "\n"
    for idx, line in enumerate(lines):
        if not re.match(rf"^{block}:\s*$", strip_nl(line)):
            continue
        j = idx + 1
        while j < len(lines):
            s = strip_nl(lines[j])
            if not (re.match(r"^  \S", s) or s.strip() == ""):
                break
            if re.match(rf"^  {key}:\s*", s):
                return lines, False          # 已有，不动
            j += 1
        return lines[:idx + 1] + [f"  {key}: {value}{nl}"] + lines[idx + 1:], True
    out = list(lines)
    if out and not out[-1].endswith(("\n", "\r\n")):
        out[-1] += nl
    return out + [f"{block}:{nl}", f"  {key}: {value}{nl}"], True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True, help="config.yaml 路径")
    ap.add_argument("--plugin", required=True, help="插件名，例如 deepseek-suite")
    ap.add_argument("--voice", action="store_true", help="同时把 tts.provider 指向它")
    ap.add_argument("--web", action="store_true", help="同时把 web.search/extract_backend 指向它")
    ap.add_argument("--apply", action="store_true", help="真写盘（默认只报告）")
    ap.add_argument("--dry-run", action="store_true", help="显式表示只看不改（默认就是这个行为）")
    args = ap.parse_args()

    p = Path(args.config).expanduser()
    if not p.exists():
        sys.exit(f"找不到 {p}")
    raw = p.read_bytes()
    text = raw.decode("utf-8")
    nl = detect_nl(text)
    lines = text.splitlines(keepends=True)

    log = []

    lines, done = add_plugin_enabled(lines, args.plugin)
    log.append(("plugins.enabled", done))

    lines, touched = add_platform_toolsets(lines, args.plugin)
    log.append((f"platform_toolsets（{len(touched)} 个平台）", bool(touched)))

    if args.voice:
        lines, d = add_scalar(lines, "tts", "provider", "deepseek")
        log.append(("tts.provider", d))
    if args.web:
        lines, d = add_scalar(lines, "web", "search_backend", "deepseek")
        log.append(("web.search_backend", d))
        lines, d = add_scalar(lines, "web", "extract_backend", "deepseek")
        log.append(("web.extract_backend", d))

    new_text = "".join(lines)

    print(f"config : {p}  （{len(text)} 字节 → {len(new_text)} 字节，换行 {'CRLF' if nl == chr(13)+chr(10) else 'LF'}）")
    for what, changed in log:
        print(f"  {'+' if changed else '='} {what}{'' if changed else '（已有，不动）'}")

    if new_text == text:
        print("\n没有任何改动。")
        return 0

    # 语法自检：能解析才算成功。Hermes 的 venv 装的是 ruamel.yaml，不是 PyYAML。
    ok = None
    loader = None
    try:
        import yaml as _pyyaml
        loader = lambda t: _pyyaml.safe_load(t)
    except ImportError:
        try:
            from ruamel.yaml import YAML as _RYAML
            loader = lambda t: _RYAML(typ="safe").load(t)
        except ImportError:
            loader = None
    if loader is None:
        print("\n（没装 PyYAML/ruamel.yaml，跳过解析自检）")
    else:
        try:
            d = loader(new_text)
            enabled = (d.get("plugins") or {}).get("enabled") or []
            ok = args.plugin in enabled
            print(f"\n自检：YAML 解析通过；plugins.enabled 含 {args.plugin} = {ok}")
            pt = d.get("platform_toolsets") or {}
            miss = [k for k, v in pt.items() if isinstance(v, list) and args.plugin not in v]
            if miss:
                print(f"  ! 这些平台仍缺 {args.plugin}：{miss}")
        except Exception as e:
            sys.exit(f"\n! 生成的 YAML 解析失败，没有写盘：{e}")

    if not args.apply:
        print("\n[dry-run] 什么都没写。加 --apply 真改。")
        return 0

    ts = time.strftime("%Y%m%dT%H%M%S")
    bak = p.with_name(f"{p.name}.bak-before-{args.plugin}-{ts}")
    shutil.copy2(p, bak)
    p.write_text(new_text, encoding="utf-8", newline="") if False else p.write_bytes(new_text.encode("utf-8"))
    print(f"\n已备份 → {bak.name}")
    print(f"已写入 → {p}")
    print("重启 Hermes（或网关）后插件才会加载。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
