## Working lean in this repo (tkit)
`tkit` = `.claude/tkit/bin/tkit` (on PATH in Claude Code sessions; otherwise `sh .claude/tkit/bin/tkit ...`).
- The session starts with a project map: files and their purpose, docs, targets, recent commits. Don't explore the tree again; `tkit map` reprints it.
- Locate, then read narrowly: `tkit find NAME` (definition + uses), `tkit outline FILE` (symbols, sections, line ranges), then Read with offset/limit. `tkit show FILE SYMBOL` prints one function, constant or section.
- Guards: a whole-file Read over the size limit is refused once and the file's outline is shown; re-reading an unchanged file is refused once. Repeat the call if you really need it.
- Builds and tests run as targets: `tkit run NAME` or `tkit run affected` (skips targets whose inputs are unchanged; prints a summary and the metrics changes; full log: `tkit log NAME --grep=RE`). `tkit status`: what is stale. `tkit impact FILE`: what a file feeds.
- Delegate, and ask for short answers: searches -> `Explore` (Haiku); running targets -> `task-runner` (Haiku); docs after a change -> `doc-sync` (Sonnet); review of a finished change -> `change-reviewer` (Sonnet). Design decisions and code edits stay in the main conversation.
