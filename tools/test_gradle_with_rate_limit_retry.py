import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gradle_with_rate_limit_retry import retryable, run_gradle, stream_gradle


RATE_LIMIT = """Could not resolve all files for configuration ':app:releaseRuntimeClasspath'.
> Could not resolve com.google.guava:guava:33.8.0-android.
  > Could not GET 'https://repo.maven.apache.org/maven2/com/google/guava/guava/33.8.0-android/guava-33.8.0-android.pom'.
    > Received status code 429 from server: Too Many Requests
> Task :app:mergeReleaseNativeLibs FAILED
"""


class GradleRateLimitRetryTest(unittest.TestCase):
    def setUp(self):
        self.output = patch("sys.stdout", new_callable=io.StringIO)
        self.captured = self.output.start()
        self.addCleanup(self.output.stop)

    def test_streaming_preserves_output_and_exit_code(self):
        command = [sys.executable, "-u", "-c",
                   "import sys; print('first'); print('second', file=sys.stderr); sys.exit(7)"]
        result = stream_gradle(command)
        self.assertEqual(7, result.returncode)
        self.assertEqual("first\nsecond\n", result.stdout)
        self.assertEqual(result.stdout, self.captured.getvalue())

    def test_streaming_flushes_before_reading_next_line(self):
        def lines():
            yield "first\n"
            self.assertEqual("first\n", self.captured.getvalue())
            yield "second\n"

        process = Mock()
        process.stdout = lines()
        process.wait.return_value = 0
        context = Mock()
        context.__enter__ = Mock(return_value=process)
        context.__exit__ = Mock(return_value=False)
        with patch("gradle_with_rate_limit_retry.subprocess.Popen", return_value=context):
            result = stream_gradle(["./gradlew"])
        self.assertEqual("first\nsecond\n", result.stdout)

    def test_retries_only_confirmed_central_dependency_rate_limit(self):
        self.assertTrue(retryable(RATE_LIMIT))
        for output in [
            RATE_LIMIT.replace("repo.maven.apache.org", "example.com"),
            RATE_LIMIT.replace("429", "503"),
            RATE_LIMIT.replace("Could not resolve all files for configuration", "Build failed"),
            RATE_LIMIT + "\n> Task :app:testDebugUnitTest FAILED",
            RATE_LIMIT + "\nChecksum verification failed",
            RATE_LIMIT + "\nPKIX path building failed",
        ]:
            with self.subTest(output=output):
                self.assertFalse(retryable(output))

    def test_stack_trace_line_numbers_are_not_http_authorization_failures(self):
        output = RATE_LIMIT + "\n" + (
            "\tat org.gradle.Cache.resolve(Cache.java:401)\n"
            "\tat org.gradle.Cache.resolve(Cache.java:403)\n"
            "org.gradle.internal.locking.LockOutOfDateException: Did not resolve locked module\n"
        )
        self.assertTrue(retryable(output))
        for denied in ("HTTP 401", "Received status code 403 from server",
                       "HTTP status code: 401", "response code=403", "Forbidden"):
            with self.subTest(denied=denied):
                self.assertFalse(retryable(output + denied))

    def test_instrumentation_worker_cache_includes_metadata_before_fanout(self):
        root = Path(__file__).resolve().parent.parent
        workflow = (root / ".github/workflows/android.yml").read_text()
        build = (root / "app/build.gradle.kts").read_text()
        seed = workflow.index(":app:assembleDebugAndroidTest :app:warmInstrumentationWorkerDependencies")
        archive = workflow.index("python3 tools/snapshot_gradle_cache.py")
        upload = workflow.index("name: Share verified Gradle dependency cache with matrix jobs")
        snapshot = (root / "tools/snapshot_gradle_cache.py").read_text()
        self.assertLess(seed, archive)
        self.assertLess(archive, upload)
        self.assertIn('"--exclude=*.lock"', snapshot)
        self.assertIn('"--exclude=gc.properties"', snapshot)
        self.assertIn('modules.glob("metadata-*")', snapshot)
        self.assertIn("validate_archive(candidate)", snapshot)
        self.assertIn("modules-2/metadata-*", workflow)
        self.assertIn("--offline --dependency-verification strict --console=plain :app:warmInstrumentationWorkerDependencies", workflow)
        self.assertIn('getByName("unified-test-platform-gradle-work-action")', build)
        self.assertIn("worker.resolve()", build)

    def test_retries_same_strict_command_once_after_staggered_delay(self):
        run = Mock(side_effect=[
            subprocess.CompletedProcess([], 1, RATE_LIMIT),
            subprocess.CompletedProcess([], 0, "BUILD SUCCESSFUL\n"),
        ])
        sleep, jitter = Mock(), Mock(return_value=43)
        args = ["--dependency-verification", "strict", "assembleRelease", "--stacktrace"]
        self.assertEqual(run_gradle(args, run, sleep, jitter), 0)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].args[0], ["./gradlew", *args])
        self.assertEqual(run.call_args_list[1].args[0], ["./gradlew", *args])
        sleep.assert_called_once_with(43)
        jitter.assert_called_once_with(35, 55)

    def test_persistent_rate_limit_fails_after_one_retry(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 7, RATE_LIMIT))
        sleep = Mock()
        self.assertEqual(run_gradle(["assembleRelease"], run, sleep, Mock(return_value=43)), 7)
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(43)

    def test_non_rate_limit_failure_is_not_retried(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 9, "Compilation error"))
        sleep = Mock()
        self.assertEqual(run_gradle(["testDebugUnitTest"], run, sleep), 9)
        run.assert_called_once()
        sleep.assert_not_called()

    def test_interface_instrumentation_commands_use_the_bounded_retry_wrapper(self):
        script = Path(__file__).with_name("interface-check.sh").read_text()
        gradle_lines = [line for line in script.splitlines() if "./gradlew" in line]
        retry_lines = [line for line in script.splitlines()
                       if "python3 tools/gradle_with_rate_limit_retry.py" in line
                       and "connectedDebugAndroidTest" in line]
        self.assertEqual([], gradle_lines)
        self.assertEqual(2, len(retry_lines))
        self.assertTrue(all("--dependency-verification strict" in line for line in retry_lines))


if __name__ == "__main__":
    unittest.main()
