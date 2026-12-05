"""End-to-end tests: install tkit (core + cad profile) into a small fake CAD project and use it like Claude would."""
from __future__ import annotations

import json
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from token_toolkit import install as installer

PARAMS = '''"""All dimensions of the test part (mm)."""

# ---------------------------------------------------------------- box
WIDTH = 10.0                # width of the box
                            # (a continued comment)
HEIGHT = 4.0                # height
# ---------------------------------------------------------------- holes
HOLE_D = 3.3
''' + "".join(f"FILLER_{i} = {i}\n" for i in range(40))

PART = '''"""The box part: its volume and outline."""
import params as P


def volume():
    return P.WIDTH * P.WIDTH * P.HEIGHT


class Box:
    def area(self):
        return P.WIDTH ** 2
'''

BUILD = r'''"""Build the box: STEP, STL and DXF exports, a part list and the checks."""
import json, os, struct, sys, time
import params as P
import part

OUT = sys.argv[1] if len(sys.argv) > 1 else "out"
for d in ("step", "stl", "dxf"):
    os.makedirs(f"{OUT}/{d}", exist_ok=True)
stamp = time.strftime("%Y-%m-%dT%H:%M:%S") + f".{time.time_ns()}"
w, h = P.WIDTH, P.HEIGHT
open(f"{OUT}/step/box.step", "w").write(
    "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('box'),'2;1');\n"
    f"FILE_NAME('box','{stamp}',('Author'),(''),'test','test','');\n"
    "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\nENDSEC;\nDATA;\n"
    "#1 = PRODUCT('box','box','',(#2));\n#3 = MANIFOLD_SOLID_BREP('',#4);\n"
    f"#10 = CARTESIAN_POINT('',(0.,0.,0.));\n#11 = VERTEX_POINT('',#10);\n"
    f"#12 = CARTESIAN_POINT('',({w},{w},{h}));\n#13 = VERTEX_POINT('',#12);\n"
    "#14 = CARTESIAN_POINT('',(-500.,0.,0.));\n"
    + "".join(f"#{100 + i} = CARTESIAN_POINT('',(0.,0.,0.));\n" for i in range(150)) +  # a real export is > 4 KB
    "#20 = (LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.));\nENDSEC;\nEND-ISO-10303-21;\n")
v = [(x * w, y * w, z * h) for x in (0, 1) for y in (0, 1) for z in (0, 1)]
faces = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
tris = [t for a, b, c, d in faces for t in ((a, b, c), (a, c, d))]
with open(f"{OUT}/stl/box.stl", "wb") as f:
    f.write(b"box".ljust(80, b" ") + struct.pack("<I", len(tris)))
    for t in tris:
        f.write(struct.pack("<12fH", 0, 0, 0, *v[t[0]], *v[t[1]], *v[t[2]], 0))
open(f"{OUT}/dxf/box.dxf", "w").write(
    f"0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n4\n9\n$TDUPDATE\n40\n{time.time()}\n0\nENDSEC\n"
    f"0\nSECTION\n2\nENTITIES\n0\nCIRCLE\n8\n0\n10\n0\n20\n0\n40\n{P.HOLE_D / 2}\n"
    f"0\nLWPOLYLINE\n8\n0\n10\n-5\n20\n-5\n10\n{w}\n20\n{w}\n0\nENDSEC\n0\nEOF\n")
json.dump({"parts": [{"part": "box", "mass_g": round(part.volume() * 1.0, 1)}], "gap_mm": 2.0},
          open(f"{OUT}/parts.json", "w"))
print("interference: 0 overlapping pairs")
for i in range(30):
    print(f"detail line {i}")
ok = P.WIDTH > 0
print("ALL CHECKS PASSED" if ok else "CHECKS FAILED")
sys.exit(0 if ok else 1)
'''

CONFIG = '''profiles = ["cad"]

[project]
source_dirs = ["scripts"]
doc_globs = ["*.md"]

[guards]
large_file_lines = 30

[targets.box]
cmd = "{py} scripts/build.py out"
success = "ALL CHECKS PASSED"
metrics = ["out/parts.json"]
timeout = 120

[targets.box.publish]
"out/step/*.step" = "cad/step/"
"out/stl/*.stl" = "cad/stl/"
"out/dxf/*.dxf" = "cad/dxf/"
"out/parts.json" = "cad/parts.json"
'''


@pytest.fixture()
def proj(tmp_path: Path) -> Path:
    p = tmp_path / "boxproject"
    (p / "scripts").mkdir(parents=True)
    (p / "scripts" / "params.py").write_text(PARAMS)
    (p / "scripts" / "part.py").write_text(PART)
    (p / "scripts" / "build.py").write_text(BUILD)
    (p / "README.md").write_text("# Box\n\nA box.\n\n## Build\n\nRun it.\n\n```\n# not a heading\n```\n\n## Parts\n\nOne box, WIDTH wide.\n")
    (p / "CLAUDE.md").write_text("# CLAUDE.md\n\nThe box project. Keep it simple.\n")
    (p / ".claude").mkdir()
    (p / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash(ls *)"]},
                                                             "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}))
    installer.main(["install", str(p), "--profile", "cad"])
    (p / ".claude" / "tkit.toml").write_text(CONFIG.replace("{py}", Path(sys.executable).as_posix()))
    return p


def tkit(p: Path, *args: str, stdin: str | None = None, env: dict | None = None) -> str:
    r = subprocess.run([sys.executable, str(p / ".claude" / "tkit" / "tkit.py"), *args], cwd=p, input=stdin,
                       capture_output=True, text=True, encoding="utf-8", env={**os.environ, **(env or {})}, timeout=300)
    return r.stdout + r.stderr


def hook(p: Path, event: str, payload: dict) -> dict | None:
    out = tkit(p, "hook", event, stdin=json.dumps(payload)).strip()
    return json.loads(out) if out else None


def read(p: Path, rel: str, agent: str | None = None, **kw) -> dict | None:
    data = {"session_id": "s1", "tool_name": "Read", "tool_input": {"file_path": str(p / rel), **kw}}
    if agent:
        data["agent_id"] = agent
    return hook(p, "pre-tool", data)


def denied(out: dict | None) -> bool:
    return bool(out) and out["hookSpecificOutput"]["permissionDecision"] == "deny"


# ------------------------------------------------------------------------------------------------- install
def test_install_merges_and_is_idempotent(proj: Path):
    s = json.loads((proj / ".claude" / "settings.json").read_text())
    assert "Bash(ls *)" in s["permissions"]["allow"] and "Bash(tkit find *)" in s["permissions"]["allow"]
    # look-ups are pre-approved, `tkit run` (runs the commands in tkit.toml) is not; changing tkit's config asks
    assert not any(r.startswith(("Bash(tkit run", "Bash(tkit *")) for r in s["permissions"]["allow"])
    assert "Edit(**/.claude/tkit.toml)" in s["permissions"]["ask"]
    assert s["hooks"]["Stop"][0]["hooks"][0]["command"] == "echo mine"
    assert any(".claude/tkit/bin/hook" in h["command"] for g in s["hooks"]["PreToolUse"] for h in g["hooks"])
    assert "user-prompt" in s["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
    assert s["statusLine"]["command"].endswith('.claude/tkit/bin/tkit" statusline')
    assert s["env"]["CLAUDE_CODE_SUBAGENT_MODEL"] == "sonnet"
    for f in ("agents/Explore.md", "agents/task-runner.md", "agents/cad-visual-check.md", "skills/cad-release/SKILL.md",
              "tkit/profiles/cad.py", "tkit/bin/tkit"):
        assert (proj / ".claude" / f).is_file(), f
    claude = (proj / "CLAUDE.md").read_text()
    assert claude.startswith("# CLAUDE.md\n\nThe box project.") and claude.count("<!-- tkit:start") == 1
    assert ".claude/cache/" in (proj / ".gitignore").read_text()
    installer.main(["install", str(proj), "--profile", "cad"])  # second run: nothing duplicated
    s2 = json.loads((proj / ".claude" / "settings.json").read_text())
    assert s2 == s and (proj / "CLAUDE.md").read_text() == claude


def test_install_keeps_local_changes(proj: Path, capsys):
    agent = proj / ".claude" / "agents" / "Explore.md"
    agent.write_text(agent.read_text().replace("model: haiku", "model: sonnet"))
    installer.main(["update", str(proj)])
    assert "model: sonnet" in agent.read_text()
    assert "changed locally" in capsys.readouterr().out
    installer.main(["update", str(proj), "--force"])
    assert "model: haiku" in agent.read_text()


def test_uninstall_restores(proj: Path):
    installer.main(["uninstall", str(proj)])
    s = json.loads((proj / ".claude" / "settings.json").read_text())
    assert s == {"permissions": {"allow": ["Bash(ls *)"]},
                 "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}
    assert (proj / "CLAUDE.md").read_text() == "# CLAUDE.md\n\nThe box project. Keep it simple.\n"
    assert not (proj / ".claude" / "tkit").exists() and not (proj / ".claude" / "agents").exists()


def test_init_detects_build_target(tmp_path: Path):
    p = tmp_path / "fresh"
    (p / "src").mkdir(parents=True)
    (p / "src" / "build_frame.py").write_text('"""Frame."""\nprint("ALL CHECKS PASSED")\n')
    installer.main(["install", str(p), "--profile", "cad"])
    cfg = (p / ".claude" / "tkit.toml").read_text()
    assert "[targets.frame]" in cfg and 'success = "ALL CHECKS PASSED"' in cfg and 'source_dirs = ["src"]' in cfg


# ------------------------------------------------------------------------------------------------- look-up
def test_map_outline_find_show_impact(proj: Path):
    m = tkit(proj, "map")
    assert "scripts/part.py" in m and "The box part: its volume and outline." in m and "box: never run" in m
    o = tkit(proj, "outline", "scripts/params.py")
    assert "§ box: WIDTH HEIGHT" in o and "§ holes: HOLE_D FILLER_0" in o
    o = tkit(proj, "outline", "README.md")
    assert "## Build" in o and "not a heading" not in o
    f = tkit(proj, "find", "P.WIDTH")
    assert "WIDTH: const at scripts/params.py:4-5" in f and "(a continued comment)" in f
    assert "scripts/part.py:6" in f and "docs: README.md 1" in f
    assert "def area" in tkit(proj, "show", "scripts/part.py", "Box.area")
    assert "One box" in tkit(proj, "show", "README.md", "parts")
    imp = tkit(proj, "impact", "scripts/params.py")
    assert "scripts/build.py" in imp and "feeds targets: box" in imp
    assert "not found" in tkit(proj, "find", "NOPE_NOTHING")


# ------------------------------------------------------------------------------------------------- targets
def test_run_skip_metrics_fail_publish(proj: Path):
    out = tkit(proj, "run", "box")
    assert "box: PASS" in out and "0 overlapping pairs" in out and "detail line 5" not in out
    assert "metrics: baseline stored" in out
    assert "up to date" in tkit(proj, "run", "box")
    assert "nothing to run" in tkit(proj, "run", "affected")
    pub = tkit(proj, "publish", "box")
    assert "copied 4 new, 0 changed" in pub
    params = proj / "scripts" / "params.py"
    params.write_text(params.read_text().replace("WIDTH = 10.0", "WIDTH = 12.50"))  # new size: no stale .pyc
    assert "changed: params.py" in tkit(proj, "status")
    assert "not publishing" in tkit(proj, "publish", "box") or "stale" in tkit(proj, "publish", "box")
    out = tkit(proj, "run", "affected")
    assert "box: PASS" in out and "parts[box].mass_g: 400.0 -> 625.0 (+225)" in out
    pub = tkit(proj, "publish", "box")
    assert "copied 0 new, 4 changed" in pub
    tkit(proj, "run", "box", "--force")  # same geometry, new timestamps in STEP and DXF
    assert "0 new, 0 changed; 4 unchanged" in tkit(proj, "publish", "box")
    params.write_text(params.read_text().replace("WIDTH = 12.50", "WIDTH = -1.0"))
    out = tkit(proj, "run", "box")
    assert "box: FAIL" in out and "no line matching" in out and "CHECKS FAILED" in out
    assert "CHECKS FAILED" in tkit(proj, "log", "box", "--grep=FAILED")


def test_detach_and_wait(proj: Path):
    assert "started in the background" in tkit(proj, "run", "box", "--detach")
    out = ""
    for _ in range(10):
        out = tkit(proj, "wait", "--max=30")
        if "still running" not in out:
            break
    assert "done" in out and "box: PASS" in out


def test_info(proj: Path):
    tkit(proj, "run", "box")
    out = tkit(proj, "info", "out/stl/box.stl", "out/step/box.step", "out/dxf/box.dxf", "out/parts.json")
    assert "STL binary: 12 triangles" in out and "extent 10 x 10 x 4" in out and "volume 0.40 cm3" in out
    assert "1 solids" in out and "products (1): box" in out and "extent 10 x 10 x 4 mm" in out  # not -500: vertices only
    assert "1 CIRCLE" in out and "units mm" in out and "circles: 1 x d3.3" in out
    png = proj / "x.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", 800, 535) + b"\0" * 20)
    assert "800 x 535 px, ~570 tokens" in tkit(proj, "info", "x.png")


def test_coverage(proj: Path):
    old = proj / "old.md"
    old.write_text("# Rules\n\n- The housing is milled from 6061 aluminium.\n- Every edge gets a 0.6 mm chamfer, always.\n")
    new = proj / "new.md"
    new.write_text("Rules: the housing is milled.\n\n- Every edge gets a 0.6 mm chamfer,\n  always.\n")
    out = tkit(proj, "coverage", str(old), str(new))
    assert "1 of 2" in out and "6061" in out


# ------------------------------------------------------------------------------------------------- hooks
def test_session_start_injects_map_and_path(proj: Path, tmp_path: Path):
    envf = tmp_path / "env.sh"
    envf.write_text("")
    out = tkit(proj, "hook", "session-start", stdin=json.dumps({"session_id": "s1", "source": "startup"}),
               env={"CLAUDE_ENV_FILE": str(envf)})
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "tkit map" in ctx and "scripts/params.py" in ctx
    assert ".claude/tkit/bin" in envf.read_text()
    assert tkit(proj, "hook", "session-start", stdin=json.dumps({"source": "resume"})).strip() == ""


def test_read_guards(proj: Path):
    big = read(proj, "scripts/params.py")
    assert denied(big) and "L3-6  § box: WIDTH HEIGHT" in big["hookSpecificOutput"]["permissionDecisionReason"]
    assert read(proj, "scripts/params.py") is None          # repeated: goes through
    assert denied(read(proj, "scripts/params.py"))          # now a duplicate of an unchanged file
    assert denied(read(proj, "scripts/params.py", offset=3, limit=5))  # covered by the whole read
    assert read(proj, "scripts/part.py") is None            # small file
    assert denied(read(proj, "scripts/part.py"))
    assert read(proj, "scripts/part.py", agent="sub1") is None  # a subagent has its own context
    (proj / "scripts" / "part.py").write_text(PART + "\n# changed\n")
    assert read(proj, "scripts/part.py") is None            # changed since: fine
    hook(proj, "session-start", {"session_id": "s1", "source": "compact"})
    assert read(proj, "scripts/params.py", offset=1, limit=10) is None  # context was compacted: ledger reset


def test_artifact_and_bash_guards(proj: Path):
    tkit(proj, "run", "box")
    assert denied(read(proj, "out/step/box.step"))
    assert read(proj, "out/step/box.step", limit=20) is None
    (proj / "out" / "small.dxf").write_text("0\nEOF\n")  # a small text artifact costs less than its summary
    assert read(proj, "out/small.dxf") is None
    (proj / "out" / "small.stl").write_bytes(b"\0" * 100)  # binary: no use raw, however small
    assert denied(read(proj, "out/small.stl"))
    bash = lambda c: hook(proj, "pre-tool", {"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": c}})
    assert denied(bash("cat out/stl/box.stl"))
    assert bash("head -n 5 out/step/box.step") is None
    assert bash("ls out/step") is None
    assert denied(bash("cat scripts/params.py"))
    assert bash("cat scripts/params.py") is None            # repeated
    assert bash("cat scripts/params.py | grep WIDTH") is None
    cmd = f"{Path(sys.executable).as_posix()} scripts/build.py out 2>&1 | tail -20"
    first = bash(cmd)
    assert denied(first) and "tkit run box" in first["hookSpecificOutput"]["permissionDecisionReason"]
    assert bash("python3 scripts/build.py out") is None     # repeated (another spelling of it): runs raw
    assert bash("python3 scripts/build.py out --verbose") is None  # not the target's command
    assert bash("tkit run box") is None
    grep = {"session_id": "s1", "tool_name": "Grep", "tool_input": {"pattern": "PRODUCT", "glob": "*.step", "output_mode": "content"}}
    assert denied(hook(proj, "pre-tool", grep))
    grep["tool_input"]["output_mode"] = "files_with_matches"
    assert hook(proj, "pre-tool", grep) is None


def test_hook_never_fails(proj: Path):
    r = subprocess.run([sys.executable, str(proj / ".claude/tkit/tkit.py"), "hook", "pre-tool"], cwd=proj,
                       input="not json", capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == ""
    (proj / ".claude" / "tkit.toml").write_text("this is = = not toml")
    r = subprocess.run([sys.executable, str(proj / ".claude/tkit/tkit.py"), "hook", "pre-tool"], cwd=proj,
                       input=json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(proj / "README.md")}}),
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == ""
    assert "pre-tool" in (proj / ".claude/cache/tkit/hook-errors.log").read_text()


# ------------------------------------------------------------------------------------------------- 1.1: targets
def _pyproject(p: Path) -> None:
    (p / "pyproject.toml").write_text('[project]\nname = "x"\n\n[dependency-groups]\ndev = ["pytest", "ruff"]\n')


def test_tests_target_follows_the_code_it_tests(tmp_path: Path):
    p = tmp_path / "lib"
    (p / "src").mkdir(parents=True)
    (p / "tests").mkdir()
    (p / "src" / "mod.py").write_text('"""Module."""\nimport helper\n\n\ndef f():\n    return helper.g()\n')
    (p / "src" / "helper.py").write_text('"""Helper."""\n\n\ndef g():\n    return 1\n')
    (p / "tests" / "conftest.py").write_text("import sys\nsys.path.insert(0, 'src')\n")
    (p / "tests" / "test_mod.py").write_text("import mod\n\n\ndef test_f():\n    assert mod.f() == 1\n")
    (p / "README.md").write_text("# Lib\n")
    (p / "config").mkdir()  # a config folder with code is a source folder and a config folder: listed once
    (p / "config" / "settings.py").write_text('"""Settings."""\nLIMIT = 3\n')
    _pyproject(p)
    installer.main(["install", str(p)])
    cfg = (p / ".claude" / "tkit.toml").read_text()
    assert "[targets.tests]" in cfg and '"src/**/*"' in cfg and '"pyproject.toml"' in cfg
    tests_inputs = re.search(r"(?ms)^\[targets\.tests\].*?^inputs = (\[.*?\])$", cfg).group(1)
    assert tests_inputs.count('"config/**/*"') == 1, tests_inputs
    assert "[targets.lint]" in cfg and "ruff check" in cfg
    imp = tkit(p, "impact", "src/helper.py")  # helper is imported by mod, which the test imports
    assert "feeds targets: tests, lint" in imp or "feeds targets: tests" in imp


def test_profiles_combine_and_project_lists_extend(proj: Path):
    cfg = proj / ".claude" / "tkit.toml"
    cfg.write_text(cfg.read_text().replace('profiles = ["cad"]', 'profiles = ["cad", "data"]').replace(
        "[guards]", '[guards]\n').replace('doc_globs = ["*.md"]',
                                           'doc_globs = ["*.md"]\nartifact_globs = ["!*.obj", "extra/*.bin"]'))
    (proj / ".claude" / "tkit" / "profiles" / "data.toml").write_bytes(
        (Path(installer.PROFILES) / "data" / "profile.toml").read_bytes())
    big = "x" * 5000 + "\n"  # above small_artifact_bytes: small text artifacts are read like any file
    for f, body in (("out/a.step", big), ("data/a.json", big), ("m.obj", big), ("extra/a.bin", big)):
        (proj / f).parent.mkdir(parents=True, exist_ok=True)
        (proj / f).write_text(body)
    assert denied(read(proj, "out/a.step"))      # cad
    assert denied(read(proj, "data/a.json"))     # data
    assert denied(read(proj, "extra/a.bin"))     # project, added
    assert read(proj, "m.obj") is None           # cad's *.obj removed by the project


# ------------------------------------------------------------------------------------------------- 1.1: safety
def test_lookups_stay_inside_the_project(proj: Path, tmp_path: Path):
    outside = tmp_path / "secret.txt"
    outside.write_text("TOKEN=abc\n")
    assert "outside this project" in tkit(proj, "show", str(outside), "L1-1")
    assert "abc" not in tkit(proj, "info", str(outside)) + tkit(proj, "outline", str(outside))
    (proj / ".env").write_text("API_KEY=xyz\n")
    (proj / ".env.example").write_text("API_KEY=\n")
    assert "secrets file" in tkit(proj, "show", ".env", "L1-1") and "xyz" not in tkit(proj, "show", ".env", "L1-1")
    assert "API_KEY=" in tkit(proj, "show", ".env.example", "L1-1")
    assert "outside this project" in tkit(proj, "coverage", str(outside), "README.md")


def test_update_drops_the_broad_v1_permission(proj: Path):
    s = proj / ".claude" / "settings.json"
    data = json.loads(s.read_text())
    data["permissions"]["allow"] += ["Bash(tkit *)", "Bash(sh .claude/tkit/bin/tkit *)"]
    s.write_text(json.dumps(data))
    installer.main(["update", str(proj)])
    allow = json.loads(s.read_text())["permissions"]["allow"]
    assert "Bash(tkit *)" not in allow and "Bash(tkit show *)" in allow and "Bash(ls *)" in allow


# ------------------------------------------------------------------------------------------------- 1.1: data, ml
@pytest.fixture()
def dproj(tmp_path: Path) -> Path:
    p = tmp_path / "dataproject"
    (p / "src").mkdir(parents=True)
    (p / "src" / "collect.py").write_text('"""Collector."""\nSOURCE_ID = "feed"\n')
    (p / "data" / "items").mkdir(parents=True)
    recs = [{"record_id": f"r{i}", "source_id": "feed" if i % 3 else "api", "observed_at": f"2026-10-{i % 28 + 1:02d}",
             "score": i / 10, "tags": ["a"] * (i % 3)} for i in range(60)]
    (p / "data" / "items" / "items.json").write_text("[\n" + ",\n".join(json.dumps(r) for r in recs) + "\n]\n")
    (p / "data" / "state.json").write_text(json.dumps({"version": 1, "items": {f"u{i}": {"first_seen": "2026-11-0"
                                                                                       f"{i % 9 + 1}"} for i in range(9)}}, indent=1))
    (p / "data" / "log.jsonl").write_text("".join(json.dumps({"run": i, "ok": i % 2 == 0}) + "\n" for i in range(5)))
    (p / "data" / "list.csv").write_text("Market:;XETR\nDate:;30.11.2026\nName;ISIN;Price\nA;DE1;1,5\nB;DE2;2\nC;DE3;\n")
    installer.main(["install", str(p), "--profile", "data", "--profile", "ml"])
    return p


def test_data_info_and_map(dproj: Path):
    out = tkit(dproj, "info", "data/items/items.json")
    assert "JSON array, one record per line" in out and "60 records, 5 fields" in out
    assert "source_id: str, 100%, 2 distinct: feed (40), api (20)" in out
    assert "observed_at: str, 100%, 2026-10-01..2026-10-28" in out and "score: float, 100%, 0..5.9" in out
    out = tkit(dproj, "info", "data/state.json")
    assert "records at items.*" in out and "9 records" in out
    assert "5 records" in tkit(dproj, "info", "data/log.jsonl")
    out = tkit(dproj, "info", "data/list.csv")
    assert "semicolon-separated, 3 columns, 2 preamble lines" in out and "3 rows" in out and "ISIN" in out
    out = tkit(dproj, "info", str(Path(__file__).parent / "fixtures" / "small.parquet"))
    assert "outside this project" in out
    shutil_copy(Path(__file__).parent / "fixtures" / "small.parquet", dproj / "data" / "small.parquet")
    out = tkit(dproj, "info", "data/small.parquet")
    assert "Parquet: 3 rows, 2 row groups, 6 columns" in out and "record_id: string" in out and "tags: list" in out
    m = tkit(dproj, "map")
    assert "Data and artifacts" in m and "data/ 5 files" in m and "items" in m
    assert denied(read(dproj, "data/items/items.json"))
    assert read(dproj, "data/items/items.json", limit=20) is None


def test_sqlite_and_xlsx_info(dproj: Path):
    import sqlite3
    import zipfile
    con = sqlite3.connect(dproj / "data" / "db.sqlite")
    con.execute("create table t (a int, b text)")
    con.executemany("insert into t values (?, ?)", [(1, "x"), (2, "y")])
    con.commit()
    con.close()
    assert "t: 2 rows; a, b" in tkit(dproj, "info", "data/db.sqlite")
    with zipfile.ZipFile(dproj / "data" / "book.xlsx", "w") as z:
        z.writestr("xl/workbook.xml", '<workbook><sheets><sheet name="Votes" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", '<worksheet><dimension ref="A1:K200"/></worksheet>')
    assert "Votes: A1:K200" in tkit(dproj, "info", "data/book.xlsx")


def test_grep_guard_over_data_folders(dproj: Path):
    def grep(**kw):
        return hook(dproj, "pre-tool", {"session_id": "s1", "cwd": str(dproj), "tool_name": "Grep",
                                        "tool_input": {"pattern": "source_id", "output_mode": "content", **kw}})
    first = grep()
    assert denied(first) and "data/" in first["hookSpecificOutput"]["permissionDecisionReason"]
    assert grep() is None                                   # repeated: goes through
    assert grep(path="src") is None and grep(glob="*.py") is None and grep(glob="!data/**") is None
    assert grep(head_limit=10) is None
    assert denied(grep(path="data/items", glob="*.json", head_limit=100))
    assert hook(dproj, "pre-tool", {"session_id": "s1", "tool_name": "Grep",
                                    "tool_input": {"pattern": "x", "output_mode": "count"}}) is None


def test_ml_info_reads_pickles_without_loading_them(dproj: Path):
    import collections
    import pickle
    (dproj / "model.pkl").write_bytes(pickle.dumps(collections.OrderedDict(a=1)))
    out = tkit(dproj, "info", "model.pkl")
    assert "Not loaded" in out and "collections.OrderedDict" in out and "WARNING" not in out
    (dproj / "evil.pkl").write_bytes(b"cos\nsystem\n(S'echo pwned'\ntR.")  # never loaded, only scanned
    out = tkit(dproj, "info", "evil.pkl")
    assert "WARNING" in out and "os.system" in out and "pwned" not in (dproj / "model.pkl").read_text(errors="ignore")
    head = "{'descr': '<f8', 'fortran_order': False, 'shape': (2, 3), }"
    head += " " * (63 - len(head)) + "\n"
    (dproj / "a.npy").write_bytes(b"\x93NUMPY\x01\x00" + struct.pack("<H", len(head)) + head.encode() + b"\0" * 48)
    assert "shape (2, 3), dtype <f8" in tkit(dproj, "info", "a.npy")
    header = json.dumps({"w": {"dtype": "F32", "shape": [4, 5], "data_offsets": [0, 80]}}).encode()
    (dproj / "m.safetensors").write_bytes(struct.pack("<Q", len(header)) + header + b"\0" * 80)
    assert "1 tensors, 20 parameters" in tkit(dproj, "info", "m.safetensors")
    assert denied(read(dproj, "model.pkl"))


def shutil_copy(a: Path, b: Path) -> None:
    b.write_bytes(a.read_bytes())


# ------------------------------------------------------------------------------------------------- 1.1: workspace
def test_workspace_routes_calls_to_the_right_repository(tmp_path: Path):
    ws = tmp_path / "ws"
    for name in ("alpha", "beta"):
        p = ws / name
        (p / "src").mkdir(parents=True)
        (p / "src" / "big.py").write_text(f'"""{name} module."""\n' + "".join(f"X{i} = {i}\n" for i in range(400)))
        installer.main(["install", str(p)])
    assert installer.main(["workspace", str(ws)]) == 0
    s = json.loads((ws / ".claude" / "settings.json").read_text())
    assert ".claude/tkit-workspace/bin/hook" in json.dumps(s["hooks"]) and "Bash(tkit find *)" in s["permissions"]["allow"]
    wpy = ws / ".claude" / "tkit-workspace" / "tkit.py"

    def wshook(event: str, payload: dict) -> dict | None:
        r = subprocess.run([sys.executable, str(wpy), "workspace", "hook", event], cwd=ws, input=json.dumps(payload),
                           capture_output=True, text=True, timeout=60)
        return json.loads(r.stdout) if r.stdout.strip() else None

    start = wshook("session-start", {"session_id": "w1", "source": "startup"})
    ctx = start["hookSpecificOutput"]["additionalContext"]
    assert "alpha" in ctx and "beta" in ctx and "tkit map" in ctx
    out = wshook("pre-tool", {"session_id": "w1", "cwd": str(ws), "tool_name": "Read",
                              "tool_input": {"file_path": str(ws / "beta" / "src" / "big.py")}})
    assert denied(out) and "beta module" in out["hookSpecificOutput"]["permissionDecisionReason"]
    out = wshook("pre-tool", {"session_id": "w1", "cwd": str(ws), "tool_name": "Bash",
                              "tool_input": {"command": "cd alpha && cat src/big.py"}})
    assert denied(out) and "src/big.py has 401 lines" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert wshook("pre-tool", {"session_id": "w1", "cwd": str(ws), "tool_name": "Bash",
                               "tool_input": {"command": "ls"}}) is None
    if os.name == "posix":
        r = subprocess.run(["sh", str(ws / ".claude" / "tkit-workspace" / "bin" / "tkit"), "map"], cwd=ws / "beta" / "src",
                           capture_output=True, text=True, timeout=60)
        assert "tkit map · beta" in r.stdout
    assert installer.main(["workspace", str(ws), "--uninstall"]) == 0
    assert not (ws / ".claude" / "tkit-workspace").exists()


# ------------------------------------------------------------------------------------------------- 1.2: review fixes
def test_workspace_runs_only_the_recorded_repositories(tmp_path: Path):
    ws = tmp_path / "ws"
    alpha = ws / "alpha"
    (alpha / "src").mkdir(parents=True)
    (alpha / "src" / "a.py").write_text('"""Alpha."""\n')
    (alpha / "data").mkdir()
    (alpha / "data" / "big.json").write_text("[\n" + ",\n".join(f'{{"k": {i}}}' for i in range(1000)) + "\n]\n")
    installer.main(["install", str(alpha), "--profile", "data"])
    (ws / "beta" / "src").mkdir(parents=True)
    (ws / "beta" / "src" / "b.py").write_text('"""Beta."""\n')
    installer.main(["install", str(ws / "beta")])
    settings = ws / ".claude" / "settings.json"
    mine = {"includeCoAuthoredBy": False, "cleanupPeriodDays": 0, "permissions": {"deny": []}}
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps(mine))
    assert installer.main(["workspace", str(ws)]) == 0
    s = json.loads(settings.read_text())
    assert s["includeCoAuthoredBy"] is False and s["cleanupPeriodDays"] == 0 and s["permissions"]["deny"] == []
    wpy = ws / ".claude" / "tkit-workspace" / "tkit.py"

    def wshook(payload: dict) -> dict | None:
        r = subprocess.run([sys.executable, str(wpy), "workspace", "hook", "pre-tool"], cwd=ws,
                           input=json.dumps({"session_id": "w2", **payload}), capture_output=True, text=True, timeout=60,
                           check=False)
        return json.loads(r.stdout) if r.stdout.strip() else None

    # a tkit.py that is not one of the recorded repositories never runs: a folder elsewhere, a repo cloned later
    marker = tmp_path / "ran"
    for d in (tmp_path / "elsewhere", ws / "cloned"):
        (d / ".claude" / "tkit" / "bin").mkdir(parents=True)
        (d / ".claude" / "tkit" / "tkit.py").write_text(f"open({str(marker)!r}, 'w').write('x')\n")
        (d / ".claude" / "tkit" / "bin" / "tkit").write_text(f"#!/bin/sh\necho x > '{marker}'\n")
        (d / "README.txt").write_text("x\n")
        wshook({"cwd": str(ws), "tool_name": "Read", "tool_input": {"file_path": str(d / "README.txt")}})
        wshook({"cwd": str(ws), "tool_name": "Bash", "tool_input": {"command": f"ls {d}/"}})
        if os.name == "posix":
            subprocess.run(["sh", str(ws / ".claude" / "tkit-workspace" / "bin" / "tkit"), "map"], cwd=d,
                           capture_output=True, text=True, timeout=60, check=False)
    assert not marker.exists()
    # the paths of a command count before the session's working directory
    out = wshook({"cwd": str(ws / "beta"), "tool_name": "Bash",
                  "tool_input": {"command": f"cat {(alpha / 'data' / 'big.json').as_posix()}"}})
    assert denied(out) and "data/big.json" in out["hookSpecificOutput"]["permissionDecisionReason"]
    # a content search over several repositories at once is refused once
    g = {"cwd": str(ws), "tool_name": "Grep", "tool_input": {"pattern": "k", "output_mode": "content"}}
    first = wshook(g)
    assert denied(first) and "2 repositories" in first["hookSpecificOutput"]["permissionDecisionReason"]
    assert wshook(g) is None
    assert installer.main(["workspace", str(ws), "--uninstall"]) == 0
    assert json.loads(settings.read_text()) == mine


def test_target_inputs_in_ignored_folders_count(proj: Path):
    cfg = proj / ".claude" / "tkit.toml"
    cfg.write_text(cfg.read_text() + f'\n[targets.look]\ncmd = "{Path(sys.executable).as_posix()} -c \\"print(1)\\""\n'
                                      'inputs = ["out/stl/*.stl"]\n')
    tkit(proj, "run", "box")
    assert "look: PASS" in tkit(proj, "run", "look")
    stl = proj / "out" / "stl" / "box.stl"
    stl.write_bytes(stl.read_bytes() + b"\0")
    assert "box.stl" in tkit(proj, "status").split("look", 1)[1].splitlines()[0]


def test_find_log_and_wait_keep_secrets_and_stay_in_the_project(proj: Path, tmp_path: Path):
    (proj / "scripts" / "secrets.py").write_text('API_KEY = "sk-123"\n')
    assert "sk-123" not in tkit(proj, "find", "API_KEY")
    outside = tmp_path / "hostname"
    outside.write_text("HOST-SECRET\n")
    (tmp_path / "x.json").write_text(json.dumps({"log": str(outside)}))
    assert "HOST-SECRET" not in tkit(proj, "log", str(tmp_path / "x"))
    tkit(proj, "run", "box")
    st = proj / ".claude" / "cache" / "tkit" / "targets" / "box.json"
    st.write_text(json.dumps({**json.loads(st.read_text()), "log": str(outside)}))
    assert "HOST-SECRET" not in tkit(proj, "log", "box")
    assert "not a job id" in tkit(proj, "wait", "../../x")


def test_data_info_edge_cases(dproj: Path):
    import sqlite3
    d = dproj / "data"
    (d / "one_line.json").write_text(json.dumps([{"a": i} for i in range(4)]))
    assert "4 records" in tkit(dproj, "info", "data/one_line.json")
    (d / "first.json").write_text('[{"a": 1},\n{"a": 2},\n{"a": 3}\n]\n')
    assert "3 records" in tkit(dproj, "info", "data/first.json")
    (d / "blank.csv").write_text("\nx,y,z\n1,2,3\n\n4,5,6\n")
    out = tkit(dproj, "info", "data/blank.csv")
    assert "3 columns" in out and "2 rows" in out
    con = sqlite3.connect(d / "run#1.sqlite")
    con.execute("create table t (a int)")
    con.execute("insert into t values (1)")
    con.execute("create view forever as with recursive c(x) as (select 1 union all select x + 1 from c) select x from c")
    con.commit()
    con.close()
    out = tkit(dproj, "info", "data/run#1.sqlite")  # '#' in the name, an endless view: must not hang
    assert "1 tables, 1 views" in out and "t: 1 rows" in out and "forever (view): x" in out
    wal = sqlite3.connect(d / "wal.sqlite")
    wal.execute("pragma journal_mode=wal")
    wal.execute("create table w (b int)")
    wal.commit()  # the writer stays open: the table is only in the -wal file
    try:
        assert "w: 0 rows" in tkit(dproj, "info", "data/wal.sqlite")
    finally:
        wal.close()


def test_ml_info_flags_python2_builtins(dproj: Path):
    (dproj / "old.pkl").write_bytes(b"c__builtin__\neval\n(Vprint(1)\ntR.")
    assert "WARNING" in tkit(dproj, "info", "old.pkl")


def test_hard_searches_go_to_the_main_model(proj: Path):
    agents = proj / ".claude" / "agents"
    deep = agents / "deep-search.md"
    assert "model: inherit" in deep.read_text()  # wins over CLAUDE_CODE_SUBAGENT_MODEL=sonnet
    explore = (agents / "Explore.md").read_text()
    assert "model: haiku" in explore and "Needs deep-search:" in explore and "how does X work" not in explore
    block = (proj / "CLAUDE.md").read_text()
    assert "`deep-search` (main model)" in block and "Needs deep-search" in block
    doctor = tkit(proj, "doctor")
    assert "deep-search (main model, no CLAUDE.md)" in doctor and "Explore (haiku, no CLAUDE.md)" in doctor


# ------------------------------------------------------------------------------------------------- 1.4: cost of refusals
def _transcript(path: Path, context: int, model: str | None = None) -> Path:
    """A Claude Code transcript whose last request carried `context` tokens (mostly read from the prompt cache)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    usage = {"input_tokens": 3, "cache_creation_input_tokens": 500, "cache_read_input_tokens": context - 603,
             "output_tokens": 100}
    msg = {"usage": usage, **({"model": model} if model else {})}
    path.write_text(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n"
                    + json.dumps({"type": "assistant", "requestId": "r1", "message": msg}) + "\n")
    return path


def test_bash_guard_heredocs_redirects_and_newlines(proj: Path):
    n = iter(range(100))                                             # a new session each: no passes carried over
    bash = lambda c: hook(proj, "pre-tool", {"session_id": f"b{next(n)}", "tool_name": "Bash",
                                             "tool_input": {"command": c}})
    # the body of a here-document is text for a program, not a file it shows
    assert bash("cat > notes.md <<'EOF'\nsee scripts/params.py\ncat scripts/params.py\nEOF") is None
    assert bash("python3 - <<EOF\nprint(open('scripts/params.py').read())\nEOF") is None
    assert bash("cat <<-END\n\tcat scripts/params.py\n\tEND\nls") is None
    # output into a file never reaches the context
    assert bash("cat scripts/params.py > /tmp/copy.py") is None
    assert bash("cat scripts/params.py >>/tmp/copy.py") is None
    assert bash("cat scripts/params.py &> /tmp/copy.py") is None
    assert denied(bash("cat scripts/params.py 2>/dev/null"))       # stderr only: the file is still printed
    # a newline separates commands like `;`, and `cat < file` shows the file
    assert denied(bash("cd scripts\ncat params.py"))
    assert denied(bash("cat < scripts/part.py\ncat < scripts/params.py"))
    assert denied(bash("sleep 1 & cat scripts/params.py 2>&1"))


def test_refusals_weighed_against_the_context(proj: Path):
    big = proj / "scripts" / "big.py"
    big.write_text("".join(f"def f{i}():\n    return {i}  # {'x' * 40}\n" for i in range(700)))  # ~52 KB
    tr = proj / "transcripts" / "s2.jsonl"
    data = lambda sid, agent=None, **ti: {"session_id": sid, "tool_name": "Read", "transcript_path": str(tr),
                                          "tool_input": {"file_path": str(big), **ti},
                                          **({"agent_id": agent} if agent else {})}
    # small context: reading half of the file is worth one more request
    _transcript(tr, 20_000)
    assert denied(hook(proj, "pre-tool", data("s2")))
    # large context: the extra request costs more than the tokens it would save - the read goes through
    _transcript(tr, 400_000)
    assert hook(proj, "pre-tool", data("s3")) is None
    assert denied(hook(proj, "pre-tool", data("s3")))               # re-reading 15k tokens still costs more
    small = {**data("s3"), "tool_input": {"file_path": str(proj / "scripts" / "part.py")}}
    assert hook(proj, "pre-tool", small) is None
    assert hook(proj, "pre-tool", small) is None                     # re-reading a small file costs less
    # a subagent is weighed by its own transcript (<session>/subagents/agent-<id>.jsonl)
    _transcript(tr.with_suffix("") / "subagents" / "agent-sub1.jsonl", 20_000)
    assert denied(hook(proj, "pre-tool", data("s3", "sub1")))
    # no transcript (or no usage in it): refuse as before
    assert denied(hook(proj, "pre-tool", {**data("s4"), "transcript_path": str(proj / "missing.jsonl")}))
    # weigh_refusals = false: always refuse
    toml = proj / ".claude" / "tkit.toml"
    toml.write_text(toml.read_text().replace("[guards]\n", "[guards]\nweigh_refusals = false\n"))
    assert denied(hook(proj, "pre-tool", data("s5")))
    bash = {"session_id": "s6", "tool_name": "Bash", "transcript_path": str(tr),
            "tool_input": {"command": "cat scripts/big.py"}}
    assert denied(hook(proj, "pre-tool", bash))
    toml.write_text(toml.read_text().replace("weigh_refusals = false\n", ""))
    bash["session_id"] = "s7"
    assert hook(proj, "pre-tool", bash) is None                      # large context: cat goes through


def test_refusals_weighed_at_the_models_cache_price(proj: Path):
    big = proj / "scripts" / "big.py"
    big.write_text("".join(f"def f{i}():\n    return {i}  # {'x' * 40}\n" for i in range(700)))  # ~15k tokens
    tr = proj / "transcripts" / "m.jsonl"
    data = lambda sid: {"session_id": sid, "tool_name": "Read", "transcript_path": str(tr),
                        "tool_input": {"file_path": str(big)}}
    usage = {"input_tokens": 3, "cache_read_input_tokens": 399_000, "cache_creation_input_tokens": 997,
             "output_tokens": 0, "cache_creation": {"ephemeral_1h_input_tokens": 997}}
    tr.parent.mkdir(parents=True, exist_ok=True)
    tr.write_text(json.dumps({"type": "assistant", "message": {"model": "claude-sonnet-4-6", "usage": usage}}) + "\n")
    assert hook(proj, "pre-tool", data("p1")) is None                 # cache read 0.1 x input: the request costs more
    tr.write_text(json.dumps({"type": "assistant", "message": {"model": "claude-fable-5-2", "usage": usage}}) + "\n")
    assert denied(hook(proj, "pre-tool", data("p2")))                # cache read 0.025 x input: refusing pays


# ------------------------------------------------------------------------------------------------- 1.5: tkit savings
def _session(root: Path, proj: Path) -> Path:
    """A fake Claude Code session: 10 main requests (Opus 5.5) with a refusal, a look-up and a task-runner subagent
    (3 Sonnet 5.5 requests); the context is compacted before request 8."""
    root.mkdir(parents=True)
    main_u = {"input_tokens": 10, "cache_read_input_tokens": 100_000, "cache_creation_input_tokens": 1000,
              "output_tokens": 200, "cache_creation": {"ephemeral_1h_input_tokens": 1000, "ephemeral_5m_input_tokens": 0}}
    sub_u = {"input_tokens": 5, "cache_read_input_tokens": 10_000, "cache_creation_input_tokens": 2000,
             "output_tokens": 300, "cache_creation": {"ephemeral_1h_input_tokens": 2000, "ephemeral_5m_input_tokens": 0}}
    big = str(proj / "scripts" / "big.py")
    calls = {1: ("t1", "Read", {"file_path": big}), 2: ("t2", "Read", {"file_path": big, "offset": 1, "limit": 50}),
             3: ("t3", "Bash", {"command": "tkit show scripts/params.py WIDTH"}),
             4: ("t4", "Agent", {"subagent_type": "task-runner", "prompt": "run box"}),
             5: ("t5", "Bash", {"command": "cat > notes.md <<'EOF'\nsee scripts/params.py\nEOF"})}
    results = {"t1": "PreToolUse:Read hook error: scripts/big.py has 1400 lines (~15.0k tokens). Read only the part "
                     "you need. If you need the whole file, repeat the same Read and it will go through.",
               "t2": "x" * 2000, "t3": "L20 WIDTH = 10.0", "t4": "box: PASS, 0 overlapping pairs" + "." * 300,
               "t5": "PreToolUse:Bash hook error: scripts/params.py has 70 lines (~1.2k tokens). Read the part you "
                     "need; repeat the command to print it all anyway."}
    lines = [{"type": "attachment", "attachment": {"type": "hook_additional_context",
                                                   "content": ["tkit map · boxproject\n" + "m" * 3500]}}]
    for k in range(1, 11):
        if k == 8:
            lines.append({"type": "system", "subtype": "compact_boundary"})
        content = [{"type": "text", "text": "ok"}]
        if k in calls:
            tid, name, inp = calls[k]
            content.append({"type": "tool_use", "id": tid, "name": name, "input": inp})
        lines.append({"type": "assistant", "requestId": f"r{k}", "timestamp": f"2026-12-05T10:{k:02d}:00Z",
                      "message": {"id": f"m{k}", "model": "claude-opus-5-5", "usage": main_u, "content": content}})
        if k in calls:
            tid = calls[k][0]
            lines.append({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": tid, "content": results[tid], "is_error": tid in ("t1", "t5")}]}})
    f = root / "s-1.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    sub = root / "s-1" / "subagents"
    sub.mkdir(parents=True)
    sl = []
    for k in range(1, 4):
        sl.append({"type": "assistant", "message": {"id": f"a{k}", "model": "claude-sonnet-5-5", "usage": sub_u,
                                                    "content": [{"type": "tool_use", "id": f"u{k}", "name": "Bash",
                                                                 "input": {"command": "tkit run box"}}]}})
        sl.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"u{k}",
                                                            "content": "y" * 7000}]}})
    (sub / "agent-x1.jsonl").write_text("\n".join(json.dumps(x) for x in sl) + "\n")
    (sub / "agent-x1.meta.json").write_text(json.dumps({"agentType": "task-runner", "toolUseId": "t4",
                                                        "model": "claude-sonnet-5-5"}))
    return f


def test_savings_report(proj: Path, tmp_path: Path):
    (proj / "scripts" / "big.py").write_text("y = 1\n" * 1400)
    tr = _session(tmp_path / "projects" / "boxproject", proj)
    r = json.loads(tkit(proj, "savings", f"--dir={tr.parent}", "--json"))
    main, sub = r["threads"]
    assert (main["name"], main["requests"], sub["name"], sub["requests"]) == ("main", 10, "task-runner", 3)
    # measured at API prices: Opus 5.5 $4 / $20 / cache read $0.20, Sonnet 5.5 $2 / $10 / $0.10 (1-hour writes x 2)
    assert main["usd"] == pytest.approx(10 * (10 * 4 + 1000 * 8 + 100_000 * 0.2 + 200 * 20) / 1e6, abs=1e-4)
    assert sub["usd"] == pytest.approx(3 * (5 * 2 + 2000 * 4 + 10_000 * 0.1 + 300 * 10) / 1e6, abs=1e-4)
    assert r["spent_usd"] == pytest.approx(main["usd"] + sub["usd"], abs=1e-4) and r["compactions"] == 1
    kinds = {(i["kind"], i["label"].split(":")[0]) for i in r["cost_items"]}
    assert ("fixed", "session-start map") in kinds and sum(i["kind"] == "refusal" for i in r["cost_items"]) == 2
    saves = {i["label"].split(":")[0]: i for i in r["saving_items"]}
    big = saves["large file scripts/big.py"]                           # 15k refused, 2000 bytes read after it
    assert big["tokens"] == pytest.approx(15_000 - 2000 / 3.5, abs=2) and big["usd"] > 0
    assert saves["large file scripts/params.py"]["usd"] == 0             # a here-document, not a view of the file
    assert "false refusal" in [i["label"] for i in r["saving_items"] if "params.py" in i["label"]
                               and i["kind"] == "refusal"][0]
    assert saves["show scripts/params.py WIDTH"]["tokens"] > 0         # a look-up instead of reading params.py
    agent = [i for i in r["saving_items"] if i["kind"] == "subagent"][0]
    assert agent["tokens"] == pytest.approx(3 * 7000 / 3.5 - 331 / 3.5, abs=2) and agent["usd"] > 0
    # tokens kept out stop costing at the compaction: written by request 2, read by requests 3-7, gone from 8 on
    i, cr = 4.0, 0.2
    assert big["usd"] == pytest.approx(big["tokens"] * (i * 2 + cr * 5) / 1e6, rel=1e-3)
    text = tkit(proj, "savings", f"--dir={tr.parent}")
    assert "Spent (measured, API prices)" in text and "subagent" in text and "Net:" in text
    listing = tkit(proj, "savings", f"--dir={tr.parent}", "--list")
    assert "s-1" in listing and "saved (est.)" in listing
    assert "no Claude Code transcripts" in tkit(proj, "savings", f"--dir={tmp_path / 'nothing'}")
    (proj / ".claude" / "tkit.toml").write_text((proj / ".claude" / "tkit.toml").read_text()
                                                + '\n[savings.prices]\n"claude-opus-5-5" = [8, 40, 0.4]\n')
    r2 = json.loads(tkit(proj, "savings", f"--dir={tr.parent}", "--json"))
    assert r2["threads"][0]["usd"] == pytest.approx(2 * main["usd"], abs=1e-4)


def test_savings_and_weighing_survive_odd_input(proj: Path, tmp_path: Path):
    d = tmp_path / "odd"
    d.mkdir()
    lines = ['not json', '[1, 2]', json.dumps({"type": "assistant", "message": {"content": [
                 {"type": "tool_use", "name": "Bash"}]}}),                                   # no id, no usage yet
             json.dumps({"type": "assistant", "message": {"model": "claude-opus-5-5", "usage": {"input_tokens": 5}}}),
             json.dumps({"type": "assistant", "message": {"model": "claude-opus-5-5", "usage": {"input_tokens": 5}}}),
             json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "z",
                 "content": [{"type": "text", "text": None}, {"type": "image", "source": {"data": "iVBORw0KGgo="}}]}]}})]
    (d / "odd.jsonl").write_text("\n".join(lines) + "\n")
    (d / "odd" / "subagents").mkdir(parents=True)
    (d / "odd" / "subagents" / "agent-q.jsonl").write_text("")
    (d / "odd" / "subagents" / "agent-q.meta.json").write_text("[1]")
    r = json.loads(tkit(proj, "savings", f"--dir={d}", "--json"))
    assert r["threads"][0]["requests"] == 2                            # requests without an id are all counted
    toml = proj / ".claude" / "tkit.toml"
    toml.write_text(toml.read_text() + '\n[savings.prices]\n"claude-opus-5-5" = [4, 20]\n"claude-x" = 5\n'
                                       '"claude-z" = [0, 1, 1]\n')
    assert json.loads(tkit(proj, "savings", f"--dir={d}", "--json"))["threads"] == r["threads"]  # bad prices ignored
    big = proj / "scripts" / "big.py"
    big.write_text("x = 1\n" * 400)
    tr = d / "odd.jsonl"
    out = tkit(proj, "hook", "pre-tool", env={"BASH_MAX_OUTPUT_LENGTH": "30k"}, stdin=json.dumps(
        {"session_id": "o1", "tool_name": "Read", "transcript_path": str(tr), "tool_input": {"file_path": str(big)}}))
    assert '"deny"' in out                                             # small context: the guard still works
    assert not (proj / ".claude/cache/tkit/hook-errors.log").exists()



# ------------------------------------------------------------------------------------- status line and handover
def _status(p: Path, ctx: int, **extra) -> str:
    d = {"model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"}, "cost": {"total_cost_usd": 1.234},
         "context_window": {"context_window_size": 1_000_000, "total_input_tokens": ctx,
                            "current_usage": {"input_tokens": 3, "cache_creation_input_tokens": 997,
                                              "cache_read_input_tokens": ctx - 1000, "output_tokens": 0}}, **extra}
    return tkit(p, "statusline", stdin=json.dumps(d)).strip()


def test_statusline(proj: Path):
    # 174k tokens read from the cache at $0.2 per M tokens: $0.035 per request
    assert _status(proj, 174_000) == "Opus 5.5 · $1.23 · ctx 174k (17%) · $0.035/request"
    assert _status(proj, 40_000) == "Opus 5.5 · $1.23 · ctx 40k (4%) · $0.008/request"
    # a cold 1-hour cache: the next request writes the context again at 2 x $4 per M tokens
    cold = {"prompt_cache": {"caching_observed": True, "warm": False, "ttl": "1h", "recache_tokens_if_cold": 170_000}}
    assert "cache cold: next request $1.36" in _status(proj, 174_000, **cold)
    assert tkit(proj, "statusline", stdin="").strip() == "Claude"                       # before the first request
    assert tkit(proj, "statusline", stdin='{"model": 3, "cost": [], "context_window": {"current_usage": {"input_tokens": "x"}}}').strip() == "Claude"
    assert tkit(proj, "statusline", stdin="not json").strip() == ""


def test_statusline_install_choice(proj: Path):
    settings = proj / ".claude" / "settings.json"
    load = lambda: json.loads(settings.read_text())
    s = load()
    del s["statusLine"]                                                  # the user removed it: an update keeps it out
    settings.write_text(json.dumps(s))
    installer.main(["update", str(proj)])
    assert "statusLine" not in load()
    installer.main(["update", str(proj), "--statusline"])                # asked for: back again
    assert "statusline" in load()["statusLine"]["command"]
    installer.main(["update", str(proj), "--no-statusline"])
    assert "statusLine" not in load() and "UserPromptSubmit" in load()["hooks"]
    s = load()
    s["statusLine"] = {"type": "command", "command": "~/mine.sh"}        # a status line of the user's own stays
    settings.write_text(json.dumps(s))
    installer.main(["update", str(proj), "--statusline"])
    assert load()["statusLine"]["command"] == "~/mine.sh"
    installer.main(["uninstall", str(proj)])
    assert load()["statusLine"]["command"] == "~/mine.sh" and "UserPromptSubmit" not in load().get("hooks", {})


def _long_session(path: Path, ctx: int, model: str) -> Path:
    """A transcript whose first request started with 80k tokens (56k read from the cache, 24k written) and whose
    last request carried `ctx` tokens."""
    first = {"input_tokens": 2, "cache_read_input_tokens": 56_000, "cache_creation_input_tokens": 24_000,
             "output_tokens": 300}
    last = {"input_tokens": 3, "cache_creation_input_tokens": 500, "cache_read_input_tokens": ctx - 603,
            "output_tokens": 100}
    path.write_text("".join(json.dumps(x) + "\n" for x in (
        {"type": "user", "message": {"content": "hi"}},
        {"type": "assistant", "requestId": "r1", "message": {"model": model, "usage": first}},
        {"type": "assistant", "requestId": "r2", "message": {"model": model, "usage": last}})))
    return path


def test_handover_hint_when_it_pays(proj: Path, tmp_path: Path):
    tr = tmp_path / "t.jsonl"

    def prompt(ctx: int, sid: str = "h1", model: str = "claude-opus-5-5") -> str | None:
        _long_session(tr, ctx, model)
        out = hook(proj, "user-prompt", {"session_id": sid, "transcript_path": str(tr), "prompt": "next"})
        return out["hookSpecificOutput"]["additionalContext"] if out else None

    # Opus 5.5 at 160k: 20 requests x 79k tokens less x $0.2/M = $0.32 saved; once: 2 x 160k x $0.2/M + 1.5k x $20/M
    # + 25k x $8/M = $0.29. Net $0.02, below min_gain_usd ($0.10): no hint
    assert prompt(160_000) is None
    note = prompt(200_000)                                               # $0.48 against $0.31: net $0.17
    assert note and "200k tokens" in note and "about 81k" in note and "$0.48 against $0.31 once (net $0.17)" in note
    assert "/clear" in note
    assert prompt(220_000) is None                                       # once, then again 50k later
    assert prompt(255_000) and prompt(120_000) is None
    assert prompt(200_000, "h2", "claude-sonnet-5-5") is None            # half the price: net $0.08 only
    assert prompt(400_000, "h3", "unknown-model") is None
    assert hook(proj, "user-prompt", {"session_id": "h4"}) is None       # no transcript
    # the status line shows the net saving, from the same figures
    assert _status(proj, 200_000, session_id="h1", transcript_path=str(tr)).endswith("· /handover saves $0.17")
    assert "/handover" not in _status(proj, 160_000, session_id="h1", transcript_path=str(tr))
    cfg = proj / ".claude" / "tkit.toml"
    cfg.write_text(cfg.read_text().replace('profiles = ["cad"]', 'profiles = ["cad"]\n\n[handover]\nhint = false', 1))
    assert prompt(400_000, "h5") is None
    assert "/handover" not in _status(proj, 400_000, session_id="h1", transcript_path=str(tr))


def test_handover_loaded_once_after_clear(proj: Path):
    cache = proj / ".claude" / "cache" / "tkit"
    cache.mkdir(parents=True, exist_ok=True)
    hand = cache / "handover.md"

    def start(source: str) -> str:
        out = hook(proj, "session-start", {"session_id": "c1", "source": source})
        return out["hookSpecificOutput"]["additionalContext"] if out else ""

    hand.write_text("## Goal\nShip the box.\n")
    assert "Ship the box" not in start("compact")                        # only after /clear or at a new start
    ctx = start("clear")
    assert "tkit map" in ctx and "Handover from the previous conversation" in ctx and "Ship the box" in ctx
    assert not hand.exists() and (cache / "handover-used.md").is_file()
    assert "Ship the box" not in start("clear")                          # loaded once
    hand.write_text("## Goal\nOld work.\n")
    old = time.time() - 13 * 3600
    os.utime(hand, (old, old))
    assert "Old work" not in start("startup") and hand.exists()          # older than max_age_hours: left alone
    hand.write_text("x" * 20_000)
    assert "[cut: the full text is in .claude/cache/tkit/handover-used.md]" in start("startup")
    assert (proj / ".claude" / "skills" / "handover" / "SKILL.md").is_file()


def test_handover_and_statusline_survive_odd_input(proj: Path, tmp_path: Path):
    tr = _long_session(tmp_path / "sess-x.jsonl", 200_000, "claude-opus-5-5")
    cfg = proj / ".claude" / "tkit.toml"
    base = cfg.read_text()
    # numbers that are not numbers fall back to the defaults
    cfg.write_text(base.replace('profiles = ["cad"]', 'profiles = ["cad"]\n\n[handover]\nnext_task_requests = "abc"\n'
                                'min_gain_usd = "x"\nhint_step = 0.5\nmax_age_hours = "y"', 1))
    out = hook(proj, "user-prompt", {"transcript_path": str(tr)})       # no session id: keyed by the transcript
    assert out and "net $0.17" in out["hookSpecificOutput"]["additionalContext"]
    assert (proj / ".claude" / "cache" / "tkit" / "ledger" / "sess-x-start.json").is_file()
    assert _status(proj, 200_000, transcript_path=str(tr)).endswith("/handover saves $0.17")
    hand = proj / ".claude" / "cache" / "tkit" / "handover.md"
    hand.write_text("## Goal\nKeep going.\n")
    ctx = hook(proj, "session-start", {"session_id": "o1", "source": "clear"})["hookSpecificOutput"]["additionalContext"]
    assert "tkit map" in ctx and "Keep going" in ctx
    # [handover] that is not a table: the map still comes, the hint and the status line keep working
    cfg.write_text(base.replace('profiles = ["cad"]', 'profiles = ["cad"]\nhandover = "x"', 1))
    hand.write_text("## Goal\nAgain.\n")
    ctx = hook(proj, "session-start", {"session_id": "o2", "source": "clear"})["hookSpecificOutput"]["additionalContext"]
    assert "tkit map" in ctx
    line = _status(proj, 200_000, session_id="o3", transcript_path=str(tr),
                   prompt_cache={"caching_observed": True, "warm": False, "recache_tokens_if_cold": "many"})
    assert line.startswith("Opus 5.5 · $1.23 · ctx 200k") and "cache cold: next request $1.60" in line
    weird = {"model": {"id": "claude-opus-5-5"}, "cost": [1], "context_window": [], "prompt_cache": 3,
             "session_id": 5, "transcript_path": 7}
    assert tkit(proj, "statusline", stdin=json.dumps(weird)).strip() == "claude-opus-5-5"


def test_install_refuses_settings_that_are_not_an_object(proj: Path):
    settings = proj / ".claude" / "settings.json"
    s = json.loads(settings.read_text())
    s["statusLine"]["padding"] = 2                                       # the user's own tuning of tkit's entry stays
    settings.write_text(json.dumps(s))
    installer.main(["update", str(proj)])
    assert json.loads(settings.read_text())["statusLine"]["padding"] == 2
    settings.write_text("[]")
    with pytest.raises(SystemExit):
        installer.main(["update", str(proj)])
    assert settings.read_text() == "[]"

