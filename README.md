# utilities.toolkit.token

A token-saving toolkit for [Claude Code](https://code.claude.com/docs/en/overview) in Python projects. It is one
generic **core** plus **profiles** for kinds of projects: **`cad`** for code-CAD projects such as
[prototyping.rc.leanbuild](https://github.com/kleinnconrad/prototyping.rc.leanbuild), **`data`** for data pipelines
and analytics (record JSON, CSV, Parquet, ...), **`ml`** for predictive analytics (model files, metrics).

You install it once per project and commit the result. From then on Claude Code:

1. **starts every session with a project map** of about 1k tokens instead of exploring the tree;
2. **looks things up instead of reading whole files**: `tkit find KP_X` instead of opening a 15k-token parameter file;
3. **is stopped (once) when it re-reads an unchanged file, opens a big file whole, dumps a STEP/STL or data file or
   searches through a data folder**;
4. **runs builds and tests through a wrapper** that skips them when nothing they depend on changed, and returns a
   summary plus what changed in the results, with the full log on disk;
5. **hands searching, running and doc chores to subagents on Haiku and Sonnet**, so the main model (Opus) spends its
   tokens on design decisions; hard searches, the ones that need judgment, go to a subagent on the main model;
6. **shows what the session costs** in the status line (cost, context size, cost per request) and, when a large
   conversation moves on to a new task, **offers a handover** to a fresh conversation.

Everything is plain Python (standard library, 3.11+) and Markdown, copied into the project. Nothing has to be
installed on the machine that runs Claude Code, so it works the same locally, in a Codespace and in Claude Code on
the web.

**Contents**

- [What it saves](#what-it-saves)
- [Measuring the savings: tkit savings](#measuring-the-savings-tkit-savings)
- [Status line and handover](#status-line-and-handover)
- [Install](#install)
- [How it works](#how-it-works)
- [Using it day to day](#using-it-day-to-day)
- [Configuration: .claude/tkit.toml](#configuration-claudetkittoml)
- [Commands](#commands)
- [Profiles](#profiles)
- [Several repositories in one session](#several-repositories-in-one-session)
- [Claude Code on the web, Codespaces, Windows](#claude-code-on-the-web-codespaces-windows)
- [Risks and safeguards](#risks-and-safeguards)
- [Limits](#limits)
- [Developing this repo](#developing-this-repo)

## What it saves

Measured on prototyping.rc.leanbuild (20 Python files, 4,200 lines; tokens estimated as bytes / 3.5):

| situation | without the toolkit | with it |
|---|---|---|
| orientation at session start | Claude lists folders and opens files; all of `scripts/` is ~73k tokens | the map is injected: ~1.1k tokens |
| "where is `KP_X` set, who uses it?" | open `params.py`: ~15k tokens, then grep | `tkit find KP_X`: ~440 tokens (definition, its comment, 26 uses) |
| a part of a big file | the whole file | outline ~760 tokens, then only the lines needed |
| reading an unchanged file again | full price again | refused once, if the file is worth more than the extra request: "still in your context" |
| a STEP export | thousands of lines | `tkit info`: solids, products, extent in ~225 tokens |
| "what is in this 72 MB data file?" (dataset.politics.germany, `data` profile) | `head`, Python one-liners, guesses | `tkit info`: 172,677 records, 16 fields with fill rate, ranges and frequent values in ~400 tokens (3 s) |
| a content search for a name in a repo with a `data/` folder | every matching record line (one line = one record) | refused once: "narrow it to the code"; data questions go to `data-probe` |
| a rebuild when nothing changed | 3.5 min and its output | 0.1 s: "up to date" |
| "what did my change do?" | re-read `parts.json`, compare by eye | `gaps_mm.battery - front tyre: 32.0 -> 35.0 (+3)` |
| exports into the repo | every file rewritten (new timestamps): noisy diffs, larger history | 5 of 10 files copied, the 5 whose geometry changed |
| a render to check something | 1600 x 1070 px: ~1,500 tokens per look | preview 800 x 535 px: ~570 tokens |
| searching, running builds | done by the main model in the main context | Haiku subagents; only their summary comes back |
| a 31 kB CLAUDE.md | ~8.9k tokens in every session and every subagent | cheap subagents skip it (`omitClaudeMd`); `/slim-claude-md` splits it into a core plus rules that load only with their files |

The toolkit's own cost is about 2k tokens per session: the CLAUDE.md block (~630, ~150 more per profile), the map
(~1.1k) and the descriptions of six or seven subagents.

## Measuring the savings: tkit savings

`tkit savings` reads a finished (or running) session from the transcripts Claude Code writes anyway
(`~/.claude/projects/<project path>/<session>.jsonl`, subagents in `<session>/subagents/`) and reports what it
cost and what the toolkit cost and saved. It runs no hook and uses no model tokens: run it yourself, in a terminal or
with `! tkit savings` at the Claude Code prompt. Asked of Claude, its report (~300 tokens) enters the context.

```
tkit savings · prototyping.rc.speedrun · session 687e4e08 · 2026-12-05 13:03 - 15:34 · 1 compaction(s)
Spent (measured, API prices): $22.83
  main             claude-opus-5-5       172 req  cache read 36.39M  cache write 820.2k  output 236.3k    $22.62
  doc-sync         claude-sonnet-5-5       6 req  cache read  94.2k  cache write  24.1k  output   3.4k     $0.10
  change-reviewer  claude-sonnet-5-5       5 req  cache read  80.1k  cache write  26.9k  output   3.5k     $0.11
Toolkit cost (measured): $0.30
  fixed        3 x    4.6k tok     $0.14
  refusal      2 x     858 tok     $0.16
Toolkit savings (estimated by rule): $0.71
  look-up      3 x    1.9k tok     $0.04
  refusal      2 x       0 tok     $0.00
  subagent     2 x   13.7k tok     $0.67
Net: $0.41 (+1.8% of spent). Savings are estimates (README: tkit savings); -v lists every item.
```

- `tkit savings` reports the newest session, `tkit savings ID` the session whose id starts with ID, `--list[=N]`
  one line per session (10 newest), `-v` every item, `--json` the data. `--dir=PATH` names the transcript folder
  (e.g. when the session was started in a parent folder of several repositories).
- **Spent** is measured: every API request in the transcript with its input, cache write, cache read and output
  tokens, at API prices of its model (table `PRICES` in `tkit.py`, as of 2026-11; `[savings.prices]` overrides it).
  On a subscription plan this is what the same usage would cost on the API.
- **Toolkit cost** is measured: the CLAUDE.md block and the subagent descriptions in every request, each injected
  map until the next compaction, and each refusal: the extra request it causes (a cache read of the whole context
  plus its output) and the refusal text in the context.
- **Savings** are estimates. Nobody records what Claude would have done without the toolkit, so each item compares
  what happened with a fixed rule:

| item | without the toolkit (rule) | saved |
|---|---|---|
| refused large file read | Claude reads the whole file (at most 25k tokens with Read, 30k characters with Bash) | the file minus what Claude read about it in its next 8 calls; nothing if it repeated the call |
| refused duplicate read | Claude reads the same range again | that range; nothing if it repeated the call |
| refused artifact read | Claude reads it raw (same limits) | that minus what it read about it in its next 8 calls |
| `tkit show`, `outline`, `info` | a Read of the whole file (at most 25k tokens) | the file minus the look-up's output; nothing if the file was read whole anyway |
| `tkit find` | a content Grep for the name over the code and docs (at most 250 lines) | the Grep output minus the find output |
| `tkit run` | the raw output of the command through Bash (the last log, at most 30k characters) | the log minus the summary |
| a subagent of the toolkit | the main conversation does the same work: as many requests on its own context, the tool results stay in it | that minus what the subagent cost and its answer in the main context |

A token kept out of the context is valued as written to the cache once and read by every later request until the
end of the session or the next compaction, at the prices of that conversation's model. A refusal that an older
guard got wrong (a file named only in a here-document) counts as cost without saving. Not estimated: what the
session-start map saves (the exploration it replaces leaves no trace). Claude Code deletes transcripts after
`cleanupPeriodDays` (30 days by default); in Claude Code on the web they disappear with the container, so run it
before the session ends.

## Status line and handover

**Status line.** The installer sets Claude Code's `statusLine` to `tkit statusline`, unless the project has one of
its own (`--no-statusline` leaves it out). It uses no model tokens: Claude Code runs it after each event and every 60
seconds and passes it the session data. Example from a long session:

```
Opus 5.5 · $26.50 · ctx 215k (22%) · $0.043/request · /handover saves $0.23
```

| part | meaning |
|---|---|
| `$26.50` | cost of the session so far, subagents included (Claude Code's own figure) |
| `ctx 215k (22%)` | tokens the next request sends, and their share of the model's context window |
| `$0.043/request` | what reading this context from the prompt cache costs, per request, before output |
| `cache cold: next request $1.44` | shown instead when the cache has expired (5 minutes or 1 hour without a request): the next request writes the whole context again, at 1.25 or 2 x the input price |
| `/handover saves $0.23` | a handover to a fresh conversation would pay: net saving over the next task (see below) |

A project setting overrides a status line in your user settings (`~/.claude/settings.json`). To keep yours, install
or update with `--no-statusline`, or call `tkit statusline` from your own script. The Claude Code documentation
describes the status line for the terminal; it does not say whether the web, desktop and mobile apps show it.

**Handover.** Every request re-reads the whole conversation. Once a task is finished, its details are carried along
for nothing, and `/clear` drops them together with what the next task needs (goal, decisions, open steps). The
handover keeps the second part:

1. When a handover would pay (rule below), the UserPromptSubmit hook adds a short note with the figures to your
   message, once and again every 50k tokens more. If your message starts a new task, Claude asks in one sentence
   whether to hand over.
2. You agree, or type `/handover` at any time. Claude writes `.claude/cache/tkit/handover.md` (at most 400 words):
   goal, results, state (branch, uncommitted changes), rules that still apply, next steps, files to start with.
3. You type `/clear`. The SessionStart hook loads the file with the map into the new conversation, once (it is
   renamed to `handover-used.md`) and only if it is younger than `handover.max_age_hours`. A new session started on
   the same machine loads it as well.
4. You send your next message; Claude continues from the handover.

Claude cannot start the new conversation itself: no tool and no hook output can run `/clear`, so step 3 is yours. In
Claude Code on the web, `/clear` starts a fresh conversation in the same cloud session, so the container, its files
and uncommitted changes stay. A new cloud session would start in a fresh container without them; therefore the
handover uses `/clear` and not a new session.

When it pays. The fresh start is the first request of the session, read from the transcript: its size, and the part
that was not read from the cache (the system prompt and the tool definitions usually are). For the next task of
`next_task_requests` requests (20):

- saving: each request reads (context - fresh start - 1k for the handover) tokens less, at the cache read price;
- cost, once: two extra requests on the current context (Claude asks, Claude writes the handover), about 1.5k output
  tokens, and the cache write of the new start (its uncached part plus the handover, 2 x the input price for the
  1-hour cache).

The hint comes when the saving exceeds the cost by `min_gain_usd` ($0.10). Figures for a session that started with
80k tokens, 24k of them not cached (net saving over 20 requests):

| model | 150k | 200k | 300k |
|---|---|---|---|
| Opus 5.5 | -$0.01 | +$0.17 (hint) | +$0.53 (hint) |
| Fable 5.2 | -$0.23 | -$0.05 | +$0.31 (hint) |
| Sonnet 5.5 | -$0.00 | +$0.09 | +$0.27 (hint) |
| Opus 4 | +$0.79 (hint) | +$2.14 (hint) | +$4.84 (hint) |

Fable 5.2 pays off later than Opus 5.5 because its cache writes cost twice as much at the same read price. A break
longer than the cache lifetime makes every option expensive: the first request after it writes the whole context
again ($1.72 for 215k on Opus 5.5, shown as `cache cold` in the status line); a handover before the break limits
that to the fresh start.

## Install

Python 3.11+ on the machine where you install it. Profiles: `token-toolkit profiles`.

```bash
# with uv, without cloning this repo
uvx --from git+https://github.com/kleinnconrad/utilities.toolkit.token token-toolkit install . --profile cad

# or from a clone of this repo
python -m token_toolkit install /path/to/project --profile cad

# profiles combine: a data pipeline, a prediction project
python -m token_toolkit install /path/to/pipeline --profile data
python -m token_toolkit install /path/to/model --profile data --profile ml
```

Then:

1. **Commit** `.claude/`, `CLAUDE.md` and `.gitignore`. The setup travels with the repository, so Claude Code on the
   web and every Codespace get it too.
2. In Claude Code run **`/tkit-tune`** once. Claude completes `.claude/tkit.toml`: targets, success lines,
   metrics files, publish mappings. The installer guesses the build targets, but it can't know which JSON a build
   writes or where the exports belong. For leanbuild, [`examples/leanbuild/tkit.toml`](examples/leanbuild/tkit.toml)
   is ready to copy.
3. If `tkit doctor` flags CLAUDE.md as too long, run **`/slim-claude-md`**.

Update to a newer version: `token-toolkit update /path/to/project` (it keeps your `tkit.toml` and every kit file you
changed; `--force` overwrites them; a status line you removed stays removed, `--statusline` sets it again). Remove it: `token-toolkit uninstall /path/to/project` (`--purge` also deletes
`tkit.toml`); that restores `settings.json` and CLAUDE.md to what they were without the kit.

What the installer writes into a project:

```
CLAUDE.md                          + a managed block (between <!-- tkit:start --> and <!-- tkit:end -->)
.gitignore                         + .claude/cache/
.claude/
├── tkit.toml                      the project's configuration (generated, then yours)
├── settings.json                  + three hooks, the status line, permission rules, one env variable (merged)
├── tkit/
│   ├── tkit.py                    the tool: look-ups, targets, hooks, status line (standard library only)
│   ├── bin/tkit, bin/hook         launchers that find a Python
│   ├── profiles/<name>.py, .toml  the profiles' plugins and defaults
│   └── manifest.json              what was installed, to update and uninstall cleanly
├── agents/                        Explore, deep-search, task-runner, doc-sync, change-reviewer (+ cad-visual-check, data-probe)
├── skills/                        tkit-tune, slim-claude-md, handover (+ cad-release)
└── cache/tkit/                    index, logs, results, ledgers, handover (gitignored)
```

## How it works

### 1. Less that is loaded every time

Claude Code loads CLAUDE.md into every session, and into every subagent unless that subagent sets
`omitClaudeMd: true` ([subagents](https://code.claude.com/docs/en/sub-agents.md)). Anthropic recommends staying
under 200 lines; `@imports` don't help, because imported files load along with the file that imports them
([memory](https://code.claude.com/docs/en/memory.md)). The toolkit:

- adds only a short block to CLAUDE.md, which tells Claude how to work with the toolkit (~520 tokens);
- gives the cheap subagents `omitClaudeMd: true`, because they don't need the project rules to search or to run a
  build;
- ships `/slim-claude-md`. It moves rules that concern only part of the code into `.claude/rules/*.md` with
  `paths:` frontmatter. Claude Code loads such a rule only when Claude reads or edits a matching file. Procedures
  move into skills, of which only the description is always loaded. The skill moves text verbatim and ends with
  `tkit coverage`, which checks that every sentence of the old CLAUDE.md still exists somewhere, so no requirement
  gets lost.

### 2. Session start: the project map

A `SessionStart` hook injects `tkit map` at startup, after `/clear` and after compaction. It holds every Python
file with its size and the first sentence of its docstring, the docs with their sections, the targets with their
state ("stale: params.py changed"), the data folders (file count, size, subfolders), the last commits and
uncommitted files. It is built from Python's `ast` and
cached by modification time, which takes 0.1 s and no model tokens. Docstrings are the summaries, so they are
written once, stay in the code, and never cost tokens to regenerate. `tkit doctor` lists files without one.

### 3. Look things up instead of reading files

| command | answers | instead of |
|---|---|---|
| `tkit find NAME` | where NAME is defined (with its line and continued comment), every use, mentions in docs | grep plus opening files |
| `tkit outline FILE` | functions, classes, constants by `# ---- section`, Markdown headings, all with line ranges | reading the file to see what's in it |
| `tkit show FILE SYMBOL` | one function, method, constant, Markdown section or JSON key, numbered | reading the file |
| `tkit impact FILE` | which modules import it (also indirectly), which targets it feeds | reasoning about the import graph |
| `tkit info FILE` | summary of exports (profiles), images (with the token cost of viewing), CSV, notebooks | opening binaries |

Claude then reads the lines it needs with `Read` and `offset`/`limit`. That also loads the path-scoped rules for
that file, and `Edit` requires a prior `Read` anyway.

### 4. Guards: hooks that refuse waste, once

A `PreToolUse` hook checks every `Read`, `Grep` and `Bash` call (`tkit.py hook pre-tool`). Rules that must hold
every time belong in hooks, not in CLAUDE.md
([best practices](https://code.claude.com/docs/en/best-practices.md)). A guard never blocks for good: it refuses
once with a useful answer, and if Claude repeats the same call, it goes through. So a guard can't lock Claude out of
something it really needs.

| guard | refuses | Claude gets instead |
|---|---|---|
| large file | a whole-file `Read` of a text file over `large_file_lines` (300), if it pays (see below) | the file's outline with line ranges |
| duplicate read | re-reading a file (or range) that is unchanged since this agent read it, if it pays | "still in your context" |
| artifacts | `Read`, `cat`, `Grep` content of STEP/STL/DXF/..., data files (`artifact_globs`) | "`tkit info FILE`" (a `Read` with `limit` <= 200, `head -n`, a Grep with `head_limit` <= 20 and any text file under 4 KB pass) |
| data folders | a content `Grep` whose scope includes a folder of artifact globs (e.g. the whole repo with `data/`), refused once | "narrow it to the code: path `src`, glob `*.py` or `!data/**`" |
| big `cat` | `cat`, `less`, ... of a large text file as the last stage of a command, if it pays; the body of a here-document and output into a file (`> f`, `&> f`) don't count | the outline |
| target command | running a configured target's command by hand | "`tkit run NAME`" |

**A refusal is weighed against its cost.** A refusal is not free: Claude answers it with one more request, and
every request re-reads the whole context from the prompt cache. A cache read costs `r` x the input price: 0.1 for
older models, 0.05 for Opus 5.5 and Sonnet 5.5, 0.025 for Fable 5.2. With Opus 5.5 and 230k tokens of context, one
refusal costs as much as 11.5k input tokens, which is more than many files it keeps out. A token that does get into
the context is written to the cache once (2 x for the 1-hour cache, 1.25 x for 5 minutes) and then re-read with each
later request (`r` x each). The large file, duplicate read and big `cat` guards therefore read the size and the model
of the agent's context from the session transcript (the `usage` of its last request) and refuse only if

```
saving x (w + r x expected_requests)  >  r x context  +  refusal x (w + r x expected_requests)
```

`saving` is the part of the file Claude would not read (half the file for a large file, the whole range for a
duplicate read; at most what Read or Bash would return), `refusal` is the length of the refusal text, `w` the cache
write price, `expected_requests` (20) the number of requests that still follow. Example with a 52 KB file (~15k
tokens) and a model with `r` = 0.1: at 20k context the large file guard refuses, at 400k it lets the read through;
with Fable 5.2 it still refuses at 400k. Without a transcript (or with `weigh_refusals = false`) every guard refuses
as before. The artifact and data folder guards are not weighed: a STEP or data file costs far more than any request.

Measured with `tkit savings` on a CAD session of prototyping.rc.speedrun (172 requests, context 80k to 348k tokens):
its two refusals cost $0.03 and $0.13; a picture Claude looks at costs only about 1-1.5k tokens, so there is no
guard for pictures.

The duplicate-read ledger is kept per session and per agent: a subagent starts with an empty context, so it may read
what the main conversation already read. Compaction or `/clear` resets the main conversation's ledger, because
afterwards the content really is gone. A broken or slow hook never blocks: any error is logged to
`.claude/cache/tkit/hook-errors.log` and the call goes through.

### 5. Targets: builds, tests, renders without the noise

A target is a named command in `tkit.toml` (`[targets.front] cmd = "uv run python scripts/build.py out"`).

- **Inputs** are the import closure of its Python script (found with `ast`), its `inputs` globs and the import
  closure of every Python file among them: the inputs of a `tests` target are its test files plus the modules they
  import. `tkit run` hashes them. If they and the command are unchanged since the last passing run, it answers
  "up to date" in 0.1 s. Write a glob for a whole folder as `dir/**/*` (`dir/**` matches only folders before
  Python 3.13).
  `tkit run affected` runs every target whose inputs changed; `requires` runs prerequisite targets first.
- **Output** goes to a log file. Claude sees one line with verdict, time and log path; the lines that matter
  (errors, warnings, the `success` line, your `summary` patterns, the CAD check words); and on failure the last 20
  lines. `tkit log NAME --grep=RE` digs deeper without reprinting everything.
- **Metrics**: after a passing run tkit compares the JSON files in `metrics` with the previous run and prints only
  what changed, e.g. `parts[knuckle].mass_g: 13 -> 14 (+1)`. That is usually all Claude needs to judge a change.
- **Long jobs**: the Bash tool stops after 10 minutes, so `tkit run NAME --detach` starts the run in the background
  and `tkit wait` (up to 9 minutes per call) prints the result. If the run is killed, its build is stopped too, and
  `tkit status` says "interrupted".
- **Publish**: `tkit publish NAME` copies outputs into the repo by the `publish` mapping. It refuses outputs of a
  failed or stale run and copies only files whose content changed. The CAD profile compares STEP files without their
  `FILE_NAME` timestamp and with style entities as an order-free set, and DXF files without their date and GUID
  header variables. A rebuild with unchanged geometry therefore changes nothing in git.

### 6. Subagents and models

Each subagent starts with an empty context and sends its own requests. They pay off when they keep noisy work out of
the main context and run on a cheaper model
([best practices](https://code.claude.com/docs/en/best-practices.md#know-what-subagents-cost)).

| who | model | CLAUDE.md | does |
|---|---|---|---|
| main conversation | your choice (default Opus, medium effort) | yes | design decisions, edits to the code |
| `Explore` | Haiku, low effort | no | locating: where a name is defined or used, which files do X. It replaces the built-in Explore, which runs on Opus with a subscription |
| `deep-search` | main model (`inherit`) | no | hard searches that need judgment: how or why something works, the cause of a bug |
| `task-runner` | Haiku, low effort | no | `tkit run` / `publish`, reads logs on failure, reports in <= 12 lines |
| `doc-sync` | Sonnet, low effort | yes (doc rules) | brings READMEs, tables and numbers in line with a change |
| `change-reviewer` | Sonnet | yes | independent review of the diff against the requirements |
| `cad-visual-check` (cad) | Sonnet, medium effort | no | judges preview renders for one visual question |
| `data-probe` (data) | Sonnet, low effort | no | answers one question about data files or model outputs with aggregate queries |
| any other subagent | Sonnet (`CLAUDE_CODE_SUBAGENT_MODEL`) | yes | general-purpose work Claude delegates |

Claude picks a subagent by its description; the CLAUDE.md block tells it which one is for what. Each one is told
to answer briefly, because what a subagent returns lands in the main context. `/usage` shows which subagents use
what share of your usage.

Searches are split by what they need. Locating something - where `KP_X` is set, which files import `params`, what
a file contains - is mechanical: `tkit find` and `tkit outline` do most of it, and Haiku is enough. A hard search
needs judgment: why the build reports an overlap, how a value flows from the config into a record, where a
behaviour comes from when no name is known, whether two places agree. A small model answers those with confidence
and often wrong, so they go to `deep-search`, which runs on the main model (`model: inherit` wins over
`CLAUDE_CODE_SUBAGENT_MODEL`), or Claude does them itself with the look-ups. Explore ends its answer with
`Needs deep-search: ...` when a question it was given needs judgment, and the CLAUDE.md block tells Claude to pass
it on.

### 7. Skills (you start them)

| skill | for |
|---|---|
| `/tkit-tune` | once after installing: complete `tkit.toml` |
| `/slim-claude-md` | split an oversized CLAUDE.md without losing a rule (checked by `tkit coverage`) |
| `/cad-release` (cad) | rebuild all, publish, renders if needed, docs, review. It runs on Sonnet and leaves the mechanical steps to Haiku |
| `/handover` | write a handover for a fresh conversation, then you type `/clear` (see "Status line and handover") |

The first three are set to `disable-model-invocation: true`, so Claude doesn't start them on its own. Claude starts
`/handover` when you agree to a handover it offered.

### 8. What it changes in `.claude/settings.json`

- `hooks.SessionStart`, `hooks.PreToolUse` and `hooks.UserPromptSubmit` (the handover hint), all calling
  `.claude/tkit/bin/hook`;
- `statusLine`: `tkit statusline`, only if the project has no status line of its own;
- `permissions.allow`: the read-only commands (`Bash(tkit find *)`, `outline`, `show`, `map`, `impact`, `info`,
  `status`, `log`, `wait`, `doctor`, `help`, also as `sh .claude/tkit/bin/tkit ...`), so look-ups don't ask for
  approval. `tkit run` and `tkit publish` are not pre-approved: they run the commands in `tkit.toml` and copy files;
- `permissions.ask`: `Edit(**/.claude/tkit.toml)` and `Edit(**/.claude/tkit/**)`, so Claude asks before it changes
  what `tkit run` executes or what the hooks run, also in `acceptEdits` mode;
- `env.CLAUDE_CODE_SUBAGENT_MODEL = "sonnet"` (only if you haven't set it), so general-purpose subagents don't run
  on Opus.

Your other settings are left alone. The installer recognises its own entries by the hook path and the rule texts;
an update removes the broad `Bash(tkit *)` rules of version 1.0.

## Using it day to day

What you do yourself still matters most ([best practices](https://code.claude.com/docs/en/best-practices.md)):

- **One task per session.** `/clear` between unrelated tasks. A long session re-sends its whole history with every
  turn. The map comes back after `/clear`, so starting fresh is cheap; `/handover` first keeps what the next task
  needs.
- **Compact with a focus** when a session must go on: `/compact keep the knuckle changes and the open checks`.
- **Effort and model per task.** The default (Opus, medium effort) suits design work. Use `/effort high` for tricky
  geometry or kinematics, and `/effort low` or `/model sonnet` for doc edits, renames, small fixes.
- **Say what you want checked.** "Change X, then run affected and tell me the metric changes" makes Claude use the
  runner and stop there, with no render and no doc pass you didn't ask for.
- **Look at `/usage` and `/context`** when a session feels expensive: they show where the tokens went.
- **Turn off MCP servers you don't need**: their tool lists are loaded into every session (`tkit doctor` lists
  them).

A typical CAD change, as Claude does it with the toolkit (illustrative):

```
tkit find SHOCK_RUN                    # where it is set and used
Read scripts/params.py offset 225 limit 20
Edit ...
task-runner: tkit run affected         # front, rear, car rebuild; centre is up to date
  -> front: PASS 2m51s; metrics: shock_ride_mm: 63.0 -> 64.2 (+1.2) ...
tkit publish front rear car            # only the changed STEP/STL/DXF
doc-sync: "SHOCK_RUN 47 -> 48, shock 64.2 mm at ride height"
```

## Configuration: .claude/tkit.toml

All keys are optional. Precedence: built-in defaults < profile defaults < this file. The lists
`project.artifact_globs`, `project.ignore_dirs`, `project.secret_globs` and `summary.patterns` add up instead: each
profile and this file extend them, and an entry `"!x"` removes `x` (e.g. `artifact_globs = ["!*.obj"]`).

```toml
profiles = ["cad"]

[project]
source_dirs = ["scripts"]                 # Python code: map, find, impact, import closure
doc_globs = ["*.md", "docs/**/*.md"]      # docs in the map, in `find` and in the outlines
ignore_dirs = [".venv", "out", "out_*"]   # folder names skipped while scanning (globs)
artifact_globs = ["*.step", "*.stl"]      # never read raw (the cad, data and ml profiles bring long lists)
secret_globs = [".env", "*.pem"]          # never printed by show/outline/info (default: a list of secret files)

[guards]
large_file_lines = 300        # whole-file Read of a longer file: refused once, with the outline
duplicate_reads = true        # re-reading an unchanged file: refused once
artifacts = true              # raw reads of artifact_globs: refused
direct_target_commands = true # running a target's command by hand: refused once
weigh_refusals = true         # large file, duplicate read and big cat guards refuse only if it pays (see Guards)
expected_requests = 20        # requests that still follow in a session (value of a token kept out of the context)
small_read_lines = 200        # a Read with limit <= this passes the artifact guard
small_grep_lines = 20         # a content Grep with head_limit <= this passes the artifact guards
small_artifact_bytes = 4096   # a text artifact up to this size (no NUL bytes, UTF-8) is read like any file

[savings.prices]              # tkit savings, the refusal weighing, the status line: $ per M tokens
"claude-opus-5-5" = [4, 20, 0.2]   # [input, output, cache read] by model id prefix; built in: prices of 2026-11

[handover]
hint = true                   # Claude offers a handover when it pays and a new task starts (status line too)
next_task_requests = 20       # requests the next task is expected to take (the saving is counted over these)
min_gain_usd = 0.10           # the net saving at which the hint comes
hint_step = 50000             # the hint comes again after this many tokens more
max_age_hours = 12            # an older handover file is not loaded

[map]
inject = true                 # inject the map at session start
max_files = 45                # list at most this many files (the largest), the rest: `tkit map --all`
max_chars = 6000
recent_commits = 5

[summary]                     # lines of a run's output that are kept in its summary
patterns = ['(?i)\b(error|exception|traceback|fail(ed|ure|s)?|warn(ing)?)\b']
max_lines = 25
tail_on_failure = 20

[targets.front]
cmd = "uv run python scripts/build.py out"   # run from the project root, through the shell
script = "scripts/build.py"   # entry file (default: the first .py in cmd); its import closure = inputs
inputs = ["data/*.json"]      # more inputs (globs)
requires = []                 # targets to bring up to date first
success = "ALL CHECKS PASSED" # regex that must appear (plus exit code 0)
summary = ["overlapping pairs [^0]"]   # extra regexes for summary lines
metrics = ["out/parts.json"]  # JSON compared with the previous run
timeout = 900                 # seconds
manual = false                # true: only when named, not in `affected` / `all`
cwd = "."

[targets.front.publish]       # tkit publish front: output glob -> folder (trailing /) or file
"out/step/*.step" = "cad/front_bulkhead/step/"
"out/parts.json" = "cad/front_bulkhead/parts.json"
```

## Commands

`tkit` is on the PATH inside Claude Code sessions (the SessionStart hook adds it); elsewhere use
`sh .claude/tkit/bin/tkit` or `python3 .claude/tkit/tkit.py`.

```
look-up
  map [--all]                      project map
  outline FILE... [--all]          symbols / sections / headings with line ranges
  find NAME [--all]                definition (+ its lines) and uses; NAME may be P.NAME
  show FILE [SYMBOL|L10-40|heading text|json.key.path]
  impact FILE...                   importers, targets fed
  info FILE...                     summaries of exports, images, CSV, notebooks
targets
  run NAME...|affected|all [--force] [--no-deps] [--detach] [--timeout=S]
  status [-v]                      result, age, staleness (and the last report with -v)
  log NAME [--tail=N|--head=N|--grep=RE]
  wait [JOB] [--max=S]
  publish [NAME...] [--dry-run] [--prune] [--force]
upkeep
  doctor                           always-loaded size, large files, docstrings, hooks, agents, MCP, targets
  coverage OLD NEW...              every sentence/bullet of OLD present verbatim in NEW
  init [--profile=cad] [--write] [--force]
  hook session-start|pre-tool|user-prompt   used by Claude Code
  statusline                       the status line (model, cost, context, $ per request), used by Claude Code
  savings [ID] [-v] [--list[=N]] [--json] [--dir=PATH]   cost and savings of a session, from its transcript
workspace
  workspace install|uninstall [DIR]   hooks + launcher for a folder with several repositories
  workspace list [DIR]
```

Look-ups only read files inside the project and never print files that match `project.secret_globs` (`.env`,
keys, credentials): they are pre-approved, so they must not become a way around the Read permissions.

## Profiles

A profile adds what one kind of project needs on top of the generic core. All profiles live in this repo under
`token_toolkit/profiles/<name>/`; a project can combine several (`--profile cad --profile ...`).

| | core (every project) | `cad` | `data` | `ml` (with `data`) |
|---|---|---|---|---|
| map, find, outline, show, impact | yes | | map lists the data folders | |
| read guards, duplicate-read ledger | yes | | content searches over data folders refused once | |
| targets: skip, summary, metrics diff, detach, publish | yes | CAD check words in summaries | | metric lines (AUC, RMSE, Sharpe, ...) in summaries |
| `info` | images, CSV, notebooks | STEP (solids, products, extent, units), STL (triangles, extent, volume, surface), DXF (entities, extent, circle diameters), 3MF, OBJ | record JSON (one record per line, or records inside an object), JSON Lines, CSV/TSV (delimiter and preamble found): records, fields, fill, ranges, frequent values; Parquet (rows, row groups, columns from the footer), SQLite (tables, rows), XLSX (sheets, size) | pickle/joblib (the classes referenced, read from the opcodes, never loaded; dangerous references flagged), PyTorch zip, `.npy`/`.npz`, safetensors |
| artifacts never read raw | none | STEP, STL, 3MF, DXF, DWG, BREP, IGES, OBJ, PLY, GLB, FCStd, ... | `data/**` (JSON, JSONL, CSV, XML, ...), Parquet, Feather, SQLite, DuckDB, XLSX, HDF5, archives | pickle, joblib, torch, ONNX, Keras, NumPy, safetensors, `mlruns/`, `wandb/` |
| publish compares | bytes, JSON values | STEP without timestamp and style order, DXF without dates and GUIDs | | |
| `init` guesses | `tests` target (pytest; inputs: tests, code, config, README if the tests read it), `lint` target (ruff) | a target per `build*.py` / `export*.py`, success line from its print | notes on data folders outside `data/` | notes on training and evaluation scripts |
| subagents | Explore, deep-search, task-runner, doc-sync, change-reviewer | cad-visual-check | data-probe | |
| skills | tkit-tune, slim-claude-md | cad-release | | |

### Adding a profile

```
token_toolkit/profiles/<name>/
├── profile.toml      defaults merged over the core (first line: a one-line description for `token-toolkit profiles`)
├── plugin.py         optional: info(path, data) -> list[str] | None
│                               normalize(path, data) -> bytes | None   (for publish comparisons)
│                               detect(root, python, source_dirs) -> (config fragment, notes)   (for init)
├── claude-md.md      optional: bullets appended to the CLAUDE.md block
├── agents/*.md       optional: subagents
└── skills/*/SKILL.md optional: skills
```

Plugins use the standard library only, never raise (return a message instead), and are tested in `tests/`.

## Several repositories in one session

Claude Code loads hooks and permission rules only from the `.claude/` folder of the directory a session starts in,
not from additional directories (`--add-dir`, or Claude Code on the web with several repositories); from those it
loads subagents and skills, and CLAUDE.md only with `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1`
([settings](https://code.claude.com/docs/en/settings.md)). A session that starts in a folder holding several
repositories would therefore get none of the guards and no map.

`token-toolkit workspace DIR` (or `python3 REPO/.claude/tkit/tkit.py workspace install DIR`, from any repository
with the kit) gives that folder its own `.claude/settings.json` hooks and a `tkit` launcher:

- the `PreToolUse` hook finds the repository of each call (the file read, the search path, the folder a command
  `cd`s into, the working directory) and applies that repository's guards and configuration;
- `tkit` runs the copy of the repository that holds the current directory;
- the `SessionStart` hook lists the repositories that use tkit and tells Claude to `cd` into one and run
  `tkit map` there, instead of injecting a dozen maps;
- a content Grep over several repositories at once is refused once ("narrow it to one repository").

Only the repositories present at install are used (`.claude/tkit-workspace/repos.txt`); see Risks and safeguards.

In Claude Code on the web the folder is rebuilt for every session, so the command belongs into the environment's
setup script, e.g.:

```bash
for d in */; do if [ -f "$d.claude/tkit/tkit.py" ]; then python3 "$d.claude/tkit/tkit.py" workspace install "$PWD"; break; fi; done
```

## Claude Code on the web, Codespaces, Windows

- **On the web and in Codespaces** the repository is cloned fresh. Everything the kit needs is committed under
  `.claude/`; the cache (index, logs, results) is rebuilt on demand in about a second. Results of earlier runs are
  not in the fresh clone, so the first `tkit run` of a session builds.
- **Python**: the launchers use `TKIT_PYTHON` if set, else `python3`, else `python`. tkit needs 3.11+ (`tomllib`).
  Targets use whatever their `cmd` says (`uv run python ...`).
- **Windows**: Claude Code runs hook commands in Git Bash, which runs the `sh` launchers; the PATH entry is written
  in Git Bash form. Without Git Bash the hooks don't run, and `python .claude/tkit/tkit.py ...` still works by hand.
  `--detach` uses a detached process group there.

## Risks and safeguards

- **Committed hooks run code.** `.claude/settings.json` makes Claude Code run `.claude/tkit/tkit.py` at session
  start and before every Read, Grep and Bash call, in every session of every person who opens the repository. Anyone
  who can change that file in a branch you open can run code on your machine. Review changes to `.claude/` like
  code, in particular in pull requests from others and in public repositories.
- **The workspace runs the repositories' code.** In workspace mode the hooks run the `tkit.py` of the repository a
  call concerns, but only of the repositories that were there at `workspace install` (`repos.txt`): a repository
  cloned later or a folder elsewhere is never run, and the `tkit` launcher ignores it too. Run the install again
  after adding a repository you trust.
- **`tkit run` runs what `tkit.toml` says.** The approval prompt shows `tkit run tests`, not the command behind it.
  Therefore `tkit run`/`publish` are not pre-approved, and edits to `.claude/tkit.toml` and `.claude/tkit/` ask
  first (`permissions.ask`). With `bypassPermissions` none of this asks.
- **Look-ups are pre-approved**, so they only read project files and never print secrets files (see Commands):
  `find` and the map skip files of `secret_globs`, and `log`/`wait` take only target and job names, never paths.
- **Pickles.** The `ml` profile reads pickle files opcode by opcode and never loads them; `data-probe` is told not
  to load pickles the project did not create. Its warning on references such as `os.system` or `eval` is a hint, not
  a check: a crafted pickle can hide them, so the summary says so when it finds none.
- **Refusals cost a turn.** A guard refuses once with an outline or a hint; a repeated call goes through. The extra
  request re-reads the whole context (0.025-0.1 x its size in input tokens, by model); the large file, duplicate
  read and big `cat` guards weigh this and let a call through when the refusal would cost more. `tkit savings`
  shows what each refusal cost. A refusal says "still in your
  context" only for files this agent read unchanged; Claude Code can drop old tool results without telling hooks,
  so the escape (repeat the call) stays necessary.
- **Cheaper models answer.** Explore and task-runner run on Haiku, data-probe, doc-sync and change-reviewer on
  Sonnet, and `CLAUDE_CODE_SUBAGENT_MODEL=sonnet` sets the default for other subagents. Hard searches go to
  `deep-search` on the main model (see "Subagents and models"), but Claude decides which search is hard: if an answer looks
  wrong, ask for `deep-search` by name. For a review on the main model, change `model:` in
  `.claude/agents/change-reviewer.md` to `inherit`. `CLAUDE_CODE_SUBAGENT_MODEL_FORCE` overrides every `model:`
  field, `inherit` included.
- **Stale results.** A target is skipped when its inputs are unchanged. Its inputs are the import closure and the
  `inputs` globs; a file a target reads that is in neither (data, a template) must be added to `inputs`, or the
  target answers "up to date" after a change. Globs skip ignored folders (`out`, `build`, `__pycache__`, ...) unless
  they name the folder (`out/stl/*.stl` counts). `tkit run NAME --force` always runs.

## Limits

- The guards work on the calls Claude makes. A script Claude writes that prints a STEP file isn't stopped.
- The duplicate-read ledger can't see context that Claude Code dropped without compaction. The "repeat the call"
  escape covers that.
- `find` and `impact` resolve imports statically: dynamic imports and `sys.path` tricks outside the source dirs
  are not followed. `inputs` globs cover what the closure misses.
- Token figures are estimates (bytes / 3.5 for text, Claude's image formula for pictures). The weighing of refusals
  assumes that Claude reads about half of a large file after a refusal. Prices are those of 2026-11; Haiku 5.5's
  higher price for prompts over 100k tokens is not modelled.
- `tkit savings` measures cost and usage; its savings are estimates by the rules in its section.
- The big `cat` guard reads the command with a shell-like parser (quotes, `|`, `&&`, `;`, `&`, newlines, `cd`,
  here-documents, redirections). Subshells, `$(...)`, variables and aliases are not followed.
- The status line and the handover hint estimate costs from the context size and the model's cache prices; output
  and new input come on top. The handover rule assumes the next task takes `next_task_requests` requests and that
  the new conversation starts like the current one did; a model without a known price gets no hint. The status line runs in the project of the session: in workspace
  mode (several repositories) there is no status line and no handover.
- The handover file lives in the project folder: two sessions in the same folder on the same machine share it, and
  the one that starts first after it was written loads it.
- The kit adds about 3k tokens to every request (its CLAUDE.md block, the subagent list, the map): $0.14 in the
  172-request session above. `tkit savings` shows whether a session paid it back.

## Developing this repo

```bash
uv sync                    # Python 3.11+, dev dependency: pytest
uv run pytest              # installs the kit into fake CAD, data and multi-repo projects and drives it like Claude would
```

- `token_toolkit/core/tkit/tkit.py` must stay standard-library only and run on Python 3.11.
- `tests/fixtures/small.parquet` was written with pyarrow (3 rows, 2 row groups, nested columns); the tests only
  read it.
- CI runs the tests on Linux and Windows with Python 3.11 and 3.13 (`.github/workflows/tests.yml`).
- Dependabot opens weekly pull requests for the uv dependencies and the GitHub Actions (`.github/dependabot.yml`).
