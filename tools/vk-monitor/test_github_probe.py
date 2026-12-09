import os
import unittest
from unittest.mock import patch, Mock
from urllib.error import HTTPError
from urllib.request import Request

import monitor
import net


class GitHubProbeTests(unittest.TestCase):
    URL = "https://api.github.com/repos/VKCOM/vkid-web-sdk/tags"

    def test_confirmed_rate_limit_respects_reset(self):
        error = HTTPError(self.URL, 403, "rate", {"X-RateLimit-Remaining":"0","X-RateLimit-Reset":"2000"}, None)
        with patch("net.time.time",return_value=1000):
            self.assertTrue(net.github_rate_limit(error))
            self.assertEqual(net.cooldown(error),2001)
            self.assertIsNone(net.retry_delay(error,0))

    def test_ordinary_403_is_not_rate_limit(self):
        error = HTTPError(self.URL,403,"forbidden",{"X-RateLimit-Remaining":"3"},None)
        self.assertFalse(net.github_rate_limit(error))
        self.assertEqual(net.cooldown(error),0)
        self.assertIsNone(net.retry_delay(error,0))

    def test_token_only_on_exact_read_only_ci_endpoint(self):
        with patch.dict(os.environ,{"GITHUB_EVENT_NAME":"pull_request","VK_MONITOR_READ_TOKEN":"fixture"},clear=True):
            self.assertEqual(monitor.github_probe_token(self.URL),"fixture")
            for url in ("https://vk.com/terms","https://api.github.com.evil.example/repos/VKCOM/a","https://api.github.com/repos/other/a","http://api.github.com/repos/VKCOM/a"):
                self.assertEqual(monitor.github_probe_token(url),"")
        with patch.dict(os.environ,{"GITHUB_EVENT_NAME":"schedule","VK_MONITOR_READ_TOKEN":"fixture"},clear=True):
            self.assertEqual(monitor.github_probe_token(self.URL),"")

    def test_token_not_forwarded_on_redirect(self):
        source={"id":"vk-id-web-sdk","kind":"tags","url":self.URL}
        with patch.dict(os.environ,{"GITHUB_EVENT_NAME":"pull_request","VK_MONITOR_READ_TOKEN":"fixture"},clear=True), patch("monitor.net.read",return_value=(self.URL,b"[]")) as read:
            self.assertEqual(monitor.read_source(source),b"[]")
            request=read.call_args.args[1]
            self.assertEqual(request.unredirected_hdrs.get("Authorization"),"Bearer fixture")
            self.assertNotIn("Authorization",request.headers)
            redirect=monitor.HTTPSRedirect().redirect_request(request,None,302,"redirect",{},"https://api.github.com/repos/VKCOM/another/tags")
            self.assertIsNone(redirect.get_header("Authorization"))

    def test_confirmed_rate_limit_classified(self):
        source={"id":"vk-id-web-sdk","kind":"tags","url":self.URL}
        error=HTTPError(self.URL,403,"rate",{"X-RateLimit-Remaining":"0","X-RateLimit-Reset":"2000"},None)
        with patch("monitor.net.read",side_effect=error):
            with self.assertRaisesRegex(monitor.Unavailable,"github-rate-limited"):
                monitor.read_source(source)
