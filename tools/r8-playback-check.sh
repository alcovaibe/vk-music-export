#!/usr/bin/env bash
set -euo pipefail
api=${1:?Expected API}
test "$(adb shell getprop ro.build.version.sdk | tr -d '\r')" = "$api"
mkdir -p r8-evidence
adb logcat -c
adb logcat -v raw -s VKR8Bench:I '*:S' > r8-evidence/playback.log &
reader=$!
trap 'kill "$reader" 2>/dev/null || true' EXIT
dump_crash() {
  adb logcat -d -b crash > r8-evidence/crash.log 2>&1 || true
  cat r8-evidence/crash.log
}
./gradlew --dependency-verification strict -Pr8PlaybackCheck=true connectedReleaseAndroidTest -Pkotlin.compiler.execution.strategy=in-process --stacktrace || {
  dump_crash
  # Print assertion details even when Gradle fails; never create passing evidence.
  python3 - "$api" <<'PY'
import runpy
import sys
from pathlib import Path
runpy.run_path('tools/verify-r8-evidence.py')['verify'](Path('.'), int(sys.argv[1]))
PY
  exit 1
}
kill "$reader" 2>/dev/null || true
wait "$reader" 2>/dev/null || true
trap - EXIT
python3 tools/verify-r8-evidence.py "$api" || { dump_crash; exit 1; }
cat "r8-evidence/playback-api-$api.json"
# AGP may remove the tested package after instrumentation; reinstall the same minified bytes.
adb install -r app/build/outputs/apk/release/app-release.apk
# Resolve an actual navigation target from the accessibility hierarchy instead of
# assuming that the unauthenticated home can scroll or using fixed coordinates.
tap_nav() {
  local label="$1" sample="$2" mode="${3:-tap}" action x y attempt coords dump
  # am start -W can return before Compose draws. Keep each observation as evidence,
  # and recover only the emulator's System UI ANR, never an application ANR.
  for attempt in {1..10}; do
    dump="r8-evidence/nav-$sample-attempt-$attempt.xml"
    adb shell rm -f /sdcard/r8-window.xml
    if adb shell uiautomator dump /sdcard/r8-window.xml >/dev/null &&
       adb exec-out cat /sdcard/r8-window.xml > "$dump" &&
       coords=$(python3 tools/r8-navigation-target.py "$dump" "$label"); then
      read -r action x y <<< "$coords"
      if [[ "$action" == wait || "$mode" == tap ]]; then adb shell input tap "$x" "$y"; fi
      if [[ "$action" == tap ]]; then
        return 0
      fi
      echo "Recognized emulator system ANR: requested Wait (attempt $attempt)"
    elif [[ $? == 20 ]]; then
      dump_crash
      return 1
    fi
    sleep 1
  done
  echo "Navigation target '$label' did not become available after 10 observations" >&2
  dump_crash
  return 1
}
# Keep five real cold/hot command samples and a frame dump from each process.
# Force-stopping between samples discards the previous process's frame history.
# Capture before that happens, and exercise real in-app navigation after launch.
: > r8-evidence/frames.txt
for sample in 1 2 3 4 5; do
  adb shell am force-stop app.alcovaibe.vkmusicexport
  adb shell am start -W -n app.alcovaibe.vkmusicexport/.MainActivity > "r8-evidence/cold-$sample.txt"
  adb shell am start -W -a android.intent.action.MAIN -c android.intent.category.HOME > /dev/null
  adb shell am start -W -n app.alcovaibe.vkmusicexport/.MainActivity > "r8-evidence/warm-$sample.txt"
  cat "r8-evidence/cold-$sample.txt" "r8-evidence/warm-$sample.txt"
  tap_nav 'Сохранённое' "$sample-saved"
  # Saved tools are intentionally collapsed by default since 0.14.6.
  # Navigate through the real disclosure and still require the original artwork target.
  tap_nav 'Инструменты' "$sample-saved-tools-expand"
  tap_nav 'Добавить обложки к сохранённым' "$sample-saved-open" verify
  sleep 1
  tap_nav 'Библиотека' "$sample-library"
  sleep 1
  adb shell dumpsys gfxinfo app.alcovaibe.vkmusicexport framestats > "r8-evidence/frames-$sample.txt"
  cat "r8-evidence/frames-$sample.txt" >> r8-evidence/frames.txt
  printf '\n' >> r8-evidence/frames.txt
done
# This is launcher/home/navigation evidence, not a large-library scrolling benchmark.
adb shell dumpsys meminfo app.alcovaibe.vkmusicexport > r8-evidence/memory.txt
python3 tools/summarize-r8-performance.py "$api"
cat "r8-evidence/performance-api-$api.json"
