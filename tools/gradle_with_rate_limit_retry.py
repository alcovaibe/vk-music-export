"""Retry a Gradle command once only for a confirmed Maven Central HTTP 429.

Every retry reruns the complete original command with the same strict
verification flags. Persistent throttling and all unrelated failures remain
failures; dependency metadata is never forcibly refreshed.
"""
import random
import re
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
CENTRAL_429 = re.compile(
    r"Could not GET ['\"]https://repo\.maven\.apache\.org/maven2/[^'\"]+['\"]"
    r"[\s\S]{0,500}?Received status code 429 from server: Too Many Requests",
    re.IGNORECASE,
)
BLOCKERS = re.compile(
    r"dependency verification failed|checksum (?:verification |validation )?failed|"
    r"expected (?:a )?(?:sha\d+|checksum)|signature verification failed|"
    r"PKIX|SSLHandshakeException|certificate_unknown|"
    r"(?:\bHTTP(?: status(?: code)?)?|\bstatus code|\bresponse code)\s*[:=]?\s*(?:401|403)\b|"
    r"Unauthorized|Forbidden|Compilation error|"
    r"Script compilation error|There were failing tests",
    re.IGNORECASE,
)
FAILED_TASK = re.compile(r"(?m)^> Task ([^\r\n]+) FAILED$")


def retryable(output):
    if BLOCKERS.search(output) or not CENTRAL_429.search(output):
        return False
    if "Could not resolve all files for configuration" not in output:
        return False
    failed_tasks = set(FAILED_TASK.findall(output))
    return len(failed_tasks) == 1


def stream_gradle(command):
    """Emit each line immediately while retaining it for the strict retry classifier."""
    output = []
    with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, bufsize=1,
                          errors="replace") as process:
        for line in process.stdout:
            print(line, end="", flush=True)
            output.append(line)
        return subprocess.CompletedProcess(command, process.wait(), "".join(output))


def run_gradle(args, run=None, sleep=time.sleep, jitter=random.uniform):
    if not args:
        print("Usage: gradle_with_rate_limit_retry.py <gradle arguments>", file=sys.stderr)
        return 2
    command = ["./gradlew", *args]
    for attempt in range(2):
        if run is None:
            result = stream_gradle(command)
        else:
            result = run(command, cwd=ROOT, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
            print(result.stdout, end="", flush=True)
        if result.returncode == 0:
            return 0
        if result.returncode < 0:
            return 1
        if attempt or not retryable(result.stdout):
            return result.returncode
        delay = jitter(35, 55)
        print(
            "Maven Central returned HTTP 429 for a resolved dependency; "
            f"retrying the complete Gradle command once in {delay:.0f}s "
            "without refreshing dependency metadata.",
            flush=True,
        )
        sleep(delay)
    raise AssertionError("unreachable")


if __name__ == "__main__":
    raise SystemExit(run_gradle(sys.argv[1:]))
