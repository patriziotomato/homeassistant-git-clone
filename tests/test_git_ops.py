"""End-to-end test of git_ops against a local bare repo simulating GitHub."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="gitsync-test-"))
BARE = TMP / "github.git"
CONFIG = TMP / "config"
WORK = TMP / "work"  # a second clone playing "someone edits on GitHub"

os.environ["CONFIG_DIR"] = str(CONFIG)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "git-sync" / "app"))
import git_ops  # noqa: E402

REPO = {
    "full_name": "jane-doe/ha-config",
    "main_branch": "main",
    "sync_branch": "ha-sync",
    "clone_url": str(BARE),
}
PROFILE_OA = {"name": "ohne_anwendungen",
              "groups": {"core": True, "blueprints": True, "esphome": True,
                         "themes_www": True, "apps": True},
              "apps_mode": "lockfile"}
PROFILE_OWN = {"name": "eigene_gitignore", "groups": {}, "apps_mode": None}

FAILED = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


def sh(*args, cwd=None):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"{args}: {result.stderr}")
    return result.stdout.strip()


# --- Seed the "GitHub" side: bare repo with a main branch
BARE.mkdir(parents=True)
sh("git", "init", "--bare", "-b", "main", str(BARE))
sh("git", "clone", str(BARE), str(WORK))
(WORK / "README.md").write_text("# config\n")
(WORK / "configuration.yaml").write_text("default_config:\nlogger:\n  default: info\n")
sh("git", "-C", str(WORK), "-c", "user.name=Remote", "-c", "user.email=r@x", "add", "-A")
sh("git", "-C", str(WORK), "-c", "user.name=Remote", "-c", "user.email=r@x", "commit", "-m", "Erststand")
sh("git", "-C", str(WORK), "push", "origin", "main")

# --- The HA config dir: not a repo yet, content differs from main
CONFIG.mkdir()
(CONFIG / "configuration.yaml").write_text("default_config:\nlogger:\n  default: warning\n")
(CONFIG / "automations.yaml").write_text("[]\n")
(CONFIG / "secrets.yaml").write_text("api_key: SUPERSECRET\n")
(CONFIG / ".storage").mkdir()
(CONFIG / ".storage" / "auth").write_text("{}")
cc = CONFIG / "custom_components" / "demo_app"
cc.mkdir(parents=True)
(cc / "manifest.json").write_text(json.dumps({"domain": "demo_app", "version": "1.2.3"}))

# 0) main carries README.md, which /config does not have. Adopting main as the
#    baseline would turn that into a deletion in the very first sync PR, so
#    coupling has to refuse until the user confirms it.
try:
    git_ops.couple(None, REPO)
    check("couple refuses to propose deletions", False, "no GitError raised")
except git_ops.GitError as err:
    check("couple refuses to propose deletions", err.kind == "would_delete", err.kind)
    check("the affected paths are reported", err.paths == ["README.md"], str(err.paths))
check("nothing was committed while refusing", not git_ops.has_commits())

# 1) Coupling adopts main as baseline, keeps local diffs
state = git_ops.couple(None, REPO, confirm_deletions=True)
check("couple -> coupled", state == "coupled", state)
check("on sync branch", git_ops.current_branch() == "ha-sync", str(git_ops.current_branch()))
git_ops.apply_excludes(PROFILE_OA)
git_ops.write_lockfile(PROFILE_OA)
paths = [c["path"] for c in git_ops.local_changes()]
check("local diff visible", "configuration.yaml" in paths and "automations.yaml" in paths, str(paths))
check("secrets excluded", not any("secrets" in p for p in paths), str(paths))
check(".storage excluded", not any(".storage" in p for p in paths), str(paths))
check("custom_components excluded (lockfile mode)",
      not any(p.startswith("custom_components/") for p in paths), str(paths))
check("lockfile tracked", git_ops.LOCKFILE in paths, str(paths))
lock = json.loads((CONFIG / git_ops.LOCKFILE).read_text())
check("lockfile content", lock["applications"].get("demo_app") == "1.2.3", str(lock))

# 1b) Regression: fetch before the first push — the sync branch does not
# exist on the remote yet, which must not fail the fetch ("Jetzt übernehmen"
# right after coupling).
try:
    git_ops.fetch(None, REPO)
    check("fetch tolerates missing remote sync branch", True)
except git_ops.GitError as err:
    check("fetch tolerates missing remote sync branch", False, str(err))

# 2) Commit & push onto the sync branch
sha = git_ops.commit_and_push(None, REPO, "Sync: Testlauf", PROFILE_OA)
check("commit pushed", sha is not None)
remote_branches = sh("git", "-C", str(BARE), "branch")
check("ha-sync on remote", "ha-sync" in remote_branches, remote_branches)
check("tree clean after commit", git_ops.local_changes() == [])
check("outgoing commits > 0", len(git_ops.outgoing_commits(REPO)) == 1)
files = set(git_ops.outgoing_files(REPO))
check("outgoing files cover the PR diff",
      {"configuration.yaml", "automations.yaml", git_ops.LOCKFILE} <= files, str(files))

# 3) main advances remotely -> incoming + clean integrate
sh("git", "-C", str(WORK), "pull", "origin", "main")
(WORK / "scripts.yaml").write_text("{}\n")
sh("git", "-C", str(WORK), "-c", "user.name=Remote", "-c", "user.email=r@x", "add", "-A")
sh("git", "-C", str(WORK), "-c", "user.name=Remote", "-c", "user.email=r@x", "commit", "-m", "Skripte ergänzt")
sh("git", "-C", str(WORK), "push", "origin", "main")
git_ops.fetch(None, REPO)
check("incoming detected", git_ops.incoming_count(REPO) == 1, str(git_ops.incoming_count(REPO)))
subjects = [c["subject"] for c in git_ops.applied_commits(REPO)]
check("pending commit not listed as applied", "Skripte ergänzt" not in subjects, str(subjects))
check("baseline listed as applied", "Erststand" in subjects, str(subjects))
result = git_ops.integrate(None, REPO)
check("integrate ok", result == "ok", result)
check("main change arrived", (CONFIG / "scripts.yaml").exists())
check("incoming now 0", git_ops.incoming_count(REPO) == 0)
applied = git_ops.applied_commits(REPO)
check("applied commit listed after integrate",
      applied and applied[0]["subject"] == "Skripte ergänzt", str(applied))
check("applied rows carry hash and age",
      all(c["hash"] and c["when"] for c in applied), str(applied))
check("applied history capped at five", len(git_ops.applied_commits(REPO)) <= 5, str(applied))

# 4) Conflict: same file changed on main and locally
(WORK / "automations.yaml").write_text("- id: remote_change\n")
sh("git", "-C", str(WORK), "-c", "user.name=Remote", "-c", "user.email=r@x", "add", "-A")
sh("git", "-C", str(WORK), "-c", "user.name=Remote", "-c", "user.email=r@x", "commit", "-m", "Automation remote")
sh("git", "-C", str(WORK), "push", "origin", "main")
(CONFIG / "automations.yaml").write_text("- id: local_change\n")
git_ops.commit_and_push(None, REPO, "Sync: automations.yaml", PROFILE_OA)
git_ops.fetch(None, REPO)
result = git_ops.integrate(None, REPO)
check("conflict detected", result == "conflict", result)
check("tree clean after aborted merge", git_ops.local_changes() == [])
check("local version kept", (CONFIG / "automations.yaml").read_text() == "- id: local_change\n")

# 5) Realign after (simulated) PR merge: resolve on "GitHub", merge to main
sh("git", "-C", str(WORK), "fetch", "origin", "ha-sync")
code = subprocess.run(["git", "-C", str(WORK), "-c", "user.name=Remote", "-c", "user.email=r@x",
                       "merge", "--no-edit", "origin/ha-sync"], capture_output=True, text=True)
sh("git", "-C", str(WORK), "checkout", "--theirs", "automations.yaml")
sh("git", "-C", str(WORK), "-c", "user.name=Remote", "-c", "user.email=r@x", "add", "-A")
subprocess.run(["git", "-C", str(WORK), "-c", "user.name=Remote", "-c", "user.email=r@x",
                "commit", "--no-edit"], capture_output=True, text=True)
sh("git", "-C", str(WORK), "push", "origin", "main")
(CONFIG / "scenes.yaml").write_text("[]\n")  # fresh uncommitted local edit survives realign
git_ops.realign_after_merge(None, REPO)
check("realigned to main", git_ops.incoming_count(REPO) == 0)
check("no outgoing after realign", git_ops.outgoing_commits(REPO) == [], str(git_ops.outgoing_commits(REPO)))
check("resolved content adopted", (CONFIG / "automations.yaml").read_text() == "- id: local_change\n",
      (CONFIG / "automations.yaml").read_text())
paths = [c["path"] for c in git_ops.local_changes()]
check("uncommitted edit survived realign", "scenes.yaml" in paths, str(paths))

# 6) Profile "eigene_gitignore": no group excludes, no lockfile
git_ops.apply_excludes(PROFILE_OWN)
exclude = (CONFIG / ".git" / "info" / "exclude").read_text()
check("own-gitignore: safety block present", "secrets.yaml" in exclude and ".storage/" in exclude)
check("own-gitignore: no custom_components exclude", "custom_components/" not in exclude, exclude)
check("own-gitignore: managed block exactly once", exclude.count(git_ops.MARK_BEGIN) == 1)
check("own-gitignore: no lockfile write", git_ops.write_lockfile(PROFILE_OWN) is False)

# 7) Squash-merged PR (merged on GitHub, branch deleted): the next pull must
#    not create an empty merge commit that re-imports the merged history and
#    resurrects the deleted sync branch.
git_ops.apply_excludes(PROFILE_OA)
git_ops.write_lockfile(PROFILE_OA)
sha = git_ops.commit_and_push(None, REPO, "Sync: scenes.yaml", PROFILE_OA)
check("cycle commit pushed", sha is not None)
sh("git", "-C", str(WORK), "pull", "origin", "main")
sh("git", "-C", str(WORK), "fetch", "origin", "ha-sync")
sh("git", "-C", str(WORK), "merge", "--squash", "origin/ha-sync")
sh("git", "-C", str(WORK), "-c", "user.name=Remote", "-c", "user.email=r@x",
   "commit", "-m", "Sync: scenes.yaml (#7)")
sh("git", "-C", str(WORK), "push", "origin", "main")
sh("git", "-C", str(WORK), "push", "origin", ":ha-sync")  # GitHub deletes the PR branch

git_ops.fetch(None, REPO)
code = subprocess.run(["git", "-C", str(CONFIG), "rev-parse", "--verify", "origin/ha-sync"],
                      capture_output=True).returncode
check("stale sync tracking ref pruned by fetch", code != 0)
result = git_ops.integrate(None, REPO)
check("integrate after squash ok", result == "ok", result)
check("no empty merge commit — realigned onto squashed main",
      git_ops.head_sha() == sh("git", "-C", str(CONFIG), "rev-parse", "origin/main"))
check("no outgoing after squash integrate", git_ops.outgoing_commits(REPO) == [],
      str(git_ops.outgoing_commits(REPO)))
check("remote sync branch stays deleted",
      "ha-sync" not in sh("git", "-C", str(BARE), "branch"))
check("content intact after realign", (CONFIG / "scenes.yaml").exists())

# 7b) Same cycle, but the branch deletion after the merge failed: the
#     lingering remote branch (identical content, pre-squash history) is
#     reset to the clean history instead of merged back in.
(CONFIG / "timers.yaml").write_text("{}\n")
git_ops.commit_and_push(None, REPO, "Sync: timers.yaml", PROFILE_OA)
sh("git", "-C", str(WORK), "pull", "origin", "main")
sh("git", "-C", str(WORK), "fetch", "origin", "ha-sync")
sh("git", "-C", str(WORK), "merge", "--squash", "origin/ha-sync")
sh("git", "-C", str(WORK), "-c", "user.name=Remote", "-c", "user.email=r@x",
   "commit", "-m", "Sync: timers.yaml (#8)")
sh("git", "-C", str(WORK), "push", "origin", "main")
git_ops.realign_after_merge(None, REPO)
git_ops.fetch(None, REPO)  # branch still on the remote -> tracking ref returns
result = git_ops.integrate(None, REPO)
check("integrate with lingering branch ok", result == "ok", result)
check("no empty merge with lingering branch",
      git_ops.head_sha() == sh("git", "-C", str(CONFIG), "rev-parse", "origin/main"))
check("lingering remote branch reset to main",
      sh("git", "-C", str(BARE), "rev-parse", "ha-sync")
      == sh("git", "-C", str(BARE), "rev-parse", "main"))
check("no outgoing after branch reset", git_ops.outgoing_commits(REPO) == [],
      str(git_ops.outgoing_commits(REPO)))

# 7c) Regression: the database safety block covers everything SQLite writes
#     next to the recorder database, plus manual copies of it. None of these
#     may reach the repository — not via local_changes(), not via git add -A.
db_files = ["home-assistant_v2.db", "home-assistant_v2.db-journal",
            "home-assistant_v2.db-shm", "home-assistant_v2.db-wal",
            "home-assistant_v2.db.bak", "home-assistant_v2.db.1"]
for name in db_files:
    (CONFIG / name).write_text("sqlite payload")
(CONFIG / "input_boolean.yaml").write_text("{}\n")  # a legitimate edit alongside
git_ops.apply_excludes(PROFILE_OA)
paths = [c["path"] for c in git_ops.local_changes()]
check("database sidecars not offered as changes",
      not any(p.startswith("home-assistant_v2.db") for p in paths), str(paths))
check("legitimate edit still offered", "input_boolean.yaml" in paths, str(paths))
git_ops.commit_and_push(None, REPO, "Sync: input_boolean.yaml", PROFILE_OA)
tracked = sh("git", "-C", str(CONFIG), "ls-files")
check("database sidecars untracked after commit",
      not any(name in tracked for name in db_files), tracked)

# 7d) The safety block holds in the "own .gitignore" profile too.
git_ops.apply_excludes(PROFILE_OWN)
paths = [c["path"] for c in git_ops.local_changes()]
check("own-gitignore: database sidecars still excluded",
      not any(p.startswith("home-assistant_v2.db") for p in paths), str(paths))
git_ops.apply_excludes(PROFILE_OA)
for name in db_files:
    (CONFIG / name).unlink()

# 8) Regression: an unstaged modification is reported as " M <path>" — the
#    leading space must not be stripped away, or the parser eats the first
#    character of the path ("ustom_components/…" in commit messages).
(CONFIG / "automations.yaml").write_text("- id: unstaged_edit\n")
entries = git_ops.local_changes()
check("unstaged modification path intact",
      entries == [{"state": "M", "path": "automations.yaml"}], str(entries))
git_ops.commit_and_push(None, REPO, "Sync: automations.yaml", PROFILE_OA)

# 9) Regression: the managed safety block is re-asserted on every commit.
#    `.git/info/exclude` is untracked, so nothing in git restores it — a
#    restored backup or a hand-run git command can wipe it, and the next
#    automatic `add -A` would push secrets.yaml and .storage/ to GitHub.
exclude_file = CONFIG / ".git" / "info" / "exclude"
exclude_file.unlink()
(CONFIG / "sensors.yaml").write_text("[]\n")
raw = sh("git", "-C", str(CONFIG), "status", "--porcelain")
check("lost exclude file: git itself would offer secrets", "secrets.yaml" in raw, raw)
paths = [c["path"] for c in git_ops.local_changes()]
check("lost exclude file: secrets are still not offered as changes",
      "secrets.yaml" not in paths and not any(p.startswith(".storage") for p in paths), str(paths))
sha = git_ops.commit_and_push(None, REPO, "Sync: sensors.yaml", PROFILE_OA)
check("commit succeeds after the exclude file was lost", sha is not None)
check("safety block restored by the commit",
      exclude_file.exists() and "secrets.yaml" in exclude_file.read_text())
tracked = sh("git", "-C", str(CONFIG), "ls-files").splitlines()
check("secrets.yaml still untracked", "secrets.yaml" not in tracked, str(tracked))
check(".storage still untracked", not any(p.startswith(".storage/") for p in tracked), str(tracked))
committed = sh("git", "-C", str(CONFIG), "show", "--name-only", "--format=", "HEAD").splitlines()
check("secrets.yaml absent from the commit", "secrets.yaml" not in committed, str(committed))
check("the real change was committed", "sensors.yaml" in committed, str(committed))
check("secrets.yaml never reached the remote",
      "secrets.yaml" not in sh("git", "-C", str(BARE), "ls-tree", "-r", "--name-only", "ha-sync"))

# 9b) Re-asserting is a cheap no-op while the block is intact, rewrites the
#     markers when someone edits inside them, and keeps the user's own lines.
check("re-assert is a no-op when the block is intact",
      git_ops.apply_excludes(PROFILE_OA) is False)
exclude_file.write_text("# meine eigene Regel\nnotizen.md\n"
                        + exclude_file.read_text().replace("secrets.yaml\n", ""))
check("hand edit inside the markers is reverted",
      git_ops.apply_excludes(PROFILE_OA) is True)
restored = exclude_file.read_text()
check("safety entry is back", "secrets.yaml" in restored, restored)
check("lines outside the markers survive", "notizen.md" in restored, restored)
check("managed block still exactly once", restored.count(git_ops.MARK_BEGIN) == 1, restored)

# 10) A second configuration directory whose content is a superset of main:
#     nothing on main is missing locally, so coupling must not stop to ask.
BARE2 = TMP / "github2.git"
CONFIG2 = TMP / "config2"
WORK2 = TMP / "work2"
sh("git", "init", "--bare", "-b", "main", str(BARE2))
sh("git", "clone", str(BARE2), str(WORK2))
(WORK2 / "configuration.yaml").write_text("default_config:\n")
sh("git", "-C", str(WORK2), "-c", "user.name=R", "-c", "user.email=r@x", "add", "-A")
sh("git", "-C", str(WORK2), "-c", "user.name=R", "-c", "user.email=r@x", "commit", "-m", "init")
sh("git", "-C", str(WORK2), "push", "origin", "main")
CONFIG2.mkdir()
(CONFIG2 / "configuration.yaml").write_text("default_config:\nlogger:\n")
(CONFIG2 / "automations.yaml").write_text("[]\n")

git_ops.CONFIG_DIR = str(CONFIG2)
REPO2 = {**REPO, "clone_url": str(BARE2)}
try:
    state = git_ops.couple(None, REPO2)
    check("no deletions -> couples without asking", state == "coupled", state)
except git_ops.GitError as err:
    check("no deletions -> couples without asking", False, f"{err.kind}: {err.detail}")
check("a local-only file is not a deletion",
      git_ops.absent_locally("origin/main") == [], str(git_ops.absent_locally("origin/main")))
check("coupling again is not blocked either",
      git_ops.couple(None, REPO2) == "coupled")
git_ops.CONFIG_DIR = str(CONFIG)

REMOTE = ["-c", "user.name=Remote", "-c", "user.email=r@x"]


def remote_tree(bare, branch="ha-sync"):
    return sh("git", "-C", str(bare), "ls-tree", "-r", "--name-only", branch).splitlines()


check("every credential path is also a safety exclusion",
      set(git_ops.SECRET_PATHS) <= set(git_ops.ALWAYS_EXCLUDE))

# 11) A .gitignore outranks .git/info/exclude. `!secrets.yaml` — or the usual
#     allow-list spelling, `*` followed by `!*.yaml` — re-includes what the
#     managed block excludes, and `add -A` would push it. The block has to
#     hold regardless.
git_ops.apply_excludes(PROFILE_OA)
check("tree clean before the .gitignore test", git_ops.local_changes() == [],
      str(git_ops.local_changes()))
(CONFIG / "home-assistant_v2.db").write_text("sqlite payload")
(CONFIG / "private").mkdir()
(CONFIG / "private" / "secrets.yaml").write_text("nested: SUPERSECRET\n")
spaced = CONFIG / "meine notizen"
spaced.mkdir()
(spaced / "secrets.yaml").write_text("spaced: SUPERSECRET\n")
(CONFIG / ".gitignore").write_text("!secrets.yaml\n!.storage/\n!*.db\n")
raw = sh("git", "-C", str(CONFIG), "status", "--porcelain", "-uall")
check("premise: the .gitignore makes git offer the secrets",
      "secrets.yaml" in raw and ".storage/auth" in raw and "home-assistant_v2.db" in raw, raw)
entries = git_ops.local_changes()
check("negating .gitignore: only the .gitignore itself is a change",
      entries == [{"state": "??", "path": ".gitignore"}], str(entries))
sha = git_ops.commit_and_push(None, REPO, "Sync: .gitignore", PROFILE_OA)
check("negating .gitignore: the commit goes through", sha is not None)
tree = remote_tree(BARE)
check("negating .gitignore: .gitignore reached the remote", ".gitignore" in tree, str(tree))
check("negating .gitignore: no secrets.yaml on the remote, at any depth",
      not any(p.endswith("secrets.yaml") for p in tree), str(tree))
check("negating .gitignore: no .storage on the remote",
      not any(p.startswith(".storage/") for p in tree), str(tree))
check("negating .gitignore: no database on the remote",
      "home-assistant_v2.db" not in tree, str(tree))
check("negating .gitignore: tree counts as clean afterwards",
      git_ops.local_changes() == [], str(git_ops.local_changes()))
check("negating .gitignore: nothing left to commit",
      git_ops.commit_and_push(None, REPO, "Sync: nichts", PROFILE_OA) is None)
check("negating .gitignore: local files untouched",
      (CONFIG / "secrets.yaml").read_text() == "api_key: SUPERSECRET\n"
      and (CONFIG / ".storage" / "auth").read_text() == "{}")

(CONFIG / ".gitignore").write_text("*\n!*.yaml\n!.gitignore\n")
(CONFIG / "groups.yaml").write_text("{}\n")
paths = sorted(c["path"] for c in git_ops.local_changes())
check("allow-list .gitignore: secrets.yaml is not offered, real YAML is",
      paths == [".gitignore", "groups.yaml"], str(paths))
git_ops.commit_and_push(None, REPO, "Sync: groups.yaml", PROFILE_OA)
tree = remote_tree(BARE)
check("allow-list .gitignore: real change pushed, secrets.yaml not",
      "groups.yaml" in tree and "secrets.yaml" not in tree, str(tree))

(CONFIG / ".gitignore").unlink()
(CONFIG / "home-assistant_v2.db").unlink()
(CONFIG / "private" / "secrets.yaml").unlink()
(CONFIG / "private").rmdir()
(spaced / "secrets.yaml").unlink()
spaced.rmdir()
git_ops.commit_and_push(None, REPO, "Sync: .gitignore entfernt", PROFILE_OA)
check("tree clean after the .gitignore test", git_ops.local_changes() == [],
      str(git_ops.local_changes()))

# 12) main gains tracked credential files. Git treats ignored files as
#     expendable: the merge would overwrite the local secrets.yaml and
#     .storage/auth with whatever main says. Nothing may be merged.
sh("git", "-C", str(WORK), "fetch", "origin", "main")
sh("git", "-C", str(WORK), "reset", "--hard", "origin/main")
(WORK / "secrets.yaml").write_text("api_key: FROM-MAIN\n")
(WORK / ".storage").mkdir()
(WORK / ".storage" / "auth").write_text('{"planted": true}')
(WORK / "notify.yaml").write_text("[]\n")
sh("git", "-C", str(WORK), *REMOTE, "add", "-A")
sh("git", "-C", str(WORK), *REMOTE, "commit", "-m", "Zugangsdaten auf main")
sh("git", "-C", str(WORK), "push", "origin", "main")
git_ops.fetch(None, REPO)
head_before = git_ops.head_sha()
try:
    git_ops.integrate(None, REPO)
    check("main with credentials is not merged", False, "no GitError raised")
except git_ops.GitError as err:
    check("main with credentials is not merged", err.kind == "protected_incoming", err.kind)
    check("the credential paths are reported",
          err.paths == [".storage/auth", "secrets.yaml"], str(err.paths))
check("refused merge left HEAD alone", git_ops.head_sha() == head_before)
check("local secrets.yaml not overwritten",
      (CONFIG / "secrets.yaml").read_text() == "api_key: SUPERSECRET\n",
      (CONFIG / "secrets.yaml").read_text())
check("local .storage/auth not overwritten",
      (CONFIG / ".storage" / "auth").read_text() == "{}")
check("nothing else of that commit arrived either", not (CONFIG / "notify.yaml").exists())

# …and taking them out of the repository again is all it takes.
sh("git", "-C", str(WORK), "rm", "-q", "-r", "secrets.yaml", ".storage")
sh("git", "-C", str(WORK), *REMOTE, "commit", "-m", "Zugangsdaten wieder entfernt")
sh("git", "-C", str(WORK), "push", "origin", "main")
git_ops.fetch(None, REPO)
result = git_ops.integrate(None, REPO)
check("integrate resumes once main is clean", result == "ok", result)
check("the rest of main arrived", (CONFIG / "notify.yaml").exists())
check("local credentials survived the whole episode",
      (CONFIG / "secrets.yaml").read_text() == "api_key: SUPERSECRET\n"
      and (CONFIG / ".storage" / "auth").read_text() == "{}")

# 13) A repository that already tracks secrets.yaml when it is coupled — an
#     older setup, or a template with a placeholder in it. After the mixed
#     reset the real file is a plain modification, and the first commit would
#     push it.
BARE3 = TMP / "github3.git"
CONFIG3 = TMP / "config3"
WORK3 = TMP / "work3"
sh("git", "init", "--bare", "-b", "main", str(BARE3))
sh("git", "clone", str(BARE3), str(WORK3))
(WORK3 / "configuration.yaml").write_text("default_config:\n")
(WORK3 / "secrets.yaml").write_text("api_key: PLACEHOLDER\n")
sh("git", "-C", str(WORK3), *REMOTE, "add", "-A")
sh("git", "-C", str(WORK3), *REMOTE, "commit", "-m", "init")
sh("git", "-C", str(WORK3), "push", "origin", "main")
CONFIG3.mkdir()
(CONFIG3 / "configuration.yaml").write_text("default_config:\nlogger:\n")
(CONFIG3 / "secrets.yaml").write_text("api_key: REALSECRET\n")

git_ops.CONFIG_DIR = str(CONFIG3)
REPO3 = {**REPO, "clone_url": str(BARE3)}
check("legacy repo couples", git_ops.couple(None, REPO3) == "coupled")
git_ops.apply_excludes(PROFILE_OA)
check("tracked secrets.yaml is taken out of the index",
      git_ops.untrack_secrets() == ["secrets.yaml"])
entries = sorted(git_ops.local_changes(), key=lambda c: c["path"])
check("its removal is the pending change, not its content",
      entries == [{"state": "M", "path": "configuration.yaml"},
                  {"state": "D", "path": "secrets.yaml"}], str(entries))
try:
    git_ops.integrate(None, REPO3)
    check("no merge while the removal is uncommitted", False, "no GitError raised")
except git_ops.GitError as err:
    check("no merge while the removal is uncommitted", err.kind == "dirty", err.kind)
sha = git_ops.commit_and_push(None, REPO3, "Sync: Erststand", PROFILE_OA)
check("legacy repo: first commit pushed", sha is not None)
check("legacy repo: sync branch proposes removing secrets.yaml",
      "secrets.yaml" not in remote_tree(BARE3), str(remote_tree(BARE3)))
leak = subprocess.run(["git", "-C", str(BARE3), "grep", "-q", "REALSECRET", "ha-sync"],
                      capture_output=True).returncode
check("legacy repo: the real secret never reached the remote", leak == 1, str(leak))
check("legacy repo: local secrets.yaml untouched",
      (CONFIG3 / "secrets.yaml").read_text() == "api_key: REALSECRET\n")
(CONFIG3 / "secrets.yaml").write_text("api_key: REALSECRET-2\n")
check("legacy repo: editing the secret is no change", git_ops.local_changes() == [],
      str(git_ops.local_changes()))

# main still carries the placeholder. The checkout in realign_after_merge()
# would write it over the real file — refuse.
try:
    git_ops.realign_after_merge(None, REPO3)
    check("realign refuses while main tracks a credential file", False, "no GitError raised")
except git_ops.GitError as err:
    check("realign refuses while main tracks a credential file",
          err.kind == "protected_incoming", err.kind)
check("realign refusal left the secret alone",
      (CONFIG3 / "secrets.yaml").read_text() == "api_key: REALSECRET-2\n")

# main unchanged since the common ancestor: merging it is harmless, the
# removal on our side simply stands.
(WORK3 / "scripts.yaml").write_text("{}\n")
sh("git", "-C", str(WORK3), *REMOTE, "add", "-A")
sh("git", "-C", str(WORK3), *REMOTE, "commit", "-m", "Skripte")
sh("git", "-C", str(WORK3), "push", "origin", "main")
git_ops.fetch(None, REPO3)
result = git_ops.integrate(None, REPO3)
check("legacy repo: unrelated main commit merges", result == "ok", result)
check("legacy repo: secret survived the merge",
      (CONFIG3 / "secrets.yaml").read_text() == "api_key: REALSECRET-2\n")
check("legacy repo: secrets.yaml stays untracked after the merge",
      "secrets.yaml" not in sh("git", "-C", str(CONFIG3), "ls-files").splitlines())

# main edits the tracked placeholder: that is a write to a credential path.
(WORK3 / "secrets.yaml").write_text("api_key: EDITED-ON-MAIN\n")
sh("git", "-C", str(WORK3), *REMOTE, "add", "-A")
sh("git", "-C", str(WORK3), *REMOTE, "commit", "-m", "Secret auf main geändert")
sh("git", "-C", str(WORK3), "push", "origin", "main")
git_ops.fetch(None, REPO3)
try:
    git_ops.integrate(None, REPO3)
    check("legacy repo: an edit of the secret on main is refused", False, "no GitError raised")
except git_ops.GitError as err:
    check("legacy repo: an edit of the secret on main is refused",
          err.kind == "protected_incoming" and err.paths == ["secrets.yaml"],
          f"{err.kind} {err.paths}")

# main finally drops the file: a removal is safe to take over.
sh("git", "-C", str(WORK3), "rm", "-q", "secrets.yaml")
sh("git", "-C", str(WORK3), *REMOTE, "commit", "-m", "Secret aus dem Repo entfernt")
sh("git", "-C", str(WORK3), "push", "origin", "main")
git_ops.fetch(None, REPO3)
result = git_ops.integrate(None, REPO3)
check("legacy repo: removal on main merges", result == "ok", result)
check("legacy repo: local secret still there after the removal on main",
      (CONFIG3 / "secrets.yaml").read_text() == "api_key: REALSECRET-2\n")
git_ops.CONFIG_DIR = str(CONFIG)

# 14) /config/.git is writable by everything that can write /config. A hook
#     or an fsmonitor command planted there must not run inside the app.
hook_marker = TMP / "hook-ran"
fsmonitor_marker = TMP / "fsmonitor-ran"
hook = CONFIG / ".git" / "hooks" / "pre-commit"
hook.parent.mkdir(exist_ok=True)
hook.write_text(f"#!/bin/sh\ntouch '{hook_marker}'\n")
hook.chmod(0o755)
sh("git", "-C", str(CONFIG), "config", "core.fsmonitor",
   f"sh -c \"touch '{fsmonitor_marker}'; false\"")
(CONFIG / "hardening.yaml").write_text("{}\n")
subprocess.run(["git", "-C", str(CONFIG), "status"], capture_output=True)
check("premise: plain git does run the planted fsmonitor", fsmonitor_marker.exists())
fsmonitor_marker.unlink()
paths = [c["path"] for c in git_ops.local_changes()]
check("change visible with fsmonitor disabled", "hardening.yaml" in paths, str(paths))
sha = git_ops.commit_and_push(None, REPO, "Sync: hardening.yaml", PROFILE_OA)
check("commit goes through with hooks disabled", sha is not None)
check("planted fsmonitor command did not run", not fsmonitor_marker.exists())
check("planted pre-commit hook did not run", not hook_marker.exists())
sh("git", "-C", str(CONFIG), "config", "--unset", "core.fsmonitor")
hook.unlink()

print()
print("FAILED: " + (", ".join(FAILED) if FAILED else "none"))
sys.exit(1 if FAILED else 0)
