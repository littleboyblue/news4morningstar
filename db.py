"""SQLite 数据层"""
import os
import sqlite3
import threading
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "data", "power_news.db")

_local = threading.local()


def get_conn():
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        _local.conn = conn
    return conn


def close_conn():
    """关闭当前线程的连接（供短生命周期工作线程在任务结束时调用，避免连接泄漏）"""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        finally:
            del _local.conn


def init_db(mark_interrupted=False):
    """建表/补列；mark_interrupted=True 时将残留的 running 抓取日志标记为 interrupted。

    该标记只应由常驻进程（app.py）启动时执行：回填/导出等脚本若在抓取进行中
    调用 init_db()，会把正在运行的日志误标为中断。
    """
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = get_conn()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            source TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT '其他',
            publish_date TEXT,
            summary TEXT,
            content TEXT,
            fetched_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_articles_category ON articles(category);
        CREATE INDEX IF NOT EXISTS idx_articles_source ON articles(source);
        CREATE INDEX IF NOT EXISTS idx_articles_date ON articles(publish_date DESC);

        CREATE TABLE IF NOT EXISTS crawl_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL DEFAULT 'running',
            new_count INTEGER DEFAULT 0,
            total_count INTEGER DEFAULT 0,
            message TEXT
        );

        -- 负缓存：被相关性过滤拒绝的 URL 在 TTL 内不再重复抓详情
        CREATE TABLE IF NOT EXISTS rejected_urls (
            url TEXT PRIMARY KEY,
            source TEXT,
            title TEXT,
            reason TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        );
        """
    )
    conn.commit()
    # 兼容旧库：补充指导价值分析字段
    for col, ddl in [("guidance_level", "TEXT"), ("guidance_reason", "TEXT"),
                     ("attachments", "TEXT"), ("content_html", "TEXT")]:
        try:
            conn.execute(f"ALTER TABLE articles ADD COLUMN {col} {ddl}")
        except sqlite3.OperationalError:
            pass  # 列已存在
    conn.commit()
    if mark_interrupted:
        # 上次进程异常退出时会残留 running 状态的抓取日志，标记为 interrupted
        conn.execute(
            "UPDATE crawl_log SET status='interrupted', "
            "finished_at=COALESCE(finished_at, ?) WHERE status='running'",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),))
        conn.commit()


def insert_article(article):
    """article: dict(url,title,source,category,publish_date,summary,content). 返回是否为新记录"""
    conn = get_conn()
    try:
        conn.execute(
            """INSERT INTO articles (url,title,source,category,publish_date,summary,content,guidance_level,guidance_reason,attachments,content_html,fetched_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                article["url"],
                article["title"],
                article["source"],
                article["category"],
                article.get("publish_date"),
                article.get("summary"),
                article.get("content"),
                article.get("guidance_level"),
                article.get("guidance_reason"),
                article.get("attachments"),
                article.get("content_html"),
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False


def _urls_in_table(table, urls, condition="", params=()):
    """table 仅内部字面量（articles/rejected_urls），urls 一律参数绑定"""
    found = set()
    urls = [u for u in dict.fromkeys(urls) if u]
    conn = get_conn()
    for i in range(0, len(urls), 500):
        chunk = urls[i:i + 500]
        placeholders = ",".join("?" * len(chunk))
        found.update(r["url"] for r in conn.execute(
            f"SELECT url FROM {table} WHERE url IN ({placeholders}){condition}",
            (*chunk, *params)))
    return found


def existing_urls(urls):
    """返回 urls 中已在库内的集合（供爬虫在抓取详情前预过滤，避免重复请求与 LLM 调用）"""
    return _urls_in_table("articles", urls)


REJECTED_TTL_DAYS = 30


def _now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def record_rejected_url(url, source=None, title=None, reason="not_power_related",
                        ttl_days=REJECTED_TTL_DAYS):
    """记入负缓存：该 URL 已判定不相关，TTL 内跳过详情抓取；过期后允许重新判定。

    重复记录时若原记录已过期则重置 first_seen_at，否则仅更新 last_seen_at/到期时间。
    """
    if not url:
        return
    now_dt = datetime.now()
    now = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    expires = (now_dt + timedelta(days=ttl_days)).strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    conn.execute(
        """INSERT INTO rejected_urls (url,source,title,reason,first_seen_at,last_seen_at,expires_at)
           VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(url) DO UPDATE SET
             source=excluded.source, title=excluded.title, reason=excluded.reason,
             first_seen_at=CASE WHEN rejected_urls.expires_at <= excluded.last_seen_at
                                THEN excluded.last_seen_at ELSE rejected_urls.first_seen_at END,
             last_seen_at=excluded.last_seen_at, expires_at=excluded.expires_at""",
        (url, source, title, reason, now, now, expires),
    )
    conn.commit()


def recently_rejected_urls(urls):
    """返回 urls 中仍在负缓存 TTL 内的集合"""
    return _urls_in_table("rejected_urls", urls, " AND expires_at > ?", (_now_str(),))


def prune_rejected_urls():
    """删除已过期的负缓存记录，返回删除行数"""
    conn = get_conn()
    cur = conn.execute("DELETE FROM rejected_urls WHERE expires_at <= ?", (_now_str(),))
    conn.commit()
    return cur.rowcount


def _escape_like(keyword):
    return keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def query_articles(category=None, source=None, keyword=None, date_from=None,
                   date_to=None, guidance=None, page=1, page_size=20):
    where, params = [], []
    if guidance:
        where.append("guidance_level = ?")
        params.append(guidance)
    if category and category != "全部":
        where.append("category = ?")
        params.append(category)
    if source and source != "全部":
        where.append("source = ?")
        params.append(source)
    if keyword:
        where.append("(title LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\')")
        like = f"%{_escape_like(keyword)}%"
        params += [like, like]
    if date_from:
        where.append("publish_date >= ?")
        params.append(date_from)
    if date_to:
        where.append("publish_date <= ?")
        params.append(date_to)
    page = max(1, int(page or 1))
    page_size = min(100, max(1, int(page_size or 20)))
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    conn = get_conn()
    total = conn.execute(f"SELECT COUNT(*) c FROM articles {clause}", params).fetchone()["c"]
    rows = conn.execute(
        f"""SELECT id,url,title,source,category,publish_date,summary,guidance_level,guidance_reason,fetched_at
            FROM articles {clause}
            ORDER BY COALESCE(publish_date, fetched_at) DESC, id DESC
            LIMIT ? OFFSET ?""",
        params + [page_size, (page - 1) * page_size],
    ).fetchall()
    return total, [dict(r) for r in rows]


def get_article(article_id):
    row = get_conn().execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
    return dict(row) if row else None


def query_day_counts(month):
    """返回某月每天有记录的条数: {'2026-09-24': 15, ...}"""
    rows = get_conn().execute(
        "SELECT publish_date d, COUNT(*) c FROM articles "
        "WHERE publish_date LIKE ? GROUP BY publish_date",
        (month + "%",)).fetchall()
    return {r["d"]: r["c"] for r in rows if r["d"]}


def get_stats():
    conn = get_conn()
    by_cat = [dict(r) for r in conn.execute(
        "SELECT category, COUNT(*) count FROM articles GROUP BY category ORDER BY count DESC")]
    by_src = [dict(r) for r in conn.execute(
        "SELECT source, COUNT(*) count FROM articles GROUP BY source ORDER BY count DESC")]
    total = conn.execute("SELECT COUNT(*) c FROM articles").fetchone()["c"]
    last = conn.execute(
        "SELECT * FROM crawl_log ORDER BY id DESC LIMIT 1").fetchone()
    guidance = conn.execute(
        "SELECT COUNT(*) c FROM articles WHERE guidance_level='高'").fetchone()["c"]
    return {
        "total": total,
        "by_category": by_cat,
        "by_source": by_src,
        "guidance_high": guidance,
        "last_crawl": dict(last) if last else None,
    }


def log_start():
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO crawl_log (started_at,status) VALUES (?, 'running')",
        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),),
    )
    conn.commit()
    return cur.lastrowid


def log_finish(log_id, status, new_count, total_count, message=""):
    conn = get_conn()
    conn.execute(
        "UPDATE crawl_log SET finished_at=?, status=?, new_count=?, total_count=?, message=? WHERE id=?",
        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), status, new_count, total_count, message, log_id),
    )
    conn.commit()
