#!/usr/bin/env python3
"""Post-level Wayback Machine recovery, media localization, and re-pagination for 7dneyleta.ru."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import posixpath
import re
import shutil
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen


WAYBACK_CDX_URL = "https://web.archive.org/cdx/search/cdx"
WAYBACK_PLAYBACK_PREFIX = "https://web.archive.org/web"
USER_AGENT = "7dl-wayback-merge/1.0 (+local archive recovery tool)"
FORUM_TZ = timezone(timedelta(hours=3))

VOID_ELEMENTS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

INVALID_MARKERS = (
    "Ссылка, по которой Вы пришли неверная или устаревшая.",
    "Выбранной темы не существует.",
    "Выбранного форума не существует.",
    "Выбранного пользователя не существует.",
    "Запрошенная страница не найдена.",
    "Page cannot be displayed",
)

WAYBACK_COMMENT_MARKERS = (
    "FILE ARCHIVED ON",
    "JAVASCRIPT APPENDED BY WAYBACK MACHINE",
    "BEGIN WAYBACK TOOLBAR INSERT",
    "END WAYBACK TOOLBAR INSERT",
    "End Wayback Rewrite JS Include",
)

WAYBACK_ATTR_MARKERS = (
    "web-static.archive.org/_static",
    "archive.org/includes/",
)

WAYBACK_URL_PREFIX_RE = re.compile(
    r"^(?:(?:https?:)?//web\.archive\.org/web/|/web/)(\d+(?:[a-z_]+)?)/((?:https?://|//).+)$",
    re.IGNORECASE,
)

WAYBACK_TEXT_URL_RE = re.compile(
    r"(?:(?:https?:)?//web\.archive\.org/web/|/web/)\d+(?:[a-z_]+)?/(https?://[^\s'\"<>]+)",
    re.IGNORECASE,
)

SECONDARY_BLOCKED_SNIPPETS = (
    "login.php",
    "register.php",
    "messages.php",
    "invitation.php",
    "connect.php",
    "export.php",
    "online.php",
    "post.php",
)

FORBIDDEN_PATTERNS = (
    "session_logged_in",
    "login@logout=1",
    "profile@mode=editprofile",
    "profile@mode=email",
    "privmsg@mode=post",
    'name="tid"',
    "Toolbar.init",
)

TOPIC_FILE_RE = re.compile(r"^viewtopic\.php@id=(\d+)(?:&p=(\d+))?\.html$")
FORUM_FILE_RE = re.compile(r"^viewforum\.php@id=\d+(?:&p=\d+)?\.html$")
POST_LINK_RE = re.compile(
    r'(href=")(viewtopic\.php@id=(\d+)(?:(?:&amp;|&)p=\d+)?\.html)(#p(\d+))(")',
    re.IGNORECASE,
)
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico"})
DELETED_TEXT_RE = re.compile(
    r"^(?:\[?\s*(?:удалено|удален|удалён|удалена|del|deleted|removed|пусто)\s*\]?|[.\-_*~—–\s]*)$",
    re.IGNORECASE,
)

HEAD_TEMPLATE = """<head><meta charset="utf-8"/>
<meta content="width=device-width, initial-scale=1.0" name="viewport"/>
<title>{title}</title>
<link href="../forumstatic.ru/style/Mybb_Patriot/Mybb_Patriot.css" rel="stylesheet" type="text/css"/>
<!--[if lte IE 6]><link rel="stylesheet" type="text/css" href="../forumstatic.ru/style/style_fix.css" /><![endif]-->
<!--[if IE 7]><link rel="stylesheet" type="text/css" href="../forumstatic.ru/style/style_fix7.css" /><![endif]-->
<link href="../forumstatic.ru/style/extra.41.css" rel="stylesheet" type="text/css"/>
<link href="../forumstatic.ru/style/mobile.5.css" rel="stylesheet" type="text/css"/>
<meta content="noindex, nofollow" name="robots"/><link href="archive.css" rel="stylesheet" type="text/css"/></head>"""

NAV_TEMPLATE = """<ul class="container">
<li id="navindex"><a href="index.html"><span>Форум</span></a></li>
<li id="navuserlist"><a href="userlist.php.html" rel="nofollow"><span>Участники</span></a></li>
<li id="navrules"><a href="misc.php@action=rules.html" rel="nofollow"><span>Правила</span></a></li>
<li id="navsearch-archive"><a href="search/index.html"><span>Поиск</span></a></li>
</ul>"""

MEDIA_VIEWER_HTML = """<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex, nofollow">
  <title>__TITLE__</title>
  <style>
    html, body {
      background: #1f1817;
      color: #f7edec;
      margin: 0;
      min-height: 100%;
    }
    body {
      font: 16px/1.5 Georgia, "Times New Roman", serif;
    }
    main {
      box-sizing: border-box;
      min-height: 100vh;
      padding: 16px;
    }
    figure {
      margin: 0 auto;
      max-width: min(100vw - 32px, 1400px);
    }
    img {
      display: block;
      height: auto;
      margin: 0 auto;
      max-width: 100%;
    }
    figcaption {
      margin-top: 12px;
      text-align: center;
      word-break: break-all;
    }
    a {
      color: #ffe6cf;
    }
  </style>
</head>
<body>
  <main>
    <figure>
      <img alt="__ALT__" src="__SRC__"/>
      <figcaption><a href="__SRC__">Открыть исходный файл</a></figcaption>
    </figure>
  </main>
</body>
</html>
"""


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def decode_html_bytes(data: bytes) -> str:
    """Decode forum HTML bytes, handling UTF-8 files that still declare windows-1251."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    head_probe = data[:4096].decode("ascii", errors="ignore")
    match = re.search(r"charset\s*=\s*([a-zA-Z0-9_-]+)", head_probe, re.IGNORECASE)
    declared = match.group(1).lower() if match else ""
    if declared in {"windows-1251", "cp1251", "win-1251", ""}:
        return data.decode("cp1251", errors="replace")
    try:
        return data.decode(declared, errors="replace")
    except LookupError:
        return data.decode("cp1251", errors="replace")


def sniff_image_extension(data: bytes) -> str | None:
    """Return canonical image extension if magic bytes match a supported image format."""
    if len(data) < 4:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"BM"):
        return ".bmp"
    return None


def build_line_starts(text: str) -> list[int]:
    starts = [0]
    for index, char in enumerate(text):
        if char == "\n":
            starts.append(index + 1)
    return starts


def pos_to_offset(line_starts: list[int], pos: tuple[int, int]) -> int:
    line, col = pos
    if line <= 0:
        return col
    if line - 1 >= len(line_starts):
        return line_starts[-1] + col
    return line_starts[line - 1] + col


def collapse_ws(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def strip_html_tags(value: str) -> str:
    no_comments = re.sub(r"<!--.*?-->", " ", value, flags=re.S)
    no_tags = re.sub(r"<[^>]+>", " ", no_comments)
    return collapse_ws(html.unescape(no_tags))


def format_attrs(attrs: list[tuple[str, str | None]]) -> str:
    parts: list[str] = []
    for name, value in attrs:
        if value is None:
            parts.append(name)
        else:
            parts.append(f'{name}="{html.escape(value, quote=True)}"')
    return (" " + " ".join(parts)) if parts else ""


def is_deleted_content(text: str) -> bool:
    stripped = collapse_ws(text)
    if len(stripped) > 25:
        return False
    return bool(DELETED_TEXT_RE.match(stripped))


@dataclass
class ExtractedPost:
    post_id: int
    id_attr: str
    classes: list[str]
    data_posted: int | None
    post_num: int | None
    date_text: str
    author: str
    content_text: str
    content_len: int
    raw_html: str
    source_page: str = ""
    wayback_ts: str = ""
    is_local: bool = True

    @property
    def is_pinned_class(self) -> bool:
        cls = set(self.classes)
        return "topicpost" in cls and "firstpost" in cls


@dataclass
class CaptureRecord:
    timestamp: str
    original: str
    digest: str = ""
    topic_id: int | None = None
    page: int | None = None


class _PostExtractor(HTMLParser):
    """Extract top-level `<div class="...post..." id="pN">` blocks using a resilient tag stack."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=False)
        self.text = text
        self.line_starts = build_line_starts(text)
        self.stack: list[str] = []
        self.active_post: tuple[int, str, list[str], int | None, int, int] | None = None
        self.spans: list[tuple[int, str, list[str], int | None, int, int]] = []

    def _cur_offset(self) -> int:
        return pos_to_offset(self.line_starts, self.getpos())

    def _close_active_at(self, end_offset: int) -> None:
        if self.active_post is None:
            return
        post_id, id_attr, classes, data_posted, _, start_offset = self.active_post
        self.spans.append((post_id, id_attr, classes, data_posted, start_offset, end_offset))
        self.active_post = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if lower == "div":
            classes = attr_map.get("class", "").split()
            id_attr = attr_map.get("id", "")
            match = re.fullmatch(r"p(\d+)", id_attr)
            if "post" in classes and match:
                start_offset = self._cur_offset()
                if self.active_post is not None:
                    self._close_active_at(start_offset)
                posted_raw = attr_map.get("data-posted", "")
                data_posted = int(posted_raw) if posted_raw.isdigit() else None
                self.stack.append(lower)
                self.active_post = (
                    int(match.group(1)),
                    id_attr,
                    classes,
                    data_posted,
                    len(self.stack),
                    start_offset,
                )
                return

        if lower not in VOID_ELEMENTS:
            self.stack.append(lower)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        return

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in VOID_ELEMENTS or lower not in self.stack:
            return
        target_idx = len(self.stack) - 1
        while target_idx >= 0 and self.stack[target_idx] != lower:
            target_idx -= 1
        if target_idx < 0:
            return

        if self.active_post is not None and target_idx < self.active_post[4]:
            end_offset = self.text.find(">", self._cur_offset())
            if end_offset == -1:
                end_offset = len(self.text)
            else:
                end_offset += 1
            self._close_active_at(end_offset)

        del self.stack[target_idx:]


def _extract_post_fields(raw_html: str) -> tuple[int | None, str, str, str]:
    num_match = re.search(
        r"<h3>\s*<span>.*?<a[^>]*class=[\"'][^\"']*sharelink[^\"']*[\"'][^>]*>.*?</a>\s*<strong>(\d+)</strong>",
        raw_html,
        re.S | re.IGNORECASE,
    )
    post_num = int(num_match.group(1)) if num_match else None

    date_match = re.search(
        r"<a[^>]*class=[\"'][^\"']*permalink[^\"']*[\"'][^>]*>(.*?)</a>",
        raw_html,
        re.S | re.IGNORECASE,
    )
    date_text = strip_html_tags(date_match.group(1)) if date_match else ""

    author = ""
    pa_match = re.search(
        r"<li[^>]*class=[\"'][^\"']*pa-author[^\"']*[\"'][^>]*>(.*?)</li>",
        raw_html,
        re.S | re.IGNORECASE,
    )
    if pa_match:
        pa_inner = pa_match.group(1)
        link_match = re.search(r"<(?:a|strong)\b[^>]*>(.*?)</(?:a|strong)>", pa_inner, re.S | re.IGNORECASE)
        if link_match:
            author = strip_html_tags(link_match.group(1))
        else:
            cleaned = re.sub(r"<span[^>]*class=[\"'][^\"']*acchide[^\"']*[\"'][^>]*>.*?</span>", "", pa_inner, flags=re.S)
            author = strip_html_tags(cleaned)

    content_text = ""
    pc_match = re.search(
        r"<div[^>]*class=[\"'][^\"']*post-content[^\"']*[\"'][^>]*>(.*)",
        raw_html,
        re.S | re.IGNORECASE,
    )
    if pc_match:
        sub_html = raw_html[pc_match.start() :]
        end_idx = _find_matching_div_end(sub_html)
        if end_idx is not None:
            inner_start = sub_html.find(">") + 1
            content_text = strip_html_tags(sub_html[inner_start : end_idx - 6])
    return post_num, date_text, author, content_text


def _find_matching_div_end(html_from_div: str) -> int | None:
    """Find character index just after the closing `</div>` of the element at offset 0."""
    class _DivEndFinder(HTMLParser):
        def __init__(self, text: str) -> None:
            super().__init__(convert_charrefs=False)
            self.text = text
            self.line_starts = build_line_starts(text)
            self.stack: list[str] = []
            self.end_offset: int | None = None

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if self.end_offset is not None:
                return
            lower = tag.lower()
            if lower not in VOID_ELEMENTS:
                self.stack.append(lower)

        def handle_endtag(self, tag: str) -> None:
            if self.end_offset is not None:
                return
            lower = tag.lower()
            if lower in VOID_ELEMENTS or lower not in self.stack:
                return
            idx = len(self.stack) - 1
            while idx >= 0 and self.stack[idx] != lower:
                idx -= 1
            if idx == 0 and lower == "div":
                gt = self.text.find(">", pos_to_offset(self.line_starts, self.getpos()))
                self.end_offset = (gt + 1) if gt != -1 else len(self.text)
            del self.stack[idx:]

    finder = _DivEndFinder(html_from_div)
    finder.feed(html_from_div)
    finder.close()
    return finder.end_offset


def extract_posts(html_text: str, *, source_page: str = "", wayback_ts: str = "", is_local: bool = True) -> list[ExtractedPost]:
    parser = _PostExtractor(html_text)
    parser.feed(html_text)
    parser.close()
    posts: list[ExtractedPost] = []
    for post_id, id_attr, classes, data_posted, start, end in parser.spans:
        raw_html = html_text[start:end]
        post_num, date_text, author, content_text = _extract_post_fields(raw_html)
        posts.append(
            ExtractedPost(
                post_id=post_id,
                id_attr=id_attr,
                classes=classes,
                data_posted=data_posted,
                post_num=post_num,
                date_text=date_text,
                author=author,
                content_text=content_text,
                content_len=len(content_text),
                raw_html=raw_html,
                source_page=source_page,
                wayback_ts=wayback_ts,
                is_local=is_local,
            )
        )
    return posts


def validate_forum_page(html_text: str) -> tuple[bool, str, list[ExtractedPost]]:
    page_text = strip_html_tags(html_text)
    for marker in INVALID_MARKERS:
        if marker in page_text:
            return False, f"invalid-marker:{marker}", []
    if not (
        'id="pun"' in html_text
        or "id='pun'" in html_text
        or 'id="pun-main"' in html_text
        or "punbb" in html_text
    ):
        return False, "missing-forum-shell", []
    posts = extract_posts(html_text, is_local=False)
    if not posts:
        return False, "missing-posts", []
    return True, "ok", posts


def clean_query_pairs(raw_query: str) -> list[tuple[str, str]]:
    cleaned = html.unescape(raw_query).replace(";", "&").lstrip("&")
    return [(k, v) for k, v in parse_qsl(cleaned, keep_blank_values=True) if k]


def normalize_original_url(original_url: str) -> str:
    original_url = html.unescape(original_url)
    parsed = urlsplit(original_url)
    scheme = parsed.scheme or "http"
    netloc = parsed.netloc
    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    if scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]
    return urlunsplit((scheme, netloc, parsed.path or "/", html.unescape(parsed.query), ""))


def unwrap_wayback_url(url: str) -> str:
    match = WAYBACK_URL_PREFIX_RE.match(url.strip())
    if not match:
        return url
    target = match.group(2)
    if target.startswith("//"):
        return "http:" + target
    return target


def netloc_variants(domain: str) -> set[str]:
    base = domain.casefold()
    return {base, f"www.{base}"}


def is_secondary_blocked_href(href: str) -> bool:
    if any(snippet in href for snippet in SECONDARY_BLOCKED_SNIPPETS):
        return True
    if "search.php" in href and "action=show_user_posts" not in href:
        return True
    return False


def rewrite_internal_forum_url(url: str, *, domain: str) -> str:
    unwrapped = unwrap_wayback_url(url)
    parsed = urlsplit(unwrapped)
    if parsed.netloc and parsed.netloc.casefold() not in netloc_variants(domain):
        return unwrapped
    if not parsed.netloc and (parsed.scheme in {"javascript", "mailto", "tel", "data"} or not parsed.path):
        return unwrapped

    path = parsed.path
    base_name = posixpath.basename(path)
    if path == "/" and not parsed.netloc:
        return unwrapped
    if parsed.netloc and path in {"", "/"}:
        return "index.html" + (f"#{parsed.fragment}" if parsed.fragment else "")

    pairs = clean_query_pairs(parsed.query)
    if base_name == "click.php" and parsed.query:
        target = parsed.query.strip()
        if target.lower().startswith(("http%3a", "https%3a", "%2f%2f")):
            target = unquote(target)
        if target.startswith("//"):
            target = "http:" + target
        if target.startswith(("http://", "https://")):
            if parsed.fragment and "#" not in target:
                target = f"{target}#{parsed.fragment}"
            return rewrite_internal_forum_url(target, domain=domain)
    if base_name == "viewtopic.php":
        kv = dict(pairs)
        topic_id = kv.get("id", "")
        if topic_id.isdigit():
            page = kv.get("p")
            if page and page.isdigit() and int(page) > 1:
                out = f"viewtopic.php@id={int(topic_id)}&p={int(page)}.html"
            else:
                out = f"viewtopic.php@id={int(topic_id)}.html"
            return out + (f"#{parsed.fragment}" if parsed.fragment else "")
    elif base_name == "viewforum.php":
        kv = dict(pairs)
        forum_id = kv.get("id", "")
        if forum_id.isdigit():
            page = kv.get("p")
            if page and page.isdigit() and int(page) > 1:
                out = f"viewforum.php@id={int(forum_id)}&p={int(page)}.html"
            else:
                out = f"viewforum.php@id={int(forum_id)}.html"
            return out + (f"#{parsed.fragment}" if parsed.fragment else "")
    elif base_name == "profile.php":
        kv = dict(pairs)
        uid = kv.get("id", "")
        if uid.isdigit():
            return f"profile.php@id={int(uid)}.html" + (f"#{parsed.fragment}" if parsed.fragment else "")
    elif base_name == "userlist.php":
        kv = dict(pairs)
        canonical_keys = ["show_group", "sort_by", "sort_dir", "username", "p"]
        if all(k in kv for k in ("show_group", "sort_by", "sort_dir", "username")):
            ordered = [(k, kv[k]) for k in canonical_keys if k in kv]
            query = urlencode(ordered, doseq=True)
        else:
            query = urlencode(pairs, doseq=True)
        out = f"userlist.php@{query}.html" if query else "userlist.php.html"
        return out + (f"#{parsed.fragment}" if parsed.fragment else "")
    elif base_name == "search.php":
        kv = dict(pairs)
        if kv.get("action") == "show_user_posts" and kv.get("user_id", "").isdigit():
            return f"search.php@action=show_user_posts&user_id={int(kv['user_id'])}.html"
    elif base_name == "misc.php":
        kv = dict(pairs)
        if kv.get("action") == "rules":
            return "misc.php@action=rules.html"

    return unwrapped


class _FragmentSanitizer(HTMLParser):
    """Sanitize a Wayback HTML fragment or page without external DOM libraries."""

    def __init__(
        self,
        *,
        domain: str,
        url_rewriter: Callable[[str, str, str], tuple[str, str | None]] | None = None,
    ) -> None:
        super().__init__(convert_charrefs=False)
        self.domain = domain
        self.url_rewriter = url_rewriter
        self.out: list[str] = []
        self.skip_stack: list[str] = []
        self.unwrap_stack: list[bool] = []

    def handle_decl(self, decl: str) -> None:
        if not self.skip_stack:
            self.out.append(f"<!{decl}>")

    def handle_pi(self, data: str) -> None:
        if not self.skip_stack:
            self.out.append(f"<?{data}>")

    def handle_comment(self, data: str) -> None:
        if self.skip_stack:
            return
        if any(marker in data for marker in WAYBACK_COMMENT_MARKERS):
            return
        self.out.append(f"<!--{data}-->")

    def handle_data(self, data: str) -> None:
        if not self.skip_stack:
            self.out.append(WAYBACK_TEXT_URL_RE.sub(lambda m: m.group(1), data))

    def handle_entityref(self, name: str) -> None:
        if not self.skip_stack:
            self.out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if not self.skip_stack:
            self.out.append(f"&#{name};")

    def _should_skip_element(self, tag: str, attr_map: dict[str, str]) -> bool:
        if tag in {"script", "form", "iframe"}:
            return True
        tag_id = attr_map.get("id", "")
        if tag_id in {
            "wm-ipp-base",
            "wm-ipp-print",
            "wm-ipp",
            "donato",
            "mybb-counter",
            "pun-ulinks",
            "pun-status",
            "pun-announcement",
            "pun-about",
            "pun-break1",
            "pun-break2",
            "pun-break3",
            "pun-break4",
            "qpsContainer",
            "navregister",
            "navlogin",
            "navsearch",
            "navmessages",
        }:
            return True
        classes = attr_map.get("class", "").split()
        if any(c.startswith(("wb-", "wm-")) for c in classes):
            return True
        if tag == "div" and "postlink" in classes:
            return True
        if tag == "div" and "section" in classes and "border:0 !important" in attr_map.get("style", "").lower():
            return True
        if tag in {"link", "style"}:
            joined = f"{attr_map.get('href', '')} {attr_map.get('src', '')}"
            if any(m in joined for m in WAYBACK_ATTR_MARKERS):
                return True
        return False

    def _process_tag(self, tag: str, attrs: list[tuple[str, str | None]], *, self_closing: bool) -> None:
        lower = tag.lower()
        if self.skip_stack:
            if not self_closing and lower not in VOID_ELEMENTS:
                self.skip_stack.append(lower)
            return

        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if self._should_skip_element(lower, attr_map):
            if not self_closing and lower not in VOID_ELEMENTS:
                self.skip_stack.append(lower)
            return

        if lower == "a":
            raw_href = attr_map.get("href", "")
            if is_secondary_blocked_href(unwrap_wayback_url(raw_href)):
                self.unwrap_stack.append(True)
                return

        new_attrs: list[tuple[str, str | None]] = []
        replacement_html: str | None = None
        is_external_anchor = False

        for name, val in attrs:
            lname = name.lower()
            if lname.startswith("on"):
                continue
            if lname == "href" and val and val.strip().lower().startswith("javascript:"):
                continue
            if lname in {"href", "src", "poster", "data", "background"} and val is not None:
                rewritten = rewrite_internal_forum_url(val, domain=self.domain)
                if self.url_rewriter is not None:
                    rewritten, maybe_replace = self.url_rewriter(lower, lname, rewritten)
                    if maybe_replace is not None:
                        replacement_html = maybe_replace
                if lower == "a" and lname == "href" and rewritten.startswith(("http://", "https://")):
                    is_external_anchor = True
                new_attrs.append((name, rewritten))
            else:
                new_attrs.append((name, val))

        if replacement_html is not None:
            self.out.append(replacement_html)
            if not self_closing and lower not in VOID_ELEMENTS:
                self.skip_stack.append(lower)
            return

        if is_external_anchor:
            present = {k.lower() for k, _ in new_attrs}
            if "rel" not in present:
                new_attrs.append(("rel", "nofollow noopener"))
            if "target" not in present:
                new_attrs.append(("target", "_blank"))

        if lower == "a" and not self_closing:
            self.unwrap_stack.append(False)

        slash = "/" if self_closing else ""
        self.out.append(f"<{tag}{format_attrs(new_attrs)}{slash}>")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._process_tag(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._process_tag(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if self.skip_stack:
            if lower not in VOID_ELEMENTS and lower in self.skip_stack:
                idx = len(self.skip_stack) - 1
                while idx >= 0 and self.skip_stack[idx] != lower:
                    idx -= 1
                del self.skip_stack[idx:]
            return
        if lower == "a" and self.unwrap_stack:
            if self.unwrap_stack.pop():
                return
        if lower not in VOID_ELEMENTS:
            self.out.append(f"</{tag}>")


def strip_wayback_and_live_markup(
    fragment_html: str,
    *,
    domain: str = "7dneyleta.ru",
    url_rewriter: Callable[[str, str, str], tuple[str, str | None]] | None = None,
) -> str:
    cleaner = _FragmentSanitizer(domain=domain, url_rewriter=url_rewriter)
    cleaner.feed(fragment_html)
    cleaner.close()
    return "".join(cleaner.out)


class WaybackHttpClient:
    """Rate-limited, optionally cached HTTP client for Wayback CDX and playback requests."""

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        retries: int = 4,
        retry_delay: float = 2.5,
        delay: float = 1.0,
        cache_dir: Path | None = None,
        refresh: bool = False,
        opener: Callable[..., object] | None = None,
    ) -> None:
        self.timeout = timeout
        self.retries = retries
        self.retry_delay = retry_delay
        self.delay = delay
        self.cache_dir = cache_dir
        self.refresh = refresh
        self._opener = opener
        self._rate_lock = threading.Lock()
        self._next_allowed_ts = 0.0
        if self.cache_dir is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _wait_rate_slot(self) -> None:
        if self.delay <= 0:
            return
        with self._rate_lock:
            now = time.monotonic()
            target = max(now, self._next_allowed_ts)
            self._next_allowed_ts = target + self.delay
            wait_s = target - now
        if wait_s > 0:
            time.sleep(wait_s)

    def fetch_bytes(self, url: str, *, suffix: str = ".bin") -> bytes:
        cache_path: Path | None = None
        if self.cache_dir is not None:
            digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
            cache_path = self.cache_dir / f"{digest}{suffix}"
            if not self.refresh and cache_path.exists():
                return cache_path.read_bytes()

        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            self._wait_rate_slot()
            try:
                req = Request(url, headers={"User-Agent": USER_AGENT})
                if self._opener is not None:
                    with self._opener(req, timeout=self.timeout) as resp:
                        data = resp.read()
                else:
                    with urlopen(req, timeout=self.timeout) as resp:
                        data = resp.read()
                if cache_path is not None:
                    tmp_path = cache_path.with_name(f"{cache_path.name}.{threading.get_ident()}.tmp")
                    tmp_path.write_bytes(data)
                    os.replace(tmp_path, cache_path)
                return data
            except HTTPError as exc:
                last_error = exc
                if exc.code == 404 or attempt == self.retries:
                    break
                backoff = self.retry_delay * (2 ** (attempt - 1) if exc.code in {429, 503, 504} else 1)
                time.sleep(backoff)
            except (URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt == self.retries:
                    break
                time.sleep(self.retry_delay)

        assert last_error is not None
        raise last_error

    def fetch_json(self, url: str) -> object:
        return json.loads(self.fetch_bytes(url, suffix=".json").decode("utf-8"))


def parse_topic_url_info(original_url: str, *, include_pid_urls: bool = False) -> tuple[int | None, int | None, str] | None:
    """Return `(topic_id, page, url_kind)` for a viewtopic URL or None if unsupported."""
    parsed = urlsplit(html.unescape(original_url))
    if posixpath.basename(parsed.path) != "viewtopic.php":
        return None
    if "*****" in parsed.query:
        return None
    kv = dict(clean_query_pairs(parsed.query))
    raw_id = kv.get("id", "")
    if raw_id.isdigit():
        raw_p = kv.get("p", "")
        page = int(raw_p) if raw_p.isdigit() else 1
        return int(raw_id), page, "id"
    if include_pid_urls and kv.get("pid", "").isdigit():
        return None, None, "pid"
    return None


def infer_topic_id_from_html(html_text: str) -> int | None:
    patterns = (
        r'viewtopic\.php\?id=(\d+)',
        r'viewtopic\.php@id=(\d+)',
    )
    for pat in patterns:
        match = re.search(pat, html_text)
        if match:
            return int(match.group(1))
    return None


def sample_captures(items: list[CaptureRecord], *, sample_by: str, max_captures: int) -> list[CaptureRecord]:
    if sample_by == "year":
        by_year: dict[str, list[CaptureRecord]] = {}
        for item in items:
            by_year.setdefault(item.timestamp[:4], []).append(item)
        years = sorted(by_year)
        selected: list[CaptureRecord] = []
        for idx, year in enumerate(years):
            bucket = by_year[year]
            if idx == 0:
                selected.append(min(bucket, key=lambda item: item.timestamp))
            else:
                selected.append(max(bucket, key=lambda item: item.timestamp))
        selected.sort(key=lambda item: item.timestamp, reverse=True)
        return selected[:max_captures]
    return sorted(items, key=lambda item: item.timestamp, reverse=True)[:max_captures]


def _fetch_single_capture(
    cap: CaptureRecord,
    *,
    client: WaybackHttpClient,
    snapshots_dir: Path,
    topic_filter: set[int] | None,
    refresh: bool,
) -> tuple[str, dict[str, object] | None]:
    digest_short = (cap.digest or hashlib.sha1(cap.original.encode("utf-8")).hexdigest())[:10]
    page_tag = f"p{cap.page}" if cap.page is not None else "pid"
    topic_tag = f"t{cap.topic_id}" if cap.topic_id is not None else "unknown"
    rel_out = Path("topics") / topic_tag / f"{cap.timestamp}_{page_tag}_{digest_short}.html"
    out_path = snapshots_dir / rel_out

    if out_path.exists() and not refresh:
        html_text = decode_html_bytes(out_path.read_bytes())
        ok, reason, posts = validate_forum_page(html_text)
        status = "reused" if ok else "invalid"
    else:
        raw_bytes: bytes | None = None
        fetch_err = ""
        for mode in ("id_", ""):
            playback_url = f"{WAYBACK_PLAYBACK_PREFIX}/{cap.timestamp}{mode}/{cap.original}"
            try:
                raw_bytes = client.fetch_bytes(playback_url, suffix=".html")
                break
            except Exception as exc:
                fetch_err = str(exc)
        if raw_bytes is None:
            return (
                "fetch_error",
                {
                    "topic_id": cap.topic_id,
                    "page": cap.page,
                    "timestamp": cap.timestamp,
                    "original": cap.original,
                    "digest": cap.digest,
                    "valid": False,
                    "reason": f"fetch-error:{fetch_err}",
                },
            )

        html_text = decode_html_bytes(raw_bytes)
        ok, reason, posts = validate_forum_page(html_text)
        if ok:
            resolved_topic_id = cap.topic_id or infer_topic_id_from_html(html_text)
            if topic_filter is not None and resolved_topic_id not in topic_filter:
                return ("filtered_out", None)
            if resolved_topic_id is not None and cap.topic_id is None:
                rel_out = Path("topics") / f"t{resolved_topic_id}" / f"{cap.timestamp}_{page_tag}_{digest_short}.html"
                out_path = snapshots_dir / rel_out
            cap.topic_id = resolved_topic_id
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(html_text, encoding="utf-8")
            status = "downloaded_valid"
        else:
            status = "invalid"

    return (
        status,
        {
            "topic_id": cap.topic_id,
            "page": cap.page,
            "timestamp": cap.timestamp,
            "original": cap.original,
            "digest": cap.digest,
            "path": str(rel_out) if ok else None,
            "valid": ok,
            "reason": reason,
            "post_ids": [p.post_id for p in posts],
        },
    )


def cmd_fetch(args: argparse.Namespace) -> int:
    snapshots_dir = args.snapshots_dir.resolve()
    topics_dir = snapshots_dir / "topics"
    topics_dir.mkdir(parents=True, exist_ok=True)
    index_path = snapshots_dir / "index.json"
    report_path = (args.report or (snapshots_dir / "fetch-report.json")).resolve()
    cache_dir = args.cache_dir.resolve() if args.cache_dir else (snapshots_dir / "_cache")

    existing_by_path: dict[str, dict[str, object]] = {}
    if index_path.is_file() and not args.refresh:
        try:
            old_payload = json.loads(index_path.read_text(encoding="utf-8"))
            for item in old_payload.get("snapshots", []):
                p = item.get("path")
                if p and item.get("valid") and (snapshots_dir / p).is_file():
                    existing_by_path[str(p)] = item
        except Exception:
            pass

    client = WaybackHttpClient(
        timeout=args.timeout,
        retries=args.retries,
        retry_delay=args.retry_delay,
        delay=args.delay,
        cache_dir=cache_dir,
        refresh=args.refresh,
    )

    topic_filter = set(args.topic_id) if args.topic_id else None
    query = urlencode(
        {
            "url": f"{args.domain}/viewtopic.php",
            "matchType": "prefix",
            "output": "json",
            "fl": "timestamp,original,statuscode,mimetype,digest",
            "filter": ["statuscode:200", "mimetype:text/html"],
            "collapse": "digest",
            "limit": "100000",
        },
        doseq=True,
    )
    log(f"Querying Wayback CDX for {args.domain}/viewtopic.php (prefix)")
    rows = client.fetch_json(f"{WAYBACK_CDX_URL}?{query}")
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("Wayback CDX returned unexpected payload")

    grouped: dict[str, list[CaptureRecord]] = {}
    for row in rows[1:]:
        if not isinstance(row, list) or len(row) < 5:
            continue
        ts, orig, _, _, digest = [str(x) for x in row[:5]]
        norm_orig = normalize_original_url(orig)
        info = parse_topic_url_info(norm_orig, include_pid_urls=args.include_pid_urls)
        if info is None:
            continue
        topic_id, page, kind = info
        if topic_filter is not None and topic_id is not None and topic_id not in topic_filter:
            continue
        key = f"t{topic_id}_p{page}" if kind == "id" else f"pid_{norm_orig}"
        grouped.setdefault(key, []).append(
            CaptureRecord(timestamp=ts, original=norm_orig, digest=digest, topic_id=topic_id, page=page)
        )

    captures_to_fetch: list[CaptureRecord] = []
    for key in sorted(grouped):
        captures_to_fetch.extend(
            sample_captures(
                grouped[key],
                sample_by=args.sample_by,
                max_captures=args.max_captures_per_url,
            )
        )

    if args.limit_urls is not None:
        captures_to_fetch = captures_to_fetch[: args.limit_urls]

    log(f"Downloading/validating {len(captures_to_fetch)} unique CDX captures (sample={args.sample_by}, workers={args.workers})")
    results: dict[int, dict[str, object]] = {}
    stats = Counter()
    total = len(captures_to_fetch)

    def write_checkpoint(entries_list: list[dict[str, object]]) -> dict[str, object]:
        merged_map: dict[str, dict[str, object]] = dict(existing_by_path)
        ordered_entries: list[dict[str, object]] = []
        seen_paths: set[str] = set()
        for entry in entries_list:
            ordered_entries.append(entry)
            if entry.get("path"):
                seen_paths.add(str(entry["path"]))
        for p, old_entry in sorted(merged_map.items()):
            if p not in seen_paths:
                ordered_entries.append(old_entry)
        payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "domain": args.domain,
            "sample_by": args.sample_by,
            "summary": dict(stats),
            "snapshots": ordered_entries,
        }
        index_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload

    if args.workers <= 1:
        for idx, cap in enumerate(captures_to_fetch, start=1):
            status, entry = _fetch_single_capture(
                cap,
                client=client,
                snapshots_dir=snapshots_dir,
                topic_filter=topic_filter,
                refresh=args.refresh,
            )
            stats[status] += 1
            if entry is not None:
                results[idx] = entry
            if idx % 25 == 0 or idx == total:
                log(f"[{idx}/{total}] valid={stats['downloaded_valid'] + stats['reused']} invalid={stats['invalid']} err={stats['fetch_error']}")
            if idx % 50 == 0:
                write_checkpoint([results[k] for k in sorted(results)])
    else:
        completed = 0
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            future_map = {
                pool.submit(
                    _fetch_single_capture,
                    cap,
                    client=client,
                    snapshots_dir=snapshots_dir,
                    topic_filter=topic_filter,
                    refresh=args.refresh,
                ): idx
                for idx, cap in enumerate(captures_to_fetch, start=1)
            }
            for future in as_completed(future_map):
                idx = future_map[future]
                completed += 1
                status, entry = future.result()
                stats[status] += 1
                if entry is not None:
                    results[idx] = entry
                if completed % 25 == 0 or completed == total:
                    log(f"[{completed}/{total}] valid={stats['downloaded_valid'] + stats['reused']} invalid={stats['invalid']} err={stats['fetch_error']}")
                if completed % 50 == 0:
                    write_checkpoint([results[k] for k in sorted(results)])

    # Also include any previously valid downloaded HTML files on disk not yet in index.json
    if not args.refresh:
        indexed_paths = {str(e.get("path")) for e in results.values() if e.get("path")} | set(existing_by_path)
        for html_file in sorted(topics_dir.rglob("*.html")):
            rel = str(html_file.relative_to(snapshots_dir))
            if rel in indexed_paths:
                continue
            txt = decode_html_bytes(html_file.read_bytes())
            ok, reason, posts = validate_forum_page(txt)
            if ok:
                tid = infer_topic_id_from_html(txt)
                if topic_filter is None or tid in topic_filter:
                    existing_by_path[rel] = {
                        "topic_id": tid,
                        "page": None,
                        "timestamp": html_file.name.split("_", 1)[0],
                        "original": "",
                        "digest": "",
                        "path": rel,
                        "valid": True,
                        "reason": reason,
                        "post_ids": [p.post_id for p in posts],
                    }

    index_payload = write_checkpoint([results[k] for k in sorted(results)])
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(index_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"Fetch complete: {index_path}")
    return 0


def canonical_topic_filename(topic_id: int, page: int) -> str:
    if page == 1:
        return f"viewtopic.php@id={topic_id}.html"
    return f"viewtopic.php@id={topic_id}&p={page}.html"


def canonical_topic_href(topic_id: int, page: int) -> str:
    if page == 1:
        return f"viewtopic.php@id={topic_id}.html"
    return f"viewtopic.php@id={topic_id}&amp;p={page}.html"


def displayed_topic_pages(pages: list[int], current: int) -> list[int]:
    if len(pages) <= 9:
        return pages
    index = pages.index(current)
    if index <= 4:
        selected = pages[:7] + [pages[-1]]
    elif index >= len(pages) - 5:
        selected = [pages[0]] + pages[-7:]
    else:
        selected = [pages[0]] + pages[index - 2 : index + 3] + [pages[-1]]
    deduped: list[int] = []
    for page in selected:
        if page not in deduped:
            deduped.append(page)
    return deduped


def render_pagelink(topic_id: int, pages: list[int], current: int) -> str:
    if len(pages) <= 1:
        return '<div class="pagelink">Страница: <strong>1</strong></div>'
    parts = ['<div class="pagelink">Страница: ']
    current_index = pages.index(current)
    if current_index > 0:
        prev_page = pages[current_index - 1]
        parts.append(f'<a class="prev" href="{canonical_topic_href(topic_id, prev_page)}">«</a>\xa0\xa0')
    last_written: int | None = None
    for page in displayed_topic_pages(pages, current):
        if last_written is not None and page - last_written > 2:
            parts.append("\xa0…")
        parts.append("\xa0")
        if page == current:
            parts.append(f"<strong>{page}</strong>")
        else:
            parts.append(f'<a href="{canonical_topic_href(topic_id, page)}">{page}</a>')
        last_written = page
    if current_index < len(pages) - 1:
        next_page = pages[current_index + 1]
        parts.append(f'\xa0\xa0<a class="next" href="{canonical_topic_href(topic_id, next_page)}">»</a>')
    parts.append("</div>")
    return "".join(parts)


def render_forum_preview(topic_label: str, topic_id: int, pages: list[int]) -> str:
    if len(pages) <= 1:
        return ""
    if len(pages) <= 4:
        shown = pages
    else:
        shown = []
        for page in pages[:3] + [pages[-1]]:
            if page not in shown:
                shown.append(page)
    pieces: list[str] = []
    last_page: int | None = None
    for page in shown:
        if last_page is not None and page - last_page > 2:
            pieces.append("\xa0…")
        pieces.append("\xa0")
        pieces.append(
            f'<a href="{canonical_topic_href(topic_id, page)}">'
            f'<span class="acchide">Тема\xa0{html.escape(topic_label)}\xa0Page\xa0</span>{page}</a>'
        )
        last_page = page
    return "".join(pieces)


def build_normalized_shell(raw_html: str, *, domain: str) -> str:
    """Normalize a Wayback-only topic HTML into a clean local archive shell."""
    title_match = re.search(r"<title>(.*?)</title>", raw_html, re.S | re.IGNORECASE)
    title_text = html.unescape(title_match.group(1)).strip() if title_match else ""
    cleaned = strip_wayback_and_live_markup(raw_html, domain=domain)
    fresh_head = HEAD_TEMPLATE.format(title=html.escape(title_text))
    cleaned = re.sub(r"<head\b[^>]*>.*?</head>", fresh_head, cleaned, count=1, flags=re.S | re.IGNORECASE)
    cleaned = re.sub(
        r"<body\b[^>]*>",
        '<body class="archive-readonly">',
        cleaned,
        count=1,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r'(<div\b[^>]*\bid="pun"[^>]*>)',
        '<div class="ru isguest gid3" id="pun">',
        cleaned,
        count=1,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r'(<div\b[^>]*\bid="pun-navlinks"[^>]*>.*?)<ul\b[^>]*class="[^"]*container[^"]*"[^>]*>.*?</ul>',
        r"\1" + NAV_TEMPLATE,
        cleaned,
        count=1,
        flags=re.S | re.IGNORECASE,
    )
    cleaned = re.sub(
        r'<div\b[^>]*\bid="html-header"[^>]*>\s*<img\b[^>]*>\s*(?:</img>)?\s*</div>',
        '<div id="html-header">\n<img src="../forumfiles.ru/files/0016/da/f1/41051.jpg"/>\n</div>',
        cleaned,
        count=1,
        flags=re.S | re.IGNORECASE,
    )
    if not cleaned.lstrip().lower().startswith("<!doctype"):
        cleaned = "<!DOCTYPE html>\n" + cleaned
    return cleaned


def split_topic_shell(shell_html: str) -> tuple[str, str]:
    """Return `(prefix_before_topic_div, suffix_after_topic_div)` from a topic page shell."""
    topic_match = re.search(r'<div\s+class="topic"[^>]*>', shell_html, re.IGNORECASE)
    if not topic_match:
        raise ValueError('Topic shell is missing <div class="topic">')
    topic_start = topic_match.start()
    end_rel = _find_matching_div_end(shell_html[topic_start:])
    if end_rel is None:
        raise ValueError('Could not find closing </div> for <div class="topic">')
    topic_end = topic_start + end_rel
    return shell_html[:topic_start], shell_html[topic_end:]


def update_post_fragment(
    post: ExtractedPost,
    *,
    classes: list[str],
    display_num: int,
    mark_recovered: bool,
) -> str:
    """Update class list, ordinal `<strong>N</strong>`, anchor links, and optional Wayback badge."""
    frag = post.raw_html

    def replace_open_div(match: re.Match[str]) -> str:
        tag_text = match.group(0)
        class_str = " ".join(classes)
        if re.search(r'\bclass="[^"]*"', tag_text):
            tag_text = re.sub(r'\bclass="[^"]*"', f'class="{class_str}"', tag_text, count=1)
        elif re.search(r"\bclass='[^']*'", tag_text):
            tag_text = re.sub(r"\bclass='[^']*'", f'class="{class_str}"', tag_text, count=1)
        if mark_recovered and not post.is_local and post.wayback_ts and "data-wayback-ts=" not in tag_text:
            tag_text = tag_text[:-1] + f' data-wayback-ts="{html.escape(post.wayback_ts, quote=True)}">'
        return tag_text

    frag = re.sub(r"<div\b[^>]*>", replace_open_div, frag, count=1)

    def replace_h3(match: re.Match[str]) -> str:
        h3_html = match.group(0)
        h3_html = re.sub(r"<strong>\d+</strong>", f"<strong>{display_num}</strong>", h3_html, count=1)

        def rewrite_h3_anchor(a_match: re.Match[str]) -> str:
            a_tag = a_match.group(0)
            cls_m = re.search(r'\bclass=(["\'])(.*?)\1', a_tag, re.IGNORECASE)
            if not cls_m:
                return a_tag
            cls_tokens = cls_m.group(2).split()
            if "sharelink" not in cls_tokens and "permalink" not in cls_tokens:
                return a_tag
            if re.search(r'\bhref=(["\']).*?\1', a_tag, re.IGNORECASE):
                return re.sub(r'\bhref=(["\']).*?\1', f'href="#{post.id_attr}"', a_tag, count=1, flags=re.IGNORECASE)
            return a_tag

        h3_html = re.sub(r"<a\b[^>]*>", rewrite_h3_anchor, h3_html, flags=re.IGNORECASE)
        return h3_html

    frag = re.sub(r"<h3>\s*<span>.*?</span>\s*</h3>", replace_h3, frag, count=1, flags=re.S)
    if post.wayback_ts and len(post.wayback_ts) >= 14 and post.wayback_ts[:14].isdigit():
        frag = normalize_relative_dates(frag, wayback_ts_to_forum_date(post.wayback_ts))
    return frag


def wayback_ts_to_forum_date(wayback_ts: str) -> date:
    """Parse a 14-digit Wayback timestamp (UTC) into a forum-timezone (UTC+3) date."""
    return (
        datetime.strptime(wayback_ts[:14], "%Y%m%d%H%M%S")
        .replace(tzinfo=timezone.utc)
        .astimezone(FORUM_TZ)
        .date()
    )


def extract_wayback_timestamp(raw_html: str) -> str | None:
    """Extract a 14-digit Wayback capture timestamp from raw snapshot HTML, if present."""
    match = re.search(r'__wm\.wombat\([^)]*"(\d{14})"', raw_html)
    if match:
        return match.group(1)
    match = re.search(r"web\.archive\.org/web/(\d{14})", raw_html)
    return match.group(1) if match else None


def normalize_relative_dates(
    html_text: str,
    anchor_date: date,
    *,
    allow_userlist_td: bool = False,
) -> str:
    """Replace PunBB UI relative dates ('Сегодня' / 'Вчера') with YYYY-MM-DD strings."""
    today_str = anchor_date.strftime("%Y-%m-%d")
    yesterday_str = (anchor_date - timedelta(days=1)).strftime("%Y-%m-%d")

    def resolve_word(word: str) -> str:
        return today_str if word == "Сегодня" else yesterday_str

    def sub_word(pattern: str, text: str, *, flags: int = 0) -> str:
        return re.sub(
            pattern,
            lambda m: f"{m.group(1)}{resolve_word(m.group(2))}{m.group(3)}",
            text,
            flags=flags,
        )

    out = html_text
    # 1. Post author sidebar last visit: <li class="pa-last-visit">Последний визит:<br/>Сегодня 12:34:56</li>
    out = sub_word(
        r"(<li\b[^>]*\bpa-last-visit\b[^>]*>Последний визит:<br/?>)(Сегодня|Вчера)(\s+\d{2}:\d{2}:\d{2}</li>)",
        out,
    )
    # 2. Post author sidebar registration date: <li class="pa-reg">Зарегистрирован: Сегодня</li>
    out = sub_word(
        r"(<li\b[^>]*\bpa-reg\b[^>]*>Зарегистрирован:\s*)(Сегодня|Вчера)(</li>)",
        out,
    )
    # 3. Post header permalink: <a class="permalink" ...>Сегодня 12:34:56</a>
    out = sub_word(
        r"(<a\b[^>]*\bclass=(?:\"[^\"]*\bpermalink\b[^\"]*\"|'[^']*\bpermalink\b[^']*')[^>]*>)(Сегодня|Вчера)(\s+\d{2}:\d{2}:\d{2}</a>)",
        out,
    )
    # 4. Official post lastedit footer (never plain <p> inside <blockquote>)
    out = sub_word(
        r'(<p class="lastedit">Отредактировано [^<]*\()(Сегодня|Вчера)(\s+\d{2}:\d{2}:\d{2}\)</p>)',
        out,
    )
    # 5. Profile summary fields (last visit, last post, registered)
    out = sub_word(
        r"(<span>(?:Последний визит|Последнее сообщение|Зарегистрирован):</span>\s*<strong>)(Сегодня|Вчера)((?:\s+\d{2}:\d{2}:\d{2})?</strong>)",
        out,
    )
    # 6. Forum topic table last-post link: <td class="tcr"><a ...>Сегодня 12:34:56</a>
    out = sub_word(
        r'(<td class="tcr"><a\b[^>]*>)(Сегодня|Вчера)(\s+\d{2}:\d{2}:\d{2}</a>)',
        out,
    )
    # 7. Forum index last-post span: <td class="tcr"><a ...>...</a><br/><span>Сегодня 12:34:56 - Author
    out = sub_word(
        r'(<td class="tcr"><a\b[^>]*>[^<]*</a><br/?><span>)(Сегодня|Вчера)(\s+\d{2}:\d{2}:\d{2} - )',
        out,
    )
    # 8. search.php post result headers: <h3><span>...<a href="viewtopic.php@...#pN">Сегодня 12:34:56</a></span></h3>
    out = re.sub(
        r"<h3><span>.*?</span></h3>",
        lambda hm: sub_word(
            r'(<a\b[^>]*href="viewtopic\.php@[^"]*#p\d+"[^>]*>)(Сегодня|Вчера)(\s+\d{2}:\d{2}:\d{2}</a>)',
            hm.group(0),
        ),
        out,
        flags=re.S,
    )
    # 9. userlist.php last-visit column: <td class="tc3">Сегодня</td>
    if allow_userlist_td:
        out = sub_word(
            r'(<td class="tc3">)(Сегодня|Вчера)(</td>)',
            out,
        )
    return out


def parse_post_date_key(post: ExtractedPost) -> str | None:
    if post.data_posted is not None:
        return datetime.fromtimestamp(post.data_posted, tz=timezone.utc).strftime("%Y-%m-%d")
    match = re.search(r"(\d{4}-\d{2}-\d{2})", post.date_text)
    return match.group(1) if match else None


class MediaLocalizer:
    """Resolve forum/static assets locally and optionally download missing images from Wayback."""

    def __init__(
        self,
        *,
        archive_root: Path,
        stage_media_root: Path,
        fetch_media: bool,
        missing_media_mode: str,
        media_client: WaybackHttpClient | None,
    ) -> None:
        self.archive_root = archive_root
        self.archive_parent = archive_root.parent
        self.stage_media_root = stage_media_root
        self.wayback_media_root = stage_media_root / "wayback-media"
        self.fetch_media = fetch_media
        self.missing_media_mode = missing_media_mode
        self.client = media_client
        self.downloaded_map: dict[str, str] = {}
        self.failed_urls: set[str] = set()
        self.stats: Counter[str] = Counter()
        self._lock = threading.Lock()

    def _local_alias_relpath(self, url: str) -> str | None:
        parsed = urlsplit(url)
        if not parsed.scheme and not parsed.netloc:
            rel_path = unquote(parsed.path)
            if rel_path.startswith("../"):
                candidate = (self.archive_root / rel_path).resolve(strict=False)
                if candidate.is_file():
                    return rel_path
            elif not rel_path.startswith("/"):
                candidate = (self.archive_root / rel_path).resolve(strict=False)
                if candidate.is_file():
                    return rel_path
            return None

        host = parsed.netloc.casefold()
        rel_tail = unquote(parsed.path).lstrip("/")
        if not rel_tail:
            return None

        alias_roots: list[Path] = []
        if host in {"my.forum4.ru", "forum4.ru", "forumavatars.ru", "7dneyleta.ru", "www.7dneyleta.ru"} and rel_tail.startswith("img/avatars/"):
            alias_roots.append(self.archive_parent / "forumavatars.ru")
        elif host in {"my.forum4.ru", "forum4.ru", "forumstatic.ru"} and rel_tail.startswith("style/"):
            alias_roots.append(self.archive_parent / "forumstatic.ru")
        elif host in {"my.forum4.ru", "forum4.ru", "forumstatic.ru", "forumfiles.ru"}:
            alias_roots.append(self.archive_parent / "forumstatic.ru")
            alias_roots.append(self.archive_parent / "forumfiles.ru")

        alias_roots.append(self.archive_parent / host)
        if parsed.scheme == "https":
            alias_roots.append(self.archive_parent / f"https@{host}")

        for base_dir in alias_roots:
            candidate = base_dir / rel_tail
            if candidate.is_file():
                rel = posixpath.relpath(candidate.as_posix(), self.archive_root.as_posix())
                return rel

        # Also check if already downloaded into wayback-media/ on disk.
        wb_rel_base = self._safe_media_relpath(url, "")
        for wb_root in (self.wayback_media_root, self.archive_parent / "wayback-media"):
            parent_dir = wb_root / wb_rel_base.parent
            if parent_dir.is_dir():
                for match in sorted(parent_dir.glob(f"{wb_rel_base.name}.*")):
                    if match.is_file() and not match.name.endswith(".view.html"):
                        rel_inside = match.relative_to(wb_root)
                        return f"../wayback-media/{rel_inside.as_posix()}"
        return None

    def _safe_media_relpath(self, url: str, ext: str) -> Path:
        parsed = urlsplit(url)
        host = re.sub(r"[^a-zA-Z0-9._-]+", "_", parsed.netloc.lower() or "unknown")
        raw_parts = [p for p in unquote(parsed.path).split("/") if p and p not in {".", ".."}]
        if not raw_parts:
            raw_parts = ["image"]
        safe_parts = [re.sub(r"[^a-zA-Z0-9._-]+", "_", p) for p in raw_parts[:-1]]
        stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", Path(raw_parts[-1]).stem) or "image"
        url_hash = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
        filename = f"{stem}_{url_hash}{ext}"
        return Path(host, *safe_parts, filename)

    def _ensure_viewer_file(self, asset_path: Path, rel_from_archive_parent: Path) -> None:
        viewer_path = asset_path.with_name(f"{asset_path.name}.view.html")
        if viewer_path.exists():
            return
        encoded_name = quote(asset_path.name, safe="!$&'()*+,-.;=@_~")
        content = (
            MEDIA_VIEWER_HTML.replace("__TITLE__", html.escape(rel_from_archive_parent.as_posix()))
            .replace("__ALT__", html.escape(asset_path.name))
            .replace("__SRC__", html.escape(encoded_name, quote=True))
        )
        viewer_path.write_text(content, encoding="utf-8")

    def _download_image_from_wayback(self, url: str, hint_ts: str = "") -> str | None:
        with self._lock:
            if url in self.downloaded_map:
                return self.downloaded_map[url]
            if url in self.failed_urls or not self.fetch_media or self.client is None:
                return None

        candidates: list[str] = []
        if hint_ts:
            candidates.append(f"{WAYBACK_PLAYBACK_PREFIX}/{hint_ts}im_/{url}")
        try:
            cdx_q = urlencode(
                {
                    "url": url,
                    "output": "json",
                    "fl": "timestamp,original,mimetype",
                    "filter": ["statuscode:200", "mimetype:image/.*"],
                    "limit": "5",
                    "matchType": "exact",
                },
                doseq=True,
            )
            rows = self.client.fetch_json(f"{WAYBACK_CDX_URL}?{cdx_q}")
            if isinstance(rows, list) and len(rows) > 1:
                for row in reversed(rows[1:]):
                    if isinstance(row, list) and len(row) >= 2:
                        candidates.append(f"{WAYBACK_PLAYBACK_PREFIX}/{row[0]}im_/{row[1]}")
        except Exception:
            pass

        seen: set[str] = set()
        for playback_url in candidates:
            if playback_url in seen:
                continue
            seen.add(playback_url)
            try:
                data = self.client.fetch_bytes(playback_url, suffix=".img")
            except Exception:
                continue
            ext = sniff_image_extension(data)
            if ext is None:
                continue
            rel_inside_wb = self._safe_media_relpath(url, ext)
            target_file = self.wayback_media_root / rel_inside_wb
            with self._lock:
                if url in self.downloaded_map:
                    return self.downloaded_map[url]
                target_file.parent.mkdir(parents=True, exist_ok=True)
                target_file.write_bytes(data)
                self._ensure_viewer_file(target_file, Path("wayback-media") / rel_inside_wb)
                rel_href = f"../wayback-media/{rel_inside_wb.as_posix()}"
                self.downloaded_map[url] = rel_href
                self.stats["media_downloaded"] += 1
                return rel_href

        with self._lock:
            self.failed_urls.add(url)
        return None

    def localize_post_html(self, fragment_html: str, *, domain: str, hint_ts: str) -> str:
        def rewriter(tag: str, attr: str, url: str) -> tuple[str, str | None]:
            parsed = urlsplit(url)
            if parsed.scheme in {"javascript", "mailto", "tel", "data"} or (not parsed.path and parsed.fragment):
                return url, None

            local_rel = self._local_alias_relpath(url)
            if local_rel is not None:
                self.stats["media_resolved_local"] += 1
                if tag == "a" and attr == "href":
                    target_on_disk = (self.archive_root / local_rel).resolve(strict=False)
                    viewer = target_on_disk.with_name(f"{target_on_disk.name}.view.html")
                    if viewer.is_file():
                        return f"{local_rel}.view.html", None
                return local_rel, None

            if tag == "img" and attr == "src" and parsed.scheme in {"http", "https"}:
                downloaded = self._download_image_from_wayback(url, hint_ts)
                if downloaded is not None:
                    return downloaded, None
                self.stats["media_missing"] += 1
                if self.missing_media_mode == "placeholder":
                    safe_url = html.escape(url, quote=True)
                    placeholder = (
                        f'<span class="archive-missing-media">Изображение недоступно в архиве: '
                        f'<a href="{safe_url}" rel="nofollow noopener" target="_blank">{html.escape(url)}</a></span>'
                    )
                    return url, placeholder
                return url, None

            if tag == "a" and attr == "href" and parsed.scheme in {"http", "https"}:
                ext = Path(unquote(parsed.path)).suffix.lower()
                if url in self.downloaded_map:
                    return f"{self.downloaded_map[url]}.view.html", None
                if ext in IMAGE_EXTENSIONS and self.fetch_media:
                    downloaded = self._download_image_from_wayback(url, hint_ts)
                    if downloaded is not None:
                        return f"{downloaded}.view.html", None
            return url, None

        return strip_wayback_and_live_markup(fragment_html, domain=domain, url_rewriter=rewriter)


def load_snapshots(
    snapshots_dirs: list[Path],
    *,
    topic_filter: set[int] | None,
    max_date: str | None,
) -> dict[int, dict[int, list[ExtractedPost]]]:
    """Load and validate Wayback posts from structured `fetch` dirs or flat raw dirs."""
    by_topic: dict[int, dict[int, list[ExtractedPost]]] = {}

    def ingest_file(path: Path, *, hinted_topic_id: int | None = None, hinted_ts: str = "") -> None:
        html_text = decode_html_bytes(path.read_bytes())
        ok, _, posts = validate_forum_page(html_text)
        if not ok:
            return
        topic_id = hinted_topic_id
        if topic_id is None:
            match = TOPIC_FILE_RE.match(path.name)
            if match:
                topic_id = int(match.group(1))
            else:
                topic_id = infer_topic_id_from_html(html_text)
        if topic_id is None:
            return
        if topic_filter is not None and topic_id not in topic_filter:
            return

        ts = hinted_ts
        if not ts:
            ts_match = re.match(r"^(\d{14})_", path.name)
            if ts_match:
                ts = ts_match.group(1)

        topic_bucket = by_topic.setdefault(topic_id, {})
        for post in posts:
            post.source_page = path.name
            post.wayback_ts = ts
            post.is_local = False
            if max_date is not None:
                pdate = parse_post_date_key(post)
                if pdate is not None and pdate > max_date:
                    continue
            topic_bucket.setdefault(post.post_id, []).append(post)

    for sdir in snapshots_dirs:
        sdir = sdir.resolve()
        if not sdir.exists():
            raise SystemExit(f"Snapshots directory not found: {sdir}")
        index_file = sdir / "index.json"
        if index_file.is_file():
            payload = json.loads(index_file.read_text(encoding="utf-8"))
            for item in payload.get("snapshots", []):
                if not item.get("valid") or not item.get("path"):
                    continue
                tid = item.get("topic_id")
                fpath = sdir / item["path"]
                if fpath.is_file():
                    ingest_file(fpath, hinted_topic_id=tid, hinted_ts=str(item.get("timestamp", "")))
            continue

        for html_file in sorted(sdir.rglob("*.html")):
            if html_file.is_file():
                ingest_file(html_file)

    return by_topic


def select_best_wayback_post(candidates: list[ExtractedPost]) -> ExtractedPost:
    """Pick newest non-blanked Wayback version; fall back to newest if all are short."""
    def score(post: ExtractedPost) -> tuple[int, int, str]:
        non_deleted = 0 if is_deleted_content(post.content_text) else 1
        return (non_deleted, min(post.content_len, 10000), post.wayback_ts)

    return max(candidates, key=score)


def update_viewforum_rows(
    html_text: str,
    *,
    topic_pages: dict[int, list[int]],
    topic_meta: dict[int, tuple[int, str, str, int]],
) -> tuple[str, bool]:
    """Update affected topic rows in a `viewforum.php@id=*.html` file."""
    changed = False

    def replace_row(match: re.Match[str]) -> str:
        nonlocal changed
        row_html = match.group(0)
        link_match = re.search(
            r'<a\b[^>]*href="viewtopic\.php@id=(\d+)(?:(?:&amp;|&)p=\d+)?\.html"[^>]*>.*?</a>',
            row_html,
            re.S | re.IGNORECASE,
        )
        if not link_match:
            return row_html
        topic_id = int(link_match.group(1))
        if topic_id not in topic_pages:
            return row_html

        pages = topic_pages[topic_id]
        last_post_id, date_text, author, total_posts = topic_meta[topic_id]

        def replace_tclcon(tcl_match: re.Match[str]) -> str:
            tcl_html = tcl_match.group(0)
            acchide_m = re.search(r'<span class="acchide">(\d+)</span>', tcl_html)
            row_label = acchide_m.group(1) if acchide_m else "1"
            byuser_m = re.search(r'<span class="byuser">.*?</span>', tcl_html, re.S)
            parts = []
            if acchide_m:
                parts.append(acchide_m.group(0))
                parts.append(" ")
            parts.append(link_match.group(0))
            if byuser_m:
                parts.append(" ")
                parts.append(byuser_m.group(0))
            preview = render_forum_preview(row_label, topic_id, pages)
            if preview:
                parts.append("\xa0  [")
                parts.append(preview)
                parts.append(" ]")
            return f'<div class="tclcon">{"".join(parts)}</div>'

        updated_row = re.sub(
            r'<div class="tclcon">.*?</div>',
            replace_tclcon,
            row_html,
            count=1,
            flags=re.S,
        )
        updated_row = re.sub(
            r'<td class="tc2">\s*\d+\s*</td>',
            f'<td class="tc2">{max(0, total_posts - 1)}</td>',
            updated_row,
            count=1,
        )
        last_href = f"{canonical_topic_href(topic_id, pages[-1])}#p{last_post_id}"
        new_tcr = (
            f'<td class="tcr"><a href="{last_href}">{html.escape(date_text)}</a> '
            f'<span class="byuser">\xa0{html.escape(author)}</span></td>'
        )
        updated_row = re.sub(r'<td class="tcr">.*?</td>', new_tcr, updated_row, count=1, flags=re.S)
        if updated_row != row_html:
            changed = True
        return updated_row

    updated = re.sub(r"<tr\b[^>]*>.*?</tr>", replace_row, html_text, flags=re.S)
    return updated, changed


def update_index_tcr(
    html_text: str,
    *,
    affected_topics: set[int],
    topic_pages: dict[int, list[int]],
    topic_meta: dict[int, tuple[int, str, str, int]],
    topic_titles: dict[int, str],
) -> tuple[str, bool]:
    changed = False

    def replace_tcr(match: re.Match[str]) -> str:
        nonlocal changed
        td_html = match.group(0)
        link_match = re.search(
            r'href="viewtopic\.php@id=(\d+)(?:(?:&amp;|&)p=\d+)?\.html(?:#p\d+)?"[^>]*>(.*?)</a>',
            td_html,
            re.S,
        )
        if not link_match:
            return td_html
        topic_id = int(link_match.group(1))
        if topic_id not in affected_topics:
            return td_html
        last_post_id, date_text, author, _ = topic_meta[topic_id]
        last_page = topic_pages[topic_id][-1]
        title = topic_titles.get(topic_id) or strip_html_tags(link_match.group(2))
        new_td = (
            f'<td class="tcr"><a href="{canonical_topic_href(topic_id, last_page)}#p{last_post_id}">'
            f"{html.escape(title)}</a><br/><span>{html.escape(date_text)} - {html.escape(author)}</span></td>"
        )
        if new_td != td_html:
            changed = True
        return new_td

    updated = re.sub(r'<td class="tcr">.*?</td>', replace_tcr, html_text, flags=re.S)
    return updated, changed


def rewrite_post_anchors(html_text: str, *, post_location: dict[int, tuple[int, str]]) -> tuple[str, int]:
    count = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal count
        prefix, current_file, url_tid_str, frag, pid_str, suffix = match.groups()
        post_id = int(pid_str)
        target = post_location.get(post_id)
        if target is None:
            return match.group(0)
        target_tid, canonical_file = target
        if target_tid != int(url_tid_str):
            return match.group(0)
        escaped_target = canonical_file.replace("&", "&amp;")
        if current_file in {canonical_file, escaped_target}:
            return match.group(0)
        count += 1
        return f"{prefix}{escaped_target}{frag}{suffix}"

    return POST_LINK_RE.sub(replace, html_text), count


def cmd_merge(args: argparse.Namespace) -> int:
    archive_root = args.archive_root.resolve()
    if not archive_root.is_dir():
        raise SystemExit(f"Archive root not found: {archive_root}")

    stage_dir = args.stage_dir.resolve()
    stage_forum_dir = stage_dir / "7dneyleta.ru"
    stage_media_dir = stage_dir / "media"
    stage_forum_dir.mkdir(parents=True, exist_ok=True)
    report_path = (args.report or (stage_dir / "merge-report.json")).resolve()

    topic_filter = set(args.topic_id) if args.topic_id else None
    snapshots_dirs = [Path(p) for p in (args.snapshots_dir or [])]
    wayback_by_topic = load_snapshots(snapshots_dirs, topic_filter=topic_filter, max_date=args.max_date)

    media_client = None
    if args.fetch_media:
        media_cache = args.media_cache_dir.resolve() if args.media_cache_dir else (stage_dir / "_media_cache")
        media_client = WaybackHttpClient(
            timeout=args.timeout,
            retries=args.retries,
            retry_delay=args.retry_delay,
            delay=args.media_delay,
            cache_dir=media_cache,
        )

    localizer = MediaLocalizer(
        archive_root=archive_root,
        stage_media_root=stage_media_dir,
        fetch_media=args.fetch_media,
        missing_media_mode=args.missing_media_mode,
        media_client=media_client,
    )

    # 1. Index local topic pages.
    local_topic_files: dict[int, dict[int, Path]] = {}
    has_p1_alias: set[int] = set()
    for path in sorted(archive_root.iterdir(), key=lambda p: p.name):
        if not path.is_file():
            continue
        match = TOPIC_FILE_RE.match(path.name)
        if not match:
            continue
        tid = int(match.group(1))
        if topic_filter is not None and tid not in topic_filter:
            continue
        page_str = match.group(2)
        if page_str is None:
            local_topic_files.setdefault(tid, {})[1] = path
        else:
            pnum = int(page_str)
            if pnum == 1:
                has_p1_alias.add(tid)
                local_topic_files.setdefault(tid, {}).setdefault(1, path)
            else:
                local_topic_files.setdefault(tid, {})[pnum] = path

    all_topic_ids = sorted(set(local_topic_files) | set(wayback_by_topic))
    post_location: dict[int, tuple[int, str]] = {}
    affected_topics: set[int] = set()
    topic_pages_map: dict[int, list[int]] = {}
    topic_meta_map: dict[int, tuple[int, str, str, int]] = {}
    topic_titles: dict[int, str] = {}
    obsolete_pages: list[str] = []
    topic_reports: list[dict[str, object]] = []
    summary: Counter[str] = Counter()

    for tid in all_topic_ids:
        summary["topics_scanned"] += 1
        page_files = local_topic_files.get(tid, {})
        local_posts_by_id: dict[int, ExtractedPost] = {}
        local_non_pinned_seen: dict[int, str] = {}
        duplicate_local_posts = 0
        inconsistent_local = False
        pinned_post_id: int | None = None
        shell_html = ""
        title_str = ""

        has_underfull_nonlast = False
        sorted_local_pages = sorted(page_files)
        for idx, pnum in enumerate(sorted_local_pages):
            fpath = page_files[pnum]
            text = fpath.read_text(encoding="utf-8", errors="replace")
            if pnum == 1 or not shell_html:
                shell_html = text
                tmatch = re.search(r"<title>(.*?)</title>", text, re.S | re.IGNORECASE)
                if tmatch:
                    title_str = html.unescape(tmatch.group(1)).strip()

            posts = extract_posts(text, source_page=fpath.name, is_local=True)
            regular_on_page = 0
            for pos_idx, post in enumerate(posts):
                if pnum >= 2 and pos_idx == 0 and post.is_pinned_class:
                    pinned_post_id = post.post_id
                    if post.post_id not in local_posts_by_id:
                        local_posts_by_id[post.post_id] = post
                    continue
                regular_on_page += 1
                if post.post_id in local_non_pinned_seen:
                    duplicate_local_posts += 1
                    inconsistent_local = True
                else:
                    local_non_pinned_seen[post.post_id] = fpath.name
                if post.post_id not in local_posts_by_id:
                    local_posts_by_id[post.post_id] = post
            if idx < len(sorted_local_pages) - 1 and regular_on_page < args.posts_per_page:
                has_underfull_nonlast = True

        has_page_gaps = bool(sorted_local_pages) and sorted_local_pages != list(range(1, len(sorted_local_pages) + 1))
        if not has_page_gaps and has_underfull_nonlast:
            inconsistent_local = True

        wb_candidates = wayback_by_topic.get(tid, {})
        max_local_pid = max(local_posts_by_id) if local_posts_by_id else 0

        # Detect pinned post from Wayback snapshots if not yet identified locally.
        if pinned_post_id is None:
            for cands in wb_candidates.values():
                for cand in cands:
                    if cand.is_pinned_class:
                        pinned_post_id = cand.post_id
                        break
                if pinned_post_id is not None:
                    break

        merged_posts: dict[int, ExtractedPost] = dict(local_posts_by_id)
        added_middle_ids: list[int] = []
        added_tail_ids: list[int] = []
        recovered_deleted_ids: list[int] = []

        for pid, cands in sorted(wb_candidates.items()):
            best_wb = select_best_wayback_post(cands)
            if pid not in merged_posts:
                merged_posts[pid] = best_wb
                if max_local_pid and pid < max_local_pid:
                    added_middle_ids.append(pid)
                else:
                    added_tail_ids.append(pid)
            elif args.prefer_longer_on_deleted:
                local_post = merged_posts[pid]
                if (
                    is_deleted_content(local_post.content_text)
                    and not is_deleted_content(best_wb.content_text)
                    and best_wb.content_len >= max(40, local_post.content_len * 3)
                ):
                    merged_posts[pid] = best_wb
                    recovered_deleted_ids.append(pid)

        # Ensure Wayback-only topic has a normalized shell.
        if not shell_html and wb_candidates:
            first_snap_path: Path | None = None
            first_post = next(iter(merged_posts.values()))
            for sdir in snapshots_dirs:
                sdir_res = sdir.resolve()
                matches = list(sdir_res.rglob(first_post.source_page))
                if matches:
                    first_snap_path = matches[0]
                    break
            if first_snap_path is not None:
                raw_snap = decode_html_bytes(first_snap_path.read_bytes())
                shell_html = build_normalized_shell(raw_snap, domain=args.domain)
                tmatch = re.search(r"<title>(.*?)</title>", shell_html, re.S | re.IGNORECASE)
                if tmatch:
                    title_str = html.unescape(tmatch.group(1)).strip()

        needs_repagination = bool(
            added_middle_ids
            or added_tail_ids
            or recovered_deleted_ids
            or (args.repaginate_inconsistent and inconsistent_local)
        )

        if not needs_repagination:
            for pid, fname in local_non_pinned_seen.items():
                post_location[pid] = (tid, fname)
            if pinned_post_id is not None and 1 in page_files:
                post_location[pinned_post_id] = (tid, page_files[1].name)
            continue

        if not shell_html:
            continue

        ordered_posts = [merged_posts[pid] for pid in sorted(merged_posts)]
        if pinned_post_id is not None and ordered_posts and ordered_posts[0].post_id != pinned_post_id:
            pinned_post_id = None

        # Sanitize & localize media on Wayback posts.
        sanitized_posts: list[ExtractedPost] = []
        for post in ordered_posts:
            if not post.is_local:
                cleaned_frag = localizer.localize_post_html(
                    post.raw_html,
                    domain=args.domain,
                    hint_ts=post.wayback_ts,
                )
                post = ExtractedPost(
                    post_id=post.post_id,
                    id_attr=post.id_attr,
                    classes=post.classes,
                    data_posted=post.data_posted,
                    post_num=post.post_num,
                    date_text=post.date_text,
                    author=post.author,
                    content_text=post.content_text,
                    content_len=post.content_len,
                    raw_html=cleaned_frag,
                    source_page=post.source_page,
                    wayback_ts=post.wayback_ts,
                    is_local=False,
                )
            sanitized_posts.append(post)

        total_posts = len(sanitized_posts)
        ppp = args.posts_per_page
        page_count = max(1, (total_posts + ppp - 1) // ppp)
        pages = list(range(1, page_count + 1))

        prefix, suffix = split_topic_shell(shell_html)
        if page_count > 1:
            prefix = re.sub(r'<div class="main(?:\s+multipage)?" id="pun-main">', '<div class="main multipage" id="pun-main">', prefix, count=1)
        else:
            prefix = re.sub(r'<div class="main(?:\s+multipage)?" id="pun-main">', '<div class="main" id="pun-main">', prefix, count=1)

        written_for_topic: list[str] = []
        for pnum in pages:
            start_idx = (pnum - 1) * ppp
            end_idx = min(pnum * ppp, total_posts)
            chunk = sanitized_posts[start_idx:end_idx]

            rendered_frags: list[str] = []
            if pnum == 1:
                for idx, post in enumerate(chunk):
                    if idx == 0:
                        cls = ["post", "topicpost"]
                    elif idx % 2 == 1:
                        cls = ["post", "altstyle"]
                    else:
                        cls = ["post"]
                    if idx == len(chunk) - 1:
                        cls.append("endpost")
                    rendered_frags.append(
                        update_post_fragment(
                            post,
                            classes=cls,
                            display_num=idx + 1,
                            mark_recovered=args.mark_recovered,
                        )
                    )
                    post_location[post.post_id] = (tid, canonical_topic_filename(tid, 1))
            else:
                if pinned_post_id is not None:
                    pinned_obj = sanitized_posts[0]
                    rendered_frags.append(
                        update_post_fragment(
                            pinned_obj,
                            classes=["post", "topicpost", "firstpost"],
                            display_num=1,
                            mark_recovered=args.mark_recovered,
                        )
                    )
                for idx, post in enumerate(chunk):
                    if idx == 0:
                        cls = ["post"] if pinned_post_id is not None else ["post", "toppost"]
                    elif (idx % 2 == 1 and pinned_post_id is not None) or (idx % 2 == 1 and pinned_post_id is None):
                        cls = ["post", "altstyle"]
                    else:
                        cls = ["post"]
                    if idx == len(chunk) - 1:
                        cls.append("endpost")
                    rendered_frags.append(
                        update_post_fragment(
                            post,
                            classes=cls,
                            display_num=start_idx + idx + 1,
                            mark_recovered=args.mark_recovered,
                        )
                    )
                    post_location[post.post_id] = (tid, canonical_topic_filename(tid, pnum))

            pagelink_html = render_pagelink(tid, pages, pnum)
            page_prefix = re.sub(r'<div class="pagelink">.*?</div>', pagelink_html, prefix, count=1, flags=re.S)
            page_suffix = re.sub(r'<div class="pagelink">.*?</div>', pagelink_html, suffix, count=1, flags=re.S)
            h2_html = f'<h2><span class="item1">Сообщений</span> <span class="item2">{start_idx + 1} страница {end_idx} из {total_posts}</span></h2>'
            topic_block = f'<div class="topic">\n{h2_html}\n' + "\n".join(rendered_frags) + "\n</div>"
            full_html = page_prefix + topic_block + page_suffix

            out_name = canonical_topic_filename(tid, pnum)
            (stage_forum_dir / out_name).write_text(full_html, encoding="utf-8")
            written_for_topic.append(out_name)
            summary["topic_pages_written"] += 1

            if pnum == 1 and tid in has_p1_alias:
                alias_name = f"viewtopic.php@id={tid}&p=1.html"
                (stage_forum_dir / alias_name).write_text(full_html, encoding="utf-8")
                written_for_topic.append(alias_name)
                summary["topic_pages_written"] += 1

        old_max_page = max(page_files) if page_files else 0
        if old_max_page > page_count:
            for stale_p in range(page_count + 1, old_max_page + 1):
                if stale_p in page_files:
                    obsolete_pages.append(page_files[stale_p].name)

        last_post = sanitized_posts[-1]
        affected_topics.add(tid)
        topic_pages_map[tid] = pages
        topic_meta_map[tid] = (last_post.post_id, last_post.date_text, last_post.author, total_posts)
        if title_str:
            topic_titles[tid] = title_str

        summary["topics_changed"] += 1
        summary["posts_added_middle"] += len(added_middle_ids)
        summary["posts_added_tail"] += len(added_tail_ids)
        summary["posts_recovered_deleted_edits"] += len(recovered_deleted_ids)
        summary["local_duplicate_posts_collapsed"] += duplicate_local_posts

        topic_reports.append(
            {
                "topic_id": tid,
                "title": title_str,
                "pages_before": len(page_files),
                "pages_after": page_count,
                "posts_before": len(local_posts_by_id),
                "posts_after": total_posts,
                "added_middle_post_ids": added_middle_ids,
                "added_tail_post_ids": added_tail_ids,
                "recovered_deleted_post_ids": recovered_deleted_ids,
                "duplicate_local_posts_collapsed": duplicate_local_posts,
                "written_files": written_for_topic,
            }
        )

    # 2. Update viewforums, index.html, and rewrite shifted #p<id> links across HTML files.
    for path in sorted(archive_root.iterdir(), key=lambda p: p.name):
        if not path.is_file() or not path.name.endswith(".html") or path.name.endswith(".view.html"):
            continue
        staged_file = stage_forum_dir / path.name
        src_path = staged_file if staged_file.is_file() else path
        original = src_path.read_text(encoding="utf-8", errors="replace")
        updated = original
        changed = False

        if FORUM_FILE_RE.match(path.name) and affected_topics:
            updated, vf_changed = update_viewforum_rows(
                updated,
                topic_pages=topic_pages_map,
                topic_meta=topic_meta_map,
            )
            if vf_changed:
                changed = True
                summary["viewforums_updated"] += 1

        if path.name == "index.html" and affected_topics:
            updated, idx_changed = update_index_tcr(
                updated,
                affected_topics=affected_topics,
                topic_pages=topic_pages_map,
                topic_meta=topic_meta_map,
                topic_titles=topic_titles,
            )
            if idx_changed:
                changed = True
                summary["index_updated"] += 1

        updated, link_count = rewrite_post_anchors(updated, post_location=post_location)
        if link_count:
            changed = True
            summary["post_links_rewritten"] += link_count

        if changed and updated != original:
            staged_file.write_text(updated, encoding="utf-8")
            if not TOPIC_FILE_RE.match(path.name):
                summary["support_pages_written"] += 1

    # Also rewrite post links inside newly staged Wayback-only topic pages.
    for staged_file in sorted(stage_forum_dir.iterdir(), key=lambda p: p.name):
        if (archive_root / staged_file.name).is_file():
            continue
        original = staged_file.read_text(encoding="utf-8", errors="replace")
        updated, link_count = rewrite_post_anchors(original, post_location=post_location)
        if link_count and updated != original:
            staged_file.write_text(updated, encoding="utf-8")
            summary["post_links_rewritten"] += link_count

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "archive_root": str(archive_root),
        "stage_dir": str(stage_dir),
        "snapshots_dirs": [str(Path(p).resolve()) for p in snapshots_dirs],
        "summary": {
            **dict(summary),
            **dict(localizer.stats),
            "obsolete_pages": len(obsolete_pages),
        },
        "obsolete_pages": sorted(obsolete_pages),
        "topics": topic_reports,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log(
        f"Merge staged in {stage_dir}: "
        f"{summary['topics_changed']} topics changed, "
        f"{summary['posts_added_middle']} middle + {summary['posts_added_tail']} tail posts added, "
        f"{summary['topic_pages_written']} topic pages written"
    )
    return 0


def scan_forbidden_in_files(paths: Iterable[Path]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for path in paths:
        if not path.is_file() or not path.name.endswith(".html"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for pat in FORBIDDEN_PATTERNS:
            if pat in text:
                counts[pat] = counts.get(pat, 0) + text.count(pat)
    return counts


def cmd_apply(args: argparse.Namespace) -> int:
    stage_dir = args.stage_dir.resolve()
    archive_root = args.archive_root.resolve()
    stage_forum_dir = stage_dir / "7dneyleta.ru"
    if not stage_forum_dir.is_dir():
        raise SystemExit(f"Staged forum dir not found: {stage_forum_dir}")
    if not archive_root.is_dir():
        raise SystemExit(f"Archive root not found: {archive_root}")

    report_path = (args.report or (stage_dir / "merge-report.json")).resolve()
    staged_html = sorted(p for p in stage_forum_dir.iterdir() if p.is_file() and p.name.endswith(".html"))
    forbidden = scan_forbidden_in_files(staged_html)
    if forbidden:
        raise SystemExit(f"Aborted apply: forbidden patterns detected in staged HTML: {forbidden}")

    stage_media_wb = stage_dir / "media" / "wayback-media"
    media_files = sorted(p for p in stage_media_wb.rglob("*") if p.is_file()) if stage_media_wb.is_dir() else []

    obsolete_targets: list[Path] = []
    if args.prune_obsolete and report_path.is_file():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        for name in report.get("obsolete_pages", []):
            if not TOPIC_FILE_RE.match(name):
                raise SystemExit(f"Unsafe obsolete page filename: {name}")
            candidate = (archive_root / name).resolve()
            if archive_root not in candidate.parents:
                raise SystemExit(f"Unsafe obsolete delete target outside archive root: {candidate}")
            if candidate.is_file():
                obsolete_targets.append(candidate)

    if args.dry_run:
        log(
            f"[dry-run] Would copy {len(staged_html)} HTML files -> {archive_root}, "
            f"{len(media_files)} media files -> {archive_root.parent / 'wayback-media'}, "
            f"and prune {len(obsolete_targets)} obsolete topic pages"
        )
        return 0

    for src in staged_html:
        shutil.copy2(src, archive_root / src.name)

    if stage_media_wb.is_dir():
        dest_media_root = archive_root.parent / "wayback-media"
        for src in media_files:
            rel = src.relative_to(stage_media_wb)
            dest = dest_media_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)

    for target in obsolete_targets:
        target.unlink()

    log(
        f"Applied {len(staged_html)} HTML files and {len(media_files)} media files to {archive_root} "
        f"(pruned {len(obsolete_targets)} obsolete pages)."
    )
    log(
        "Next step: regenerate search bundles with:\n"
        "  python tools/build_github_pages_archive.py --out docs "
        "--forum-dir bl7dl.2x2forum.ru --report docs/archive-report.json --only search"
    )
    return 0


class _MediaTagScanner(HTMLParser):
    """Locate `<img src="http...">` and image `<a href="http...">` opening tags with exact offsets."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=False)
        self.text = text
        self.line_starts = build_line_starts(text)
        self.stack: list[tuple[str, bool]] = []
        self.tags: list[tuple[int, int, str, list[tuple[str, str | None]], bool]] = []

    def _in_avatar_container(self) -> bool:
        return any(flag for _, flag in self.stack)

    def _record_tag(self, tag: str, attrs: list[tuple[str, str | None]], *, self_closing: bool) -> None:
        lower = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        is_avatar_ctx = (
            (lower == "li" and "pa-avatar" in attr_map.get("class", "").split())
            or (lower == "td" and attr_map.get("id") == "profile-left")
        )
        if not self_closing and lower not in VOID_ELEMENTS:
            self.stack.append((lower, is_avatar_ctx))

        if lower not in {"img", "a"}:
            return
        url_attr = "src" if lower == "img" else "href"
        url_val = attr_map.get(url_attr, "")
        if not url_val.startswith(("http://", "https://")):
            return
        start = pos_to_offset(self.line_starts, self.getpos())
        raw_tag = self.get_starttag_text() or ""
        if raw_tag and self.text[start : start + len(raw_tag)] == raw_tag:
            end = start + len(raw_tag)
        else:
            gt = self.text.find(">", start)
            end = (gt + 1) if gt != -1 else start
        is_avatar = (
            lower == "img"
            and (
                self._in_avatar_container()
                or "forumavatars.ru" in url_val.lower()
                or "/img/avatars/" in url_val.lower()
            )
        )
        self.tags.append((start, end, lower, attrs, is_avatar))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._record_tag(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._record_tag(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in VOID_ELEMENTS:
            return
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx][0] == lower:
                del self.stack[idx:]
                break


def _replace_tag_attr(tag_name: str, attrs: list[tuple[str, str | None]], attr_key: str, new_val: str, *, self_closing: bool) -> str:
    updated: list[tuple[str, str | None]] = []
    for k, v in attrs:
        if k.lower() == attr_key:
            updated.append((k, new_val))
        else:
            updated.append((k, v))
    slash = "/" if self_closing else ""
    return f"<{tag_name}{format_attrs(updated)}{slash}>"


def cmd_localize_media(args: argparse.Namespace) -> int:
    archive_root = args.archive_root.resolve()
    if not archive_root.is_dir():
        raise SystemExit(f"Archive root not found: {archive_root}")

    report_path = (args.report or (archive_root.parent / "wayback-media-report.json")).resolve()
    cache_dir = args.media_cache_dir.resolve() if args.media_cache_dir else None

    media_client = None if args.dry_run else WaybackHttpClient(
        timeout=args.timeout,
        retries=args.retries,
        retry_delay=args.retry_delay,
        delay=args.media_delay,
        cache_dir=cache_dir,
    )
    localizer = MediaLocalizer(
        archive_root=archive_root,
        stage_media_root=archive_root.parent,
        fetch_media=not args.dry_run,
        missing_media_mode=args.missing_media_mode,
        media_client=media_client,
    )

    target_files = sorted(
        p
        for p in archive_root.iterdir()
        if p.is_file() and (TOPIC_FILE_RE.match(p.name) or re.fullmatch(r"profile\.php@id=\d+\.html", p.name))
    )

    scanned: dict[Path, tuple[str, list[tuple[int, int, str, list[tuple[str, str | None]], bool]]]] = {}
    urls_to_fetch: list[str] = []
    seen_fetch_urls: set[str] = set()
    resolved_cache: dict[str, str] = {}

    for path in target_files:
        text = path.read_text(encoding="utf-8", errors="replace")
        scanner = _MediaTagScanner(text)
        scanner.feed(text)
        scanner.close()
        if not scanner.tags:
            continue
        scanned[path] = (text, scanner.tags)
        for _, _, tag_name, attrs, _ in scanner.tags:
            attr_key = "src" if tag_name == "img" else "href"
            url = next((v or "" for k, v in attrs if k.lower() == attr_key), "")
            if not url or url in resolved_cache or url in seen_fetch_urls:
                continue
            local_rel = localizer._local_alias_relpath(url)
            if local_rel is not None:
                resolved_cache[url] = local_rel
                localizer.stats["media_resolved_local"] += 1
                continue
            if tag_name == "img" or Path(unquote(urlsplit(url).path)).suffix.lower() in IMAGE_EXTENSIONS:
                seen_fetch_urls.add(url)
                urls_to_fetch.append(url)

    log(
        f"localize-media: scanned {len(target_files)} files; "
        f"{len(resolved_cache)} local aliases, {len(urls_to_fetch)} unique external image URLs to check in Wayback"
    )

    if not args.dry_run and urls_to_fetch:
        if args.workers <= 1:
            for url in urls_to_fetch:
                res = localizer._download_image_from_wayback(url, "")
                if res is not None:
                    resolved_cache[url] = res
        else:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                future_map = {pool.submit(localizer._download_image_from_wayback, url, ""): url for url in urls_to_fetch}
                done = 0
                for future in as_completed(future_map):
                    url = future_map[future]
                    done += 1
                    res = future.result()
                    if res is not None:
                        resolved_cache[url] = res
                    if done % 50 == 0 or done == len(urls_to_fetch):
                        log(f"[media {done}/{len(urls_to_fetch)}] downloaded={localizer.stats['media_downloaded']}")

    files_modified = 0
    stats = Counter()
    for path, (text, tags) in sorted(scanned.items()):
        edits: list[tuple[int, int, str]] = []
        for start, end, tag_name, attrs, is_avatar in tags:
            raw_tag = text[start:end]
            self_closing = raw_tag.endswith("/>")
            if tag_name == "img":
                url = next((v or "" for k, v in attrs if k.lower() == "src"), "")
                rel = resolved_cache.get(url)
                if rel is not None:
                    edits.append((start, end, _replace_tag_attr("img", attrs, "src", rel, self_closing=self_closing)))
                    stats["imgs_localized"] += 1
                elif is_avatar:
                    edits.append((start, end, ""))
                    stats["avatars_stripped"] += 1
                elif args.missing_media_mode == "placeholder":
                    safe_url = html.escape(url, quote=True)
                    placeholder = (
                        f'<span class="archive-missing-media">Изображение недоступно в архиве: '
                        f'<a href="{safe_url}" rel="nofollow noopener" target="_blank">{html.escape(url)}</a></span>'
                    )
                    edits.append((start, end, placeholder))
                    stats["imgs_placeholder"] += 1
            elif tag_name == "a":
                url = next((v or "" for k, v in attrs if k.lower() == "href"), "")
                rel = resolved_cache.get(url)
                if rel is not None:
                    target_on_disk = (archive_root / rel).resolve(strict=False)
                    if target_on_disk.is_file():
                        rel_from_parent = target_on_disk.relative_to(archive_root.parent)
                        if not args.dry_run:
                            localizer._ensure_viewer_file(target_on_disk, rel_from_parent)
                        edits.append((start, end, _replace_tag_attr("a", attrs, "href", f"{rel}.view.html", self_closing=False)))
                        stats["anchors_rewritten_viewer"] += 1

        if not edits:
            continue
        new_text = text
        for start, end, repl in sorted(edits, key=lambda item: item[0], reverse=True):
            new_text = new_text[:start] + repl + new_text[end:]
        if new_text != text:
            files_modified += 1
            if not args.dry_run:
                path.write_text(new_text, encoding="utf-8")

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "archive_root": str(archive_root),
        "dry_run": args.dry_run,
        "summary": {
            "files_scanned": len(target_files),
            "files_modified": files_modified,
            "unique_local_aliases": len(resolved_cache) - localizer.stats["media_downloaded"],
            "unique_urls_queried": len(urls_to_fetch),
            **dict(localizer.stats),
            **dict(stats),
        },
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"localize-media complete: {report['summary']}")
    return 0


def canonical_support_output_name(raw_name: str) -> str | None:
    if raw_name.startswith("viewtopic.php") or raw_name.startswith("search.php"):
        return None
    if re.fullmatch(r"profile\.php@id=\d+\.html", raw_name):
        return raw_name
    if re.fullmatch(r"viewforum\.php@id=\d+(?:&p=\d+)?\.html", raw_name):
        return raw_name
    if raw_name.startswith("userlist.php") and raw_name.endswith(".html"):
        stem = raw_name[:-5]
        if "@" not in stem:
            return raw_name
        _, q = stem.split("@", 1)
        rewritten = rewrite_internal_forum_url(f"userlist.php?{q}", domain="7dneyleta.ru")
        return rewritten if rewritten.endswith(".html") else raw_name
    return None


def refresh_viewforum_from_archive(html_text: str, *, archive_root: Path) -> str:
    """Sync topic reply counts and last-post cells in a viewforum page with actual local topics."""
    topic_pages: dict[int, list[int]] = {}
    topic_meta: dict[int, tuple[int, str, str, int]] = {}
    for p in sorted(archive_root.iterdir(), key=lambda item: item.name):
        if not p.is_file():
            continue
        m = TOPIC_FILE_RE.match(p.name)
        if not m:
            continue
        tid = int(m.group(1))
        pg = int(m.group(2)) if m.group(2) else 1
        topic_pages.setdefault(tid, set())  # type: ignore[arg-type]
        topic_pages[tid].add(pg)  # type: ignore[attr-defined]

    resolved_pages: dict[int, list[int]] = {tid: sorted(pgs) for tid, pgs in topic_pages.items()}
    for tid, pgs in resolved_pages.items():
        all_posts: dict[int, ExtractedPost] = {}
        for pg in pgs:
            fpath = archive_root / canonical_topic_filename(tid, pg)
            if not fpath.is_file():
                continue
            for post in extract_posts(fpath.read_text(encoding="utf-8", errors="replace")):
                all_posts.setdefault(post.post_id, post)
        if all_posts:
            last_post = all_posts[max(all_posts)]
            topic_meta[tid] = (last_post.post_id, last_post.date_text, last_post.author, len(all_posts))

    updated, _ = update_viewforum_rows(html_text, topic_pages=resolved_pages, topic_meta=topic_meta)
    return updated


def sanitize_support_page(
    raw_html: str,
    *,
    raw_name: str,
    archive_root: Path,
    domain: str,
    localizer: MediaLocalizer,
) -> str:
    existing_search_files = {
        p.name for p in archive_root.iterdir() if p.is_file() and p.name.startswith("search.php@action=show_user_posts")
    }

    def support_rewriter(tag: str, attr: str, url: str) -> tuple[str, str | None]:
        local_rel = localizer._local_alias_relpath(url)
        if local_rel is not None:
            return local_rel, None
        if tag == "img" and attr == "src":
            if "41051.jpg" in url or "noir.png" in url:
                return "../forumfiles.ru/files/0016/da/f1/41051.jpg", None
            if "forumavatars.ru" in url.lower() or "/img/avatars/" in url.lower():
                return url, ""
        return url, None

    title_match = re.search(r"<title>(.*?)</title>", raw_html, re.S | re.IGNORECASE)
    title_text = html.unescape(title_match.group(1)).strip() if title_match else ""
    cleaned = strip_wayback_and_live_markup(raw_html, domain=domain, url_rewriter=support_rewriter)
    fresh_head = HEAD_TEMPLATE.format(title=html.escape(title_text))
    cleaned = re.sub(r"<head\b[^>]*>.*?</head>", fresh_head, cleaned, count=1, flags=re.S | re.IGNORECASE)
    cleaned = re.sub(r"<body\b[^>]*>", '<body class="archive-readonly">', cleaned, count=1, flags=re.IGNORECASE)
    cleaned = re.sub(r'(<div\b[^>]*\bid="pun"[^>]*>)', '<div class="ru isguest gid3" id="pun">', cleaned, count=1, flags=re.IGNORECASE)
    cleaned = re.sub(
        r'(<div\b[^>]*\bid="pun-navlinks"[^>]*>.*?)<ul\b[^>]*class="[^"]*container[^"]*"[^>]*>.*?</ul>',
        r"\1" + NAV_TEMPLATE,
        cleaned,
        count=1,
        flags=re.S | re.IGNORECASE,
    )
    # Remove empty/ad wrapper sections left after #qpsContainer or #userlist form removal.
    cleaned = re.sub(
        r'<div class="section" style="border:0 !important;[^"]*">.*?</div>',
        "",
        cleaned,
        flags=re.S | re.IGNORECASE,
    )
    cleaned = re.sub(
        r'<div id="html-header">\s*<img\b[^>]*>\s*(?:</img>)?\s*</div>',
        '<div id="html-header">\n<img src="../forumfiles.ru/files/0016/da/f1/41051.jpg"/>\n</div>',
        cleaned,
        count=1,
        flags=re.S | re.IGNORECASE,
    )
    # Unwrap search.php@action=show_user_posts links if target page does not exist in archive_root.
    def unwrap_missing_search(match: re.Match[str]) -> str:
        href_target = match.group(1)
        if href_target in existing_search_files:
            return match.group(0)
        return match.group(2)

    cleaned = re.sub(
        r'<a\b[^>]*href="(search\.php@action=show_user_posts[^"]*)"[^>]*>(.*?)</a>',
        unwrap_missing_search,
        cleaned,
        flags=re.S | re.IGNORECASE,
    )

    if raw_name.startswith("viewforum.php"):
        cleaned = refresh_viewforum_from_archive(cleaned, archive_root=archive_root)

    wb_ts = extract_wayback_timestamp(raw_html)
    if wb_ts is not None:
        cleaned = normalize_relative_dates(
            cleaned,
            wayback_ts_to_forum_date(wb_ts),
            allow_userlist_td=raw_name.startswith("userlist.php"),
        )

    if not cleaned.lstrip().lower().startswith("<!doctype"):
        cleaned = "<!DOCTYPE html>\n" + cleaned
    return cleaned


def cmd_import_support(args: argparse.Namespace) -> int:
    raw_dir = args.raw_dir.resolve()
    archive_root = args.archive_root.resolve()
    if not raw_dir.is_dir():
        raise SystemExit(f"Raw directory not found: {raw_dir}")
    if not archive_root.is_dir():
        raise SystemExit(f"Archive root not found: {archive_root}")

    localizer = MediaLocalizer(
        archive_root=archive_root,
        stage_media_root=archive_root.parent,
        fetch_media=False,
        missing_media_mode="keep-external",
        media_client=None,
    )

    imported: list[dict[str, str]] = []
    skipped: list[str] = []

    for path in sorted(raw_dir.iterdir(), key=lambda p: p.name):
        if not path.is_file() or not path.name.endswith(".html"):
            continue
        out_name = canonical_support_output_name(path.name)
        if out_name is None:
            skipped.append(path.name)
            continue
        raw_html = decode_html_bytes(path.read_bytes())
        sanitized = sanitize_support_page(
            raw_html,
            raw_name=out_name,
            archive_root=archive_root,
            domain=args.domain,
            localizer=localizer,
        )
        for pat in FORBIDDEN_PATTERNS:
            if pat in sanitized:
                raise SystemExit(f"Forbidden pattern {pat!r} found in sanitized {out_name}")
        if "web.archive.org/web/" in sanitized:
            raise SystemExit(f"Leftover Wayback URL found in sanitized {out_name}")

        dest = archive_root / out_name
        if not args.dry_run:
            dest.write_text(sanitized, encoding="utf-8")
        imported.append({"source": path.name, "output": out_name})

    log(f"import-support: {'would import' if args.dry_run else 'imported'} {len(imported)} pages (skipped {len(skipped)})")
    if args.report:
        report_path = args.report.resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps({"imported": imported, "skipped": skipped}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Post-level Wayback recovery, media localization, and re-pagination for 7dneyleta.ru."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="Fetch all unique historical topic snapshots from Wayback CDX.")
    p_fetch.add_argument("--domain", default="7dneyleta.ru")
    p_fetch.add_argument("--snapshots-dir", type=Path, required=True)
    p_fetch.add_argument("--cache-dir", type=Path)
    p_fetch.add_argument("--report", type=Path)
    p_fetch.add_argument("--topic-id", action="append", type=int)
    p_fetch.add_argument("--sample-by", choices=("all", "year"), default="all")
    p_fetch.add_argument("--workers", type=int, default=1)
    p_fetch.add_argument("--max-captures-per-url", type=int, default=50)
    p_fetch.add_argument("--include-pid-urls", action="store_true")
    p_fetch.add_argument("--delay", type=float, default=1.0)
    p_fetch.add_argument("--timeout", type=float, default=30.0)
    p_fetch.add_argument("--retries", type=int, default=4)
    p_fetch.add_argument("--retry-delay", type=float, default=2.5)
    p_fetch.add_argument("--limit-urls", type=int)
    p_fetch.add_argument("--refresh", action="store_true")
    p_fetch.set_defaults(func=cmd_fetch)

    p_merge = sub.add_parser("merge", help="Merge posts by ID, localize media, re-paginate, and stage output.")
    p_merge.add_argument("--domain", default="7dneyleta.ru")
    p_merge.add_argument("--archive-root", type=Path, default=Path("docs/7dneyleta-ru/7dneyleta.ru"))
    p_merge.add_argument("--snapshots-dir", action="append", type=Path, required=True)
    p_merge.add_argument("--stage-dir", type=Path, required=True)
    p_merge.add_argument("--report", type=Path)
    p_merge.add_argument("--topic-id", action="append", type=int)
    p_merge.add_argument("--posts-per-page", type=int, default=30)
    p_merge.add_argument("--max-date", help="Optional YYYY-MM-DD cutoff for Wayback posts.")
    p_merge.add_argument("--prefer-longer-on-deleted", action="store_true", default=True)
    p_merge.add_argument("--no-prefer-longer-on-deleted", dest="prefer_longer_on_deleted", action="store_false")
    p_merge.add_argument("--repaginate-inconsistent", action="store_true", default=True)
    p_merge.add_argument("--no-repaginate-inconsistent", dest="repaginate_inconsistent", action="store_false")
    p_merge.add_argument("--mark-recovered", action="store_true", default=True)
    p_merge.add_argument("--no-mark-recovered", dest="mark_recovered", action="store_false")
    p_merge.add_argument("--fetch-media", action="store_true")
    p_merge.add_argument("--media-cache-dir", type=Path)
    p_merge.add_argument("--media-delay", type=float, default=0.5)
    p_merge.add_argument("--timeout", type=float, default=30.0)
    p_merge.add_argument("--retries", type=int, default=3)
    p_merge.add_argument("--retry-delay", type=float, default=2.0)
    p_merge.add_argument("--missing-media-mode", choices=("placeholder", "keep-external"), default="placeholder")
    p_merge.set_defaults(func=cmd_merge)

    p_apply = sub.add_parser("apply", help="Explicitly apply staged HTML and media into the published archive.")
    p_apply.add_argument("--stage-dir", type=Path, required=True)
    p_apply.add_argument("--archive-root", type=Path, default=Path("docs/7dneyleta-ru/7dneyleta.ru"))
    p_apply.add_argument("--report", type=Path)
    p_apply.add_argument("--prune-obsolete", action="store_true")
    p_apply.add_argument("--dry-run", action="store_true")
    p_apply.set_defaults(func=cmd_apply)

    p_loc = sub.add_parser("localize-media", help="Localize or fetch remaining external images in archive HTML files.")
    p_loc.add_argument("--archive-root", type=Path, default=Path("docs/7dneyleta-ru/7dneyleta.ru"))
    p_loc.add_argument("--media-cache-dir", type=Path, default=Path("tmp/wayback-media-cache"))
    p_loc.add_argument("--report", type=Path, default=Path("tmp/wayback-media-report.json"))
    p_loc.add_argument("--workers", type=int, default=4)
    p_loc.add_argument("--media-delay", type=float, default=0.3)
    p_loc.add_argument("--timeout", type=float, default=30.0)
    p_loc.add_argument("--retries", type=int, default=3)
    p_loc.add_argument("--retry-delay", type=float, default=2.0)
    p_loc.add_argument("--missing-media-mode", choices=("placeholder", "keep-external"), default="placeholder")
    p_loc.add_argument("--dry-run", action="store_true")
    p_loc.set_defaults(func=cmd_localize_media)

    p_sup = sub.add_parser("import-support", help="Normalize and import recovered profile/userlist/viewforum pages.")
    p_sup.add_argument("--raw-dir", type=Path, required=True)
    p_sup.add_argument("--archive-root", type=Path, default=Path("docs/7dneyleta-ru/7dneyleta.ru"))
    p_sup.add_argument("--domain", default="7dneyleta.ru")
    p_sup.add_argument("--report", type=Path)
    p_sup.add_argument("--dry-run", action="store_true")
    p_sup.set_defaults(func=cmd_import_support)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
