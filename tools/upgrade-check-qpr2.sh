#!/usr/bin/env bash
# Retain the Android 16 results alongside the independent Android 17 QPR2 run.
set -euo pipefail
bash tools/check-emulator-sdk.sh 37.2 qpr2-emulator-sdk.txt || { rm -f release-output/upgrade-check.txt; exit 2; }
test -f upgrade-results/stable/result.txt
test -f upgrade-results/oldest/result.txt
grep -q '^PASS:' release-output/upgrade-check.txt
stash=$(mktemp -d)
mv upgrade-results "$stash/api36"
mv release-output/upgrade-check.txt "$stash/api36.txt"
finish() {
  local result=$?
  trap - EXIT
  set +e
  if [[ -d upgrade-results ]]; then mv upgrade-results "$stash/api37.2" || result=1; fi
  mv "$stash/api36" upgrade-results || result=1
  if [[ -d "$stash/api37.2" ]]; then
    mv "$stash/api37.2" upgrade-results/api-37.2 || result=1
    mv qpr2-emulator-sdk.txt upgrade-results/api-37.2/emulator-sdk.txt || result=1
  fi
  if [[ "$result" == 0 ]]; then
    mv release-output/upgrade-check.txt "$stash/api37.2.txt" || result=1
    if [[ "$result" == 0 ]]; then
      { printf 'API 36: '; cat "$stash/api36.txt"; printf 'API 37.2: '; cat "$stash/api37.2.txt"; } > release-output/upgrade-check-details.txt || result=1
      { printf 'PASS: signed upgrade validated on API 36 and 37.2.\n'; cat release-output/upgrade-check-details.txt; } > release-output/upgrade-check.txt || result=1
    fi
  fi
  if [[ "$result" != 0 ]]; then rm -f release-output/upgrade-check.txt; fi
  rm -rf "$stash"
  exit "$result"
}
trap finish EXIT
bash tools/upgrade-check-all.sh
