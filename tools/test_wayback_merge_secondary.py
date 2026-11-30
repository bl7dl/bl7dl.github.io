#!/usr/bin/env python3
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import wayback_merge_secondary as wm  # noqa: E402


SAMPLE_SHELL_TEMPLATE = """<!DOCTYPE html>
<html dir="ltr" lang="ru" xml:lang="ru" xmlns="http://www.w3.org/1999/xhtml">
<head><meta charset="utf-8"/>
<title>{title}</title>
<meta content="noindex, nofollow" name="robots"/><link href="archive.css" rel="stylesheet" type="text/css"/></head>
<body class="archive-readonly">
<div id="pun_wrap">
<div class="ru isguest gid3" id="pun">
<div class="punbb" id="pun-viewtopic">
<div class="section" id="pun-navlinks">
<ul class="container">
<li id="navindex"><a href="index.html"><span>Форум</span></a></li>
<li id="navsearch-archive"><a href="search/index.html"><span>Поиск</span></a></li>
</ul>
</div>
<div class="section" id="pun-crumbs1">
<p class="container crumbs"><strong>Вы здесь</strong> » <a href="index.html">7 дней лета</a> » Тест</p>
</div>
<div class="main multipage" id="pun-main">
<h1><span>{title}</span></h1>
<div class="linkst">
<div class="pagelink">Страница: <strong>1</strong></div>
</div>
<div class="topic">
<h2><span class="item1">Сообщений</span> <span class="item2">1 страница {n_posts} из {n_posts}</span></h2>
{posts}
</div>
<div class="linksb">
<div class="pagelink">Страница: <strong>1</strong></div>
</div>
</div>
</div>
</div>
</div>
</body>
</html>
"""


def make_post_html(
    post_id: int,
    *,
    num: int = 1,
    author: str = "User",
    body: str = "<p>Сообщение</p>",
    classes: str = "post",
    date_text: str = "2017-01-01 12:00:00",
    posted_ts: int = 1483272000,
    id_first: bool = False,
) -> str:
    attrs = (
        f'id="p{post_id}" class="{classes}" data-posted="{posted_ts}" data-group-id="5"'
        if id_first
        else f'class="{classes}" data-group-id="5" data-posted="{posted_ts}" id="p{post_id}"'
    )
    return (
        f'<div {attrs}>'
        f'<h3><span><a class="sharelink" href="#p{post_id}" rel="nofollow">Поделиться</a>'
        f"<strong>{num}</strong>"
        f'<a class="permalink" href="#p{post_id}" rel="nofollow">{date_text}</a></span></h3>'
        f'<div class="container">'
        f'<div class="post-author"><ul>'
        f'<li class="pa-author"><span class="acchide">Автор: </span><a href="profile.php@id=2.html">{author}</a></li>'
        f"</ul></div>"
        f'<div class="post-body"><div class="post-box">'
        f'<div class="post-content" id="p{post_id}-content">{body}</div>'
        f"</div></div>"
        f"</div>"
        f"</div>"
    )


class _FakeHttpResponse(io.BytesIO):
    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class WaybackMergeSecondaryTests(unittest.TestCase):
    def test_decode_html_bytes_handles_utf8_with_cp1251_meta_and_raw_cp1251(self) -> None:
        utf8_bytes = '<meta charset="windows-1251"><p>Привет мир</p>'.encode("utf-8")
        self.assertIn("Привет мир", wm.decode_html_bytes(utf8_bytes))

        cp1251_bytes = '<meta content="text/html; charset=windows-1251"><p>Привет архив</p>'.encode("cp1251")
        self.assertIn("Привет архив", wm.decode_html_bytes(cp1251_bytes))

    def test_extract_posts_handles_nested_divs_and_attribute_order(self) -> None:
        p1 = make_post_html(
            10,
            num=1,
            author="Alice",
            body='<div class="quote-box spoiler-box"><div>Заголовок</div><blockquote><p>Текст внутри спойлера</p></blockquote></div>',
            classes="post topicpost",
            id_first=True,
        )
        p2 = make_post_html(
            20,
            num=2,
            author="Bob",
            body="<p>Второй пост</p>",
            classes="post altstyle endpost",
            id_first=False,
        )
        doc = SAMPLE_SHELL_TEMPLATE.format(title="Тема 1", n_posts=2, posts=p1 + "\n" + p2)
        posts = wm.extract_posts(doc)
        self.assertEqual([p.post_id for p in posts], [10, 20])
        self.assertEqual([p.author for p in posts], ["Alice", "Bob"])
        self.assertIn("Текст внутри спойлера", posts[0].content_text)
        self.assertTrue(posts[0].raw_html.endswith("</div>"))

    def test_validate_rejects_invalid_markers_and_accepts_forum_page(self) -> None:
        bad = '<div id="pun"><div id="pun-main"><p>Выбранной темы не существует.</p></div></div>'
        ok, reason, _ = wm.validate_forum_page(bad)
        self.assertFalse(ok)
        self.assertIn("invalid-marker", reason)

        good = SAMPLE_SHELL_TEMPLATE.format(title="Ок", n_posts=1, posts=make_post_html(5))
        ok2, reason2, posts2 = wm.validate_forum_page(good)
        self.assertTrue(ok2)
        self.assertEqual(reason2, "ok")
        self.assertEqual(len(posts2), 1)

    def test_strip_wayback_and_live_markup_removes_toolbar_scripts_and_forbidden(self) -> None:
        dirty = (
            '<!-- FILE ARCHIVED ON 2018 -->'
            '<div id="wm-ipp-base" class="wm-ipp">Wayback</div>'
            '<script>Toolbar.init(); var session_logged_in = 1;</script>'
            '<form action="login.php"><input name="tid" value="1"/></form>'
            '<div class="post" id="p50" onclick="alert(1)">'
            '<a href="https://web.archive.org/web/20180101000000/http://7dneyleta.ru/viewtopic.php?id=2&p=3#p99" '
            'onmouseover="evil()">link</a>'
            '<a href="login.php?logout=1">Выйти</a>'
            '<a href="javascript:void(0)">JS</a>'
            "</div>"
        )
        cleaned = wm.strip_wayback_and_live_markup(dirty, domain="7dneyleta.ru")
        for forbidden in (*wm.FORBIDDEN_PATTERNS, "wm-ipp-base", "FILE ARCHIVED ON", "onclick", "onmouseover", "javascript:"):
            self.assertNotIn(forbidden, cleaned)
        self.assertIn('href="viewtopic.php@id=2&amp;p=3.html#p99"', cleaned)
        self.assertIn("Выйти", cleaned)
        self.assertNotIn("login.php", cleaned)

    def test_merge_recovers_middle_deleted_tail_blanked_and_rewrites_links_and_media(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive_parent = root / "docs" / "7dneyleta-ru"
            archive_root = archive_parent / "7dneyleta.ru"
            archive_root.mkdir(parents=True)
            (archive_parent / "forumstatic.ru" / "img" / "smilies" / "MyBB" / "light").mkdir(parents=True)
            (archive_parent / "forumstatic.ru" / "img" / "smilies" / "MyBB" / "light" / "smile.gif").write_bytes(
                b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"
            )

            # Local topic id=10: p100 (pinned), p200 (blanked "удалено"), p300, plus &p=1.html alias.
            local_p100 = make_post_html(100, num=1, author="OP", body="<p>Шапка</p>", classes="post topicpost")
            local_p200 = make_post_html(200, num=2, author="User2", body="<p>удалено</p>", classes="post altstyle")
            local_p300 = make_post_html(300, num=3, author="User3", body="<p>Третий локальный</p>", classes="post endpost")
            local_t10 = SAMPLE_SHELL_TEMPLATE.format(
                title="Тема 10", n_posts=3, posts="\n".join([local_p100, local_p200, local_p300])
            )
            (archive_root / "viewtopic.php@id=10.html").write_text(local_t10, encoding="utf-8")
            (archive_root / "viewtopic.php@id=10&p=1.html").write_text(local_t10, encoding="utf-8")
            # Simulate an old stale p=2 page that only had duplicate pinned/local post.
            stale_p2 = SAMPLE_SHELL_TEMPLATE.format(
                title="Тема 10",
                n_posts=3,
                posts="\n".join(
                    [
                        make_post_html(100, num=1, author="OP", body="<p>Шапка</p>", classes="post topicpost firstpost"),
                        make_post_html(300, num=3, author="User3", body="<p>Третий локальный</p>", classes="post endpost"),
                    ]
                ),
            )
            (archive_root / "viewtopic.php@id=10&p=2.html").write_text(stale_p2, encoding="utf-8")

            # Support pages pointing to shifted post p300 on old p=1 (will move to p=2 with posts_per_page=2).
            (archive_root / "search.php@action=show_user_posts&user_id=3.html").write_text(
                '<a href="viewtopic.php@id=10.html#p300">Пост 300</a>',
                encoding="utf-8",
            )
            (archive_root / "viewforum.php@id=6.html").write_text(
                '<table><tbody><tr>'
                '<td class="tcl"><div class="tclcon"><span class="acchide">1</span> '
                '<a href="viewtopic.php@id=10.html">Тема 10</a> <span class="byuser"> OP</span></div></td>'
                '<td class="tc2">2</td><td class="tc3">100</td>'
                '<td class="tcr"><a href="viewtopic.php@id=10.html#p300">2017-01-01 12:00:00</a> <span class="byuser"> User3</span></td>'
                "</tr></tbody></table>",
                encoding="utf-8",
            )
            (archive_root / "index.html").write_text(
                '<table><tbody><tr><td class="tcr"><a href="viewtopic.php@id=10.html#p300">Тема 10</a><br/>'
                "<span>2017-01-01 12:00:00 - User3</span></td></tr></tbody></table>",
                encoding="utf-8",
            )

            # Snapshots directory:
            # 1) Older snapshot has deleted middle post p150 (with image + smiley) and full p200!
            # 2) Newer snapshot has tail post p400 (with broken HTML image that fails sniff)
            # 3) Fake 200 duplicate snapshot only containing p100 (should not create extra pages)
            snaps = root / "snapshots"
            (snaps / "topics" / "t10").mkdir(parents=True)
            wb_old_p150 = make_post_html(
                150,
                num=2,
                author="Ghost",
                body=(
                    '<p>Удалённый пост из середины '
                    '<img src="http://forumfiles.ru/img/smilies/MyBB/light/smile.gif"/> '
                    '<a href="http://img.example.org/pic.png"><img src="http://img.example.org/pic.png"/></a></p>'
                ),
                date_text="2017-01-01 11:30:00",
                posted_ts=1483270200,
            )
            wb_old_p200 = make_post_html(
                200,
                num=3,
                author="User2",
                body="<p>Полный исходный текст сообщения, который позже затёрли в локальном дампе.</p>",
                date_text="2017-01-01 11:45:00",
            )
            wb_new_p400 = make_post_html(
                400,
                num=5,
                author="Newer",
                body='<p>Новый хвост <img src="http://dead.example.org/missing.jpg"/></p>',
                date_text="2018-06-01 10:00:00",
                posted_ts=1527847200,
            )

            f_old = snaps / "topics" / "t10" / "20170201000000_p1_aaaa.html"
            f_old.write_text(
                SAMPLE_SHELL_TEMPLATE.format(title="Тема 10", n_posts=3, posts=local_p100 + wb_old_p150 + wb_old_p200),
                encoding="utf-8",
            )
            f_new = snaps / "topics" / "t10" / "20180701000000_p2_bbbb.html"
            f_new.write_text(
                SAMPLE_SHELL_TEMPLATE.format(
                    title="Тема 10",
                    n_posts=4,
                    posts=make_post_html(100, classes="post topicpost firstpost") + wb_new_p400,
                ),
                encoding="utf-8",
            )
            f_fake = snaps / "topics" / "t10" / "20180801000000_p99_cccc.html"
            f_fake.write_text(
                SAMPLE_SHELL_TEMPLATE.format(title="Тема 10", n_posts=1, posts=local_p100),
                encoding="utf-8",
            )
            (snaps / "index.json").write_text(
                json.dumps(
                    {
                        "snapshots": [
                            {"topic_id": 10, "timestamp": "20170201000000", "valid": True, "path": "topics/t10/20170201000000_p1_aaaa.html"},
                            {"topic_id": 10, "timestamp": "20180701000000", "valid": True, "path": "topics/t10/20180701000000_p2_bbbb.html"},
                            {"topic_id": 10, "timestamp": "20180801000000", "valid": True, "path": "topics/t10/20180801000000_p99_cccc.html"},
                        ]
                    }
                ),
                encoding="utf-8",
            )

            png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

            def fake_urlopen(req, timeout=30.0):
                url = req.full_url
                if "pic.png" in url:
                    return _FakeHttpResponse(png_bytes)
                if "missing.jpg" in url:
                    return _FakeHttpResponse(b"<html><body>404 Not Found</body></html>")
                raise AssertionError(f"Unexpected URL: {url}")

            stage_dir = root / "stage"
            with mock.patch.object(wm, "urlopen", side_effect=fake_urlopen):
                rc = wm.main(
                    [
                        "merge",
                        "--archive-root",
                        str(archive_root),
                        "--snapshots-dir",
                        str(snaps),
                        "--stage-dir",
                        str(stage_dir),
                        "--posts-per-page",
                        "2",
                        "--fetch-media",
                        "--media-delay",
                        "0",
                    ]
                )
            self.assertEqual(rc, 0)

            report = json.loads((stage_dir / "merge-report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["topics_changed"], 1)
            self.assertEqual(report["summary"]["posts_added_middle"], 1)
            self.assertEqual(report["summary"]["posts_added_tail"], 1)
            self.assertEqual(report["summary"]["posts_recovered_deleted_edits"], 1)
            self.assertEqual(report["summary"]["media_downloaded"], 1)
            self.assertEqual(report["summary"]["media_missing"], 1)

            # 5 total posts (p100, p150, p200, p300, p400) @ 2/page => 3 pages:
            # p=1: p100, p150
            # p=2: p100 (pinned), p200, p300
            # p=3: p100 (pinned), p400
            p1_html = (stage_dir / "7dneyleta.ru" / "viewtopic.php@id=10.html").read_text(encoding="utf-8")
            p1_alias = (stage_dir / "7dneyleta.ru" / "viewtopic.php@id=10&p=1.html").read_text(encoding="utf-8")
            p2_html = (stage_dir / "7dneyleta.ru" / "viewtopic.php@id=10&p=2.html").read_text(encoding="utf-8")
            p3_html = (stage_dir / "7dneyleta.ru" / "viewtopic.php@id=10&p=3.html").read_text(encoding="utf-8")

            self.assertEqual(p1_html, p1_alias)
            self.assertEqual([p.post_id for p in wm.extract_posts(p1_html)], [100, 150])
            self.assertEqual([p.post_id for p in wm.extract_posts(p2_html)], [100, 200, 300])
            self.assertEqual([p.post_id for p in wm.extract_posts(p3_html)], [100, 400])

            # Check recovered blanked edit & recovered middle post markers & media localization.
            self.assertIn("Полный исходный текст сообщения", p2_html)
            self.assertIn("../forumstatic.ru/img/smilies/MyBB/light/smile.gif", p1_html)
            self.assertIn("../wayback-media/", p1_html)
            self.assertIn(".view.html", p1_html)
            self.assertIn("archive-missing-media", p3_html)
            self.assertIn("data-wayback-ts=", p1_html)
            self.assertNotIn("archive-wayback-note", p1_html)
            self.assertNotIn("[Web Archive]", p1_html)

            # Check viewforum, index, and search post-link rewrites.
            search_html = (stage_dir / "7dneyleta.ru" / "search.php@action=show_user_posts&user_id=3.html").read_text(
                encoding="utf-8"
            )
            self.assertIn('href="viewtopic.php@id=10&amp;p=2.html#p300"', search_html)
            vf_html = (stage_dir / "7dneyleta.ru" / "viewforum.php@id=6.html").read_text(encoding="utf-8")
            self.assertIn('<td class="tc2">4</td>', vf_html)
            self.assertIn('href="viewtopic.php@id=10&amp;p=3.html#p400"', vf_html)
            idx_html = (stage_dir / "7dneyleta.ru" / "index.html").read_text(encoding="utf-8")
            self.assertIn('href="viewtopic.php@id=10&amp;p=3.html#p400"', idx_html)

            # Verify downloaded media viewer has noindex, nofollow.
            viewers = list((stage_dir / "media" / "wayback-media").rglob("*.view.html"))
            self.assertEqual(len(viewers), 1)
            self.assertIn("noindex, nofollow", viewers[0].read_text(encoding="utf-8"))

            # Verify apply --dry-run leaves archive_root untouched, then apply commits cleanly.
            self.assertEqual(
                wm.main(["apply", "--stage-dir", str(stage_dir), "--archive-root", str(archive_root), "--dry-run"]),
                0,
            )
            self.assertFalse((archive_root / "viewtopic.php@id=10&p=3.html").exists())
            self.assertEqual(
                wm.main(["apply", "--stage-dir", str(stage_dir), "--archive-root", str(archive_root)]),
                0,
            )
            self.assertTrue((archive_root / "viewtopic.php@id=10&p=3.html").is_file())
            self.assertTrue((archive_parent / "wayback-media").is_dir())

    def test_fetch_uses_prefix_without_asterisk_and_saves_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snaps = Path(tmp) / "snaps"
            cdx_rows = [
                ["timestamp", "original", "statuscode", "mimetype", "digest"],
                ["20180501000000", "http://7dneyleta.ru/viewtopic.php?id=2", "200", "text/html", "ABCDE12345FGHIJ"],
            ]
            page_html = SAMPLE_SHELL_TEMPLATE.format(title="Тема 2", n_posts=1, posts=make_post_html(2))
            seen_urls: list[str] = []

            def fake_urlopen(req, timeout=30.0):
                url = req.full_url
                seen_urls.append(url)
                if "cdx/search/cdx" in url:
                    return _FakeHttpResponse(json.dumps(cdx_rows).encode("utf-8"))
                return _FakeHttpResponse(page_html.encode("utf-8"))

            with mock.patch.object(wm, "urlopen", side_effect=fake_urlopen):
                rc = wm.main(["fetch", "--snapshots-dir", str(snaps), "--delay", "0"])
            self.assertEqual(rc, 0)
            self.assertTrue(any("matchType=prefix" in u and "url=7dneyleta.ru%2Fviewtopic.php&" in u for u in seen_urls))
            self.assertFalse(any("%2A" in u or "*" in u for u in seen_urls))

            idx = json.loads((snaps / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(len(idx["snapshots"]), 1)
            self.assertTrue(idx["snapshots"][0]["valid"])
            self.assertEqual(idx["snapshots"][0]["post_ids"], [2])
            self.assertTrue((snaps / idx["snapshots"][0]["path"]).is_file())

    def test_fetch_sample_by_year_and_workers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snaps = Path(tmp) / "snaps"
            cdx_rows = [
                ["timestamp", "original", "statuscode", "mimetype", "digest"],
                ["20160201000000", "http://7dneyleta.ru/viewtopic.php?id=2", "200", "text/html", "D1"],
                ["20161101000000", "http://7dneyleta.ru/viewtopic.php?id=2", "200", "text/html", "D2"],
                ["20180201000000", "http://7dneyleta.ru/viewtopic.php?id=2", "200", "text/html", "D3"],
                ["20181201000000", "http://7dneyleta.ru/viewtopic.php?id=2", "200", "text/html", "D4"],
            ]
            page_html = SAMPLE_SHELL_TEMPLATE.format(title="Тема 2", n_posts=1, posts=make_post_html(2))

            def fake_urlopen(req, timeout=30.0):
                url = req.full_url
                if "cdx/search/cdx" in url:
                    return _FakeHttpResponse(json.dumps(cdx_rows).encode("utf-8"))
                return _FakeHttpResponse(page_html.encode("utf-8"))

            with mock.patch.object(wm, "urlopen", side_effect=fake_urlopen):
                rc = wm.main(
                    ["fetch", "--snapshots-dir", str(snaps), "--sample-by", "year", "--workers", "2", "--delay", "0"]
                )
            self.assertEqual(rc, 0)
            idx = json.loads((snaps / "index.json").read_text(encoding="utf-8"))
            timestamps = sorted(item["timestamp"] for item in idx["snapshots"])
            # Earliest year (2016) -> earliest capture; later year (2018) -> latest capture.
            self.assertEqual(timestamps, ["20160201000000", "20181201000000"])

    def test_localize_media_and_import_support(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive_parent = root / "docs" / "7dneyleta-ru"
            archive_root = archive_parent / "7dneyleta.ru"
            archive_root.mkdir(parents=True)
            (archive_parent / "forumstatic.ru" / "img" / "smilies").mkdir(parents=True)
            (archive_parent / "forumstatic.ru" / "img" / "smilies" / "ok.gif").write_bytes(b"GIF89a\x01\x00\x01\x00\x00\x00\x00;")
            (archive_parent / "forumfiles.ru" / "files" / "0016" / "da" / "f1").mkdir(parents=True)
            (archive_parent / "forumfiles.ru" / "files" / "0016" / "da" / "f1" / "41051.jpg").write_bytes(b"\xff\xd8\xff\xe0")

            # Existing topic page with local-alias smiley, downloadable pic, dead avatar, dead post img.
            topic_html = SAMPLE_SHELL_TEMPLATE.format(
                title="Тема 99",
                n_posts=1,
                posts=(
                    '<div class="post topicpost" id="p500">'
                    '<h3><span><a class="sharelink" href="#p500">Поделиться</a><strong>1</strong>'
                    '<a class="permalink" href="#p500">2019-04-27 16:42:18</a></span></h3>'
                    '<div class="container"><div class="post-author"><ul>'
                    '<li class="pa-author"><a href="profile.php@id=2.html">7dl-kun</a></li>'
                    '<li class="pa-avatar item2"><img src="http://forumavatars.ru/img/avatars/missing.png" alt="7dl-kun"/></li>'
                    '</ul></div><div class="post-body"><div class="post-box"><div class="post-content" id="p500-content">'
                    '<p><img src="http://forumfiles.ru/img/smilies/ok.gif"/> '
                    '<a href="http://img.example.org/found.png"><img src="http://img.example.org/found.png" class="postimg"/></a> '
                    '<img src="http://dead.example.org/gone.jpg"/></p>'
                    '</div></div></div></div></div>'
                ),
            )
            (archive_root / "viewtopic.php@id=99.html").write_text(topic_html, encoding="utf-8")

            png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

            def fake_urlopen(req, timeout=30.0):
                url = req.full_url
                if "cdx/search/cdx" in url:
                    if "found.png" in url:
                        rows = [
                            ["timestamp", "original", "mimetype"],
                            ["20190501000000", "http://img.example.org/found.png", "image/png"],
                        ]
                        return _FakeHttpResponse(json.dumps(rows).encode("utf-8"))
                    return _FakeHttpResponse(b"[]")
                if "found.png" in url:
                    return _FakeHttpResponse(png_bytes)
                return _FakeHttpResponse(b"<html>404</html>")

            with mock.patch.object(wm, "urlopen", side_effect=fake_urlopen):
                rc = wm.main(
                    [
                        "localize-media",
                        "--archive-root",
                        str(archive_root),
                        "--media-cache-dir",
                        str(root / "mcache"),
                        "--report",
                        str(root / "mreport.json"),
                        "--workers",
                        "2",
                        "--media-delay",
                        "0",
                    ]
                )
            self.assertEqual(rc, 0)
            updated = (archive_root / "viewtopic.php@id=99.html").read_text(encoding="utf-8")
            self.assertIn("../forumstatic.ru/img/smilies/ok.gif", updated)
            self.assertIn("../wayback-media/", updated)
            self.assertIn(".view.html", updated)
            self.assertIn("archive-missing-media", updated)
            self.assertNotIn("forumavatars.ru/img/avatars/missing.png", updated)

            # Test import-support (viewforum, profile, userlist, skipping search.php)
            raw_dir = root / "raw"
            raw_dir.mkdir()
            (raw_dir / "search.php.html").write_text("<html><title>Поиск</title></html>", encoding="utf-8")
            (raw_dir / "viewforum.php@id=13.html").write_text(
                '<html><head><title>Проект</title></head><body>'
                '<div id="pun"><div id="pun-viewforum"><div id="html-header"><img src="https://i.ibb.co/x/noir.png"/></div>'
                '<div id="pun-navlinks"><ul class="container"></ul></div>'
                '<div id="pun-announcement">Ad</div>'
                '<div id="pun-break1" class="divider"><hr/></div>'
                '<div class="section" style="border:0 !important; max-width:100%; text-align:center">'
                '<style type="text/css">#qpsContainer{text-align:center}</style>'
                '<div id="qpsContainer"><a href="https://qps.ru/">x</a></div></div>'
                '<div id="pun-about"><p>создать бесплатный форум</p></div>'
                '<div id="pun-main"><table><tbody><tr>'
                '<td class="tcl"><div class="intd"><div class="icon"><!-- --></div></div>'
                '<div class="tclcon"><span class="acchide">1</span> <a href="https://web.archive.org/web/2019/http://7dneyleta.ru/viewtopic.php?id=99">Тема 99</a> <span class="byuser"> 7dl-kun</span></div></td>'
                '<td class="tc2">99</td><td class="tc3">10</td>'
                '<td class="tcr"><a href="https://web.archive.org/web/2019/http://7dneyleta.ru/viewtopic.php?id=99#p1">old</a> <span class="byuser"> x</span></td>'
                '</tr></tbody></table></div></div></div></body></html>',
                encoding="utf-8",
            )
            (raw_dir / "userlist.php@p=9&show_group=-1&sort_by=last_visit&sort_dir=DESC&username=-.html").write_text(
                '<html><head><title>Участники</title></head><body><div id="pun"><div id="pun-navlinks"><ul class="container"></ul></div><p>Список</p></div></body></html>',
                encoding="utf-8",
            )
            rc2 = wm.main(["import-support", "--raw-dir", str(raw_dir), "--archive-root", str(archive_root)])
            self.assertEqual(rc2, 0)
            self.assertFalse((archive_root / "search.php.html").exists())
            vf13 = (archive_root / "viewforum.php@id=13.html").read_text(encoding="utf-8")
            self.assertIn('class="intd"', vf13)
            self.assertIn('<td class="tc2">0</td>', vf13)
            self.assertIn('href="viewtopic.php@id=99.html#p500"', vf13)
            self.assertNotIn("pun-announcement", vf13)
            self.assertNotIn("qpsContainer", vf13)
            self.assertNotIn("pun-about", vf13)
            self.assertNotIn("pun-break1", vf13)
            self.assertNotIn("<style", vf13)
            self.assertIn("../forumfiles.ru/files/0016/da/f1/41051.jpg", vf13)

            shell_clean = wm.build_normalized_shell(
                '<html><head><title>T</title></head><body><div id="pun">'
                '<div id="html-header"><img src="https://i.ibb.co/FKNZF8B/noir.png"/></div>'
                '<div id="pun-navlinks"><ul class="container"></ul></div>'
                '<div id="pun-announcement">PSA</div>'
                '<div id="pun-break1"><hr/></div>'
                '<div class="section" style="border:0 !important;"><style>#qpsContainer{}</style><div id="qpsContainer">qps</div></div>'
                '<div id="pun-about">about</div>'
                '<div id="pun-main"><div class="topic"></div></div></div></body></html>',
                domain="7dneyleta.ru",
            )
            self.assertIn("../forumfiles.ru/files/0016/da/f1/41051.jpg", shell_clean)
            for gone in ("noir.png", "pun-announcement", "pun-break1", "qpsContainer", "pun-about", "<style"):
                self.assertNotIn(gone, shell_clean)
            self.assertTrue(
                (archive_root / "userlist.php@show_group=-1&sort_by=last_visit&sort_dir=DESC&username=-&p=9.html").is_file()
            )

    def test_normalize_relative_dates_replaces_ui_only_and_preserves_quotes(self) -> None:
        # 2019-07-17 22:30:00 UTC -> 2019-07-18 01:30:00 UTC+3 => anchor date 2019-07-18
        anchor = wm.wayback_ts_to_forum_date("20190717223000")
        self.assertEqual(anchor, date(2019, 7, 18))

        sample = (
            '<table><tbody>'
            '<tr><td class="tc3">2018-01-01</td><td class="tc3">Вчера</td></tr>'
            '<tr><td class="tcr"><a href="viewtopic.php@id=1.html#p2">Тема</a><br/><span>Сегодня 00:10:00 - Автор</span></td></tr>'
            '<tr><td class="tcr"><a href="viewtopic.php@id=1.html#p2">Вчера 23:50:00</a> <span class="byuser"> Автор</span></td></tr>'
            '</tbody></table>'
            '<ul><li><span>Последний визит:</span> <strong>Вчера 19:00:00</strong></li>'
            '<li><span>Последнее сообщение:</span> <strong>Сегодня 01:05:00</strong></li></ul>'
            '<div class="post" id="p1">'
            '<h3><span>Форум » <a href="viewtopic.php@id=1.html#p1">Вчера 12:00:00</a></span></h3>'
            '<div class="post-author"><ul>'
            '<li class="pa-reg">Зарегистрирован: Сегодня</li>'
            '<li class="pa-last-visit">Последний визит:<br/>Вчера 18:45:00</li>'
            '</ul></div>'
            '<div class="post-content" id="p1-content">'
            '<div class="quote-box"><cite>User написал(а):</cite><blockquote>'
            '<p>Цитата про Сегодня и Вчера 12:00:00</p>'
            '<p>Отредактировано User (Сегодня 12:00:00)</p>'
            '</blockquote></div>'
            '<p>Обычный текст: Сегодня 15:00:00 и Вчера.</p>'
            '<p class="lastedit">Отредактировано Author (Сегодня 01:10:00)</p>'
            '</div>'
            '<h3><span><a class="sharelink" href="#p1">Поделиться</a><strong>1</strong>'
            '<a class="permalink" href="#p1" rel="nofollow">Вчера 21:00:00</a></span></h3>'
            '</div>'
        )
        normalized = wm.normalize_relative_dates(sample, anchor, allow_userlist_td=True)
        self.assertIn('<td class="tc3">2019-07-17</td>', normalized)
        self.assertIn("<span>2019-07-18 00:10:00 - Автор</span>", normalized)
        self.assertIn('<a href="viewtopic.php@id=1.html#p2">2019-07-17 23:50:00</a>', normalized)
        self.assertIn("<li><span>Последний визит:</span> <strong>2019-07-17 19:00:00</strong></li>", normalized)
        self.assertIn("<li><span>Последнее сообщение:</span> <strong>2019-07-18 01:05:00</strong></li>", normalized)
        self.assertIn('<a href="viewtopic.php@id=1.html#p1">2019-07-17 12:00:00</a>', normalized)
        self.assertIn('<li class="pa-reg">Зарегистрирован: 2019-07-18</li>', normalized)
        self.assertIn('<li class="pa-last-visit">Последний визит:<br/>2019-07-17 18:45:00</li>', normalized)
        self.assertIn('<p class="lastedit">Отредактировано Author (2019-07-18 01:10:00)</p>', normalized)
        self.assertIn('<a class="permalink" href="#p1" rel="nofollow">2019-07-17 21:00:00</a>', normalized)
        # Quoted content and post prose must remain untouched.
        self.assertIn("<p>Цитата про Сегодня и Вчера 12:00:00</p>", normalized)
        self.assertIn("<p>Отредактировано User (Сегодня 12:00:00)</p>", normalized)
        self.assertIn("<p>Обычный текст: Сегодня 15:00:00 и Вчера.</p>", normalized)
        # Plain topic post fragment with post.wayback_ts should also normalize dates.
        p_obj = wm.ExtractedPost(
            post_id=99,
            id_attr="p99",
            classes=["post"],
            data_posted=None,
            post_num=1,
            date_text="Вчера 21:00:00",
            author="Author",
            content_text="text",
            content_len=4,
            raw_html=make_post_html(99, date_text="Вчера 21:00:00"),
            wayback_ts="20190717223000",
            is_local=False,
        )
        frag = wm.update_post_fragment(p_obj, classes=["post"], display_num=1, mark_recovered=True)
        self.assertIn(">2019-07-17 21:00:00</a>", frag)
        self.assertNotIn("Вчера 21:00:00", frag)

    def test_unwrap_click_php_and_strip_postlink(self) -> None:
        raw = (
            '<div class="linkst"><div class="pagelink">1</div>'
            '<div class="postlink"><a href="http://7dneyleta.ru/post.php?tid=93"><span>Ответить</span></a></div>'
            '</div>'
            '<div class="post" id="p1">'
            '<a href="http://7dneyleta.ru/click.php?https://yadi.sk/d/abc">Файл</a> '
            '<a href="http://7dneyleta.ru/click.php?http://7dneyleta.ru/viewtopic.php?id=18#p4312">Пост</a>'
            '</div>'
        )
        cleaned = wm.strip_wayback_and_live_markup(raw, domain="7dneyleta.ru")
        self.assertNotIn("postlink", cleaned)
        self.assertNotIn("post.php", cleaned)
        self.assertNotIn("click.php", cleaned)
        self.assertIn('href="https://yadi.sk/d/abc"', cleaned)
        self.assertIn('href="viewtopic.php@id=18.html#p4312"', cleaned)
        self.assertNotIn("http://7dneyleta.ru", cleaned)


if __name__ == "__main__":
    unittest.main()
