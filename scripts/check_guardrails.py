#!/usr/bin/env python3
"""项目门禁：按 rules.toml 跑检查，零依赖（tomllib 需 Python 3.11+）。

用法：
    python guard.py [--root .] [--rules rules.toml] [--id 规则id] [--quiet] [--external]

规则类型：
    pattern  逐行正则
    max_lines 文件行数上限
    refs     反引号里的相对路径必须存在
    phrases  禁用短语（子串）

severity = "error"（默认，退出码 1）或 "warn"（只报不阻断）。
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    print("需要 Python 3.11+（tomllib）", file=sys.stderr)
    raise SystemExit(2)

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__", ".pytest_cache"}
MAX_BYTES = 1_000_000
REF_RE = re.compile(r"`([^`\n]{2,120})`")
SKIP_REF_PREFIX = ("http://", "https://", "mailto:", "ftp://")


def load_rules(path: Path) -> list[dict]:
    with path.open("rb") as f:
        data = tomllib.load(f)
    rules = data.get("rules", [])
    for r in rules:
        for key in ("id", "paths", "message"):
            if key not in r:
                raise SystemExit(f"规则 {r.get('id', '?')} 缺字段：{key}")
        r.setdefault("type", "pattern")
        r.setdefault("severity", "error")
        if r["severity"] not in ("error", "warn"):
            raise SystemExit(f"规则 {r['id']} 的 severity 只能是 error 或 warn")
        if r["type"] == "pattern":
            if "pattern" not in r:
                raise SystemExit(f"规则 {r['id']} 缺 pattern")
            try:
                r["_re"] = re.compile(r["pattern"])
            except re.error as e:
                raise SystemExit(f"规则 {r['id']} 正则错误：{e}")
        elif r["type"] == "max_lines":
            if "max_lines" not in r:
                raise SystemExit(f"规则 {r['id']} 缺 max_lines")
        elif r["type"] == "refs":
            pass
        elif r["type"] == "phrases":
            if not r.get("phrases"):
                raise SystemExit(f"规则 {r['id']} 缺 phrases")
        else:
            raise SystemExit(f"规则 {r['id']} 类型未知：{r['type']}")
    return rules


def path_matches(rel: str, patterns: list[str]) -> bool:
    for p in patterns:
        if fnmatch.fnmatch(rel, p):
            return True
        if p.startswith("**/") and fnmatch.fnmatch(rel, p[3:]):
            return True
    return False


def iter_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            p = Path(dirpath) / name
            try:
                if p.stat().st_size > MAX_BYTES:
                    continue
            except OSError:
                continue
            yield p


REF_EXTS = (".md", ".py", ".toml", ".json", ".yaml", ".yml", ".sh", ".ps1", ".txt", ".docx", ".xlsx", ".cfg", ".ini")


def check_refs(text: str, root: Path, file_dir: Path) -> list[tuple[int, str]]:
    bad = []
    for no, line in enumerate(text.splitlines(), start=1):
        for m in REF_RE.finditer(line):
            token = m.group(1).strip()
            if not token or token.startswith(SKIP_REF_PREFIX):
                continue
            if any(c in token for c in " <>*?|"):
                continue
            token = token.split("#", 1)[0].split(":", 1)[0]
            if not token or len(token) < 3:
                continue
            lower = token.lower()
            if "/" not in token and not lower.endswith(REF_EXTS):
                continue
            if (root / token).exists() or (file_dir / token).exists():
                continue
            bad.append((no, token))
    return bad


def run_external(root: Path) -> int:
    cmd = None
    for name in ("agent-rules-lint",):
        exe = shutil.which(name)
        if exe:
            cmd = [exe, str(root), "--warnings-as-errors"]
            break
    if cmd is None:
        uvx = shutil.which("uvx")
        if uvx:
            cmd = [uvx, "agent-rules-lint", str(root), "--warnings-as-errors"]
    if cmd is None:
        print("提示：没找到 agent-rules-lint 或 uvx，跳过外部检查", file=sys.stderr)
        return 0
    print(f"$ {' '.join(cmd)}")
    try:
        proc = subprocess.run(cmd, cwd=root, text=True)
        return proc.returncode
    except OSError as e:
        print(f"外部检查启动失败：{e}", file=sys.stderr)
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--rules", default="rules.toml")
    ap.add_argument("--id", default=None)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--external", action="store_true")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    rules_path = Path(args.rules)
    if not rules_path.is_absolute():
        rules_path = root / rules_path if (root / rules_path).exists() else rules_path
    if not rules_path.exists():
        print(f"找不到规则文件 {rules_path}", file=sys.stderr)
        return 2

    rules = load_rules(rules_path)
    if args.id:
        rules = [r for r in rules if r["id"] == args.id]
    if not rules:
        print("没有可执行的规则", file=sys.stderr)
        return 2

    violations: list[tuple[dict, Path, int, str]] = []

    for f in iter_files(root):
        rel = f.relative_to(root).as_posix()
        active = [r for r in rules if path_matches(rel, r["paths"]) or path_matches(f.name, r["paths"])]
        if not active:
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for r in active:
            if any(fnmatch.fnmatch(rel, ex) for ex in r.get("exclude", [])):
                continue
            if r["type"] == "max_lines":
                n = len(text.splitlines())
                if n > int(r["max_lines"]):
                    violations.append((r, f, n, f"{n} 行，上限 {r['max_lines']}"))
            elif r["type"] == "refs":
                for no, token in check_refs(text, root, f.parent):
                    violations.append((r, f, no, f"引用的路径不存在：{token}"))
            elif r["type"] == "phrases":
                for no, line in enumerate(text.splitlines(), start=1):
                    for ph in r["phrases"]:
                        if ph in line:
                            violations.append((r, f, no, f"{ph} | {line.strip()[:120]}"))
            else:
                for no, line in enumerate(text.splitlines(), start=1):
                    if r["_re"].search(line):
                        violations.append((r, f, no, line.strip()[:160]))

    errors = [v for v in violations if v[0]["severity"] == "error"]
    warnings = [v for v in violations if v[0]["severity"] == "warn"]

    for r, f, no, detail in errors + warnings:
        tag = "" if r["severity"] == "error" else "[warn] "
        print(f"{tag}{r['id']}: {f.relative_to(root).as_posix()}:{no}  {detail}")
        if not args.quiet:
            print(f"    ✗ {r['message']}")
            if r.get("fix"):
                print(f"    → {r['fix']}")

    external_rc = run_external(root) if args.external else 0

    if not errors and not warnings:
        print("通过：没有命中规则")
    else:
        print(f"\n{len(errors)} 处错误，{len(warnings)} 处提醒", file=sys.stderr)

    if errors or external_rc != 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
