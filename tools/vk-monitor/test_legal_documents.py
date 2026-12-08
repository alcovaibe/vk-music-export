import json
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

    def test_hash_integrity(self):
        a=legal.extract(fixture(),"api-rules")
        a["blocks"][0]["sha256"]="0"*64
        with self.assertRaises(ValueError):
            state_store.snapshot(a,"legal")

    def test_seven_documents_and_manual_mode(self):
        sources=monitor.load_config()
        self.assertEqual(len(sources),628)
        docs=monitor.select_mode(sources,"legal")
        self.assertEqual(len(docs),7)
        self.assertEqual(len({s["url"] for s in docs}),7)
        self.assertTrue(all(s["minutes"]==360 for s in docs))
        self.assertFalse(any(s["kind"]=="legal" for s in monitor.select_sources(sources,{},True,core_only=True)))

    @patch("monitor.time.sleep")
    @patch("monitor.read_source")
    def test_retry_unverified_content(self,read,sleep):
        read.side_effect=[b"<title>Login</title>",fixture()]
        self.assertTrue(legal.valid(monitor.observe_source(self.source)))
        self.assertEqual(read.call_count,2)
        sleep.assert_called_once_with(3)


    def test_diagnostics_do_not_log_document_content(self):
        with self.assertRaises(legal.DocumentUnverified) as caught:
            legal.extract(b"<html><title>VK</title><div>shell</div></html>","terms")
        self.assertEqual(caught.exception.reason,"short")
        self.assertGreater(caught.exception.characters,0)

    def test_rendered_document_fallback(self):
        source={**self.source,"legal_browser":True,"url":"https://dev.vk.ru/ru/rules"}
        with patch("monitor.read_source",return_value=b"<title>VK</title><div>shell</div>") as read, patch("monitor.time.sleep"), patch("legal_browser.render",side_effect=lambda url,extract:extract(fixture())) as render:
            self.assertTrue(legal.valid(monitor.observe_source(source)))
            self.assertEqual(read.call_count,2)
            render.assert_called_once()

    def test_no_browser_on_explicit_challenge(self):
        source={**self.source,"legal_browser":True,"url":"https://dev.vk.ru/ru/rules"}
        with patch("monitor.read_source",return_value=b"<title>Just a moment</title>"), patch("monitor.time.sleep"), patch("legal_browser.render") as render:
            with self.assertRaises(monitor.Unavailable):
                monitor.observe_source(source)
            render.assert_not_called()

    def test_browser_rejects_wrong_document_routes(self):
        expected="https://vk.com/legal/music_license"
        self.assertTrue(legal_browser.same_document(expected,"https://m.vk.com/legal/music_license"))
        for wrong in ("https://vk.com/terms","https://vk.com/login","https://vk.com/legal/music_license?act=other","https://vk.com.evil.example/legal/music_license","http://vk.com/legal/music_license","https://user@vk.com/legal/music_license"):
            self.assertFalse(legal_browser.same_document(expected,wrong))
