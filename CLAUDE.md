# CLAUDE.md - utilities.toolkit.token

A token-saving toolkit for Claude Code, installed into other Python projects. README.md explains what it does and why.

- `token_toolkit/core/` is generic (any Python project); `token_toolkit/profiles/<name>/` adds what one kind of
  project needs (`cad`, `data`, `ml`). A feature that only makes sense for one kind of project goes into its profile.
- `token_toolkit/core/tkit/tkit.py` and every `plugin.py` are copied into projects and run with whatever Python is
  there: standard library only, Python 3.11 syntax (no 3.12+ f-string nesting), never raise from a hook.
- `token_toolkit/install.py` is the installer (`token-toolkit` / `python -m token_toolkit`). It must stay
  idempotent and must keep the user's own settings, agents and CLAUDE.md text.
- Agent and skill texts are prompts for other models: short, imperative, with a fixed answer format and length.
- Tests: `uv run pytest` (also `uv run --python 3.11 pytest`). They install the kit into fake CAD, data and
  multi-repo projects and drive it like Claude would; add a test for every new command, guard or profile feature.
- Keep the README in step with commands, config keys, profiles and measured numbers.
