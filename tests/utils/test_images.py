"""Tests for cross-platform image loading, path extraction, clipboard capture, and multimodal builders."""

from __future__ import annotations

import base64
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from minisweagent.utils.images import (
    build_multimodal_content,
    build_user_message,
    detect_image_mime,
    extract_pasted_image_paths,
    load_image_file,
    looks_like_image_filename,
    read_clipboard_image,
)

# Valid 1x1 red PNG
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
)


def test_detect_mime_and_load_image_file(tmp_path):
    assert detect_image_mime(_PNG_1X1) == "image/png"
    assert detect_image_mime(b"\xff\xd8\xff\xe0abc") == "image/jpeg"
    assert detect_image_mime(b"RIFF1234WEBP") == "image/webp"

    img_path = tmp_path / "测试图片.png"
    img_path.write_bytes(_PNG_1X1)
    loaded = load_image_file(img_path)
    assert loaded.name == "测试图片.png"
    assert loaded.mime_type == "image/png"
    assert loaded.data_url.startswith("data:image/png;base64,")
    assert loaded.size_bytes == len(_PNG_1X1)

    bad_path = tmp_path / "not_an_image.txt"
    bad_path.write_text("hello", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported"):
        load_image_file(bad_path)

    with pytest.raises(ValueError, match="exceeds"):
        load_image_file(img_path, max_bytes=10)


def test_extract_pasted_image_paths(tmp_path):
    img1 = tmp_path / "shot 1.png"
    img2 = tmp_path / "中文图.jpg"
    img1.write_bytes(_PNG_1X1)
    img2.write_bytes(b"\xff\xd8\xff\xe0test")

    # Quoted path with space
    assert extract_pasted_image_paths(f'"{img1}"') == [img1]
    # POSIX escaped space
    escaped = str(img1).replace(" ", "\\ ")
    assert extract_pasted_image_paths(escaped) == [img1]
    # file:// URI
    assert extract_pasted_image_paths(img2.as_uri()) == [img2]
    # Multi-line drag-drop
    assert extract_pasted_image_paths(f"{img1}\n{img2}") == [img1, img2]
    # Single-line multi-quoted drag-drop
    assert extract_pasted_image_paths(f'"{img1}" "{img2}"') == [img1, img2]
    # PowerShell drag-drop with `& '...'`
    assert extract_pasted_image_paths(f"& '{img1}'") == [img1]
    assert extract_pasted_image_paths(f"& '{img2}'") == [img2]
    # Bare image filename detection (Finder Cmd+V)
    assert looks_like_image_filename("shot.png") is True
    assert looks_like_image_filename("'中文图.jpg'") is True
    assert looks_like_image_filename("/a/b/shot.png") is False
    assert looks_like_image_filename("hello world") is False
    assert looks_like_image_filename("notes.txt") is False
    # Normal text must NOT be treated as an image drop
    assert extract_pasted_image_paths(f"请帮我看一下 {img1}") == []
    assert extract_pasted_image_paths("hello world") == []


def test_build_multimodal_content_and_user_message(tmp_path):
    img_path = tmp_path / "a.png"
    img_path.write_bytes(_PNG_1X1)
    img = load_image_file(img_path)

    assert build_multimodal_content("plain", []) == "plain"
    content = build_multimodal_content("这是什么？", [img])
    assert isinstance(content, list)
    assert content[0] == {"type": "text", "text": "这是什么？"}
    assert content[1] == {"type": "image_url", "image_url": {"url": img.data_url}}

    msg = build_user_message("", [img], extra={"interrupt_type": "UserNewTask"})
    assert msg["role"] == "user"
    assert msg["content"][0]["text"] == "请查看并分析这张图片。"
    assert msg["extra"]["images"][0]["name"] == "a.png"


def test_read_clipboard_image_macos_and_windows(tmp_path):
    # macOS JXA public.file-url priority (loads actual file, not Finder TIFF icon)
    mac_file = tmp_path / "finder_图.png"
    mac_file.write_bytes(_PNG_1X1)

    def fake_mac_jxa_file(cmd, **kwargs):
        if cmd[:3] == ["osascript", "-l", "JavaScript"]:
            m = re.search(r'var fileTxt = \$\("([^"]+)"\)', cmd[4])
            assert m is not None
            Path(m.group(1)).write_text(str(mac_file), encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="FILE\n", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    with (
        patch("minisweagent.utils.images.shutil.which", return_value=None),
        patch("minisweagent.utils.images.subprocess.run", side_effect=fake_mac_jxa_file),
    ):
        mac_file_img = read_clipboard_image(platform="darwin")
    assert mac_file_img is not None
    assert mac_file_img.name == "finder_图.png"

    # macOS JXA non-image file-url must return None and NOT fall back to pngpaste/TIFF icon
    non_img = tmp_path / "data.json"
    non_img.write_text("{}", encoding="utf-8")

    def fake_mac_jxa_non_img(cmd, **kwargs):
        if cmd[:3] == ["osascript", "-l", "JavaScript"]:
            m = re.search(r'var fileTxt = \$\("([^"]+)"\)', cmd[4])
            assert m is not None
            Path(m.group(1)).write_text(str(non_img), encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="FILE\n", stderr="")
        raise AssertionError(f"Should not fall back to {cmd}")

    with (
        patch("minisweagent.utils.images.shutil.which", return_value="/opt/homebrew/bin/pngpaste"),
        patch("minisweagent.utils.images.subprocess.run", side_effect=fake_mac_jxa_non_img),
    ):
        assert read_clipboard_image(platform="darwin") is None

    # macOS pngpaste fallback when JXA yields nothing
    def fake_mac_pngpaste(cmd, **kwargs):
        if cmd[0] == "pngpaste":
            Path(cmd[1]).write_bytes(_PNG_1X1)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    with (
        patch("minisweagent.utils.images.shutil.which", return_value="/opt/homebrew/bin/pngpaste"),
        patch("minisweagent.utils.images.subprocess.run", side_effect=fake_mac_pngpaste),
    ):
        mac_img = read_clipboard_image(platform="darwin")
    assert mac_img is not None
    assert mac_img.mime_type == "image/png"

    # Windows PowerShell GetFileDropList via UTF-8 temp file (handles Chinese paths) + PNG stream support
    img_file = tmp_path / "中文截图.png"
    img_file.write_bytes(_PNG_1X1)
    captured_scripts: list[str] = []

    def fake_win_file_run(cmd, **kwargs):
        ps_script = base64.b64decode(cmd[-1]).decode("utf-16-le")
        captured_scripts.append(ps_script)
        m = re.search(r"WriteAllText\('([^']+)'", ps_script)
        assert m is not None
        Path(m.group(1)).write_text(str(img_file), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with patch("minisweagent.utils.images.subprocess.run", side_effect=fake_win_file_run):
        win_img = read_clipboard_image(platform="win32")
    assert win_img is not None
    assert win_img.name == "中文截图.png"
    assert "GetFileDropList" in captured_scripts[0]
    assert "ContainsData('PNG')" in captured_scripts[0]
    assert "GetData('PNG')" in captured_scripts[0]
    assert "GetImage()" in captured_scripts[0]
    assert "UTF8Encoding" in captured_scripts[0]

    # Windows PowerShell PNG image bytes path
    def fake_win_png_run(cmd, **kwargs):
        ps_script = base64.b64decode(cmd[-1]).decode("utf-16-le")
        m = re.search(r"WriteAllBytes\('([^']+)'", ps_script)
        assert m is not None
        Path(m.group(1)).write_bytes(_PNG_1X1)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with patch("minisweagent.utils.images.subprocess.run", side_effect=fake_win_png_run):
        win_png = read_clipboard_image(platform="win32")
    assert win_png is not None
    assert win_png.mime_type == "image/png"
