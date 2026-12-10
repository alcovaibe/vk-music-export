import io
import subprocess
import unittest
from unittest.mock import Mock, patch

from gradle_preflight import (FOOJAY, FOOJAY_VERSION, IMPLEMENTATION, PLUGIN, PUBLISHED_VERSION,
                              central_marker_rate_limited, preflight, retryable)


def failure(version=PUBLISHED_VERSION, plugin=PLUGIN):
    return (
        f"Plugin [id: '{plugin}', version: '{version}', apply: false] "
        "was not found in any of the following sources:\n"
        f"(could not resolve plugin artifact '{plugin}:{plugin}.gradle.plugin:{version}')\n"
    )


def implementation_error(version=PUBLISHED_VERSION, artifact_version=None):
    artifact = f"{IMPLEMENTATION}:{artifact_version or version}"
    return (f"Plugin [id: '{PLUGIN}', version: '{version}', artifact: '{artifact}', apply: false] "
            "was not found in any of the following sources:\n"
            f"- Plugin Repositories (could not resolve plugin artifact '{artifact}')\n")


class GradlePreflightTest(unittest.TestCase):
    def setUp(self):
        self.output = patch("sys.stdout", new_callable=io.StringIO)
        self.output.start()
        self.addCleanup(self.output.stop)

    def test_observed_plugin_resolution_error_is_recognized(self):
        self.assertTrue(retryable(failure(), PUBLISHED_VERSION))

    def test_observed_direct_implementation_failure_retries_configuration_only(self):
        # Regression: main SAST fails before tasks, with an explicit useModule
        # artifact in the error header rather than the old plugin marker form.
        output = implementation_error()
        self.assertTrue(retryable(output, PUBLISHED_VERSION))
        run = Mock(side_effect=[subprocess.CompletedProcess([], 1, output),
                                subprocess.CompletedProcess([], 0, "recovered")])
        sleep = Mock()
        self.assertEqual(preflight(PUBLISHED_VERSION, run, sleep), 0)
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(10)
        first, second = [call.args[0] for call in run.call_args_list]
        self.assertEqual(second, first + ["--refresh-dependencies"])
        self.assertIn("help", second)
        self.assertIn("strict", second)

    def test_direct_implementation_requires_exact_pinned_version_and_coordinate(self):
        for output, version in [
            (implementation_error("2.5.0"), "2.5.0"),
            (implementation_error(artifact_version="2.5.0"), PUBLISHED_VERSION),
            (implementation_error().replace(IMPLEMENTATION, "other:plugin"), PUBLISHED_VERSION),
            (implementation_error().replace(PLUGIN, "other.plugin"), PUBLISHED_VERSION),
            (implementation_error().replace(", apply: false", ""), PUBLISHED_VERSION),
        ]:
            with self.subTest(output=output):
                run, sleep = Mock(return_value=subprocess.CompletedProcess([], 1, output)), Mock()
                self.assertEqual(preflight(version, run, sleep), 1)
                self.assertEqual(run.call_count, 1)
                sleep.assert_not_called()

    def test_unknown_versions_plugins_and_failures_are_not_retried(self):
        for output, version in [
            (failure("99.0"), "99.0"),
            (failure("99.0"), PUBLISHED_VERSION),
            (failure(plugin="unknown.plugin"), PUBLISHED_VERSION),
            ("Could not resolve dependencies: HTTP 503", PUBLISHED_VERSION),
        ]:
            with self.subTest(output=output):
                self.assertFalse(retryable(output, version))

    def test_integrity_auth_tls_and_executed_task_failures_fail_immediately(self):
        for error in [
            "Dependency verification failed for configuration ':classpath'",
            "Checksum verification failed", "Expected a SHA256 checksum",
            "Signature verification failed", "PKIX path building failed",
            "SSLHandshakeException", "Received status code 401", "HTTP 403",
            "Unauthorized", "Forbidden", "> Task :compileDebugKotlin FAILED",
            "> Task :testDebugUnitTest FAILED", "> Task :help FAILED",
            "Compilation error", "Script compilation error",
        ]:
            for output in (failure(), implementation_error()):
                with self.subTest(error=error, output=output):
                    run = Mock(return_value=subprocess.CompletedProcess([], 1, output + error))
                    sleep = Mock()
                    self.assertEqual(preflight(PUBLISHED_VERSION, run, sleep), 1)
                    self.assertEqual(run.call_count, 1)
                    sleep.assert_not_called()

    def test_direct_implementation_rate_limit_retries_without_refresh(self):
        for filename in (".pom", ".module", ".jar", "-gradle96.jar"):
            url = ("https://repo.maven.apache.org/maven2/org/jetbrains/kotlin/"
                   f"compose-compiler-gradle-plugin/{PUBLISHED_VERSION}/"
                   f"compose-compiler-gradle-plugin-{PUBLISHED_VERSION}{filename}")
            output = f"Failed to get resource: HEAD. [HTTP 429: {url})]\n" + implementation_error()
            with self.subTest(filename=filename):
                run = Mock(side_effect=[subprocess.CompletedProcess([], 1, output),
                                        subprocess.CompletedProcess([], 0, "recovered")])
                sleep, jitter = Mock(), Mock(return_value=43)
                self.assertEqual(preflight(PUBLISHED_VERSION, run, sleep, jitter), 0)
                self.assertEqual(run.call_args_list[0].args[0], run.call_args_list[1].args[0])
                sleep.assert_called_once_with(43)
                jitter.assert_called_once_with(35, 55)
            for bad in (output.replace("repo.maven.apache.org", "example.com"),
                        output.replace("HTTP 429", "HTTP 403"),
                        output + "Checksum verification failed"):
                with self.subTest(bad=bad):
                    self.assertFalse(central_marker_rate_limited(bad, PUBLISHED_VERSION))

    def test_persistent_direct_implementation_failure_remains_red(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 7, implementation_error()))
        self.assertEqual(preflight(PUBLISHED_VERSION, run, Mock()), 7)
        self.assertEqual(run.call_count, 2)

    def test_success_runs_only_help_once_with_strict_verification(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 0, "ok\n"))
        sleep = Mock()
        self.assertEqual(preflight(PUBLISHED_VERSION, run, sleep), 0)
        args = run.call_args.args[0]
        self.assertEqual(args, ["./gradlew", "--dependency-verification", "strict",
                                "--console=plain", "help", "--stacktrace", "--info"])
        sleep.assert_not_called()

    def test_recovery_refreshes_metadata_once_and_never_runs_tests(self):
        run = Mock(side_effect=[subprocess.CompletedProcess([], 1, failure()),
                                subprocess.CompletedProcess([], 0, "recovered\n")])
        sleep = Mock()
        self.assertEqual(preflight(PUBLISHED_VERSION, run, sleep), 0)
        sleep.assert_called_once_with(10)
        self.assertEqual(run.call_count, 2)
        first, second = [call.args[0] for call in run.call_args_list]
        self.assertEqual(second, first + ["--refresh-dependencies"])


    def test_maven_rate_limit_retries_without_refreshing_cached_dependencies(self):
        for plugin, version, method in [
            (PLUGIN, PUBLISHED_VERSION, "GET"), (FOOJAY, FOOJAY_VERSION, "HEAD"),
        ]:
            with self.subTest(plugin=plugin):
                output = self.rate_limited_marker(plugin, version, method)
                run = Mock(side_effect=[subprocess.CompletedProcess([], 1, output),
                                        subprocess.CompletedProcess([], 0, "recovered")])
                sleep, jitter = Mock(), Mock(return_value=43)
                self.assertEqual(preflight(PUBLISHED_VERSION, run, sleep, jitter), 0)
                sleep.assert_called_once_with(43)
                jitter.assert_called_once_with(35, 55)
                first, second = [call.args[0] for call in run.call_args_list]
                self.assertEqual(first, second)
                self.assertNotIn("--refresh-dependencies", second)
                self.assertIn("strict", second)

    @staticmethod
    def rate_limited_marker(plugin, version, method="GET"):
        marker = f"{plugin}.gradle.plugin"
        path = f"{plugin.replace('.', '/')}/{marker}/{version}/{marker}-{version}.pom"
        output = failure(version, plugin)
        if plugin == FOOJAY:
            output = output.replace(", apply: false", "")
        return (f"Failed to get resource: {method}. [HTTP 429: "
                f"https://repo.maven.apache.org/maven2/{path})]\n" + output)

    def test_rate_limit_retry_requires_matching_request_and_fails_closed(self):
        output = self.rate_limited_marker(PLUGIN, PUBLISHED_VERSION)
        self.assertTrue(central_marker_rate_limited(output, PUBLISHED_VERSION))
        for bad in [output.replace("repo.maven.apache.org", "example.com"),
                    output.replace("HTTP 429", "HTTP 403"),
                    output + "Checksum verification failed",
                    output + "\n> Task :help FAILED",
                    self.rate_limited_marker(PLUGIN, "99.0")]:
            with self.subTest(output=bad):
                self.assertFalse(central_marker_rate_limited(bad, PUBLISHED_VERSION))

    def test_persistent_rate_limit_stays_failed_and_does_not_refresh(self):
        run = Mock(return_value=subprocess.CompletedProcess(
            [], 7, self.rate_limited_marker(FOOJAY, FOOJAY_VERSION, "HEAD")))
        self.assertEqual(preflight(PUBLISHED_VERSION, run, Mock(), Mock(return_value=43)), 7)
        self.assertEqual(run.call_count, 2)
        self.assertNotIn("--refresh-dependencies", run.call_args.args[0])

    def test_persistent_failure_propagates_exit_status_after_two_attempts(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 7, failure()))
        sleep = Mock()
        self.assertEqual(preflight(PUBLISHED_VERSION, run, sleep), 7)
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(10)

    def test_interrupted_process_does_not_retry(self):
        run = Mock(return_value=subprocess.CompletedProcess([], -15, failure()))
        sleep = Mock()
        self.assertEqual(preflight(PUBLISHED_VERSION, run, sleep), 1)
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
