#!/usr/bin/env python3
"""tkit - keeps Claude Code sessions lean in Python projects.

Part of utilities.toolkit.token (https://github.com/kleinnconrad/utilities.toolkit.token). Installed into a project
at .claude/tkit/tkit.py, configured by .claude/tkit.toml. Standard library only, Python 3.11+.

What it does, in the order of this file:
  1. setup      root, config, profile plugins (.claude/tkit/profiles/<name>.py)
  2. index      what is in the files: AST for Python, headings for Markdown, keys for JSON (cached by mtime)
  3. look-up    map, outline, find, show, impact, info: answers that replace whole-file reads
  4. targets    run, status, log, wait, publish: builds/tests with summarised output, skipped when inputs are unchanged
  5. upkeep     doctor, coverage, init
  6. hooks      SessionStart (inject the map) and PreToolUse (read guards)

`tkit help` lists the commands.
"""
from __future__ import annotations

import ast
import bisect
import hashlib
import importlib.util
import json
import math
import os
import re
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11: hooks stay silent, the CLI says what is missing
    tomllib = None

VERSION = "1.0.0"
sys.dont_write_bytecode = True  # loading profile plugins must not leave __pycache__ folders in .claude/tkit


# ===================================================================================================== 1. setup
def _find_root() -> Path:
    env = os.environ.get("TKIT_ROOT")
    if env:
        return Path(env).resolve()
    here = Path(__file__).resolve()
    if here.parent.name == "tkit" and here.parent.parent.name == ".claude":
        return here.parents[2]
    cwd = Path.cwd().resolve()
    for d in (cwd, *cwd.parents):
        if (d / ".claude" / "tkit.toml").is_file():
            return d
    return cwd


ROOT = _find_root()
KIT = ROOT / ".claude" / "tkit"
CONFIG = ROOT / ".claude" / "tkit.toml"
CACHE = ROOT / ".claude" / "cache" / "tkit"

DEFAULTS: dict = {
    "profiles": [],
    "project": {
        "source_dirs": ["."],
        "doc_globs": ["*.md", "docs/**/*.md"],
        "ignore_dirs": [".git", ".hg", ".svn", ".venv", "venv", ".env", "env", "node_modules", "__pycache__", ".claude",
                        ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".nox", ".ipynb_checkpoints", "build",
                        "dist", "site-packages", "*.egg-info", "out", "out_*", "output", "outputs"],
        "artifact_globs": [],          # files that are never read raw (profiles fill this)
    },
    "guards": {
        "large_file_lines": 300,       # a full Read of a longer text file is refused once, with its outline
        "duplicate_reads": True,       # re-reading an unchanged file (same range) is refused once
        "artifacts": True,             # raw reads of artifact_globs are refused (small offset/limit reads pass)
        "direct_target_commands": True,  # running a target's command by hand is refused once: use `tkit run`
        "small_read_lines": 200,       # a Read with limit <= this always passes the artifact guard
    },
    "map": {"inject": True, "max_files": 45, "max_chars": 6000, "recent_commits": 5},
    "summary": {"patterns": [r"(?i)\b(error|exception|traceback|fail(ed|ure|s)?|warn(ing)?|assert\w*)\b"],
                "max_lines": 25, "tail_on_failure": 20},
    "targets": {},
}


def _merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _read_toml(path: Path) -> dict:
    if tomllib is None or not path.is_file():
        return {}
    with open(path, "rb") as f:
        return tomllib.load(f)


_CFG: dict | None = None


def config() -> dict:
    """Defaults < profile defaults (.claude/tkit/profiles/<p>.toml) < .claude/tkit.toml."""
    global _CFG
    if _CFG is None:
        proj = _read_toml(CONFIG)
        cfg = dict(DEFAULTS)
        for p in proj.get("profiles", []):
            cfg = _merge(cfg, _read_toml(KIT / "profiles" / f"{p}.toml"))
        cfg = _merge(cfg, proj)
        cfg["name"] = proj.get("name") or ROOT.name
        _CFG = cfg
    return _CFG


_PLUGINS: list | None = None


def plugins() -> list:
    """Profile plugins: .claude/tkit/profiles/<profile>.py with optional info(), normalize(), detect()."""
    global _PLUGINS
    if _PLUGINS is None:
        _PLUGINS = []
        for p in config().get("profiles", []):
            path = KIT / "profiles" / f"{p}.py"
            if path.is_file():
                spec = importlib.util.spec_from_file_location(f"tkit_profile_{p}", path)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                _PLUGINS.append(mod)
    return _PLUGINS


# ------------------------------------------------------------------------------------------------- small helpers
def rel(p: Path | str) -> str:
    p = Path(p)
    if not p.is_absolute():
        p = ROOT / p
    try:
        return p.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def tok(nbytes: int) -> str:
    """Rough token count of text: ~3.5 bytes per token for code and prose."""
    t = nbytes / 3.5
    return f"{t / 1000:.1f}k" if t >= 1000 else f"{t:.0f}"


def ago(ts: float | None) -> str:
    if not ts:
        return "never"
    s = time.time() - ts
    for unit, n in (("d", 86400), ("h", 3600), ("min", 60)):
        if s >= n:
            return f"{s / n:.0f} {unit} ago"
    return "just now"


def dur(s: float) -> str:
    return f"{int(s // 60)}m{int(s % 60):02d}s" if s >= 60 else f"{s:.1f}s"


def short(text: str, n: int = 110) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 3] + "..."


def sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


_GLOB_CACHE: dict = {}


def glob_re(pattern: str) -> re.Pattern:
    """Glob -> regex: `**/` any depth, `*` and `?` inside one path segment, case-insensitive."""
    if pattern not in _GLOB_CACHE:
        out, i = "", 0
        while i < len(pattern):
            if pattern.startswith("**/", i):
                out, i = out + "(?:.*/)?", i + 3
            elif pattern.startswith("**", i):
                out, i = out + ".*", i + 2
            elif pattern[i] == "*":
                out, i = out + "[^/]*", i + 1
            elif pattern[i] == "?":
                out, i = out + "[^/]", i + 1
            elif pattern[i] == "[" and "]" in pattern[i + 1:]:
                j = pattern.index("]", i + 1)
                out, i = out + pattern[i:j + 1], j + 1
            else:
                out, i = out + re.escape(pattern[i]), i + 1
        _GLOB_CACHE[pattern] = re.compile(out + r"\Z", re.I)
    return _GLOB_CACHE[pattern]


def path_matches(relpath: str, pattern: str) -> bool:
    target = relpath if "/" in pattern else relpath.rsplit("/", 1)[-1]
    return bool(glob_re(pattern).match(target))


def is_artifact(relpath: str) -> bool:
    return any(path_matches(relpath, g) for g in config()["project"]["artifact_globs"])


def _ignored_dir(name: str) -> bool:
    return any(glob_re(g).match(name) for g in config()["project"]["ignore_dirs"])


def walk(base: Path, suffixes: tuple) -> list[Path]:
    if base.is_file():
        return [base] if base.suffix in suffixes else []
    found = []
    for dp, dns, fns in os.walk(base):
        dns[:] = sorted(d for d in dns if not _ignored_dir(d))
        found += [Path(dp) / f for f in sorted(fns) if Path(f).suffix in suffixes]
    return found


def source_files() -> list[str]:
    seen = []
    for d in config()["project"]["source_dirs"]:
        for p in walk(ROOT / d, (".py",)):
            r = rel(p)
            if r not in seen:
                seen.append(r)
    return seen


def doc_files() -> list[str]:
    seen = []
    for g in config()["project"]["doc_globs"]:
        for p in sorted(ROOT.glob(g)):
            r = rel(p)
            if p.is_file() and r not in seen and not any(_ignored_dir(part) for part in r.split("/")[:-1]):
                seen.append(r)
    return seen


def git(*args: str) -> str:
    try:
        r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=8)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


# ===================================================================================================== 2. index
INDEX_VERSION = 3
SECTION_RE = re.compile(r"^#\s*(?:%%|[-=*#~_]{4,})\s*(.*?)\s*[-=*#~_]*\s*$")


def _first_sentence(doc: str) -> str:
    para = " ".join(doc.strip().split("\n\n")[0].split())
    m = re.search(r"(?<=[.!?])\s", para)
    return short(para[: m.start()] if m else para, 120)


def _names(target) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [n for e in target.elts for n in _names(e)]
    return []


def _start(node) -> int:
    return min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])


def _sig(node) -> str:
    try:
        return short(f"{node.name}({ast.unparse(node.args)})", 90)
    except Exception:
        return node.name + "(...)"


def scan_py(text: str) -> dict:
    lines = text.splitlines()
    out = {"d": "", "sym": [], "imp": [], "sec": []}
    for i, ln in enumerate(lines, 1):
        m = SECTION_RE.match(ln)
        if m and m.group(1).strip():
            out["sec"].append([short(m.group(1), 60), i])
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        out["err"] = f"syntax error, line {exc.lineno}"
        return out
    out["d"] = _first_sentence(ast.get_docstring(tree) or "")

    def stmt_end(node) -> int:  # include indented comment lines that continue a constant's comment
        end = node.end_lineno
        while end < len(lines) and lines[end][:1] in (" ", "\t") and lines[end].lstrip().startswith("#"):
            end += 1
        return end

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out["sym"].append(["def", node.name, _start(node), node.end_lineno, _sig(node)])
        elif isinstance(node, ast.ClassDef):
            bases = ", ".join(short(ast.unparse(b), 30) for b in node.bases)
            out["sym"].append(["class", node.name, _start(node), node.end_lineno, f"{node.name}({bases})"])
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out["sym"].append(["method", f"{node.name}.{sub.name}", _start(sub), sub.end_lineno, _sig(sub)])
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                for n in _names(t):
                    out["sym"].append(["const", n, node.lineno, stmt_end(node), ""])
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out["imp"] += [[a.name, 0, []] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            out["imp"].append([node.module or "", node.level, [a.name for a in node.names]])
    return out


def scan_md(text: str) -> dict:
    heads, fence = [], False
    lines = text.splitlines()
    for i, ln in enumerate(lines, 1):
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        m = None if fence else re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", ln)
        if m:
            heads.append([len(m.group(1)), short(m.group(2), 80), i, len(lines)])
    for k, h in enumerate(heads):  # a section ends before the next heading of the same or a higher level
        for nxt in heads[k + 1:]:
            if nxt[0] <= h[0]:
                h[3] = nxt[2] - 1
                break
    first = next((ln.strip() for ln in lines if ln.strip()), "")
    return {"d": heads[0][1] if heads else short(first, 100), "heads": heads}


def _jdesc(v) -> str:
    if isinstance(v, dict):
        return f"{{{len(v)} keys: {short(', '.join(map(str, v)), 60)}}}"
    if isinstance(v, list):
        inner = f" of {{{short(', '.join(map(str, v[0])), 50)}}}" if v and isinstance(v[0], dict) else ""
        return f"[{len(v)}]{inner}"
    return short(json.dumps(v), 60)


def scan_json(text: str) -> dict:
    try:
        obj = json.loads(text)
    except ValueError:
        return {"d": "invalid JSON"}
    if isinstance(obj, dict):
        return {"d": f"object, {len(obj)} keys", "keys": [[k, _jdesc(v)] for k, v in list(obj.items())[:40]]}
    return {"d": _jdesc(obj), "keys": []}


def scan_file(path: Path, st: os.stat_result) -> dict:
    data = path.read_bytes()
    e = {"m": st.st_mtime_ns, "s": st.st_size, "h": sha1(data), "k": "bin", "n": 0, "t": st.st_size, "d": ""}
    if b"\0" in data[:8192]:
        return e
    text = data.decode("utf-8", errors="replace")
    e.update(n=text.count("\n") + (0 if text.endswith("\n") or not text else 1), t=len(data))
    suffix = path.suffix.lower()
    if suffix == ".py":
        e.update(k="py", **scan_py(text))
    elif suffix in (".md", ".markdown"):
        e.update(k="md", **scan_md(text))
    elif suffix == ".json":
        e.update(k="json", **scan_json(text))
    else:
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        e.update(k="text", d=short(first, 100))
    return e


class Index:
    def __init__(self):
        self.path = CACHE / "index.json"
        d = read_json(self.path, {})
        self.files = d.get("files", {}) if d.get("v") == INDEX_VERSION else {}
        self.dirty = False
        self._deps: dict | None = None

    def get(self, r: str) -> dict | None:
        p = ROOT / r
        try:
            st = p.stat()
        except OSError:
            return None
        if not p.is_file():
            return None
        e = self.files.get(r)
        if not e or e["m"] != st.st_mtime_ns or e["s"] != st.st_size:
            e = scan_file(p, st)
            self.files[r] = e
            self.dirty = True
        return e

    def save(self):
        if self.dirty:
            write_json(CACHE / "index.json", {"v": INDEX_VERSION, "files": self.files})
            self.dirty = False

    # ---- local import graph
    def resolve(self, frm: str, mod: str, level: int) -> str | None:
        src = ROOT / frm
        if level:
            base = src.parent
            for _ in range(level - 1):
                base = base.parent
            bases = [base]
        else:
            bases = [src.parent] + [ROOT / d for d in config()["project"]["source_dirs"]] + [ROOT]
        parts = mod.split(".") if mod else []
        for b in bases:
            p = b.joinpath(*parts)
            for cand in ([p.with_suffix(".py")] if parts else []) + [p / "__init__.py"]:
                if cand.is_file():
                    return rel(cand)
        return None

    def deps(self) -> dict:
        if self._deps is None:
            self._deps = {}
            for r in source_files():
                e = self.get(r) or {}
                out = set()
                for mod, level, names in e.get("imp", []):
                    hit = self.resolve(r, mod, level)
                    if hit:
                        out.add(hit)
                    for n in names:  # `from pkg import module`
                        sub = self.resolve(r, f"{mod}.{n}" if mod else n, level)
                        if sub:
                            out.add(sub)
                out.discard(r)
                self._deps[r] = sorted(out)
        return self._deps

    def closure(self, start: str) -> list[str]:
        deps, seen, todo = self.deps(), [], [start]
        while todo:
            r = todo.pop()
            if r in seen:
                continue
            seen.append(r)
            if r not in deps and r.endswith(".py") and (ROOT / r).is_file():
                deps[r] = []
                e = self.get(r) or {}
                for mod, level, names in e.get("imp", []):
                    for m in [mod] + [f"{mod}.{n}" if mod else n for n in names]:
                        hit = self.resolve(r, m, level)
                        if hit and hit != r:
                            deps[r].append(hit)
            todo += deps.get(r, [])
        return sorted(seen)


# ===================================================================================================== 3. look-up
def outline_lines(r: str, e: dict, full: bool = False, limit: int = 70) -> list[str]:
    head = f"{r} · {e['n']} lines · ~{tok(e['t'])} tok" + (f" · {e['d']}" if e.get("d") else "")
    body: list[str] = []
    k = e["k"]
    if k == "py":
        body = _outline_py(e)
    elif k == "md":
        body = [f"  L{a}-{b}  {'#' * lvl} {title}" for lvl, title, a, b in e.get("heads", []) if full or lvl <= 3]
    elif k == "json":
        body = [f"  {key}: {desc}" for key, desc in e.get("keys", [])]
    elif k == "bin":
        body = ["  binary file - `tkit info` summarises known formats"]
    if e.get("err"):
        body.insert(0, f"  ({e['err']}: outline from comments only)")
    if not full and len(body) > limit:
        body = body[:limit] + [f"  ... {len(body) - limit} more lines: tkit outline {r} --all"]
    return [head] + body


def _outline_py(e: dict) -> list[str]:
    secs = sorted(e.get("sec", []), key=lambda s: s[1])
    bounds = [s[1] for s in secs]
    regions: dict[int, dict] = {}
    for kind, name, a, b, sig in e.get("sym", []):
        if kind == "method":
            continue
        idx = bisect.bisect_right(bounds, a) - 1
        reg = regions.setdefault(idx, {"const": [], "code": []})
        reg["const" if kind == "const" else "code"].append((kind, name, a, b, sig))
    methods: dict[str, list] = {}
    for kind, name, a, b, sig in e.get("sym", []):
        if kind == "method":
            methods.setdefault(name.split(".")[0], []).append((name, a, b, sig))
    out = []
    for idx in sorted(set(regions) | set(range(len(secs)))):
        reg = regions.get(idx, {"const": [], "code": []})
        names = [c[1] for c in reg["const"]]
        listed = " ".join(names[:12]) + (f" (+{len(names) - 12})" if len(names) > 12 else "")
        if idx >= 0:
            a = secs[idx][1]
            b = bounds[idx + 1] - 1 if idx + 1 < len(bounds) else e["n"]
            out.append(f"  L{a}-{b}  § {secs[idx][0]}" + (f": {listed}" if names else ""))
            ind = "    "
        else:
            if names:
                out.append(f"  L{reg['const'][0][2]}-{reg['const'][-1][3]}  constants: {listed}")
            ind = "  "
        for kind, name, a, b, sig in reg["code"]:
            out.append(f"{ind}L{a}-{b}  {'class ' if kind == 'class' else 'def '}{sig}")
            for mname, ma, mb, msig in methods.get(name, [])[:15]:
                out.append(f"{ind}  L{ma}-{mb}  .{msig}")
            if len(methods.get(name, [])) > 15:
                out.append(f"{ind}  ... +{len(methods[name]) - 15} methods")
    return out


def target_states(idx: Index) -> list[str]:
    out = []
    for name in topo(list(config()["targets"])):
        st = state(name)
        if not st:
            out.append(f"{name}: never run")
            continue
        stale = staleness(idx, name, st)
        verdict = st.get("status", "never run").upper() if st else "never run"
        when = f" {ago(st.get('end'))}" if st.get("end") else ""
        out.append(f"{name}: {verdict}{when}" + (f", stale ({stale})" if stale else ", up to date" if st else ""))
    return out


def build_map(idx: Index, full: bool = False) -> str:
    cfg = config()
    mcfg = cfg["map"]
    src = source_files()
    entries = [(r, idx.get(r)) for r in src]
    entries = [(r, e) for r, e in entries if e]
    total_lines = sum(e["n"] for _, e in entries)
    total_bytes = sum(e["t"] for _, e in entries)
    profiles = ", ".join(cfg.get("profiles", [])) or "core"
    out = [f"tkit map · {cfg['name']} · {time.strftime('%Y-%m-%d %H:%M')} · profiles: {profiles}",
           f"Python: {len(entries)} files, {total_lines} lines, ~{tok(total_bytes)} tok "
           f"({', '.join(cfg['project']['source_dirs'])})"]
    shown = entries
    if not full and len(entries) > mcfg["max_files"]:
        shown = sorted(sorted(entries, key=lambda x: -x[1]["t"])[: mcfg["max_files"]])
    for r, e in shown:
        out.append(short(f"  {r} {e['n']}L ~{tok(e['t'])}  {e.get('d') or '(no docstring)'}", 150))
    if len(shown) < len(entries):
        out.append(f"  ... {len(entries) - len(shown)} smaller files: tkit map --all")
    docs = [(r, idx.get(r)) for r in doc_files()]
    if docs:
        out.append("Docs: " + " · ".join(f"{r} {e['n']}L/{len(e.get('heads', []))}§ ~{tok(e['t'])}"
                                         for r, e in docs if e))
    tl = target_states(idx)
    if tl:
        out.append("Targets (tkit run NAME): " + " · ".join(tl))
    n = mcfg.get("recent_commits", 5)
    if n:
        log = git("log", f"-{n}", "--format=%h %ad %s", "--date=short").strip().splitlines()
        if log:
            out.append("Recent commits: " + " | ".join(short(ln, 80) for ln in log))
        changed = [ln[3:] for ln in git("status", "--porcelain").splitlines()]
        if changed:
            out.append(f"Uncommitted: {len(changed)} - " + ", ".join(changed[:8]) + (" ..." if len(changed) > 8 else ""))
    out.append("Look-ups: tkit find NAME · outline FILE · show FILE SYMBOL · impact FILE · info FILE · status")
    text = "\n".join(out)
    if not full and len(text) > mcfg["max_chars"]:
        text = text[: mcfg["max_chars"]] + "\n... (cut: tkit map --all)"
    return text


def cmd_map(args):
    idx = Index()
    print(build_map(idx, full="--all" in args))
    idx.save()


def _resolve_arg(a: str) -> str:
    p = Path(a)
    if not p.is_absolute():
        p = next((c for c in (Path.cwd() / p, ROOT / p) if c.exists()), ROOT / p)
    return rel(p)


def cmd_outline(args):
    full = "--all" in args
    idx = Index()
    for a in [a for a in args if not a.startswith("--")]:
        r = _resolve_arg(a)
        e = idx.get(r)
        print("\n".join(outline_lines(r, e, full)) if e else f"{a}: not found")
    idx.save()


def _word(key: str) -> re.Pattern:
    return re.compile(rf"(?<![\w]){re.escape(key)}(?![\w])")


def cmd_find(args):
    if not args:
        return print("usage: tkit find NAME [--all]")
    name, full = args[0], "--all" in args
    key = name.rsplit(".", 1)[-1]
    idx = Index()
    files = source_files()
    defs = []
    for r in files:
        e = idx.get(r) or {}
        for kind, qual, a, b, sig in e.get("sym", []):
            if qual == key or qual.endswith("." + key) or qual == name:
                defs.append((r, kind, qual, a, b))
    def_lines = {(r, a) for r, _, _, a, _ in defs}
    pat, uses, per_file = _word(key), [], {}
    for r in files:
        try:
            lines = (ROOT / r).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for i, ln in enumerate(lines, 1):
            if (r, i) in def_lines or not pat.search(ln):
                continue
            per_file[r] = per_file.get(r, 0) + 1
            uses.append(f"  {r}:{i}  {short(ln.strip(), 110)}")
    if not defs and not uses:
        cands = sorted({s[1] for r in files for s in (idx.get(r) or {}).get("sym", []) if key.lower() in s[1].lower()})
        idx.save()
        return print(f"{name}: not found in {len(files)} source files"
                     + (f". Similar: {', '.join(cands[:12])}" if cands else ""))
    for r, kind, qual, a, b in defs:
        lines = (ROOT / r).read_text(encoding="utf-8", errors="replace").splitlines()
        print(f"{qual}: {kind} at {r}:{a}" + (f"-{b}" if b > a else ""))
        span = lines[a - 1:b] if kind == "const" else lines[a - 1:a]
        for i, ln in enumerate(span[:6], a):
            print(f"  {i:>5}  {short(ln.rstrip(), 130)}")
    if uses:
        print(f"uses: {len(uses)} in {len(per_file)} files - "
              + ", ".join(f"{r.rsplit('/', 1)[-1]} {n}" for r, n in sorted(per_file.items(), key=lambda x: -x[1])))
        cap = len(uses) if full else 12
        print("\n".join(uses[:cap]) + (f"\n  ... {len(uses) - cap} more: tkit find {name} --all" if len(uses) > cap else ""))
    docs = []
    for r in doc_files():
        try:
            n = len(_word(key).findall((ROOT / r).read_text(encoding="utf-8", errors="replace")))
        except OSError:
            n = 0
        if n:
            docs.append(f"{r} {n}")
    if docs:
        print("docs: " + ", ".join(docs))
    idx.save()


def _numbered(lines: list[str], start: int) -> str:
    return "\n".join(f"{i:>6}\t{ln}" for i, ln in enumerate(lines, start))


def cmd_show(args):
    if not args:
        return print("usage: tkit show FILE [SYMBOL | L10-40 | heading text | json.key.path]")
    r = _resolve_arg(args[0])
    idx = Index()
    e = idx.get(r)
    idx.save()
    if not e:
        return print(f"{args[0]}: not found")
    if len(args) < 2:
        return print("\n".join(outline_lines(r, e)))
    what = " ".join(args[1:])
    text = (ROOT / r).read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    m = re.fullmatch(r"L?(\d+)-L?(\d+)", what)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        return print(_numbered(lines[a - 1:b], a))
    if e["k"] == "py":
        hits = [s for s in e.get("sym", []) if s[1] == what or s[1].endswith("." + what)]
        if not hits:
            hits = [s for s in e.get("sym", []) if what.lower() in s[1].lower()]
        if not hits:
            return print(f"{what}: no such symbol in {r}. tkit outline {r}")
        for kind, name, a, b, _ in hits[:3]:
            seg = lines[a - 1:b]
            print(f"# {r} {kind} {name} L{a}-{b}")
            print(_numbered(seg[:400], a) + (f"\n... {len(seg) - 400} more lines" if len(seg) > 400 else ""))
        return
    if e["k"] == "md":
        hits = [h for h in e.get("heads", []) if what.lower() in h[1].lower()]
        if not hits:
            return print(f"{what}: no such heading in {r}. tkit outline {r}")
        _, title, a, b = hits[0]
        seg = lines[a - 1:b]
        return print(f"# {r} § {title} L{a}-{b}\n" + _numbered(seg[:400], a))
    if e["k"] == "json":
        obj = json.loads(text)
        for part in what.split("."):
            if isinstance(obj, list):
                obj = next((o for o in obj if isinstance(o, dict) and part in map(str, o.values())), None) \
                    if not part.isdigit() else obj[int(part)]
            elif isinstance(obj, dict):
                obj = obj.get(part)
            if obj is None:
                return print(f"{what}: not found in {r}")
        out = json.dumps(obj, indent=1).splitlines()
        return print("\n".join(out[:200]) + (f"\n... {len(out) - 200} more lines" if len(out) > 200 else ""))
    print(f"{r}: give a line range like L10-40")


def cmd_impact(args):
    if not args:
        return print("usage: tkit impact FILE...")
    idx = Index()
    deps = idx.deps()
    rev: dict[str, set] = {}
    for a, bs in deps.items():
        for b in bs:
            rev.setdefault(b, set()).add(a)
    for arg in args:
        r = _resolve_arg(arg)
        direct = sorted(rev.get(r, set()))
        seen, todo = set(), list(direct)
        while todo:
            x = todo.pop()
            if x not in seen:
                seen.add(x)
                todo += rev.get(x, set())
        tgts = [n for n in config()["targets"] if r in target_inputs(idx, n)]
        print(f"{r}:")
        print(f"  imported by: {', '.join(direct) or '-'}" + (f" (+{len(seen) - len(direct)} indirectly)" if len(seen) > len(direct) else ""))
        print(f"  feeds targets: {', '.join(tgts) or '-'}" + (f"  ->  tkit run {' '.join(tgts)}" if tgts else ""))
    idx.save()


# ------------------------------------------------------------------------------------------------- info
def image_size(data: bytes) -> tuple[int, int] | None:
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", data[6:10])
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        if data[12:16] == b"VP8X":
            return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
        if data[12:16] == b"VP8 ":
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker, size = data[i + 1], struct.unpack(">H", data[i + 2:i + 4])[0]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + size
    return None


def image_tokens(w: int, h: int) -> int:
    """Approximate tokens when Claude views the image: downscaled to <= 1568 px and ~1.15 MP, then w*h/750."""
    s = min(1.0, 1568 / max(w, h), math.sqrt(1.15e6 / (w * h)))
    return int(w * s * h * s / 750)


def info_lines(path: Path) -> list[str]:
    r = rel(path)
    if not path.is_file():
        return [f"{r}: not found"]
    data = path.read_bytes()
    head = f"{r}: {len(data) / 1024:.0f} KB"
    for plug in plugins():
        fn = getattr(plug, "info", None)
        if fn:
            res = fn(path, data)
            if res:
                return [head] + ["  " + x for x in res]
    wh = image_size(data)
    if wh:
        return [head, f"  image {wh[0]} x {wh[1]} px, ~{image_tokens(*wh)} tokens when viewed"]
    if b"\0" in data[:8192]:
        return [head, "  binary, no summary for this format"]
    text = data.decode("utf-8", errors="replace")
    out = [head, f"  text, {text.count(chr(10))} lines, ~{tok(len(data))} tokens"]
    if path.suffix.lower() == ".csv":
        rows = text.splitlines()
        out.append(f"  csv: {max(len(rows) - 1, 0)} rows, header: {short(rows[0], 200) if rows else '-'}")
    elif path.suffix.lower() == ".ipynb":
        try:
            nb = json.loads(text)
            cells = nb.get("cells", [])
            outs = sum(len(json.dumps(c.get("outputs", []))) for c in cells)
            out.append(f"  notebook: {len(cells)} cells ({sum(c.get('cell_type') == 'code' for c in cells)} code), "
                       f"outputs ~{tok(outs)} tokens")
        except ValueError:
            pass
    return out


def cmd_info(args):
    for a in args:
        print("\n".join(info_lines(ROOT / _resolve_arg(a))))


# ===================================================================================================== 4. targets
def state(name: str) -> dict:
    return read_json(CACHE / "targets" / f"{name}.json", {}) or {}


def save_state(name: str, st: dict):
    write_json(CACHE / "targets" / f"{name}.json", st)


def topo(names: list[str]) -> list[str]:
    tg, out = config()["targets"], []

    def visit(n, stack=()):
        if n in out or n in stack or n not in tg:
            return
        for r in tg[n].get("requires", []):
            visit(r, stack + (n,))
        out.append(n)

    for n in names:
        visit(n)
    return out


def _script_of(t: dict) -> str | None:
    if t.get("script"):
        return t["script"]
    for part in shlex.split(t.get("cmd", ""), posix=True):
        if part.endswith(".py") and (ROOT / part).is_file():
            return rel(part)
    return None


def target_inputs(idx: Index, name: str) -> dict[str, str]:
    """{file: sha1} of everything a target reads: the import closure of its script plus its `inputs` globs."""
    t = config()["targets"][name]
    files: dict[str, str] = {}
    script = _script_of(t)
    if script:
        for r in idx.closure(script):
            e = idx.get(r)
            if e:
                files[r] = e["h"]
    for g in t.get("inputs", []):
        for p in sorted(ROOT.glob(g)):
            if p.is_file():
                files[rel(p)] = sha1(p.read_bytes())
    return files


def inputs_hash(name: str, files: dict) -> str:
    t = config()["targets"][name]
    return sha1(json.dumps([t.get("cmd", ""), sorted(files.items())]).encode())


def staleness(idx: Index, name: str, st: dict | None = None) -> str:
    st = state(name) if st is None else st
    files = target_inputs(idx, name)
    if not files:
        return "no inputs declared"
    if not st:
        return "never run"
    if st.get("status") == "running":
        return "running" if _alive(st.get("pid", 0)) else "interrupted"
    if st.get("inputs") == inputs_hash(name, files):
        return "" if st.get("status") == "pass" else "last run failed"
    old = st.get("files", {})
    changed = sorted(r for r in set(files) | set(old) if files.get(r) != old.get(r))
    names = [c.rsplit("/", 1)[-1] for c in changed]
    return ("changed: " + ", ".join(names[:5]) + (f" (+{len(names) - 5})" if len(names) > 5 else "")) if names else "command changed"


def _flatten(obj, prefix="", out=None) -> dict:
    out = {} if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            _flatten(v, f"{prefix}.{k}" if prefix else str(k), out)
    elif isinstance(obj, list):
        idkey = None
        if obj and all(isinstance(o, dict) for o in obj):
            idkey = next((k for k in ("part", "name", "id", "label", "key") if all(k in o for o in obj)), None)
        for i, v in enumerate(obj):
            label = v[idkey] if idkey else i
            _flatten(v, f"{prefix}[{label}]", out)
    else:
        out[prefix] = obj
    return out


def metrics_diff(name: str, globs: list[str]) -> list[str]:
    cur: dict = {}
    for g in globs:
        for p in sorted(ROOT.glob(g)):
            try:
                cur.update({f"{rel(p)}:{k}" if len(globs) > 1 or "*" in g else k: v
                            for k, v in _flatten(json.loads(p.read_text(encoding="utf-8"))).items()})
            except (OSError, ValueError):
                pass
    if not cur:
        return [f"metrics: none of {', '.join(globs)} found"]
    snap = CACHE / "metrics" / f"{name}.json"
    old = read_json(snap)
    write_json(snap, cur)
    if old is None:
        return [f"metrics: baseline stored ({len(cur)} values)"]
    changed = [k for k in cur if k in old and cur[k] != old[k]]
    added = [k for k in cur if k not in old]
    removed = [k for k in old if k not in cur]
    if not (changed or added or removed):
        return [f"metrics: unchanged ({len(cur)} values)"]
    out = [f"metrics vs previous run: {len(changed)} changed, {len(added)} new, {len(removed)} gone"]
    for k in changed[:25]:
        a, b = old[k], cur[k]
        delta = f" ({b - a:+.4g})" if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) else ""
        out.append(f"  {k}: {json.dumps(a)} -> {json.dumps(b)}{delta}")
    if len(changed) > 25:
        out.append(f"  ... {len(changed) - 25} more changes")
    for label, keys in (("new", added), ("gone", removed)):
        if keys:
            out.append(f"  {label}: " + ", ".join(keys[:8]) + (" ..." if len(keys) > 8 else ""))
    return out


def summarise(text: str, t: dict, ok: bool) -> list[str]:
    s = config()["summary"]
    pats = [re.compile(p) for p in s["patterns"] + t.get("summary", [])]
    if t.get("success"):
        pats.append(re.compile(t["success"]))
    lines = [ln.rstrip() for ln in text.splitlines()]
    keep, seen = [], set()
    for ln in lines:
        if ln.strip() and any(p.search(ln) for p in pats) and ln not in seen:
            seen.add(ln)
            keep.append(short(ln, 200))
    extra = max(0, len(keep) - s["max_lines"])
    keep = keep[: s["max_lines"]]
    if extra:
        keep.append(f"... {extra} more matching lines: tkit log NAME --grep REGEX")
    nonempty = [ln for ln in lines if ln.strip()]
    if not ok:
        keep += ["-- last lines --"] + [short(ln, 200) for ln in nonempty[-s["tail_on_failure"]:]]
    elif nonempty and short(nonempty[-1], 200) not in keep:
        keep.append(short(nonempty[-1], 200))
    return keep


def _kill(p: subprocess.Popen):
    try:
        if os.name == "posix":
            os.killpg(p.pid, signal.SIGTERM)
        else:
            p.kill()
    except (OSError, ProcessLookupError):
        pass


def execute(idx: Index, name: str, timeout: float | None) -> int:
    t = config()["targets"][name]
    files = target_inputs(idx, name)
    logdir = CACHE / "logs"
    logdir.mkdir(parents=True, exist_ok=True)
    for old in sorted(logdir.glob(f"{name}-*.log"))[:-4]:  # keep the last 5 logs per target
        old.unlink(missing_ok=True)
    log = logdir / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.log"
    start = time.time()
    save_state(name, {**state(name), "status": "running", "start": start, "pid": os.getpid()})
    kw = {"start_new_session": True} if os.name == "posix" else {}

    def on_term(signum, frame):  # killed from outside (e.g. a tool timeout): take the build down with us
        raise KeyboardInterrupt

    if os.name == "posix":
        signal.signal(signal.SIGTERM, on_term)
    with open(log, "wb") as f:
        p = subprocess.Popen(t["cmd"], shell=True, cwd=ROOT / t.get("cwd", "."), stdout=f, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, env={**os.environ, "PYTHONUNBUFFERED": "1"}, **kw)
        try:
            rc = p.wait(timeout=timeout or t.get("timeout", 1800))
        except subprocess.TimeoutExpired:
            _kill(p)
            p.wait()
            rc = "timeout"
        except KeyboardInterrupt:
            _kill(p)
            save_state(name, {**state(name), "status": "interrupted", "end": time.time()})
            raise
    end = time.time()
    text = log.read_text(encoding="utf-8", errors="replace")
    success_found = bool(re.search(t["success"], text)) if t.get("success") else True
    ok = rc == 0 and success_found
    note = "" if success_found else f", no line matching '{t['success']}'"
    head = (f"{name}: {'PASS' if ok else 'TIMEOUT' if rc == 'timeout' else 'FAIL'} in {dur(end - start)} "
            f"(exit {rc}{note})  log: {rel(log)} ({text.count(chr(10))} lines)")
    report = [head] + ["  " + ln for ln in summarise(text, t, ok)]
    if ok and t.get("metrics"):
        report += metrics_diff(name, t["metrics"])
    if ok and t.get("publish"):
        report.append(f"outputs not yet copied into the repo: tkit publish {name}")
    save_state(name, {"status": "pass" if ok else "fail", "rc": rc, "start": start, "end": end, "dur": end - start,
                      "inputs": inputs_hash(name, files), "files": files, "log": rel(log), "report": report})
    print("\n".join(report), flush=True)
    return 0 if ok else 1


def expand_targets(idx: Index, names: list[str]) -> list[str]:
    tg = config()["targets"]
    out: list[str] = []
    for n in names:
        if n == "all":
            new = [x for x in tg if not tg[x].get("manual")]
        elif n == "affected":
            new = [x for x in tg if not tg[x].get("manual") and staleness(idx, x)]
        elif n in tg:
            new = [n]
        else:
            raise SystemExit(f"tkit: unknown target '{n}'. Targets: {', '.join(tg) or 'none (see .claude/tkit.toml)'}")
        out += [x for x in new if x not in out]
    return out


def run_targets(names: list[str], force=False, deps=True, timeout=None) -> int:
    idx = Index()
    named = expand_targets(idx, names)
    if not named:
        print("nothing to run: every target is up to date" if "affected" in names else "no targets")
        return 0
    order = topo(named) if deps else [n for n in topo(named) if n in named]  # required targets first
    failed: set = set()
    for n in order:
        t = config()["targets"][n]
        if any(r in failed for r in t.get("requires", [])):
            print(f"{n}: skipped, a required target failed")
            failed.add(n)
            continue
        st = state(n)
        if not (force and n in named) and not staleness(idx, n, st):
            if n in named:
                print(f"{n}: up to date - PASS {ago(st.get('end'))}, inputs unchanged. `--force` reruns it.")
            continue
        if execute(idx, n, timeout):
            failed.add(n)
        idx.save()
        idx = Index()  # outputs of this target may be inputs of the next one
    idx.save()
    return 1 if failed else 0


def cmd_run(args):
    names = [a for a in args if not a.startswith("--")]
    flags = [a for a in args if a.startswith("--")]
    timeout = next((float(a.split("=", 1)[1]) for a in flags if a.startswith("--timeout=")), None)
    if not names:
        return print("usage: tkit run TARGET...|affected|all [--force] [--no-deps] [--detach] [--timeout=S]")
    if "--detach" in flags:
        job = {"id": time.strftime("%Y%m%d-%H%M%S"), "targets": names, "started": time.time()}
        out = CACHE / "jobs" / f"{job['id']}.out"
        out.parent.mkdir(parents=True, exist_ok=True)
        child = [sys.executable, str(Path(__file__).resolve()), "run", *names,
                 *[f for f in flags if f != "--detach"], f"--job={job['id']}"]
        kw = ({"start_new_session": True} if os.name == "posix"
              else {"creationflags": getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)})
        with open(out, "wb") as f:
            p = subprocess.Popen(child, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kw)
        job["pid"] = p.pid
        write_json(CACHE / "jobs" / f"{job['id']}.json", job)
        return print(f"started in the background (job {job['id']}, pid {p.pid}): {' '.join(names)}\n"
                     f"`tkit wait` waits up to 9 min per call and prints the result.")
    jobid = next((a.split("=", 1)[1] for a in flags if a.startswith("--job=")), None)
    rc = run_targets(names, force="--force" in flags, deps="--no-deps" not in flags, timeout=timeout)
    if jobid:  # the child writes its own file, so it never races with the parent's job file
        write_json(CACHE / "jobs" / f"{jobid}.done", {"rc": rc, "end": time.time()})
    return rc


def _alive(pid: int) -> bool:
    if os.name != "posix":
        return True  # rely on the done flag
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def cmd_wait(args):
    jobs = sorted((CACHE / "jobs").glob("*.json"))
    if not jobs:
        return print("no background job")
    jp = CACHE / "jobs" / f"{args[0]}.json" if args and not args[0].startswith("--") else jobs[-1]
    limit = next((float(a.split("=", 1)[1]) for a in args if a.startswith("--max=")), 540.0)
    t0 = time.time()
    done_path = jp.with_suffix(".done")
    while True:
        job = read_json(jp, {})
        done = read_json(done_path)
        if done is not None:
            job.update(done=True, **done)
            break
        if not _alive(job.get("pid", 0)):
            break
        if time.time() - t0 > limit:
            out = (jp.with_suffix(".out")).read_text(encoding="utf-8", errors="replace").strip().splitlines()
            running = [n for n in job.get("targets", []) if state(n).get("status") == "running"]
            return print(f"job {job.get('id')} still running after {dur(time.time() - job['started'])}"
                         + (f" (now: {', '.join(running)})" if running else "")
                         + ("\n  " + "\n  ".join(out[-3:]) if out else "") + "\nrun `tkit wait` again")
        time.sleep(3)
    out = jp.with_suffix(".out").read_text(encoding="utf-8", errors="replace").strip()
    status = "done" if job.get("done") else "ended without finishing (crashed or killed)"
    print(f"job {job.get('id')} {status} after {dur(job.get('end', time.time()) - job['started'])}\n{out}")


def cmd_status(args):
    idx = Index()
    tg = config()["targets"]
    if not tg:
        return print("no targets configured (.claude/tkit.toml, [targets.NAME])")
    for n in topo(list(tg)):
        st = state(n)
        stale = staleness(idx, n, st)
        verdict = st.get("status", "-").upper() if st else "-"
        took = f" ({dur(st['dur'])})" if st.get("dur") else ""
        flag = " manual" if tg[n].get("manual") else ""
        print(f"  {n:<14} {verdict:<8} {ago(st.get('end')):<12}{took:<10} {stale or 'up to date'}{flag}")
        if "-v" in args and st.get("report"):
            print("\n".join("      " + ln for ln in st["report"][1:]))
    idx.save()


def cmd_log(args):
    if not args:
        return print("usage: tkit log TARGET [--tail=N] [--head=N] [--grep=REGEX]")
    st = state(args[0])
    if not st.get("log"):
        return print(f"{args[0]}: no log yet")
    lines = (ROOT / st["log"]).read_text(encoding="utf-8", errors="replace").splitlines()
    opt = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in args[1:] if "=" in a}
    if "--grep" in opt:
        pat = re.compile(opt["--grep"])
        hits = [f"{i}: {short(ln, 200)}" for i, ln in enumerate(lines, 1) if pat.search(ln)]
        return print("\n".join(hits[:80]) + (f"\n... {len(hits) - 80} more" if len(hits) > 80 else "") if hits else "no match")
    if "--head" in opt:
        return print("\n".join(lines[: int(opt["--head"])]))
    print("\n".join(lines[-int(opt.get("--tail", 40)):]))


def same_content(a: Path, b: Path) -> bool:
    if not b.is_file():
        return False
    da, db = a.read_bytes(), b.read_bytes()
    if da == db:
        return True
    for plug in plugins():
        fn = getattr(plug, "normalize", None)
        if fn:
            na, nb = fn(a, da), fn(b, db)
            if na is not None and nb is not None:
                return na == nb
    if a.suffix.lower() == ".json":
        try:
            return json.loads(da) == json.loads(db)
        except ValueError:
            return False
    return False


def cmd_publish(args):
    names = [a for a in args if not a.startswith("--")]
    dry, prune, force = "--dry-run" in args, "--prune" in args, "--force" in args
    tg = config()["targets"]
    idx = Index()
    for n in names or [x for x in tg if tg[x].get("publish")]:
        t = tg.get(n, {})
        mapping = t.get("publish") or {}
        if not mapping:
            print(f"{n}: no [targets.{n}.publish] mapping")
            continue
        st = state(n)
        if st.get("status") != "pass" and not force:
            print(f"{n}: last run is {st.get('status', 'missing')} - not publishing (`tkit run {n}` first, or --force)")
            continue
        stale = staleness(idx, n, st)
        if stale and not force:
            print(f"{n}: outputs are stale ({stale}) - run `tkit run {n}` first, or --force")
            continue
        new, upd, same, gone = [], [], 0, []
        for src_glob, dest in mapping.items():
            matches = [p for p in sorted(ROOT.glob(src_glob)) if p.is_file()]
            dest_path = ROOT / dest
            as_dir = dest.endswith("/") or dest_path.is_dir() or len(matches) > 1 or any(c in src_glob for c in "*?[")
            for m in matches:
                target = dest_path / m.name if as_dir else dest_path
                if same_content(m, target):
                    same += 1
                    continue
                (upd if target.exists() else new).append(rel(target))
                if not dry:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(m, target)
            if as_dir and dest_path.is_dir():
                produced = {m.name for m in matches}
                pat = src_glob.rsplit("/", 1)[-1]
                for old in sorted(dest_path.iterdir()):
                    if old.is_file() and glob_re(pat).match(old.name) and old.name not in produced:
                        gone.append(rel(old))
                        if prune and not dry:
                            old.unlink()
        verb = "would copy" if dry else "copied"
        print(f"publish {n}: {verb} {len(new)} new, {len(upd)} changed; {same} unchanged (ignoring export timestamps)")
        for label, files in (("new", new), ("changed", upd)):
            if files:
                print(f"  {label}: " + ", ".join(f.rsplit('/', 1)[-1] for f in files[:20]) + (" ..." if len(files) > 20 else ""))
        if gone:
            print(f"  {'removed' if prune and not dry else 'no longer produced (--prune removes)'}: "
                  + ", ".join(g.rsplit('/', 1)[-1] for g in gone[:20]))
    idx.save()


# ===================================================================================================== 5. upkeep
def _frontmatter(text: str) -> dict:
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
    out = {}
    for ln in (m.group(1).splitlines() if m else []):
        if ":" in ln and not ln.startswith(" "):
            k, v = ln.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def cmd_doctor(args):
    cfg = config()
    idx = Index()
    print(f"tkit doctor · {cfg['name']} · tkit {VERSION} · profiles: {', '.join(cfg.get('profiles', [])) or 'core'}")
    print("Always loaded (every session, and every subagent without omitClaudeMd):")
    always = [p for p in (ROOT / "CLAUDE.md", ROOT / ".claude" / "CLAUDE.md", ROOT / "CLAUDE.local.md") if p.is_file()]
    rules = sorted((ROOT / ".claude" / "rules").rglob("*.md")) if (ROOT / ".claude" / "rules").is_dir() else []
    always += [r for r in rules if "paths:" not in r.read_text(encoding="utf-8", errors="replace")[:400]]
    total = 0
    for p in always:
        text = p.read_text(encoding="utf-8", errors="replace")
        imports = re.findall(r"(?m)(?:^|\s)@([\w./-]+\.\w+)", text)
        size = len(text.encode()) + sum((p.parent / i).stat().st_size for i in imports if (p.parent / i).is_file())
        total += size
        n = text.count("\n")
        warn = "  <- over 200 lines: run /slim-claude-md" if n > 200 else ""
        print(f"  {rel(p)}: {n} lines, {size / 1000:.1f} kB, ~{tok(size)} tok" + (f" (+{len(imports)} @imports)" if imports else "") + warn)
    print(f"  total ~{tok(total)} tokens per session start" if always else "  nothing")
    scoped = [r for r in rules if r not in always]
    if scoped:
        print(f"Path-scoped rules (load on demand): {len(scoped)} files, ~{tok(sum(r.stat().st_size for r in scoped))} tok")
    big = sorted(((r, idx.get(r)) for r in source_files() + doc_files()), key=lambda x: -(x[1] or {}).get("t", 0))
    lim = cfg["guards"]["large_file_lines"]
    big = [(r, e) for r, e in big if e and e["n"] > lim]
    if big:
        print(f"Large files (a full Read is refused once and the outline shown; limit {lim} lines):")
        for r, e in big[:10]:
            print(f"  {r}: {e['n']} lines, ~{tok(e['t'])} tok")
    nodoc = [r for r in source_files() if (idx.get(r) or {}).get("k") == "py" and not (idx.get(r) or {}).get("d")]
    if nodoc:
        print(f"Python files without a module docstring (the map shows no purpose for them): {len(nodoc)} - "
              + ", ".join(nodoc[:10]) + (" ..." if len(nodoc) > 10 else ""))
    if cfg["project"]["artifact_globs"]:
        tracked = [f for f in git("ls-files").splitlines() if is_artifact(f)]
        if tracked:
            size = sum((ROOT / f).stat().st_size for f in tracked if (ROOT / f).is_file())
            print(f"Artifacts in git: {len(tracked)} files, {size / 1e6:.0f} MB (never read raw; `tkit info FILE`)")
    agents = sorted((ROOT / ".claude" / "agents").glob("*.md")) if (ROOT / ".claude" / "agents").is_dir() else []
    if agents:
        print("Subagents: " + ", ".join(
            f"{fm.get('name', a.stem)} ({fm.get('model', 'inherit')}{', no CLAUDE.md' if fm.get('omitClaudeMd') == 'true' else ''})"
            for a in agents for fm in [_frontmatter(a.read_text(encoding="utf-8", errors="replace"))]))
    settings = read_json(ROOT / ".claude" / "settings.json", {}) or {}
    hooks = json.dumps(settings.get("hooks", {}))
    print(f"Hooks: {'installed' if '.claude/tkit/bin/hook' in hooks else 'MISSING - re-run the installer'}; "
          f"subagent default model: {settings.get('env', {}).get('CLAUDE_CODE_SUBAGENT_MODEL', 'parent model')}")
    mcp = read_json(ROOT / ".mcp.json", {}) or {}
    if mcp.get("mcpServers"):
        print(f"MCP servers in .mcp.json: {', '.join(mcp['mcpServers'])} (their tool lists load into every session)")
    tg = cfg["targets"]
    print(f"Targets: {', '.join(tg) or 'none - run /tkit-tune'}")
    for n, t in tg.items():
        notes = []
        if not t.get("success"):
            notes.append("no success pattern (exit code only)")
        if not _script_of(t) and not t.get("inputs"):
            notes.append("no script/inputs: never skipped as up to date")
        if notes:
            print(f"  {n}: " + "; ".join(notes))
    if tomllib is None:
        print("WARNING: this Python has no tomllib (needs 3.11+): hooks are inactive")
    idx.save()


def _units(text: str) -> list[tuple[int, str]]:
    """Sentences and bullet items of a Markdown file, whitespace-normalised, with their first line number."""
    units, block, start, fence = [], [], 0, False

    def flush():
        if block:
            joined = " ".join(" ".join(block).split())
            for s in re.split(r"(?<=[.!?])\s+(?=[A-Z(`\"*])", joined):
                s = s.strip()
                if len(s) >= 25:
                    units.append((start, s))
            block.clear()

    for i, ln in enumerate(text.splitlines(), 1):
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        stripped = ln.strip()
        bullet = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)", ln)
        if fence or not stripped or stripped.startswith("#") or stripped.startswith("|") or stripped == "---":
            flush()
            if fence and stripped and len(stripped) >= 25:
                units.append((i, " ".join(stripped.split())))
            continue
        if bullet:
            flush()
            start, block[:] = i, [bullet.group(1)]
        else:
            if not block:
                start = i
            block.append(stripped)
    flush()
    return units


def cmd_coverage(args):
    """Check that every sentence of OLD still exists in the NEW files (for splitting CLAUDE.md without losing rules)."""
    if len(args) < 2:
        return print("usage: tkit coverage OLD.md NEW1.md [NEW2.md ...]")
    old = Path(args[0]).read_text(encoding="utf-8", errors="replace")
    new = " ".join(" ".join(Path(a).read_text(encoding="utf-8", errors="replace").split()) for a in args[1:])
    new = re.sub(r"\s*\n\s*", " ", new)
    missing = [(ln, s) for ln, s in _units(old) if s not in new]
    total = len(_units(old))
    if not missing:
        print(f"coverage OK: all {total} sentences/items of {args[0]} are in the new files")
        return 0
    print(f"coverage: {len(missing)} of {total} sentences/items of {args[0]} not found verbatim:")
    for ln, s in missing[:60]:
        print(f"  L{ln}: {short(s, 160)}")
    return 1


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return json.dumps(v)


def _toml_key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k)


def detect_config(profiles: list[str]) -> tuple[dict, list[str]]:
    """Best guess for a new project's .claude/tkit.toml; returns (config, notes)."""
    notes = []
    py_dirs = sorted({p.relative_to(ROOT).parts[0] for p in walk(ROOT, (".py",))
                      if len(p.relative_to(ROOT).parts) > 1})
    root_py = [p for p in ROOT.glob("*.py")]
    source_dirs = (["."] if root_py else []) + [d for d in py_dirs if d not in ("tests", "test")]
    if (ROOT / "uv.lock").is_file():
        py = "uv run python"
    elif (ROOT / "poetry.lock").is_file():
        py = "poetry run python"
    elif (ROOT / ".venv").is_dir():
        py = ".venv/bin/python" if os.name == "posix" else ".venv\\Scripts\\python"
    else:
        py = "python3"
    docs = ["*.md", "docs/**/*.md"] + sorted({f"{p.parent.relative_to(ROOT).as_posix()}/README.md"
                                              for p in ROOT.glob("*/README.md")})
    cfg: dict = {"profiles": profiles, "project": {"source_dirs": source_dirs or ["."], "doc_globs": docs}, "targets": {}}
    tests = [d for d in ("tests", "test") if (ROOT / d).is_dir()]
    if tests:
        cfg["targets"]["tests"] = {"cmd": f"{py} -m pytest -q", "inputs": [f"{tests[0]}/**/*.py"],
                                   "success": r"\d+ passed", "timeout": 1800}
    for plug in plugins_for(profiles):
        fn = getattr(plug, "detect", None)
        if fn:
            extra, more_notes = fn(ROOT, py, cfg["project"]["source_dirs"])
            cfg = _merge(cfg, extra)
            notes += more_notes
    if not cfg["targets"]:
        notes.append("no targets detected: add [targets.NAME] with cmd = ... (or run /tkit-tune in Claude Code)")
    return cfg, notes


def plugins_for(profiles: list[str]) -> list:
    global _CFG, _PLUGINS
    saved = (_CFG, _PLUGINS)
    _CFG = dict(config(), profiles=profiles)
    _PLUGINS = None
    try:
        return plugins()
    finally:
        _CFG, _PLUGINS = saved


def render_toml(cfg: dict, notes: list[str]) -> str:
    out = ["# tkit configuration (utilities.toolkit.token). Generated by `tkit init`; edit freely.",
           "# Every key is optional; defaults and all options: README of utilities.toolkit.token.",
           f"profiles = {_toml_value(cfg.get('profiles', []))}", "", "[project]"]
    for k, v in cfg.get("project", {}).items():
        out.append(f"{k} = {_toml_value(v)}")
    out += ["", "[guards]", "# large_file_lines = 300", "# duplicate_reads = true", "# artifacts = true",
            "# direct_target_commands = true"]
    for name, t in cfg.get("targets", {}).items():
        out += ["", f"[targets.{_toml_key(name)}]"]
        pub = t.pop("publish", None)
        for k, v in t.items():
            out.append(f"{k} = {_toml_value(v)}")
        if pub:
            out.append(f"[targets.{_toml_key(name)}.publish]")
            out += [f"{_toml_key(k)} = {_toml_value(v)}" for k, v in pub.items()]
    if notes:
        out += [""] + [f"# NOTE: {n}" for n in notes]
    return "\n".join(out) + "\n"


def cmd_init(args):
    profiles = [a.split("=", 1)[1] for a in args if a.startswith("--profile=")]
    profiles = [p for x in profiles for p in x.split(",") if p]
    cfg, notes = detect_config(profiles)
    text = render_toml(cfg, notes)
    if "--write" in args:
        if CONFIG.exists() and "--force" not in args:
            return print(f"{rel(CONFIG)} exists - not overwritten (--force)")
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(text, encoding="utf-8")
        print(f"wrote {rel(CONFIG)}")
        for n in notes:
            print(f"  note: {n}")
    else:
        print(text)


# ===================================================================================================== 6. hooks
LEDGER_TTL = 15 * 60  # seconds a "repeat once" pass stays valid


class Ledger:
    """What one agent (main conversation or a subagent) has read in this session, to refuse redundant re-reads."""

    def __init__(self, sid: str, agent: str):
        safe = re.sub(r"[^\w.-]", "_", f"{sid}-{agent}")[:150]
        self.path = CACHE / "ledger" / f"{safe}.json"
        d = read_json(self.path, {}) or {}
        self.reads: dict = d.get("reads", {})
        self.passes: dict = d.get("passes", {})

    def save(self):
        write_json(self.path, {"reads": self.reads, "passes": self.passes})

    def take_pass(self, key: str) -> bool:
        t = self.passes.pop(key, None)
        return bool(t and time.time() - t < LEDGER_TTL)

    def give_pass(self, key: str):
        self.passes[key] = time.time()


def _deny(reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def _in_project(path_str: str) -> tuple[Path, str] | None:
    if not path_str:
        return None
    p = Path(path_str)
    if not p.is_absolute():
        p = ROOT / p
    try:
        r = p.resolve().relative_to(ROOT).as_posix()
    except (ValueError, OSError):
        return None
    if r.startswith(".claude/cache/"):
        return None
    return p, r


def guard_read(ti: dict, led: Ledger) -> dict | None:
    g = config()["guards"]
    hit = _in_project(ti.get("file_path", ""))
    if not hit or not hit[0].is_file():
        return None
    p, r = hit
    offset, limit, allow_large = ti.get("offset"), ti.get("limit"), ti.get("allow_large")
    if g["artifacts"] and is_artifact(r) and not (limit and limit <= g["small_read_lines"]):
        return _deny(f"{r} is a generated artifact ({p.stat().st_size / 1024:.0f} KB). Reading it raw costs many tokens "
                     f"and says little. Run `tkit info {r}` for a summary; for a peek, Read with limit <= {g['small_read_lines']}.")
    data = p.read_bytes()
    h = sha1(data)
    key = f"{r}|{offset or ''}|{limit or ''}"
    whole = f"{r}||"
    if g["duplicate_reads"]:
        # a whole read covers later range reads - unless the file was too big for one Read (~25k tokens)
        prev = led.reads.get(key) or (led.reads.get(whole) if len(data) < 80_000 else None)
        if prev and prev["h"] == h:
            if led.take_pass(key):
                led.reads[key] = {"h": h, "t": time.time()}
                led.save()
                return None
            led.give_pass(key)
            led.save()
            what = "this range of " if key != whole and led.reads.get(key) else ""
            return _deny(f"You already read {what}{r} {ago(prev['t'])} and it has not changed since - it is still in "
                         f"your context. If it really is not (for example after a long session), repeat the same Read "
                         f"and it will go through.")
    is_text = b"\0" not in data[:8192]
    if is_text and offset is None and limit is None and not allow_large:
        n = data.count(b"\n")
        if n > g["large_file_lines"]:
            if not led.take_pass(key):
                led.give_pass(key)
                led.save()
                idx = Index()
                e = idx.get(r)
                idx.save()
                return _deny(f"{r} has {n} lines (~{tok(len(data))} tokens). Read only the part you need: Read with "
                             f"offset/limit using the outline below, `tkit show {r} SYMBOL`, or `tkit find NAME`. "
                             f"If you need the whole file, repeat the same Read and it will go through.\n"
                             + "\n".join(outline_lines(r, e, limit=60)))
    led.reads[key] = {"h": h, "t": time.time()}
    led.save()
    return None


def guard_grep(ti: dict) -> dict | None:
    if ti.get("output_mode", "files_with_matches") != "content" or not config()["guards"]["artifacts"]:
        return None
    hit = _in_project(ti.get("path", ""))
    glob = ti.get("glob") or ""
    if (hit and hit[0].is_file() and is_artifact(hit[1])) or (glob and is_artifact(glob.replace("*", "x").lstrip("{"))):
        return _deny("That search returns lines of generated artifacts (STEP/STL/... style files: huge lines, little "
                     "meaning). Search the source instead, or use `tkit info FILE`; output_mode files_with_matches/count is fine.")
    return None


VIEWERS = {"cat", "less", "more", "bat", "nl", "tac", "head", "tail", "type", "get-content", "gc", "xxd", "od", "strings"}


def _norm_cmd(cmd: str) -> str:
    """A command as the target would run it: no `cd X &&` prefix, no output plumbing, one python launcher spelling."""
    c = " ".join(cmd.split())
    c = re.sub(r"^cd \S+ && ", "", c)
    c = re.sub(r"\s*\|\s*(tail|head|grep|tee|less|more)\b.*$", "", c)
    c = re.sub(r"\s*2>&1", "", c)
    c = re.sub(r"^(uv run |poetry run |pipenv run )?(\S*/)?python(3(\.\d+)?)?(\.exe)? ", "python ", c)
    return c.strip()


def guard_bash(ti: dict, led: Ledger) -> dict | None:
    cmd = ti.get("command", "")
    g = config()["guards"]
    if not cmd or re.search(r"(^|[\s/])tkit(\.py)?\b", cmd):
        return None
    if g["direct_target_commands"]:
        norm = _norm_cmd(cmd)
        for name, t in config()["targets"].items():
            if t.get("cmd") and norm == _norm_cmd(t["cmd"]):
                key = f"bash-target|{name}"
                if led.take_pass(key):
                    led.save()
                    return None
                led.give_pass(key)
                led.save()
                return _deny(f"That is target `{name}`. Use `tkit run {name}` (same command; summarised output, full log "
                             f"kept, skipped when its inputs are unchanged) - or hand it to the task-runner subagent. "
                             f"To run it raw anyway (for example to debug its output), repeat the command.")
    try:
        tokens = shlex.split(cmd, posix=True)
    except ValueError:
        return None
    stages, cur = [], []
    for t in tokens:
        if t in ("|", "||", "&&", ";", "|&"):
            stages.append((cur, t))
            cur = []
        else:
            cur.append(t)
    stages.append((cur, None))
    for i, (argv, sep) in enumerate(stages):
        if not argv or Path(argv[0]).name.lower() not in VIEWERS:
            continue
        prog = Path(argv[0]).name.lower()
        n_given = any(a.startswith(("-n", "-c", "--lines", "--bytes")) or re.fullmatch(r"-\d+", a) for a in argv[1:])
        last = sep is None or sep in ("&&", ";", "||")
        for a in argv[1:]:
            if a.startswith("-"):
                continue
            hit = _in_project(a)
            if not hit or not hit[0].is_file():
                continue
            p, r = hit
            if g["artifacts"] and is_artifact(r) and not (prog in ("head", "tail") and n_given):
                return _deny(f"{r} is a generated artifact - dumping it costs many tokens. `tkit info {r}` summarises it.")
            if prog in ("cat", "bat", "nl", "tac", "less", "more", "type", "get-content", "gc") and last:
                n = p.read_bytes().count(b"\n")
                if n > g["large_file_lines"]:
                    key = f"bash-cat|{r}"
                    if led.take_pass(key):
                        led.save()
                        return None
                    led.give_pass(key)
                    led.save()
                    idx = Index()
                    e = idx.get(r)
                    idx.save()
                    return _deny(f"{r} has {n} lines (~{tok(p.stat().st_size)} tokens). Read the part you need (Read with "
                                 f"offset/limit, `tkit show {r} SYMBOL`); repeat the command to print it all anyway.\n"
                                 + "\n".join(outline_lines(r, e, limit=40)))
    return None


def hook_pre_tool(data: dict) -> dict | None:
    tool = data.get("tool_name")
    if tool not in ("Read", "Grep", "Bash"):
        return None
    ti = data.get("tool_input") or {}
    led = Ledger(data.get("session_id") or "nosession", data.get("agent_id") or "main")
    if tool == "Read":
        return guard_read(ti, led)
    if tool == "Grep":
        return guard_grep(ti)
    return guard_bash(ti, led)


def _posix_path_for_shell(p: Path) -> str:
    s = p.as_posix()
    m = re.match(r"^([A-Za-z]):/(.*)", s)  # Git Bash on Windows: C:/x -> /c/x
    return f"/{m.group(1).lower()}/{m.group(2)}" if m else s


def hook_session_start(data: dict) -> dict | None:
    sid = data.get("session_id") or "nosession"
    source = data.get("source", "startup")
    bindir = KIT / "bin"
    if os.name == "posix":
        for f in ("tkit", "hook"):
            try:
                (bindir / f).chmod(0o755)
            except OSError:
                pass
    envf = os.environ.get("CLAUDE_ENV_FILE")
    if envf:
        with open(envf, "a", encoding="utf-8") as f:
            f.write(f'export PATH="{_posix_path_for_shell(bindir)}:$PATH"\n')
    ledger = CACHE / "ledger"
    if source in ("compact", "clear"):
        Ledger(sid, "main").path.unlink(missing_ok=True)
    if ledger.is_dir():
        for f in ledger.glob("*.json"):
            if time.time() - f.stat().st_mtime > 3 * 86400:
                f.unlink(missing_ok=True)
    if source == "resume" or not config()["map"].get("inject", True):
        return None
    idx = Index()
    text = build_map(idx)
    idx.save()
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}


def cmd_hook(args):
    event = args[0] if args else ""
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        data = {}
    try:
        out = hook_session_start(data) if event == "session-start" else hook_pre_tool(data) if event == "pre-tool" else None
        if out:
            sys.stdout.write(json.dumps(out, ensure_ascii=False))
    except Exception as exc:  # a broken hook must never block Claude
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            with open(CACHE / "hook-errors.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%F %T')} {event}: {type(exc).__name__}: {exc}\n")
        except OSError:
            pass
    return 0


# ===================================================================================================== CLI
HELP = """tkit - token-saving helpers for Claude Code (utilities.toolkit.token)

look-up (instead of reading whole files)
  map [--all]                     project map: files + purpose, docs, targets, recent commits
  outline FILE... [--all]         symbols / sections / headings with line ranges
  find NAME [--all]               where NAME is defined (+ its line) and used
  show FILE [SYMBOL|L10-40|heading|key.path]   just that piece, numbered
  impact FILE...                  which modules import it, which targets it feeds
  info FILE...                    summary of a file (artifacts, images, csv, notebooks, ...)
targets (builds, tests, renders, exports: .claude/tkit.toml [targets.NAME])
  run NAME...|affected|all [--force] [--no-deps] [--detach] [--timeout=S]
  status [-v]                     last result per target, what is stale and why
  log NAME [--tail=N|--head=N|--grep=RE]
  wait [JOB] [--max=S]            wait for a --detach run (<= 9 min per call)
  publish [NAME...] [--dry-run] [--prune] [--force]   copy outputs into the repo, only changed files
upkeep
  doctor                          what loads into every session, large files, hooks, agents
  coverage OLD NEW...             every sentence of OLD still present in NEW (CLAUDE.md splits)
  init [--profile=cad] [--write] [--force]   guess a .claude/tkit.toml
  hook session-start|pre-tool     (called by Claude Code)
"""

COMMANDS = {"map": cmd_map, "outline": cmd_outline, "find": cmd_find, "show": cmd_show, "impact": cmd_impact,
            "info": cmd_info, "run": cmd_run, "status": cmd_status, "log": cmd_log, "wait": cmd_wait,
            "publish": cmd_publish, "doctor": cmd_doctor, "coverage": cmd_coverage, "init": cmd_init, "hook": cmd_hook}


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(HELP)
        return 0
    if argv[0] == "hook" and tomllib is None:
        return 0
    if tomllib is None:
        print("tkit needs Python 3.11 or newer (tomllib). Set TKIT_PYTHON to a newer interpreter.", file=sys.stderr)
        return 2
    if argv[0] == "--version":
        print(VERSION)
        return 0
    fn = COMMANDS.get(argv[0])
    if not fn:
        print(f"tkit: unknown command '{argv[0]}'\n\n{HELP}", file=sys.stderr)
        return 2
    try:
        rc = fn(argv[1:])
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130
    return rc if isinstance(rc, int) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
