# ccs — Claude Code Sessions

A fast, local CLI for browsing, resuming, and starting [Claude Code](https://claude.com/claude-code)
sessions. No hunting through hashed folder names, no network calls — just your
sessions, grouped by project, one command away.

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

```
$ ccs ls
3 project(s), 12 session(s)

my-api  (5)  /home/you/code/my-api
  ●   add rate limiting to the auth endpoints   a1b2c3d4   just now   main
      fix flaky integration test                9f8e7d6c   2h ago     main
      ...

web-app  (4)  /home/you/code/web-app
      wire up the dashboard charts              4d5e6f70   1d ago     develop
      ...
```

## Install

```bash
pip install -e .
```

This installs the dependencies and a `ccs` command. Requires Python 3.10+; the
only dependencies are [`rich`](https://github.com/Textualize/rich) and
[`questionary`](https://github.com/tmbo/questionary). Works on Windows, macOS,
and Linux.

Prefer an isolated install? [`pipx`](https://pipx.pypa.io) works too:

```bash
pipx install -e .
```

## Usage

```
ccs                     Interactive picker: choose project → session → resume (or start new)
ccs ls                  List every project and session, grouped, newest first
ccs ls api              Same, fuzzy-filtered to matching projects
ccs go api              Resume the most recent session of the best-matching project
ccs go a1b2c3d4         Resume a specific session by ID (or first few characters)
ccs new                 Start a NEW session in the current directory
ccs new api             Start a NEW session in the best-matching project's directory
ccs rename a1b2c3d4 "rate limiting spike"       Give a session a custom name
ccs clean               List orphaned sessions (dry run)
ccs clean --go          Delete orphaned sessions, after confirmation
```

Fuzzy matching works everywhere a name is expected — `api` matches `my-api`,
`pay` matches `payments-service`. You never type the hashed folder name.

### The interactive picker

Run `ccs` with no arguments. It's a two-step, arrow-key flow:

1. **Pick a project** — aligned rows showing session count, last-active time, and
   the working directory (`✗ missing` if it's gone). Or choose **`＋ New session
   in the current directory`**.
2. **Pick a session** to resume — each row shows a live `●` marker, the prompt
   label, short ID, age, and git branch. Or choose **`＋ New session in <project>`**
   to start fresh there, **`← Back`**, or **`✕ Quit`**.

**Type to filter** either list, use **↑/↓** to move, **Enter** to open, and
**Ctrl+C** to bail out.

## How it works

- **Sessions** are the `<id>.jsonl` transcripts Claude Code writes under
  `~/.claude/projects/`. Each project folder's name is a *lossy* encoding of its
  working directory, so ccs reads the real path out of the transcript instead of
  trying to decode it.
- **Labels** come from each session's first real prompt (slash-command and
  "continued session" noise is collapsed to a short tag). A custom name set via
  `ccs rename` takes precedence.
- **Last-modified** is the transcript's file mtime; projects and sessions are
  always sorted newest-first.
- A green `●` marks a session that is currently running (`busy` in
  `~/.claude/sessions/`).
- **Resuming** launches `claude --resume <id>` from the session's original
  working directory; **new** launches `claude` in the chosen directory.

## Notes and design choices

- **Local only.** ccs never makes a network call. It reads Claude Code's own
  files and shells out to the `claude` binary — nothing else.
- **Rename is non-destructive.** Custom names live in a sidecar file that ccs
  owns, `~/.claude/ccs-names.json` (`{session-id: name}`). Claude's own
  transcripts are never modified. Delete that file to revert every session to its
  derived label.
- **Orphan = working directory gone.** `ccs clean` flags sessions whose `cwd` no
  longer exists on disk. UNC / network paths (e.g. `\\wsl.localhost\...`) are
  treated as unverifiable and are **never** flagged — a stopped WSL instance or
  unmounted share must not make a real session look orphaned. `--go` deletes the
  transcript and its sidecar data folder, and only after you confirm.
- **Finding `claude`.** ccs looks, in order, at `$CCS_CLAUDE_BIN` / `$CLAUDE_BIN`,
  then your PATH, then common install locations (`~/.local/bin`, the Windows
  desktop-managed copy, the npm global bin, and the usual Unix prefixes). If it
  can't be found, set `CCS_CLAUDE_BIN` to the full path of the `claude`
  executable.
- **`CCS_DRY_RUN=1`** prints the `claude` command that would run instead of
  launching it — handy for checking resolution.
- **Custom config dir.** If you run Claude Code with a non-default
  `CLAUDE_CONFIG_DIR`, ccs honours the same variable.

## Troubleshooting

### `ccs` isn't found after install

`pip` puts the `ccs` launcher in your Python scripts directory (`Scripts` on
Windows, `bin` on macOS/Linux). If your shell can't find `ccs`, that directory
isn't on your PATH — add it, or use `pipx`, which manages PATH for you.

### Windows: "Access is denied" running `ccs`

Some locked-down Windows machines have a security policy (e.g. an Attack Surface
Reduction rule) that blocks newly-created `.exe` files in your user profile —
including pip's generated `ccs.exe`. You can work around it *without changing any
security settings*, because a script shim isn't a PE executable. Either:

- Add a function to your PowerShell profile (`$PROFILE`):

  ```powershell
  function ccs { python -X utf8 "<path-to>\ccs.py" @args }
  ```

- Or drop a `ccs.cmd` in a folder that's on your PATH:

  ```bat
  @echo off
  python -X utf8 "<path-to>\ccs.py" %*
  ```

Replace `<path-to>` with wherever you cloned this repo.

## Contributing

Issues and PRs welcome. The whole tool is a single file, `ccs.py`, with no
dependencies beyond `rich` and `questionary` — keep it that way unless there's a
strong reason not to.

## License

[MIT](LICENSE)
