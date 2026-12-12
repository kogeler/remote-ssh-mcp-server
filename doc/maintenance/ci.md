# Continuous Integration Contract

The workflows under `.github/workflows/` are active at the repository root.
They never check out another source repository: `ssh-wrapper` is resolved
only from the hash-locked published dependency graph in `uv.lock`.

CI grants read-only contents permission by default, pins every external action
to a full commit SHA, and persists no checkout credentials. The quality job
runs `make check` with Python 3.14; that aggregate also executes the complete
suite in the disposable Python 3.13 compatibility image from the same lock and
runs the blocking local five-environment license gate. CodeQL receives
`security-events: write` only in its own job. The automatic live job runs with
Python 3.14 only after quality succeeds, uses a newly generated identity, and
also exercises the isolated production launcher. Separate Ubuntu 26.04 jobs
build and smoke standalone Linux executables natively on amd64 and arm64.
Hardware-token tests remain operator controlled.

A separate vulnerability audit job exports and audits every locked group.
For a pull request it compares with the pull-request base and for a direct
`main` push with the previous `main` commit: only advisories the change
introduces fail, and advisories already in the base graph are reported as
warnings. A release run and a manual run audit the complete graph strictly, so
a release never publishes a known unreviewed vulnerability. Pull requests also
receive GitHub Dependency Review with the same reviewed license and severity
configuration; a pull request from a fork, which has no dependency-graph
access, relies on the audit job.

A separate read-only version job compares `.version` with the exact base
revision and published release state. An unchanged version is accepted for
ordinary maintenance only when it is already published; an unpublished version
must remain newer than published history so a failed publication can be
retried without allowing a downgrade.

One `CI result` job depends on every other CI job and always reports. It fails
when any job failed or was cancelled, and on a pull request also when any job
was skipped; only Dependency Review is skipped by design outside pull
requests. The default-branch ruleset requires only this check, without
requiring the branch to be up to date, so renamed jobs, matrix changes, or a
path-filtered workflow can never leave a pull request waiting for a check that
does not report.

The documentation workflow renders and audits the complete site on relevant
pull requests and `main` pushes. Pull requests receive no Pages credentials or
artifact deployment. Only the direct-`main` deploy job receives `pages: write`
and `id-token: write`, and it publishes the exact site produced by the audited
build job. The quality job audits the same site on every pull request, so the
documentation workflow is not a required check.

Release runs only on trusted direct pushes to `main`. Its write permission is
scoped to the single job that publishes the exact release. The release caller
preserves the exact executables produced by the CI jobs; the publication job
downloads rather than rebuilds them. On every direct `main` push, the release
workflow performs a read-only external-state inspection. A complete release
for the current version is verified against its immutable tagged source and
skips both reusable release CI and publication, even when `main` and
`Unreleased` have advanced. A new or recoverable draft release alone runs
those jobs.

A separate PR metadata workflow runs on `pull_request` only when a pull
request changes `CHANGELOG.md`, and only for branches of this repository. A
fork never receives its `pull-requests: write` token, and a fork's body stays
unchanged. The workflow checks out the exact head, renders its bounded
changelog, and updates only one marker-delimited section of the pull-request
body. Manual text outside that section is preserved. A populated `Unreleased`
section is copied without requiring a version change. The workflow re-reads
the body immediately before writing and refuses to overwrite a concurrent
edit. It is the only job granted `pull-requests: write`. No workflow uses
`pull_request_target`, which GitHub's default policy blocks in public
repositories.
