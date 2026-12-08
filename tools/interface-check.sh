#!/usr/bin/env bash
# Preserve screenshots even when the instrumentation check fails.
set -uo pipefail
expected_api=${1:?Expected Android API level is required}
actual_api=$(adb shell getprop ro.build.version.sdk | tr -d '\r')
if [[ "$actual_api" != "$expected_api" ]]; then
  echo "Wrong emulator API: expected $expected_api, observed $actual_api." >&2
  exit 2
fi
echo "Verified emulator API: $actual_api."
mkdir -p interface-diagnostics
free -m > interface-diagnostics/host-memory.txt
adb shell df -h /data
# The API 29 AOSP image can omit the ART growth limit even with AVD heap-size.
# Repair only the disposable emulator, before PackageManager readiness and tests.
if [[ "$expected_api" == 29 ]]; then
  python3 tools/emulator_heap.py || exit $?
fi
# Preserve actual runtime memory class as well as the configured AVD heap.
adb shell getprop dalvik.vm.heapgrowthlimit > interface-diagnostics/heap-growth-limit.txt || true
adb shell getprop dalvik.vm.heapsize > interface-diagnostics/heap-size.txt || true
# boot_completed can be set while PackageManager is still restarting after first boot.
# Wait for a stable service before asking Gradle to install the APKs.
stable=0
for attempt in $(seq 1 30); do
  if timeout 10 adb shell cmd package path android > interface-diagnostics/package-ready.txt 2>&1 &&
     grep -q '^package:' interface-diagnostics/package-ready.txt; then
    stable=$((stable+1))
    if [[ "$stable" == 3 ]]; then break; fi
  else
    stable=0
  fi
  sleep 2
done
if [[ "$stable" != 3 ]]; then
  adb logcat -d -b crash > interface-diagnostics/crash.txt || true
  echo 'Emulator PackageManager did not become stable before instrumentation.' >&2
  exit 2
fi
# API 34 UIDT tests use the real scheduler and require a working network.
# Do not begin the suite on an emulator with a failed DNS/validation precondition.
if [[ "$expected_api" == 34 ]]; then
  python3 tools/emulator_network.py ready || exit $?
fi
adb shell wm size 720x1600
adb shell wm density 294
# AVD's launcher can time out while Gradle competes for CPU during the first build.
# Stop that unrelated background launcher before starting the app under test.
adb shell am force-stop com.android.launcher3
# Run the debug->debug data-preservation upgrade while the disposable emulator
# is healthy. API 29 has previously lost its adb connection after instrumentation,
# causing a post-test "adb install -r" to wait until the GitHub job was cancelled.
# The upgrade script uninstalls its test APK after verifying private data.
# Historical stable APKs have minSdk 34 and cannot install on Android 10–13.
if [[ "$expected_api" -le 33 ]]; then
  bash tools/compat-upgrade-check.sh "$expected_api" || exit $?
fi
# Do not let an old report satisfy this run if instrumentation never starts.
rm -rf app/build/outputs/androidTest-results/connected app/build/reports/androidTests/connected
# Preserve benchmark evidence continuously; app-owned directories are not shell
# readable on every API, and AGP removes app data after instrumentation.
adb logcat -v raw -s VKMetadataBench:I VKReceiptBench:I VKSavedBench:I VKQueueBench:I VKPlaybackBench:I '*:S' > interface-diagnostics/metadata-benchmarks.log &
benchmark_logcat_pid=$!
trap 'kill "$benchmark_logcat_pid" 2>/dev/null || true' EXIT
result=0
# Exercise the API 33 resumption regression before the full suite, so a failure
# prints the service/player state without first waiting for unrelated workloads.
if [[ "$expected_api" == 33 ]]; then
  python3 tools/gradle_with_rate_limit_retry.py --dependency-verification strict connectedDebugAndroidTest '-Pandroid.testInstrumentationRunnerArguments.class=app.alcovaibe.vkmusicexport.PlaybackDeviceTest#serviceRecreationRetainsPausedQueueModesAndAllowsAnotherSelectedPosition' -Pandroid.testInstrumentationRunnerArguments.playbackRecreationPasses=6 -Pkotlin.compiler.execution.strategy=in-process '-Dorg.gradle.jvmargs=-Xmx1536m -Dfile.encoding=UTF-8' --stacktrace
  result=$?
fi
if [[ "$result" == 0 ]]; then
  # A successful focused run cannot stand in for the mandatory complete report.
  rm -rf app/build/outputs/androidTest-results/connected app/build/reports/androidTests/connected
  echo "Starting full instrumentation suite on API $expected_api."
  # Leave time for diagnostics instead of allowing the outer job timeout to kill Gradle.
  suite_timeout=15m
  if [[ "$expected_api" == 29 ]]; then suite_timeout=30m; fi
  if [[ "$expected_api" == 33 ]]; then suite_timeout=20m; fi
  timeout --signal=TERM --kill-after=30s "$suite_timeout" python3 tools/gradle_with_rate_limit_retry.py --dependency-verification strict connectedDebugAndroidTest --console=plain --info -Pandroid.testInstrumentationRunnerArguments.notClass=app.alcovaibe.vkmusicexport.UpdateDeliveryDeviceTest,app.alcovaibe.vkmusicexport.PlaybackRestartDeviceTest -Pkotlin.compiler.execution.strategy=in-process '-Dorg.gradle.jvmargs=-Xmx1536m -Dfile.encoding=UTF-8' --stacktrace
  result=$?
fi
kill "$benchmark_logcat_pid" 2>/dev/null || true
wait "$benchmark_logcat_pid" 2>/dev/null || true
trap - EXIT
python3 - <<'PYFAILURES'
from pathlib import Path
import xml.etree.ElementTree as ET
for report in Path('app/build/outputs/androidTest-results/connected').rglob('TEST-*.xml'):
    for case in ET.parse(report).getroot().iter('testcase'):
        for tag in ('failure', 'error'):
            error = case.find(tag)
            if error is not None:
                print('TEST FAILURE:', case.get('classname'), case.get('name'))
                print((error.text or error.get('message', ''))[:12000])
PYFAILURES
if [[ "$result" == 0 ]]; then
  python3 tools/verify-instrumentation.py app/build/outputs/androidTest-results/connected "$expected_api"
  result=$?
fi
if [[ "$result" != 0 ]]; then
  echo "API $expected_api interface check exited with status $result." >&2
  free -m > interface-diagnostics/host-memory-after.txt
  timeout 15 adb devices -l > interface-diagnostics/adb-devices.txt 2>&1 || true
  timeout 15 adb logcat -d -t 3000 > interface-diagnostics/logcat-tail.txt 2>&1 || true
  timeout 15 adb logcat -d -b crash > interface-diagnostics/crash.txt || true
  timeout 15 adb shell dumpsys meminfo > interface-diagnostics/device-memory.txt || true
  timeout 15 adb shell dumpsys connectivity > interface-diagnostics/connectivity-after.txt 2>&1 || true
  timeout 15 adb shell dumpsys jobscheduler > interface-diagnostics/jobscheduler-after.txt 2>&1 || true
  # A fresh disposable AVD can show a framework ANR above the app. Keep the
  # process/window evidence instead of treating missing focus as an app result.
  timeout 15 adb shell dumpsys window windows | python3 -c 'import sys; print("".join(x for x in sys.stdin if "mCurrentFocus" in x or "mFocusedApp" in x))' || true
  timeout 15 adb logcat -d -b events | python3 -c 'import sys; print("".join(x for x in sys.stdin if "am_anr" in x or "am_crash" in x)[-12000:])' || true
fi
timeout 15 adb pull /data/local/tmp/vk-music-export-screenshots/ interface-screenshots/ || true
if [[ "$result" == 0 ]]; then
  python3 tools/extract-checkpoint-benchmarks.py interface-diagnostics/metadata-benchmarks.log "$expected_api" interface-benchmarks
  result=$?
  if [[ "$result" == 0 ]]; then
    python3 tools/extract-saved-benchmarks.py interface-diagnostics/metadata-benchmarks.log "$expected_api" interface-benchmarks
    result=$?
    if [[ "$result" == 0 ]]; then
      python3 tools/extract-queue-benchmarks.py interface-diagnostics/metadata-benchmarks.log "$expected_api" interface-benchmarks
      result=$?
      if [[ "$result" == 0 ]]; then
        python3 tools/extract-playback-benchmarks.py interface-diagnostics/metadata-benchmarks.log "$expected_api" interface-benchmarks
        result=$?
      fi
    fi
  fi
fi
if [[ "$result" == 0 ]]; then
  bash tools/playback-resumption-check.sh "$expected_api"
  result=$?
fi
exit "$result"
