"""Validate and update the versioned white-model library manifest."""

import argparse
import json
import math
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


FORMAT = "lingxi-white-model-library"
VERSION = 1
CURATED_FIELDS = ("title", "category", "subcategory", "tags")
ITEM_FIELDS = {
    "id", "title", "originalTitle", "creator", "sourceUrl", "category",
    "subcategory", "tags", "durationSeconds", "width", "height",
    "thumbnail", "video",
}
ASSET_FIELDS = {"releaseTag", "assetName", "sha256", "sizeBytes"}
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
ITEM_ID = re.compile(r"[a-z][a-z0-9-]*:[A-Za-z0-9][A-Za-z0-9._-]{0,119}")
XHS_ID = re.compile(r"xhs:[0-9a-f]{24}")
ASSET_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,199}")
RELEASE_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}")
SHA256 = re.compile(r"[0-9a-f]{64}")


def require_fields(value, fields, label):
    if not isinstance(value, dict) or value.keys() != fields:
        raise ValueError(f"{label} 字段不符合目录格式")


def require_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}不能为空")


def validate_asset(asset, label, suffixes):
    require_fields(asset, ASSET_FIELDS, label)
    tag = asset["releaseTag"]
    if not isinstance(tag, str) or not RELEASE_TAG.fullmatch(tag) or any(
        part in {"", ".", ".."} for part in tag.split("/")
    ):
        raise ValueError(f"{label}的 Release 标记无效")
    name = asset["assetName"]
    if not isinstance(name, str) or not ASSET_NAME.fullmatch(name) or Path(name).suffix.lower() not in suffixes:
        raise ValueError(f"{label}的附件文件名无效")
    checksum = asset["sha256"]
    if not isinstance(checksum, str) or not SHA256.fullmatch(checksum):
        raise ValueError(f"{label}的 SHA-256 无效")
    size = asset["sizeBytes"]
    if type(size) is not int or not 0 < size < 2 * 1024**3:
        raise ValueError(f"{label}的附件大小无效")


def validate_source_url(url, item_id):
    is_xhs = item_id.startswith("xhs:")
    if not isinstance(url, str) or any(char.isspace() for char in url):
        raise ValueError("来源地址无效")
    if not url and not is_xhs:
        return
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or "?" in url or "#" in url:
        raise ValueError("来源地址须为不带参数、片段或凭据的 HTTPS 地址")
    if is_xhs:
        note_id = item_id.split(":", 1)[1]
        if parts.netloc != "www.xiaohongshu.com" or parts.path not in {
            f"/explore/{note_id}", f"/discovery/item/{note_id}",
        }:
            raise ValueError("小红书来源地址与作品 ID 不一致")


def validate_item(item, categories):
    require_fields(item, ITEM_FIELDS, "作品")
    item_id = item["id"]
    if not isinstance(item_id, str) or not ITEM_ID.fullmatch(item_id):
        raise ValueError("作品 ID 格式应为 来源:作品编号")
    if item_id.startswith("xhs:") and not XHS_ID.fullmatch(item_id):
        raise ValueError("小红书作品 ID 须含 24 位十六进制编号")
    for field in ("title", "originalTitle", "creator"):
        require_text(item[field], field)
    validate_source_url(item["sourceUrl"], item_id)
    category = next((category for category in categories if category["id"] == item["category"]), None)
    if category is None or not any(child["id"] == item["subcategory"] for child in category["children"]):
        raise ValueError("分类或子分类不存在")
    tags = item["tags"]
    if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag.strip() for tag in tags):
        raise ValueError("标签须为非空字符串列表")
    if len(tags) != len(set(tags)):
        raise ValueError("标签重复")
    duration = item["durationSeconds"]
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        raise ValueError("视频时长须为正数")
    for field in ("width", "height"):
        if type(item[field]) is not int or item[field] <= 0:
            raise ValueError(f"{field} 须为正整数")
    validate_asset(item["thumbnail"], "封面", {".jpg", ".jpeg", ".png", ".webp"})
    validate_asset(item["video"], "视频", {".mp4"})


def validate_categories(categories, *, with_children=True):
    if not isinstance(categories, list) or not categories:
        raise ValueError("分类树须至少有一项")
    ids = set()
    for category in categories:
        fields = {"id", "label", "children"} if with_children else {"id", "label"}
        require_fields(category, fields, "分类")
        category_id = category["id"]
        if not isinstance(category_id, str) or not SLUG.fullmatch(category_id) or category_id in ids:
            raise ValueError("分类 ID 无效或重复")
        require_text(category["label"], "分类名")
        ids.add(category_id)
        if with_children:
            validate_categories(category["children"], with_children=False)


def validate_catalog(catalog):
    require_fields(catalog, {"format", "version", "categories", "items"}, "目录")
    if catalog["format"] != FORMAT or type(catalog["version"]) is not int or catalog["version"] != VERSION:
        raise ValueError("目录格式或版本不受支持")
    validate_categories(catalog["categories"])
    items = catalog["items"]
    if not isinstance(items, list):
        raise ValueError("作品目录须为列表")
    ids = set()
    for item in items:
        validate_item(item, catalog["categories"])
        item_id = item["id"]
        if item_id in ids:
            raise ValueError(f"作品 ID 重复：{item_id}")
        ids.add(item_id)


def load_catalog(path):
    catalog = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_catalog(catalog)
    return catalog


def save_catalog(path, catalog):
    validate_catalog(catalog)
    path = Path(path)
    text = json.dumps(catalog, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    output = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False,
    )
    temporary = Path(output.name)
    try:
        with output:
            output.write(text)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def upsert_item(catalog, item):
    validate_item(item, catalog["categories"])
    items = catalog["items"]
    for index, existing in enumerate(items):
        if existing["id"] != item["id"]:
            continue
        updated = dict(item, **{field: existing[field] for field in CURATED_FIELDS})
        if updated == existing:
            return "unchanged"
        items[index] = updated
        return "updated"
    items.append(item)
    items.sort(key=lambda entry: entry["id"])
    return "created"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=Path("catalog.json"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("validate")
    upsert = commands.add_parser("upsert")
    upsert.add_argument("item", type=Path)
    arguments = parser.parse_args()
    try:
        catalog = load_catalog(arguments.catalog)
        if arguments.command == "validate":
            print(f"目录校验通过，共 {len(catalog['items'])} 条")
            return
        item = json.loads(arguments.item.read_text(encoding="utf-8"))
        result = upsert_item(catalog, item)
        if result != "unchanged":
            save_catalog(arguments.catalog, catalog)
        print(json.dumps({"result": result, "id": item["id"]}))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
