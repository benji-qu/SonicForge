"""SonicForge Command-Line Interface (CLI).

Reuses SonicForge's core metadata, transcoder, and CUE splitter modules to
batch-convert libraries, split CUE sheets, and inspect or update audio tags
from the terminal with a live progress bar.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional

from core.cue_parser import parse_cue_sheet
from core.cue_splitter_logic import split_cue_audio
from core.metadata import get_metadata, save_metadata, scan_audio_files
from core.transcoder import transcode_file

SUPPORTED_OUTPUT_FORMATS = ("mp3", "m4a", "ogg", "flac", "wav")


def _format_size(b: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if b < 1024.0:
            return f"{b:.2f} {unit}"
        b /= 1024.0
    return f"{b:.2f} TB"


def _render_bar(done: int, total: int, width: int = 24) -> str:
    pct = (done / total) if total else 0.0
    filled = int(round(width * pct))
    return f"[{'█' * filled}{'░' * (width - filled)}] {done}/{total} ({pct * 100:.1f}%)"


def _default_quality(fmt: str) -> str:
    return {
        "mp3": "320k",
        "m4a": "256k",
        "ogg": "q6",
        "flac": "lossless",
        "wav": "lossless",
    }.get(fmt, "q6")


def _cmd_convert(args: argparse.Namespace) -> int:
    src = Path(args.input).expanduser().resolve()
    if not src.exists():
        print(f"Error: Input path does not exist: {src}", file=sys.stderr)
        return 1

    target_fmt = args.to.lower().lstrip(".")
    quality = args.quality or _default_quality(target_fmt)

    if src.is_file():
        files = [src]
        root_dir = src.parent
    else:
        root_dir = src
        files = scan_audio_files(str(src), recursive=args.recursive)
        if not files and not args.recursive:
            nested = scan_audio_files(str(src), recursive=True)
            if nested:
                print("No top-level audio files found; scanning subfolders automatically.")
                files = nested

    if not files:
        print(f"No supported audio files found in {src}.")
        return 1

    out_root = Path(args.out).expanduser().resolve() if args.out else (root_dir / "Converted")
    out_root.mkdir(parents=True, exist_ok=True)

    preserve_structure = not args.no_preserve_structure
    skip_existing = not args.overwrite
    workers = max(1, args.workers)

    print(
        f"Converting {len(files)} file(s) -> {target_fmt.upper()} ({quality}) | "
        f"Output: {out_root} | Workers: {workers}"
    )

    t0 = time.time()
    lock = threading.Lock()
    stats = {"ok": 0, "skipped": 0, "err": 0, "done": 0, "src_bytes": 0, "dst_bytes": 0}
    errors: List[tuple[str, str]] = []
    stop_event = threading.Event()

    def convert_one(src_path: Path) -> None:
        if stop_event.is_set():
            return
        if src.is_dir() and not src.exists():
            if not stop_event.is_set():
                stop_event.set()
                print(f"\nABORT: Source directory {src} became unavailable.", flush=True)
            return

        target_dir = out_root
        if src.is_dir() and preserve_structure:
            rel_dir = os.path.relpath(src_path.parent, root_dir)
            if rel_dir and rel_dir != "." and not rel_dir.startswith(".."):
                target_dir = out_root / rel_dir

        expected_out = target_dir / f"{src_path.stem}.{target_fmt}"
        converted_now = False

        try:
            if (
                skip_existing
                and expected_out.exists()
                and expected_out.stat().st_size > 0
                and os.path.abspath(expected_out) != os.path.abspath(src_path)
            ):
                src_sz = src_path.stat().st_size
                dst_sz = expected_out.stat().st_size
                with lock:
                    stats["skipped"] += 1
                    stats["src_bytes"] += src_sz
                    stats["dst_bytes"] += dst_sz
                return

            meta = get_metadata(str(src_path))
            cover_art = meta.get("cover_art")
            out_path = transcode_file(
                input_path=str(src_path),
                output_dir=str(target_dir),
                target_format=target_fmt,
                quality=quality,
                metadata=meta,
                cover_art=cover_art,
            )
            src_sz = src_path.stat().st_size
            dst_sz = Path(out_path).stat().st_size
            converted_now = True
            with lock:
                stats["ok"] += 1
                stats["src_bytes"] += src_sz
                stats["dst_bytes"] += dst_sz
        except Exception as ex:
            with lock:
                stats["err"] += 1
                errors.append((str(src_path), str(ex)))
                print(f"ERROR: {src_path}: {ex}", flush=True)
        finally:
            with lock:
                stats["done"] += 1
                done = stats["done"]
                bar = _render_bar(done, len(files))
                elapsed = time.time() - t0
                if converted_now:
                    print(
                        f"{bar} ✓ {src_path.stem}.{target_fmt} "
                        f"(new={stats['ok']} skip={stats['skipped']} err={stats['err']} {elapsed:.0f}s)",
                        flush=True,
                    )
                elif done % 100 == 0 or done == len(files):
                    print(
                        f"{bar} (new={stats['ok']} skip={stats['skipped']} err={stats['err']} {elapsed:.0f}s)",
                        flush=True,
                    )

    with ThreadPoolExecutor(max_workers=min(workers, len(files))) as executor:
        list(executor.map(convert_one, files))

    elapsed = time.time() - t0
    saved = stats["src_bytes"] - stats["dst_bytes"]
    pct = (saved / stats["src_bytes"] * 100) if stats["src_bytes"] else 0.0
    print("\n=== CONVERSION SUMMARY ===")
    print(f"Converted : {stats['ok']}")
    print(f"Skipped   : {stats['skipped']}")
    print(f"Failed    : {stats['err']}")
    print(f"Source    : {_format_size(stats['src_bytes'])}")
    print(f"Output    : {_format_size(stats['dst_bytes'])}")
    print(f"Saved     : {_format_size(saved)} ({pct:.1f}% reduction)")
    print(f"Time      : {elapsed:.1f}s")

    if errors:
        print("\nFailed files:")
        for path_str, err in errors[:20]:
            print(f"  - {path_str}: {err}")
        return 1
    return 0


def _cmd_split(args: argparse.Namespace) -> int:
    cue_path = Path(args.cue).expanduser().resolve()
    if not cue_path.is_file():
        print(f"Error: CUE sheet not found: {cue_path}", file=sys.stderr)
        return 1

    data = parse_cue_sheet(str(cue_path))
    meta = data.get("metadata", {})
    tracks = data.get("tracks", [])
    if not tracks:
        print(f"Error: No tracks found in CUE sheet: {cue_path}", file=sys.stderr)
        return 1

    if args.audio:
        audio_path = Path(args.audio).expanduser().resolve()
    else:
        default_name = meta.get("file") or f"{cue_path.stem}.flac"
        audio_path = cue_path.parent / default_name

    if not audio_path.is_file():
        print(f"Error: Audio file not found: {audio_path}", file=sys.stderr)
        return 1

    out_dir = Path(args.out).expanduser().resolve() if args.out else (cue_path.parent / "Split Tracks")

    def progress(count: int, msg: str) -> None:
        print(f"{_render_bar(count, len(tracks))} {msg}", flush=True)

    split_cue_audio(
        input_flac=str(audio_path),
        output_dir=str(out_dir),
        tracks=tracks,
        album_meta=meta,
        naming_pattern=args.pattern,
        output_format=args.format,
        progress_callback=progress,
    )
    return 0


def _cmd_tags(args: argparse.Namespace) -> int:
    target = Path(args.path).expanduser().resolve()
    if not target.exists():
        print(f"Error: Path does not exist: {target}", file=sys.stderr)
        return 1

    files = [target] if target.is_file() else scan_audio_files(str(target), recursive=args.recursive)
    if not files:
        print(f"No supported audio files found in {target}.")
        return 1

    updates: Dict[str, str] = {}
    for item in args.set or []:
        if "=" not in item:
            print(f"Error: Invalid --set value {item!r} (expected key=value)", file=sys.stderr)
            return 1
        k, v = item.split("=", 1)
        updates[k.strip().lower()] = v

    for f in files:
        meta = get_metadata(str(f))
        if updates:
            meta.update(updates)
            ok = save_metadata(str(f), meta, meta.get("cover_art"))
            status = "✓ updated" if ok else "✗ failed"
            print(f"{status}: {f}")
        else:
            title = meta.get("title", "")
            artist = meta.get("artist", "")
            album = meta.get("album", "")
            trk = meta.get("tracknumber", "")
            year = meta.get("date", meta.get("year", ""))
            art = "yes" if meta.get("cover_art") else "no"
            print(
                f"{f.name}\n"
                f"  Artist: {artist} | Album: {album} | Title: {title} | "
                f"Track: {trk} | Year: {year} | Cover: {art}"
            )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sonicforge",
        description="SonicForge CLI — batch convert audio libraries, split CUE sheets, and edit tags.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # convert
    p_conv = sub.add_parser("convert", help="Batch convert audio file(s) or folders.")
    p_conv.add_argument("input", help="Source audio file or directory.")
    p_conv.add_argument("--to", default="ogg", choices=SUPPORTED_OUTPUT_FORMATS, help="Target format (default: ogg).")
    p_conv.add_argument("--quality", default=None, help="Quality preset (e.g. q8, q6, 320k, 256k, lossless).")
    p_conv.add_argument("--out", "-o", default=None, help="Output directory (default: <input>/Converted).")
    p_conv.add_argument("--recursive", "-r", action="store_true", help="Scan subfolders recursively.")
    p_conv.add_argument(
        "--no-preserve-structure",
        action="store_true",
        help="Write all outputs flat into --out instead of mirroring Artist/Album subfolders.",
    )
    p_conv.add_argument(
        "--overwrite",
        action="store_true",
        help="Re-encode even if the destination file already exists.",
    )
    p_conv.add_argument("--workers", "-w", type=int, default=4, help="Parallel workers (default: 4).")
    p_conv.set_defaults(func=_cmd_convert)

    # split
    p_split = sub.add_parser("split", help="Split a continuous audio file using a CUE sheet.")
    p_split.add_argument("cue", help="Path to the .cue sheet.")
    p_split.add_argument("--audio", "-a", default=None, help="Continuous audio file path (auto-detected if omitted).")
    p_split.add_argument("--out", "-o", default=None, help="Output directory (default: <cue_dir>/Split Tracks).")
    p_split.add_argument("--format", "-f", default="flac", choices=SUPPORTED_OUTPUT_FORMATS, help="Output format.")
    p_split.add_argument("--pattern", "-p", default="{track:02d} - {title}", help="Filename pattern.")
    p_split.set_defaults(func=_cmd_split)

    # tags
    p_tags = sub.add_parser("tags", help="Inspect or update metadata tags on audio file(s).")
    p_tags.add_argument("path", help="Audio file or directory.")
    p_tags.add_argument("--recursive", "-r", action="store_true", help="Scan subfolders recursively.")
    p_tags.add_argument(
        "--set",
        action="append",
        metavar="KEY=VALUE",
        help="Set a tag value (can be repeated, e.g. --set artist='Accept' --set date='1983').",
    )
    p_tags.set_defaults(func=_cmd_tags)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
