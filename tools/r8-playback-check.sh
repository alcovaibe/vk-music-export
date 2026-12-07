#!/usr/bin/env bash
set -euo pipefail
api=${1:?Expected API}
test "$(adb shell getprop ro.build.version.sdk | tr -d '\r')" = "$api"
mkdir -p r8-evidence
# Match the interface-test viewport and require a stable PackageManager.
# Never turn an app ANR into a successful test.
stable=0
for attempt in $(seq 1 30); do
  if timeout 10 adb shell cmd package path android > r8-evidence/package-ready.txt 2>&1 && grep -q '^package:' r8-evidence/package-ready.txt; then
    stable=$((stable+1))
    if [[ "$stable" == 3 ]]; then break; fi
  else
    stable=0
  fi
  sleep 2
done
test "$stable" = 3
adb shell wm size 720x1600
adb shell wm density 294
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
  local label="$1" sample="$2" mode="${3:-tap}" action x y attempt coords dump system_anr=false
  # am start -W can return before Compose draws. Keep each observation as evidence,
  # and recover only the emulator's System UI ANR, never an application ANR.
  for attempt in {1..10}; do
    dump="r8-evidence/nav-$sample-attempt-$attempt.xml"
    adb shell rm -f /sdcard/r8-window.xml
    if adb shell uiautomator dump /sdcard/r8-window.xml >/dev/null &&
       adb exec-out cat /sdcard/r8-window.xml > "$dump" &&
       coords=$(python3 tools/r8-navigation-target.py "$dump" "$label"); then
      read -r action x y <<< "$coords"
      if [[ "$action" == wait || "$mode" == tap ]]; then adb shell input tap "$x" "$y" || return $?; fi
      if [[ "$action" == tap ]]; then
        return 0
      fi
      system_anr=true
      echo "Recognized emulator system ANR: requested Wait (attempt $attempt)"
    elif [[ $? == 20 ]]; then
      dump_crash
      return 20
    fi
    sleep 1
  done
  echo "Navigation target '$label' did not become available after 10 observations" >&2
  dump_crash
  if [[ "$system_anr" == true ]]; then return 21; fi
  return 1
}
# Keep five real cold/hot command samples and a frame dump from each process.
# Force-stopping between samples discards the previous process's frame history.
# Capture before that happens, and exercise real in-app navigation after launch.
: > r8-evidence/frames.txt
run_navigation_sample() {
  local sample="$1" evidence_label="$2"
  adb shell am force-stop app.alcovaibe.vkmusicexport || return $?
  adb shell am start -W -n app.alcovaibe.vkmusicexport/.MainActivity > "r8-evidence/cold-$sample.txt" || return $?
  adb shell am start -W -a android.intent.action.MAIN -c android.intent.category.HOME > /dev/null || return $?
  adb shell am start -W -n app.alcovaibe.vkmusicexport/.MainActivity > "r8-evidence/warm-$sample.txt" || return $?
  cat "r8-evidence/cold-$sample.txt" "r8-evidence/warm-$sample.txt"
  tap_nav 'Сохранённое' "$evidence_label-saved" || return $?
  tap_nav 'Инструменты' "$evidence_label-saved-tools-expand" || return $?
  tap_nav 'Добавить обложки к сохранённым' "$evidence_label-saved-open" verify || return $?
  sleep 1
  tap_nav 'Библиотека' "$evidence_label-library" || return $?
  sleep 1
  adb shell dumpsys gfxinfo app.alcovaibe.vkmusicexport framestats > "r8-evidence/frames-$sample.txt" || return $?
  cat "r8-evidence/frames-$sample.txt" >> r8-evidence/frames.txt || return $?
  printf '\n' >> r8-evidence/frames.txt
}
for sample in 1 2 3 4 5; do
  if run_navigation_sample "$sample" "$sample"; then
    continue
  else
    result=$?
  fi
  # Only a positively identified framework ANR permits one fresh sample.
  # Missing targets without that evidence and all app/unknown ANRs fail.
  if [[ "$result" != 21 ]]; then exit "$result"; fi
  mv "r8-evidence/cold-$sample.txt" "r8-evidence/cold-$sample-infra-failed.txt"
  mv "r8-evidence/warm-$sample.txt" "r8-evidence/warm-$sample-infra-failed.txt"
  echo "Retrying sample $sample once after a confirmed emulator framework ANR"
  run_navigation_sample "$sample" "$sample-retry"
done
# This is launcher/home/navigation evidence, not a large-library scrolling benchmark.
adb shell dumpsys meminfo app.alcovaibe.vkmusicexport > r8-evidence/memory.txt
python3 tools/summarize-r8-performance.py "$api"
cat "r8-evidence/performance-api-$api.json"
