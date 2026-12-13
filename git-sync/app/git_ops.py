"""Git operations against the Home Assistant configuration directory.

Working model: the working tree lives permanently on the *sync branch*.
The main branch is the source of truth — it only ever changes through the
merge of the collecting pull request. Local edits are committed onto the
sync branch and pushed; incoming main commits are merged into the sync
branch (a conflict there is the same conflict GitHub shows in the PR, and
is resolved there, never locally).

Authentication: the GitHub token is injected per invocation via an
`http.extraheader` (like actions/checkout does) — it is never written to
the repository's .git/config.
"""

import base64
import fnmatch
import json
import logging
import os
import subprocess
import threading
from pathlib import Path

LOG = logging.getLogger("git-sync")

CONFIG_DIR = os.environ.get("CONFIG_DIR", "/homeassistant")

# Mutating git operations are serialized (API calls + background poller).
LOCK = threading.RLock()

ALWAYS_EXCLUDE = [
    "secrets.yaml",
    ".storage/",
    ".cloud/",
    ".ssh/",
    ".git-credentials",
    # Deliberately wide: covers the recorder database and everything SQLite
    # writes beside it (-journal, -shm, -wal) plus manual copies (.db.bak).
    # Excluding too much here is the safe direction to err in.
    "*.db*",
    "*.log*",
    ".uuid",
    ".ha_run.lock",
    "ip_bans.yaml",
    ".cache/",
    "deps/",
    "tts/",
    "image/",
    "backups/",
    "__pycache__/",
    "esphome/.esphome/",
    "esphome/secrets.yaml",
]

# The part of ALWAYS_EXCLUDE that holds credentials. For these, "excluded" is
# not enough: an exclude file only keeps *untracked* files out, and a
# .gitignore outranks it. So they are additionally never allowed in the index
# (see untrack_secrets) and never taken over from a remote branch (see
# incoming_secrets). Deliberately the narrow list — the wide patterns above
# ("*.log*", "image/") also match harmless files a repository may track.
SECRET_PATHS = [
    "secrets.yaml",
    ".storage/",
    ".cloud/",
    ".ssh/",
    ".git-credentials",
]

GROUP_PATHS = {
    "core": ["configuration.yaml", "automations.yaml", "scripts.yaml", "scenes.yaml"],
    "blueprints": ["blueprints/", "dashboards/"],
    "esphome": ["esphome/"],
    "themes_www": ["themes/", "www/"],
    "apps": ["custom_components/"],
}

MARK_BEGIN = "# >>> git-sync managed block — do not edit between the markers"
MARK_END = "# <<< git-sync managed block"
LOCKFILE = "custom_components.lock.json"
COMMIT_IDENT = ["-c", "user.name=Git Sync", "-c", "user.email=git-sync@addon.local"]

# /config/.git is writable by everything that can write /config — the file
# editor, Samba, any integration. A hook or an fsmonitor command planted there
# would run inside this container, next to the GitHub token. Command-line
# settings outrank the repository's own config, so neither can be switched
# back on from there.
HARDENING = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]


class GitError(Exception):
    def __init__(self, kind: str, detail: str = "", paths: list[str] | None = None):
        super().__init__(detail or kind)
        self.kind = kind
        self.detail = detail
        # "would_delete": the paths the first sync PR would propose removing,
        # so the panel can show them instead of a bare code.
        # "protected_incoming": the credential paths a remote branch touches.
        self.paths = paths or []


def _auth_args(token: str | None) -> list[str]:
    if not token:
        return []
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return [
        "-c", "credential.helper=",
        "-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}",
    ]


def _git(*args: str, token: str | None = None, timeout: int = 120,
         strip: bool = True) -> tuple[int, str, str]:
    cmd = ["git", "-C", CONFIG_DIR, "-c", f"safe.directory={CONFIG_DIR}", *HARDENING]
    cmd += _auth_args(token)
    cmd += list(args)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as err:
        return 1, "", str(err)
    return result.returncode, result.stdout.strip() if strip else result.stdout, result.stderr.strip()


def _must(*args: str, token: str | None = None, timeout: int = 120) -> str:
    code, out, err = _git(*args, token=token, timeout=timeout)
    if code != 0:
        raise GitError("git_failed", f"git {' '.join(args[:3])}…: {err or out}")
    return out


def _matches(path: str, patterns: list[str]) -> bool:
    """Would one of `patterns` ignore `path`? gitignore semantics, as far as
    the lists above use them: a pattern without a slash matches at any depth,
    one with a slash is anchored at the root, a trailing slash means
    "directories only" — and whatever sits below a match is matched too.

    `path` is relative to the configuration directory; a trailing slash marks
    a directory (git status reports untracked directories that way).
    """
    parts = path.rstrip("/").split("/")
    # Every component but the last is known to be a directory.
    directories = parts if path.endswith("/") else parts[:-1]
    for pattern in patterns:
        dir_only = pattern.endswith("/")
        body = pattern.rstrip("/")
        if "/" in body:
            anchor = body.split("/")
            pool = directories if dir_only else parts
            if len(pool) >= len(anchor) and all(
                    fnmatch.fnmatchcase(part, want) for part, want in zip(parts, anchor)):
                return True
        elif any(fnmatch.fnmatchcase(part, body) for part in (directories if dir_only else parts)):
            return True
    return False


def is_excluded(path: str) -> bool:
    """Covered by the built-in safety exclusions?"""
    return _matches(path, ALWAYS_EXCLUDE)


def is_secret(path: str) -> bool:
    """One of the credential paths that must never be tracked?"""
    return _matches(path, SECRET_PATHS)


def _literal(paths: list[str]) -> list[str]:
    """Pathspecs that mean exactly these paths, whatever characters they hold."""
    return [f":(literal){path}" for path in paths]


def is_repo() -> bool:
    code, out, _ = _git("rev-parse", "--is-inside-work-tree")
    return code == 0 and out == "true"


def has_commits() -> bool:
    code, _, _ = _git("rev-parse", "--verify", "HEAD")
    return code == 0


def remote_url() -> str | None:
    code, out, _ = _git("remote", "get-url", "origin")
    return out if code == 0 else None


def current_branch() -> str | None:
    code, out, _ = _git("rev-parse", "--abbrev-ref", "HEAD")
    return out if code == 0 else None


def coupling_state(repo_cfg: dict) -> str:
    """not_a_repo | no_origin | remote_mismatch | wrong_branch | coupled"""
    if not os.path.isdir(CONFIG_DIR):
        return "config_missing"
    if not is_repo():
        return "not_a_repo"
    url = remote_url()
    if not url:
        return "no_origin"
    expected = repo_cfg["full_name"].lower()
    normalized = url.lower().removesuffix(".git")
    override = (repo_cfg.get("clone_url") or "").lower().removesuffix(".git")
    if normalized != override and not (
        normalized.endswith(f"github.com/{expected}")
        or normalized.endswith(f"github.com:{expected}")
    ):
        return "remote_mismatch"
    if current_branch() != repo_cfg["sync_branch"]:
        return "wrong_branch"
    return "coupled"


def absent_locally(ref: str) -> list[str]:
    """Paths tracked at `ref` that do not exist in the configuration directory.

    After couple()'s mixed reset these show up as deletions in the work tree,
    and commit_and_push()'s `add -A` would carry them into the first sync PR —
    so this is exactly the list of files that PR would propose removing from
    main. NUL-separated, or git quotes paths with unusual characters.
    """
    code, out, _ = _git("ls-tree", "-r", "-z", "--name-only", ref, strip=False)
    if code != 0:
        return []
    root = Path(CONFIG_DIR)
    return sorted(path for path in out.split("\0") if path and not (root / path).exists())


def couple(token: str, repo_cfg: dict, force_remote: bool = False,
           confirm_deletions: bool = False) -> str:
    """Bring CONFIG_DIR into the working model; returns the final state.

    Raises GitError("would_delete") when adopting main as the baseline would
    put deletions into the first sync PR, unless the caller confirms them.
    """
    # clone_url is a test seam (local bare repo); production always github.
    https_url = repo_cfg.get("clone_url") or f"https://github.com/{repo_cfg['full_name']}"
    main = repo_cfg["main_branch"]
    sync = repo_cfg["sync_branch"]

    with LOCK:
        state = coupling_state(repo_cfg)
        if state == "config_missing":
            raise GitError("config_missing", CONFIG_DIR)

        if state == "not_a_repo":
            _must("init", "-b", main)
            state = "no_origin"

        if state == "no_origin":
            _must("remote", "add", "origin", https_url)
        elif state == "remote_mismatch":
            if not force_remote:
                raise GitError("remote_mismatch", remote_url() or "")
            _must("remote", "set-url", "origin", https_url)

        # Reject SSH remotes — pushes authenticate via HTTPS token headers.
        url = remote_url() or ""
        if url.startswith("git@") or url.startswith("ssh://"):
            if not force_remote:
                raise GitError("remote_mismatch", url)
            _must("remote", "set-url", "origin", https_url)

        _must("fetch", "origin", main, token=token, timeout=300)

        if not has_commits():
            # Fresh repository around an existing config: adopt remote main as
            # the baseline. Local differences stay as uncommitted changes —
            # but that cuts both ways: a file on main that /config does not
            # have becomes a *deletion* after the mixed reset, and `add -A`
            # would put it into the very first pull request. Nobody asked for
            # that, so it needs confirming.
            deletions = absent_locally("FETCH_HEAD")
            if deletions and not confirm_deletions:
                raise GitError("would_delete", f"{len(deletions)} path(s) on {main}",
                               paths=deletions)
            _must("update-ref", f"refs/heads/{main}", "FETCH_HEAD")
            _must("symbolic-ref", "HEAD", f"refs/heads/{main}")
            _must("reset", "--mixed", main)

        # Work on the sync branch from the current HEAD (no tree change).
        if current_branch() != sync:
            _must("checkout", "-B", sync)
        return coupling_state(repo_cfg)


def apply_excludes(profile: dict) -> bool:
    """Write the managed block in .git/info/exclude (never the user's .gitignore).

    Profile "eigene_gitignore": the user's own .gitignore governs the sync
    scope — the managed block then carries only the non-negotiable safety
    exclusions.

    Only the region between the markers is owned here; anything else in the
    file is kept. The file is rewritten only when the block is missing or
    outdated, so re-asserting it before every commit costs a read, not a
    write. Returns True when the file was actually changed.
    """
    lines = [MARK_BEGIN]
    lines += ALWAYS_EXCLUDE
    if profile.get("name") != "eigene_gitignore":
        groups = profile.get("groups", {})
        for key, paths in GROUP_PATHS.items():
            if key == "apps":
                continue
            if not groups.get(key, False):
                lines += paths
        if not groups.get("apps", False) or profile.get("apps_mode") == "lockfile":
            lines.append("custom_components/")
    lines.append(MARK_END)

    info = Path(CONFIG_DIR) / ".git" / "info"
    info.mkdir(parents=True, exist_ok=True)
    exclude = info / "exclude"
    original = exclude.read_text() if exclude.exists() else ""
    existing = original
    if MARK_BEGIN in existing:
        head = existing.split(MARK_BEGIN)[0]
        tail = existing.split(MARK_END, 1)[1] if MARK_END in existing else ""
        existing = head + tail
    content = existing.rstrip("\n")
    desired = (content + "\n\n" if content else "") + "\n".join(lines) + "\n"
    if desired == original:
        return False
    exclude.write_text(desired)
    return True


def write_lockfile(profile: dict) -> bool:
    """Record custom_components names+versions; returns True if file changed."""
    if profile.get("name") == "eigene_gitignore":
        return False
    if not profile.get("groups", {}).get("apps") or profile.get("apps_mode") != "lockfile":
        return False
    apps = {}
    root = Path(CONFIG_DIR) / "custom_components"
    if root.is_dir():
        for manifest in sorted(root.glob("*/manifest.json")):
            try:
                data = json.loads(manifest.read_text())
                apps[data.get("domain", manifest.parent.name)] = data.get("version", "unknown")
            except (OSError, ValueError):
                apps[manifest.parent.name] = "unreadable"
    target = Path(CONFIG_DIR) / LOCKFILE
    payload = json.dumps({"applications": apps}, indent=2, sort_keys=True) + "\n"
    if target.exists() and target.read_text() == payload:
        return False
    target.write_text(payload)
    return True


def _status() -> list[tuple[str, str]]:
    """(XY, path) per entry of `git status`.

    NUL-separated, so paths arrive as they are — the line format quotes
    anything with a space or an umlaut in it, and a quoted path matches no
    pattern. Unstripped: an unstaged modification (" M …") starts with a
    space, and stripping it would shift the columns.
    """
    code, out, _ = _git("status", "--porcelain", "-z", strip=False)
    if code != 0:
        return []
    fields = out.split("\0")
    entries = []
    index = 0
    while index < len(fields):
        field = fields[index]
        index += 1
        if len(field) < 4:
            continue
        if field[0] in "RC":
            index += 1  # a staged rename/copy carries its origin as an extra field
        entries.append((field[:2], field[3:]))
    return entries


def _only_excluded(directory: str) -> bool:
    """Does an untracked directory hold nothing but excluded files?

    Git reports an untracked directory as one entry. When a .gitignore
    re-includes excluded files, such a directory can consist of nothing the
    app would ever commit — and would keep the tree looking dirty for good.
    """
    code, out, _ = _git("ls-files", "--others", "--exclude-standard", "-z", "--",
                        *_literal([directory]), strip=False)
    files = [path for path in out.split("\0") if path]
    return code == 0 and bool(files) and all(is_excluded(path) for path in files)


def local_changes() -> list[dict]:
    """What the next commit would carry.

    Not simply `git status`: a .gitignore outranks .git/info/exclude, so a
    line like `!*.yaml` (the usual way to write an allow-list) or
    `!secrets.yaml` makes git offer files the safety exclusions cover.
    commit_and_push() never commits those — so they are not changes, and
    listing them would leave the tree "dirty" forever, which blocks
    auto-pull. A credential path that is still tracked only shows up once
    untrack_secrets() has staged its removal: that removal is the change.
    """
    changes = []
    for xy, path in _status():
        if xy == "??":
            if is_excluded(path) or (path.endswith("/") and _only_excluded(path)):
                continue
        elif is_secret(path) and "D" not in xy:
            continue
        changes.append({"state": xy.strip() or "??", "path": path})
    return changes


def _tracked_secrets(*args: str) -> list[str]:
    """Credential paths among the NUL-separated output of a listing command."""
    code, out, _ = _git(*args, strip=False)
    if code != 0:
        return []
    return [path for path in out.split("\0") if path and is_secret(path)]


def untrack_secrets() -> list[str]:
    """Take credential paths out of the index; returns what was removed.

    The exclusions only keep *untracked* files out. A repository that already
    carries secrets.yaml — an older setup, a template with a placeholder, a
    commit somebody pushed to main — has it tracked, and from then on every
    local edit of the real file would be committed and pushed like any other
    change. So these paths are never left in the index: the file on disk is
    untouched, the next commit records the removal, and the sync PR proposes
    taking the file out of the repository.
    """
    with LOCK:
        tracked = _tracked_secrets("ls-files", "-z")
        for start in range(0, len(tracked), 200):
            # --cached: the index only. -f is needed when the staged content
            # differs from both HEAD and the file; it never touches the file.
            _must("rm", "--cached", "-f", "-q", "--ignore-unmatch", "--",
                  *_literal(tracked[start:start + 200]))
        if tracked:
            LOG.warning("Stopped tracking %d protected path(s): %s",
                        len(tracked), ", ".join(tracked[:10]))
        return tracked


def _scrub_index() -> None:
    """After `add -A`: nothing protected may be left staged.

    This is the guarantee behind "never transferred". The managed block in
    .git/info/exclude is the first line of defence, but a .gitignore can
    negate it — so the index itself is checked: no credential path at all,
    and no newly added path the safety exclusions cover.
    """
    untrack_secrets()
    code, out, _ = _git("diff", "--cached", "--name-status", "--no-renames", "-z", strip=False)
    if code != 0:
        raise GitError("git_failed", "staged changes could not be inspected")
    fields = out.split("\0")
    added = [path for status, path in zip(fields[0::2], fields[1::2])
             if status == "A" and is_excluded(path)]
    for start in range(0, len(added), 200):
        _must("reset", "-q", "--", *_literal(added[start:start + 200]))
    if added:
        LOG.warning("Kept %d excluded path(s) out of the commit — a .gitignore "
                    "re-includes them: %s", len(added), ", ".join(added[:10]))


def incoming_secrets(ref: str) -> list[str]:
    """Credential paths that merging `ref` would write into /config.

    Git treats ignored files as expendable: a merge that brings a tracked
    secrets.yaml or .storage/auth silently overwrites the local one — with
    whatever the remote branch says. Three dots: what `ref` changed since the
    common ancestor, which is what a merge takes over. A removal is fine —
    by then the path is no longer tracked here (untrack_secrets), so the
    merge leaves the local file alone.
    """
    code, out, _ = _git("diff", "--name-status", "--no-renames", "-z", f"HEAD...{ref}",
                        strip=False)
    if code != 0:
        # No common ancestor: compare the trees themselves instead.
        code, out, _ = _git("diff", "--name-status", "--no-renames", "-z", "HEAD", ref,
                            strip=False)
        if code != 0:
            return []
    fields = out.split("\0")
    return sorted(path for status, path in zip(fields[0::2], fields[1::2])
                  if status != "D" and is_secret(path))


def _refuse_incoming_secrets(ref: str) -> None:
    paths = incoming_secrets(ref)
    if paths:
        raise GitError("protected_incoming", f"{ref} touches {', '.join(paths[:10])}",
                       paths=paths)


def commit_and_push(token: str, repo_cfg: dict, message: str, profile: dict) -> str | None:
    """Commit everything onto the sync branch and push. Returns commit sha."""
    with LOCK:
        # .git/info/exclude is untracked by design, so nothing ever restores
        # it: a backup predating the coupling, a hand-run git command or a
        # partially restored snapshot can leave the tree without a single
        # exclusion — and the `add -A` below would then push secrets.yaml and
        # .storage/ to the repository. Re-assert the block right before it.
        if apply_excludes(profile):
            LOG.warning("Safety exclusions were missing or outdated in "
                        ".git/info/exclude — restored before committing")
        untrack_secrets()
        write_lockfile(profile)
        if not local_changes():
            return None
        _must("add", "-A")
        _scrub_index()
        if _git("diff", "--cached", "--quiet")[0] == 0:
            return None  # everything that was staged turned out to be protected
        _must(*COMMIT_IDENT, "commit", "-m", message)
        sha = _must("rev-parse", "--short", "HEAD")
        _must("push", "-u", "origin", repo_cfg["sync_branch"], token=token, timeout=300)
        return sha


def fetch(token: str, repo_cfg: dict) -> None:
    with LOCK:
        _must("fetch", "origin", repo_cfg["main_branch"], token=token, timeout=300)
        # The sync branch only exists on the remote after the first push —
        # a missing ref must not fail the whole fetch.
        sync = repo_cfg["sync_branch"]
        code, _, _ = _git("fetch", "origin", sync, token=token, timeout=300)
        if code != 0:
            # Deleted on the remote (PR merge)? Then drop the stale tracking
            # ref, or integrate() would merge the already-merged history back
            # in — an empty merge commit that resurrects the branch on GitHub.
            ls_code, _, _ = _git("ls-remote", "--exit-code", "origin",
                                 f"refs/heads/{sync}", token=token, timeout=60)
            if ls_code == 2:
                _git("update-ref", "-d", f"refs/remotes/origin/{sync}")


def incoming_count(repo_cfg: dict) -> int:
    code, out, _ = _git("rev-list", "--count", f"HEAD..origin/{repo_cfg['main_branch']}")
    return int(out) if code == 0 and out.isdigit() else 0


def _commit_log(revs: str, limit: int) -> list[dict]:
    code, out, _ = _git("log", f"-{limit}", "--format=%h␟%s␟%cr", revs)
    commits = []
    if code == 0 and out:
        for line in out.splitlines():
            parts = line.split("␟")
            if len(parts) == 3:
                commits.append({"hash": parts[0], "subject": parts[1], "when": parts[2]})
    return commits


def incoming_commits(repo_cfg: dict, limit: int = 5) -> list[dict]:
    return _commit_log(f"HEAD..origin/{repo_cfg['main_branch']}", limit)


def applied_commits(repo_cfg: dict, limit: int = 5) -> list[dict]:
    """The main commits the local config already carries — newest first.

    The merge base is the newest main commit HEAD contains, so main's history
    up to that point is exactly what has been taken over so far (by "Jetzt
    übernehmen", by auto-pull, or by coupling in the first place).
    """
    code, base, _ = _git("merge-base", "HEAD", f"origin/{repo_cfg['main_branch']}")
    if code != 0 or not base:
        return []
    return _commit_log(base, limit)


def outgoing_commits(repo_cfg: dict, limit: int = 10) -> list[dict]:
    return _commit_log(f"origin/{repo_cfg['main_branch']}..HEAD", limit)


def outgoing_files(repo_cfg: dict) -> list[str]:
    """Paths the sync branch changes relative to main — the PR's diff."""
    code, out, _ = _git("diff", "--name-only",
                        f"origin/{repo_cfg['main_branch']}...HEAD")
    return out.splitlines() if code == 0 else []


def _is_ancestor(ancestor: str, descendant: str) -> bool:
    code, _, _ = _git("merge-base", "--is-ancestor", ancestor, descendant)
    return code == 0


def integrate(token: str, repo_cfg: dict) -> str:
    """Bring origin/sync and origin/main into the local sync branch.

    Returns ok | conflict. A dirty tree must be committed by the caller
    first (commit early is the whole philosophy).

    Raises GitError("protected_incoming") when a remote branch would write a
    credential path (secrets.yaml, .storage/, …) — nothing is merged then.

    A merge that would bring no content — identical trees, diverged history,
    the signature of a squash-merged PR — is skipped: it would only write an
    empty merge commit that re-imports the already-merged commits into the
    next PR.
    """
    sync = repo_cfg["sync_branch"]
    main = repo_cfg["main_branch"]
    with LOCK:
        # A credential path that is still tracked becomes a staged removal
        # here — a change like any other, to be committed before merging.
        untrack_secrets()
        if local_changes():
            raise GitError("dirty", "uncommitted changes")
        # GitHub-side updates of the PR branch (e.g. a conflict resolved in
        # the web editor) come first…
        code, remote_sync, _ = _git("rev-parse", "--verify", f"origin/{sync}")
        if code == 0:
            if _tree_of(f"origin/{sync}") == tree_hash():
                if not _is_ancestor(f"origin/{sync}", "HEAD"):
                    # The remote branch carries our content under stale
                    # pre-squash history (branch deletion after the PR merge
                    # never happened): reset it to the clean local history.
                    _git("push", f"--force-with-lease={sync}:{remote_sync}",
                         "origin", sync, token=token, timeout=300)
            else:
                _refuse_incoming_secrets(f"origin/{sync}")
                merge_code, _, err = _git(*COMMIT_IDENT, "merge", "--no-edit", f"origin/{sync}")
                if merge_code != 0:
                    _git("merge", "--abort")
                    return "conflict"
        # …then main itself.
        _refuse_incoming_secrets(f"origin/{main}")
        if _tree_of(f"origin/{main}") == tree_hash() and not _is_ancestor(f"origin/{main}", "HEAD"):
            # Same content as main, diverged history: our commits arrived
            # there as a squash — restart the branch from main.
            _must("reset", "--hard", f"origin/{main}")
        else:
            merge_code, _, err = _git(*COMMIT_IDENT, "merge", "--no-edit", f"origin/{main}")
            if merge_code != 0:
                _git("merge", "--abort")
                return "conflict"
        # If the merge produced commits, keep the PR branch on GitHub current.
        code, out, _ = _git("rev-list", "--count", f"origin/{sync}..HEAD")
        if code == 0 and out.isdigit() and int(out) > 0:
            _git("push", "origin", sync, token=token, timeout=300)
        return "ok"


def realign_after_merge(token: str, repo_cfg: dict) -> None:
    """After the PR merged (squash), restart the sync branch from main."""
    sync = repo_cfg["sync_branch"]
    main = repo_cfg["main_branch"]
    with LOCK:
        _must("fetch", "origin", main, token=token, timeout=300)
        # The checkout below makes /config look like main, and the stash
        # around it resets the tree to HEAD in between — either would
        # overwrite or delete a local credential file that one of the two
        # still tracks. Refuse; the next pull sorts it out through integrate(),
        # which knows how to untrack first.
        tracked = sorted(set(_tracked_secrets("ls-tree", "-r", "-z", "--name-only", "HEAD")
                             + _tracked_secrets("ls-tree", "-r", "-z", "--name-only",
                                                f"origin/{main}")))
        if tracked:
            raise GitError("protected_incoming",
                           f"{main} or HEAD tracks {', '.join(tracked[:10])}", paths=tracked)
        stashed = False
        if local_changes():
            _must("stash", "push", "-u", "-m", "git-sync: realign")
            stashed = True
        try:
            _must("checkout", "-B", sync, f"origin/{main}")
            # The merge flow just deleted the remote sync branch; drop the
            # tracking ref so the pre-squash history is never merged back in.
            _git("update-ref", "-d", f"refs/remotes/origin/{sync}")
        finally:
            if stashed:
                _git("stash", "pop")


def head_sha() -> str | None:
    code, out, _ = _git("rev-parse", "HEAD")
    return out if code == 0 else None


def tree_hash() -> str | None:
    code, out, _ = _git("rev-parse", "HEAD^{tree}")
    return out if code == 0 else None


def _tree_of(ref: str) -> str | None:
    code, out, _ = _git("rev-parse", f"{ref}^{{tree}}")
    return out if code == 0 else None


def last_commit() -> dict | None:
    code, out, _ = _git("log", "-1", "--format=%h␟%s␟%cr")
    if code != 0 or not out:
        return None
    parts = out.split("␟")
    return {"hash": parts[0], "subject": parts[1], "when": parts[2]} if len(parts) == 3 else None
