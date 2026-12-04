import json
import math
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from catalog import load_catalog, save_catalog, upsert_item, validate_catalog, validate_item


ROOT = Path(__file__).resolve().parent
NOTE_ID = "1234567890abcdef12345678"


def catalog_fixture():
    catalog = load_catalog(ROOT / "catalog.json")
    catalog["items"] = []
    return catalog


def item_fixture():
    asset = {"releaseTag": "media-v1", "sha256": "0" * 64, "sizeBytes": 100}
    return {
        "id": f"xhs:{NOTE_ID}",
        "title": "手势舞",
        "originalTitle": "第一次表演手势舞",
        "creator": "测试作者",
        "sourceUrl": f"https://www.xiaohongshu.com/explore/{NOTE_ID}",
        "category": "dance",
        "subcategory": "hand",
        "tags": ["测试"],
        "durationSeconds": 5.5,
        "width": 720,
        "height": 1280,
        "thumbnail": dict(asset, assetName="preview.jpg"),
        "video": dict(asset, assetName="dance.mp4"),
    }


class CatalogTests(unittest.TestCase):
    def test_repeat_ingest_preserves_curated_metadata_and_refreshes_media(self):
        catalog = catalog_fixture()
        curated = dict(item_fixture(), title="手工改名", category="performance", subcategory="reaction", tags=["单人"])
        self.assertEqual(upsert_item(catalog, curated), "created")

        new_item = item_fixture()
        new_item["video"]["sha256"] = "1" * 64
        new_item["originalTitle"] = "更新后的原标题"
        self.assertEqual(upsert_item(catalog, new_item), "updated")
        self.assertEqual(upsert_item(catalog, deepcopy(new_item)), "unchanged")
        self.assertEqual(len(catalog["items"]), 1)
        item = catalog["items"][0]
        self.assertEqual(item["title"], "手工改名")
        self.assertEqual((item["category"], item["subcategory"]), ("performance", "reaction"))
        self.assertEqual(item["tags"], ["单人"])
        self.assertEqual(item["originalTitle"], "更新后的原标题")
        self.assertEqual(item["video"]["sha256"], "1" * 64)

    def test_stable_order_and_file_round_trip(self):
        catalog = catalog_fixture()
        upsert_item(catalog, item_fixture())
        upsert_item(catalog, dict(item_fixture(), id="fixture:demo", sourceUrl=""))
        self.assertEqual([item["id"] for item in catalog["items"]], ["fixture:demo", f"xhs:{NOTE_ID}"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "catalog.json"
            save_catalog(path, catalog)
            self.assertEqual(load_catalog(path), catalog)
            self.assertEqual(len(list(Path(folder).iterdir())), 1)
            self.assertTrue(path.read_bytes().endswith(b"\n"))

    def test_rejects_private_parameters_and_invalid_metadata(self):
        category_tree = catalog_fixture()["categories"]
        item = item_fixture()
        examples = [
            dict(item, sourceUrl=item["sourceUrl"] + "?xsec_token=test-value"),
            dict(item, sourceUrl=item["sourceUrl"].replace(NOTE_ID, "0" * 24)),
            dict(item, sourceUrl="https://user:secret@www.xiaohongshu.com/explore/" + NOTE_ID),
            dict(item, creator=" "),
            dict(item, cookie="test-value"),
            dict(item, durationSeconds=math.inf),
            dict(item, width=True),
            dict(item, subcategory="missing"),
            dict(item, thumbnail=dict(item["thumbnail"], assetName="../../preview.jpg")),
            dict(item, video=dict(item["video"], sha256="invalid")),
            dict(item, video=dict(item["video"], sizeBytes=2 * 1024**3)),
        ]
        for example in examples:
            with self.subTest(fields=example.keys()):
                with self.assertRaises(ValueError):
                    validate_item(example, category_tree)

    def test_rejects_duplicate_item_ids(self):
        catalog = catalog_fixture()
        catalog["items"] = [item_fixture(), item_fixture()]
        with self.assertRaisesRegex(ValueError, "作品 ID 重复"):
            validate_catalog(catalog)


if __name__ == "__main__":
    unittest.main()
