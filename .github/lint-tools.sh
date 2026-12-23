#!/usr/bin/env bash
# The linters test.yml's python-lint job runs: shellcheck (every *.sh, and every workflow's run: blocks through
# actionlint), actionlint and zizmor (the workflows), for Linux x86-64. Each is a pinned
# release file, checked by its SHA-256 before it is unpacked (the same hash as the release's own digest on GitHub).
# To move one: change its version and hash here (gh release download -R <repo> <tag> -p <file>; sha256sum <file>).
#
#     bash .github/lint-tools.sh <folder>      (then put <folder> on PATH)
set -euo pipefail
dir=$1
mkdir -p "$dir"
cd "$dir"

fetch() {  # <url> <sha256>
  local file=${1##*/}
  curl -fsSL --proto '=https' --proto-redir '=https' --retry 3 -o "$file" "$1"
  echo "$2  $file" | sha256sum --check --quiet --strict -
}

fetch https://github.com/koalaman/shellcheck/releases/download/v0.12.0/shellcheck-v0.12.0.linux.x86_64.tar.xz \
  28827970d4166f58329182a0593f506ea54b40e34f18414ff43392baff9dc754
tar -xJf shellcheck-v0.12.0.linux.x86_64.tar.xz --strip-components=1 shellcheck-v0.12.0/shellcheck

fetch https://github.com/rhysd/actionlint/releases/download/v1.7.12/actionlint_1.7.12_linux_amd64.tar.gz \
  8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
tar -xzf actionlint_1.7.12_linux_amd64.tar.gz actionlint

fetch https://github.com/zizmorcore/zizmor/releases/download/v1.33.1/zizmor-x86_64-unknown-linux-gnu.tar.gz \
  3e6a301c7a820a2501915f5a9de8c0486da82bdec7965f068477538a98743d43
tar -xzf zizmor-x86_64-unknown-linux-gnu.tar.gz zizmor

./shellcheck --version | sed -n 2p
echo "actionlint $(./actionlint --version | head -n 1)"
./zizmor --version
