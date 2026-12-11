"""把 SQLite 数据导出为静态站点（public/），供 Cloudflare Pages 托管。

用法：
    python export_static.py

产物：
    public/index.html          前端页面（资源路径改写为相对路径）
    public/app.js / style.css
    public/robots.txt          禁止抓取声明（全站 Disallow）
    public/_headers            Pages 响应头（X-Robots-Tag 禁止收录）
    public/data/index.json     索引清单 manifest（{total, shards:[分片文件名]}）
    public/data/index-<年份>.json  文章元数据分片（按发布年分组，年内按发布时间倒序）
    public/data/articles/<id>.json  每篇文章详情（正文/富文本/附件）
    public/data/day_counts.json   每天有记录的条数（侧栏日历用）
    public/data/stats.json        分类/来源统计、上次抓取信息
"""
import json
import os
import shutil

import db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.join(BASE_DIR, "public")

INDEX_FIELDS = ("id", "title", "source", "category", "publish_date",
                "summary", "guidance_level", "fetched_at")

# 从 static/ 拷贝到 public/ 的前端文件（含禁止抓取的 robots.txt 与 _headers）
FRONTEND_FILES = ("index.html", "app.js", "style.css", "robots.txt", "_headers")


def write_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def shard_articles_by_year(rows):
    """按 COALESCE(publish_date, fetched_at) 的年份分组（保持输入的全局排序），
    返回 [(年份, [行...]), ...]（年份倒序，无日期归入 "unknown" 并置于最后）。"""
    shards = {}
    for r in rows:
        date = r["publish_date"] or r["fetched_at"] or ""
        year = date[:4] if len(date) >= 4 and date[:4].isdigit() else "unknown"
        shards.setdefault(year, []).append(r)
    years = sorted((y for y in shards if y != "unknown"), reverse=True)
    if "unknown" in shards:
        years.append("unknown")
    return [(y, shards[y]) for y in years]


def _swap_into_place(tmp_public):
    """原子替换 PUBLIC：构建在临时目录，成功后整体切换，失败则保留旧产物"""
    old_public = PUBLIC + ".old"
    if os.path.exists(old_public):
        shutil.rmtree(old_public)
    if os.path.exists(PUBLIC):
        os.rename(PUBLIC, old_public)
    try:
        os.rename(tmp_public, PUBLIC)
    except Exception:
        if os.path.exists(old_public) and not os.path.exists(PUBLIC):
            os.rename(old_public, PUBLIC)  # 回滚到旧产物
        raise
    if os.path.exists(old_public):
        shutil.rmtree(old_public)


def main():
    db.init_db()
    conn = db.get_conn()

    # 先写临时目录，完整构建后再切换，避免中断时产出残缺的 public/
    tmp_public = PUBLIC + ".tmp"
    if os.path.exists(tmp_public):
        shutil.rmtree(tmp_public)
    os.makedirs(os.path.join(tmp_public, "data", "articles"))

    try:
        # 拷贝前端（含 robots.txt/_headers），资源路径 /static/ 改写为相对路径
        for name in FRONTEND_FILES:
            with open(os.path.join(BASE_DIR, "static", name), encoding="utf-8") as f:
                text = f.read()
            text = text.replace("/static/", "./")
            with open(os.path.join(tmp_public, name), "w", encoding="utf-8") as f:
                f.write(text)

        # 文章索引（排序与 db.query_articles 保持一致），按年分片 + manifest 清单：
        # 旧年份分片内容基本不变，可被长期缓存，也为后续按年加载/归档留出演进空间
        rows = conn.execute(
            f"""SELECT {",".join(INDEX_FIELDS)} FROM articles
                ORDER BY COALESCE(publish_date, fetched_at) DESC, id DESC"""
        ).fetchall()
        shard_names, shard_bytes = [], 0
        for year, items in shard_articles_by_year(rows):
            fname = f"index-{year}.json"
            shard_path = os.path.join(tmp_public, "data", fname)
            write_json(shard_path, [dict(r) for r in items])
            shard_names.append(fname)
            shard_bytes += os.path.getsize(shard_path)
        write_json(os.path.join(tmp_public, "data", "index.json"),
                   {"total": len(rows), "shards": shard_names})

        # 每篇文章详情
        for r in conn.execute("SELECT * FROM articles").fetchall():
            write_json(os.path.join(tmp_public, "data", "articles", f"{r['id']}.json"),
                       dict(r))

        # 全量日历计数：{"2026-09-24": 15, ...}
        day_counts = {r["d"]: r["c"] for r in conn.execute(
            "SELECT publish_date d, COUNT(*) c FROM articles "
            "WHERE publish_date IS NOT NULL GROUP BY publish_date").fetchall() if r["d"]}
        write_json(os.path.join(tmp_public, "data", "day_counts.json"), day_counts)

        # 统计（分类/来源/上次抓取）
        write_json(os.path.join(tmp_public, "data", "stats.json"), db.get_stats())
    except Exception:
        shutil.rmtree(tmp_public, ignore_errors=True)
        raise

    _swap_into_place(tmp_public)

    # 把 WAL 内容合并回主库文件，保证单独提交 .db 文件即完整
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    print(f"导出完成：{len(rows)} 篇文章 → {PUBLIC}"
          f"（索引 {len(shard_names)} 个分片，共 {shard_bytes/1024:.0f} KB）")


if __name__ == "__main__":
    main()
