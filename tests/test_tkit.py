"""End-to-end tests: install tkit (core + cad profile) into a small fake CAD project and use it like Claude would."""
from __future__ import annotations

import json
import os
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
    assert "Bash(ls *)" in s["permissions"]["allow"] and "Bash(tkit *)" in s["permissions"]["allow"]
    assert s["hooks"]["Stop"][0]["hooks"][0]["command"] == "echo mine"
    assert any(".claude/tkit/bin/hook" in h["command"] for g in s["hooks"]["PreToolUse"] for h in g["hooks"])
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
