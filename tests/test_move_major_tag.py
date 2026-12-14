"""Behaviour of scripts/move-major-tag.sh.

Run under bash against real git: a bare repository as origin and a clone to run in, so the
fetch, the leased push and the read-back are git's own.  Only gh is a stand-in, on PATH, because
the releases live on GitHub.  Its answers copy gh 2.107.0's, observed against this repository:
`gh repo view <url> --json nameWithOwner -q .nameWithOwner` prints `OWNER/REPO`;
`gh release view <tag> --json isDraft -q .isDraft` prints `false` or `true` and exits 0, and for
a tag with no release prints `release not found` on stderr and exits 1.  A release is a file in
STUB_DIR/releases holding its isDraft value.

The tests give git a config file modelling a releaser with tag.gpgSign set, signing with a
throwaway SSH key, so a `git tag` makes a signed annotated tag.  The tests' own release tags are
lightweight, as GitHub makes a release's tag.
"""

import os
import pathlib
import shutil
import stat
import subprocess
import textwrap

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "move-major-tag.sh"

GH = textwrap.dedent("""\
    #!/usr/bin/env bash
    case "$1 $2" in
      "repo view") echo "L337-org/example" ;;
      "release view")
        if [ -f "$STUB_DIR/releases/$3" ]; then cat "$STUB_DIR/releases/$3"
        else echo "release not found" >&2; exit 1; fi ;;
      *) echo "gh stand-in: unexpected call: $*" >&2; exit 2 ;;
    esac
""")

GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
}

GIT_CONFIG = """\
[tag]
\tgpgSign = true
[gpg]
\tformat = ssh
[user]
\tsigningKey = {key}
[gpg "ssh"]
\tallowedSignersFile = {allowed}
"""


class Repo:
    """An origin and a clone of it, with gh's releases standing beside them."""

    def __init__(self, tmp_path):
        self.stub = tmp_path / "stub"
        (self.stub / "bin").mkdir(parents=True)
        (self.stub / "releases").mkdir()
        gh = self.stub / "bin" / "gh"
        gh.write_text(GH)
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        key = tmp_path / "signing-key"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(key)],
            check=True, capture_output=True, timeout=30,
        )
        allowed = tmp_path / "allowed-signers"
        allowed.write_text(f"{GIT_IDENTITY['GIT_COMMITTER_EMAIL']} {key.with_suffix('.pub').read_text()}")
        config = tmp_path / "gitconfig"
        config.write_text(GIT_CONFIG.format(key=key, allowed=allowed))
        self.env = {
            "PATH": f"{self.stub / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "STUB_DIR": str(self.stub),
            "GIT_CONFIG_GLOBAL": str(config),
            **GIT_IDENTITY,
        }
        self.origin = tmp_path / "origin.git"
        self.work = tmp_path / "work"
        self.git("init", "--bare", "-q", str(self.origin), cwd=tmp_path)
        self.git("clone", "-q", str(self.origin), str(self.work), cwd=tmp_path)

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", *args], cwd=cwd or self.work, env=self.env, check=True,
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()

    def commit(self):
        self.git("commit", "-q", "--allow-empty", "-m", "change")
        return self.git("rev-parse", "HEAD")

    def release(self, tag, draft=False):
        """Tags HEAD, pushes it, and publishes a release for it (or a draft)."""
        self.tag(tag)
        (self.stub / "releases" / tag).write_text("true\n" if draft else "false\n")

    def tag(self, tag, annotated=False):
        """Tags HEAD and pushes it: signed and annotated, as a releaser's would be, or lightweight."""
        extra = ["-m", tag] if annotated else ["--no-sign"]
        self.git("tag", *extra, tag)
        self.git("push", "-q", "origin", f"refs/tags/{tag}")

    def origin_commit(self, tag):
        """What the tag on origin points at, peeled, or None."""
        out = self.git("ls-remote", "origin", f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}")
        refs = {}
        for line in out.splitlines():
            oid, ref = line.split("\t")
            refs[ref] = oid
        return refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")

    def run(self, *args, answer="y\n"):
        return subprocess.run(
            ["bash", str(SCRIPT), *args], cwd=self.work, env=self.env, input=answer,
            capture_output=True, text=True, timeout=60,
        )


@pytest.fixture
def repo(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    return Repo(tmp_path)


def test_moves_the_major_tag_to_the_new_release(repo):
    old = repo.commit()
    repo.release("v2.0.0")
    repo.tag("v2", annotated=True)
    new = repo.commit()
    repo.release("v2.0.1")

    result = repo.run()

    assert result.returncode == 0, result.stderr
    assert f"Move v2 on origin from {old[:7]} (v2.0.0) to {new[:7]} (v2.0.1)? [y/N]" in result.stdout
    assert "v2 now points at v2.0.1" in result.stdout
    assert repo.origin_commit("v2") == new
    assert repo.git("rev-parse", "v2^{commit}") == new
    # As the README's `git tag -f v2 v2.0.1` makes it with tag.gpgSign set: annotated and signed,
    # with the message given.
    assert repo.git("cat-file", "-t", "v2", cwd=repo.origin) == "tag"
    assert "\nMove v2 to v2.0.1\n" in repo.git("cat-file", "-p", "v2", cwd=repo.origin)
    assert repo.git("verify-tag", "v2") == ""
    assert repo.git("rev-parse", "v2") == repo.git("rev-parse", "v2", cwd=repo.origin)


def test_creates_the_major_tag_for_a_new_major_version(repo):
    repo.commit()
    repo.release("v2.1.1")
    repo.tag("v2")
    new = repo.commit()
    repo.release("v3.0.0")

    result = repo.run()

    assert result.returncode == 0, result.stderr
    assert f"Create v3 on origin at {new[:7]} (v3.0.0)? [y/N]" in result.stdout
    assert repo.origin_commit("v3") == new
    assert "\nMove v3 to v3.0.0\n" in repo.git("cat-file", "-p", "v3", cwd=repo.origin)


def test_nothing_to_do_when_already_there(repo):
    repo.commit()
    repo.release("v2.1.1")
    repo.tag("v2", annotated=True)

    result = repo.run(answer="")

    assert result.returncode == 0, result.stderr
    assert "Nothing to do: v2 already points at v2.1.1" in result.stdout
    named = repo.run("v2.1.1", answer="")
    assert named.returncode == 0, named.stderr
    assert "Nothing to do: v2 already points at v2.1.1" in named.stdout


def test_only_the_latest_release_is_considered(repo):
    # v1 is behind its own latest release, but v2.2.4 is the latest release and v2 is on it.
    v1_old = repo.commit()
    repo.release("v1.2.3")
    repo.tag("v1")
    repo.commit()
    repo.release("v2.2.3")
    repo.commit()
    repo.release("v1.2.4")
    repo.commit()
    repo.release("v2.2.4")
    repo.tag("v2")

    result = repo.run()

    assert result.returncode == 0, result.stderr
    assert "Nothing to do: v2 already points at v2.2.4" in result.stdout
    assert repo.origin_commit("v1") == v1_old


def test_an_older_major_tag_moves_only_when_its_release_is_named(repo):
    v1_old = repo.commit()
    repo.release("v1.2.3")
    repo.tag("v1")
    v2_old = repo.commit()
    repo.release("v2.2.3")
    repo.tag("v2")
    repo.commit()
    repo.release("v1.2.4")
    v2_new = repo.commit()
    repo.release("v2.2.4")

    result = repo.run()

    assert result.returncode == 0, result.stderr
    assert f"Move v2 on origin from {v2_old[:7]} (v2.2.3) to {v2_new[:7]} (v2.2.4)?" in result.stdout
    assert repo.origin_commit("v2") == v2_new
    assert repo.origin_commit("v1") == v1_old

    named = repo.run("v1.2.4")

    assert named.returncode == 0, named.stderr
    assert f"Move v1 on origin from {v1_old[:7]} (v1.2.3)" in named.stdout
    assert repo.origin_commit("v1") == repo.git("rev-parse", "v1.2.4")


def test_no_release_tag_fails(repo):
    repo.commit()

    result = repo.run()

    assert result.returncode == 1
    assert "no release tag (vN.N or vN.N.N) on origin" in result.stderr


def test_an_unrecognised_tag_fails_unless_a_release_is_named(repo):
    repo.commit()
    repo.release("v2.0.0")
    repo.tag("v2")
    repo.commit()
    repo.tag("release-5")
    repo.release("v2.0.1")

    result = repo.run()

    assert result.returncode == 1
    assert "neither a release (vN.N or vN.N.N) nor a major tag (vN): release-5." in result.stderr
    assert repo.origin_commit("v2") == repo.git("rev-parse", "v2.0.0")
    assert repo.run("v2.0.1").returncode == 0


@pytest.mark.parametrize("tag", ["v2", "2.0.1", "v2.0.1-rc1", "release-5"])
def test_a_named_tag_that_is_not_a_release_fails(repo, tag):
    result = repo.run(tag)

    assert result.returncode == 1
    assert f"'{tag}' is not a release tag of the form vN.N or vN.N.N" in result.stderr


def test_a_named_tag_that_does_not_exist_fails(repo):
    repo.commit()
    result = repo.run("v9.9.9")

    assert result.returncode == 1
    assert "there is no tag 'v9.9.9' on origin or locally" in result.stderr


def test_a_tag_without_a_release_fails(repo):
    repo.commit()
    repo.release("v2.0.0")
    repo.tag("v2")
    repo.commit()
    repo.tag("v2.0.1")

    result = repo.run()

    assert result.returncode == 1
    assert "could not find a release for 'v2.0.1' in L337-org/example; publish it" in result.stderr
    assert "release not found" in result.stderr
    assert repo.origin_commit("v2") == repo.git("rev-parse", "v2.0.0")


def test_a_draft_release_fails(repo):
    repo.commit()
    repo.release("v2.0.0")
    repo.tag("v2")
    repo.commit()
    repo.release("v2.0.1", draft=True)

    result = repo.run()

    assert result.returncode == 1
    assert "the release for 'v2.0.1' in L337-org/example is a draft" in result.stderr
    assert repo.origin_commit("v2") == repo.git("rev-parse", "v2.0.0")


@pytest.mark.parametrize("answer", ["n\n", "\n", "yes\n", ""])
def test_anything_but_y_changes_nothing(repo, answer):
    old = repo.commit()
    repo.release("v2.0.0")
    repo.tag("v2")
    repo.commit()
    repo.release("v2.0.1")

    result = repo.run(answer=answer)

    assert result.returncode == 1
    assert "Not changed." in result.stdout
    assert repo.origin_commit("v2") == old
    assert repo.git("rev-parse", "v2^{commit}") == old


def test_a_major_tag_moved_on_origin_since_the_fetch_is_not_overwritten(repo):
    repo.commit()
    repo.release("v2.0.0")
    repo.tag("v2")
    repo.commit()
    repo.release("v2.0.1")
    # Someone else moves v2 between this script's fetch and its push: the gh stand-in is the
    # last thing to run before the prompt, so it moves the tag on origin when asked about the release.
    elsewhere = repo.commit()
    repo.git("push", "-q", "origin", f"{elsewhere}:refs/heads/elsewhere")
    gh = repo.stub / "bin" / "gh"
    gh.write_text(GH.replace(
        '"release view")',
        f'"release view")\n        git -C "{repo.origin}" tag -f -m elsewhere v2 {elsewhere} >/dev/null',
    ))

    result = repo.run()

    assert result.returncode == 1
    assert "could not push v2 to origin; the local v2 is back where it was" in result.stderr
    assert repo.origin_commit("v2") == elsewhere
    assert repo.git("rev-parse", "v2^{commit}") == repo.git("rev-parse", "v2.0.0")


def test_a_moved_major_tag_is_fetched_over_the_stale_local_one(repo):
    repo.commit()
    repo.release("v2.0.0")
    repo.tag("v2")
    new = repo.commit()
    repo.release("v2.0.1")
    # v2 moved on origin, by another clone; this clone still has the old one.
    repo.git("push", "-q", "--force", "origin", f"{new}:refs/tags/v2")

    result = repo.run(answer="")

    assert result.returncode == 0, result.stderr
    assert "Nothing to do" in result.stdout
    assert repo.git("rev-parse", "v2^{commit}") == new


def test_a_tag_that_cannot_be_signed_is_not_pushed(repo):
    old = repo.commit()
    repo.release("v2.0.0")
    repo.tag("v2")
    repo.commit()
    repo.release("v2.0.1")
    # As when the signing key is locked or gone: git refuses to make the tag.
    repo.git("config", "user.signingKey", str(repo.work / "no-such-key"))

    result = repo.run()

    assert result.returncode == 1
    assert "could not tag v2 at v2.0.1 locally; nothing was pushed" in result.stderr
    assert repo.origin_commit("v2") == old
    assert repo.git("rev-parse", "v2^{commit}") == old


def test_help_prints_the_whole_header():
    result = subprocess.run(
        ["bash", str(SCRIPT), "--help"], capture_output=True, text=True, timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("Moves this repository's major-version tag")
    assert result.stdout.rstrip().endswith("Needs git, and gh signed in to read the repository's releases.")
    assert "set -euo pipefail" not in result.stdout
