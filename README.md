# github-workflows

Shared GitHub workflows and actions for the L337-org organisation.  Each repository calls them
at their major-version tag, such as `@v2`, so a change released here reaches every repository
without a pull request in each.  See [Versions and releases](#versions-and-releases).

| Path | What it is | Call it as |
|---|---|---|
| `actions/repo-hygiene` | Composite action: the conventions every repository shares - no internal references, every CI job bounded, every failed run reported, every Slack post given a channel, every re-run for want of a runner held back from Slack, the instruction layer intact, the detail layer routed. | a step, after `actions/checkout` |
| `actions/action-pins` | Composite action: every `uses:` names a 40-hex commit SHA, or a version tag of this repository. | a step, after `actions/checkout` |
| `actions/release-preflight` | Composite action: fails a release that is not this organisation's, whose tag is not the declared version, or that should be marked pre-release and is not; outputs the version as Debian and Python write it. | a step, first in a workflow triggered by `release` |
| `actions/release-attach` | Composite action: attaches built files to the release, replacing any an earlier failed run left, then checks the release serves each as built, and can then start a workflow in each of several repositories that pull releases. | a step, with `files:` |
| `actions/rpm-sign` | Composite action: signs built RPM packages with the organisation's RPM key, then checks each one verifies against that key. | a step, with `files:` and `key:`, after the build and before `release-attach` |
| `.github/workflows/release-cancelled.yaml` | Reusable workflow: fails the run when a release workflow's job was cancelled, as its timeout does, so the release reports. | a job with `uses:`, after the release's last job |
| `actions/apt-install` | Composite action: installs packages from the runner image's apt sources, with the downloaded files cached and checked against the signed index, and each apt call bounded and retried. | a step, with `packages:` |
| `.github/workflows/claude-review.yaml` | Reusable workflow: a code review by Claude, full on the first round and a delta of the new commits after that. | a job with `uses:` |
| `.github/workflows/slack-on-failure.yaml` | Reusable workflow: posts a failed run to Slack, naming the workflow and its failed jobs and linking the run. | a job with `uses:`, in a workflow triggered by `workflow_run` |
| `.github/workflows/rerun-without-runner.yaml` | Reusable workflow: re-runs a run whose only unfinished jobs were cancelled because no hosted runner took them, and says whether it did, so the failure is not posted. | a job with `uses:`, in a workflow triggered by `workflow_run`, beside the Slack reporter |
| `.github/workflows/slack-on-pull-request.yaml` | Reusable workflow: posts a pull request that needs action to Slack - opened, reopened, or marked ready for review - and nothing else about it. | a job with `uses:`, in a workflow triggered by `pull_request` |

## Using them

```yaml
jobs:
  repo-hygiene:
    runs-on: [ubuntu-latest]
    name: Repository hygiene
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@<sha> # vX.Y.Z
      - uses: L337-org/github-workflows/actions/repo-hygiene@v2

  action-pins:
    runs-on: [ubuntu-latest]
    name: Action pin check
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@<sha> # vX.Y.Z
      - uses: L337-org/github-workflows/actions/action-pins@v2
```

A job that calls a reusable workflow cannot declare `timeout-minutes`; the called workflow's
jobs carry the bound.  The hygiene check cannot see those jobs from the calling repository, so it
reports such a call as not checked rather than failing or passing it.

## Installing from apt

```yaml
      - name: Install the musl C toolchain and lintian
        uses: L337-org/github-workflows/actions/apt-install@v2
        with:
          packages: musl-tools lintian
```

- **Retried, and bounded.**  An Ubuntu mirror can refuse a download for a moment, hang, or list
  a package version its pool does not hold yet.  Each apt call has a timeout and apt's own
  download retries, a failed install reads the package lists again before trying again, and the
  whole is tried five times, 15 seconds apart, before the step fails naming what it was doing and
  how the last attempt ended.  `retry.sh` beside the action says which failure each part answers.
  The job's `timeout-minutes` is still the bound over all of it.
- **Cached, never changed.**  The downloaded `.deb` files are cached under a key naming each
  package, version and architecture apt is about to install, so the cache changes how fast a
  package arrives, never which version.  Each restored file is checked against the SHA-256 the
  signed index lists before it is installed, since apt checks only a cached file's size.
- **On the runner only.**  It runs `sudo apt-get` on the runner image.  An install inside a
  container the job starts, such as `docker run debian:12`, cannot call an action and is not
  covered.

## Releasing

A release workflow, triggered by `release: published`, checks the release first, builds, then
attaches what it built, and fails if a job was cancelled:

```yaml
jobs:
  build-and-release:
    runs-on: [ubuntu-latest]
    timeout-minutes: 20
    permissions:
      contents: write
    steps:
      - uses: actions/checkout@<sha> # vX.Y.Z
      - name: Read the declared version
        id: version
        run: echo "version=$(scripts/version)" >>"$GITHUB_OUTPUT"
      - uses: L337-org/github-workflows/actions/release-preflight@v2
        id: preflight
        with:
          version: ${{ steps.version.outputs.version }}
      - name: Build
        env:
          DEB_VERSION: ${{ steps.preflight.outputs.debian-version }}
        run: scripts/build-deb --version "$DEB_VERSION"
      - uses: L337-org/github-workflows/actions/release-attach@v2
        with:
          files: dist/*.deb

  report-cancelled:
    needs: [build-and-release]
    if: always() && needs.build-and-release.result == 'cancelled'
    uses: L337-org/github-workflows/.github/workflows/release-cancelled.yaml@v2
    with:
      job: build-and-release
```

- **The tag is the declared version, as text.**  Versions are compared as each repository writes
  them, three parts or two, never parsed, after the `tag-prefix` the repository tags with: `v`
  by default, as new repositories tag `v1.2.3`.  One that tags the bare version, as in `6.2`,
  passes `tag-prefix: ''`.  Each repository only has to be consistent with its own history.
  GitHub documents a default only for an input not given, so that one given as empty overrides
  it is held by this repository's `input-defaults` premerge job.
- **A pre-release tag adds a stage.**  For a pre-release of a 1.x or later version, the tag adds
  `-alpha<N>`, `-beta<N>` or `-rc<N>` to the declared version, N a whole number from 1, as in
  `v8.0.0-rc1`.  The version file keeps the final version, so the final release can be published
  from the commit the pre-release tested.  Preflight fails a tag with a stage unless its release
  is marked pre-release, and a tag whose suffix is anything else.
- **A major version of 0 is always a pre-release.**  Preflight fails such a release unless it is
  marked pre-release.  A 0.x version shows its stage in its number, so its tags need no suffix.
- **The flag is read when the step runs**, from the release rather than the event, so ticking
  pre-release and re-running is enough.
- **The version as each packaging writes it.**  Preflight outputs `stage` and `stage-number`,
  empty for a tag with no stage, and the version for a Debian package and for a Python one, so
  no repository maps the stage its own way:

  | Tag | `debian-version` | `pep440-version` |
  |---|---|---|
  | `v8.0.0-alpha1` | `8.0.0~alpha1` | `8.0.0a1` |
  | `v8.0.0-beta2` | `8.0.0~beta2` | `8.0.0b2` |
  | `v8.0.0-rc1` | `8.0.0~rc1` | `8.0.0rc1` |
  | `v8.0.0` | `8.0.0` | `8.0.0` |

  Each sorts alpha before beta before rc before the final release.  A Debian version needs the
  `~`: `8.0.0rc1` sorts after `8.0.0`, so an install of it would never upgrade to the final
  release.  The example above builds with `debian-version`; a build that read the version file
  instead would give a pre-release the final release's version.
- **A file already on the release is replaced.**  Preflight lets through only releases that
  should be built, so a file of the same name means an earlier run of this release failed after
  attaching it, and this run is recovering: one identical to the build is left as it is, and
  anything else, an unfinished upload included, is deleted and uploaded again, with a warning.
- **What the release serves is checked.**  Each file is read back from the release and compared
  with the build, rather than trusting the upload's exit status.
- **GitHub may rename a file.**  It serves a `~` as a full stop, so `x_8.0.0~rc1_all.deb` is
  attached as `x_8.0.0.rc1_all.deb`.  A package's version is in the package, not its file name, so
  apt is unaffected.  The check reads the name GitHub reports for each upload, so it holds for any
  renaming.  Each file is labelled with its built name, which the release page shows in place of
  the served one, and a re-run finds an earlier run's file by that label.  The renamings seen so
  far are also predicted, so that two files expected to be served under one name are refused
  before either is attached; one GitHub makes that is not among them is warned about.
- **`files:` takes whitespace-separated paths**, and a shell glob in it is expanded by the
  step's shell, so `dist/*.deb` works.  Every file must exist before any is attached.
- **A cancelled job fails the run.**  A job killed by its `timeout-minutes` ends as cancelled,
  which raises no failure notification, so `release-cancelled` turns it into a failure.  Use it
  only where nothing supersedes a run, as in a release workflow with no `concurrency` group.

### Starting a pulling repository's workflow

A package repository that pulls releases, such as `L337-org/apt` or `L337-org/dnf`,
publishes one at its next scheduled run, and GitHub runs schedules late or not at all under load.
`release-attach` can start each puller's workflow itself once the files are attached and checked:

```yaml
      - uses: L337-org/github-workflows/actions/release-attach@v2
        with:
          files: dist/*.deb
          dispatch-repository: L337-org/apt L337-org/homebrew-tap
          dispatch-workflow: aggregate.yaml publish.yaml
          dispatch-app-id: ${{ secrets.PUBLISH_ARTEFACT_APP_ID }}
          dispatch-private-key: ${{ secrets.PUBLISH_ARTEFACT_PRIVATE_KEY }}
```

- **One workflow for each repository**, in the same order, each list separated by any whitespace.
  The repositories must share an owner, since one token is minted for them all, and each may be
  named once; both are compared ignoring case, as GitHub does.  A mismatch fails before
  anything is attached.

- **The credential must not be able to publish.**  Each run mints a token from the App's key
  for the targets alone and `actions: write` alone, uses it, and revokes it.  That token cannot
  push, but it can start, cancel or disable the target's workflows, delete their runs, re-run a
  past run, and dispatch a workflow at any branch or tag with any inputs it declares.  The key
  itself can do that to every repository the App is installed on, so one leaked from any project
  reaches them all.  Three requirements keep it to stopping publishing rather than changing it:
  - The App is granted only *Actions: read and write*, and installed only on repositories that meet
    the two requirements below.
  - The secrets the target publishes with, such as signing keys, belong to an environment that
    only its default branch may use, never to the repository or the organisation, and the
    publishing job declares that environment.  GitHub enforces the environment's branch policy
    whatever another branch's copy of the workflow says, so a dispatch at an older or unreviewed
    branch gets no secrets.  That run still gets the `GITHUB_TOKEN` its branch's workflow
    declares, so the branches it could push to, the default branch and any it publishes from,
    must be protected, for example by requiring pull requests or signed commits.
  - The target's dispatchable workflows take no inputs that change what they publish.

  Even then, a re-run replays the run's original commit, and GitHub allows one for as long as
  its [re-run window](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)
  lasts (30 days at the time of writing), so a leaked key can repeat a publish by any
  default-branch commit of that window, in any of those repositories.  Rotating the key ends it.
- **All four inputs or none.**  A repository that passes none keeps the plain attach.  One that
  passes only some, as when a secret is not shared with it and reads as empty, fails before
  anything is attached, naming what is missing.
- **On the target's default branch**, read from GitHub rather than assumed.  The workflow needs
  a `workflow_dispatch` trigger.  The step asks GitHub to name the run it started, and logs its
  link.
- **A failed start fails the run, after the files are attached.**  Every target is still tried,
  so one refusal does not hold the others back.  The error carries GitHub's answer.  The remedy
  is starting the failed workflow by hand.  Re-running the job tries again too, but it starts
  every target again, not only the one that failed, and a job that also builds builds again, so
  a build that is not byte-for-byte reproducible replaces the attached files.
- **Adding a repository** takes the App's ID and key as secrets it can read, and the inputs
  above in its release workflow.
- **Rotating the key**: generate a new private key in the App's settings, replace the
  `..._PRIVATE_KEY` secret's value, then delete the old key there.

## Signing an RPM

An RPM carries its signature inside the file, so a release signs its packages after building
them and before attaching them:

```yaml
  build-and-release:
    environment: rpm-signing
    steps:
      # ... build dist/*.rpm ...
      - uses: L337-org/github-workflows/actions/rpm-sign@v2
        with:
          files: dist/*.rpm
          key: ${{ secrets.RPM_GPG_PRIVATE_KEY }}
      - uses: L337-org/github-workflows/actions/release-attach@v2
        with:
          files: dist/*.rpm
```

One key signs every project's packages, so a user trusts it once.  Its public half, its
fingerprint, and how it is backed up, replaced and revoked are in
[L337-org/dnf](https://github.com/L337-org/dnf#the-signing-key).

- **The result is checked with rpm**, against this key alone.  rpm calls an unsigned package good,
  since its digests match, so the check looks for a verified signature by name.
- **Two keys are refused**: one that is not the organisation's, and one that holds the main key's
  secret half, which stays offline.
- **It needs `gpg` and `rpm`** on the runner, and fails naming the one that is missing.
- **A leak from one project affects them all.**  Whoever holds the signing subkey can sign a package
  as any project, so every project that holds it limits it as below.

**To give a project the key**, its owner does this once, before its first signed release:

1. Create the environment `rpm-signing`, and allow it only the tags `v*`, or the pattern its
   releases use if it tags the bare version, here and below.  A release run's ref is its tag.  An environment a workflow names that does not exist is created on first use with no
   limit at all, so this comes first.
2. Add a tag ruleset for `v*` that restricts creations, updates and deletions, with only admins
   able to bypass it.  Without it, anyone who can push could tag unreviewed code as a release and
   be given the key.  It also means only an admin can publish a release with a new tag.
3. Add the signing subkey to the environment as the secret `RPM_GPG_PRIVATE_KEY`, never to the
   repository or the organisation, where any branch could read it.  It comes from the main key's
   backup, and [these steps](https://github.com/L337-org/dnf/blob/main/architecture/signing-key.md#giving-a-project-the-subkey)
   export it.
4. Verify, for a project named `NAME`:
   - `gh api repos/L337-org/NAME/environments/rpm-signing/deployment-branch-policies` lists only
     `v*`, with the type `tag`;
   - `gh api repos/L337-org/NAME/environments/rpm-signing/secrets` lists the secret, and
     `gh api repos/L337-org/NAME/actions/secrets` and
     `gh api repos/L337-org/NAME/actions/organization-secrets` do not;
   - `gh api repos/L337-org/NAME/rulesets` lists the tag ruleset, and
     `gh api repos/L337-org/NAME/rulesets/ID`, with its ID, shows it `active`, on `refs/tags/v*`,
     with the rules `creation`, `update` and `deletion`, and no bypass but the organisation's and
     the repository's admins.

## The Claude review

The caller decides when a review runs and who may ask for one; this workflow decides how it
runs.  It needs a `CLAUDE_CODE_OAUTH_TOKEN` secret, a subscription token from
`claude setup-token`, and every review draws on the allowance of whoever generated it.  Its
inputs are at the top of `.github/workflows/claude-review.yaml`.

- **Depth.**  A pull request with no earlier review from this workflow gets a full review of
  everything it changes, by default with `opus` at high effort.  One that has been reviewed gets a
  delta review of the commits since, by default with `sonnet` at medium effort.  A delta review
  reads the surrounding code and the whole pull request's diff.  Neither has a turn cap; the
  job's 60-minute timeout is the only bound.
- **Earlier rounds.**  A delta review is given the previous review and every comment posted
  since, and reports under four headings: resolved, still open, declined, and new.  A finding
  someone rejects in a reply is listed as declined and not raised again without new evidence,
  and each review carries its open and declined findings forward, so no round needs the ones
  before it.  A full review after earlier rounds gets the previous review and every reply since
  the first, so a rewrite does not resurrect a declined finding.  The comments are capped at
  60,000 characters, oldest dropped first, and the prompt says when that happened.
- **The base branch's rules.**  The review action restores the instruction files it reads at
  startup from the base branch, and keeps the pull request's versions under `.claude-pr/`, so a
  pull request cannot rewrite the rules its own review follows.  The prompt tells the reviewer,
  so it does not take the restored files for uncommitted changes.  Which files, and where the
  copies go, is the action's `SENSITIVE_PATHS` in `src/github/operations/restore-config.ts`:
  check it, and the prompt, when bumping the action's pin.
- **A bound on automatic rounds.**  The caller says, with `push-triggered`, whether a push
  started the run.  After `max-auto-reviews` push-triggered reviews (default 10) since the last
  full review, a push posts one notice that automatic reviews are paused and then stays quiet.
  A request by comment always runs, and a full review restarts the count.
- **Where the last review stopped.**  Each review comment ends with a marker naming the commit it
  reviewed, the depth, and whether a push started it.  Only this workflow's own comments are
  read for it, and a marker counts only at the end of one, so one quoted in a review's text does
  not.  A force-push that drops that commit from the branch falls back to a full review.
  A request by comment for a commit already reviewed is answered without running one; a push of
  one only says so in the log, because nobody asked.
- **Recorded state.**  Every review checks what the change adds to documentation and comments
  for claims about how things are now - counts, measured figures, what was tested, "currently"
  or "until X lands", settings held elsewhere - and raises each, even when true on the day,
  saying where the fact already lives.  Such claims go stale as soon as something changes and are
  then worse than nothing; a record of what was done belongs in the commit message or pull
  request.
- **What Claude can do.**  Read the checkout and run `git diff`, `git log` and `git show`.  It
  returns a verdict, approve or changes requested, whether the review covered every file in the
  range, and a review body as structured output, and a later step posts them, so the session
  never holds a token that can write to GitHub.  It is not offered `Agent` or `Workflow`, the
  tools that start other agents, so it reads the whole change itself rather than planning to
  split a large one into passes and returning a review of only the part it read.
- **An incomplete review fails.**  A review that did not cover every file is posted, headed
  `Claude review: incomplete` with the verdict on what it read, and fails the run, so the check
  is never green over a part nobody reviewed.  It carries no reviewed marker, so the next request
  reviews the same range again, but a marker of its own counts it towards the bound on automatic
  rounds when a push started it.
- **One at a time.**  Runs for the same pull request queue on the job, so only real requests
  reach the queue.  A running review is never cancelled.  Of two waiting, the newer one runs,
  and the range it covers starts at the last commit a posted review recorded, so commits the
  older one would have reviewed are not skipped.  A burst of pushes during a review produces one
  delta review of all of them.
- **A request by comment reviews the head it was made against.**  The run starts after the
  comment, so the gate reads when the branch was last pushed from GitHub's activity record,
  which the pusher cannot set, and refuses the request, with a reply saying to ask again, if
  that push is at or after the comment or is not of the current head.  The review then checks
  out the head the gate passed rather than looking it up again.  So nothing pushed after the
  request is reviewed under the token.
- **Bot pull requests are reviewed only on request, and fork pull requests not at all.**  GitHub
  gives no Actions secrets to a run started by Dependabot or by a fork pull request, so a gate job
  skips those runs with a notice instead of failing.  A pull request a bot opened is not reviewed
  automatically whoever starts the run, so pushing a fix to a Dependabot branch does not spend a
  review on it.  Commenting `/claude-review` or `/claude-review full` on one does ask for a
  review, under the same head check as any other request.  A fork pull request is refused even
  when a maintainer asks by comment, because that run carries the token over text written by
  someone with no access; the request gets a reply saying so.  A notice saying no token arrived, on
  a pull request that is neither, means the secret is missing or not passed.
- **A review that returns no verdict says why.**  The comment headed `Claude review did not
  complete` and the run log both carry the session's result record - its status and error text,
  such as a usage limit - without the usage and cost figures.  The comment carries no marker, so
  the next request reviews the same range again.
- **The caller needs** `contents: read` and `pull-requests: write`, and must pass the secret
  explicitly.

## Reporting failed runs to Slack

A failed run is otherwise one red entry in a list nobody opens, so a failure started by a
schedule, a push, a release or a pull request is posted to Slack instead.  Each repository has
one watcher workflow, `report-failures.yaml`, naming the workflows to report; adding such a
workflow means adding its `name:` there.

```yaml
name: 'Report failures'
on:
  workflow_run:
    workflows:
      - 'Check inbound changes'
      - 'Code review'
      - 'Release'
      - 'Nightly fuzzing'
    types: [completed]
permissions:
  actions: read
  contents: read
jobs:
  slack:
    name: Report to Slack
    uses: L337-org/github-workflows/.github/workflows/slack-on-failure.yaml@v2
    with:
      channel: '#l337-org'
      events: '["schedule", "push", "release", "pull_request"]'
    secrets:
      SLACK_BOT_TOKEN: ${{ secrets.SLACK_BOT_TOKEN }}
```

- **What is reported.**  A completed run of a listed workflow started by one of the `events`,
  with any conclusion but success, skipped or neutral, so a cancelled or timed-out run is
  posted as well as a failed one.  A push is reported on the default branch and on a tag; a
  push to another branch has its pusher watching.  A manual run is watched by whoever started
  it, so it does not belong in `events`.  A pull request from a fork is not posted: its run
  uses the fork's own workflow file, so its author writes the job names and branch a post
  would carry, and could put text of their choosing in the channel.  Its failure still shows
  on the pull request.  The post names the repository, the workflow, its trigger, its
  conclusion and the jobs that did not succeed, and links the run.
- **A cancelled run that a newer one replaced is not posted**, as when `cancel-in-progress`
  cancels the first of two merges landing together: the newer run is reported if it fails.
  **Accepted limitation:** a run cancelled by its timeout while a newer run of the same workflow
  was already queued looks the same, so it is not posted either.
- **The hygiene check holds the list.**  It fails on a workflow triggered by `schedule`, `push`,
  `release` or `pull_request` that no watcher reports for that trigger, on one with no `name:`,
  and on a listed name no workflow has, since GitHub matches on the name and a rename leaves the
  list reporting nothing.
- **Where it goes.**  To the caller's `channel`, through the bot token in `SLACK_BOT_TOKEN`
  (see [The Slack token](#the-slack-token)).
- **A post that fails, fails the watcher's run**, with Slack's answer in the error: a missing secret
  or channel, a refusal such as `not_in_channel`, or Slack unreachable after retries.  A transient
  refusal is retried, which can post the same failure twice.  **Accepted limitation:** the watcher's
  run is itself a run nobody is watching, and nothing reports it, so a token that stops working is
  noticed only by the absence of posts.  Filing an issue instead would scatter them across
  repositories if filed in the failing one, and if filed here would need either a credential that
  can write across repositories or a scheduled sweep of every repository's watcher runs.
- **The watcher only fires from the default branch**, where GitHub reads `workflow_run`
  triggers.  So a change to it is tested only once merged.
- **The caller must grant** `actions: read` and `contents: read`, as the example does, or
  GitHub refuses to start the reporter's job and nothing is posted.

### Re-running jobs that got no runner

When a hosted runner pool runs short, GitHub cancels a job still queued with an annotation
saying it "was not acquired by Runner of type hosted even after multiple attempts".
Nothing ran, so nothing failed, and the same job usually gets a runner when started again.  The
watcher can start it again itself, and post only if that does not work:

```yaml
jobs:
  rerun:
    name: Re-run jobs that got no runner
    uses: L337-org/github-workflows/.github/workflows/rerun-without-runner.yaml@v2
    permissions:
      actions: write
      checks: read
    with:
      attempts: 2
  slack:
    name: Report to Slack
    needs: rerun
    if: ${{ !cancelled() && needs.rerun.outputs.started != 'true' }}
    uses: L337-org/github-workflows/.github/workflows/slack-on-failure.yaml@v2
    # with: and secrets: as above
```

- **What is re-run.**  A failed or cancelled run in which every job that did not succeed was
  cancelled before any runner took it, with that annotation, whatever the trigger.  Both are
  the test: a job cancelled by hand while queued has no runner either, and a job that ran could
  write the phrase into an annotation of its own.  GitHub's
  *re-run failed jobs* starts those jobs, and the jobs that depend on them, again.
- **What is not.**  A run with any other failure, even beside a job that got no runner, because
  re-running it would repeat a real failure behind another attempt.  That run is posted as now.
  Nor a push or pull-request run that a newer run of the same workflow, branch and trigger has
  replaced: re-running it would check an older commit again, and where the workflow's concurrency
  group cancels a run in progress it would cancel the newer one.  Other triggers are re-run
  whatever followed them, since a later dispatch may carry other inputs and a later scheduled run
  does not make an earlier one redundant.  The reporter then treats it as any replaced run, and
  does not post it if it was cancelled.
- **Accepted limitation:** a newer run that starts in the moment between that check and the
  re-run is not seen, so the race is narrowed rather than closed.
- **How often.**  At most `attempts` re-runs of a run after its first attempt, so 2 gives three
  tries, each waiting as long as GitHub queues a job before cancelling it.  The run is posted
  once they are spent.  0 turns re-running off.
- **The post waits for it.**  The Slack job needs the re-run job and skips a run being tried
  again.  `!cancelled()` keeps it posting when the re-run job fails or is skipped.
- **When it cannot tell**, because the jobs, their annotations or the newer runs cannot be read,
  it re-runs nothing, says why in its log, and the run is posted.  A re-run GitHub refuses fails
  the job, with GitHub's answer, and the run is posted.
- **The re-run job needs** `actions: write` and `checks: read` on that job alone, or GitHub
  refuses to start it and nothing is posted either.  It is a separate workflow from the reporter
  for that reason: a caller that does not re-run keeps granting only `actions: read`.
- **The hygiene check holds the wiring**: a watcher calling this without `attempts`, without the
  two permissions on that job, or with a Slack job that does not need it and skip what it
  re-runs, fails.

## Announcing pull requests to Slack

A pull request nobody has been told about waits until someone happens to open its repository,
which is how a stack of Dependabot pull requests goes unnoticed.  The GitHub app for Slack posts
every later event on a pull request too, so each repository has an announcer instead, posting
only when a pull request needs action:

```yaml
name: 'Announce pull requests'
on:
  pull_request:
    types: [opened, reopened, ready_for_review]
permissions: {}
jobs:
  slack:
    name: Announce to Slack
    uses: L337-org/github-workflows/.github/workflows/slack-on-pull-request.yaml@v2
    with:
      channel: '#l337-org'
    secrets:
      SLACK_BOT_TOKEN: ${{ secrets.SLACK_BOT_TOKEN }}
```

- **What is posted.**  A pull request opened or reopened that is not a draft, and a draft marked
  ready for review, so a draft is announced when it asks for review rather than when it is
  started.  Dependabot's are posted like anyone else's.  The post names the repository, links
  the pull request by number and title, and gives its author and base branch.
- **What is not.**  A pull request from a fork, whose title and author a stranger chooses and
  would reach the channel through the token.  Any other action, such as a push to the branch:
  a caller whose `types:` include one gets a notice asking it to narrow them.  Each skip leaves
  a notice in the run saying why.  A call from any event but `pull_request` fails, including
  `pull_request_target`, which would hand the token to a run over a fork's pull request.
- **Which channel.**  A repository with a Slack channel of its own posts there; every other
  repository posts to `#l337-org`.
- **List it in the watcher.**  It runs on `pull_request`, so the hygiene check requires its
  `name:` in `report-failures.yaml` like any other workflow.  A failed announcement is reported
  through the same token, so a token that stops working silences both.

## The Slack token

Both workflows post with `chat.postMessage` as the L337-org Slack app, through its bot token
(`xoxb-`), to the channel each caller names.  One token serves every channel, where an incoming
webhook serves one channel each and would need a secret per channel, twice over.

- **Two organisation secrets, one value.**  `SLACK_BOT_TOKEN` as an Actions secret, and again as
  a Dependabot secret, because a run Dependabot starts sees only Dependabot secrets.  Without the
  second, Dependabot's pull requests are not announced.  An organisation secret on GitHub Free
  reaches public repositories only.
- **The app must be in the channel.**  Invite it to each channel a caller names, or the post
  fails with `not_in_channel`.  A channel is named rather than given by ID, which works for a
  public channel only; a private one needs its ID.
- **What the token can do.**  More than a webhook could: it can post to every channel the app is
  in, and do whatever else the app's scopes allow.  Keep the app's bot scopes to `chat:write`, so
  a leaked token can post and nothing more.  **Accepted limitation:** a leaked token can post to
  any of the app's channels, where a leaked webhook reached one; one secret pair to maintain
  instead of two per channel was judged worth that.
- **Rotating it.**  Reinstall the app or regenerate the token under "OAuth & Permissions" at
  api.slack.com/apps, and replace both secrets.  A refused token fails each post with
  `invalid_auth` or `token_revoked`, naming both secrets.
- **Moving a caller from a v1 commit pin.**  Version 1 takes `SLACK_WEBHOOK` and no `channel`;
  version 2 requires `channel` and `SLACK_BOT_TOKEN`.  Move every reference to `@v2` and change
  the callers in the same pull request.  The v2 hygiene check fails a call to either workflow
  that names no channel or does not pass `SLACK_BOT_TOKEN`, so a move that leaves a caller
  unchanged fails its own pull request rather than breaking after merge.

## Running the hygiene check locally

From the root of the repository to check, fetch the script at the version that repository's
`repo-hygiene` step names, so a local run checks what its CI checks, and run it there:

```bash
ref=<what follows @ in the repository's repo-hygiene step, such as v2>
gh api -H 'Accept: application/vnd.github.raw' \
  "repos/L337-org/github-workflows/contents/actions/repo-hygiene/check-repo-hygiene.py?ref=$ref" \
  > /tmp/check-repo-hygiene.py
uv run --script /tmp/check-repo-hygiene.py .
```

From a clone of this repository, against any checkout:

```bash
uv run --script actions/repo-hygiene/check-repo-hygiene.py /path/to/repository
```

Exit status is 0 clean, 1 on findings, 2 when the scan could not be trusted.

## Versions and releases

Callers name a major-version tag, `v2`, which is moved to each release of that major version.
Each release also gets its full tag, such as `v2.0.0`, which never moves.

- **Why a tag and not a commit.**  A commit pin needs a pull request in every repository for every
  change here.  A tag of another repository would normally be refused, because its owner can repoint
  it (DS.6).  The exemption holds only while a ruleset blocks creating, moving and deleting `v*`
  tags here, with a bypass list no wider than `main`'s, so that moving `v2` takes the same people as
  merging to `main`; loosening either withdraws it.  The action-pins check accepts this repository's
  version tags and nothing else's; third-party actions still need a commit SHA.
- **Releasing.**  Merge to `main`, publish a release with its full tag, then move the major tag
  to the same commit:

  ```bash
  scripts/move-major-tag.sh
  ```

  It fetches the tags and takes the latest release, the highest version among the tags it then
  has, local ones included, so only that release's major tag moves.  It checks that the release
  is published and not a draft, says what it will move or create, and pushes only on `y`.  It
  tags with `git tag -f` as below, with the message `Move v2 to v2.0.1`, so your git config
  applies: with `tag.gpgsign` set the tag is signed.  A release of an older major version, such
  as a fix to `v1` after `v2` exists, moves its major tag only when named, as in
  `scripts/move-major-tag.sh v1.3.2`.  It fails rather than guess on a tag that is neither a
  release (`v2.0.1`) nor a major tag (`v2`).  It needs `gh`, signed in.  By hand, the same is:

  ```bash
  git fetch origin --tags
  git tag -f v2 v2.0.1
  git push -f origin refs/tags/v2
  ```

  Every caller runs the new code from its next run.  Tag only commits that are on `main`: neither
  the ruleset nor the script checks that.
- **A breaking change is a new major version.**  Anything that would make an unchanged caller
  stop working or behave differently - a new required input, a removed one, a renamed secret -
  is released as `v3.0.0` with a new `v3` tag, and `v2` stays where it is.  Each repository then
  moves to `v3` in its own pull request, changing its callers at the same time, and nothing
  breaks in between.

## Changing anything here

Everything here runs in other repositories' CI, so a change reaches them as soon as its release
moves the major tag.  This repository's own CI runs the action-pins action from the commit under
review, lints every workflow and action with actionlint, runs the Slack workflows' and the Claude
review's posting steps against stand-ins for `curl` and `gh`, the action-pins check over
sample references, apt-install's retries against stand-ins for apt, and the release actions
against a fake release, and the release script against a real git origin and a stand-in for
`gh` (`tests/`), lints `scripts/` with shellcheck, runs apt-install itself on a runner, and
reviews each pull request with the pull request's own version of the Claude review, so a change
to the review reviews itself.  The hygiene check does not run
on this repository: it expects the instruction layer and detail layer of a product repository,
which this one does not have.

To run the tests locally, from the root of a clone:

```bash
PYTHONDONTWRITEBYTECODE=1 uvx --with pyyaml==6.0.3 pytest==8.3.5 -p no:cacheprovider -q tests
```
