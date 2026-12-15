"""Behaviour of the release preflight and attach actions, and the cancelled-release workflow.

Each step's script is read out of its action or workflow file and run under bash as GitHub runs
a step, with `-e` and `pipefail`, with the environment GitHub would give it.  The stand-ins for
`gh` and `curl` share a fake release on disk - `assets` lists each asset as `ID NAME STATE
[LABEL]`, and `asset-ID` holds its bytes - so an upload adds to it, a delete takes from it, a
download reads it, and a listing applies the action's own jq to it as JSON.  The upload renames
as GitHub was seen to, a ~ to a full stop, and replies with the asset, as GitHub does;
`STUB_SERVED_NAME` stands for a renaming not yet seen, and `STUB_UPLOAD_REPLY` for an odd
reply.  What this cannot test: the GitHub expressions that fill the environment, and GitHub
itself.
"""

import os
import pathlib
import stat
import subprocess
import textwrap

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent

GH = textwrap.dedent("""\
    #!/usr/bin/env bash
    echo "gh $*" >> "$STUB_DIR/calls"
    args=("$@")
    last="${args[-1]}"
    case "$*" in
      *"--jq .prerelease"*)
        [ "${STUB_GH_EXIT:-0}" = 0 ] || { echo "gh: HTTP 404" >&2; exit 1; }
        echo "$STUB_PRERELEASE" ;;
      *"--method DELETE"*)
        id="${last##*/}"
        awk -v id="$id" '$1 != id' "$STUB_DIR/assets" > "$STUB_DIR/assets.new"
        mv "$STUB_DIR/assets.new" "$STUB_DIR/assets" ;;
      *"application/octet-stream"*) cat "$STUB_DIR/asset-${last##*/}" ;;
      *"/assets --paginate"*)
        # The action's own --jq, applied to the fake release as GitHub's JSON, so what it
        # selects is tested; an asset uploaded without a label has a null one, as on GitHub.
        filter="${args[-1]}"
        jq -Rn '[inputs | select(length > 0) | split(" ") | {id: (.[0] | tonumber), name: .[1], state: .[2], label: ((.[3] // "") | if . == "" then null else . end)}]' "$STUB_DIR/assets" \
          | jq -r "$filter" ;;
      *) echo "unexpected gh call: $*" >&2; exit 2 ;;
    esac
""")

CURL = textwrap.dedent("""\
    #!/usr/bin/env bash
    url="${@: -1}"
    while [ $# -gt 1 ]; do
      case "$1" in
        --data-binary) data="${2#@}"; shift ;;
        --output) out="$2"; shift ;;
        -H) echo "$2" >> "$STUB_DIR/curl.headers"; shift ;;
      esac
      shift
    done
    query="${url#*\\?}"
    encoded="${query#name=}"; encoded="${encoded%%&*}"
    label=""
    case "$query" in *"&label="*) label="${query##*&label=}"; label="$(printf '%b' "${label//%/\\\\x}")" ;; esac
    name="$(printf '%b' "${encoded//%/\\\\x}")"
    name="${STUB_SERVED_NAME:-${name//\\~/.}}"
    echo "upload $encoded" >> "$STUB_DIR/calls"
    if [ -n "${STUB_CURL_FAIL:-}" ]; then
      printf '%s' "$STUB_CURL_FAIL" > "$out"
      exit 22
    fi
    # A counter, never reused, as GitHub's ids are not after a delete.
    id=$(( $(cat "$STUB_DIR/next-id" 2>/dev/null || echo 100) + 1 ))
    echo "$id" > "$STUB_DIR/next-id"
    echo "$id $name uploaded $label" >> "$STUB_DIR/assets"
    if [ -n "${STUB_CORRUPT:-}" ]; then echo corrupt > "$STUB_DIR/asset-$id"; else cp "$data" "$STUB_DIR/asset-$id"; fi
    if [ -n "${STUB_UPLOAD_REPLY:-}" ]; then
      printf '%s' "$STUB_UPLOAD_REPLY" > "$out"
    else
      jq -n --argjson id "$id" --arg name "$name" '{id: $id, name: $name, state: "uploaded"}' > "$out"
    fi
""")


@pytest.fixture
def stubs(tmp_path):
    for name, body in (("gh", GH), ("curl", CURL)):
        path = tmp_path / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "assets").write_text("")
    return tmp_path


def script(relative, name=None):
    document = yaml.safe_load((ROOT / relative).read_text())
    if "runs" in document:
        steps = document["runs"]["steps"]
    else:
        (job,) = document["jobs"].values()
        steps = job["steps"]
    (found,) = [s for s in steps if "run" in s and (name is None or s.get("name") == name)]
    return found["run"]


def run(relative, stubs, **env):
    full = {
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "STUB_DIR": str(stubs),
        "RUNNER_TEMP": str(stubs),
        "GITHUB_OUTPUT": str(stubs / "output"),
        "GITHUB_SHA": "abc123",
        "REPO": "L337-org/thing",
        "GH_TOKEN": "token",
        **{k: str(v) for k, v in env.items()},
    }
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script(relative)],
        env=full, capture_output=True, text=True, timeout=30, cwd=stubs,
    )
    calls = (stubs / "calls").read_text().splitlines() if (stubs / "calls").exists() else []
    return result, calls


PREFLIGHT = "actions/release-preflight/action.yml"


def preflight(stubs, **env):
    base = {
        "EVENT": "release", "OWNER": "L337-org", "TAG": "v1.2.3", "RELEASE_ID": "7",
        "VERSION": "1.2.3", "PREFIX": "v",
    }
    return run(PREFLIGHT, stubs, **{**base, **env})


def outputs(stubs):
    lines = (stubs / "output").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


def test_a_release_tagged_with_the_declared_version_passes(stubs):
    result, calls = preflight(stubs)
    assert result.returncode == 0, result.stderr
    assert "release-preflight: releasing 1.2.3, tagged v1.2.3, from abc123" in result.stdout
    # A major version above 0 does not ask whether it is a pre-release.
    assert calls == []
    assert outputs(stubs) == {
        "stage": "", "stage-number": "", "debian-version": "1.2.3", "pep440-version": "1.2.3",
    }


def test_every_output_the_step_writes_is_declared_by_the_action():
    document = yaml.safe_load((ROOT / PREFLIGHT).read_text())
    declared = {name: spec["value"] for name, spec in document["outputs"].items()}
    assert declared == {
        name: f"${{{{ steps.check.outputs.{name} }}}}"
        for name in ("stage", "stage-number", "debian-version", "pep440-version")
    }
    (step,) = [s for s in document["runs"]["steps"] if "run" in s]
    assert step["id"] == "check"
    for name in declared:
        assert f'echo "{name}=' in step["run"]


@pytest.mark.parametrize(
    "tag, version, prefix, stage, number, debian, pep440",
    [
        ("v8.0.0-alpha1", "8.0.0", "v", "alpha", "1", "8.0.0~alpha1", "8.0.0a1"),
        ("v8.0.0-beta2", "8.0.0", "v", "beta", "2", "8.0.0~beta2", "8.0.0b2"),
        ("v8.0.0-rc1", "8.0.0", "v", "rc", "1", "8.0.0~rc1", "8.0.0rc1"),
        ("v8.0.0-rc10", "8.0.0", "v", "rc", "10", "8.0.0~rc10", "8.0.0rc10"),
        ("6.2-rc3", "6.2", "", "rc", "3", "6.2~rc3", "6.2rc3"),
        # A 0.x project shows its stage in the version, but a suffix on one is not refused.
        ("v0.4.0-beta1", "0.4.0", "v", "beta", "1", "0.4.0~beta1", "0.4.0b1"),
    ],
)
def test_a_pre_release_tag_names_its_stage_in_each_form(
    stubs, tag, version, prefix, stage, number, debian, pep440
):
    result, calls = preflight(stubs, TAG=tag, VERSION=version, PREFIX=prefix, STUB_PRERELEASE="true")
    assert result.returncode == 0, result.stderr
    assert calls == ["gh api repos/L337-org/thing/releases/7 --jq .prerelease"]
    assert outputs(stubs) == {
        "stage": stage, "stage-number": number, "debian-version": debian, "pep440-version": pep440,
    }
    assert (
        f"release-preflight: releasing {version} {stage} {number}, as {debian} for Debian and "
        f"{pep440} for Python, tagged {tag}, from abc123"
    ) in result.stdout


def test_a_pre_release_tag_on_a_release_not_marked_pre_release_is_refused(stubs):
    result, _ = preflight(stubs, TAG="v8.0.0-rc1", VERSION="8.0.0", STUB_PRERELEASE="false")
    assert result.returncode == 1
    assert (
        "the tag 'v8.0.0-rc1' names a pre-release, rc 1 of 8.0.0, so its release must be marked "
        "as a pre-release; edit release 7, tick pre-release, and re-run this workflow"
    ) in result.stderr
    assert not (stubs / "output").exists()


def test_a_pre_release_tag_whose_release_cannot_be_read_fails_saying_so(stubs):
    result, _ = preflight(stubs, TAG="v8.0.0-rc1", VERSION="8.0.0", STUB_GH_EXIT=1)
    assert result.returncode == 1
    assert "could not read release 7 of L337-org/thing to see whether it is marked pre-release" in result.stderr


def test_a_full_release_marked_pre_release_is_not_refused(stubs):
    # A tag with no stage is not checked against the flag above 0.x.
    result, calls = preflight(stubs, STUB_PRERELEASE="true")
    assert result.returncode == 0, result.stderr
    assert calls == []


@pytest.mark.parametrize(
    "tag",
    [
        "v8.0.0-rc0", "v8.0.0-rc01", "v8.0.0-rc", "v8.0.0-pre1", "v8.0.0-RC1", "v8.0.0rc1",
        "v8.0.0-rc1.1", "v8.0.0-rc1-rc2", "v8.0.1-rc1", "8.0.0-rc1", "v8.0.0-mvp1", "v8.0.0-",
        # A stage alone, with nothing before it to match the version.
        "rc1",
    ],
)
def test_a_suffix_that_is_not_a_stage_and_number_is_refused(stubs, tag):
    result, calls = preflight(stubs, TAG=tag, VERSION="8.0.0", STUB_PRERELEASE="true")
    assert result.returncode == 1
    assert (
        f"the release's tag is '{tag}', but the repository declares 8.0.0, so the tag must be "
        "'v8.0.0', or for a pre-release 'v8.0.0-' followed by alpha, beta or rc and a number "
        "from 1, as in 'v8.0.0-rc1'"
    ) in result.stderr
    # Refused on the tag alone, before the release is read.
    assert calls == []


def test_the_prefix_and_version_are_matched_as_text_not_as_a_pattern(stubs):
    # In a shell pattern * and ? match anything, so an unquoted match would accept this tag.
    result, _ = preflight(stubs, TAG="v1x2x3-rc1", VERSION="1?2?3", STUB_PRERELEASE="true")
    assert result.returncode == 1
    assert "so the tag must be 'v1?2?3'" in result.stderr


def test_the_prefix_defaults_to_v_and_an_empty_one_is_held_by_the_probe():
    # A repository with bare tags passes tag-prefix: '', which works only because an input given
    # as empty overrides its default: the input-defaults premerge job holds that on GitHub.
    document = yaml.safe_load((ROOT / PREFLIGHT).read_text())
    assert document["inputs"]["tag-prefix"]["default"] == "v"
    probe = yaml.safe_load((ROOT / ".github" / "actions" / "input-default-probe" / "action.yml").read_text())
    assert probe["inputs"]["value"]["default"] == "v"
    premerge = yaml.safe_load((ROOT / ".github" / "workflows" / "premerge.yaml").read_text())
    steps = premerge["jobs"]["input-defaults"]["steps"]
    assert {"value": "", "expected": ""} in [s.get("with") for s in steps]


def test_a_two_part_version_with_no_prefix_passes(stubs):
    result, _ = preflight(stubs, TAG="6.2", VERSION="6.2", PREFIX="")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "env, message",
    [
        ({"EVENT": "push"}, "checks a release, but this run was started by 'push'"),
        ({"OWNER": "someone"}, "published from repository owner 'someone', not L337-org"),
        ({"VERSION": ""}, "the version input is empty"),
        ({"TAG": "1.2.3"}, "the release's tag is '1.2.3', but the repository declares 1.2.3, so the tag must be 'v1.2.3'"),
        ({"TAG": "v6.2.0", "VERSION": "6.2"}, "so the tag must be 'v6.2'"),
    ],
)
def test_preflight_refuses_naming_why(stubs, env, message):
    result, _ = preflight(stubs, **env)
    assert result.returncode == 1
    assert message in result.stderr


def test_a_major_version_of_0_must_be_a_pre_release(stubs):
    result, calls = preflight(stubs, TAG="v0.4.0", VERSION="0.4.0", STUB_PRERELEASE="false")
    assert result.returncode == 1
    assert (
        "0.4.0 has a major version of 0, so its release must be marked as a pre-release; edit "
        "release 7, tick pre-release, and re-run this workflow"
    ) in result.stderr
    assert calls == ["gh api repos/L337-org/thing/releases/7 --jq .prerelease"]
    result, _ = preflight(stubs, TAG="v0.4.0", VERSION="0.4.0", STUB_PRERELEASE="true")
    assert result.returncode == 0, result.stderr


def test_a_release_that_cannot_be_read_fails_saying_so(stubs):
    result, _ = preflight(stubs, TAG="v0.4.0", VERSION="0.4.0", STUB_GH_EXIT=1)
    assert result.returncode == 1
    assert "could not read release 7 of L337-org/thing to see whether it is marked pre-release" in result.stderr


ATTACH = "actions/release-attach/action.yml"


def built(stubs, name, content):
    (stubs / name).write_bytes(content)
    return name


def attach(stubs, files, **env):
    return run(ATTACH, stubs, FILES=files, RELEASE_ID="7", **env)


def served(stubs):
    lines = (stubs / "assets").read_text().splitlines()
    return {line.split()[1]: (stubs / f"asset-{line.split()[0]}").read_bytes() for line in lines}


def test_each_file_is_attached_and_checked(stubs):
    built(stubs, "x_1.0_amd64.deb", b"amd")
    built(stubs, "x_1.0_arm64.deb", b"arm")
    result, calls = attach(stubs, "x_1.0_amd64.deb\nx_1.0_arm64.deb\n")
    assert result.returncode == 0, result.stderr
    assert served(stubs) == {"x_1.0_amd64.deb": b"amd", "x_1.0_arm64.deb": b"arm"}
    assert "release-attach: x_1.0_amd64.deb served as built" in result.stdout
    assert "Content-Type: application/vnd.debian.binary-package" in (stubs / "curl.headers").read_text()
    # The token is in a header, never in the URL or on gh's command line.
    assert not any("token" in call for call in calls)


def test_a_glob_attaches_what_it_matches_and_one_matching_nothing_is_named(stubs):
    (stubs / "dist").mkdir()
    (stubs / "dist" / "a.deb").write_bytes(b"a")
    (stubs / "dist" / "b.deb").write_bytes(b"b")
    result, _ = attach(stubs, "dist/*.deb")
    assert result.returncode == 0, result.stderr
    assert served(stubs) == {"a.deb": b"a", "b.deb": b"b"}
    result, _ = attach(stubs, "dist/*.rpm")
    assert result.returncode == 1
    assert "dist/\\*.rpm does not exist, so nothing is attached" in result.stderr


def test_a_name_url_syntax_would_split_reaches_github_whole(stubs):
    built(stubs, "a&b#1%.deb", b"x")
    result, calls = attach(stubs, "a&b#1%.deb")
    assert result.returncode == 0, result.stderr
    assert "upload a%26b%231%25.deb" in calls
    assert served(stubs) == {"a&b#1%.deb": b"x"}


def test_an_identical_file_already_attached_is_left_as_it_is(stubs):
    built(stubs, "x.deb", b"same")
    (stubs / "assets").write_text("5 x.deb uploaded\n")
    (stubs / "asset-5").write_bytes(b"same")
    result, calls = attach(stubs, "x.deb")
    assert result.returncode == 0, result.stderr
    assert "x.deb is already attached and identical; left as it is" in result.stdout
    assert not any(call.startswith("upload") for call in calls)


def test_a_different_file_left_by_an_earlier_run_is_replaced(stubs):
    built(stubs, "x.deb", b"new")
    (stubs / "assets").write_text("5 x.deb uploaded\n")
    (stubs / "asset-5").write_bytes(b"old")
    result, calls = attach(stubs, "x.deb")
    assert result.returncode == 0, result.stderr
    assert "::warning::release-attach: x.deb is already attached and differs from this build" in result.stdout
    assert "gh api --method DELETE repos/L337-org/thing/releases/assets/5" in calls
    assert served(stubs) == {"x.deb": b"new"}


def test_an_unfinished_upload_is_replaced(stubs):
    built(stubs, "x.deb", b"new")
    (stubs / "assets").write_text("5 x.deb starter\n")
    result, _ = attach(stubs, "x.deb")
    assert result.returncode == 0, result.stderr
    assert "an upload that never finished (starter), left by an earlier run; replacing it" in result.stdout
    assert served(stubs) == {"x.deb": b"new"}


def test_a_missing_file_attaches_nothing(stubs):
    built(stubs, "x.deb", b"x")
    result, calls = attach(stubs, "x.deb y.deb")
    assert result.returncode == 1
    assert "y.deb does not exist, so nothing is attached" in result.stderr
    assert calls == []


def test_a_refused_upload_fails_with_githubs_answer(stubs):
    built(stubs, "x.deb", b"x")
    result, _ = attach(stubs, "x.deb", STUB_CURL_FAIL='{"message":"Validation Failed"}')
    assert result.returncode == 1
    assert 'uploading x.deb to release 7 failed; GitHub said: {"message":"Validation Failed"}' in result.stderr


def test_a_release_serving_something_else_fails(stubs):
    built(stubs, "x.deb", b"x")
    result, _ = attach(stubs, "x.deb", STUB_CORRUPT="1")
    assert result.returncode == 1
    assert "release 7 serves a x.deb that differs from the one built" in result.stderr


def test_a_name_github_renames_is_found_checked_and_found_again_on_a_re_run(stubs):
    built(stubs, "x_1.0~rc1_all.deb", b"x")
    result, _ = attach(stubs, "x_1.0~rc1_all.deb")
    assert result.returncode == 0, result.stderr
    assert served(stubs) == {"x_1.0.rc1_all.deb": b"x"}
    assert "release-attach: x_1.0~rc1_all.deb (served as x_1.0.rc1_all.deb) served as built" in result.stdout
    assert "::warning::" not in result.stdout
    result, calls = attach(stubs, "x_1.0~rc1_all.deb")
    assert result.returncode == 0, result.stderr
    assert "x_1.0~rc1_all.deb (served as x_1.0.rc1_all.deb) is already attached and identical; left as it is" in result.stdout
    assert calls.count("upload x_1.0~rc1_all.deb") == 1


def test_a_renaming_not_predicted_is_checked_and_warned_about(stubs):
    built(stubs, "x+1.deb", b"x")
    result, _ = attach(stubs, "x+1.deb", STUB_SERVED_NAME="x.1.deb")
    assert result.returncode == 0, result.stderr
    assert "::warning::release-attach: GitHub serves x+1.deb as x.1.deb, not x+1.deb" in result.stdout
    assert "release-attach: x+1.deb (served as x.1.deb) served as built" in result.stdout


def test_two_files_github_would_serve_under_one_name_attach_nothing(stubs):
    built(stubs, "x_1.0~rc1.deb", b"a")
    built(stubs, "x_1.0.rc1.deb", b"b")
    result, calls = attach(stubs, "x_1.0~rc1.deb x_1.0.rc1.deb")
    assert result.returncode == 1
    assert "two files would both be served as x_1.0.rc1.deb, so nothing is attached" in result.stderr
    assert calls == []


def test_a_reply_naming_no_asset_fails_saying_what_github_said(stubs):
    built(stubs, "x.deb", b"x")
    result, _ = attach(stubs, "x.deb", STUB_UPLOAD_REPLY='{"oops":1}')
    assert result.returncode == 1
    assert 'GitHub accepted x.deb for release 7 but its reply names no asset' in result.stderr
    assert '{"oops":1}' in result.stderr


@pytest.mark.parametrize(
    "files, release, message",
    [(" \n", "7", "the files input names no file"), ("x.deb", "", "no release to attach to")],
)
def test_attach_refuses_what_it_cannot_do(stubs, files, release, message):
    built(stubs, "x.deb", b"x")
    result, _ = run(ATTACH, stubs, FILES=files, RELEASE_ID=release)
    assert result.returncode == 1
    assert message in result.stderr


def test_a_cancelled_release_fails_naming_the_job(stubs):
    result, _ = run(".github/workflows/release-cancelled.yaml", stubs, JOB="build-and-release")
    assert result.returncode == 1
    assert "The build-and-release job ended as cancelled" in result.stderr


def test_a_file_missing_after_upload_fails_listing_what_the_release_serves(stubs):
    built(stubs, "x.deb", b"x")
    result, _ = attach(stubs, "x.deb", STUB_UPLOAD_REPLY='{"name":"z.deb"}')
    assert result.returncode == 1
    assert (
        "release 7 does not serve x.deb (served as z.deb) after attaching it; it serves: x.deb (uploaded)"
        in result.stderr
    )


def labels(stubs):
    return {line.split()[1]: line.split()[3] for line in (stubs / "assets").read_text().splitlines()}


def test_each_file_is_labelled_with_its_built_name(stubs):
    built(stubs, "x_1.0~rc1_all.deb", b"x")
    built(stubs, "a&b#1%.deb", b"y")
    result, _ = attach(stubs, "x_1.0~rc1_all.deb a&b#1%.deb")
    assert result.returncode == 0, result.stderr
    assert labels(stubs) == {"x_1.0.rc1_all.deb": "x_1.0~rc1_all.deb", "a&b#1%.deb": "a&b#1%.deb"}


def test_a_re_run_finds_a_file_by_its_label_whatever_github_renamed_it_to(stubs):
    built(stubs, "x+1.deb", b"x")
    result, _ = attach(stubs, "x+1.deb", STUB_SERVED_NAME="x.1.deb")
    assert result.returncode == 0, result.stderr
    result, calls = attach(stubs, "x+1.deb", STUB_SERVED_NAME="x.1.deb")
    assert result.returncode == 0, result.stderr
    assert "x+1.deb (served as x.1.deb) is already attached and identical; left as it is" in result.stdout
    assert calls.count("upload x%2B1.deb") == 1


def test_a_file_from_before_labels_is_found_by_its_predicted_name(stubs):
    built(stubs, "x_1.0~rc1.deb", b"same")
    (stubs / "assets").write_text("5 x_1.0.rc1.deb uploaded\n")
    (stubs / "asset-5").write_bytes(b"same")
    result, calls = attach(stubs, "x_1.0~rc1.deb")
    assert result.returncode == 0, result.stderr
    assert "is already attached and identical; left as it is" in result.stdout
    assert not any(call.startswith("upload") for call in calls)


def test_a_labelled_file_is_not_mistaken_for_another_by_its_served_name(stubs):
    # Served as x.deb but labelled as another file: not this one's earlier upload.
    built(stubs, "x.deb", b"new")
    (stubs / "assets").write_text("5 x.deb uploaded other.deb\n")
    (stubs / "asset-5").write_bytes(b"old")
    result, calls = attach(stubs, "x.deb", STUB_CURL_FAIL='{"message":"already_exists"}')
    assert result.returncode == 1
    assert "gh api --method DELETE repos/L337-org/thing/releases/assets/5" not in calls
