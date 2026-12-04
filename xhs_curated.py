"""入库人工确认过的白模作品，作品链接从 WHITE_NOTE_URLS 逐行读取。"""

import argparse
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ROOT = Path(__file__).resolve().parent
NOTE_PATH = re.compile(r"/(?:explore|discovery/item)/([0-9a-f]{24})/?")
MAX_HTML_BYTES = 5 * 1024 * 1024
MAX_MEDIA_BYTES = 250 * 1024 * 1024


def note_id_from_url(url):
    parts = urlsplit(url)
    match = NOTE_PATH.fullmatch(parts.path)
    if parts.scheme != "https" or parts.netloc != "www.xiaohongshu.com" or not match:
        raise ValueError("需要 www.xiaohongshu.com 的完整作品链接")
    return match[1]


def is_video_url(url):
    parts = urlsplit(url)
    return parts.scheme == "https" and (
        parts.netloc == "xhscdn.com" or parts.netloc.endswith(".xhscdn.com")
    ) and parts.username is None


class CheckedRedirects(HTTPRedirectHandler):
    def __init__(self, allowed):
        self.allowed = allowed

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.allowed(newurl):
            raise ValueError("跳转后的地址不符合来源要求")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, allowed):
    if not allowed(url):
        raise ValueError("来源地址无效")
    request = Request(url, headers={"User-Agent": "lingxi-white-model-library/1"})
    return build_opener(CheckedRedirects(allowed)).open(request, timeout=30)


class NoteHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.metadata = {}
        self.author = ""
        self.in_username = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            key = attrs.get("property") or attrs.get("name")
            value = attrs.get("content")
            if key in {"og:title", "og:video", "author"} and value:
                self.metadata.setdefault(key, value)
        elif tag == "span" and not self.author:
            self.in_username = "username" in (attrs.get("class") or "").split()

    def handle_data(self, data):
        if self.in_username:
            self.author += data.strip()

    def handle_endtag(self, tag):
        if tag == "span" and self.in_username:
            self.in_username = False


def read_note(url, note_id):
    with fetch(url, lambda target: note_id_from_url(target) == note_id) as response:
        body = response.read(MAX_HTML_BYTES + 1)
    if len(body) > MAX_HTML_BYTES:
        raise ValueError("作品页面超过 5 MiB")
    page = NoteHTML()
    page.feed(body.decode("utf-8"))
    title = page.metadata.get("og:title", "").removesuffix(" - 小红书").strip()
    author = page.metadata.get("author", "").strip() or page.author.strip()
    media_url = page.metadata.get("og:video", "")
    if not title or not author or not is_video_url(media_url):
        raise ValueError("公开作品页缺少标题、作者或视频")
    return title, author, media_url


def download_video(url, target):
    size = 0
    with fetch(url, is_video_url) as response, target.open("wb") as output:
        for block in iter(lambda: response.read(256 * 1024), b""):
            size += len(block)
            if size > MAX_MEDIA_BYTES:
                raise ValueError("视频超过 250 MiB")
            output.write(block)
    if not size:
        raise ValueError("视频为空")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, metavar="OWNER/REPO")
    parser.add_argument("--catalog", type=Path, default=ROOT / "catalog.json")
    parser.add_argument("--category", default="uncategorized")
    parser.add_argument("--subcategory", default="pending")
    parser.add_argument("--tag", action="append", default=[])
    args = parser.parse_args()

    urls = os.environ.get("WHITE_NOTE_URLS", "").splitlines()
    seen = set()
    failures = 0
    with tempfile.TemporaryDirectory(prefix="white-model-curated-") as directory:
        video = Path(directory) / "source.mp4"
        for index, raw_url in enumerate(urls, start=1):
            url = raw_url.strip()
            if not url:
                continue
            try:
                note_id = note_id_from_url(url)
                if note_id in seen:
                    continue
                title, author, media_url = read_note(url, note_id)
                download_video(media_url, video)
                command = [
                    sys.executable, str(ROOT / "ingest.py"), "--input", str(video),
                    "--id", f"xhs:{note_id}", "--title", title, "--creator", author,
                    "--source-url", f"https://www.xiaohongshu.com/explore/{note_id}",
                    "--repo", args.repo, "--catalog", str(args.catalog),
                    "--category", args.category, "--subcategory", args.subcategory,
                ]
                for tag in args.tag:
                    command.extend(("--tag", tag))
                subprocess.run(command, check=True)
                seen.add(note_id)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                # 分享参数和视频地址只用于请求，日志仅记录条目位置和失败类型。
                reason = f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__
                if isinstance(error, URLError) and not isinstance(error, HTTPError):
                    reason = f"连接失败 ({type(error.reason).__name__})"
                print(f"第 {index} 条作品同步失败 ({reason})", file=sys.stderr)
                failures += 1
    print(f"白模作品入库 {len(seen)} 条，失败 {failures} 条")
    return int(failures > 0)


if __name__ == "__main__":
    sys.exit(main())
