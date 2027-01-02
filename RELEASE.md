# Release model

This document describes the release strategy for Nornwatt, including
how versions are managed, images are published, and release notes are produced.

---

## Version source of truth

The canonical application version lives in **`pyproject.toml`** under
`[project] version`. Version tags (`vX.Y.Z`) must match this value. The
version is set by the version commit on the release branch (see below); that
commit stays on the release branch and does not come back to `main`.

Current version: `0.14.0`

There is no separate prerelease tag format anymore — every tag is a normal
release. What used to be "prerelease vs. stable" is now "edge vs. promoted
to prod": every tag lands on edge automatically, and a maintainer decides
later whether/when to promote that exact version to prod.

---

## Release channels

| Channel   | How a version gets there                                  | Image tag(s)               | Intended audience            |
|-----------|-------------------------------------------------------------|-----------------------------|-------------------------------|
| **dev**   | every push to a release branch `release/vX.Y.Z` whose tests pass | `:dev`, `:sha-<short-sha>`, `:<X.Y.Z>-dev.<commit time>` | The maintainer's own trial of a reviewed version |
| **edge**  | tag `vX.Y.Z` on the release branch pushed (tests pass), GitHub Release published | `:edge`, `:<X.Y.Z>`        | Early adopters                |
| **prod**  | a maintainer manually promotes an already-published edge version | `:latest` (retagged, not rebuilt) | All users |

A push to `main` runs the tests and publishes nothing: `main` gets merges all
the time, and the dev add-on must only offer versions that were reviewed.

Images are published to **GHCR**:
```
ghcr.io/cyberdns/nornwatt:<tag>   # e.g. :0.9.0, :edge, :dev
```

---

## Workflow overview

```
main branch ──► tests (every push; nothing is published)
     │
     │ reviewed commit
     ▼
release/v0.9.0 ──► tests ──► :dev, :sha-<sha>, :<dev version> ──► PR opens in
 (reviewed commit +        (multi-arch manifest)                  nornwatt-dev
  version commit,          (every push; nothing is published
  later copied fixes)       when the tests fail)
     │                 └──► documentation: release/v0.9.0 created from its
     │                      main (first push only), schema PR to that branch
     │
tag v0.9.0 on the release branch ─► tests ──► :edge, :0.9.0 (image built and pushed)
                  └────► draft GitHub Release (auto-generated notes)
                              │
                 maintainer's go: notes rewritten,
                 release published (release tooling)
                              │
                              ▼
                    release: published event ─────────────► PR opens in
                              │                               nornwatt-edge
                              └──► documentation: release/v0.9.0 tagged
                                   v0.9.0, PR opens to its edge

    (some time later, once v0.9.0 has proven stable on edge)
                              │
                              ▼
      maintainer runs "Promote to prod" in hassio-addons-repository
                              │
                              ▼
                    :latest retagged to v0.9.0 (no rebuild)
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
  - when a release is **published** it tags the documentation's branch
    named like the code's release branch that holds the tagged commit with
    the released version, and opens the pull request from it to `edge`
    (branch `promote/edge-v<released version>`). What it checks first and
    what to do when it fails: runbook step 16 below.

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
| Refresh base images | `base-images.yml` | daily, and a `main` push or same-repository PR that changes the `Dockerfile` or `scripts/base_images.sh` |

All of them can also be run by hand ("Run workflow"); a run by hand does
what a push of its branch or tag does. "Publish Docker image" run by hand on
`main` also publishes: the tests, a dev image of `main`'s commit and the dev
add-on pull request, in order (on another branch it only runs the tests). For
a commit whose runs GitHub lost, run "Publish Docker image" on its release
branch.

### Base images

The image builds on the official node and python images. A build at home
(`docker build .`) takes them from Docker Hub (`docker.io/library`) without
signing in, the `Dockerfile`'s defaults. CI builds never do: anonymous pulls
from GitHub's shared runners hit the public registries' limits by chance. "Publish Docker image" builds
from copies in `ghcr.io/cyberdns/nornwatt-base` (one tag per image, e.g.
`python-3.14-slim`), which "Refresh base images" makes once a day: the
official manifest list from Docker Hub unchanged, with its digest and both
platforms checked before a copy replaces the last one
(`scripts/base_images.sh`). The refresh signs in to Docker Hub when the
secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` exist (optional; without
them it reads a handful of manifests a day anonymously) and tries a refused
request again for up to about 7 minutes.

- *A build says "Base image copy missing":* run "Refresh base images" by hand
  on `main`, then "Re-run failed jobs". A new package is private at first:
  pull requests from forks can only read it once it is public (package
  settings → Change visibility).
- *A new node or python version:* only the `Dockerfile` changes; its pull
  request runs the refresh, which copies the new tag, and the pull request's
  build waits for that run before it checks the copies.

### Required secrets

| Secret | Used by | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | all workflows in this repo | default; provided automatically |
| `HASSIO_ADDONS_PAT` | `sync-hassio-addons.yml` (passed on by `docker-publish.yml` for the dev sync) | push a branch and open a PR in `CyberDNS/hassio-addons-repository` |
| `DOCS_PAT` | `sync-docs.yml` | push branches and tags and open PRs in `CyberDNS/nornwatt.com` |
| `DOCKERHUB_USERNAME`, `DOCKERHUB_TOKEN` | `base-images.yml` (optional) | read the official base images from Docker Hub signed in (a read-only access token) |

`HASSIO_ADDONS_PAT` must be a fine-grained PAT (or classic PAT) with:
- **Contents: Read & Write** on `CyberDNS/hassio-addons-repository`
- **Pull requests: Read & Write** on `CyberDNS/hassio-addons-repository`

The prod-promotion PAT (`GHCR_PROMOTE_PAT`, needs `write:packages` to retag
this repo's GHCR image) lives in `CyberDNS/hassio-addons-repository`, not here.

---

## Making a release

A version goes: review, then dev (the trial in a real house), then edge, later
stable. The runbook below is the whole way from `main` to edge, one step at a
time; `0.9.0` stands for the version. Three kinds of step:
- *Release tooling:* the git steps (cut the branch, the version commit, copy a
  fix, tag, publish) are done by the maintainer's release tooling, never by
  hand: the cut when a version is ready for its trial, the tag and the publish
  when the maintainer gives the go after the trial. The commands below say
  what it does, so a step can be checked and, if the tooling fails, repeated.
- *Maintainer:* a decision or a merge (or its approval).
- *Automation:* a GitHub workflow that should start by itself: check each one
  before going on.
Runs are under Actions in `CyberDNS/nornwatt`; pull requests open in
`CyberDNS/hassio-addons-repository` (the add-on) and `CyberDNS/nornwatt.com`
(the documentation).

### Before you start
- The secrets `HASSIO_ADDONS_PAT` and `DOCS_PAT` are set in this repository
  and not expired (see "Required secrets"). Without them the add-on and
  documentation steps fail at their checkout.
- The tag push and the published release run the workflow files and scripts
  **of the tagged commit**, not those of `main`. A fix to a workflow or script
  must be on the release branch before the tag is pushed: it is merged into
  `main` and then copied by the release tooling (step 11). Cutting the branch from the current `main` takes along
  everything merged so far.
- No older `nornwatt-dev` sync pull request is open in the add-on repository.
  Close a leftover one: merged later, it would put an older build back.

### Runbook

**Dev: the release branch**

1. *Release tooling:* create `release/v0.9.0` from exactly the reviewed commit of
   `main`.
2. *Release tooling:* add one commit on it that sets the version in
   `pyproject.toml` (and `uv.lock`) and the "Current version" line above.
   Subject: `chore(release): bump version to 0.9.0` (`chore: bump version to
   0.9.0` is recognised too). Its body says in plain sentences what the
   version brings and what has to be done after the update; it becomes the
   dev changelog entry ("Release notes strategy"). No tag yet.
3. *Release tooling:* push the branch. Two runs start for its newest commit:
   "Publish Docker image" and "Sync documentation" (both event `push`, branch
   `release/v0.9.0`).
4. *Automation:* "Publish Docker image", job **Tests**, passes.
   *When it fails:* the run is red at "Tests" and the later jobs are skipped:
   no image, no add-on pull request. Fix it on `main` and copy the fix, or,
   for a flaky test, "Re-run failed jobs" on that run; the image and the
   add-on pull request then follow with the same version.
5. *Automation:* jobs **Build and push** (amd64, arm64) and **Merge multi-arch
   manifest** publish `ghcr.io/cyberdns/nornwatt` as `:dev`,
   `:sha-<short sha>` and `:0.9.0-dev.<stamp>` (the dev version, see below).
   *When it fails:* "Re-run failed jobs"; a registry or runner hiccup passes
   on the second try. The add-on pull request never opens before the image
   exists.
6. *Automation:* job **Sync add-on / Sync add-on repo** opens a pull request
   in `CyberDNS/hassio-addons-repository`, branch
   `sync/nornwatt-dev-0.9.0-dev.<stamp>-<short sha>`, title
   `chore(nornwatt-dev): sync dev build 0.9.0-dev.<stamp> (<short sha>)`. It
   changes `nornwatt-dev/` only: `config.yaml` (version), `Dockerfile`
   (`FROM …:0.9.0-dev.<stamp>`), `README.md` and `CHANGELOG.md` (the version
   commit's text). The run is green only now.
   *When it fails:* at its checkout, `HASSIO_ADDONS_PAT` is missing or
   expired: renew it, then "Re-run failed jobs".
7. *Maintainer:* merge (or approve) that add-on pull request (only the newest one, if
   several are open: close the older ones). Home Assistant then offers
   `0.9.0-dev.<stamp>` in the "Nornwatt (dev)" add-on.
8. *Automation:* "Sync documentation", job **Send the schema to the
   documentation**: on the first push it creates the branch `release/v0.9.0`
   in `CyberDNS/nornwatt.com` from the documentation's `main` at that moment,
   and it opens a pull request there to `release/v0.9.0` from branch
   `sync/release-schema-v0.9.0`, title `chore: schema of Nornwatt <short sha>
   for release/v0.9.0`, changing only `src/data/schema.json` (its `version`
   is `0.9.0`). Without a change of the schema it says so and opens nothing.
   *When it fails:* `DOCS_PAT` is missing or expired: renew it and "Re-run
   failed jobs". A lost run: "Run workflow" on `release/v0.9.0`.
9. *Maintainer:* merge (or approve) the documentation's schema pull request (its build must
   be green; it fails when a type or preset has no page: add it on that
   branch). Merge it **before publishing** (step 14): the edge promotion
   refuses while it is open or while the branch's schema names another
   version.
10. *Maintainer:* run the trial in a real house with the dev add-on.

**A fix during the trial (optional)**

11. The fix is made on `main` as a pull request. Once it is merged, the
    *release tooling* copies it onto the release branch (`git cherry-pick`)
    and, for a change of the app, add
    a version commit with the next patch (`chore(release): bump version to
    0.9.1`, its body says what was fixed). A change of workflows, scripts or
    tests only needs no version commit. Push: steps 3 to 9 run again and give
    a higher dev version (`0.9.0-dev.<later stamp>`, `0.9.1-dev.…` after the
    version commit). A documentation fix goes into the documentation's `main`
    first, then the same change onto its `release/v0.9.0`.

**Edge: tag and publish** (on the maintainer's go after the trial; these
steps have not yet run with a release branch: check them against the first
release that goes live this way, `v0.9.0`, and correct this list where it
differs)

12. *Release tooling:* tag the release branch's tip that passed the trial with the
    version of its newest version commit and push the tag:
    ```bash
    git tag v0.9.0 origin/release/v0.9.0   # v0.9.1 after a fix with a version commit
    git push origin v0.9.0
    ```
    The tagged commit must be on exactly one `release/v*` branch.
13. *Automation:* two runs for the tag (event `push`, ref `v0.9.0`):
    - "Publish Docker image": **Tests**, **Build and push** (amd64, arm64) and
      **Merge multi-arch manifest** publish `:edge` and `:0.9.0` (no `v`);
      **Sync add-on** is skipped (edge follows the published release).
    - "Create release", job **Create draft GitHub release**: a **draft**
      release `v0.9.0` with notes generated since the previous version's tag
      (`v0.8.0`).

    *When it fails:* tests or image: "Re-run failed jobs" as for dev. **Do not
    publish the release until both edge images exist**: the edge add-on would
    name an image that is not there. Draft missing: "Re-run" the "Create
    release" run; a wrong tag: delete the draft and the tag, tag again.
14. *Release tooling:* check that the documentation's schema pull request
    (step 9) is merged and both edge images exist, write the release body in
    plain language with the section **"What you need to do"** (see
    [Compatibility of configuration and data](#compatibility-of-configuration-and-data)),
    and **publish** the draft with the maintainer's token (a release
    published with a workflow's `GITHUB_TOKEN` starts no workflow, so
    neither step 15 nor 16 would run).
15. *Automation:* "Sync HA add-on repository" (event `release`), job **Sync
    add-on repo**, opens a pull request in `CyberDNS/hassio-addons-repository`,
    branch `sync/nornwatt-edge-0.9.0-<short sha>`, title
    `chore(nornwatt-edge): bump to v0.9.0`: `nornwatt-edge/` gets version
    `0.9.0`, `FROM …:0.9.0`, the README and the release body as its changelog
    entry. *When it fails:* as step 6; re-run that job.
16. *Automation:* "Sync documentation" (event `release`), job **Promote the
    documentation to edge**, finds the code's release branch of the tag
    (`scripts/release_branch_of.sh`: `release/v0.9.0`), tags the
    documentation's `release/v0.9.0` as `v0.9.0` and opens a pull request in
    `CyberDNS/nornwatt.com` from `promote/edge-v0.9.0` to `edge`, title
    `docs: promote to edge (v0.9.0)`.
    *When it fails:* the error names the cause. Schema pull request still
    open, or the branch describes another version: merge it (step 9), then
    "Re-run failed jobs". No documentation branch: "Run workflow" for "Sync
    documentation" on `release/v0.9.0`, merge its schema pull request, re-run.
    No or more than one release branch holds the commit: the tag is on the
    wrong commit; delete the release and the tag and tag again.
17. *Maintainer:* merge (or approve) both pull requests: the add-on one (Home Assistant
    offers `0.9.0` in "Nornwatt (edge)") and the documentation one **with a
    merge commit**, not a squash (edge.nornwatt.com shows the version).

### The dev version
The dev version is the version on trial, then `-dev.` and a time stamp in UTC,
e.g. `0.9.0-dev.20261129153012` (`scripts/dev_version.sh`). The version is the
higher of the one in `pyproject.toml` of the commit built and the patch after
the newest release tag of the repository (`v0.8.0` → `0.8.1`); the stamp is the
newest commit time in the history of the commit built. It comes from the
commit, so a re-run gives the same version. Home Assistant offers an update
only when the new version is *higher* than the installed one:
- a fix copied onto the release branch is committed later than the branch's
  earlier commits, and the stamp never drops along a branch, so it comes out
  higher, already before its version commit raises the version;
- a merge to `main` after the branch was cut changes nothing that is
  published;
- the first trial after a release names its own, higher version
  (`0.10.0-dev.…` after `v0.9.0`);
- a branch for an older version while a newer one is released comes out as
  the patch after the newest release (`release/v0.8.1` after `v0.9.0`:
  `0.9.1-dev.…`). All tags count, also those on release branches that are not
  in `main`'s history.

A branch whose `scripts/dev_version.sh` is older than #319 names only the patch
after the newest tag (`0.8.1-dev.…` for `release/v0.9.0` as first cut) and gets
a changelog entry without text; copying #319 onto it fixes both.

"Run workflow" on `main` while a version is on trial builds `main`'s version,
the patch after the newest tag (`0.8.1-dev.…` while `0.9.0` is on trial). That
is lower than the trial, so Home Assistant does not offer it where the trial is
installed. This is accepted: a build of `main` by hand is the exception.

### Rules of a release branch
- A fix is made on `main` first and copied onto the release branch by the
  release tooling (step 11).
  Nothing is merged back from a release branch into `main`, and the version
  commit stays on the release branch.
- A fix stays on the **same** release branch and raises only the version:
  `release/v0.9.0` is on trial as `0.9.0`; after a fix of the app its version
  is `0.9.1`, and going live tags `v0.9.1` on it. The release finds the branch
  by the tagged commit, not by the tag's name: the documentation stays on its
  `release/v0.9.0`, which is tagged `v0.9.1` and promoted as
  `promote/edge-v0.9.1`; its schema says `0.9.1` once the schema pull request
  of the new version commit is merged.

### Promoting to prod
Once a version has been running on edge long enough to be considered stable:
1. Go to `CyberDNS/hassio-addons-repository` → Actions → **Promote to prod**.
2. Run it with `addon: nornwatt` and the version to promote (e.g.
   `0.9.0`) — it must be the version currently on edge.
3. Automation retags `:latest` in GHCR to point at the exact same image
   (no rebuild) and opens a PR updating `nornwatt/` (prod) with the
   version and changelog entry copied from edge. "Promote to prod" also
   opens the documentation's `edge` → `stable` pull request from the tag
   `v0.9.0` (runbook step 16). This step is described here but has not been
   run with a release branch yet.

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
- The body is rewritten into user-friendly language before the release is
  published (runbook step 14). Auto-generated commit/PR-title dumps never reach end users.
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
