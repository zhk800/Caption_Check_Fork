# CaptionCheck

用于审查/修正 `data/<sport>/<event>/long_caption.json` 的小工具。

## 安装

使用 `uv` 管理依赖。建议用 Python 3.12.x（仓库已提供 `.python-version`）。

```bash
uv venv --python python3.12
uv sync
```

## 配置

仓库内已提供默认配置 `captioncheck_config.json`，可按需修改（例如外部编辑器命令）。

### 中文字幕翻译

- 新增配置项 `translation_root`（默认 `translations`），用于指定中文翻译的根目录。
- 目录结构需与 `data` 一致：`<translation_root>/<sport>/<event>/translations.json`。
- `translations.json` 示例：

```json
{
	"spans": [
		{ "index": 0, "caption_cn": "一名美国球员强势突破篮下，优雅上篮命中。" },
		{ "index": 1, "start_frame": 34, "caption_cn": "塞尔维亚球员在弧顶发球，重新开始进攻。" }
	]
}
```

`index`（或 `span_index`）与 `long_caption.json` 里的 `spans` 一一对应；也可以通过 `start_frame`/`end_frame` 来匹配。GUI 会在单句字幕显示区域同步展示中文翻译。

## 运行流程

1. **打开 GUI & 首次预处理**

	```bash
	uv run python -m captioncheck
	```

	首次启动会遍历 `data/<sport>/<event>`：生成 `preprocess_status.json`，并把 `spans[].start_frame/end_frame` 统一为从 0 开始，同时为 `long_caption.json` 加入 `reviewed` 字段。之后即可在 GUI 中浏览、播放视频、实时查看/编辑字幕与翻译。

2. **清理异常字幕 & 填补空白区间**

	```bash
	uv run python -m captioncheck.cleanup_overlapping_spans \
	  --sport "Athletics" \
	  --event "Men's_10,000m"
	```

	- 默认要求下一段的 `start_frame` 至少是上一段 `end_frame + 1`，否则视为重叠并删除；`--overlap-threshold` 可设容差。
	- 无论是否 `--dry-run`，都会列出删除后产生的空白区间；非 dry-run 会把空白帧段并入前一条字幕，并同步更新对应的 `translations.json`（若存在）。

3. **（可选）批量生成中文翻译**

	```bash
	uv run python -m captioncheck.translete_withgemini \
	  --sport 3x3_Basketball \
	  --model gemini-2.5-flash
	```

	- `--sport`：仅处理指定项目；可多次运行，脚本会跳过已存在的 `translations.json`。
	- `--model`：Gemini 模型名，默认 `gemini-2.5-flash`；`--dry-run` 仅打印、不写盘。
	- 请先配置好 Google Gemini API 凭据。运行后会在 `translations/<sport>/<event>/translations.json` 中写入与字幕一一对应的中文翻译，GUI 将同步显示。


4. **再次打开 GUI审核**

	```bash
	uv run python -m captioncheck
	```