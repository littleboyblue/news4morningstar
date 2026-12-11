import json
import os
import tempfile
import unittest

import db
import export_static


def _row(title, publish_date=None, fetched_at=None):
    return {"title": title, "publish_date": publish_date, "fetched_at": fetched_at}


class TestShardByYear(unittest.TestCase):
    def test_grouping_order_and_unknown_last(self):
        rows = [
            _row("a", "2026-12-01", "2026-12-02 00:00:00"),
            _row("b", "2025-03-01", "2025-03-02 00:00:00"),
            _row("c", None, "2026-01-01 00:00:00"),   # 回退 fetched_at 年份
            _row("d", None, None),                    # 无日期 → unknown 置末
        ]
        shards = export_static.shard_articles_by_year(rows)
        self.assertEqual([y for y, _ in shards], ["2026", "2025", "unknown"])
        self.assertEqual([r["title"] for r in shards[0][1]], ["a", "c"])  # 组内保序


class TestExportSharding(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_path, self._old_public = db.DB_PATH, export_static.PUBLIC
        conn = getattr(db._local, "conn", None)
        if conn is not None:
            conn.close()
            del db._local.conn
        db.DB_PATH = os.path.join(self._tmp.name, "test.db")
        export_static.PUBLIC = os.path.join(self._tmp.name, "public")
        db.init_db()
        for i, (title, date) in enumerate([
                ("二〇二五年文章标题示例", "2025-05-01"),
                ("二〇二六年文章标题示例", "2026-06-01"),
                ("二〇二六年第二篇文章", "2026-01-01")]):
            db.insert_article({"url": f"https://x.example/{i}.html", "title": title,
                               "source": "测试源", "category": "其他",
                               "publish_date": date})

    def tearDown(self):
        conn = getattr(db._local, "conn", None)
        if conn is not None:
            conn.close()
            del db._local.conn
        db.DB_PATH, export_static.PUBLIC = self._old_path, self._old_public
        self._tmp.cleanup()

    def test_manifest_and_shards_written(self):
        export_static.main()
        data_dir = os.path.join(export_static.PUBLIC, "data")
        with open(os.path.join(data_dir, "index.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(manifest, {"total": 3,
                                    "shards": ["index-2026.json", "index-2025.json"]})
        with open(os.path.join(data_dir, "index-2026.json"), encoding="utf-8") as f:
            shard2026 = json.load(f)
        self.assertEqual([a["publish_date"] for a in shard2026],
                         ["2026-06-01", "2026-01-01"])  # 年内按发布时间倒序
        # 禁止抓取标识随导出进入 public/
        self.assertTrue(os.path.exists(os.path.join(export_static.PUBLIC, "robots.txt")))
        self.assertTrue(os.path.exists(os.path.join(export_static.PUBLIC, "_headers")))


if __name__ == "__main__":
    unittest.main()
