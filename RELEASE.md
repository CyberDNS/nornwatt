# Release model

This document describes the release strategy for Nornwatt, including
how versions are managed, images are published, and release notes are produced.

---

## Version source of truth

The canonical application version lives in **`pyproject.toml`** under
`[project] version`. Version tags (`vX.Y.Z`) must match this value. The
version is set by the version commit on the release branch (see below); that
commit stays on the release branch and does not come back to `main`.

Current version: `0.8.0`

There is no separate prerelease tag format anymore — every tag is a normal
release. What used to be "prerelease vs. stable" is now "edge vs. promoted
to prod": every tag lands on edge automatically, and a maintainer decides
later whether/when to promote that exact version to prod.

---

## Release channels

| Channel   | How a version gets there                                  | Image tag(s)               | Intended audience            |
|-----------|-------------------------------------------------------------|-----------------------------|-------------------------------|
| **dev**   | every push to a release branch `release/vX.Y.Z` whose tests pass | `:dev`, `:sha-<short-sha>`, `:<X.Y.Z>-dev.<commit time>` | The maintainer's own trial of a reviewed version |
| **edge**  | tag `vX.Y.Z` on the release branch pushed (tests pass), GitHub Release published | `:edge`, `:<tag>`          | Early adopters                |
| **prod**  | a maintainer manually promotes an already-published edge version | `:latest` (retagged, not rebuilt) | All users |

A push to `main` runs the tests and publishes nothing: `main` gets merges all
the time, and the dev add-on must only offer versions that were reviewed.

Images are published to **GHCR**:
```
ghcr.io/cyberdns/nornwatt:<tag>
```

---

## Workflow overview

```
main branch ──► tests (every push; nothing is published)
     │
     │ reviewed commit
     ▼
release/v0.2.0 ──► tests ──► :dev, :sha-<sha>, :<dev version> ──► PR opens in
 (reviewed commit +        (multi-arch manifest)                  nornwatt-dev
  version commit,          (every push; nothing is published
  later copied fixes)       when the tests fail)
     │                 └──► documentation: release/v0.2.0 created from its
     │                      main (first push only), schema PR to that branch
     │
tag v0.2.0 on the release branch ─► tests ──► :edge, :v0.2.0 (image built and pushed)
                  └────► draft GitHub Release (auto-generated notes)
                              │
                    maintainer rewrites notes,
                        clicks "Publish"
                              │
                              ▼
                    release: published event ─────────────► PR opens in
                              │                               nornwatt-edge
                              └──► documentation: release/v0.2.0 tagged
                                   v0.2.0, PR opens to its edge

    (some time later, once v0.2.0 has proven stable on edge)
                              │
                              ▼
      maintainer runs "Promote to prod" in hassio-addons-repository
                              │
                              ▼
                    :latest retagged to v0.2.0 (no rebuild)
                    PR opens in nornwatt (prod folder)
```

- `.github/workflows/tests.yml` runs the tests on every pull request and
  every push to `main`.
- `.github/workflows/docker-publish.yml` is the publishing pipeline on a push
  to a release branch `release/v*` and on a tag push: it runs the tests
  (`tests.yml`, called as a reusable workflow) first, and builds and pushes
  the image only when they pass. For a release branch it then opens the dev
  add-on pull request (`sync-hassio-addons.yml`, called after the multi-arch
  manifest is pushed). Each job starts only after the one before succeeded,
  so a red "Publish Docker image" run at its "Tests" job means nothing was
  published for that commit, and the run is green only when the dev add-on
  pull request is open.
- `.github/workflows/release.yml` creates a **draft** GitHub Release on tag
  push.
- `.github/workflows/sync-hassio-addons.yml` opens the dev PR for a release
  branch (as the last job of `docker-publish.yml`, see above), and the edge
  PR when a release is **published** (not on tag push — this gives the
  curation step in between a chance to happen first).
- Promotion to prod lives entirely in `CyberDNS/hassio-addons-repository`
  (`promote-to-prod.yml`), not in this repo.
- `.github/workflows/sync-docs.yml` keeps the documentation site
  (`CyberDNS/nornwatt.com`, branches `main` / `edge` / `stable` and one
  `release/vX.Y.Z` per version) in step:
  - on a `main` push it sends the configuration schema to the documentation's
    `main` as a pull request (branch `sync/schema`);
  - on the first push of a release branch it creates the documentation's
    branch of the same name from the documentation's `main` at that moment,
    so the documentation of the version is fixed when its release branch is
    made; on every push of the release branch it sends that release's schema
    to it as a pull request (branch `sync/release-schema-vX.Y.Z`, changing
    only `src/data/schema.json`);
  - when a release is **published** it finds the code's release branch that
    holds the tagged commit (`scripts/release_branch_of.sh`), tags the
    documentation's branch of the same name with the released version and
    opens the pull request from it to `edge` (branch
    `promote/edge-v<released version>`). The released version can be higher
    than the branch name (see "A fix during the trial" below). It fails when
    no release branch or more than one holds the tagged commit, or when the
    documentation's branch is missing, describes another version or its
    schema pull request is still open: merge that pull request, then re-run
    the job.

  "Promote to prod" opens `edge` → `stable` from that tag. Needs the secret
  `DOCS_PAT`.

---

## Automated workflows

| Workflow | File | Triggered by |
|---|---|---|
| Tests | `tests.yml` | every PR and `main` push; on a release branch push and tag push as the first job of "Publish Docker image" |
| Publish Docker image | `docker-publish.yml` | every PR (build-only), `release/v*` push and tag push `v*` (tests first, then build and push) |
| Create release | `release.yml` | tag push `v*` (creates a draft) |
| Sync HA add-on repo | `sync-hassio-addons.yml` | `release/v*` push (as the last job of "Publish Docker image", after tests and image), and `release: published` |
| Sync documentation | `sync-docs.yml` | `main` push, `release/v*` push, and `release: published` |

All of them can also be run by hand ("Run workflow"); a run by hand does
what a push of its branch or tag does. "Publish Docker image" run by hand on
`main` also publishes: the tests, a dev image of `main`'s commit and the dev
add-on pull request, in order (on another branch it only runs the tests). For
a commit whose runs GitHub lost, run "Publish Docker image" on its release
branch.

### Required secrets

| Secret | Used by | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | all workflows in this repo | default; provided automatically |
| `HASSIO_ADDONS_PAT` | `sync-hassio-addons.yml` (passed on by `docker-publish.yml` for the dev sync) | push a branch and open a PR in `CyberDNS/hassio-addons-repository` |
| `DOCS_PAT` | `sync-docs.yml` | push branches and tags and open PRs in `CyberDNS/nornwatt.com` |

`HASSIO_ADDONS_PAT` must be a fine-grained PAT (or classic PAT) with:
- **Contents: Read & Write** on `CyberDNS/hassio-addons-repository`
- **Pull requests: Read & Write** on `CyberDNS/hassio-addons-repository`

The prod-promotion PAT (`GHCR_PROMOTE_PAT`, needs `write:packages` to retag
this repo's GHCR image) lives in `CyberDNS/hassio-addons-repository`, not here.

---

## Making a release

A version goes: review, then dev (the trial in a real house), then edge, later
stable.

### Dev: the release branch
Once a version is reviewed, a release branch is pushed:
1. Create `release/vX.Y.Z` from exactly the reviewed commit of `main`.
2. Add one commit on it that sets the version in `pyproject.toml` and the
   "Current version" line above: `chore(release): bump version to X.Y.Z`. No
   tag yet. Its body says in plain sentences what the version brings and
   what has to be done after the update; that becomes the dev changelog entry
   (see "Release notes strategy" below).
3. Push the branch. Every push of it starts one "Publish Docker image" run,
   which in this order, each step only after the one before succeeded:
   - runs the full test suite (the same as on a pull request),
   - publishes a fresh `:dev` Docker image, `:sha-<short-sha>` and
     `:<dev version>`,
   - opens a PR in `CyberDNS/hassio-addons-repository` (branch
     `sync/nornwatt-dev-<dev version>-<short-sha>`) updating, in
     `nornwatt-dev/` only, `config.yaml` (the dev version), `Dockerfile`
     (pinned to the `:<dev version>` image), `README.md` and `CHANGELOG.md`.

   The same push makes the documentation's `release/vX.Y.Z` (first push only)
   and sends the schema there (see `sync-docs.yml` above).

**A fix during the trial** is made on `main` first, as every change, and then
the same change is copied onto the release branch (for example with
`git cherry-pick`). Its push gives a newer dev version. Nothing is merged back
from a release branch into `main`, and the version commit stays on the release
branch. A fix of the documentation goes the same way: into the documentation's
`main` first, then the same change onto its `release/vX.Y.Z`.

A fix stays on the **same** release branch and raises only the version: with
the fix comes a new version commit with the next patch. `release/v0.9.0` is on
trial as `0.9.0`; after a fix the branch is still `release/v0.9.0`, but its
version is `0.9.1`, and going live tags `v0.9.1` on it. So the tag can be
higher than the branch name. The release finds the branch by the tagged
commit, not by the tag's name: the documentation stays on its
`release/v0.9.0`, which is tagged `v0.9.1` and promoted as
`promote/edge-v0.9.1`; its schema says `0.9.1` once the schema pull request of
the new version commit is merged.

When the tests fail on a release branch, the run is red at its "Tests" job,
the later jobs are skipped, and nothing is published: no image, no add-on pull
request. "Re-run failed jobs" on that run reruns the tests; if they pass, the
image and the add-on pull request follow by themselves, with the same version
(it comes from the commit, not from the time of the run).

The dev version starts with the version on trial, then `-dev.` and a time
stamp in UTC, e.g. `0.9.0-dev.20261129153012` (`scripts/dev_version.sh`). The
version is the higher of the one in `pyproject.toml` of the commit built
(what the branch's version commit sets: `0.9.0` on `release/v0.9.0`, `0.9.1`
after a fix with its version commit) and the patch after the newest release
tag of the repository (`v0.8.0` → `0.8.1`); the stamp is the newest commit
time in the history of the commit built. Home Assistant offers an update only
when the new version is *higher* than the installed one:
- a fix copied onto the release branch is committed later than the branch's
  earlier commits, and the stamp never drops along a branch, so it comes out
  higher, already before its version commit raises the version
  (`0.9.0-dev.<later>`, then `0.9.1-dev.…`);
- a merge to `main` after the branch was cut changes nothing that is
  published (and no version of the release branch);
- the first trial after a release names its own, higher version
  (`0.10.0-dev.…` after `v0.9.0`);
- a branch for an older version while a newer one is released comes out as
  the patch after the newest release (`release/v0.8.1` after `v0.9.0`:
  `0.9.1-dev.…`), so it is still higher than everything before it. All tags
  count, also those on release branches that are not in `main`'s history.

"Run workflow" on `main` while a version is on trial builds `main`'s version,
which is still the last release's: the patch after the newest tag
(`0.8.1-dev.…` while `0.9.0` is on trial). That is lower than the trial, so
Home Assistant does not offer it where the trial is installed; it reaches
only an installation that has none of the trial's builds yet. This is
accepted: the dev channel is for the trial, and a build of `main` by hand is
the exception.

### Edge release
1. Tag the release branch's commit that passed the trial with the version of
   its newest version commit, and push the tag:
   ```bash
   git tag v0.2.0 release/v0.2.0
   git push origin v0.2.0
   ```
   After a fix during the trial that is the next patch on the same branch,
   e.g. `git tag v0.2.1 release/v0.2.0`. The tagged commit must be on exactly
   one release branch.
2. Automation runs the tests on the tagged commit and, when they pass,
   publishes `:edge` and `:v0.2.0` Docker images; it also creates a **draft**
   GitHub Release with auto-generated notes (from the previous version's tag).
   When the tests fail, no edge image is published ("Re-run failed jobs" as
   for dev); do not publish the release until the image exists.
3. Rewrite the release body in the GitHub Releases UI into user-friendly
   language, including the **"What you need to do"** section (see
   [Compatibility of configuration and data](#compatibility-of-configuration-and-data)),
   then **publish** it.
4. Publishing triggers a PR in `CyberDNS/hassio-addons-repository` (branch
   `sync/nornwatt-edge-<version>-<short-sha>`) updating `nornwatt-edge/` with
   the version and the curated notes, and tags the documentation's
   `release/v0.2.0` and opens its pull request to `edge`.

### Promoting to prod
Once a version has been running on edge long enough to be considered stable:
1. Go to `CyberDNS/hassio-addons-repository` → Actions → **Promote to prod**.
2. Run it with `addon: nornwatt` and the version to promote (e.g.
   `0.2.0`) — it must be the version currently on edge.
3. Automation retags `:latest` in GHCR to point at the exact same image
   (no rebuild) and opens a PR updating `nornwatt/` (prod) with the
   version and changelog entry copied from edge.

---

## Compatibility of configuration and data

Users update through the add-on and expect their installation to keep working. From the closed beta on, every
release follows these rules:

- **No breaking change without a migration.** A change to `config.yaml`, `secrets.yaml` or the database either
  migrates automatically at startup, or the old form is reported in the UI's "configuration needed" state with the
  exact fix. It never stops Nornwatt (see #133). Automatic config migrations go through the config store, so comments,
  `!secret` tags and the rest of the file stay as they are.
- **Removed or renamed settings** are accepted with a warning for at least one release before they become an error,
  where that is possible. The message names the replacement.
- **Database changes** are additive (new tables or columns, migrated at startup). The previous release must still be
  able to start on the migrated database, so rolling back the add-on works. If a change cannot meet this, the release
  notes say so and tell users to keep the backup Home Assistant takes before the update.
- **Home Assistant entities** keep their unique ids. A rename that changes entity ids needs a migration or is listed
  as a change users have to act on.
- **Release notes** of an edge release always contain a section **"What you need to do"**: either the steps for each
  change that needs action, or "Nothing".
- The REST API and MCP tools may still change during 0.x; changes are listed in the release notes.

Rolling back is described for users on the documentation's beta-tester page (restore the backup taken before the
update, or pin the previous image tag for a container).

---

## Release notes strategy

### dev channel
- What a version brings is written once, in plain sentences, as the body of
  the release branch's version commit (`chore(release): bump version to
  X.Y.Z`), with what has to be done after the update, if anything. The same
  sentences serve the review and later the release notes.
- The sync workflow prepends an entry to the HA add-on
  `nornwatt-dev/CHANGELOG.md` (`scripts/dev_changelog.py`): the version and
  date, then the version commit's text as written (without its subject and
  trailers such as `Co-authored-by`), and a last line linking the commit and
  naming the branch.
- A version commit without text (made by hand) gets the titles of the
  changes since the newest release tag instead, without `chore`, `test` and
  `ci` commits and without the fixes copied into that release.
- After a fix, the entry first says what was fixed since the version before
  ("Fixed since the version before"): the newer version commit's text, or the
  titles of the changes since the version commit before it, or, for a fix
  pushed ahead of its version commit, its title. Then comes what the version
  brings: the text of the branch's first version commit.
- Version commits of releases that are already tagged (such as the one
  `main` carries) do not count.

### edge channel (tags)
- `release.yml` creates a **draft** GitHub Release with notes generated from
  merged PRs since the previous version's tag — a starting point, not the
  final text. That tag is on another release branch, so the list also holds
  fixes that were copied into the previous release.
- A maintainer rewrites the body into user-friendly language and publishes
  the release. Auto-generated commit/PR-title dumps never reach end users.
- Publishing triggers the sync to `nornwatt-edge/CHANGELOG.md`,
  which copies the curated release body verbatim.

### prod channel (promoted versions)
- No new release notes are written — the prod changelog entry is copied
  from the edge entry that was already curated for that version.

### Canonical source
**GitHub Releases** are the canonical source of release notes. The HA add-on
repository `CHANGELOG.md` files are a condensed mirror intended for users who
read them inside Home Assistant, and must not become an independent source
of truth.

---

## Home Assistant add-on versioning

The HA add-on repository (`CyberDNS/hassio-addons-repository`) mirrors the
application channel structure:

| Add-on folder              | Tracks                          | `config.yaml` version   |
|-----------------------------|----------------------------------|--------------------------|
| `nornwatt-dev/`    | `:<dev version>` image           | `0.9.0-dev.20261129153012` |
| `nornwatt-edge/`   | `:<version>` image               | version from the tag     |
| `nornwatt/`        | `:latest` image (promoted)       | version last promoted    |

### How add-on versions are updated

- `sync-hassio-addons.yml` (in this repo) handles dev and edge automatically.
- `promote-to-prod.yml` (in `hassio-addons-repository`) handles prod, on
  manual trigger only.
- Each add-on's `Dockerfile` builds `FROM` the image of exactly its version,
  so a version bump in Home Assistant installs that build.
- Each add-on's `README.md` (the add-on page in Home Assistant) is written
  from `ha-addon/README.md` and this repository's `README.md` by
  `scripts/addon_readme.py`: on every sync for dev and edge, on promotion for
  prod. Edit `ha-addon/README.md`, not the copies in the add-on repository.

Manual edits are only needed if the automation is bypassed or a PR needs
human editing before merging.

---

## Version drift prevention

- The `pyproject.toml` version is the single source of truth.
- Git tags must match the `pyproject.toml` version (enforced by convention);
  they are set on the release branch, where the version commit is.
- Semver is used throughout: `MAJOR.MINOR.PATCH`. Prerelease suffixes are no
  longer part of the tagging convention — edge/prod is a promotion decision,
  not a tag format.
