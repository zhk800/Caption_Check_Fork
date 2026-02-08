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

## 运行

```bash
uv run python -m captioncheck
```

首次启动会对数据集做一次增量预处理（每个 `sport/event` 目录生成 `preprocess_status.json`，并把 `spans[].start_frame/end_frame` 变为从 0 开始，同时在 `long_caption.json` 顶层加入 `reviewed` 字段）。

## 使用 Gemini 批量翻译字幕

提供脚本 `captioncheck/translete_withgemini.py`（拼写与需求保持一致），按 `long_caption.json` 的 `spans` 批量请求 Gemini 生成中文字幕，并写入 `translations/<sport>/<event>/translations.json`。

```bash
uv run python -m captioncheck.translete_withgemini \
	--sport 3x3_Basketball \
	--model gemini-2.5-flash
```

- `--sport`：仅处理指定项目（可选）。
- `--model`：Gemini 模型名，默认 `gemini-2.5-flash`。
- `--dry-run`：打印翻译结果而不落盘。

脚本需要提前配置好 Google Gemini API 访问凭据（遵循官方 SDK 的环境变量/凭证配置）。
