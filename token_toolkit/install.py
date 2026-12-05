"""token-toolkit: install, update or remove tkit (the token toolkit for Claude Code) in a project.

    token-toolkit install PROJECT [--profile cad] [--force] [--dry-run] [--no-claude-md] [--[no-]statusline]
    token-toolkit update PROJECT [--force] [--[no-]statusline]
    token-toolkit uninstall PROJECT [--purge]
    token-toolkit workspace DIR [--uninstall]
    token-toolkit profiles

Everything is copied into the project (.claude/...), so the project needs neither this package nor network
access at run time; commit the result and Claude Code on the web or in a Codespace gets the same setup.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parent
CORE = PKG / "core"
PROFILES = PKG / "profiles"
START = "<!-- tkit:start"
END = "<!-- tkit:end -->"
HOOK_MARK = ".claude/tkit/bin/hook"
STATUS_MARK = ".claude/tkit/bin/tkit"  # in the command of tkit's statusLine
# permission rules of earlier versions, removed on update: `Bash(tkit *)` also pre-approved `tkit run`, i.e. every
# command in .claude/tkit.toml
LEGACY_RULES = ["Bash(tkit *)", "Bash(sh .claude/tkit/bin/tkit *)"]
MANIFEST = ".claude/tkit/manifest.json"


def version() -> str:
    m = re.search(r'^VERSION = "([^"]+)"', (CORE / "tkit" / "tkit.py").read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else "?"


def available_profiles() -> list[str]:
    return sorted(p.name for p in PROFILES.iterdir() if (p / "profile.toml").is_file())


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def _tree(src: Path, dest: str) -> dict[str, Path]:
    return {f"{dest}/{f.relative_to(src).as_posix()}": f for f in sorted(src.rglob("*"))
            if f.is_file() and "__pycache__" not in f.parts} if src.is_dir() else {}


def kit_files(profiles: list[str]) -> dict[str, Path]:
    """Destination path in the project -> source file in this package."""
    files = _tree(CORE / "tkit", ".claude/tkit")
    files.update(_tree(CORE / "agents", ".claude/agents"))
    files.update(_tree(CORE / "skills", ".claude/skills"))
    for p in profiles:
        pd = PROFILES / p
        files[f".claude/tkit/profiles/{p}.toml"] = pd / "profile.toml"
        if (pd / "plugin.py").is_file():
            files[f".claude/tkit/profiles/{p}.py"] = pd / "plugin.py"
        files.update(_tree(pd / "agents", ".claude/agents"))
        files.update(_tree(pd / "skills", ".claude/skills"))
    return files


class Writer:
    def __init__(self, dry: bool):
        self.dry = dry
        self.log: list[str] = []

    def write(self, path: Path, data: bytes | str, what: str):
        self.log.append(what)
        if self.dry:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)

    def remove(self, path: Path, what: str):
        self.log.append(what)
        if not self.dry and path.exists():
            shutil.rmtree(path) if path.is_dir() else path.unlink()


def _tkit_statusline(sl) -> bool:
    return isinstance(sl, dict) and STATUS_MARK in str(sl.get("command", "")) and "statusline" in str(sl.get("command", ""))


def _read_settings(proj: Path) -> dict:
    path = proj / ".claude" / "settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError as exc:
        raise SystemExit(f"{path} is not valid JSON ({exc}); fix it and run again")
    if not isinstance(data, dict):
        raise SystemExit(f"{path} does not hold a JSON object; fix it and run again")
    return data


def merge_settings(proj: Path, w: Writer, remove: bool = False, statusline: bool = True) -> bool:
    """Merge tkit's hooks, permissions, env and status line into the project settings (or take them out); a status
    line of the user's own is never replaced. Returns whether tkit's status line is set afterwards."""
    path = proj / ".claude" / "settings.json"
    data = _read_settings(proj)
    frag = json.loads((CORE / "settings.json").read_text(encoding="utf-8"))
    before = json.dumps(data, sort_keys=True)
    hooks = data.get("hooks", {})
    for event in list(hooks):  # drop earlier tkit hooks, keep everything else
        groups = []
        for g in hooks[event]:
            hs = [h for h in g.get("hooks", []) if HOOK_MARK not in h.get("command", "")]
            if hs:
                groups.append({**g, "hooks": hs})
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]
    perms = data.get("permissions", {})
    rules = {kind: [a for a in perms.get(kind, []) if a not in frag["permissions"].get(kind, []) and a not in LEGACY_RULES]
             for kind in ("allow", "ask")}
    env = data.get("env", {})
    if remove:
        for k, v in frag["env"].items():
            if env.get(k) == v:
                del env[k]
    else:
        for event, groups in frag["hooks"].items():
            hooks.setdefault(event, []).extend(groups)
        for kind in rules:
            rules[kind] += frag["permissions"].get(kind, [])
        for k, v in frag["env"].items():
            env.setdefault(k, v)
    for key, val in (("hooks", hooks), ("env", env)):
        if val:
            data[key] = val
        else:
            data.pop(key, None)
    for kind, vals in rules.items():
        if vals:
            data.setdefault("permissions", {})[kind] = vals
        elif kind in data.get("permissions", {}):
            data["permissions"].pop(kind)
    if "permissions" in data and not data["permissions"]:
        del data["permissions"]
    sl = data.get("statusLine")
    if remove or not statusline:
        if _tkit_statusline(sl):
            del data["statusLine"]
    elif sl is None:
        data["statusLine"] = frag["statusLine"]
    elif _tkit_statusline(sl):  # keep what the user set (padding, refreshInterval), bring the command up to date
        data["statusLine"] = {**frag["statusLine"], **sl, "command": frag["statusLine"]["command"]}
    else:
        w.log.append("kept your own statusLine in .claude/settings.json (tkit's: `tkit statusline`)")
    if json.dumps(data, sort_keys=True) != before:
        w.write(path, json.dumps(data, indent=2) + "\n",
                f"{'cleaned' if remove else 'merged'} .claude/settings.json (hooks, permissions, env, status line)")
    return _tkit_statusline(data.get("statusLine"))


def claude_md_block(profiles: list[str]) -> str:
    body = (CORE / "claude-md.md").read_text(encoding="utf-8").rstrip()
    for p in profiles:
        extra = PROFILES / p / "claude-md.md"
        if extra.is_file():
            body += "\n" + extra.read_text(encoding="utf-8").rstrip()
    return f"{START} utilities.toolkit.token: managed block, change .claude/tkit.toml instead -->\n{body}\n{END}"


def update_claude_md(proj: Path, profiles: list[str], w: Writer, remove: bool = False):
    path = proj / "CLAUDE.md"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    pat = re.compile(re.escape(START) + r".*?" + re.escape(END) + r"\n?", re.S)
    if remove:
        new = re.sub(r"\n{3,}", "\n\n", pat.sub("", text)).rstrip("\n")
        new = new + "\n" if new else ""
    elif pat.search(text):
        new = pat.sub(lambda m: claude_md_block(profiles) + "\n", text)
    else:
        new = (text.rstrip() + "\n\n" if text.strip() else "# CLAUDE.md\n\n") + claude_md_block(profiles) + "\n"
    if new != text:
        verb = "removed the tkit block from" if remove else "updated the tkit block in" if pat.search(text) else "added the tkit block to"
        w.write(path, new, f"{verb} CLAUDE.md")


def ensure_gitignore(proj: Path, w: Writer):
    path = proj / ".gitignore"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if ".claude/cache/" not in text.split():
        w.write(path, text + ("" if not text or text.endswith("\n") else "\n") + ".claude/cache/\n",
                "added .claude/cache/ to .gitignore")


def _profiles_from_config(proj: Path) -> list[str] | None:
    path = proj / ".claude" / "tkit.toml"
    if not path.is_file():
        return None
    m = re.search(r"(?m)^profiles\s*=\s*\[(.*?)\]", path.read_text(encoding="utf-8"))
    return re.findall(r"[\"']([^\"']+)[\"']", m.group(1)) if m else []


def install(project: str, profiles: list[str] | None, force=False, dry=False, claude_md=True,
            statusline: bool | None = None) -> int:
    proj = Path(project).resolve()
    if not proj.is_dir():
        raise SystemExit(f"{proj} is not a directory")
    manifest = json.loads((proj / MANIFEST).read_text(encoding="utf-8")) if (proj / MANIFEST).is_file() else {}
    explicit = profiles is not None
    if profiles is None:
        profiles = manifest.get("profiles") or _profiles_from_config(proj) or []
    unknown = [p for p in profiles if p not in available_profiles()]
    if unknown:
        raise SystemExit(f"unknown profile(s): {', '.join(unknown)}. Available: {', '.join(available_profiles())}")
    w = Writer(dry)
    known = manifest.get("files", {})
    new_manifest: dict[str, str] = {}
    kept: list[str] = []
    files = kit_files(profiles)
    for dest, src in files.items():
        target = proj / dest
        data = src.read_bytes()
        if target.is_file():
            cur = target.read_bytes()
            if cur == data:
                new_manifest[dest] = _sha1(data)
                continue
            if not force and (dest not in known or _sha1(cur) != known[dest]):
                kept.append(f"{dest} ({'yours, not from the toolkit' if dest not in known else 'changed locally'})")
                continue
        w.write(target, data, f"{'updated' if target.exists() else 'added'} {dest}")
        new_manifest[dest] = _sha1(data)
    for dest, h in known.items():  # files of an earlier install that the kit no longer has (e.g. a dropped profile)
        t = proj / dest
        if dest not in files and t.is_file() and _sha1(t.read_bytes()) == h:
            w.remove(t, f"removed {dest}")
    if not dry and os.name == "posix":
        for f in (proj / ".claude" / "tkit" / "bin").glob("*"):
            f.chmod(0o755)
    if statusline is None:  # keep the earlier choice: a status line the user removed or replaced stays as it is
        prev = manifest.get("statusline")
        statusline = prev is None or (prev is True and _tkit_statusline(_read_settings(proj).get("statusLine")))
    statusline = merge_settings(proj, w, statusline=statusline)
    if claude_md:
        update_claude_md(proj, profiles, w)
    ensure_gitignore(proj, w)
    cfg = proj / ".claude" / "tkit.toml"
    if not cfg.is_file():
        if dry:
            w.log.append("would write .claude/tkit.toml (detected targets)")
        else:
            r = subprocess.run([sys.executable, str(proj / ".claude/tkit/tkit.py"), "init", "--write",
                                f"--profile={','.join(profiles)}"], env={**os.environ, "TKIT_ROOT": str(proj)},
                               capture_output=True, text=True)
            w.log.append(r.stdout.strip() or r.stderr.strip())
    elif explicit:
        text = cfg.read_text(encoding="utf-8")
        line = "profiles = [" + ", ".join(f'"{p}"' for p in profiles) + "]"
        new = re.sub(r"(?m)^profiles\s*=.*$", line, text) if re.search(r"(?m)^profiles\s*=", text) else f"{line}\n{text}"
        if new != text:
            w.write(cfg, new, f"set {line} in .claude/tkit.toml")
    w.write(proj / MANIFEST, json.dumps({"version": version(), "profiles": profiles, "statusline": statusline,
                                         "files": new_manifest}, indent=1) + "\n", f"wrote {MANIFEST}")
    print(f"{'[dry run] ' if dry else ''}tkit {version()} -> {proj} (profiles: {', '.join(profiles) or 'core only'})")
    for line in w.log:
        print(f"  {line}")
    for k in kept:
        print(f"  kept {k}; --force overwrites it")
    if not dry:
        print("\nNext:\n  1. commit .claude/ and CLAUDE.md (the setup travels with the repo)\n"
              "  2. in Claude Code: /tkit-tune (fills in targets), and /slim-claude-md if doctor flags CLAUDE.md\n"
              "  3. check: python3 .claude/tkit/tkit.py doctor\n")
        subprocess.run([sys.executable, str(proj / ".claude/tkit/tkit.py"), "doctor"], env={**os.environ, "TKIT_ROOT": str(proj)})
    return 0


def uninstall(project: str, purge=False, dry=False) -> int:
    proj = Path(project).resolve()
    manifest = json.loads((proj / MANIFEST).read_text(encoding="utf-8")) if (proj / MANIFEST).is_file() else {}
    w = Writer(dry)
    for dest, h in manifest.get("files", {}).items():
        t = proj / dest
        if t.is_file():
            if _sha1(t.read_bytes()) == h:
                w.remove(t, f"removed {dest}")
            else:
                w.log.append(f"kept {dest} (changed locally)")
    if (proj / MANIFEST).is_file():
        w.remove(proj / MANIFEST, f"removed {MANIFEST}")
    if (proj / ".claude" / "cache" / "tkit").is_dir():
        w.remove(proj / ".claude" / "cache" / "tkit", "removed .claude/cache/tkit/")
    if not dry:  # folders the kit created and that are empty now
        for base in (proj / ".claude" / "tkit", proj / ".claude" / "skills", proj / ".claude" / "agents"):
            if base.is_dir():
                for d in sorted((p for p in base.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)) + [base]:
                    if not any(d.iterdir()):
                        d.rmdir()
    merge_settings(proj, w, remove=True)
    update_claude_md(proj, [], w, remove=True)
    if purge and (proj / ".claude" / "tkit.toml").is_file():
        w.remove(proj / ".claude" / "tkit.toml", "removed .claude/tkit.toml")
    print(f"{'[dry run] ' if dry else ''}tkit removed from {proj}")
    for line in w.log:
        print(f"  {line}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="token-toolkit", description="Install tkit, the token toolkit for Claude Code.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("install", "update"):
        sp = sub.add_parser(name, help=f"{name} tkit in a project")
        sp.add_argument("project", nargs="?", default=".")
        sp.add_argument("--force", action="store_true", help="overwrite kit files you changed")
        sp.add_argument("--dry-run", action="store_true")
        sl = sp.add_mutually_exclusive_group()
        sl.add_argument("--statusline", dest="statusline", action="store_const", const=True, default=None,
                        help="set tkit's status line (cost, context, $ per request) unless you have your own")
        sl.add_argument("--no-statusline", dest="statusline", action="store_const", const=False,
                        help="leave the status line out (default: keep the earlier choice)")
        if name == "install":
            sp.add_argument("--profile", action="append", help=f"one of: {', '.join(available_profiles())} (repeatable)")
            sp.add_argument("--no-claude-md", action="store_true", help="don't add the tkit block to CLAUDE.md")
    sp = sub.add_parser("uninstall", help="remove tkit from a project")
    sp.add_argument("project", nargs="?", default=".")
    sp.add_argument("--purge", action="store_true", help="also remove .claude/tkit.toml")
    sp.add_argument("--dry-run", action="store_true")
    sp = sub.add_parser("workspace", help="hooks for a folder that holds several repositories with tkit")
    sp.add_argument("dir", nargs="?", default=".")
    sp.add_argument("--uninstall", action="store_true")
    sub.add_parser("profiles", help="list the profiles")
    a = ap.parse_args(argv)
    if a.cmd == "workspace":
        return subprocess.run([sys.executable, str(CORE / "tkit" / "tkit.py"), "workspace",
                               "uninstall" if a.uninstall else "install", str(Path(a.dir).resolve())]).returncode
    if a.cmd == "profiles":
        for p in available_profiles():
            first = (PROFILES / p / "profile.toml").read_text(encoding="utf-8").splitlines()[0].lstrip("# ")
            print(f"{p:<10} {first}")
        return 0
    if a.cmd == "uninstall":
        return uninstall(a.project, a.purge, a.dry_run)
    profiles = [x for p in (getattr(a, "profile", None) or []) for x in p.split(",")] or None
    return install(a.project, profiles, a.force, a.dry_run, not getattr(a, "no_claude_md", False), a.statusline)


if __name__ == "__main__":
    sys.exit(main())
