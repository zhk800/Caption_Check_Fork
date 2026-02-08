from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from google import genai

from .config import load_config
from .dataset import iter_dataset_items
from .json_io import read_json, write_json_atomic

DEFAULT_MODEL = "gemini-2.5-flash"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Translate captions with Gemini")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to captioncheck_config.json (default: ./captioncheck_config.json)",
    )
    parser.add_argument(
        "--sport",
        type=str,
        default=None,
        help="Only translate captions under the specified sport folder.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=DEFAULT_MODEL,
        help=f"Gemini model name (default: {DEFAULT_MODEL})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Call the API but do not write translations to disk.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_config(args.config)
    translation_root = _resolve_translation_root(config.translation_root)

    try:
        client = genai.Client()
    except Exception as exc:  # noqa: BLE001
        print(f"Failed to init Gemini client: {exc}", file=sys.stderr)
        return 1

    items = iter_dataset_items(config.data_root)
    if args.sport:
        items = [item for item in items if item.sport == args.sport]
        if not items:
            print(f"No dataset items found for sport '{args.sport}'.", file=sys.stderr)
            return 1

    for item in items:
        print(f"[info] Translating {item.sport}/{item.event}")
        target_path = _translation_file_path(translation_root, config.data_root, item)
        if target_path.exists():
            print(f"  [skip] Translation already exists at {target_path}")
            continue
        try:
            long_caption = read_json(item.long_caption_path)
        except Exception as exc:  # noqa: BLE001
            print(f"  [skip] Failed to read long_caption: {exc}", file=sys.stderr)
            continue

        spans: list[dict[str, Any]] = list(long_caption.get("spans") or [])
        if not spans:
            print("  [skip] No spans detected.")
            continue

        prompt_payload = _build_prompt_payload(spans)
        prompt = _build_prompt_text(item, prompt_payload)

        try:
            response = client.models.generate_content(model=args.model, contents=prompt)
        except Exception as exc:  # noqa: BLE001
            print(f"  [skip] Gemini request failed: {exc}", file=sys.stderr)
            continue

        translation_map = _parse_translation_response(response.text, len(spans))
        if not translation_map:
            print("  [skip] Could not parse response into translations.", file=sys.stderr)
            continue

        output = _build_translation_output(spans, translation_map, args.model, item)
        if args.dry_run:
            print(json.dumps(output, ensure_ascii=False, indent=2)[:500])
            continue

        target_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            write_json_atomic(target_path, output)
        except Exception as exc:  # noqa: BLE001
            print(f"  [skip] Failed to write translations: {exc}", file=sys.stderr)
            continue
        print(f"  [ok] Saved translations -> {target_path}")

    return 0


def _resolve_translation_root(config_value: Path | None) -> Path:
    if config_value is None:
        return (Path.cwd() / "translations").resolve()
    path = Path(config_value)
    if path.is_absolute():
        return path
    return (Path.cwd() / path).resolve()


def _build_prompt_payload(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    for idx, span in enumerate(spans):
        payload.append(
            {
                "index": idx,
                "start_frame": span.get("start_frame"),
                "end_frame": span.get("end_frame"),
                "caption": span.get("caption", ""),
            }
        )
    return payload


def _build_prompt_text(item, payload: list[dict[str, Any]]) -> str:
    payload_json = json.dumps(payload, ensure_ascii=False, indent=2)
    return (
        "你是专业的体育赛事字幕翻译，请将每条英文字幕精准翻译为自然流畅的简体中文。"
        " 保持专有名词、比分等信息准确，不要省略内容。"
        "\n\n"
        f"赛事：{item.sport} / {item.event}\n"
        "字幕列表 JSON：\n"
        f"{payload_json}\n\n"
        "请仅输出 JSON，格式如下：\n"
        "{\n  \"spans\": [\n    {\"index\": 0, \"caption_cn\": \"...\"}\n  ]\n}\n"
        "不要输出额外说明。"
    )


def _parse_translation_response(text: str | None, total_spans: int) -> dict[int, str]:
    if not text:
        return {}
    json_text = _extract_json_snippet(text)
    if not json_text:
        return {}
    try:
        raw = json.loads(json_text)
    except json.JSONDecodeError:
        return {}

    entries: list[Any]
    if isinstance(raw, dict):
        entries = raw.get("spans") or raw.get("translations") or []
    elif isinstance(raw, list):
        entries = raw
    else:
        entries = []

    translations: dict[int, str] = {}
    for idx, entry in enumerate(entries):
        if isinstance(entry, dict):
            text_value = entry.get("caption_cn") or entry.get("text") or entry.get("translation")
            if not text_value:
                continue
            try:
                index_value = int(entry.get("index", idx))
            except (TypeError, ValueError):
                index_value = idx
            translations[index_value] = str(text_value)
        elif isinstance(entry, str):
            translations[idx] = entry
    # Ensure indices stay within span count
    return {idx: text for idx, text in translations.items() if 0 <= idx < total_spans}


def _extract_json_snippet(text: str) -> str | None:
    stripped = text.strip()
    if not stripped:
        return None
    if stripped.startswith("```"):
        first_newline = stripped.find("\n")
        if first_newline == -1:
            return None
        closing = stripped.rfind("```")
        if closing == -1 or closing <= first_newline:
            return None
        return stripped[first_newline + 1 : closing].strip()
    return stripped


def _build_translation_output(
    spans: list[dict[str, Any]],
    translations: dict[int, str],
    model: str,
    item,
) -> dict[str, Any]:
    output_spans: list[dict[str, Any]] = []
    for idx, span in enumerate(spans):
        output_spans.append(
            {
                "index": idx,
                "start_frame": span.get("start_frame"),
                "end_frame": span.get("end_frame"),
                "caption_en": span.get("caption"),
                "caption_cn": translations.get(idx, ""),
            }
        )
    return {
        "meta": {
            "model": model,
            "source_long_caption": str(item.long_caption_path),
        },
        "spans": output_spans,
    }


def _translation_file_path(root: Path, data_root: Path, item) -> Path:
    rel = item.dir_path
    try:
        rel = item.dir_path.relative_to(data_root)
    except ValueError:
        pass
    return root / rel / "translations.json"


if __name__ == "__main__":
    raise SystemExit(main())
