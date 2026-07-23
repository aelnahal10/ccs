# ccs: Claude Code Sessions

A fast, local CLI for browsing, resuming, and starting [Claude Code](https://claude.com/claude-code)
sessions. No hunting through hashed folder names, no `claude --resume` guesswork,
no network calls. Just your sessions, grouped by project, one command away.

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)

**`ccs ls`** lists every project and session, grouped, newest first:

![Grouped list of every project and session](docs/ccs-ls.png)

## Why

Claude Code stores every session as a transcript under `~/.claude/projects/`, in
folders with names like `C--Users-you-code-my--api`. Resuming the right one means
either remembering a UUID or squinting at `claude --resume`'s list. `ccs` reads
those transcripts directly and gives you a clean, fuzzy, keyboard-driven way to
find and resume (or start) a session in seconds.

## Features

- **Interactive picker**: arrow-key through projects and sessions, with type-to-filter.
- **Fuzzy everything**: `ccs go api` resumes the latest session in `my-api`; no full names.
- **Resume or start fresh**: jump back into a session, or spin up a new one in any project.
- **Readable listing**: grouped by project, newest first, with git branch, age, and a live-session marker.
- **Rename sessions**: give them memorable names, stored in a sidecar ccs owns (your transcripts are never touched).
- **Clean up orphans**: find (and optionally delete) sessions whose working directory is gone.
- **Local & private**: reads local files and shells out to `claude`. No network calls, ever.
- **One file, two deps**: `ccs.py` plus `rich` and `questionary`. Cross-platform.

## Install

The easiest way, straight from GitHub (no clone needed):

```bash
pipx install git+https://github.com/aelnahal10/ccs
```

[`pipx`](https://pipx.pypa.io) installs it in its own isolated environment and puts
`ccs` on your PATH. Plain `pip` works too:

```bash
pip install git+https://github.com/aelnahal10/ccs
```

Requires Python 3.10+; the only dependencies are `rich` and `questionary`.

### From source (for development)

```bash
git clone https://github.com/aelnahal10/ccs
cd ccs
pip install -e .
```

## Usage

| Command | What it does |
| --- | --- |
| `ccs` | Interactive picker: browse projects and sessions, then resume or start new |
| `ccs ls [filter]` | List all projects and sessions, grouped, newest first (optional fuzzy filter) |
| `ccs go <fuzzy\|id>` | Resume a fuzzy project (its most recent session), or a session ID / prefix |
| `ccs new [fuzzy]` | Start a new session in the current directory, or a fuzzy-matched project |
| `ccs rename <id> <name>` | Give a session a custom name |
| `ccs clean [--go]` | Find sessions whose working directory is gone; `--go` deletes after confirmation |

```bash
ccs ls api            # list only projects matching "api"
ccs go api            # resume the most recent session in the best "api" match
ccs go a1b2c3d4       # resume a specific session by ID (or first few chars)
ccs new               # new session in the current directory
ccs new payments      # new session in the "payments-service" directory
ccs rename a1b2c3d4 "rate limiting spike"
ccs clean             # dry run, lists orphans
```

Fuzzy matching works anywhere a name is expected: `api` matches `my-api`,
`pay` matches `payments-service`. You never type the hashed folder name.

## The interactive picker

Just run **`ccs`** (no arguments) for a two-step, keyboard-driven flow:

**1. Pick a project.** Each row shows the session count, last-active time, and
working directory (`✗ missing` if it's gone). Or start a brand-new session in the
current directory.

![ccs, the project picker](docs/ccs-picker-projects.png)

**2. Pick a session** to resume. Each row shows a live `●` marker, the prompt
label, short ID, age, and git branch. Or start a new session right in that
project, go back, or quit.

![ccs, the session picker after choosing a project](docs/ccs-picker-sessions.png)

**Type to filter** either list, **↑/↓** to move, **Enter** to open, **Ctrl+C** to
bail out.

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

## Configuration

| Variable | Effect |
| --- | --- |
| `CCS_CLAUDE_BIN` / `CLAUDE_BIN` | Full path to the `claude` executable, if it isn't on your PATH |
| `CLAUDE_CONFIG_DIR` | Use a non-default Claude Code config directory (ccs honours the same variable Claude Code does) |
| `CCS_DRY_RUN=1` | Print the `claude` command that would run instead of launching it |

ccs finds the `claude` binary automatically: it checks the variables above, then
your PATH, then common install locations (`~/.local/bin`, the Windows
desktop-managed copy, the npm global bin, and the usual Unix prefixes).

## Design notes

- **Rename is non-destructive.** Custom names live in a sidecar file ccs owns,
  `~/.claude/ccs-names.json` (`{session-id: name}`). Claude's own transcripts are
  never modified. Delete that file to revert every session to its derived label.
- **Orphan = working directory gone.** `ccs clean` flags sessions whose `cwd` no
  longer exists. UNC / network paths (e.g. `\\wsl.localhost\...`) are treated as
  unverifiable and are **never** flagged, because a stopped WSL instance or
  unmounted share must not make a real session look orphaned. `--go` deletes the
  transcript and its sidecar data folder, and only after you confirm.
- **Local only.** ccs reads Claude Code's own files and shells out to `claude`.
  It makes no network calls.

## Troubleshooting

### `ccs` isn't found after install

`pip` puts the `ccs` launcher in your Python scripts directory (`Scripts` on
Windows, `bin` on macOS/Linux). If your shell can't find `ccs`, that directory
isn't on your PATH. Add it, or use `pipx`, which manages PATH for you.

### Windows: "Access is denied" running `ccs`

Some locked-down Windows machines have a security policy (e.g. an Attack Surface
Reduction rule) that blocks newly-created `.exe` files in your user profile,
including pip's generated `ccs.exe`. You can work around it *without changing any
security settings*, because a script shim isn't a PE executable. Either add a
function to your PowerShell profile (`$PROFILE`):

```powershell
function ccs { python -X utf8 "<path-to>\ccs.py" @args }
```

or drop a `ccs.cmd` in a folder on your PATH:

```bat
@echo off
python -X utf8 "<path-to>\ccs.py" %*
```

Replace `<path-to>` with wherever you cloned this repo.

## Contributing

Issues and PRs welcome. The whole tool is a single file, `ccs.py`, with no
dependencies beyond `rich` and `questionary`. Please keep it that way unless
there's a strong reason not to.

## License

[MIT](LICENSE)
