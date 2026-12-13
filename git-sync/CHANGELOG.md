# Changelog

## 1.1.1

- **Security:** the panel now answers only Home Assistant ingress. Until now
  every other add-on on the same instance could reach the app directly,
  without logging in, and do everything the panel can do — replace the GitHub
  token, point the configuration at a different repository, restart Home
  Assistant. Opening the panel works exactly as before.
- **Security:** the built-in safety exclusions now hold against your own
  `.gitignore`. A line that re-includes excluded files — `!secrets.yaml`, or
  the common allow-list spelling `*` followed by `!*.yaml` — used to override
  them, and `secrets.yaml` or `.storage/` were committed and pushed like any
  other file. They are now kept out of every commit, whatever a `.gitignore`
  says. If yours contains such lines, check the repository and its history for
  these files and replace the credentials that were in them.
- **Security:** `secrets.yaml`, `.storage/`, `.cloud/`, `.ssh/` and
  `.git-credentials` are no longer synchronised even when the repository
  already contains them. A copy in the repository used to be treated like any
  other file: your local edits were pushed, and a version on main overwrote
  the local one without asking. If your repository carries such files, the
  next sync pull request proposes removing them from it — the files in your
  configuration directory are not touched. The repository's history still
  holds the old versions, so replace those credentials.
- When main adds or changes one of these files, changes from main are not
  applied until the files have been removed from the repository on GitHub. A
  Home Assistant notification names them; afterwards the sync continues on its
  own.
- Git hooks and file-monitor commands placed in the configuration directory's
  `.git` folder no longer run inside the app, where the GitHub token lives.

## 1.1.0

- The *Incoming from main* card can now be triggered by hand: **Check for
  changes** looks at the main branch right away instead of waiting for the
  next background check, and the card says when it last looked. The check only
  looks — applying the commits stays *Apply now*, or automatic pulling.
- This matters most with **Apply changes from main automatically** switched
  off. Background checking belongs to automatic pulling, so with it off
  nothing ever looked at main: the card reported "Up to date with main" no
  matter what had landed there, and there was no way to find out other than
  switching automatic pulling back on.

## 1.0.3

- The merge dialog no longer forces its suggested commit text on you: a small
  × inside the field clears it in one tap, and an empty field simply leaves the
  merge commit text to GitHub — the field now says so instead of looking like
  something you have to fill in.
- Opening that dialog now replaces the "Merge PR …" button instead of adding a
  second merge button underneath it — while you are deciding, only one button
  on screen merges anything.

## 1.0.2

- Maintenance release: the web framework the app is built on has been brought
  up to date. Nothing about how the app works changes — the point is to keep up
  with the fixes in that framework, not to ship a feature.

## 1.0.0

- The built-in safety exclusions are now re-established every time the app
  starts and before every commit. Until now they were written once, when the
  configuration directory was coupled — if they were later lost (a restored
  backup that predates the coupling, a git command run by hand in the
  configuration directory), the automatic commits kept running without any
  exclusions at all and pushed `secrets.yaml`, `.storage/` and the recorder
  database to your repository, while the panel showed a perfectly healthy
  state throughout. That can no longer happen.
- Fix: the database is now protected as completely as the panel promises.
  Alongside the recorder database itself, everything SQLite writes next to it
  (rollback journal, shared-memory and write-ahead files) and manual copies
  such as `.db.bak` were previously able to slip into the repository. They are
  now excluded in every profile.
- The sync profiles no longer offer the file group "UI-managed settings". It
  was marked experimental but had nothing behind it: ticking it versioned
  nothing at all, while suggesting that dashboards and UI-created automations
  were being backed up. The group is gone until there is an export that really
  does that.
- Fix: "Back" in the setup wizard is navigation again. It used to delete the
  GitHub connection — token, repository and profile — without asking, and
  since GitHub never shows a token a second time, correcting a repository
  choice cost you a brand new token. Step one now shows that the connection
  is still there and offers the way forward; disconnecting has its own
  clearly labelled button that says what it removes.
- Fix: picking a repository that has no commits yet is no longer a dead end
  with an unhelpful "a git command failed" much later. The wizard says what
  is missing and how to fix it, and blocks the step until you do.
- Fix: on an English instance the panel no longer appears in German for a
  moment while it loads.
- Fix: the "restart pending" banner can now be dismissed. Until now only a
  restart started from the panel cleared it — restarting from Developer
  Tools, the Supervisor or the power switch left it standing for good,
  asking you to do what you had just done.
- Creating a repository from the setup wizard now says what is actually
  wrong when it fails. A fine-grained token cannot create repositories —
  that is an account-level permission — and the wizard used to answer with
  the generic "GitHub denied access — is the token missing permissions?",
  sending you looking for a repository permission that was already set. It
  now names the two ways forward: create the repository on GitHub and pick
  it from the list, or use a classic token.
- The wizard, the documentation and the README now say which token does
  what: a fine-grained token with Contents and Pull-request write access is
  enough for a repository that already exists, while creating one from the
  wizard needs a classic token with the repo scope.
- The panel has a dark mode. Until now it was a bright white rectangle in
  the middle of a dark Home Assistant; it now follows the light/dark setting
  of your browser or operating system, across the dashboard, the setup
  wizard, the settings and every status colour.
- The dashboard now says why nothing is arriving from main. Automatic
  pulling waits until there are no uncommitted local changes — with
  auto-commit on that is a short delay, with auto-commit off it waits
  indefinitely, and until now the card simply showed commits sitting there
  with no explanation. The settings hints and the documentation say the same
  thing now.
- The quiet period before an automatic commit is now really a quiet period.
  The timer used to run from your *first* change and never restarted, so
  editing for ten minutes produced a commit every two — each one a snapshot
  of a half-finished file, described in the commit message as if it were
  done, all of it in the pull request whose job is to be readable. The timer
  now restarts with every further edit, so the commit lands once you stop.
  If you keep editing without a break, a commit is still made after four
  times the configured period, so nothing piles up uncommitted — that would
  also hold up changes coming in from main.
- After changes from main have landed, the panel now offers **Reload** as
  well as a restart. Most of what people edit — automations, scripts,
  scenes, template entities — is reloadable, and a reload takes seconds
  where a full restart takes the whole house offline for a minute or more.
- The reload is honest about its limits: it never reports the change as
  fully applied. The banner stays and says what only a restart activates —
  the `homeassistant:` block, integration setup, `custom_components/`. Both
  actions stay manual and locked while the configuration check reports an
  error.
- Fix: a failed restart used to show the raw code "restart_failed" instead
  of a sentence.
- Coupling no longer quietly proposes deleting your repository. Adopting
  main as the baseline turns every file that is on main but not in your
  configuration into a deletion in the very first pull request — including
  the README of a repository the wizard had just created one screen earlier.
  Git Sync now stops before coupling, lists what would be removed and asks
  you to confirm. As before, nothing changes on main until you merge.
- Checking for new commits is now adaptive. Around the moments that matter —
  after you merge the sync PR from the panel, after "Apply now", and right
  after something has been taken over — Git Sync checks every ten seconds for
  a few minutes, so what you just did shows up almost immediately. The rest of
  the time it idles at five minutes instead of every minute, which is a
  fraction of the previous requests to GitHub for a completely idle instance.
  The interval in the settings is that idle cadence; if you had set it
  yourself, your choice is untouched.
- The app now asks the Supervisor for fewer permissions than before. It only
  ever talked to Home Assistant Core — the configuration check, the restart
  and the notification service — but held the broader "manager" role, which
  also allows managing your other add-ons and reading their configuration
  including their secrets. It no longer does.
- Home Assistant now watches the app and restarts it if its background loop
  ever stops responding. Until now a wedged process meant automatic commits
  and pulls silently stopped, with the panel as the only place you could
  have noticed.
- The documentation now says plainly that the GitHub token is part of Home
  Assistant's add-on backups. That has always been the case — it is what
  makes a restore work — but the previous wording read as if the token never
  left the instance at all.
- Installing and updating no longer builds the container on your own device.
  Git Sync now ships pre-built images for aarch64 and amd64: adding the
  repository URL installs in seconds instead of minutes, and an update is a
  layer pull rather than another build on a Raspberry Pi.

## 0.9.0

- The "Incoming from main" card now also shows what has already arrived: a
  "Recently applied" list of the last five main commits your configuration
  already carries, each linking to the commit on GitHub. So the card answers
  both questions at once — what is still waiting, and what came in last.

## 0.8.0

- Before merging the sync PR, the panel now asks for the text of the merge
  commit: the merge button opens an input prefilled with a suggestion
  (summarizing the PR's changed files, plus the PR number), and the text you
  confirm becomes the headline of the squash commit on main.

## 0.7.2

- Fix: button labels no longer overflow the card frame — when a card is too
  narrow for a row of buttons (e.g. ".gitignore bearbeiten" and "Verbindung
  trennen" in the setup card), the buttons now wrap onto their own line
  instead of running out of the card.

## 0.7.1

- The settings button in the header now shows a proper gear icon — the
  previous symbol looked more like a sun or brightness control.

## 0.7.0

- The panel now speaks English as well as German. On first start it follows
  your browser language; a DE/EN switch in the header changes it at any
  time, and the choice is remembered for the instance.
- The language applies beyond the panel: Home Assistant notifications, the
  collecting pull request and the automatic commit messages are written in
  it too.
- The template for automatic commit messages follows the language as long
  as it is untouched ({dateien}/{anzahl} in German, {files}/{count} in
  English). Both spellings keep working, so a template you wrote yourself
  survives a language switch.
- The panel is now mobile friendly: on phones and narrow windows the
  dashboard and settings stack into a single column, the setup wizard
  (stepper, repository form, profile picker) fits small screens, and long
  file paths or branch names no longer overflow the layout.
- Buttons and toggles are easier to hit on touch screens, and focusing an
  input field on iOS no longer zooms the whole page.
- The dashboard card collecting local changes is now called
  "Änderungen aus HA" / "Changes from HA" (previously "Offener
  Sync-PR"), making it clearer that it holds the changes made in
  Home Assistant.
- The setup wizard and the documentation now point out that GitHub's
  repository setting "Automatically delete head branches" should stay
  switched off — Git Sync manages the lifetime of the sync branch itself.

## 0.6.0

- Commits listed on the dashboard (in the collecting pull request and under
  incoming changes) now link to the commit on GitHub, so the actual file
  changes are one click away.
- Fix: after the collecting pull request was merged, the next pull kept
  creating empty merge commits that re-imported the already-merged history —
  resurrecting the just-deleted sync branch on GitHub and listing old
  commits in the next pull request. Merges that would bring no changes are
  now skipped entirely and the sync branch restarts cleanly from main.
- The restart reminder and the automatic configuration check now only
  trigger when a pull actually changed files, not on history-only updates.
- Fix: the first file in the local-changes list (and in auto-generated
  commit messages) lost the first character of its name when it was a
  modified file — e.g. "ustom_components/…" instead of "custom_components/…".

## 0.5.1

- Fix: when creating the collecting pull request failed once (network
  hiccup, missing pull-request permission on a fine-grained token), the
  pushed sync branch stayed on GitHub without a PR forever. The app now
  retries automatically in the background, the dashboard shows the real
  cause plus a "PR jetzt anlegen" button, and a failed PR creation no
  longer masks a successful commit.

## 0.5.0

- After changes from main land in the configuration, the app now runs the
  configuration check (`ha core check`) automatically and shows the result
  in a dashboard banner. A restart of Home Assistant (`ha core restart`)
  can be triggered right there — always as an explicit, user-confirmed
  action, and locked while the check reports an error.
- Optional persistent notification when a restart is pending (on by
  default, configurable).

## 0.4.1

- Fix: "Jetzt übernehmen" (and background auto-pull) failed right after
  coupling, before the first commit was pushed — the sync branch does not
  exist on GitHub yet and the fetch aborted. A missing remote sync branch
  is now tolerated.
- Git and GitHub errors now land in the app log with their real cause, so
  "Details im App-Protokoll" actually delivers details.

## 0.4.0

- Settings view in the panel: auto-pull and poll interval, auto-commit and
  quiet period, template for automatic commit messages ({dateien},
  {anzahl}), notification toggles, profile change without re-running the
  wizard, connection overview. Deliberately no push-mode switch — the
  PR-only principle is not an option.
- Persistent Home Assistant notifications (via the Supervisor API): on
  conflict (cleared automatically once resolved) and a one-time reminder
  when the collecting PR has been waiting for a merge longer than the
  configured period.

## 0.3.0

- Sync engine: the panel can now couple the configuration directory to the
  chosen repository (adopting main as the baseline — local differences stay
  as changes), commits local edits onto the sync branch, keeps exactly one
  collecting pull request, pulls main automatically in the background, and
  merges the PR on explicit request (squash; the sync branch restarts from
  main afterwards). Conflicts lock the merge and deep-link to the PR on
  GitHub — they are never resolved inside Home Assistant.
- New profile "Eigene .gitignore": the repo's own .gitignore governs the
  sync scope and can be edited right in the panel; it is preselected when
  the chosen repository already carries one. The built-in safety exclusions
  (secrets.yaml, .storage/, databases, logs) stay active in every profile
  via .git/info/exclude — the user's .gitignore is never touched.
- Auto-commit after a quiet period and auto-pull are configurable
  (/api/sync/settings); dashboard reworked to the four-card layout with
  conflict banner.

## 0.2.0

- Setup wizard: connect GitHub with a personal access token (validated via
  the GitHub API, stored only inside the app's private /data volume),
  choose or create the repository, pick the main branch (source of truth)
  and the sync branch, and select a sync profile (Komplett / Ohne
  Anwendungen / Nur Kern-Konfiguration / Benutzerdefiniert, with a
  lockfile-or-full switch for custom_components).
- Dashboard now shows the setup summary next to the git status; the GitHub
  connection can be disconnected again.

## 0.1.0

- Initial skeleton: ingress panel with a read-only git status view of the
  Home Assistant configuration directory (branch, remote, last commit,
  local changes, ahead/behind).
