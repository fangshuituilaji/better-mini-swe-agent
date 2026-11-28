"""Cross-platform image loading, clipboard capture, and OpenAI-format multimodal helpers."""

from __future__ import annotations

import base64
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB

_EXT_TO_MIME: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}


@dataclass(frozen=True)
class AttachedImage:
    """In-memory base64-encoded image ready for OpenAI/LiteLLM multimodal messages."""

    name: str
    mime_type: str
    data_url: str
    size_bytes: int
    source_path: str = ""

    def summary(self) -> str:
        kb = max(1, (self.size_bytes + 1023) // 1024)
        return f"{self.name} ({kb} KB)"


def is_image_path(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXTENSIONS


def detect_image_mime(raw: bytes, fallback_ext: str = "") -> str | None:
    """Detect image MIME type from magic bytes, falling back to extension when needed."""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith(b"BM"):
        return "image/bmp"
    return _EXT_TO_MIME.get(fallback_ext.lower())


def load_image_file(path: Path | str, *, max_bytes: int = MAX_IMAGE_BYTES) -> AttachedImage:
    """Read a local image file and encode it as a data URL."""
    target = Path(path).expanduser()
    if not target.exists():
        raise FileNotFoundError(f"Image file not found: {target}")
    if target.is_dir():
        raise ValueError(f"Path is a directory, not an image file: {target}")
    raw = target.read_bytes()
    if not raw:
        raise ValueError(f"Image file is empty: {target}")
    if len(raw) > max_bytes:
        raise ValueError(f"Image file exceeds {max_bytes // (1024 * 1024)} MB limit: {target.name}")
    mime = detect_image_mime(raw, target.suffix)
    if not mime:
        raise ValueError(f"Unsupported or invalid image format: {target.name}")
    b64 = base64.b64encode(raw).decode("ascii")
    return AttachedImage(
        name=target.name or "image",
        mime_type=mime,
        data_url=f"data:{mime};base64,{b64}",
        size_bytes=len(raw),
        source_path=str(target),
    )


def _clean_path_token(token: str) -> str:
    s = token.strip()
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        s = s[1:-1]
    if s.startswith("file://"):
        parsed = urlparse(s)
        s = unquote(parsed.path)
        if os.name == "nt" and len(s) >= 3 and s[0] == "/" and s[2] == ":":
            s = s[1:]
    return s


def extract_pasted_image_paths(pasted_text: str, cwd: str = "") -> list[Path]:
    """Return resolved Paths if every pasted line/token is an existing local image file."""
    raw = pasted_text.strip()
    if not raw:
        return []

    candidates: list[str] = []
    if "\n" in raw or "\r" in raw:
        candidates = [line.strip() for line in raw.splitlines() if line.strip()]
    else:
        cleaned_single = _clean_path_token(raw)
        if os.name != "nt" and "\\ " in raw and not (raw.startswith('"') or raw.startswith("'")):
            try:
                candidates = shlex.split(raw)
            except ValueError:
                candidates = [raw.replace("\\ ", " ")]
        else:
            candidates = [cleaned_single]

    if not candidates:
        return []

    base = Path(cwd) if cwd else Path.cwd()
    resolved: list[Path] = []
    for item in candidates:
        cleaned = _clean_path_token(item)
        if not cleaned:
            return []
        p = Path(cleaned).expanduser()
        if not p.is_absolute():
            p = base / p
        if not p.is_file() or not is_image_path(p):
            return []
        resolved.append(p)
    return resolved


def _read_clipboard_macos(tmp_dir: Path) -> AttachedImage | None:
    png_path = tmp_dir / "clip.png"
    if shutil.which("pngpaste"):
        res = subprocess.run(["pngpaste", str(png_path)], capture_output=True, timeout=5, check=False)
        if res.returncode == 0 and png_path.is_file() and png_path.stat().st_size > 0:
            return load_image_file(png_path)

    for cls_name, out_name in (
        ("«class PNGf»", "clip.png"),
        ("JPEG picture", "clip.jpg"),
        ("TIFF picture", "clip.tiff"),
    ):
        out_path = tmp_dir / out_name
        script = (
            f'try\nset d to the clipboard as {cls_name}\n'
            f'set f to open for access POSIX file "{out_path}" with write permission\n'
            f'write d to f\nclose access f\nreturn "OK"\non error\nreturn ""\nend try'
        )
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=5, check=False)
        if res.returncode == 0 and res.stdout.strip() == "OK" and out_path.is_file() and out_path.stat().st_size > 0:
            if out_name.endswith(".tiff") and shutil.which("sips"):
                subprocess.run(
                    ["sips", "-s", "format", "png", str(out_path), "--out", str(png_path)],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                if png_path.is_file() and png_path.stat().st_size > 0:
                    return load_image_file(png_path)
            return load_image_file(out_path)

    furl_script = 'try\nreturn POSIX path of (the clipboard as «class furl»)\non error\nreturn ""\nend try'
    res = subprocess.run(["osascript", "-e", furl_script], capture_output=True, text=True, timeout=5, check=False)
    p_str = res.stdout.strip()
    if res.returncode == 0 and p_str:
        p = Path(p_str)
        if p.is_file() and is_image_path(p):
            return load_image_file(p)
    return None


def _read_clipboard_windows(tmp_dir: Path) -> AttachedImage | None:
    png_path = tmp_dir / "clip.png"
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms\n"
        "Add-Type -AssemblyName System.Drawing\n"
        "$img = [System.Windows.Forms.Clipboard]::GetImage()\n"
        "if ($null -ne $img) {\n"
        f"  $img.Save('{str(png_path).replace(chr(39), chr(39) * 2)}', [System.Drawing.Imaging.ImageFormat]::Png)\n"
        "  Write-Output 'IMAGE'\n"
        "  exit 0\n"
        "}\n"
        "$files = [System.Windows.Forms.Clipboard]::GetFileDropList()\n"
        "if ($null -ne $files -and $files.Count -gt 0) {\n"
        "  Write-Output ('FILE:' + $files[0])\n"
        "}\n"
    )
    encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        timeout=8,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )
    out = res.stdout.strip()
    if out == "IMAGE" and png_path.is_file() and png_path.stat().st_size > 0:
        return load_image_file(png_path)
    if out.startswith("FILE:"):
        p = Path(out[5:].strip())
        if p.is_file() and is_image_path(p):
            return load_image_file(p)
    return None


def _read_clipboard_linux(tmp_dir: Path) -> AttachedImage | None:
    png_path = tmp_dir / "clip.png"
    commands: list[list[str]] = []
    if shutil.which("wl-paste"):
        commands.append(["wl-paste", "--no-newline", "--type", "image/png"])
    if shutil.which("xclip"):
        commands.append(["xclip", "-selection", "clipboard", "-t", "image/png", "-o"])
    for cmd in commands:
        res = subprocess.run(cmd, capture_output=True, timeout=5, check=False)
        if res.returncode == 0 and res.stdout and detect_image_mime(res.stdout):
            png_path.write_bytes(res.stdout)
            return load_image_file(png_path)
    return None


def read_clipboard_image(*, platform: str | None = None) -> AttachedImage | None:
    """Capture an image (or copied image file) from the OS clipboard, or return None."""
    target = platform or sys.platform
    try:
        with tempfile.TemporaryDirectory(prefix="mini_clip_") as tmp:
            tmp_dir = Path(tmp)
            if target == "darwin":
                return _read_clipboard_macos(tmp_dir)
            if target.startswith("win"):
                return _read_clipboard_windows(tmp_dir)
            return _read_clipboard_linux(tmp_dir)
    except Exception:
        return None


def build_multimodal_content(text: str, images: list[AttachedImage]) -> str | list[dict[str, Any]]:
    """Build OpenAI-style multimodal content list when images are present, else plain text."""
    if not images:
        return text
    prompt = text.strip() or "请查看并分析这张图片。"
    parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for img in images:
        parts.append({"type": "image_url", "image_url": {"url": img.data_url}})
    return parts


def build_user_message(
    text: str,
    images: list[AttachedImage] | None = None,
    *,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a user message dict supporting optional attached images."""
    imgs = list(images or [])
    msg_extra = dict(extra or {})
    if imgs:
        msg_extra["images"] = [{"name": i.name, "mime_type": i.mime_type, "size_bytes": i.size_bytes} for i in imgs]
    return {
        "role": "user",
        "content": build_multimodal_content(text, imgs),
        "extra": msg_extra,
    }
