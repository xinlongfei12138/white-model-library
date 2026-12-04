# 白模库素材仓库

灵犀白模库读取 `catalog.json` 中的分类和视频目录。MP4 与封面存放在本仓库的 GitHub Releases。作品以来源和作品 ID 去重，展示名、分类和标签可直接编辑。

## 本地入库

安装 Python 3.11 或以上、FFmpeg 和 GitHub CLI。登录具备本仓库写权限的 GitHub 账号，然后用已授权的本地 MP4 入库。

```shell
python ingest.py --input video.mp4 --id xhs:作品ID --title "展示名" --original-title "原标题" --creator "作者" --source-url "https://www.xiaohongshu.com/explore/作品ID" --category dance --subcategory trending --tag 单人 --repo xinlongfei12138/white-model-library
python catalog.py validate
git add catalog.json
git commit -m "更新白模视频目录"
git push
```

添加 `--prepare-only 本地目录` 并省略 `--repo` 可在本地预检封面、元数据和文件摘要。

## 定时同步

`sources.json` 中的 `profiles` 是采集参考主页。自动同步读取 `feeds` 中配置的已授权 HTTPS 供稿清单。GitHub Actions 每 3 小时执行，也可从 Actions 页面手动运行。有新视频时先上传并校验视频和封面，再提交更新后的目录。

```json
{
  "version": 1,
  "items": [
    {
      "id": "creator:dance-001",
      "title": "单人手势舞",
      "creator": "供稿作者",
      "mediaUrl": "https://example.com/videos/dance-001.mp4",
      "sha256": "此处填写原文件的 64 位 SHA-256",
      "category": "dance",
      "subcategory": "hand",
      "tags": ["单人", "半身"]
    }
  ]
}
```

在 `sources.json` 的 `feeds` 中添加包含 `name` 和 `url` 的对象即可接入该清单。供稿地址由仓库管理员控制，授权资料和账号凭据独立保管。
