import os
import tempfile
import unittest

import db


class TestDB(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_path = db.DB_PATH
        conn = getattr(db._local, "conn", None)
        if conn is not None:
            conn.close()
            del db._local.conn
        db.DB_PATH = os.path.join(self._tmp.name, "test.db")
        db.init_db()

    def tearDown(self):
        conn = getattr(db._local, "conn", None)
        if conn is not None:
            conn.close()
            del db._local.conn
        db.DB_PATH = self._old_path
        self._tmp.cleanup()

    def _insert(self, url, title="标题足够长的文章示例", **kw):
        article = {"url": url, "title": title, "source": "测试源",
                   "category": "其他", "publish_date": "2026-09-01"}
        article.update(kw)
        return db.insert_article(article)

    def test_insert_dedup_and_existing_urls(self):
        self.assertTrue(self._insert("https://x.example/1.html"))
        self.assertFalse(self._insert("https://x.example/1.html"))  # URL 唯一去重
        found = db.existing_urls(["https://x.example/1.html", "https://x.example/2.html"])
        self.assertEqual(found, {"https://x.example/1.html"})

    def test_query_pagination_clamped(self):
        for i in range(3):
            self._insert(f"https://x.example/{i}.html")
        total, items = db.query_articles(page=0, page_size=999)
        self.assertEqual(total, 3)
        self.assertGreaterEqual(len(items), 1)
        total2, items2 = db.query_articles(page=-5, page_size=-1)
        self.assertEqual(total2, 3)
        self.assertEqual(len(items2), 1)  # page_size 夹紧到最小 1，下限不报错

    def test_keyword_like_wildcards_escaped(self):
        self._insert("https://x.example/pct.html", title="100%覆盖率提升方案")
        self._insert("https://x.example/plain.html", title="1000覆盖率提升方案")
        total, items = db.query_articles(keyword="100%")
        self.assertEqual(total, 1)
        self.assertIn("100%", items[0]["title"])

    def test_init_db_does_not_mark_running_by_default(self):
        log_id = db.log_start()
        db.init_db()  # 普通初始化不应误标进行中的抓取
        row = db.get_conn().execute(
            "SELECT status FROM crawl_log WHERE id=?", (log_id,)).fetchone()
        self.assertEqual(row["status"], "running")
        db.init_db(mark_interrupted=True)  # 仅常驻进程启动时显式标记
        row = db.get_conn().execute(
            "SELECT status FROM crawl_log WHERE id=?", (log_id,)).fetchone()
        self.assertEqual(row["status"], "interrupted")

    def test_close_conn_reopens(self):
        self._insert("https://x.example/close.html")
        db.close_conn()
        self.assertEqual(db.existing_urls(["https://x.example/close.html"]),
                         {"https://x.example/close.html"})

    def test_rejected_url_lifecycle(self):
        url = "https://x.example/rejected.html"
        self.assertEqual(db.recently_rejected_urls([url]), set())
        db.record_rejected_url(url, source="测试源", title="无关标题")
        self.assertEqual(db.recently_rejected_urls([url]), {url})
        # 重复记录不产生重复行
        db.record_rejected_url(url, source="测试源", title="无关标题")
        count = db.get_conn().execute(
            "SELECT COUNT(*) c FROM rejected_urls").fetchone()["c"]
        self.assertEqual(count, 1)
        # 到期后不再命中且可被清理
        db.get_conn().execute(
            "UPDATE rejected_urls SET expires_at='2000-01-01 00:00:00'")
        db.get_conn().commit()
        self.assertEqual(db.recently_rejected_urls([url]), set())
        self.assertEqual(db.prune_rejected_urls(), 1)
        # 过期记录清理后可重新记入
        db.record_rejected_url(url, source="测试源", title="无关标题")
        self.assertEqual(db.recently_rejected_urls([url]), {url})


if __name__ == "__main__":
    unittest.main()
