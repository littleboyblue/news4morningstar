import unittest
from unittest import mock

from bs4 import BeautifulSoup

import crawler


class TestDateValidation(unittest.TestCase):
    def test_invalid_dates_rejected(self):
        self.assertIsNone(crawler._norm_date(crawler.DATE_RE.search("2026-13-45")))
        self.assertIsNone(crawler._norm_date(crawler.DATE_RE.search("2026-02-30")))
        self.assertIsNone(crawler._date_from_url("https://x.example/20261345/a.html"))

    def test_valid_dates_accepted(self):
        self.assertEqual(crawler._norm_date(crawler.DATE_RE.search("2026年9月8日")), "2026-09-08")
        self.assertEqual(crawler._date_from_url("https://x.example/2026-09/08/a.html"), "2026-09-08")


class TestSanitizer(unittest.TestCase):
    def _html(self, inner):
        node = BeautifulSoup(f"<div>{inner}</div>", "lxml").find("div")
        return crawler._build_content_html(node, title="测试标题行")

    def test_script_removed_with_content(self):
        out = self._html('<p onclick="alert(1)">正文段落内容</p><script>alert(2)</script>')
        self.assertNotIn("alert", out)
        self.assertNotIn("onclick", out)
        self.assertIn("正文段落内容", out)

    def test_no_nested_paragraphs(self):
        out = self._html('<div><p>第一段正文</p><p>第二段正文</p></div>')
        self.assertNotIn("<p><p>", out)
        self.assertIn("<p>第一段正文</p>", out)

    def test_link_unwrapped_and_attrs_stripped(self):
        out = self._html('<p><a href="javascript:alert(1)" style="color:red">点我</a></p>')
        self.assertNotIn("javascript:", out)
        self.assertNotIn("href", out)
        self.assertIn("点我", out)

    def test_leaf_div_becomes_paragraph(self):
        out = self._html('<div><div>叶子文本段落内容</div></div>')
        self.assertEqual(out, "<p>叶子文本段落内容</p>")

    def test_heading_attrs_stripped(self):
        out = self._html('<h2 style="x">章节标题</h2><p>正文内容，足够长。</p>')
        self.assertIn("<h2>章节标题</h2>", out)


LIST_URL = "https://example.gov.cn/list/index.html"
DETAIL_NEW = "https://example.gov.cn/art/20261201/new001.html"
DETAIL_OLD = "https://example.gov.cn/art/20260101/old001.html"

LIST_HTML_TWO_PAGES = {
    "https://example.gov.cn/a/index.html": (
        '<html><body><ul><li><a href="/x/20260101/a1.html">一月旧闻标题足够长甲</a>'
        '<span>2026-01-01</span></li></ul></body></html>'
    ),
    "https://example.gov.cn/b/index.html": (
        '<html><body><ul><li><a href="/x/20261201/b1.html">十二月新闻标题足够长乙</a>'
        '<span>2026-12-01</span></li></ul></body></html>'
    ),
}

DETAIL_HTML = (
    "<html><head><title>详情</title></head><body>"
    "<h1>详情页标题足够长</h1>"
    '<div class="article-content"><p>正文第一段，内容足够长，包含电力相关信息。</p>'
    "<p>正文第二段，继续补充说明相关情况。</p></div></body></html>"
)


class TestCrawlSite(unittest.TestCase):
    """crawl_site 集成（mock 网络与 LLM，临时 DB 见 test_db 的夹具模式）"""

    def setUp(self):
        import os
        import tempfile

        import db
        self._db = db
        self._tmp = tempfile.TemporaryDirectory()
        self._old_path = db.DB_PATH
        conn = getattr(db._local, "conn", None)
        if conn is not None:
            conn.close()
            del db._local.conn
        db.DB_PATH = os.path.join(self._tmp.name, "test.db")
        db.init_db()
        self.fetched = []

    def tearDown(self):
        db = self._db
        conn = getattr(db._local, "conn", None)
        if conn is not None:
            conn.close()
            del db._local.conn
        db.DB_PATH = self._old_path
        self._tmp.cleanup()

    def _fake_fetch(self, two_pages=False):
        def fetch(url, retries=2):
            self.fetched.append(url)
            if two_pages and url in LIST_HTML_TWO_PAGES:
                return LIST_HTML_TWO_PAGES[url]
            if url in ("https://example.gov.cn/a/index.html",
                       "https://example.gov.cn/b/index.html"):
                return LIST_HTML_TWO_PAGES[url]
            return DETAIL_HTML
        return fetch

    def test_existing_url_skipped_before_detail_fetch(self):
        db = self._db
        db.insert_article({
            "url": DETAIL_OLD, "title": "一月旧闻标题足够长甲", "source": "测试源",
            "category": "其他", "publish_date": "2026-01-01",
        })
        list_html = (
            '<html><body><ul>'
            f'<li><a href="{DETAIL_OLD}">一月旧闻标题足够长甲</a><span>2026-01-01</span></li>'
            f'<li><a href="{DETAIL_NEW}">十二月新闻标题足够长乙</a><span>2026-12-01</span></li>'
            "</ul></body></html>"
        )

        def fetch(url, retries=2):
            self.fetched.append(url)
            return list_html if url == LIST_URL else DETAIL_HTML

        site = {"name": "测试源", "urls": [LIST_URL], "power_site": True}
        with mock.patch.object(crawler, "_fetch", side_effect=fetch), \
                mock.patch.object(crawler, "classify_and_guidance",
                                  return_value=("其他", "低", "无关")):
            new, found, skipped = crawler.crawl_site(site)
        self.assertEqual((new, found, skipped), (1, 2, 1))
        self.assertNotIn(DETAIL_OLD, self.fetched)  # 已收录的不应再抓详情
        self.assertIn(DETAIL_NEW, self.fetched)

    def test_global_date_sort_before_truncation(self):
        # 两列表页各有一条：先出现的一月旧闻不应挤掉十二月新闻（MAX=1 时）
        site = {"name": "测试源", "power_site": True,
                "urls": list(LIST_HTML_TWO_PAGES)}
        with mock.patch.object(crawler, "_fetch", side_effect=self._fake_fetch(True)), \
                mock.patch.object(crawler, "classify_and_guidance",
                                  return_value=("其他", "低", "无关")), \
                mock.patch.object(crawler, "MAX_PER_SITE", 1):
            new, found, skipped = crawler.crawl_site(site)
        self.assertEqual(new, 1)
        rows = self._db.get_conn().execute("SELECT title FROM articles").fetchall()
        self.assertEqual([r["title"] for r in rows], ["十二月新闻标题足够长乙"])

    def test_disabled_site_skipped(self):
        site = {"name": "停用源", "urls": [LIST_URL], "power_site": True, "enabled": False}
        with mock.patch.object(crawler, "_fetch") as fetch:
            self.assertEqual(crawler.crawl_site(site), (0, 0, 0))
            fetch.assert_not_called()

    def test_rejected_url_skipped_before_detail_fetch(self):
        self._db.record_rejected_url(DETAIL_OLD, source="测试源", title="一月旧闻")
        list_html = (
            '<html><body><ul>'
            f'<li><a href="{DETAIL_OLD}">一月旧闻标题足够长甲</a><span>2026-01-01</span></li>'
            "</ul></body></html>"
        )

        def fetch(url, retries=2):
            self.fetched.append(url)
            return list_html if url == LIST_URL else DETAIL_HTML

        site = {"name": "测试源", "urls": [LIST_URL], "power_site": False}
        with mock.patch.object(crawler, "_fetch", side_effect=fetch):
            new, found, skipped = crawler.crawl_site(site)
        self.assertEqual((new, found, skipped), (0, 1, 1))
        self.assertNotIn(DETAIL_OLD, self.fetched)

    def test_process_records_rejection_in_negative_cache(self):
        site = {"name": "测试源", "power_site": False}
        item = {"url": DETAIL_NEW, "title": "住房品质提升实施方案通知",
                "publish_date": "2026-12-01"}
        with mock.patch.object(crawler, "_fetch", return_value=DETAIL_HTML):
            self.assertIsNone(crawler._process_article(item, site))
        self.assertEqual(self._db.recently_rejected_urls([DETAIL_NEW]), {DETAIL_NEW})
        self.assertEqual(self._db.existing_urls([DETAIL_NEW]), set())


class TestHostGate(unittest.TestCase):
    def setUp(self):
        crawler._reset_host_gates_for_tests()

    def tearDown(self):
        crawler._reset_host_gates_for_tests()

    def test_same_host_requests_are_spaced(self):
        import time
        with mock.patch.object(crawler, "HOST_MIN_INTERVAL", 0.25):
            start = time.monotonic()
            crawler._wait_for_host("https://a.gov.cn/1")
            crawler._wait_for_host("https://a.gov.cn/2")
            elapsed = time.monotonic() - start
            self.assertGreaterEqual(elapsed, 0.24)
            # 不同 host 不相互等待
            start = time.monotonic()
            crawler._wait_for_host("https://b.gov.cn/1")
            self.assertLess(time.monotonic() - start, 0.1)

    def test_host_semaphore_limits_concurrency(self):
        with mock.patch.object(crawler, "HOST_MAX_CONCURRENCY", 2):
            sem = crawler._host_semaphore("a.gov.cn")
            self.assertTrue(sem.acquire(blocking=False))
            self.assertTrue(sem.acquire(blocking=False))
            self.assertFalse(sem.acquire(blocking=False))  # 第 3 个并发被限
            sem.release()
            sem.release()


if __name__ == "__main__":
    unittest.main()
