"""入库人工确认过的白模作品，接收作品链接或已核验的视频信息。"""

import argparse
import hashlib
import json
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
INGEST_TIMEOUT_SECONDS = 90


class NoteUnavailable(ValueError):
    pass


def note_id_from_url(url):
    parts = urlsplit(url)
    match = NOTE_PATH.fullmatch(parts.path)
    if parts.scheme != "https" or parts.netloc != "www.xiaohongshu.com" or not match:
        raise NoteUnavailable("需要 www.xiaohongshu.com 的完整作品链接")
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
        redirect = urlsplit(newurl)
        if redirect.netloc == "www.xiaohongshu.com" and redirect.path in {"/login", "/404"}:
            raise NoteUnavailable("匿名请求无法打开作品页")
        if not self.allowed(newurl):
            raise NoteUnavailable("跳转后的地址不符合来源要求")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, allowed):
    if not allowed(url):
        raise NoteUnavailable("来源地址无效")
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
        raise NoteUnavailable("作品页面超过 5 MiB")
    page = NoteHTML()
    page.feed(body.decode("utf-8"))
    title = page.metadata.get("og:title", "").removesuffix(" - 小红书").strip()
    author = page.metadata.get("author", "").strip() or page.author.strip()
    media_url = page.metadata.get("og:video", "")
    if not title or not author or not is_video_url(media_url):
        raise NoteUnavailable("公开作品页缺少标题、作者或视频")
    return title, author, media_url


def download_video(url, target):
    size = 0
    with fetch(url, is_video_url) as response, target.open("wb") as output:
        for block in iter(lambda: response.read(256 * 1024), b""):
            size += len(block)
            if size > MAX_MEDIA_BYTES:
                raise NoteUnavailable("视频超过 250 MiB")
            output.write(block)
    if not size:
        raise NoteUnavailable("视频为空")


def verified_item_fields(candidate):
    if not isinstance(candidate, dict):
        raise NoteUnavailable("核验视频条目须为 JSON 对象")
    required = ("sourceUrl", "title", "creator", "mediaUrl", "sha256")
    for field in required:
        value = candidate.get(field)
        if not isinstance(value, str) or not value.strip():
            raise NoteUnavailable(f"缺少有效的 {field} 字段")
    if not re.fullmatch(r"[0-9a-f]{64}", candidate["sha256"]):
        raise NoteUnavailable("SHA-256 须为 64 位小写十六进制")
    for field in ("category", "subcategory"):
        if field in candidate and (not isinstance(candidate[field], str) or not candidate[field].strip()):
            raise NoteUnavailable(f"{field} 须为非空字符串")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, metavar="OWNER/REPO")
    parser.add_argument("--catalog", type=Path, default=ROOT / "catalog.json")
    parser.add_argument("--category", default="uncategorized")
    parser.add_argument("--subcategory", default="pending")
    parser.add_argument("--tag", action="append", default=[])
    args = parser.parse_args()

    urls = os.environ.get("WHITE_NOTE_URLS", "").strip().splitlines()
    verified_media = os.environ.get("WHITE_VERIFIED_MEDIA", "").strip()
    if verified_media:
        if urls:
            parser.error("核验过的视频与作品链接须分别运行")
        try:
            candidates = json.loads(verified_media)
        except json.JSONDecodeError:
            parser.error("核验视频信息须为有效 JSON")
        if isinstance(candidates, dict):
            candidates = [candidates]
        if not isinstance(candidates, list):
            parser.error("核验视频信息须为 JSON 对象或数组")
    else:
        candidates = [{"sourceUrl": url} for url in urls if url.strip()]

    seen = set()
    failures = 0
    duplicates = 0
    with tempfile.TemporaryDirectory(prefix="white-model-curated-") as directory:
        video = Path(directory) / "source.mp4"
        for index, candidate in enumerate(candidates, start=1):
            try:
                if verified_media:
                    verified_item_fields(candidate)
                url = candidate["sourceUrl"].strip()
                note_id = note_id_from_url(url)
                if note_id in seen:
                    duplicates += 1
                    continue
                if verified_media:
                    title = candidate["title"]
                    author = candidate["creator"]
                    media_url = candidate["mediaUrl"]
                else:
                    title, author, media_url = read_note(url, note_id)
                print(f"第 {index}/{len(candidates)} 条作品 下载视频", flush=True)
                download_video(media_url, video)
                if verified_media:
                    with video.open("rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    if digest != candidate["sha256"]:
                        raise NoteUnavailable("视频与本地核验样片的 SHA-256 不一致")
                command = [
                    sys.executable, str(ROOT / "ingest.py"), "--input", str(video),
                    "--id", f"xhs:{note_id}", f"--title={title}", f"--creator={author}",
                    "--source-url", f"https://www.xiaohongshu.com/explore/{note_id}",
                    "--repo", args.repo, "--catalog", str(args.catalog),
                    f"--category={candidate.get('category', args.category)}",
                    f"--subcategory={candidate.get('subcategory', args.subcategory)}",
                ]
                for tag in args.tag:
                    command.append(f"--tag={tag}")
                print(f"第 {index}/{len(candidates)} 条作品 上传并验证附件", flush=True)
                completed = subprocess.run(
                    command, check=True, capture_output=True, encoding="utf-8", errors="replace",
                    timeout=INGEST_TIMEOUT_SECONDS,
                )
                seen.add(note_id)
                try:
                    status = json.loads(completed.stdout).get("status")
                except (ValueError, AttributeError):
                    status = None
                result = {"created": "新增", "updated": "更新", "unchanged": "已存在"}
                outcome = result.get(status, "已处理") if isinstance(status, str) else "已处理"
                print(f"第 {index} 条作品 {outcome}", flush=True)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                # 分享参数和视频地址只用于请求，日志仅记录条目位置和失败类型。
                if isinstance(error, HTTPError):
                    reason = f"HTTP {error.code}"
                elif isinstance(error, NoteUnavailable):
                    reason = str(error)
                elif isinstance(error, URLError):
                    reason = f"连接失败 ({type(error.reason).__name__})"
                elif isinstance(error, subprocess.CalledProcessError):
                    reason = f"入库命令退出码 {error.returncode}"
                elif isinstance(error, subprocess.TimeoutExpired):
                    reason = f"上传验证超过 {INGEST_TIMEOUT_SECONDS} 秒"
                else:
                    reason = type(error).__name__
                print(f"第 {index} 条作品同步失败 ({reason})", file=sys.stderr, flush=True)
                failures += 1
    print(f"白模作品处理成功 {len(seen)} 条，跳过重复 {duplicates} 条，失败 {failures} 条")
    return int(failures > 0)


if __name__ == "__main__":
    sys.exit(main())
