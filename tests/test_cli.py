from unittest.mock import patch
from pathlib import Path

import cli


def test_render_bar():
    assert cli._render_bar(5, 10, width=10) == "[█████░░░░░] 5/10 (50.0%)"
    assert cli._render_bar(0, 0, width=4) == "[░░░░] 0/0 (0.0%)"


def test_cli_convert_preserves_structure_and_skips_existing(tmp_path):
    src_root = tmp_path / "lib"
    out_root = tmp_path / "out"
    album = src_root / "Accept" / "Balls To The Wall"
    album.mkdir(parents=True)
    f1 = album / "01 Balls.flac"
    f2 = album / "02 London.flac"
    f1.write_bytes(b"123456")
    f2.write_bytes(b"123456")

    # Pre-create f1 output so it should be skipped
    existing_out = out_root / "Accept" / "Balls To The Wall" / "01 Balls.ogg"
    existing_out.parent.mkdir(parents=True)
    existing_out.write_bytes(b"already")

    def fake_transcode(input_path, output_dir, target_format, quality, metadata, cover_art):
        dest = Path(output_dir) / f"{Path(input_path).stem}.{target_format}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"ogg")
        return str(dest)

    with patch("cli.get_metadata", return_value={"title": "Song", "cover_art": None}), \
         patch("cli.transcode_file", side_effect=fake_transcode) as mock_tc:
        code = cli.main(["convert", str(src_root), "--to", "ogg", "--quality", "q8", "--out", str(out_root), "-r"])

    assert code == 0
    assert mock_tc.call_count == 1
    assert mock_tc.call_args.kwargs["input_path"] == str(f2)
    assert mock_tc.call_args.kwargs["output_dir"] == str(out_root / "Accept" / "Balls To The Wall")


def test_cli_tags_inspect_and_update(tmp_path, capsys):
    f = tmp_path / "song.flac"
    f.write_bytes(b"dummy")

    with patch("cli.get_metadata", return_value={"title": "Old", "artist": "Band", "album": "LP", "cover_art": None}):
        code = cli.main(["tags", str(f)])
    assert code == 0
    out = capsys.readouterr().out
    assert "Band" in out and "Old" in out

    with patch("cli.get_metadata", return_value={"title": "Old", "artist": "Band", "cover_art": None}), \
         patch("cli.save_metadata", return_value=True) as mock_save:
        code = cli.main(["tags", str(f), "--set", "title=New", "--set", "date=1983"])
    assert code == 0
    mock_save.assert_called_once()
    saved_meta = mock_save.call_args[0][1]
    assert saved_meta["title"] == "New"
    assert saved_meta["date"] == "1983"
