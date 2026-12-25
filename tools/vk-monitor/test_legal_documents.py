import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import legal_documents as legal
import legal_browser
import monitor
import state_store


def fixture(title="Правила платформы VK", clause="1.6. Пользователю разрешается хранить данные.", extra=""):
    paragraphs = "".join("<p>%s. Пользователь и разработчик обязуются соблюдать условия соглашения и правила использования публичного API ВКонтакте. Правообладатель определяет порядок доступа к сервису.</p>" % i for i in range(2,10))
    return ("<html><head><title>"+title+"</title></head><body><nav>Menu</nav><main><h1>"+title+"</h1><p>"+clause+"</p>"+paragraphs+extra+"</main><footer>Footer</footer></body></html>").encode()


class LegalTests(unittest.TestCase):
    def setUp(self):
        self.source={"kind":"legal","id":"vk-rules","legal_document":"api-rules"}

    def test_extract_and_validate(self):
        snap=monitor.normalize("legal",fixture(),self.source)
        state_store.snapshot(snap,"legal")
        self.assertTrue(legal.valid(snap))
        self.assertIn("storage-transfer",snap["blocks"][1]["topics"])
        self.assertEqual(snap["blocks"][1]["clause"],"1.6")
        self.assertNotIn("Пользователю",json.dumps(snap,ensure_ascii=False))

    def test_chrome_whitespace_and_script_ignored(self):
        a=fixture()
        b=a.replace(b"Menu",b"New Menu").replace(b"Footer",b"Different footer").replace(b"<main>",b"<script>changed()</script><main>").replace(b"<p>1.6.",b"<p>  1.6.  ")
        self.assertEqual(legal.extract(a,"api-rules"),legal.extract(b,"api-rules"))

    def test_change_in_old_and_new_topics(self):
        a=legal.extract(fixture(clause="1.6. Пользователь может скачивать аудиозаписи."),"api-rules")
        b=legal.extract(fixture(clause="1.6. Пользователю запрещено использовать материалы."),"api-rules")
        text=legal.describe(a,b)
        self.assertIn("LEGAL_RELEVANT_TEXT_CHANGED",text)
        self.assertIn("download-offline",text)
        self.assertIn("restrictions",text)
        self.assertIn("1.6",text)

    def test_order_and_unclassified(self):
        a=legal.extract(fixture(extra="<p>Paragraph A</p><p>Paragraph B</p>"),"api-rules")
        b=legal.extract(fixture(extra="<p>Paragraph B</p><p>Paragraph A</p>"),"api-rules")
        self.assertIn("LEGAL_DOCUMENT_ORDER_CHANGED",legal.describe(a,b))
        c=legal.extract(fixture(extra="<p>Paragraph C</p><p>Paragraph A</p>"),"api-rules")
        self.assertIn("LEGAL_OTHER_TEXT_CHANGED",legal.describe(b,c))

    def test_wrong_document_and_interstitial(self):
        for body in (b"<title>Just a moment</title>captcha",b"<html><title>Login</title></html>",fixture().replace(b"<main>",b'<form action="/captcha"></form><main>')):
            with self.assertRaisesRegex(monitor.Unavailable,"legal-document-unverifiable"):
                monitor.normalize("legal",body,self.source)
        with self.assertRaises(ValueError):
            legal.extract(fixture(),"privacy")

    def test_baseline_and_confirmed_change(self):
        a=legal.extract(fixture(),"api-rules")
        b=legal.extract(fixture(clause="1.6. Пользователю запрещено хранить данные."),"api-rules")
        s,e=monitor.transition({},a,None,1,self.source)
        self.assertEqual(e,[])
        self.assertNotIn("baseline",s)
        s,e=monitor.transition(s,a,None,2,self.source)
        self.assertEqual(s["baseline"],a)
        self.assertEqual(e,[])
        s,e=monitor.transition(s,b,None,3,self.source)
        self.assertEqual(e,[])
        s,e=monitor.transition(s,b,None,4,self.source)
        self.assertEqual(s["baseline"],b)
        self.assertIn("LEGAL_RELEVANT_TEXT_CHANGED",e[0][1])

    def test_legacy_migration(self):
        old={"text_sha256":"a"*64}
        state_store.snapshot(old,"legal")
        a=legal.extract(fixture(),"api-rules")
        s,e=monitor.transition({"baseline":old},a,None,1,self.source)
        self.assertNotIn("baseline",s)
        self.assertEqual(e,[])
        s,e=monitor.transition(s,a,None,2,self.source)
        self.assertEqual(s["baseline"],a)
        self.assertEqual(e,[])

    def test_failure_retains_baseline(self):
        a=legal.extract(fixture(),"api-rules")
        s,e=monitor.transition({"baseline":a},None,"legal-document-unverifiable",1,self.source)
        s,e=monitor.transition(s,None,"legal-document-unverifiable",2,self.source)
        self.assertEqual(s["baseline"],a)
        self.assertEqual(e[0][0],"availability")

    def test_incident_without_baseline_recovers_only_after_matching_documents(self):
        value=legal.extract(fixture(),"api-rules")
        record={"incident":"legal-document-redirect","failure":"legal-document-redirect","failure_count":2}
        first,events=monitor.transition(record,value,None,10,self.source)
        self.assertEqual(events,[])
        self.assertEqual(first["incident"],record["incident"])
        self.assertEqual(first["candidate"],value)
        self.assertNotIn("baseline",first)
        state_store.validate({"version":1,"sources":{"vk-rules":first},"pending":[]},[self.source])
        second,events=monitor.transition(first,value,None,11,self.source)
        self.assertEqual([kind for kind,_ in events],["recovery"])
        self.assertIn("two consecutive",events[0][1])
        self.assertNotIn("incident",second)
        self.assertNotIn("candidate",second)
        self.assertEqual(second["baseline"],value)
        self.assertEqual(monitor.transition(second,value,None,12,self.source)[1],[])

    def test_recovery_requires_two_successes_even_for_unchanged_baseline(self):
        value=legal.extract(fixture(),"api-rules")
        record={"baseline":value,"incident":"network","failure":"network","failure_count":3}
        first,events=monitor.transition(record,value,None,10,self.source)
        self.assertEqual(events,[])
        self.assertEqual(first["baseline"],value)
        second,events=monitor.transition(first,value,None,11,self.source)
        self.assertEqual([kind for kind,_ in events],["recovery"])
        self.assertNotIn("incident",second)
        self.assertNotIn("candidate",second)

    def test_failure_or_changed_text_restarts_recovery_confirmation(self):
        a=legal.extract(fixture(),"api-rules")
        b=legal.extract(fixture(clause="1.6. Пользователю запрещено хранить данные."),"api-rules")
        record={"baseline":a,"incident":"network","failure":"network","failure_count":2}
        first,_=monitor.transition(record,b,None,10,self.source)
        failed,events=monitor.transition(first,None,"http-403",11,self.source)
        self.assertEqual(events,[])
        self.assertNotIn("candidate",failed)
        restarted,events=monitor.transition(failed,b,None,12,self.source)
        self.assertEqual(events,[])
        changed,events=monitor.transition(restarted,a,None,13,self.source)
        self.assertEqual(events,[])
        self.assertEqual(changed.get("candidate"),a)
        second,events=monitor.transition(changed,a,None,14,self.source)
        self.assertEqual([kind for kind,_ in events],["recovery"])
        self.assertEqual(second["baseline"],a)

    def test_confirmed_changed_document_recovers_and_reports_text_change_once(self):
        a=legal.extract(fixture(),"api-rules")
        b=legal.extract(fixture(clause="1.6. Пользователю запрещено хранить данные."),"api-rules")
        record={"baseline":a,"incident":"network","failure":"network","failure_count":2}
        first,_=monitor.transition(record,b,None,10,self.source)
        self.assertEqual(first["baseline"],a)
        second,events=monitor.transition(first,b,None,11,self.source)
        self.assertEqual([kind for kind,_ in events],["recovery","change"])
        self.assertEqual(second["baseline"],b)
        self.assertEqual(monitor.transition(second,b,None,12,self.source)[1],[])

    def test_legacy_baseline_does_not_skip_recovery_confirmation(self):
        value=legal.extract(fixture(),"api-rules")
        record={"baseline":{"text_sha256":"a"*64},"incident":"network"}
        first,events=monitor.transition(record,value,None,10,self.source)
        self.assertEqual(events,[])
        self.assertNotIn("baseline",first)
        second,events=monitor.transition(first,value,None,11,self.source)
        self.assertEqual([kind for kind,_ in events],["recovery"])
        self.assertEqual(second["baseline"],value)

    @patch("monitor.gh_api")
    @patch.dict("os.environ", {"GITHUB_RUN_ID":"123"})
    def test_legal_issue_explains_verification_gap_without_claiming_service_outage(self,gh):
        gh.side_effect=[[[]],{}]
        source={**self.source,"severity":"high","url":"https://dev.vk.ru/ru/rules","component":"VK API rules"}
        monitor.notify("owner/repo",source,"availability","legal-document-redirect","a"*64)
        body=gh.call_args.args[2]["body"]
        self.assertIn("does not establish that the document was removed",body)
        self.assertIn("two consecutive",body)
        self.assertIn("<!-- vk-monitor:"+"a"*64+" -->",body)

    def test_hash_integrity(self):
        a=legal.extract(fixture(),"api-rules")
        a["blocks"][0]["sha256"]="0"*64
        with self.assertRaises(ValueError):
            state_store.snapshot(a,"legal")

    def test_eight_documents_and_manual_mode(self):
        sources=monitor.load_config()
        self.assertEqual(len(sources),631)
        docs=monitor.select_mode(sources,"legal")
        self.assertEqual(len(docs),8)
        self.assertEqual(len({s["url"] for s in docs}),8)
        self.assertTrue(all(s["minutes"]==360 for s in docs))
        self.assertFalse(any(s["kind"]=="legal" for s in monitor.select_sources(sources,{},True,core_only=True)))

    @patch("monitor.time.sleep")
    @patch("monitor.read_source")
    def test_retry_unverified_content(self,read,sleep):
        read.side_effect=[b"<title>Loading</title>",fixture()]
        self.assertTrue(legal.valid(monitor.observe_source(self.source)))
        self.assertEqual(read.call_count,2)
        sleep.assert_called_once_with(3)


    def test_diagnostics_do_not_log_document_content(self):
        with self.assertRaises(legal.DocumentUnverified) as caught:
            legal.extract(b"<html><title>VK</title><div>shell</div></html>","terms")
        self.assertEqual(caught.exception.reason,"short")
        self.assertGreater(caught.exception.characters,0)

    def test_primary_documents_spaced_without_consuming_other_sources_budget(self):
        docs = [s for s in monitor.load_config() if s.get("legal_browser_primary")][:2]
        other = next(s for s in monitor.load_config() if s["id"] == "vk-rules")
        snap = legal.extract(fixture(),"api-rules")
        for budget, expected in [(100,[0,65,72]),(65,[0,7]),(20,[0,7])]:
            starts = []
            clock = [0]
            def advance(seconds):
                clock[0] += seconds
            def observe(source):
                starts.append(clock[0])
                advance(7)
                return snap
            with tempfile.TemporaryDirectory() as tmp, patch("monitor.load_config",return_value=[*docs,other]), \
                    patch("monitor.time.monotonic",side_effect=lambda: clock[0]), \
                    patch("monitor.time.time",side_effect=lambda: 1800000000+clock[0]), \
                    patch("monitor.time.sleep",side_effect=advance),patch("monitor.observe_source",side_effect=observe):
                path = Path(tmp)/"state.json"
                result = monitor.run(path,False,False,max_seconds=budget)
                self.assertEqual(starts,expected)
                self.assertEqual(result,budget==100)
                state = state_store.load(path,[*docs,other])
                self.assertIn(other["id"],state["sources"])
                if budget==100:
                    self.assertEqual(state["sources"][docs[1]["id"]]["checked_at"],1800000065)
                else:
                    self.assertNotIn(docs[1]["id"],state["sources"])

    def test_browser_primary_checks_official_url_without_http_preflight(self):
        docs = [s for s in monitor.load_config() if s.get("legal_browser_primary")]
        self.assertEqual({s["id"] for s in docs}, {
            "vk-legal-terms","vk-legal-privacy","vk-music-legal-terms",
            "vk-music-legal-privacy","vk-music-legal-license"})
        with patch("monitor.read_source") as read:
            for doc in docs:
                error = legal_browser.BrowserUnavailable("legal-browser-document-redirect")
                with patch("legal_browser.render",side_effect=error) as render:
                    with self.assertRaisesRegex(monitor.Unavailable,"legal-browser-document-redirect"):
                        monitor.observe_source(doc)
                    render.assert_called_once()
                    self.assertEqual(render.call_args.args[0],doc["url"])
            read.assert_not_called()

    def test_browser_primary_validates_text(self):
        doc = next(s for s in monitor.load_config() if s["id"]=="vk-legal-terms")
        body = fixture("Пользовательское соглашение ВКонтакте")
        with patch("legal_browser.render",side_effect=lambda url,extract,**kw:extract(body)):
            self.assertEqual(monitor.observe_source(doc),legal.extract(body,"terms"))

    def test_rendered_document_fallback(self):
        source={**self.source,"legal_browser":True,"url":"https://dev.vk.ru/ru/rules"}
        with patch("monitor.read_source",return_value=b"<title>VK</title><div>shell</div>") as read, patch("monitor.time.sleep"), patch("legal_browser.render",side_effect=lambda url,extract:extract(fixture())) as render:
            self.assertTrue(legal.valid(monitor.observe_source(source)))
            self.assertEqual(read.call_count,2)
            render.assert_called_once()

    def test_no_browser_on_explicit_challenge(self):
        source={**self.source,"legal_browser":True,"url":"https://dev.vk.ru/ru/rules"}
        with patch("monitor.read_source",return_value=b"<title>Just a moment</title>") as read, patch("monitor.time.sleep"), patch("legal_browser.render") as render:
            with self.assertRaises(monitor.Unavailable):
                monitor.observe_source(source)
            read.assert_called_once()
            render.assert_not_called()

    def test_browser_rejects_wrong_document_routes(self):
        expected="https://vk.com/legal/music_license"
        self.assertTrue(legal_browser.same_document(expected,"https://m.vk.com/legal/music_license"))
        for wrong in ("https://vk.com/terms","https://vk.com/login","https://vk.com/legal/music_license?act=other","https://vk.com.evil.example/legal/music_license","http://vk.com/legal/music_license","https://user@vk.com/legal/music_license"):
            self.assertFalse(legal_browser.same_document(expected,wrong))


    def test_async_browser_waits_for_stable_verified_text(self):
        url = "https://vk.com/terms"
        snapshot = legal.extract(fixture(),"api-rules")
        invalid = "<html><title>VK</title><div>shell</div></html>"
        valid = fixture().decode("utf-8")
        responses = ["about:blank",url,invalid,url,valid,url,url,valid,url]
        with patch("legal_browser.command",side_effect=responses) as cmd, patch("legal_browser.time.sleep"):
            result = legal_browser.wait_document(1,"/session/test",url,lambda body:legal.extract(body,"api-rules"),True)
        self.assertEqual(result,snapshot)
        self.assertEqual(cmd.call_count,len(responses))

    def test_navigation_waits_before_validation_without_accepting_other_pages(self):
        url = "https://vk.com/terms/music"
        for other in ("https://vk.com/login", "https://vk.com/terms", "https://vk.ru/blocked",
                      "https://vk.com/challenge?redirect=private", "https://vk.com/captcha",
                      "https://vk.ru/legal/music_license", "https://id.vk.com/step",
                      "https://vk.com.evil.example/step", "http://vk.com/step",
                      "https://user@vk.com/step", "https://vk.ru:8443/step"):
            with patch("legal_browser.command",side_effect=[None,other]) as cmd, patch("legal_browser.time.sleep") as sleep:
                with self.assertRaisesRegex(legal_browser.BrowserUnavailable,"document-redirect"):
                    legal_browser.navigate(1,"/session/test",url,self.fail,True)
                sleep.assert_called_once_with(3)
                self.assertEqual(cmd.call_count,2)
                self.assertEqual(cmd.call_args_list[0].args[3],{"url":url})
                self.assertEqual(cmd.call_args_list[1].args[2],"/session/test/url")

    def test_intermediate_vk_urls_are_polled_without_reading_or_following_links(self):
        url = "https://vk.com/terms/music"
        landing = "https://m.vk.ru/terms/music"
        steps = ["https://vk.ru/auth/transit?key=private", "https://vk.com/login/step?redirect=private"]
        replies = steps + [landing, "valid", landing] * 2
        with patch("legal_browser.command", side_effect=replies) as cmd, patch("legal_browser.time.sleep"), patch("builtins.print") as log:
            self.assertEqual(legal_browser.wait_document(1, "/s", url, bytes.decode, True), "valid")
        self.assertEqual([c.args[2] for c in cmd.call_args_list],
                         ["/s/url"] * 2 + ["/s/url", "/s/source", "/s/url"] * 2)
        self.assertTrue(all(c.args[1] == "GET" for c in cmd.call_args_list))
        self.assertNotIn("private", str(log.call_args_list))
        self.assertNotIn("transit", str(log.call_args_list))

    def test_intermediate_vk_url_cannot_become_a_success_on_timeout(self):
        with patch("legal_browser.command", return_value="https://vk.ru/other") as cmd, patch("legal_browser.time.sleep"):
            with self.assertRaisesRegex(legal_browser.BrowserUnavailable, "document-redirect"):
                legal_browser.wait_document(1, "/s", "https://vk.com/privacy", self.fail, True)
        self.assertGreater(cmd.call_count, 1)
        self.assertLessEqual(cmd.call_count, 22)
        self.assertTrue(all(c.args[2] == "/s/url" for c in cmd.call_args_list))

    def test_intermediate_navigation_resets_stability_before_and_after_read(self):
        url = "https://vk.com/privacy"
        read = [url, "valid", url]
        for gap in (["https://vk.ru/step"], [url, "valid", "https://vk.ru/step"], ["about:blank"]):
            replies = read + gap + read * 2
            with patch("legal_browser.command", side_effect=replies) as cmd, patch("legal_browser.time.sleep"):
                self.assertEqual(legal_browser.wait_document(1, "/s", url, bytes.decode, True), "valid")
                self.assertEqual(cmd.call_count, len(replies))

    def test_synchronous_reader_still_rejects_intermediate_vk_url(self):
        with patch("legal_browser.command", return_value="https://vk.ru/step") as cmd:
            with self.assertRaisesRegex(legal_browser.BrowserUnavailable, "document-redirect"):
                legal_browser.wait_document(1, "/s", "https://vk.com/privacy", self.fail)
        self.assertEqual(cmd.call_count, 1)

    def test_late_redirect_discards_even_a_matching_second_read(self):
        url = "https://vk.com/terms/music"
        responses = [None,url,"document",url,url,"document","https://vk.com/terms"]
        with patch("legal_browser.command",side_effect=responses),patch("legal_browser.time.sleep"):
            with self.assertRaisesRegex(legal_browser.BrowserUnavailable,"document-redirect"):
                legal_browser.navigate(1,"/session/test",url,lambda _:{"document":"same"},True)

    def test_late_document_becomes_readable_within_bounded_window(self):
        url = "https://vk.com/terms/music"
        responses = [None] + [url,"shell"]*14 + [url,"document",url]*2
        def extract(body):
            if body == b"shell":
                raise ValueError()
            return {"document":"verified"}
        with patch("legal_browser.command",side_effect=responses),patch("legal_browser.time.sleep"):
            self.assertEqual(legal_browser.navigate(1,"/session/test",url,extract,True),
                             {"document":"verified"})

    def test_async_browser_rejects_redirect_and_challenge(self):
        url = "https://vk.com/terms"
        with patch("legal_browser.command",return_value="https://vk.com/login"), patch("legal_browser.time.sleep"):
            with self.assertRaisesRegex(legal_browser.BrowserUnavailable,"document-redirect"):
                legal_browser.wait_document(1,"/session/test",url,lambda body:legal.extract(body,"terms"),True)
        with patch("legal_browser.command",side_effect=[url,"<title>Just a moment</title>"]), patch("legal_browser.time.sleep"):
            with self.assertRaisesRegex(legal_browser.BrowserUnavailable,"challenge"):
                legal_browser.wait_document(1,"/session/test",url,lambda body:legal.extract(body,"terms"),True)

    def test_same_document_alternate_only_on_recoverable_failure(self):
        url = "https://vk.com/terms"
        alternate = "https://m.vk.com/terms"
        value = {"verified": True}
        extract = lambda body: value
        with patch("legal_browser.render",side_effect=[legal_browser.BrowserUnavailable("legal-browser-navigation-timeout"),value]) as render:
            self.assertEqual(legal_browser.render_with_alternate(url,extract,[alternate]),value)
            self.assertEqual(render.call_count,2)
            render.assert_called_with(alternate,extract,asynchronous=True)
        for failure in ("legal-browser-challenge","legal-browser-access-denied","legal-browser-document-redirect"):
            with patch("legal_browser.render",side_effect=legal_browser.BrowserUnavailable(failure)) as render:
                with self.assertRaisesRegex(legal_browser.BrowserUnavailable,failure):
                    legal_browser.render_with_alternate(url,extract,[alternate])
                render.assert_called_once()
        with patch("legal_browser.render") as render:
            with self.assertRaisesRegex(legal_browser.BrowserUnavailable,"invalid-alternate"):
                legal_browser.render_with_alternate(url,extract,["https://vk.com/privacy"])
            render.assert_not_called()

    def test_webdriver_error_categories(self):
        import json
        cases = [
            ("timeout","", "legal-browser-navigation-timeout"),
            ("unknown error","net::ERR_CONNECTION_RESET","legal-browser-network"),
            ("unknown error","net::ERR_CERT_AUTHORITY_INVALID","legal-browser-access-denied"),
            ("session not created","unexpected details","legal-browser-session-failed"),
        ]
        for error,message,reason in cases:
            with self.subTest(error=error,message=message), patch("legal_browser.http.client.HTTPConnection") as factory:
                response = factory.return_value.getresponse.return_value
                response.status = 500
                response.read.return_value = json.dumps({"value":{"error":error,"message":message}}).encode()
                with self.assertRaisesRegex(legal_browser.BrowserUnavailable,reason):
                    legal_browser.command(1,"POST","/session/test/url",{"url":"https://vk.com/terms"})

    def test_only_problematic_documents_use_async_alternates(self):
        configured = {s["id"]:s for s in monitor.load_config() if s["kind"]=="legal"}
        selected = {name for name,s in configured.items() if s.get("legal_browser_async")}
        self.assertEqual(selected,{"vk-legal-terms","vk-legal-privacy","vk-music-legal-license","vk-music-legal-privacy","vk-music-legal-terms"})
        paths = {
            "vk-legal-terms": "/terms",
            "vk-legal-privacy": "/privacy",
            "vk-music-legal-terms": "/terms/music",
            "vk-music-legal-license": "/legal/music_license",
            "vk-music-legal-privacy": "/legal/vkmusic_privacy",
        }
        for name, path in paths.items():
            source = configured[name]
            host = "vk.com" if path in {"/terms/music", "/legal/vkmusic_privacy"} else "vk.ru"
            self.assertEqual(source["url"], "https://" + host + path)
            self.assertEqual(source["legal_alternate_urls"], ["https://m.vk.ru" + path])
            self.assertTrue(legal_browser.same_document(source["url"], source["legal_alternate_urls"][0]))

    def test_mobile_retry_after_intermediate_timeout_reads_only_the_requested_document(self):
        primary = "https://vk.ru/terms/music"
        mobile = "https://m.vk.ru/terms/music"
        replies = ["https://vk.ru/transit"] * 22 + [mobile, "valid", mobile] * 2

        def render(url, extract, asynchronous):
            return legal_browser.wait_document(1, "/s", url, extract, asynchronous)

        with patch("legal_browser.command", side_effect=replies) as cmd, patch("legal_browser.time.sleep"), \
                patch("legal_browser.render", side_effect=render) as attempts:
            result = legal_browser.render_with_alternate(primary, bytes.decode, [mobile])
        self.assertEqual(result, "valid")
        self.assertEqual([call.args[0] for call in attempts.call_args_list], [primary, mobile])
        self.assertEqual(sum(call.args[2] == "/s/source" for call in cmd.call_args_list), 2)

    def test_mobile_fallback_stops_after_two_network_failures(self):
        with patch("legal_browser.render", side_effect=legal_browser.BrowserUnavailable("legal-browser-network")) as render:
            with self.assertRaisesRegex(legal_browser.BrowserUnavailable, "legal-browser-network"):
                legal_browser.render_with_alternate("https://vk.ru/privacy", self.fail, ["https://m.vk.ru/privacy"])
            self.assertEqual(render.call_count, 2)


    def test_exact_music_route_equivalence(self):
        for ident in ("music_license","vkmusic_privacy"):
            original="https://vk.com/legal/"+ident
            for alias in ("https://vk.ru/legal?act="+ident,
                          "https://m.vk.com/legal/"+ident+"?lang=0",
                          "https://vk.com/legal?lang=ru&act="+ident):
                self.assertTrue(legal_browser.same_document(original,alias))
            other="vkmusic_privacy" if ident=="music_license" else "music_license"
            for wrong in ("https://vk.com/legal?act="+other,
                          "https://vk.com/legal?act="+ident+"&act="+other,
                          "https://vk.com/legal?act="+ident+"&redirect=login",
                          "https://vk.com/legal?act="+ident+"&lang=en",
                          "https://vk.com/legal?act=other",
                          "https://vk.com/legal",
                          "https://vk.com/terms/music",
                          "https://id.vk.com/legal?act="+ident):
                self.assertFalse(legal_browser.same_document(original,wrong))

    def test_redirect_diagnostics_are_sanitized(self):
        value=legal_browser.redirect_diagnostic("https://vk.com/legal?act=music_license&token=secret&redirect=https://example.com/private")
        self.assertIn("host=vk.com",value)
        self.assertIn("path=/legal",value)
        self.assertIn("act=music_license",value)
        self.assertNotIn("secret",value)
        self.assertNotIn("example.com",value)
        self.assertNotIn("private",value)
        self.assertNotIn("secret",legal_browser.redirect_diagnostic("https://vk.com/account/secret"))


    def test_published_music_terms_are_distinct(self):
        docs={s["id"]:s for s in monitor.select_mode(monitor.load_config(),"legal")}
        terms=docs["vk-music-legal-terms"]
        license=docs["vk-music-legal-license"]
        self.assertEqual(terms["url"],"https://vk.com/terms/music")
        self.assertEqual(terms["legal_document"],"music-terms")
        self.assertFalse(legal_browser.same_document(license["url"],terms["url"]))
        body=fixture(title="Условия использования VK Музыка")
        self.assertTrue(legal.valid(legal.extract(body,"music-terms")))
        with self.assertRaises(ValueError):
            legal.extract(fixture(title="Условия использования VK"),"music-terms")
