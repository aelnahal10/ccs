"""ccs — Claude Code Sessions.

A local CLI for browsing and resuming your Claude Code sessions.

Sessions live as ``<session-id>.jsonl`` transcripts under
``~/.claude/projects/<encoded-cwd>/``. The folder name is a *lossy* encoding of
the working directory (path separators and ``:`` all become ``-``), so ccs never
tries to reverse it — it reads the real ``cwd`` out of the transcript instead.

Custom names set via ``ccs rename`` are stored in a sidecar file that ccs owns
(``~/.claude/ccs-names.json``); Claude's own transcripts are never modified.

Everything is local. This tool makes no network calls.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

try:
    import questionary
    from rich.console import Console
    from rich.table import Table
    from rich.text import Text
    from rich import box
except ImportError as exc:  # pragma: no cover - environment guard
    sys.stderr.write(
        f"ccs requires 'rich' and 'questionary' ({exc.name} is missing).\n"
        "Install them with:  pip install rich questionary\n"
    )
    raise SystemExit(1) from exc


# --------------------------------------------------------------------------- #
# Locations
# --------------------------------------------------------------------------- #

CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
PROJECTS_DIR = CLAUDE_DIR / "projects"
SESSIONS_DIR = CLAUDE_DIR / "sessions"
NAMES_FILE = CLAUDE_DIR / "ccs-names.json"

# How many transcript lines to scan for metadata. The first user message (which
# carries cwd + gitBranch) is always near the very top, so this stays cheap even
# for multi-megabyte transcripts.
META_SCAN_LINES = 80

# First-message text that is machinery rather than a real prompt.
_CONTINUATION_PREFIX = "this session is being continued"
_CAVEAT_PREFIX = "caveat: the messages below were generated"
_COMMAND_NAME_RE = re.compile(r"<command-name>\s*([^<]+?)\s*</command-name>")
_SYSTEM_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL | re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")

# Ensure UTF-8 output no matter how ccs is launched (cmd, PowerShell, a shim),
# so session prompts containing em-dashes, arrows, etc. never mojibake.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

console = Console()
err_console = Console(stderr=True)


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass
class Session:
    """One Claude Code session (a single ``.jsonl`` transcript)."""

    id: str
    path: Path
    mtime: float
    cwd: str | None
    git_branch: str | None
    first_prompt: str | None
    custom_name: str | None
    is_live: bool = False

    @property
    def label(self) -> str:
        """Human-readable title: custom name if set, else a derived one."""
        if self.custom_name:
            return self.custom_name
        return derive_label(self.first_prompt)

    @property
    def short_id(self) -> str:
        return self.id[:8]

    @property
    def modified(self) -> datetime:
        return datetime.fromtimestamp(self.mtime)


@dataclass
class Project:
    """A group of sessions that share a working directory."""

    cwd: str
    sessions: list[Session] = field(default_factory=list)

    @property
    def name(self) -> str:
        """Display name — the final path component of the cwd."""
        cleaned = self.cwd.replace("\\", "/").rstrip("/")
        tail = cleaned.rsplit("/", 1)[-1]
        return tail or self.cwd

    @property
    def latest_mtime(self) -> float:
        return max((s.mtime for s in self.sessions), default=0.0)

    @property
    def exists(self) -> bool:
        return cwd_exists(self.cwd)


# --------------------------------------------------------------------------- #
# Custom names sidecar
# --------------------------------------------------------------------------- #


def load_custom_names() -> dict[str, str]:
    """Load the ``{session_id: name}`` sidecar map, tolerating a missing/bad file."""
    if not NAMES_FILE.exists():
        return {}
    try:
        data = json.loads(NAMES_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        err_console.print(f"[yellow]warning:[/] could not read {NAMES_FILE.name}: {exc}")
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}


def save_custom_names(names: dict[str, str]) -> None:
    """Persist the custom-names map, creating the parent directory if needed."""
    NAMES_FILE.parent.mkdir(parents=True, exist_ok=True)
    NAMES_FILE.write_text(
        json.dumps(names, indent=2, ensure_ascii=False), encoding="utf-8"
    )


# --------------------------------------------------------------------------- #
# Transcript scanning
# --------------------------------------------------------------------------- #


def _extract_user_text(obj: dict) -> str | None:
    """Pull plain text out of a ``type == "user"`` transcript entry."""
    message = obj.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text")
                if isinstance(text, str):
                    return text
    return None


def read_session_meta(path: Path) -> tuple[str | None, str | None, str | None]:
    """Return ``(cwd, git_branch, first_user_text)`` from a transcript's head.

    Only the first ``META_SCAN_LINES`` lines are read; the first human prompt —
    which carries ``cwd`` and ``gitBranch`` — is always near the top. Unreadable
    or malformed lines are skipped rather than raising.
    """
    cwd: str | None = None
    branch: str | None = None
    first_user: str | None = None
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for index, raw in enumerate(handle):
                if index >= META_SCAN_LINES:
                    break
                line = raw.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if cwd is None and isinstance(obj.get("cwd"), str) and obj["cwd"]:
                    cwd = obj["cwd"]
                if branch is None and isinstance(obj.get("gitBranch"), str) and obj["gitBranch"]:
                    branch = obj["gitBranch"]
                if first_user is None and obj.get("type") == "user":
                    first_user = _extract_user_text(obj)
                if cwd is not None and first_user is not None and branch is not None:
                    break
    except OSError as exc:
        err_console.print(f"[yellow]warning:[/] could not read {path.name}: {exc}")
    return cwd, branch, first_user


def derive_label(first_prompt: str | None) -> str:
    """Turn a raw first user message into a short, readable session label."""
    if not first_prompt:
        return "(no prompt)"
    text = _WHITESPACE_RE.sub(" ", first_prompt).strip()
    if not text:
        return "(no prompt)"
    lowered = text.lower()
    if lowered.startswith("<local-command") or "<command-name>" in text[:60]:
        match = _COMMAND_NAME_RE.search(text)
        if match:
            return "/" + match.group(1).strip().lstrip("/")
        return "(slash command)"
    # Drop system-reminder blocks that sometimes wrap or precede the real prompt.
    if "<system-reminder>" in lowered:
        text = _WHITESPACE_RE.sub(" ", _SYSTEM_REMINDER_RE.sub("", text)).strip()
        if not text:
            return "(system message)"
        lowered = text.lower()
    if lowered.startswith(_CAVEAT_PREFIX):
        return "(slash command)"
    if lowered.startswith(_CONTINUATION_PREFIX):
        return "(continued session)"
    return _truncate(text, 72)


def load_live_session_ids() -> set[str]:
    """Session IDs currently marked ``busy`` in the runtime registry.

    ``~/.claude/sessions/*.json`` holds one record per Claude process (keyed by
    pid). A ``status`` of ``busy`` means that session is actively running.
    """
    live: set[str] = set()
    if not SESSIONS_DIR.is_dir():
        return live
    for entry in SESSIONS_DIR.glob("*.json"):
        try:
            record = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(record, dict):
            continue
        if record.get("status") == "busy" and isinstance(record.get("sessionId"), str):
            live.add(record["sessionId"])
    return live


def scan_sessions() -> list[Session]:
    """Discover every session transcript under the projects directory."""
    if not PROJECTS_DIR.is_dir():
        return []
    custom_names = load_custom_names()
    live_ids = load_live_session_ids()
    sessions: list[Session] = []
    for project_dir in PROJECTS_DIR.iterdir():
        if not project_dir.is_dir():
            continue
        for transcript in project_dir.glob("*.jsonl"):
            try:
                mtime = transcript.stat().st_mtime
            except OSError:
                continue
            cwd, branch, first_prompt = read_session_meta(transcript)
            session_id = transcript.stem
            sessions.append(
                Session(
                    id=session_id,
                    path=transcript,
                    mtime=mtime,
                    cwd=cwd,
                    git_branch=branch,
                    first_prompt=first_prompt,
                    custom_name=custom_names.get(session_id),
                    is_live=session_id in live_ids,
                )
            )
    sessions.sort(key=lambda s: s.mtime, reverse=True)
    return sessions


def group_by_project(sessions: list[Session]) -> list[Project]:
    """Group sessions by working directory, newest-active project first."""
    buckets: dict[str, Project] = {}
    for session in sessions:
        key = session.cwd or "(unknown working directory)"
        project = buckets.get(key)
        if project is None:
            project = Project(cwd=key)
            buckets[key] = project
        project.sessions.append(session)
    projects = list(buckets.values())
    for project in projects:
        project.sessions.sort(key=lambda s: s.mtime, reverse=True)
    projects.sort(key=lambda p: p.latest_mtime, reverse=True)
    return projects


# --------------------------------------------------------------------------- #
# Fuzzy matching
# --------------------------------------------------------------------------- #


def fuzzy_score(query: str, target: str) -> float | None:
    """Score how well ``query`` matches ``target``; ``None`` means no match.

    Substring hits outrank subsequence hits; earlier positions and word
    boundaries score higher. Higher is better.
    """
    query = query.lower().strip()
    target_lower = target.lower()
    if not query:
        return 0.0

    index = target_lower.find(query)
    if index != -1:
        score = 100.0 - index + (len(query) / max(len(target_lower), 1)) * 10.0
        if index == 0 or not target_lower[index - 1].isalnum():
            score += 15.0  # matched at a word boundary
        return score

    # Fall back to subsequence matching (all query chars in order).
    cursor = 0
    first_hit: int | None = None
    last_hit = 0
    for char in query:
        found = target_lower.find(char, cursor)
        if found == -1:
            return None
        if first_hit is None:
            first_hit = found
        last_hit = found
        cursor = found + 1
    span = last_hit - (first_hit or 0) + 1
    return 40.0 + (len(query) / max(span, 1)) * 20.0


def match_projects(projects: list[Project], query: str) -> list[Project]:
    """Projects matching ``query`` (by name or cwd), best match first."""
    scored: list[tuple[float, Project]] = []
    for project in projects:
        name_score = fuzzy_score(query, project.name)
        cwd_score = fuzzy_score(query, project.cwd)
        best = max((s for s in (name_score, cwd_score) if s is not None), default=None)
        if best is not None:
            scored.append((best, project))
    scored.sort(key=lambda pair: (pair[0], pair[1].latest_mtime), reverse=True)
    return [project for _, project in scored]


def match_session_by_id(sessions: list[Session], target: str) -> list[Session]:
    """Sessions whose ID equals or is prefixed by ``target`` (hex-ish only)."""
    lowered = target.lower()
    exact = [s for s in sessions if s.id.lower() == lowered]
    if exact:
        return exact
    if len(lowered) >= 4 and all(c in "0123456789abcdef-" for c in lowered):
        return [s for s in sessions if s.id.lower().startswith(lowered)]
    return []


def resolve_by_id_prefix(sessions: list[Session], prefix: str) -> list[Session]:
    """Sessions whose ID equals or starts with ``prefix`` (used by rename)."""
    lowered = prefix.lower()
    exact = [s for s in sessions if s.id.lower() == lowered]
    if exact:
        return exact
    return [s for s in sessions if s.id.lower().startswith(lowered)]


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def humanize_age(when: datetime) -> str:
    """Relative age, e.g. ``just now`` / ``5m ago`` / ``3d ago`` / ``2026-01-04``."""
    seconds = (datetime.now() - when).total_seconds()
    if seconds < 0:
        return "just now"
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    if seconds < 7 * 86400:
        return f"{int(seconds // 86400)}d ago"
    return when.strftime("%Y-%m-%d")


def _age_style(when: datetime) -> str:
    seconds = (datetime.now() - when).total_seconds()
    if seconds < 3600:
        return "green"
    if seconds < 7 * 86400:
        return "yellow"
    return "dim"


def cwd_exists(cwd: str | None) -> bool:
    """Whether a working directory is present on disk.

    UNC / network paths (``\\\\wsl.localhost\\...``, ``//host/share``) are treated
    as *present* — they can't be verified reliably offline, and a stopped WSL or
    unmounted share must never make a real session look orphaned.
    """
    if not cwd:
        return False
    if cwd.startswith("\\\\") or cwd.startswith("//"):
        return True
    try:
        return Path(cwd).exists()
    except OSError:
        return True  # unverifiable — do not treat as orphaned


# --------------------------------------------------------------------------- #
# Launching claude
# --------------------------------------------------------------------------- #


def find_claude_binary() -> Path | None:
    """Locate the ``claude`` executable, since it is often not on PATH.

    Order: ``CCS_CLAUDE_BIN`` / ``CLAUDE_BIN`` override → PATH → common install
    locations across Windows, macOS and Linux (the native installer's
    ``~/.local/bin``, the Windows desktop-managed copy, the npm global bin, and
    the usual Unix prefixes). Returns ``None`` if nothing is found.
    """
    for var in ("CCS_CLAUDE_BIN", "CLAUDE_BIN"):
        override = os.environ.get(var)
        if override and Path(override).exists():
            return Path(override)

    on_path = shutil.which("claude")
    if on_path:
        return Path(on_path)

    candidates: list[Path] = []
    home = Path.home()
    # Native installer (all platforms).
    candidates += [home / ".local" / "bin" / "claude.exe", home / ".local" / "bin" / "claude"]

    # Windows: desktop-managed copy and npm global bin.
    appdata = os.environ.get("APPDATA")
    if appdata:
        managed = Path(appdata) / "Claude" / "claude-code"
        if managed.is_dir():
            for version_dir in sorted(
                (p for p in managed.iterdir() if p.is_dir()), reverse=True
            ):
                candidates.append(version_dir / "claude.exe")
        npm = Path(appdata) / "npm"
        candidates += [npm / "claude.cmd", npm / "claude.exe", npm / "claude"]

    # macOS / Linux: common prefixes (Homebrew, system, user-local npm).
    candidates += [
        Path("/opt/homebrew/bin/claude"),
        Path("/usr/local/bin/claude"),
        Path("/usr/bin/claude"),
        home / ".npm-global" / "bin" / "claude",
    ]

    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _run_claude(extra_args: list[str], run_cwd: str | None, banner: str) -> int:
    """Resolve the claude binary and hand the terminal over to it.

    ``extra_args`` follow the executable (e.g. ``["--resume", id]``); an empty
    list starts a fresh session. Returns claude's exit code, or ``1`` on a launch
    failure. Honours ``CCS_DRY_RUN`` by printing the command instead of running.
    """
    binary = find_claude_binary()
    if binary is None:
        example = (
            "set CCS_CLAUDE_BIN=C:\\path\\to\\claude.exe"
            if os.name == "nt"
            else "export CCS_CLAUDE_BIN=/path/to/claude"
        )
        err_console.print(
            "[red]Could not find the 'claude' executable.[/]\n"
            "Make sure Claude Code is installed and on your PATH, or set the path "
            "explicitly:\n"
            f"  [cyan]{example}[/]"
        )
        return 1

    console.print(banner)
    command = [str(binary), *extra_args]

    if os.environ.get("CCS_DRY_RUN"):
        console.print(f"[dim]DRY RUN — would run:[/] {command}  [dim]cwd={run_cwd}[/]")
        return 0

    try:
        if binary.suffix.lower() in {".cmd", ".bat"}:
            # Batch shims must go through the shell to resolve and execute.
            completed = subprocess.run(
                subprocess.list2cmdline(command), cwd=run_cwd, shell=True
            )
        else:
            completed = subprocess.run(command, cwd=run_cwd)
    except OSError as exc:
        err_console.print(f"[red]Failed to launch claude:[/] {exc}")
        return 1
    return completed.returncode


def launch_resume(session: Session) -> int:
    """Resume ``session`` via ``claude --resume``, from its original cwd if present.

    Launching from the session's original working directory is both correct for
    resumption and puts the resumed work back where it belongs. If that directory
    is gone, it resumes from the current directory instead.
    """
    run_cwd: str | None = None
    if session.cwd and cwd_exists(session.cwd):
        run_cwd = session.cwd
    elif session.cwd:
        err_console.print(
            f"[yellow]Working directory is gone:[/] {session.cwd}\n"
            "Resuming from the current directory instead."
        )

    banner = (
        f"Resuming [bold cyan]{session.label}[/]  [dim]({session.short_id})[/]"
        + (f"  in [dim]{run_cwd}[/]" if run_cwd else "")
    )
    return _run_claude(["--resume", session.id], run_cwd, banner)


def launch_new(cwd: str | None, project_name: str | None) -> int:
    """Start a fresh ``claude`` session in ``cwd`` (which must exist)."""
    if not cwd or not cwd_exists(cwd):
        err_console.print(
            f"[red]Cannot start a new session — directory does not exist:[/] {cwd}"
        )
        return 1
    where = project_name or cwd
    banner = (
        f"Starting a [bold green]new session[/] in [bold cyan]{where}[/]  [dim]{cwd}[/]"
    )
    return _run_claude([], cwd, banner)


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #


def _session_table(project: Project) -> Table:
    table = Table(box=box.SIMPLE, show_header=False, pad_edge=False, padding=(0, 1))
    table.add_column("live", width=1, no_wrap=True)
    table.add_column("name", overflow="ellipsis", max_width=74)
    table.add_column("id", style="dim", no_wrap=True)
    table.add_column("modified", no_wrap=True)
    table.add_column("branch", style="magenta", no_wrap=True)
    for session in project.sessions:
        live = Text("●", style="green") if session.is_live else Text(" ")
        name = Text(session.label, style="bold yellow" if session.custom_name else "white")
        modified = Text(humanize_age(session.modified), style=_age_style(session.modified))
        branch = Text(session.git_branch or "", style="magenta")
        table.add_row(live, name, session.short_id, modified, branch)
    return table


def render_projects(projects: list[Project]) -> None:
    """Print projects and their sessions, grouped, to the console."""
    total_sessions = sum(len(p.sessions) for p in projects)
    console.print(
        f"[bold]{len(projects)}[/] project(s), "
        f"[bold]{total_sessions}[/] session(s)\n"
    )
    for project in projects:
        marker = "" if project.exists else "  [red]✗ missing[/]"
        header = Text.assemble(
            (project.name, "bold cyan"),
            ("  ", ""),
            (f"({len(project.sessions)})", "dim"),
        )
        console.print(header, end="")
        console.print(f"  [dim]{project.cwd}[/]{marker}")
        console.print(_session_table(project))


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #


def cmd_ls(name_filter: str | None) -> int:
    """``ccs ls [filter]`` — list projects and sessions, optionally fuzzy-filtered."""
    sessions = scan_sessions()
    if not sessions:
        console.print("[yellow]No Claude Code sessions found.[/]")
        console.print(f"[dim]Looked in {PROJECTS_DIR}[/]")
        return 0
    projects = group_by_project(sessions)
    if name_filter:
        projects = match_projects(projects, name_filter)
        if not projects:
            console.print(f"[yellow]No projects match[/] '{name_filter}'.")
            return 1
    render_projects(projects)
    return 0


def cmd_go(target: str) -> int:
    """``ccs go <fuzzy|id>`` — resume a session directly.

    A hex-ish token is tried as a session-ID prefix first; anything else (or an
    unmatched token) falls through to a fuzzy project-name match, resuming that
    project's most recent session.
    """
    sessions = scan_sessions()
    if not sessions:
        console.print("[yellow]No Claude Code sessions found.[/]")
        return 1

    id_matches = match_session_by_id(sessions, target)
    if len(id_matches) == 1:
        return launch_resume(id_matches[0])
    if len(id_matches) > 1:
        err_console.print(f"[yellow]'{target}' matches {len(id_matches)} sessions:[/]")
        for session in id_matches[:10]:
            err_console.print(f"  [dim]{session.short_id}[/]  {session.label}")
        err_console.print("Use more characters of the ID.")
        return 1

    projects = group_by_project(sessions)
    matches = match_projects(projects, target)
    if not matches:
        err_console.print(
            f"[red]No project or session matches[/] '{target}'.\n"
            "Try [cyan]ccs ls[/] to see what's available."
        )
        return 1

    project = matches[0]
    if len(matches) > 1:
        console.print(
            f"[dim]'{target}' → {project.name} "
            f"(also matched: {', '.join(p.name for p in matches[1:4])})[/]"
        )
    return launch_resume(project.sessions[0])


def cmd_new(target: str | None) -> int:
    """``ccs new [fuzzy]`` — start a fresh session.

    With no argument, starts ``claude`` in the current directory. With a fuzzy
    project name, starts it in that project's working directory.
    """
    if not target:
        return launch_new(os.getcwd(), None)

    sessions = scan_sessions()
    projects = group_by_project(sessions)
    matches = match_projects(projects, target)
    if not matches:
        err_console.print(
            f"[red]No project matches[/] '{target}'.\n"
            "Try [cyan]ccs ls[/], or [cyan]ccs new[/] to start in the current directory."
        )
        return 1

    project = matches[0]
    if len(matches) > 1:
        console.print(
            f"[dim]'{target}' → {project.name} "
            f"(also matched: {', '.join(p.name for p in matches[1:4])})[/]"
        )
    return launch_new(project.cwd, project.name)


def cmd_rename(prefix: str, new_name: str) -> int:
    """``ccs rename <id> <name>`` — set a custom name in the ccs sidecar."""
    new_name = new_name.strip()
    if not new_name:
        err_console.print("[red]Name cannot be empty.[/]")
        return 1

    sessions = scan_sessions()
    matches = resolve_by_id_prefix(sessions, prefix)
    if not matches:
        err_console.print(f"[red]No session with ID starting '{prefix}'.[/]")
        return 1
    if len(matches) > 1:
        err_console.print(f"[yellow]'{prefix}' matches {len(matches)} sessions:[/]")
        for session in matches[:10]:
            err_console.print(f"  [dim]{session.short_id}[/]  {session.label}")
        err_console.print("Use more characters of the ID.")
        return 1

    session = matches[0]
    names = load_custom_names()
    previous = names.get(session.id)
    names[session.id] = new_name
    save_custom_names(names)

    if previous:
        console.print(
            f"Renamed [dim]{session.short_id}[/]: "
            f"[dim]{previous}[/] → [bold yellow]{new_name}[/]"
        )
    else:
        console.print(f"Named [dim]{session.short_id}[/] → [bold yellow]{new_name}[/]")
    return 0


def find_orphans(sessions: list[Session]) -> list[Session]:
    """Sessions whose working directory no longer exists (local paths only)."""
    return [s for s in sessions if s.cwd and not cwd_exists(s.cwd)]


def _delete_session_files(session: Session) -> None:
    """Remove a session's transcript and its sidecar data directory, if present."""
    session.path.unlink(missing_ok=True)
    sidecar_dir = session.path.with_suffix("")
    if sidecar_dir.is_dir():
        shutil.rmtree(sidecar_dir, ignore_errors=True)


def cmd_clean(do_delete: bool) -> int:
    """``ccs clean [--go]`` — list orphaned sessions; delete them with ``--go``.

    An orphan is a session whose working directory is gone. Without ``--go`` this
    is a dry run. With ``--go`` it deletes after an explicit confirmation.
    """
    sessions = scan_sessions()
    orphans = find_orphans(sessions)

    if not orphans:
        console.print("[green]No orphaned sessions.[/] Every session's working directory exists.")
        return 0

    console.print(f"[bold]{len(orphans)}[/] orphaned session(s) "
                  f"[dim](working directory no longer exists)[/]\n")
    table = Table(box=box.SIMPLE, pad_edge=False)
    table.add_column("id", style="dim", no_wrap=True)
    table.add_column("name", overflow="ellipsis", max_width=60)
    table.add_column("missing directory", style="red")
    for session in orphans:
        table.add_row(session.short_id, session.label, session.cwd or "")
    console.print(table)

    if not do_delete:
        console.print("\n[dim]Dry run. Re-run with[/] [cyan]ccs clean --go[/] [dim]to delete these.[/]")
        return 0

    console.print()
    confirmed = questionary.confirm(
        f"Permanently delete {len(orphans)} orphaned session(s)?",
        default=False,
        auto_enter=False,
    ).ask()
    if not confirmed:
        console.print("[yellow]Cancelled.[/] Nothing was deleted.")
        return 0

    names = load_custom_names()
    deleted = 0
    for session in orphans:
        try:
            _delete_session_files(session)
        except OSError as exc:
            err_console.print(f"[red]Could not delete {session.short_id}:[/] {exc}")
            continue
        names.pop(session.id, None)
        deleted += 1
    save_custom_names(names)
    console.print(f"[green]Deleted {deleted} orphaned session(s).[/]")
    return 0


# --------------------------------------------------------------------------- #
# Interactive picker
# --------------------------------------------------------------------------- #

# Sentinel return values from the pickers (distinct from Project/Session objects).
_BACK = "\x00back"
_QUIT = "\x00quit"
_NEW = "\x00new"          # start a new session in the selected project
_NEW_CWD = "\x00new_cwd"  # start a new session in the current directory

PICKER_STYLE = questionary.Style(
    [
        ("qmark", "fg:#5fafff bold"),
        ("question", "bold"),
        ("pointer", "fg:#5fafff bold"),
        ("highlighted", "fg:#5fafff bold"),
        ("answer", "fg:#5fafff bold"),
        ("separator", "fg:#585858"),
        ("instruction", "fg:#808080 italic"),
    ]
)


def _ask_select(message: str, choices: list) -> object | None:
    """Run a styled questionary ``select``, degrading if the version is older.

    ``use_search_filter`` (type-to-filter) needs questionary >= 2.0; if it's
    unavailable we fall back to a plain arrow-key select rather than crash.
    """
    common = dict(choices=choices, style=PICKER_STYLE, pointer="❯")
    try:
        return questionary.select(
            message,
            instruction="— ↑/↓ move · type to filter · enter to open",
            use_search_filter=True,
            use_jk_keys=False,
            **common,
        ).ask()
    except TypeError:
        return questionary.select(
            message, instruction="— ↑/↓ move · enter to open", **common
        ).ask()


def _fmt_project_choice(project: Project, name_width: int) -> str:
    """Aligned one-line summary of a project for the picker."""
    name = _truncate(project.name, name_width).ljust(name_width)
    count = f"{len(project.sessions):>2} session(s)"
    age = humanize_age(project.sessions[0].modified).ljust(10)
    location = project.cwd if project.exists else f"{project.cwd}   ✗ missing"
    return f"{name}   {count}   {age}   {location}"


def _fmt_session_choice(session: Session, label_width: int) -> str:
    """Aligned one-line summary of a session for the picker."""
    live = "● " if session.is_live else "  "
    label = _truncate(session.label, label_width).ljust(label_width)
    age = humanize_age(session.modified).ljust(10)
    branch = f"   {session.git_branch}" if session.git_branch else ""
    return f"{live}{label}   {session.short_id}   {age}{branch}"


def _pick_project(projects: list[Project]) -> Project | str | None:
    """Prompt for a project. Returns a Project, ``_NEW_CWD``, or ``None`` to quit."""
    name_width = min(max((len(p.name) for p in projects), default=4), 28)
    total = sum(len(p.sessions) for p in projects)

    choices: list = [
        questionary.Choice(title=_fmt_project_choice(p, name_width), value=p)
        for p in projects
    ]
    choices.append(questionary.Separator())
    choices.append(
        questionary.Choice(title="＋  New session in the current directory", value=_NEW_CWD)
    )
    choices.append(questionary.Choice(title="✕  Quit", value=_QUIT))

    answer = _ask_select(
        f"Select a project   ({len(projects)} projects · {total} sessions)", choices
    )
    if answer is None or answer == _QUIT:
        return None
    return answer


def _pick_session(project: Project) -> Session | str | None:
    """Prompt for a session. Returns a Session, ``_NEW``, ``_BACK``, or ``None``."""
    label_width = min(max((len(s.label) for s in project.sessions), default=4), 60)

    choices: list = [
        questionary.Choice(title=f"＋  New session in {project.name}", value=_NEW),
        questionary.Separator(),
    ]
    choices += [
        questionary.Choice(title=_fmt_session_choice(s, label_width), value=s)
        for s in project.sessions
    ]
    choices.append(questionary.Separator())
    choices.append(questionary.Choice(title="←  Back to projects", value=_BACK))
    choices.append(questionary.Choice(title="✕  Quit", value=_QUIT))

    location = project.cwd if project.exists else f"{project.cwd}  ✗ missing"
    answer = _ask_select(f"{project.name}   [{location}]", choices)
    if answer is None or answer == _QUIT:
        return None
    return answer


def cmd_interactive() -> int:
    """``ccs`` with no arguments — arrow-key project → session → resume or start new."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        err_console.print(
            "[yellow]The interactive picker needs a terminal.[/] "
            "Use [cyan]ccs ls[/], [cyan]ccs go <name>[/], or [cyan]ccs new[/] instead."
        )
        return 1

    sessions = scan_sessions()
    if not sessions:
        console.print("[yellow]No Claude Code sessions found.[/]")
        console.print(f"[dim]Looked in {PROJECTS_DIR}[/]")
        console.print("Start one anyway with [cyan]ccs new[/] (uses the current directory).")
        return 0
    projects = group_by_project(sessions)

    while True:
        choice = _pick_project(projects)
        if choice is None:
            return 0
        if choice == _NEW_CWD:
            return launch_new(os.getcwd(), None)
        project = choice
        while True:
            selection = _pick_session(project)
            if selection is None:
                return 0
            if selection == _BACK:
                break
            if selection == _NEW:
                return launch_new(project.cwd, project.name)
            return launch_resume(selection)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ccs",
        description="Manage and navigate your Claude Code sessions.",
        epilog="Run 'ccs' with no arguments for the interactive picker.",
    )
    sub = parser.add_subparsers(dest="command")

    p_ls = sub.add_parser("ls", help="list projects and sessions")
    p_ls.add_argument("filter", nargs="?", default=None, help="fuzzy project filter")

    p_go = sub.add_parser("go", help="resume a session by fuzzy name or ID")
    p_go.add_argument("target", help="fuzzy project name, or a session ID / prefix")

    p_new = sub.add_parser("new", help="start a NEW session (in a project, or current dir)")
    p_new.add_argument(
        "target", nargs="?", default=None,
        help="fuzzy project name to start in; omit to use the current directory",
    )

    p_rename = sub.add_parser("rename", help="give a session a custom name")
    p_rename.add_argument("id", help="session ID or prefix")
    p_rename.add_argument("name", nargs="+", help="the new name")

    p_clean = sub.add_parser("clean", help="find sessions whose directory is gone")
    p_clean.add_argument(
        "--go", dest="do_delete", action="store_true", help="delete them (after confirming)"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command is None:
            return cmd_interactive()
        if args.command == "ls":
            return cmd_ls(args.filter)
        if args.command == "go":
            return cmd_go(args.target)
        if args.command == "new":
            return cmd_new(args.target)
        if args.command == "rename":
            return cmd_rename(args.id, " ".join(args.name))
        if args.command == "clean":
            return cmd_clean(args.do_delete)
    except KeyboardInterrupt:
        console.print("\n[dim]Interrupted.[/]")
        return 130

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
