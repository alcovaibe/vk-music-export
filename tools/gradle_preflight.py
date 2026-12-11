"""Retry only narrowly identified Gradle plugin configuration failures.

This does not run or retry compilation/tests. A persistent resolution failure
still fails CI. Dependency verification remains strict on both attempts.
"""
from pathlib import Path
import random
import re
import subprocess
import time
import tomllib


ROOT = Path(__file__).resolve().parent.parent
PLUGIN = "org.jetbrains.kotlin.plugin.compose"
IMPLEMENTATION = "org.jetbrains.kotlin:compose-compiler-gradle-plugin"
# Verified on the official plugin portal; unknown future versions fail normally.
PUBLISHED_VERSION = "2.4.21"
FOOJAY = "org.gradle.toolchains.foojay-resolver-convention"
FOOJAY_VERSION = "1.0.0"
BLOCKERS = re.compile(
    r"dependency verification failed|checksum (?:verification |validation )?failed|"
    r"expected (?:a )?(?:sha\d+|checksum)|signature verification failed|"
    r"PKIX|SSLHandshakeException|certificate_unknown|"
    r"\b(?:401|403)\b|Unauthorized|Forbidden|"
    r"(?m:^> Task )|Compilation error|Script compilation error",
    re.IGNORECASE,
)


def marker_failure(output, plugin, version, apply_false=False):
    marker = f"{plugin}:{plugin}.gradle.plugin:{version}"
    declaration = f"Plugin [id: '{plugin}', version: '{version}'"
    if apply_false:
        declaration += ", apply: false"
    return (
        declaration + "]" in output
        and "was not found in any of the following sources" in output
        and f"could not resolve plugin artifact '{marker}'" in output
    )


def retryable(output, version):
    if version != PUBLISHED_VERSION or BLOCKERS.search(output):
        return False
    return (marker_failure(output, PLUGIN, version, apply_false=True)
            or implementation_failure(output, version))


def implementation_failure(output, version):
    # settings.gradle.kts maps the pinned plugin directly to its verified
    # implementation. Gradle includes that coordinate in the failure header.
    artifact = f"{IMPLEMENTATION}:{version}"
    declaration = (f"Plugin [id: '{PLUGIN}', version: '{version}', "
                   f"artifact: '{artifact}', apply: false]")
    return (declaration in output
            and "was not found in any of the following sources" in output
            and f"could not resolve plugin artifact '{artifact}'" in output)


def central_rate_limited(output, path):
    request = (r"Failed to get resource: (?:GET|HEAD)\. \[HTTP 429: "
               r"https://repo\.maven\.apache\.org/maven2/" + path + r"\)\]")
    return bool(re.search(request, output))


def central_marker_rate_limited(output, kotlin_version):
    if BLOCKERS.search(output):
        return False
    known = [(FOOJAY, FOOJAY_VERSION, False)]
    if kotlin_version == PUBLISHED_VERSION:
        known.append((PLUGIN, kotlin_version, True))
    for plugin, version, apply_false in known:
        marker = f"{plugin}.gradle.plugin"
        path = f"{plugin.replace('.', '/')}/{marker}/{version}/{marker}-{version}.pom"
        if central_rate_limited(output, re.escape(path)) and marker_failure(output, plugin, version, apply_false):
            return True
    if kotlin_version == PUBLISHED_VERSION and implementation_failure(output, kotlin_version):
        path = (r"org/jetbrains/kotlin/compose-compiler-gradle-plugin/" + re.escape(kotlin_version)
                + r"/compose-compiler-gradle-plugin-" + re.escape(kotlin_version)
                + r"(?:\.pom|\.module|(?:-gradle[0-9]+)?\.jar)")
        return central_rate_limited(output, path)
    return False


def preflight(version, run=subprocess.run, sleep=time.sleep, jitter=random.uniform):
    command = ["./gradlew", "--dependency-verification", "strict",
               "--console=plain", "help", "--stacktrace", "--info"]
    current = command
    for attempt in range(2):
        print(f"Gradle configuration preflight {attempt + 1}/2", flush=True)
        result = run(current, cwd=ROOT, stdout=subprocess.PIPE,
                     stderr=subprocess.STDOUT, text=True)
        print(result.stdout, end="", flush=True)
        if result.returncode == 0:
            return 0
        if result.returncode < 0 or attempt:
            return result.returncode if result.returncode > 0 else 1
        if central_marker_rate_limited(result.stdout, version):
            delay = jitter(35, 55)
            print(f"Maven Central rate-limited a known plugin artifact. "
                  f"Retrying configuration once in {delay:.0f}s without refreshing the cache.",
                  flush=True)
        elif retryable(result.stdout, version) and not re.search(r"\bHTTP 429\b", result.stdout):
            current = command + ["--refresh-dependencies"]
            delay = 10
            print("Known published Compose plugin could not be resolved before tasks. "
                  "Retrying configuration once in 10s with refreshed dependency metadata.",
                  flush=True)
        else:
            return result.returncode
        sleep(delay)
    raise AssertionError("unreachable")


def main():
    with (ROOT / "gradle/libs.versions.toml").open("rb") as source:
        version = tomllib.load(source)["versions"]["kotlin"]
    return preflight(version)


if __name__ == "__main__":
    raise SystemExit(main())
