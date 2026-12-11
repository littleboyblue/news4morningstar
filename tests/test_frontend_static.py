import os
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(BASE, rel), encoding="utf-8") as f:
        return f.read()


class TestFrontendStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = _read("static/app.js")
        cls.html = _read("static/index.html")
        cls.robots = _read("static/robots.txt")
        cls.headers = _read("static/_headers")

    def test_api_checks_http_status(self):
        self.assertIn("if (!r.ok) throw", self.js)

    def test_filter_names_escaped(self):
        self.assertIn("${esc(name)}", self.js)

    def test_no_inline_event_handlers(self):
        self.assertNotIn("onclick=", self.html)
        self.assertIn('id="modalClose"', self.html)
        self.assertIn('id="modalMask"', self.html)
        self.assertIn("$('#modalClose').onclick = closeModal", self.js)

    def test_no_stale_source_count(self):
        self.assertNotIn("13 家", self.html)
        self.assertNotIn("12 家", self.html)

    def test_noindex_meta_tags(self):
        self.assertIn('<meta name="robots" content="noindex, nofollow', self.html)
        self.assertIn('name="googlebot"', self.html)
        self.assertIn('name="bingbot"', self.html)

    def test_visible_noindex_note(self):
        self.assertIn('class="noindex-note"', self.html)
        self.assertIn("禁止收录", self.html)

    def test_robots_txt_disallows_all(self):
        self.assertIn("User-agent: *\nDisallow: /", self.robots)
        self.assertIn("User-agent: GPTBot", self.robots)  # AI 爬虫显式声明
        self.assertNotIn("Sitemap:", self.robots)  # 不向搜索引擎广播站点地图

    def test_headers_x_robots_tag(self):
        self.assertIn("X-Robots-Tag:", self.headers)
        self.assertIn("noindex", self.headers)
        self.assertIn("/*", self.headers)  # 全站（含 data JSON）覆盖

    def test_export_copies_robots_artifacts(self):
        import export_static
        self.assertIn("robots.txt", export_static.FRONTEND_FILES)
        self.assertIn("_headers", export_static.FRONTEND_FILES)

    def test_csp_header_restrictive(self):
        self.assertIn("Content-Security-Policy:", self.headers)
        self.assertIn("script-src 'self'", self.headers)
        self.assertIn("frame-ancestors 'none'", self.headers)
        self.assertIn("object-src 'none'", self.headers)
        self.assertNotIn("'unsafe-inline'", self.headers)
        self.assertNotIn("'unsafe-eval'", self.headers)

    def test_no_inline_style_or_script(self):
        # CSP style-src/script-src 'self' 要求无内联 style/script（图标 data URI 除外）
        self.assertNotIn('style="', self.html)
        self.assertNotIn('style="', self.js)
        self.assertNotIn("<style", self.html)

    def test_article_index_sharded_loading(self):
        self.assertIn("loadArticleIndex", self.js)
        self.assertIn("manifest.shards", self.js)
        self.assertIn("Array.isArray(manifest)", self.js)  # 兼容旧索引格式


if __name__ == "__main__":
    unittest.main()
