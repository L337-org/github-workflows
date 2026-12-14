#!/usr/bin/env bash
#
# Moves this repository's major-version tag, such as v2, to a published release of that major
# version, such as v2.1.1, on origin.  Run it after publishing the release.
#
# Usage: scripts/move-major-tag.sh [<release-tag>]
#
# With no tag, it fetches origin's tags and uses the latest release among the tags it then has,
# local ones included: the highest vN.N or vN.N.N.  So only that release's major tag is moved;
# any other is moved only by naming its release.  It fails on a tag that is not vN.N or vN.N.N,
# on a release that is not published, and on anything it does not recognise, rather than
# guessing: the manual steps are in the README.  It asks before pushing, and pushes only on y.
#
# Needs git, and gh signed in to read the repository's releases.

set -euo pipefail

readonly REMOTE=origin
readonly RELEASE_RE='^v([0-9]+)\.[0-9]+(\.[0-9]+)?$'
readonly MAJOR_RE='^v[0-9]+$'

die() {
  printf 'move-major-tag: %s\n' "$*" >&2
  exit 1
}

usage() {
  sed -n '/^# Moves/,/^# Needs/s/^# \{0,1\}//p' "$0"
}

# The commit a tag points at, peeled through an annotated tag, or nothing if there is no such tag.
commit_of() {
  git rev-parse -q --verify "refs/tags/$1^{commit}" 2>/dev/null || true
}

# The release tags at a commit, for saying what a major tag points at now.
releases_at() {
  local tag found=""
  while IFS= read -r tag; do
    if [[ $tag =~ $RELEASE_RE ]]; then
      found="${found:+$found, }$tag"
    fi
  done < <(git tag --points-at "$1")
  printf '%s' "${found:-no release tag}"
}

# Prints the latest release tag: the highest vN.N or vN.N.N by version.  Fails on a tag that is
# neither a release nor a major tag, and when there is no release tag at all.
latest_release() {
  local tag latest="" unrecognised=""
  while IFS= read -r tag; do
    if [[ $tag =~ $RELEASE_RE ]]; then
      # Sorted highest first.
      : "${latest:=$tag}"
    elif [[ ! $tag =~ $MAJOR_RE ]]; then
      unrecognised="$unrecognised $tag"
    fi
  done < <(git tag --list --sort=-version:refname)

  if [[ -n $unrecognised ]]; then
    die "tags that are neither a release (vN.N or vN.N.N) nor a major tag (vN):$unrecognised." \
      "Name the release tag to use: $0 <release-tag>"
  fi
  [[ -n $latest ]] || die "no release tag (vN.N or vN.N.N) on $REMOTE"
  printf '%s' "$latest"
}

main() {
  case "${1:-}" in
    -h|--help) usage; exit 0 ;;
  esac
  (( $# <= 1 )) || die "expected at most one argument, the release tag; got $#: $*"
  git rev-parse --git-dir >/dev/null 2>&1 || die "not inside a git repository: $PWD"
  command -v gh >/dev/null || die "gh is not installed; it is needed to check the release is published"

  # Forced, because a major tag moved since the last fetch would otherwise be refused locally as
  # a clobber and left stale, and the comparison below would be made against the old commit.
  echo "Fetching tags from $REMOTE..."
  git fetch --force --tags "$REMOTE" || die "could not fetch tags from $REMOTE"

  local tag="${1:-}"
  if [[ -z $tag ]]; then
    tag=$(latest_release)
  elif [[ ! $tag =~ $RELEASE_RE ]]; then
    die "'$tag' is not a release tag of the form vN.N or vN.N.N"
  fi

  local commit major old_object old_commit
  commit=$(commit_of "$tag")
  [[ -n $commit ]] || die "there is no tag '$tag' on $REMOTE or locally"
  major="${tag%%.*}"
  old_commit=$(commit_of "$major")
  if [[ $old_commit == "$commit" ]]; then
    echo "Nothing to do: $major already points at $tag (${commit:0:7})."
    exit 0
  fi

  local repo is_draft
  repo=$(gh repo view "$(git remote get-url "$REMOTE")" --json nameWithOwner -q .nameWithOwner) \
    || die "could not find the GitHub repository for $REMOTE with gh"
  is_draft=$(gh release view "$tag" --repo "$repo" --json isDraft -q .isDraft) \
    || die "could not find a release for '$tag' in $repo; publish it before moving $major"
  [[ $is_draft == false ]] || die "the release for '$tag' in $repo is a draft; publish it before moving $major"

  if [[ -n $old_commit ]]; then
    old_object=$(git rev-parse "refs/tags/$major")
    printf 'Move %s on %s from %s (%s) to %s (%s)? [y/N] ' "$major" "$REMOTE" \
      "${old_commit:0:7}" "$(releases_at "$old_commit")" "${commit:0:7}" "$tag"
  else
    # An empty expected value makes the push fail if the tag appeared on origin meanwhile.
    old_object=""
    printf 'Create %s on %s at %s (%s)? [y/N] ' "$major" "$REMOTE" "${commit:0:7}" "$tag"
  fi
  local answer=""
  read -r answer || true
  if [[ $answer != y && $answer != Y ]]; then
    echo "Not changed."
    exit 1
  fi

  # Tagged as the README's manual steps tag it, `git tag -f`, so the user's git config applies:
  # with tag.gpgSign set, the tag is annotated and signed.
  # The message is given so that git does not open an editor.
  git tag --force -m "Move $major to $tag" "$major" "$tag" >/dev/null \
    || die "could not tag $major at $tag locally; nothing was pushed"

  # The lease refuses the push if the major tag on origin changed since the fetch, so a release
  # moved by someone else in the meantime is not silently overwritten.  A refused push puts the
  # local tag back as the fetch left it.
  if ! git push --force-with-lease="refs/tags/$major:$old_object" "$REMOTE" "refs/tags/$major"; then
    if [[ -n $old_object ]]; then
      git update-ref "refs/tags/$major" "$old_object"
    else
      git update-ref -d "refs/tags/$major"
    fi
    die "could not push $major to $REMOTE; the local $major is back where it was"
  fi

  local pushed new_object
  new_object=$(git rev-parse "refs/tags/$major")
  pushed=$(git ls-remote "$REMOTE" "refs/tags/$major") || die "could not read $major back from $REMOTE"
  [[ ${pushed%%[[:space:]]*} == "$new_object" ]] \
    || die "pushed $major, but $REMOTE now has it as '${pushed%%[[:space:]]*}', not $new_object"
  echo "$major now points at $tag (${commit:0:7}) on $REMOTE."
}

main "$@"
