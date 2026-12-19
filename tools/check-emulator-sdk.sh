#!/usr/bin/env bash
# Verify actual Android SDK, including the minor version on QPR images.
set -euo pipefail
expected=${1:?Expected SDK required}
report=${2:?Evidence path required}
[[ "$expected" =~ ^[0-9]+([.][0-9]+)?$ ]]
major=${expected%%.*}
actual=$(timeout 20 adb shell getprop ro.build.version.sdk | tr -d '\r')
[[ "$actual" == "$major" ]] || { echo "Expected API $major, got $actual" >&2; exit 2; }
if [[ "$expected" == *.* ]]; then
  full=$(timeout 20 adb shell getprop ro.build.version.sdk_full | tr -d '\r')
  # AOSP permits either a bare major or major.0 for the base SDK.
  if [[ "$expected" == "$major.0" && "$full" == "$major" ]]; then full="$major.0"; fi
  [[ "$full" == "$expected" ]] || { echo "Expected SDK $expected, got $full" >&2; exit 2; }
fi
mkdir -p "$(dirname "$report")"
printf '%s\n' "$expected" > "$report"
echo "Verified emulator SDK $expected"
