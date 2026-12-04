"""Import new or updated MP4 files from trusted, authorized HTTPS feeds."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from catalog import load_catalog


ROOT = Path(__file__).resolve().parent
MAX_FEED_BYTES = 2 * 1024 * 1024
MAX_MEDIA_BYTES = 250 * 1024 * 1024


def open_https(raw_url):
    url = urlsplit(raw_url)
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise ValueError("供稿源须使用 HTTPS")
    response = urlopen(Request(raw_url, headers={"User-Agent": "lingxi-white-model-library/1"}), timeout=30)
    if urlsplit(response.geturl()).scheme != "https":
        response.close()
        raise ValueError("供稿源跳转到了非 HTTPS 地址")
    return response


def read_feed(url):
    with open_https(url) as response:
        data = response.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise ValueError("供稿清单超过 2 MiB")
    feed = json.loads(data)
    if feed.get("version") != 1 or not isinstance(feed.get("items"), list):
        raise ValueError("供稿清单须包含 version=1 和 items 数组")
    return feed["items"]


def download_media(url, digest, target):
    checksum = hashlib.sha256()
    size = 0
    with open_https(url) as response, target.open("wb") as destination:
        for part in iter(lambda: response.read(256 * 1024), b""):
            size += len(part)
            if size > MAX_MEDIA_BYTES:
                raise ValueError("视频超过 250 MiB")
            checksum.update(part)
            destination.write(part)
    if checksum.hexdigest() != digest:
        raise ValueError("视频 SHA-256 与供稿清单不一致")


def sync(args):
    config = json.loads(args.sources.read_text(encoding="utf-8"))
    feeds = config["feeds"]
    if not feeds:
        print("当前没有配置自动供稿源")
        return
    existing = {item["id"]: item["video"]["sha256"] for item in load_catalog(args.catalog)["items"]}
    failures = 0
    with tempfile.TemporaryDirectory(prefix="white-model-sync-") as scratch:
        media = Path(scratch) / "source.mp4"
        for feed in feeds:
            try:
                rows = read_feed(feed["url"])
                for row in rows:
                    item_id, digest = row["id"], row["sha256"]
                    if not re.fullmatch(r"[a-f0-9]{64}", digest):
                        raise ValueError("供稿条目缺少有效的 SHA-256")
                    if existing.get(item_id) == digest:
                        continue
                    download_media(row["mediaUrl"], digest, media)
                    command = [
                        sys.executable, str(ROOT / "ingest.py"), "--input", str(media),
                        "--id", item_id, "--title", row["title"], "--creator", row["creator"],
                        "--source-url", row.get("sourceUrl", ""), "--category", row.get("category", "uncategorized"),
                        "--subcategory", row.get("subcategory", "pending"), "--repo", args.repo,
                        "--catalog", str(args.catalog),
                    ]
                    for tag in row.get("tags", []):
                        command.extend(("--tag", tag))
                    subprocess.run(command, check=True)
                    existing[item_id] = digest
            except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
                # 来源链接可能携带临时签名，日志里只保留来源名和错误类型。
                print(f"供稿源 {feed.get('name', '未知来源')} 同步失败 ({type(error).__name__})", file=sys.stderr)
                failures += 1
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--catalog", type=Path, default=ROOT / "catalog.json")
    parser.add_argument("--sources", type=Path, default=ROOT / "sources.json")
    sync(parser.parse_args())
