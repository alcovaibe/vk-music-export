"""Normalize a broken API 29 AVD heap before instrumentation, not on user devices."""
from pathlib import Path
import re
import subprocess
import sys

MIN_MIB = 128
PROP = "dalvik.vm.heapgrowthlimit"


def mib(value):
    match = re.fullmatch(r"(\d+)[mM]", value.strip())
    return int(match.group(1)) if match else 0


def adb(*args):
    return subprocess.run(["adb", *args], check=True, capture_output=True,
                          text=True, timeout=60).stdout.strip()


def prepare(output, run=adb):
    def prop(name):
        return run("shell", "getprop", name).strip()

    if prop("ro.kernel.qemu") != "1" or prop("ro.build.version.sdk") != "29":
        raise RuntimeError("Heap preparation is restricted to disposable API 29 emulators")
    output.mkdir(parents=True, exist_ok=True)
    before = prop(PROP)
    maximum = prop("dalvik.vm.heapsize")
    (output / "heap-growth-before.txt").write_text(before + "\n")
    (output / "heap-size-before.txt").write_text(maximum + "\n")
    if mib(maximum) < MIN_MIB or mib(before) > mib(maximum):
        raise RuntimeError("CI environment: invalid emulator maximum heap")
    if mib(before) < MIN_MIB:
        if prop("ro.debuggable") != "1":
            raise RuntimeError("CI environment: API 29 image is not debuggable")
        elevate = run("shell", "id", "-u") != "0"
        try:
            if elevate:
                run("root")
                run("wait-for-device")
            if run("shell", "id", "-u") != "0":
                raise RuntimeError("CI environment: adb root unavailable for heap repair")
            value = f"{MIN_MIB}m"
            run("shell", "setprop", PROP, value)
            if prop(PROP) != value:
                raise RuntimeError("CI environment: heap property was not applied")
            # ART reads the property when starting the zygote. Merely changing
            # the property after boot does not change already-running VMs.
            try:
                run("shell", "stop")
            finally:
                run("shell", "start")
        finally:
            if elevate:
                run("unroot")
                run("wait-for-device")
    after = prop(PROP)
    (output / "heap-growth-after.txt").write_text(after + "\n")
    if not MIN_MIB <= mib(after) <= mib(prop("dalvik.vm.heapsize")):
        raise RuntimeError("CI environment: emulator heap precondition failed")
    print(f"API 29 heap growth limit: {before or '(unset)'} -> {after}")


if __name__ == "__main__":
    try:
        prepare(Path("interface-diagnostics"))
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f"::error::{error}", file=sys.stderr)
        raise SystemExit(2)
