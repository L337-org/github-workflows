#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Repository conventions that every repository in this organisation shares.

ONE COPY.  This file lives in the shared workflows repository and runs through the
`repo-hygiene` action there, which each repository calls at a version tag.  It used to be
vendored byte-identically into every repository, with a recorded digest and a scheduled
divergence watch.  A single copy makes both unnecessary: a repository behind the others now
shows as an older version rather than as a copy that has drifted.

It checks the repository it is run in - the path given as its one argument, or the current
directory.  To run it locally, fetch this file at the version your repository's `repo-hygiene`
step names and run
`uv run --script check-repo-hygiene.py <repository>`.

A SCRIPT RATHER THAN A TEST MODULE, DELIBERATELY.  These checks are wanted in repositories that
are not primarily Python and have no suite to hang them off.  The PEP 723 header means it needs
only `uv` - no project install, no dependency group.

WHAT IS NOT HERE.  Anything specific to one product stays in that repository: a supported-Python
floor, a licence-header convention, a tag-escaping rule.  The line is whether the check would
mean the same thing in a repository that had never heard of the product.

Exit status is 0 when clean, 1 on findings, and 2 when the scan could not be trusted - not a
git checkout, no tracked files, no workflows, no detail layer.  Exit 2 is deliberately not 1: "the
workflows are wrong" and "I could not look at them" are different answers, and collapsing them
sends a reader looking for the wrong thing.
"""

__author__ = "Gavin Lucas"
__copyright__ = "Copyright (C) 2026 Gavin Lucas"
__license__ = "MIT"

# No `from __future__ import annotations` here, deliberately. Nothing in this file is annotated,
# so it buys nothing - and a __future__ import must precede every other statement, which would
# force the header block below it and out of the position the convention puts it in.

import json
import pathlib
import re
import shutil
import subprocess
import sys

# --- what the scan must find before its silence means anything (VE.2.4) --------------------
#
# A guard that searched nothing reports the same green as one that found nothing wrong.  These
# floors are well under any real repository here, so an ordinary addition or removal does not
# trip them while a broken listing does.  Repository-specific sentinels - "is this product's
# main module being read?" - stay in that repository's own tests, where they can name files
# that only exist there.
MIN_TRACKED_FILES = 20
# Repository-relative, not basenames: a templates/README.md would otherwise satisfy the README.md
# requirement while the root one was missing, which is the guard answering the wrong question.
UNIVERSAL_FILES = ("README.md", "AGENTS.md", "CLAUDE.md", ".github/copilot-instructions.md")

# --- the instruction-file layer (NP.1.3) --------------------------------------------------
SHARED_INSTRUCTION_FILE = "AGENTS.md"
POINTER_FILES = ("CLAUDE.md", ".github/copilot-instructions.md")
GENERATED_START = "<!-- BEGIN GENERATED -->"
GENERATED_END = "<!-- END GENERATED -->"

# The detail layer is named by convention rather than configured, so this file stays identical
# everywhere.  A repository uses whichever of these it has; having none is exit 2, because a
# routing check with nothing to route is a check that cannot fail.
DETAIL_DIRECTORIES = ("architecture", "schema")


# --- public-repository leaks (SK.9.1) -----------------------------------------------------
#
# Tracker keys are not searched for by shape.  `ABC-123` is too common a shape outside any
# tracker - standards, licences, product codes, vendors' error codes - and each new one needed
# an exception, so the search cost more than it caught.  Links into the internal site are what
# is searched for: a URL shape nothing else has.
#
# Any link into the internal site is a leak, whether a wiki page, an issue or a board, so the
# pattern matches the host rather than one path under it.
#
# The URL alternative consumes the rest of the URL, so a full wiki link is reported once rather
# than twice - the host branch and the /wiki/spaces/ branch would otherwise both match adjacent
# non-overlapping parts of the same link. The bare /wiki/spaces/ branch then only fires on a
# path with no host before it.
#
# A link written without its scheme is matched by its path instead: the host followed by one of
# the site's own top-level paths and a slash.
#
# A URL shape is required, not the bare hostname.  Matching the substring flagged a routine
# prompt whose whole purpose is forbidding such links - the guard firing on the instruction not
# to do the thing - and so did requiring only a slash after the host, because the same prompt
# says "an atlassian.net/wiki link".
INTERNAL_LINK = re.compile(
    r"(?:https?://(?:[^\s)\"'/?#]*\.)?atlassian\.net(?![A-Za-z0-9-]|\.[A-Za-z])[^\s)\"\']*)"
    r"|(?:[^\s)\"'/?#]*\.)?atlassian\.net/(?:wiki|browse|jira)/[^\s)\"\']*"
    r"|/wiki/spaces/"
)

# --- CI job bounds (GB.3.5) ---------------------------------------------------------------
MIN_TIMEOUT_MINUTES = 1
MAX_TIMEOUT_MINUTES = 60

BINARY_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".gz", ".zip", ".deb", ".whl")

# --- failed runs are reported -----------------------------------------------------------------
# The triggers whose failed runs are posted to Slack.  A manual run is left out, because whoever
# started it is watching.
REPORTED = ("schedule", "push", "release", "pull_request")

# A call to the shared Slack reporter, from another repository or from this one.
REPORTER = re.compile(
    r"(?:\./|L337-org/github-workflows/)\.github/workflows/slack-on-failure\.yaml(?:@|$)"
)

# A call to the shared workflow that re-runs jobs which got no runner.
RERUNNER = re.compile(
    r"(?:\./|L337-org/github-workflows/)\.github/workflows/rerun-without-runner\.yaml(?:@|$)"
)

# A call to either shared Slack workflow, each of which posts to the channel its caller names.
SLACK_POSTER = re.compile(
    r"(?:\./|L337-org/github-workflows/)\.github/workflows/"
    r"slack-on-(?:failure|pull-request)\.yaml(?:@|$)"
)

# Compared as a resolved path, not a basename: another file of the same name elsewhere in a
# repository would otherwise be dropped from the scan without anything saying so.  Only matters
# when the shared workflows repository checks itself, the one place this file is tracked; its
# own patterns and comments would otherwise read as leaks.
SELF = pathlib.Path(__file__).resolve()

# Cases a check met and could not judge from inside this repository (VE.2.4).  Reported in the
# summary rather than as findings, because nothing here is wrong - it is just not visible - and
# rather than passed over, because a guard that skips silently reads as one that checked.
SKIPPED = []


class CannotEvaluate(Exception):
    """The scan could not be trusted, so exit 2 rather than reporting a clean run."""


def read_text(path, root=None):
    """Read a file as UTF-8, turning any failure into CannotEvaluate.

    Every read that expects text goes through here, deliberately - the two exceptions are named
    below. Review found the same defect three separate times: a read that could raise OSError or
    UnicodeDecodeError and escape as a traceback rather than the exit-2 "cannot evaluate" this
    script promises. Patching each site as it was reported was not converging, so this is one
    funnel instead, and a read added later cannot reintroduce it.

    Args:
        path (pathlib.Path): the file to read.
        root (pathlib.Path or None): repository root, so the message names a relative path when it can.

    Returns:
        str: The file's contents as text.

    Raises:
        CannotEvaluate: The file could not be read as UTF-8 text.
    """
    # The two deliberate exceptions, so this docstring cannot drift from the code:
    # is_searchable_text() reads bytes to decide whether a file is text at all, where a decode
    # failure is the answer rather than an error; and check_no_internal_references() reads with
    # errors="replace", because it searches prose for patterns and one undecodable byte should
    # not abort the whole run.
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        name = path.relative_to(root) if root and root in path.parents else path.name
        raise CannotEvaluate(f"{name} could not be read: {exc}") from exc


def tracked_paths(root):
    """Every file git tracks, as absolute paths, with no filtering by content.

    Deliberately not a filesystem walk: that would sweep in build output and a developer's own
    gitignored configuration, which may hold real credentials and is none of this check's
    business.  Text is decided by sniffing rather than by a suffix allowlist, because the files
    most likely to carry a leaked internal link - maintainer scripts, CODEOWNERS - have no
    extension at all.

    Args:
        root (pathlib.Path): repository root.

    Returns:
        list: The tracked paths, sorted.

    Raises:
        CannotEvaluate: git is not on PATH, or the tracked-file listing could not be built.
    """
    # Resolved by lookup rather than hardcoded: git's path differs per platform and per
    # installation method (SU.6.3). The argument list is fixed and carries no caller input,
    # which is why the shell is never involved and S603 is answered rather than suppressed.
    git = shutil.which("git")
    if not git:
        raise CannotEvaluate("git is not on PATH, so the tracked-file listing cannot be built")
    try:
        listing = subprocess.run(  # noqa: S603 - fixed argument list, no shell, no caller input
            [git, "-C", str(root), "ls-files", "-z"],
            capture_output=True,
            check=True,
            timeout=60,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise CannotEvaluate(f"cannot list tracked files with git: {exc}") from exc

    # Decoded explicitly rather than by text=True, which raises on a byte sequence the locale
    # cannot decode - the scan would crash instead of reporting (SU.6.6). surrogateescape rather
    # than replace: a path is bytes, and a replacement character produces a name that no longer
    # opens, so a file with an unusual path would be listed and then silently unreadable.
    # surrogateescape round-trips, which is what Python's own filesystem APIs use.
    names = listing.stdout.decode("utf-8", errors="surrogateescape")
    candidates = (root / name for name in names.split("\0") if name)
    return sorted(p for p in candidates if p.resolve() != SELF)


def searchable_text_files(paths):
    """The subset of `paths` that can be read as text and searched.

    Kept separate from the listing itself, deliberately. An earlier version filtered inside
    `tracked_paths` and the workflow scan drew from the filtered set - so a workflow file that
    was not readable UTF-8 was dropped before it ever reached the YAML parse, and the timeout
    checks silently stopped covering it. Whether a file is searchable prose and whether it is a
    workflow the bounds checks must see are different questions.

    Args:
        paths (list): candidate paths.

    Returns:
        list: The searchable ones, in the order given.

    Raises:
        CannotEvaluate: A candidate is tracked but could not be read at all, via
            is_searchable_text.
    """
    return [p for p in paths if is_searchable_text(p)]


def is_searchable_text(path):
    """Whether this file can be read as text and searched.

    Sniffed rather than inferred from the name, so a file with no extension - every maintainer
    script here - is covered, and a future binary asset cannot break the scan.

    Args:
        path (pathlib.Path): the file to test.

    Returns:
        bool: True when the file is readable UTF-8 text with no NUL bytes.

    Raises:
        CannotEvaluate: The file is tracked but could not be read at all.
    """
    if not path.is_file() or path.suffix.lower() in BINARY_SUFFIXES:
        return False
    try:
        data = path.read_bytes()
    except OSError as exc:
        # Not "this is not text": a tracked file that cannot be opened would silently leave the
        # scan, and a run could then report clean while covering less than it appeared to -
        # exactly the failure this script exists to catch. Whether it is text is unknown, so
        # the honest answer is that the scan cannot be trusted.
        raise CannotEvaluate(f"{path.name} is tracked but could not be read: {exc}") from exc
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        # A decode failure genuinely answers the question: this is not searchable text, and
        # excluding it is correct rather than a loss of coverage.
        return False
    return True


def workflow_documents(root, tracked):
    """Every tracked workflow, parsed, as `(repo-relative path, document)`.

    Sourced from the tracked listing rather than a glob, for the same reason: an untracked
    workflow a developer left lying about is not part of the repository.

    Args:
        root (pathlib.Path): repository root.
        tracked (list): every tracked path, unfiltered - deliberately not the searchable-text subset,
            because a workflow that is not readable text must still be reported rather than
            quietly dropped from the checks.

    Returns:
        list: One pair per workflow file.

    Raises:
        CannotEvaluate: No workflow files are tracked, or one could not be read, is not valid
            YAML, or is not a mapping.
    """
    import yaml

    directory = root / ".github" / "workflows"
    workflows = [p for p in tracked if p.parent == directory and p.suffix in (".yml", ".yaml")]
    if not workflows:
        raise CannotEvaluate("no tracked workflow files found, so the CI checks would verify nothing")

    documents = []
    for path in workflows:
        relative = path.relative_to(root)
        try:
            document = yaml.safe_load(read_text(path, root))
        except yaml.YAMLError as exc:
            raise CannotEvaluate(f"{relative} is not valid YAML: {exc}") from exc
        if not isinstance(document, dict):
            raise CannotEvaluate(f"{relative} does not parse as a YAML mapping")
        documents.append((relative, document))
    return documents


def workflow_jobs(root, tracked):
    """Every CI job, as `(repo-relative path, job id, job body)`.

    Args:
        root (pathlib.Path): repository root.
        tracked (list): every tracked path, unfiltered, as workflow_documents takes it.

    Returns:
        list: One triple per job.

    Raises:
        CannotEvaluate: As workflow_documents, or a workflow declares no usable `jobs:`
            mapping, or gives a job a body that is not a mapping.
    """
    jobs = []
    for relative, document in workflow_documents(root, tracked):
        declared = document.get("jobs")
        # Not `or {}`: a missing or null `jobs:` would become an empty mapping and the workflow
        # would be skipped in silence while the bounds checks reported success.
        if not isinstance(declared, dict) or not declared:
            raise CannotEvaluate(f"{relative} declares no usable `jobs:` mapping (got {declared!r})")
        for name, body in declared.items():
            if not isinstance(body, dict):
                raise CannotEvaluate(f"{relative}:{name} has a body that is not a mapping")
            jobs.append((relative, name, body))
    return jobs


def check_the_scan_is_real(root, tracked, files):
    """The listing found a plausible repository, not an empty glob.

    Args:
        root (pathlib.Path): repository root.
        tracked (list): every tracked path. The sentinel check below uses this rather than the
            filtered list, so an unreadable universal file is reported as unreadable rather
            than as absent.
        files (list): the searchable-text subset, used for the size floor.

    Returns:
        list: The findings.

    Raises:
        CannotEvaluate: The listing itself is wrong - too few files, or a file every
            copy of this script must see is absent.
    """
    if len(files) < MIN_TRACKED_FILES:
        raise CannotEvaluate(
            f"only {len(files)} tracked text file(s) found, expected at least "
            f"{MIN_TRACKED_FILES} - the listing is wrong rather than the repository being small"
        )
    # Checked against the git listing, not the searchable subset. A universal file that is
    # tracked but not decodable would otherwise be reported as missing from the listing, which
    # is untrue and sends the reader looking in the wrong place; letting it through here means
    # the read that needs it fails instead, naming the file and the decode error.
    names = {str(p.relative_to(root)) for p in tracked}
    absent = [f for f in UNIVERSAL_FILES if f not in names]
    if absent:
        raise CannotEvaluate(
            f"the listing does not include {', '.join(absent)}, which every repository carrying "
            f"this script has - so the listing is not seeing what it should"
        )
    return []


def check_no_internal_references(root, tracked, files):
    """No internal Atlassian link in a public repository (SK.9.1).

    A leak, and a dead reference to anyone reading the repository, including whoever reads
    generated release notes.  Describe the work instead; the issue carries the link in the other
    direction.  A bare tracker key is not searched for: see the note above ``INTERNAL_LINK``.

    Args:
        root (pathlib.Path): repository root.
        tracked (list): every tracked path, unfiltered.
        files (list): the searchable-text subset.

    Returns:
        list: The findings.

    Raises:
        CannotEvaluate: A tracked file could not be read.
    """
    findings = []
    for path in files:
        relative = path.relative_to(root)
        # errors="replace" here and not via read_text(): this scan searches prose for patterns,
        # and one undecodable byte in one file should not abort the whole run. A file that
        # cannot be opened at all is still a hard failure, below.
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise CannotEvaluate(f"{relative} could not be read: {exc}") from exc
        for number, line in enumerate(text.splitlines(), 1):
            for match in INTERNAL_LINK.finditer(line):
                findings.append(f"{relative}:{number}: internal Atlassian link ({match.group(0)[:48]})")
    return findings


def check_ci_jobs_are_bounded(root, tracked, files):
    """Every CI job declares a timeout, and every timeout is a real bound (GB.3.5).

    A job without one inherits the platform's six-hour default.  The cost is not the wasted
    hours but that a hung job holds the concurrency group while it runs, silently discarding
    the runs queued behind it - a check that never appears rather than one that fails.

    The upper bound matters as much as the lower: a timeout large enough never to fire is
    indistinguishable from having none, and raising a flaky job's timeout until it stops failing
    is the usual route there.

    A quoted digit string is accepted and coerced.  GitHub documents this key as accepting the
    github, needs, strategy, matrix, vars and inputs contexts, and an expression is a string, so
    the field is coerced rather than strictly typed - which makes `timeout-minutes: "15"` a job
    genuinely bounded at fifteen minutes.  An expression is refused for the opposite reason: it
    is equally legal, but its value cannot be known here, and one resolving to 360 at run time
    would satisfy any static bound.  Anything else non-integral is refused as simply invalid and
    says so, because telling someone their literal is "unknowable" sends them looking for an
    expression that is not there.

    Args:
        root (pathlib.Path): repository root.
        tracked (list): every tracked path, unfiltered.
        files (list): the searchable-text subset.

    Returns:
        list: The findings.

    Raises:
        CannotEvaluate: No workflow files are tracked, or one could not be read or parsed, via
            workflow_jobs.
    """
    findings = []
    for relative, name, body in workflow_jobs(root, tracked):
        # A job that calls a reusable workflow cannot declare timeout-minutes - it takes only a
        # short list of keys such as uses, with, secrets, needs, if and permissions - so its
        # bound is the called workflow's own jobs.  A call into this repository is covered,
        # because that file's jobs are in this same scan.  A call into another repository is
        # not: its jobs are not visible from here, so their timeouts go unchecked and that is
        # said rather than passed over.
        called = body.get("uses")
        if called is not None:
            if not (isinstance(called, str) and called.startswith("./")):
                SKIPPED.append(
                    f"{relative}:{name} calls {called!r}, whose jobs live in another "
                    f"repository, so their timeouts are not checked here"
                )
            continue
        minutes = body.get("timeout-minutes")
        if minutes is None:
            findings.append(
                f"{relative}:{name} declares no timeout-minutes, so it inherits the six-hour "
                f"platform default and can hold the concurrency group"
            )
            continue
        # Before the int check, because bool is a subclass of it and `true` is not five minutes.
        if isinstance(minutes, bool):
            findings.append(f"{relative}:{name} has timeout-minutes: {minutes!r}, which is a boolean")
            continue
        if isinstance(minutes, str):
            if "${{" in minutes:
                findings.append(
                    f"{relative}:{name} has timeout-minutes: {minutes!r}, whose value cannot be "
                    f"known at review time.  An expression is valid Actions, but one resolving "
                    f"to 360 at run time would satisfy this bound while leaving the job unbounded"
                )
                continue
            if not re.fullmatch(r"\s*\d+\s*", minutes):
                findings.append(
                    f"{relative}:{name} has timeout-minutes: {minutes!r}, which is not a whole "
                    f'number of minutes.  A quoted number such as "15" is accepted; this is not '
                    f"a value Actions will take"
                )
                continue
            minutes = int(minutes)
        if not isinstance(minutes, int):
            findings.append(
                f"{relative}:{name} has timeout-minutes: {minutes!r}, which is not a whole "
                f"number of minutes.  Actions takes an integer here"
            )
            continue
        if not MIN_TIMEOUT_MINUTES <= minutes <= MAX_TIMEOUT_MINUTES:
            findings.append(
                f"{relative}:{name} has timeout-minutes: {minutes}, outside "
                f"{MIN_TIMEOUT_MINUTES}-{MAX_TIMEOUT_MINUTES}.  A bound that never fires is the "
                f"same as no bound"
            )
    return findings


def workflow_triggers(relative, document):
    """The names of the events that start a workflow.

    PyYAML reads YAML 1.1, where a bare `on` key is the boolean true, so the key is looked up
    both ways.

    Args:
        relative (pathlib.Path): the workflow's repo-relative path, for the error.
        document (dict): the parsed workflow.

    Returns:
        set: The event names.

    Raises:
        CannotEvaluate: The workflow has no `on:`, or one of a shape GitHub does not accept.
    """
    on = document.get("on", document.get(True))
    if isinstance(on, str):
        return {on}
    if isinstance(on, list) and all(isinstance(event, str) for event in on):
        return set(on)
    if isinstance(on, dict) and all(isinstance(event, str) for event in on):
        return set(on)
    raise CannotEvaluate(f"{relative} has no `on:` this check can read (got {on!r})")


def reported_run_findings(documents):
    """The findings of check_failed_runs_are_reported, over parsed workflows.

    Args:
        documents (list): `(repo-relative path, document)` pairs, as workflow_documents returns.

    Returns:
        list: The findings.

    Raises:
        CannotEvaluate: A workflow's `on:` cannot be read, via workflow_triggers.
    """
    findings = []
    # Workflow name -> the triggers some watcher reports for it.
    reported = {}
    watchers = []
    for relative, document in documents:
        jobs = document.get("jobs")
        calls = [
            body for body in (jobs.values() if isinstance(jobs, dict) else ())
            if isinstance(body, dict) and isinstance(body.get("uses"), str)
            and REPORTER.match(body["uses"])
        ]
        if not calls:
            continue
        watchers.append(relative)
        on = document.get("on", document.get(True))
        run = on.get("workflow_run") if isinstance(on, dict) else None
        names = run.get("workflows") if isinstance(run, dict) else None
        if not (isinstance(names, list) and names and all(isinstance(n, str) for n in names)):
            findings.append(
                f"{relative} calls the Slack reporter but has no `on: workflow_run: workflows:` "
                f"list of workflow names, so it reports nothing"
            )
            continue
        for body in calls:
            given = body.get("with") or {}
            raw = given.get("events") if isinstance(given, dict) else None
            try:
                events = json.loads(raw) if isinstance(raw, str) else None
            except json.JSONDecodeError:
                events = None
            if not (isinstance(events, list) and all(isinstance(e, str) for e in events)):
                findings.append(
                    f"{relative} passes the Slack reporter `events: {raw!r}`, which is not a JSON "
                    f"list of event names such as '[\"schedule\", \"push\", \"release\", \"pull_request\"]'"
                )
                continue
            for name in names:
                reported.setdefault(name, set()).update(events)

    named = set()
    for relative, document in documents:
        if relative in watchers:
            continue
        name = document.get("name")
        if isinstance(name, str):
            named.add(name)
        triggers = workflow_triggers(relative, document) & set(REPORTED)
        if not triggers:
            continue
        if not isinstance(name, str) or not name:
            findings.append(
                f"{relative} runs on {', '.join(sorted(triggers))} but has no `name:`, which a "
                f"watcher's `workflows:` list matches on"
            )
            continue
        missing = triggers - reported.get(name, set())
        if missing:
            where = " or ".join(str(w) for w in watchers) if watchers else "a watcher workflow"
            findings.append(
                f"{relative} ({name!r}) runs on {', '.join(sorted(missing))}, and {where} does "
                f"not report its failures there: list it in `workflows:` and those triggers in "
                f"`events:`"
            )
    for name in sorted(set(reported) - named):
        findings.append(
            f"a watcher lists {name!r}, which is the `name:` of no workflow here, so it reports "
            f"nothing: remove it, or follow the renamed workflow"
        )
    return findings


def check_failed_runs_are_reported(root, tracked, files):
    """Every workflow started by a schedule, a push, a release or a pull request reports failures.

    A failed run is otherwise one red entry in a list nobody opens, so each such workflow must
    be named in a watcher - a workflow triggered by `workflow_run` that calls the shared Slack
    reporter - with each of those triggers among the `events` the watcher reports.  A name in a
    watcher's list that no workflow has is reported too, because GitHub matches on the name and
    a rename leaves the list reporting nothing.

    Args:
        root (pathlib.Path): repository root.
        tracked (list): every tracked path, unfiltered.
        files (list): the searchable-text subset.

    Returns:
        list: The findings.

    Raises:
        CannotEvaluate: A workflow could not be read or parsed, via workflow_documents, or its
            `on:` could not be read.
    """
    return reported_run_findings(workflow_documents(root, tracked))


def slack_call_findings(documents):
    """The findings of check_slack_calls_take_channel_and_token, over parsed workflows.

    Args:
        documents (list): `(repo-relative path, document)` pairs, as workflow_documents returns.

    Returns:
        list: The findings.
    """
    findings = []
    for relative, document in documents:
        jobs = document.get("jobs")
        for job, body in (jobs.items() if isinstance(jobs, dict) else ()):
            if not (isinstance(body, dict) and isinstance(body.get("uses"), str)
                    and SLACK_POSTER.match(body["uses"])):
                continue
            given = body.get("with")
            channel = given.get("channel") if isinstance(given, dict) else None
            if not (isinstance(channel, str) and channel.strip()):
                findings.append(
                    f"{relative} job {job!r} calls {body['uses']!r} without a `with: channel:`, "
                    f"so it posts nowhere: name the Slack channel, such as '#l337-org'"
                )
            # `secrets: inherit` passes every secret the caller can see, the token among them.
            secrets = body.get("secrets")
            if secrets == "inherit":
                continue
            names = set(secrets) if isinstance(secrets, dict) else set()
            if "SLACK_WEBHOOK" in names:
                findings.append(
                    f"{relative} job {job!r} passes `SLACK_WEBHOOK` to {body['uses']!r}, which "
                    f"takes `SLACK_BOT_TOKEN` instead: pass "
                    f"`SLACK_BOT_TOKEN: ${{{{ secrets.SLACK_BOT_TOKEN }}}}`"
                )
            elif "SLACK_BOT_TOKEN" not in names:
                findings.append(
                    f"{relative} job {job!r} calls {body['uses']!r} without passing "
                    f"`SLACK_BOT_TOKEN` under `secrets:`, so every post fails: pass "
                    f"`SLACK_BOT_TOKEN: ${{{{ secrets.SLACK_BOT_TOKEN }}}}`"
                )
    return findings


def check_slack_calls_take_channel_and_token(root, tracked, files):
    """Every call to a shared Slack workflow names its channel and passes the bot token.

    Both workflows post through one bot token to the channel their caller names, so a caller
    written for the webhook the token replaced - no channel, `SLACK_WEBHOOK` - stops posting
    when it moves to the version that requires them.  Its watcher only fires from the default
    branch, so nothing else would say so before the move is merged.

    Args:
        root (pathlib.Path): repository root.
        tracked (list): every tracked path, unfiltered.
        files (list): the searchable-text subset.

    Returns:
        list: The findings.

    Raises:
        CannotEvaluate: A workflow could not be read or parsed, via workflow_documents.
    """
    return slack_call_findings(workflow_documents(root, tracked))


def rerun_call_findings(documents):
    """The findings of check_rerun_calls_hold_back_the_post, over parsed workflows.

    Args:
        documents (list): `(repo-relative path, document)` pairs, as workflow_documents returns.

    Returns:
        list: The findings.
    """
    findings = []
    for relative, document in documents:
        jobs = document.get("jobs")
        jobs = jobs if isinstance(jobs, dict) else {}
        reruns = [
            job for job, body in jobs.items()
            if isinstance(body, dict) and isinstance(body.get("uses"), str) and RERUNNER.match(body["uses"])
        ]
        if not reruns:
            continue
        rerun = reruns[0]
        given = jobs[rerun].get("with")
        if not (isinstance(given, dict) and "attempts" in given):
            findings.append(
                f"{relative} job {rerun!r} calls rerun-without-runner without a `with: attempts:`, "
                f"so GitHub refuses the call: give the number of re-runs allowed, such as 2"
            )
        granted = jobs[rerun].get("permissions")
        if not (isinstance(granted, dict) and granted.get("actions") == "write"
                and granted.get("checks") in ("read", "write")):
            findings.append(
                f"{relative} job {rerun!r} calls rerun-without-runner without granting "
                f"`actions: write` and `checks: read` in its own `permissions:`, so GitHub refuses "
                f"to start it and nothing is re-run or posted: grant both on that job"
            )
        for job, body in jobs.items():
            if not (isinstance(body, dict) and isinstance(body.get("uses"), str)
                    and REPORTER.match(body["uses"])):
                continue
            needs = body.get("needs")
            needs = [needs] if isinstance(needs, str) else needs if isinstance(needs, list) else []
            condition = body.get("if")
            squeezed = condition.replace(" ", "") if isinstance(condition, str) else ""
            if rerun not in needs or not (f"needs.{rerun}.outputs.started!='true'" in squeezed
                                          and "!cancelled()" in squeezed):
                findings.append(
                    f"{relative} job {job!r} reports failures beside {rerun!r}, which re-runs jobs "
                    f"that got no runner, without waiting for it: give it `needs: {rerun}` and "
                    f"`if: ${{{{ !cancelled() && needs.{rerun}.outputs.started != 'true' }}}}`, so "
                    f"a run being tried again is not posted and every other run still is"
                )
    return findings


def check_rerun_calls_hold_back_the_post(root, tracked, files):
    """A watcher that re-runs jobs which got no runner grants what that needs, and posts only otherwise.

    The watcher only fires from the default branch, so a mistake here shows only once merged, as
    a watcher that never starts or a post for every run that is about to be tried again.

    Args:
        root (pathlib.Path): repository root.
        tracked (list): every tracked path, unfiltered.
        files (list): the searchable-text subset.

    Returns:
        list: The findings.

    Raises:
        CannotEvaluate: A workflow could not be read or parsed, via workflow_documents.
    """
    return rerun_call_findings(workflow_documents(root, tracked))


# Markdown links plus backtick-quoted paths, since a router routes both ways.
ROUTED_LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)|`([^`]+\.md)`")


def routed_paths(text):
    """Every local .md path a router points at, normalised to repository-relative.

    Args:
        text (str): the router's contents.

    Returns:
        set: The repository-relative paths the router names.
    """
    out = set()
    for match in ROUTED_LINK.finditer(text):
        target = (match.group(1) or match.group(2) or "").split("#")[0].strip()
        if not target or target.startswith(("http://", "https://", "mailto:")):
            continue
        # removeprefix, never lstrip: lstrip("./") strips dots and slashes as a character set
        # and turns ".agents/policy/x.md" into "agents/policy/x.md", which then reports every
        # file as both unrouted and dangling.
        target = target.removeprefix("./")
        # An absolute path, or one climbing out of the tree, is not a route this can honour.
        # Keeping it would let a link resolve to a file outside the repository and so make a
        # broken route look valid - the opposite of what the dangling check is for. Dropped
        # rather than reported: a router pointing outside the repository is a different problem
        # from the two this check exists to find, and flagging it here would be over-broad.
        candidate = pathlib.PurePosixPath(target)
        if candidate.is_absolute() or ".." in candidate.parts:
            continue
        out.add(str(candidate))
    return out


def check_the_instruction_layer(root, tracked, files):
    """The shared instruction file exists, and its pointers are only pointers (NP.1.3).

    None of these files is inheritable from an org-wide defaults repository, so a per-repository
    copy is the only way any of them takes effect - and deleting the shared one would leave
    every assistant unbriefed with nothing failing.

    A pointer file is asserted to hold a title and one pointer line and nothing else.  That is
    narrower than forbidding headings, which was the first attempt and too weak: markdown allows
    three spaces before a `##`, and prose needs no heading at all.  The promise is "a pointer and
    nothing else", so that is what is checked, inside the generated block as well as outside it.

    Args:
        root (pathlib.Path): repository root.
        tracked (list): every tracked path, unfiltered.
        files (list): the searchable-text subset.

    Returns:
        list: The findings.

    Raises:
        CannotEvaluate: There is no shared instruction file, so there is no layer to check,
            or a file in the layer could not be read.
    """
    findings = []
    shared_path = root / SHARED_INSTRUCTION_FILE
    if not shared_path.is_file():
        raise CannotEvaluate(f"no {SHARED_INSTRUCTION_FILE}, so there is no instruction layer to check")

    shared = read_text(shared_path, root)
    for sentinel in (GENERATED_START, GENERATED_END):
        if sentinel not in shared:
            findings.append(f"{SHARED_INSTRUCTION_FILE} is missing {sentinel!r}")
    if findings:
        return findings

    for pointer in POINTER_FILES:
        findings += pointer_findings(root, pointer)
    return findings


def pointer_findings(root, pointer):
    """Findings for one pointer file, which must hold a title and one pointer line.

    Narrower than forbidding headings, which was the first attempt and too weak: markdown
    allows three spaces before a `##`, and prose needs no heading at all. The promise is "a
    pointer and nothing else", so that is what is checked - inside the generated block as well
    as outside it, since content added inside would otherwise satisfy an outside-only check.

    Args:
        root (pathlib.Path): repository root.
        pointer (str): repository-relative path of the pointer file.

    Returns:
        list: The findings.

    Raises:
        CannotEvaluate: The pointer file could not be read. The files it routes to are
            checked for existence, not opened.
    """
    path = root / pointer
    if not path.is_file():
        return [f"{pointer} does not exist, so nothing routes that tool to {SHARED_INSTRUCTION_FILE}"]

    body = read_text(path, root)
    findings = []
    if SHARED_INSTRUCTION_FILE not in body:
        findings.append(f"{pointer} no longer references {SHARED_INSTRUCTION_FILE}")

    before, marker, rest = body.partition(GENERATED_START)
    if not marker:
        return findings + [f"{pointer} has no generated block"]
    inside_text, end_marker, after = rest.partition(GENERATED_END)
    if not end_marker:
        return findings + [f"{pointer} has no closing generated marker"]

    outside = [ln.strip() for ln in (before + after).splitlines() if ln.strip()]
    stray = [ln for ln in outside if not ln.startswith("# ")]
    if stray:
        findings.append(
            f"{pointer} carries content outside its generated block: {stray}.  It should hold a "
            f"title and a pointer, with every rule in {SHARED_INSTRUCTION_FILE}"
        )
    if sum(1 for ln in outside if ln.startswith("# ")) != 1:
        findings.append(f"{pointer} should have exactly one title")

    inside = [ln.strip() for ln in inside_text.splitlines() if ln.strip()]
    if len(inside) != 1:
        findings.append(
            f"{pointer} has {len(inside)} line(s) inside its generated block; a pointer file "
            f"holds exactly one: {inside}"
        )
    elif SHARED_INSTRUCTION_FILE not in inside[0]:
        findings.append(f"{pointer} pointer does not name {SHARED_INSTRUCTION_FILE}")
    return findings


def check_the_detail_layer_routing(root, tracked, files):
    """The detail layer and the router agree, in both directions.

    An unrouted detail file is invisible - nothing else would ever surface it.  A route to a
    file that does not exist is worse than no route, because it reads as authoritative and
    resolves to nothing, and the reader cannot tell the difference from the router alone.

    Scoped to the detail directories rather than to any unlinked document.  A guard that fires
    on a new top-level file is the over-broad kind that gets switched off wholesale (SU.7.2).

    `.agents/policy/` is checked in the dangling direction only, per DK.13.16: the generator
    that owns that directory reports a file it did not write and deliberately leaves it
    unrouted, so an unrouted file there is an accepted exemption rather than a failure.

    Args:
        root (pathlib.Path): repository root.
        tracked (list): every tracked path, unfiltered.
        files (list): the searchable-text subset.

    Returns:
        list: The findings.

    Raises:
        CannotEvaluate: No detail directory exists, or none holds a .md file, so the routed
            direction would verify nothing - or the shared instruction file, which carries
            the routing list, could not be read.
    """
    shared_path = root / SHARED_INSTRUCTION_FILE
    routed = routed_paths(read_text(shared_path, root))

    present = [d for d in DETAIL_DIRECTORIES if (root / d).is_dir()]
    if not present:
        raise CannotEvaluate(
            f"none of {', '.join(DETAIL_DIRECTORIES)} exists, so a routing check would have "
            f"nothing to route and could not fail"
        )

    findings = []
    checked = 0
    for directory in present:
        for found in sorted((root / directory).glob("*.md")):
            checked += 1
            relative = str(found.relative_to(root))
            if relative not in routed:
                findings.append(
                    f"{relative} exists but {SHARED_INSTRUCTION_FILE} does not route to it, so "
                    f"nothing would ever send a reader there"
                )
    if not checked:
        raise CannotEvaluate(f"no .md files under {', '.join(present)}, so the routed direction verifies nothing")

    for relative in sorted(routed):
        if relative.endswith(".md") and not (root / relative).exists():
            findings.append(f"{SHARED_INSTRUCTION_FILE} routes to {relative}, which does not exist")
    return findings


# check_nothing_cites_a_pointer_as_content is deliberately NOT here.
#
# A repository with a shipped module can scope that check to the module and its packaging
# directory. It does not generalise: "shipped" has no repository-independent meaning, and a
# version scoped to every tracked file flags legitimate mentions - a CONTRIBUTING.md explaining
# the pointer arrangement, a .mcpbignore excluding the pointer from a bundle, a settings.json
# naming a path. An over-broad guard is one someone eventually switches off wholesale, which
# costs more than it ever caught (SU.7.2), so it stays product-specific.


CHECKS = (
    ("the scan is real", check_the_scan_is_real),
    ("no internal references in a public repository", check_no_internal_references),
    ("every CI job is bounded", check_ci_jobs_are_bounded),
    ("failed runs are reported", check_failed_runs_are_reported),
    ("Slack calls name a channel and pass the token", check_slack_calls_take_channel_and_token),
    ("Re-runs for want of a runner hold back the post", check_rerun_calls_hold_back_the_post),
    ("the instruction layer is intact", check_the_instruction_layer),
    ("the detail layer and the router agree", check_the_detail_layer_routing),
)


def repository_root(argv):
    """The repository to check: the one argument if given, otherwise the current directory.

    Args:
        argv (list): the command-line arguments after the program name.

    Returns:
        pathlib.Path: The resolved repository root.

    Raises:
        CannotEvaluate: More than one argument was given, or the path is not the top of a git
            checkout.  A subdirectory is refused rather than accepted, because git would list
            only the files under it and every check would quietly cover part of the repository.
    """
    if len(argv) > 1:
        raise CannotEvaluate(f"expected at most one argument, the repository to check, got {argv!r}")
    root = pathlib.Path(argv[0] if argv else ".").resolve()
    # .git is a directory in a clone and a file in a worktree, so existence is the test.
    if not (root / ".git").exists():
        raise CannotEvaluate(f"{str(root)!r} is not the top of a git checkout")
    return root


def main():
    """Run every check over the repository named on the command line, or the current directory.

    Returns:
        A process exit status: 0 clean, 1 findings, 2 the scan cannot be trusted.
    """
    try:
        root = repository_root(sys.argv[1:])
        tracked = tracked_paths(root)
        files = searchable_text_files(tracked)
        results = [(label, check(root, tracked, files)) for label, check in CHECKS]
    except CannotEvaluate as exc:
        print(f"check-repo-hygiene: cannot evaluate - {exc}", file=sys.stderr)
        return 2

    for note in SKIPPED:
        print(f"check-repo-hygiene: not checked - {note}")

    findings = [(label, f) for label, found in results for f in found]
    if findings:
        print(f"check-repo-hygiene: {len(findings)} finding(s):", file=sys.stderr)
        for label, finding in findings:
            print(f"  [{label}] {finding}", file=sys.stderr)
        return 1

    print(
        f"check-repo-hygiene: {len(CHECKS)} check(s) passed over {len(files)} searchable "
        f"file(s) of {len(tracked)} tracked"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
