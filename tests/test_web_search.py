import base64
import unittest
from unittest import mock
from types import SimpleNamespace
from tools.web_search import WebSearch

RSS = """<?xml version="1.0" encoding="utf-8"?><rss><channel>
<item><title>Python 3.13 &amp; новости</title><link>https://www.python.org/downloads/</link><description>Скачать &lt;b&gt;Python&lt;/b&gt;</description></item>
<item><title>Мусор</title><link>https://forum18.example/x</link><description>x</description></item>
<item><title></title><link>https://a.example</link></item>
</channel></rss>"""


class WebSearchTests(unittest.TestCase):
    def test_rss_without_lxml(self):
        r = WebSearch._filter(WebSearch.parse_rss(RSS))
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["title"], "Python 3.13 & новости")
        self.assertEqual(r[0]["url"], "https://www.python.org/downloads/")

    def test_rss_rejects_entity_expansion(self):
        bomb = (
            '<?xml version="1.0"?>'
            '<!DOCTYPE lolz ['
            '<!ENTITY lol "lol">'
            '<!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">'
            '<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">'
            ']>'
            '<rss><channel><item><title>&lol3;</title></item></channel></rss>'
        )
        resp = mock.Mock(status_code=200, text=bomb)
        with mock.patch("tools.web_search.requests.get", return_value=resp):
            result = WebSearch()._bing_rss("test", 5)
        self.assertEqual(result, [])   # бомба отклонена, поиск не падает

    def test_bad_rss(self):
        self.assertEqual(WebSearch.parse_rss("<rss><oops"), [])


    def test_unwrap_bing(self):
        target = "https://example.com/page?a=1"
        u = "a1" + base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")
        self.assertEqual(WebSearch.unwrap_bing(f"https://www.bing.com/ck/a?!&&p=x&u={u}&ntb=1"), target)
        self.assertIsNone(WebSearch.unwrap_bing("https://www.bing.com/ck/a?u=zzz"))
        self.assertEqual(WebSearch.unwrap_bing("https://example.com/"), "https://example.com/")

    def test_unwrap_ddg(self):
        self.assertEqual(WebSearch.unwrap_ddg("//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&rut=1"), "https://example.com/a")

    def test_public_url_guard(self):
        for bad in ("http://127.0.0.1:5000/", "http://localhost/", "http://192.168.1.1/", "http://10.0.0.5/", "file:///etc/passwd", "ftp://example.com"):
            self.assertFalse(WebSearch.is_public_url(bad), bad)
        self.assertTrue(WebSearch.is_public_url("http://8.8.8.8/"))

    def test_extract_text(self):
        html = b"<html><body><nav>menu</nav><article><p>" + ("Полезный текст страницы. " * 5).encode() + b"</p><p>short</p></article><script>x()</script></body></html>"
        text = WebSearch.extract_text(html, 500)
        self.assertIn("Полезный текст", text)
        self.assertNotIn("menu", text)
        self.assertNotIn("short", text)

    def test_fetch_blocks_redirect_to_private(self):
        ws = WebSearch()
        resp = mock.Mock(status_code=302, headers={"Location": "http://127.0.0.1:5000/"})
        with mock.patch("tools.web_search.requests.get", return_value=resp) as get, \
             mock.patch.object(WebSearch, "is_public_url", side_effect=lambda u: "127.0.0.1" not in u):
            self.assertEqual(ws.fetch_text("http://example.com/"), "")
            self.assertEqual(get.call_count, 1)  # на приватный адрес запрос не ушёл


if __name__ == "__main__":
    unittest.main()

class TestEnvProxyDisabled(unittest.TestCase):
    """Запросы не должны ходить через прокси из окружения: иначе _peer_is_public проверит IP прокси."""

    NO_PROXIES = {"http": None, "https": None, "all": None}

    def test_fetch_passes_no_proxies(self):
        class FakeResp:
            status_code = 200
            headers = {"Content-Type": "text/html"}
            def __init__(self):
                sock = SimpleNamespace(getpeername=lambda: ("93.184.216.34", 443))
                self.raw = SimpleNamespace(_connection=SimpleNamespace(sock=sock))
            def iter_content(self, n):
                yield b"<html><body><p>" + b"x" * 80 + b"</p></body></html>"
            def close(self):
                pass
        with mock.patch.object(WebSearch, "is_public_url", return_value=True), \
             mock.patch("tools.web_search.requests.get", return_value=FakeResp()) as get:
            WebSearch().fetch_text("https://example.com/page")
        self.assertEqual(get.call_args.kwargs.get("proxies"), self.NO_PROXIES)

    def test_search_passes_no_proxies(self):
        resp = mock.Mock(status_code=200, text="<html></html>")
        with mock.patch("tools.web_search.requests.get", return_value=resp) as get:
            WebSearch()._bing("python", 5)
        self.assertEqual(get.call_args.kwargs.get("proxies"), self.NO_PROXIES)

class TestPeerCheck(unittest.TestCase):
    @staticmethod
    def _resp(ip):
        sock = SimpleNamespace(getpeername=lambda: (ip, 443))
        return SimpleNamespace(raw=SimpleNamespace(_connection=SimpleNamespace(sock=sock)))

    def test_public_peer_allowed(self):
        self.assertTrue(WebSearch._peer_is_public(self._resp("93.184.216.34")))

    def test_private_peers_blocked(self):
        for ip in ("127.0.0.1", "192.168.1.1", "10.0.0.5", "172.16.0.1", "::1", "169.254.169.254"):
            self.assertFalse(WebSearch._peer_is_public(self._resp(ip)), ip)

    def test_missing_socket_fails_closed(self):
        resp = SimpleNamespace(raw=SimpleNamespace(_connection=SimpleNamespace(sock=None)))
        self.assertFalse(WebSearch._peer_is_public(resp))

    def test_fetch_text_rejects_rebound_connection_without_reading_body(self):
        read = []
        class FakeResp:
            status_code = 200
            headers = {"Content-Type": "text/html"}
            def __init__(self):
                sock = SimpleNamespace(getpeername=lambda: ("127.0.0.1", 443))
                self.raw = SimpleNamespace(_connection=SimpleNamespace(sock=sock))
            def iter_content(self, n):
                read.append(True)
                yield b"SECRET"
            def close(self):
                pass
        with mock.patch.object(WebSearch, "is_public_url", return_value=True), \
             mock.patch("tools.web_search.requests.get", return_value=FakeResp()):
            self.assertEqual(WebSearch().fetch_text("http://rebind.test/history"), "")
        self.assertEqual(read, [])
