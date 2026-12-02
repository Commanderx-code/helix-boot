#!/usr/bin/env bash
# Download the verified Helix Boot Linux installer on first use and run it.
set -Eeuo pipefail

fail() { printf '%s\n' "$*" >&2; exit 1; }

if [[ ${1:-} == --help || ${1:-} == -h ]]; then
  printf '%s\n' 'Usage: bash bootstrap.sh [HelixBoot.sh arguments]' \
    'Downloads and verifies the official Helix Boot Linux installer the first time.'
  exit 0
fi
((EUID != 0)) || fail 'Run this as your normal user. Helix Boot asks for sudo when it needs it.'

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if [[ -f $here/HelixBoot.sh ]]; then
  exec bash "$here/HelixBoot.sh" "$@"
fi

# The Files page build can point this launcher at its own versioned release.
site_release=''
directory=${XDG_DATA_HOME:-$HOME/.local/share}/helix-boot/installer
[[ -z $site_release ]] || directory+="/${site_release##*/}"
program=$directory/HelixBoot.sh
if [[ ! -f $program ]]; then
  for command in curl sha256sum awk; do
    command -v "$command" >/dev/null || fail "Install $command to download Helix Boot."
  done
  curl_https=(curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --retry 3)
  release=$site_release
  if [[ -z $release ]]; then
    repo=https://github.com/Commanderx-code/helix-boot/releases
    latest=$("${curl_https[@]}" --head --output /dev/null --write-out '%{url_effective}' "$repo/latest")
    tag=${latest#"$repo/tag/"}
    [[ $latest == "$repo/tag/$tag" && $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail 'Could not find the latest Helix Boot release.'
    release=$repo/download/$tag
  fi

  mkdir -p -- "$directory"
  staged=$(mktemp -d -- "$directory/.download.XXXXXX")
  trap 'rm -f -- "$staged/HelixBoot.sh" "$staged/SHA256SUMS"; rmdir -- "$staged"' EXIT
  printf 'Downloading Helix Boot %s…\n' "${release##*/}" >&2
  "${curl_https[@]}" --output "$staged/SHA256SUMS" "$release/SHA256SUMS"
  "${curl_https[@]}" --output "$staged/HelixBoot.sh" "$release/HelixBoot.sh"
  expected=$(awk '$2 == "HelixBoot.sh" || $2 == "*HelixBoot.sh" {print $1}' "$staged/SHA256SUMS")
  [[ $expected =~ ^[0-9a-fA-F]{64}$ ]] || fail 'The release does not list a SHA-256 for HelixBoot.sh.'
  read -r actual _ < <(sha256sum "$staged/HelixBoot.sh")
  [[ $actual == "${expected,,}" ]] || fail 'The installer download failed its SHA-256 check.'
  chmod 0755 -- "$staged/HelixBoot.sh"
  mv -T -- "$staged/HelixBoot.sh" "$program"
  unlink "$staged/SHA256SUMS"
  rmdir -- "$staged"
  trap - EXIT
fi

exec bash "$program" "$@"
