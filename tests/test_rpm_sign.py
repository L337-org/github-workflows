"""Behaviour of the rpm-sign action, with real keys and stand-ins for rpm.

The step's script is read out of the action file and run under bash as GitHub runs a step.  gpg
is the real one, with throwaway keys, because what the action refuses depends on how gpg
describes a key.  `rpmsign` and `rpmkeys` are stand-ins, so the tests run where rpm is not
installed, and can make rpm fail or leave a package unsigned.  The premerge job of the same name
signs a real package and installs it on each supported distribution.
"""

import base64
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
ACTION = yaml.safe_load((ROOT / "actions/rpm-sign/action.yml").read_text())

RPMSIGN = """\
#!/usr/bin/env bash
printf '%s\\n' "$@" > "$STUB_DIR/rpmsign.args"
if [ -n "${STUB_SIGN_FAIL:-}" ]; then echo "$STUB_SIGN_FAIL" >&2; exit 1; fi
"""

RPMKEYS = """\
#!/usr/bin/env bash
case "$*" in
  *--import*) cp "${@: -1}" "$STUB_DIR/imported.asc" ;;
  *) echo "${@: -1}: ${STUB_CHECKSIG:-digests signatures OK}"; exit "${STUB_CHECKSIG_EXIT:-0}" ;;
esac
"""


def gpg(home, *args):
    return subprocess.run(
        ["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "", *args],
        env={**os.environ, "GNUPGHOME": home}, capture_output=True, check=True, timeout=60,
    ).stdout


@pytest.fixture(scope="module")
def key():
    """A key shaped like the real one: its main key certifies, and a subkey signs."""
    # Not pytest's directory, whose length can pass the limit on an agent socket's path.
    home = tempfile.mkdtemp(prefix="rs")
    try:
        gpg(home, "--quick-gen-key", "Test key", "ed25519", "cert", "never")
        listing = gpg(home, "--with-colons", "--list-keys").decode().splitlines()
        fingerprint = next(line.split(":")[9] for line in listing if line.startswith("fpr"))
        gpg(home, "--quick-add-key", fingerprint, "ed25519", "sign", "never")
        # Re-protected in a copy of the keyring, so the key above keeps having no passphrase.
        other = tempfile.mkdtemp(prefix="rs")
        try:
            subprocess.run(
                ["gpg", "--batch", "--import"], input=gpg(home, "--export-secret-keys", fingerprint),
                env={**os.environ, "GNUPGHOME": other}, capture_output=True, check=True, timeout=60,
            )
            subprocess.run(
                ["gpg", "--no-tty", "--pinentry-mode", "loopback", "--command-fd", "0", "--status-fd", "1",
                 "--change-passphrase", fingerprint],
                input=b"secret\nsecret\n", env={**os.environ, "GNUPGHOME": other},
                capture_output=True, check=True, timeout=60,
            )
            protected = subprocess.run(
                ["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "secret",
                 "--export-secret-subkeys", fingerprint],
                env={**os.environ, "GNUPGHOME": other}, capture_output=True, check=True, timeout=60,
            ).stdout
        finally:
            subprocess.run(["gpgconf", "--kill", "all"], env={**os.environ, "GNUPGHOME": other}, timeout=30)
            shutil.rmtree(other)
        yield {
            "fingerprint": fingerprint,
            "subkey": base64.b64encode(gpg(home, "--export-secret-subkeys", fingerprint)).decode(),
            "protected": base64.b64encode(protected).decode(),
            "whole": base64.b64encode(gpg(home, "--export-secret-keys", fingerprint)).decode(),
        }
    finally:
        subprocess.run(["gpgconf", "--kill", "all"], env={**os.environ, "GNUPGHOME": home}, timeout=30)
        shutil.rmtree(home)


@pytest.fixture
def stubs(tmp_path):
    (tmp_path / "bin").mkdir()
    for name, body in (("rpmsign", RPMSIGN), ("rpmkeys", RPMKEYS)):
        path = tmp_path / "bin" / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "dist").mkdir()
    for name in ("a-1.rpm", "b-1.rpm"):
        (tmp_path / "dist" / name).write_text(name)
    return tmp_path


def sign(stubs, key, **env):
    temp = tempfile.mkdtemp(prefix="rt")
    (step,) = ACTION["runs"]["steps"]
    try:
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
            env={
                "PATH": f"{stubs / 'bin'}:{os.environ['PATH']}", "HOME": os.environ["HOME"],
                "STUB_DIR": str(stubs), "RUNNER_TEMP": temp, "LC_ALL": "C",
                "FILES": "dist/*.rpm", "KEY": key["subkey"], "FINGERPRINT": key["fingerprint"],
                **env,
            },
            capture_output=True, text=True, timeout=60, cwd=stubs,
        )
        assert os.listdir(temp) == [], "the imported key was left on the runner"
        return result
    finally:
        shutil.rmtree(temp)


def refused(stubs, result, *said):
    assert result.returncode == 1
    assert result.stderr.startswith("::error::rpm-sign: "), result.stderr
    for text in said:
        assert text in result.stderr
    return not (stubs / "rpmsign.args").exists()


def test_every_package_is_signed_and_checked_against_the_key(stubs, key):
    result = sign(stubs, key)
    assert result.returncode == 0, result.stderr
    args = (stubs / "rpmsign.args").read_text().splitlines()
    assert args[-3:] == ["--addsign", "dist/a-1.rpm", "dist/b-1.rpm"]
    assert f"_gpg_name {key['fingerprint']}" in args
    assert f"__gpg {shutil.which('gpg')}" in args
    for name in ("a-1.rpm", "b-1.rpm"):
        assert f"{name} is signed and verifies" in result.stdout
    assert "PUBLIC KEY" in (stubs / "imported.asc").read_text()


def test_the_default_fingerprint_is_a_whole_one():
    default = ACTION["inputs"]["fingerprint"]["default"]
    assert len(default) == 40 and set(default) <= set("0123456789ABCDEF")


def test_an_empty_key_says_the_environment_may_be_missing(stubs, key):
    assert refused(stubs, sign(stubs, key, KEY=""), "key input is empty", "environment")


def test_a_key_that_is_not_one_is_refused_without_being_quoted(stubs, key):
    junk = base64.b64encode(b"not a key at all").decode()
    result = sign(stubs, key, KEY=junk)
    assert refused(stubs, result, "could not be imported")
    assert junk not in result.stderr + result.stdout


def test_another_key_is_refused_naming_both(stubs, key):
    assert refused(stubs, sign(stubs, key, FINGERPRINT="A" * 40), key["fingerprint"], "A" * 40)


def test_a_key_with_a_passphrase_is_refused_saying_so(stubs, key):
    assert refused(stubs, sign(stubs, key, KEY=key["protected"]), "no passphrase")


def test_the_main_keys_secret_half_is_refused(stubs, key):
    assert refused(stubs, sign(stubs, key, KEY=key["whole"]), "must stay offline", "leaked")


@pytest.mark.parametrize("files", ["dist/c-*.rpm", "dist/a-1.rpm dist/gone.rpm"])
def test_a_missing_package_signs_nothing(stubs, key, files):
    assert refused(stubs, sign(stubs, key, FILES=files), "does not exist")


def test_no_files_named_is_refused(stubs, key):
    assert refused(stubs, sign(stubs, key, FILES=" \n"), "names no file")


def test_a_signing_failure_carries_what_rpmsign_said(stubs, key):
    refused(stubs, sign(stubs, key, STUB_SIGN_FAIL="gpg exec failed"), "gpg exec failed")


def test_a_package_left_unsigned_fails_though_rpm_calls_it_good(stubs, key):
    refused(stubs, sign(stubs, key, STUB_CHECKSIG="digests OK"), "a-1.rpm carries no signature")


def test_a_signature_that_does_not_verify_fails(stubs, key):
    result = sign(stubs, key, STUB_CHECKSIG="digests SIGNATURES NOT OK", STUB_CHECKSIG_EXIT="1")
    refused(stubs, result, "a-1.rpm does not verify", "SIGNATURES NOT OK")
