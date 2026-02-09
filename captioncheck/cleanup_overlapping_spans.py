from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Iterable

from .config import load_config
from .dataset import DatasetItem, iter_dataset_items
from .json_io import read_json, write_json_atomic


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Detect spans in long_caption.json whose frame ranges overlap or touch previous spans, "
            "remove them, and keep translations in sync."
        )
    )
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
        help="Only process items under the specified sport directory.",
    )
    parser.add_argument(
        "--event",
        type=str,
        default=None,
        help="Only process the specified event folder (requires --sport).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show the spans that would be removed without writing changes.",
    )
    parser.add_argument(
        "--overlap-threshold",
        type=int,
        default=0,
        help=(
            "How many frames of overlap to tolerate before removal (default: 0, meaning "
            "the next start_frame must be at least previous end_frame + 1)."
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_config(args.config)
    translation_root = _resolve_translation_root(config.translation_root)

    items = iter_dataset_items(config.data_root)
    if args.sport:
        items = [item for item in items if item.sport == args.sport]
    if args.sport and args.event:
        items = [item for item in items if item.event == args.event]
    if not items:
        print("No dataset items matched the provided filters.", file=sys.stderr)
        return 1

    total_removed = 0
    for item in items:
        removed = _clean_item(
            item=item,
            translation_root=translation_root,
            overlap_threshold=max(0, args.overlap_threshold),
            dry_run=args.dry_run,
            data_root=config.data_root,
        )
        total_removed += removed

    if total_removed == 0:
        print("Finished. No overlapping spans detected.")
    else:
        print(f"Finished. Removed {total_removed} overlapping span(s).")
    return 0


def _clean_item(
    *,
    item: DatasetItem,
    translation_root: Path | None,
    overlap_threshold: int,
    dry_run: bool,
    data_root: Path,
) -> int:
    try:
        long_caption = read_json(item.long_caption_path)
    except Exception as exc:  # noqa: BLE001
        print(f"[skip] {item.sport}/{item.event}: failed to read long_caption ({exc})", file=sys.stderr)
        return 0

    spans: list[dict[str, Any]] = list(long_caption.get("spans") or [])
    if not spans:
        return 0

    clean_result = _remove_overlaps(spans, overlap_threshold)
    gaps = _detect_gaps(clean_result.kept_spans)

    if not clean_result.removed and not gaps:
        return 0

    if clean_result.removed:
        print(
            f"[fix] {item.sport}/{item.event}: removing {len(clean_result.removed)} overlapping span(s)"
        )
        for entry in clean_result.removed:
            print(
                f"       - idx={entry.index} frames={entry.start_frame}-{entry.end_frame} reason={entry.reason}"
            )

    if gaps:
        print(
            f"[info] {item.sport}/{item.event}: detected {len(gaps)} gap(s) between remaining spans"
        )
        for gap in gaps:
            print(
                "       gap between idx="
                f"{gap.prev_index} (end {gap.prev_end}) and idx={gap.next_index} (start {gap.next_start})"
                f" -> empty frames {gap.gap_start}-{gap.gap_end}"
            )
        if not dry_run:
            _merge_gaps_into_previous(clean_result.kept_spans, gaps)

    removed_count = len(clean_result.removed)
    if dry_run:
        return removed_count

    long_caption = dict(long_caption)
    long_caption["spans"] = clean_result.kept_spans
    try:
        write_json_atomic(item.long_caption_path, long_caption)
    except Exception as exc:  # noqa: BLE001
        print(f"[skip] {item.sport}/{item.event}: failed to write long_caption ({exc})", file=sys.stderr)
        return 0

    if translation_root is not None:
        _update_translations(
            translation_root=translation_root,
            data_root=data_root,
            item=item,
            mapping=clean_result.index_mapping,
            removed_indices={r.index for r in clean_result.removed},
            new_spans=clean_result.kept_spans,
        )

    return removed_count


def _resolve_translation_root(config_value: Path | None) -> Path | None:
    if config_value is None:
        default_path = (Path.cwd() / "translations").resolve()
        return default_path if default_path.exists() else None
    path = Path(config_value)
    if path.is_absolute():
        return path
    return (Path.cwd() / path).resolve()


def _translation_file_path(root: Path, data_root: Path, item: DatasetItem) -> Path:
    try:
        rel = item.dir_path.relative_to(data_root)
    except ValueError:
        rel = Path(item.sport) / item.event
    return (root / rel / "translations.json").resolve()


def _update_translations(
    *,
    translation_root: Path,
    data_root: Path,
    item: DatasetItem,
    mapping: dict[int, int],
    removed_indices: set[int],
    new_spans: list[dict[str, Any]],
) -> None:
    translation_path = _translation_file_path(translation_root, data_root, item)
    if not translation_path.exists():
        return

    try:
        translation_payload = read_json(translation_path)
    except Exception as exc:  # noqa: BLE001
        print(
            f"[warn] {item.sport}/{item.event}: failed to read translations ({exc})",
            file=sys.stderr,
        )
        return

    translation_entries = _extract_translation_entries(translation_payload)
    if translation_entries is None:
        print(
            f"[warn] {item.sport}/{item.event}: translation file missing 'spans' array",
            file=sys.stderr,
        )
        return

    start_to_index = _build_start_lookup(new_spans, mapping)
    updated_entries: list[dict[str, Any]] = []
    for entry in translation_entries:
        old_index = _resolve_old_index(entry, start_to_index)
        if old_index is None:
            continue
        if old_index in removed_indices:
            continue
        new_index = mapping.get(old_index)
        if new_index is None:
            continue
        span_ref = new_spans[new_index]
        new_entry = dict(entry)
        new_entry["index"] = new_index
        new_entry["start_frame"] = span_ref.get("start_frame")
        new_entry["end_frame"] = span_ref.get("end_frame")
        if span_ref.get("caption") is not None:
            new_entry["caption_en"] = span_ref.get("caption")
        updated_entries.append(new_entry)

    updated_entries.sort(key=lambda entry: int(entry.get("index", 0)))
    translation_payload = dict(translation_payload)
    translation_payload["spans"] = updated_entries
    try:
        write_json_atomic(translation_path, translation_payload)
    except Exception as exc:  # noqa: BLE001
        print(
            f"[warn] {item.sport}/{item.event}: failed to write translations ({exc})",
            file=sys.stderr,
        )


def _extract_translation_entries(payload: Any) -> list[dict[str, Any]] | None:
    if isinstance(payload, dict):
        spans = payload.get("spans")
        if isinstance(spans, list):
            return [entry for entry in spans if isinstance(entry, dict)]
    elif isinstance(payload, list):
        return [entry for entry in payload if isinstance(entry, dict)]
    return None


def _build_start_lookup(new_spans: list[dict[str, Any]], mapping: dict[int, int]) -> dict[int, int]:
    lookup: dict[int, int] = {}
    for old_index, new_index in mapping.items():
        span = new_spans[new_index]
        start_frame = span.get("start_frame")
        if isinstance(start_frame, int):
            lookup[start_frame] = old_index
    return lookup


def _resolve_old_index(entry: dict[str, Any], start_lookup: dict[int, int]) -> int | None:
    idx = entry.get("index")
    if isinstance(idx, int):
        return idx
    start_frame = entry.get("start_frame")
    if isinstance(start_frame, int):
        return start_lookup.get(start_frame)
    return None


class _Removal:
    __slots__ = ("index", "start_frame", "end_frame", "reason")

    def __init__(self, index: int, start_frame: int | None, end_frame: int | None, reason: str) -> None:
        self.index = index
        self.start_frame = start_frame if start_frame is not None else -1
        self.end_frame = end_frame if end_frame is not None else -1
        self.reason = reason


class _CleanResult:
    __slots__ = ("kept_spans", "removed", "index_mapping")

    def __init__(
        self,
        kept_spans: list[dict[str, Any]],
        removed: list[_Removal],
        index_mapping: dict[int, int],
    ) -> None:
        self.kept_spans = kept_spans
        self.removed = removed
        self.index_mapping = index_mapping


def _remove_overlaps(spans: Iterable[dict[str, Any]], threshold: int) -> _CleanResult:
    kept: list[dict[str, Any]] = []
    removed: list[_Removal] = []
    index_mapping: dict[int, int] = {}
    prev_end: int | None = None

    for idx, span in enumerate(spans):
        start = _coerce_frame(span.get("start_frame"))
        end = _coerce_frame(span.get("end_frame"))
        if start is None or end is None:
            removed.append(_Removal(idx, start, end, "missing frame bounds"))
            continue
        if prev_end is not None and start <= prev_end - threshold:
            removed.append(_Removal(idx, start, end, f"overlap with previous end {prev_end}"))
            continue
        kept.append(dict(span))
        index_mapping[idx] = len(kept) - 1
        if prev_end is None:
            prev_end = end
        else:
            prev_end = max(prev_end, end)

    return _CleanResult(kept, removed, index_mapping)


def _coerce_frame(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):  # noqa: PERF203
        return None


class _Gap:
    __slots__ = ("prev_index", "next_index", "gap_start", "gap_end", "prev_end", "next_start")

    def __init__(
        self,
        prev_index: int,
        next_index: int,
        gap_start: int,
        gap_end: int,
        prev_end: int,
        next_start: int,
    ) -> None:
        self.prev_index = prev_index
        self.next_index = next_index
        self.gap_start = gap_start
        self.gap_end = gap_end
        self.prev_end = prev_end
        self.next_start = next_start


def _detect_gaps(spans: list[dict[str, Any]]) -> list[_Gap]:
    gaps: list[_Gap] = []
    if not spans:
        return gaps

    prev_end = _coerce_frame(spans[0].get("end_frame"))
    for idx in range(1, len(spans)):
        start = _coerce_frame(spans[idx].get("start_frame"))
        current_end = _coerce_frame(spans[idx].get("end_frame"))
        if prev_end is None or start is None:
            prev_end = current_end if current_end is not None else prev_end
            continue
        if start > prev_end + 1:
            gap_start = prev_end + 1
            gap_end = start - 1
            gaps.append(
                _Gap(
                    prev_index=idx - 1,
                    next_index=idx,
                    gap_start=gap_start,
                    gap_end=gap_end,
                    prev_end=prev_end,
                    next_start=start,
                )
            )
        if current_end is not None:
            prev_end = current_end
    return gaps


def _merge_gaps_into_previous(spans: list[dict[str, Any]], gaps: list[_Gap]) -> None:
    for gap in gaps:
        if gap.prev_index < 0 or gap.prev_index >= len(spans):
            continue
        span = spans[gap.prev_index]
        prev_end = _coerce_frame(span.get("end_frame"))
        if prev_end is None:
            continue
        span["end_frame"] = max(prev_end, gap.gap_end)


if __name__ == "__main__":
    raise SystemExit(main())
