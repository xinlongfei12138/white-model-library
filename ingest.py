"""Prepare an authorized MP4 and optionally publish it to a private GitHub release."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit, urlunsplit

from catalog import ITEM_ID, load_catalog, save_catalog, upsert_item, validate_item


LIBRARY_ROOT = Path(__file__).resolve().parent
MAX_RELEASE_ASSET_BYTES = 2 * 1024**3


def run(*args, timeout=120):
    return subprocess.run(
        args, check=True, capture_output=True, encoding="utf-8", errors="replace",
        timeout=timeout,
    ).stdout


def sha256(path):
    with path.open("rb") as media:
        return hashlib.file_digest(media, "sha256").hexdigest()


def clean_source_url(raw_url, item_id):
    if not raw_url:
        return ""
    url = urlsplit(raw_url)
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise ValueError("来源须为不含凭据的 HTTPS 地址")
    if item_id.startswith("xhs:"):
        note_id = item_id.removeprefix("xhs:")
        if url.netloc != "www.xiaohongshu.com" or url.path not in {
            f"/explore/{note_id}", f"/discovery/item/{note_id}",
        }:
            raise ValueError("来源地址与小红书作品 ID 不一致")
        return f"https://www.xiaohongshu.com/explore/{note_id}"
    return urlunsplit(("https", url.netloc, url.path, "", ""))


def describe_asset(path, digest, release_tag):
    return {
        "releaseTag": release_tag,
        "assetName": path.name,
        "sha256": digest,
        "sizeBytes": path.stat().st_size,
    }


def prepare(args, work_dir):
    if args.input.suffix.lower() != ".mp4" or not args.input.is_file():
        raise ValueError("输入须为可读取的 MP4 文件")
    if not 0 < args.input.stat().st_size < MAX_RELEASE_ASSET_BYTES:
        raise ValueError("MP4 文件须小于 2 GiB 且不能为空")
    if not ITEM_ID.fullmatch(args.id):
        raise ValueError("作品 ID 须采用来源:作品标识格式")

    staged_video = work_dir / "video.mp4"
    shutil.copyfile(args.input, staged_video)
    info = json.loads(run(
        args.ffprobe, "-v", "error", "-select_streams", "V:0",
        "-show_entries", "stream=width,height:format=format_name,duration",
        "-of", "json", str(staged_video),
    ))
    if "mp4" not in info.get("format", {}).get("format_name", "").split(",") or not info.get("streams"):
        raise ValueError("输入文件缺少 MP4 视频轨")
    stream = info["streams"][0]
    duration = round(float(info["format"]["duration"]), 6)
    digest = sha256(staged_video)
    video = staged_video.rename(work_dir / f"video-{digest}.mp4")

    cover_path = work_dir / "cover.jpg"
    run(
        args.ffmpeg, "-nostdin", "-v", "error", "-ss", str(min(duration / 3, 1.0)),
        "-i", str(video), "-map", "0:V:0", "-frames:v", "1",
        "-vf", "scale=480:480:force_original_aspect_ratio=decrease",
        "-q:v", "3", "-update", "1", str(cover_path),
    )
    cover_digest = sha256(cover_path)
    thumbnail = cover_path.rename(work_dir / f"cover-{cover_digest}.jpg")

    item = {
        "id": args.id,
        "title": args.title,
        "originalTitle": args.original_title or args.title,
        "creator": args.creator,
        "sourceUrl": clean_source_url(args.source_url, args.id),
        "category": args.category,
        "subcategory": args.subcategory,
        "tags": args.tag,
        "durationSeconds": duration,
        "width": stream["width"],
        "height": stream["height"],
        "thumbnail": describe_asset(thumbnail, cover_digest, args.release_tag),
        "video": describe_asset(video, digest, args.release_tag),
    }
    return item


def verify_private_repo(gh, repo):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("GitHub 仓库须采用 owner/repo 格式")
    workflow_repo = os.environ.get("GITHUB_REPOSITORY")
    if workflow_repo and workflow_repo.casefold() != repo.casefold():
        raise ValueError("目标仓库须与当前 GitHub 工作流所在仓库一致")
    data = json.loads(run(gh, "repo", "view", repo, "--json", "nameWithOwner,isPrivate"))
    if data["nameWithOwner"].casefold() != repo.casefold() or data["isPrivate"] is not True:
        raise ValueError("发布目标须为指定的私有仓库")


def release_data(gh, repo, tag):
    return json.loads(run(gh, "api", f"repos/{repo}/releases/tags/{tag}"))


def ensure_release(gh, repo, tag):
    try:
        return release_data(gh, repo, tag)
    except subprocess.CalledProcessError as error:
        if "HTTP 404" not in error.stderr:
            raise
    run(gh, "release", "create", tag, "--repo", repo, "--title", "白模库素材 " + tag, "--notes", "白模库视频和封面文件。")
    return release_data(gh, repo, tag)


def ensure_asset(gh, repo, tag, descriptor, directory, release):
    name = descriptor["assetName"]
    asset = next((item for item in release["assets"] if item["name"] == name), None)
    if asset is None:
        run(gh, "release", "upload", tag, str(directory / name), "--repo", repo, timeout=900)
        assets = release_data(gh, repo, tag)["assets"]
        asset = next((item for item in assets if item["name"] == name), None)
    if asset is None or asset["size"] != descriptor["sizeBytes"] or asset["state"] != "uploaded":
        raise ValueError(f"附件状态或大小异常：{name}")
    digest = asset.get("digest")
    if digest is None:
        check_path = directory / "verify-download"
        run(gh, "release", "download", tag, "--repo", repo, "--pattern", name, "--output", str(check_path), timeout=900)
        digest = "sha256:" + sha256(check_path)
        check_path.unlink()
    if digest != "sha256:" + descriptor["sha256"]:
        raise ValueError(f"附件校验和不一致：{name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--id", required=True, help="例如 xhs:作品编号 或 fixture:示例编号")
    parser.add_argument("--title", required=True)
    parser.add_argument("--original-title")
    parser.add_argument("--creator", required=True)
    parser.add_argument("--source-url", default="")
    parser.add_argument("--category", default="uncategorized")
    parser.add_argument("--subcategory", default="pending")
    parser.add_argument("--tag", action="append", default=[])
    parser.add_argument("--release-tag", default="media-v1")
    parser.add_argument("--catalog", type=Path, default=LIBRARY_ROOT / "catalog.json")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--gh", default="gh")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare-only", type=Path, metavar="DIR")
    mode.add_argument("--repo", metavar="OWNER/REPO")
    args = parser.parse_args()

    try:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.release_tag):
            raise ValueError("Release 标签只支持字母、数字、点、下划线和连字符")
        catalog = load_catalog(args.catalog)
        with tempfile.TemporaryDirectory(prefix="white-model-ingest-") as directory:
            work_dir = Path(directory)
            item = prepare(args, work_dir)
            validate_item(item, catalog["categories"])
            if args.prepare_only:
                args.prepare_only.mkdir(parents=True, exist_ok=True)
                for key in ("video", "thumbnail"):
                    name = item[key]["assetName"]
                    shutil.copyfile(work_dir / name, args.prepare_only / name)
                item_path = args.prepare_only / "item.json"
                item_path.write_text(json.dumps(item, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                print(item_path)
                return 0
            verify_private_repo(args.gh, args.repo)
            release = ensure_release(args.gh, args.repo, args.release_tag)
            for key in ("video", "thumbnail"):
                ensure_asset(args.gh, args.repo, args.release_tag, item[key], work_dir, release)

        # 上传完成后重新读取目录，合并这段处理期间已经写入的条目。
        catalog = load_catalog(args.catalog)
        status = upsert_item(catalog, item)
        if status != "unchanged":
            save_catalog(args.catalog, catalog)
        print(json.dumps({"status": status, "id": item["id"]}, ensure_ascii=False))
        return 0
    except subprocess.CalledProcessError as error:
        print(f"外部命令失败（退出码 {error.returncode}）：{error.stderr.strip()[-700:]}", file=sys.stderr)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f"入库失败：{error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
