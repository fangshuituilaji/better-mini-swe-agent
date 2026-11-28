"""Cross-platform image loading, clipboard capture, and OpenAI-format multimodal helpers."""

from __future__ import annotations

import base64
import json
import os
import re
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
    if m := re.match(r'^&\s+(["\'].*["\'])$', s):
        s = m.group(1)
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        s = s[1:-1]
    if s.startswith("file://"):
        parsed = urlparse(s)
        s = unquote(parsed.path)
        if os.name == "nt" and len(s) >= 3 and s[0] == "/" and s[2] == ":":
            s = s[1:]
    return s


def _split_pasted_tokens(raw: str) -> list[str]:
    if "\n" in raw or "\r" in raw:
        return [line.strip() for line in raw.splitlines() if line.strip()]
    if re.fullmatch(r"""(?:(?:&\s+)?(?:"[^"]+"|'[^']+')\s*)+""", raw):
        return re.findall(r"""(?:"[^"]+"|'[^']+')""", raw)
    if os.name != "nt" and "\\ " in raw and not (raw.startswith('"') or raw.startswith("'")):
        try:
            return shlex.split(raw)
        except ValueError:
            return [raw.replace("\\ ", " ")]
    return [raw]


def looks_like_image_filename(text: str) -> bool:
    """Return True when pasted text is a bare image filename (e.g. macOS Finder Cmd+V)."""
    s = _clean_path_token(text)
    if not s or "\n" in s or "\r" in s or len(s) > 260 or "/" in s or "\\" in s:
        return False
    return Path(s).suffix.lower() in IMAGE_EXTENSIONS


def extract_pasted_image_paths(pasted_text: str, cwd: str = "") -> list[Path]:
    """Return resolved Paths if every pasted line/token is an existing local image file."""
    raw = pasted_text.strip()
    if not raw:
        return []

    candidates = _split_pasted_tokens(raw)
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
    file_txt = tmp_dir / "file_path.txt"
    png_path = tmp_dir / "clip.png"
    jpg_path = tmp_dir / "clip.jpg"
    jxa = (
        'ObjC.import("AppKit");\n'
        'ObjC.import("Foundation");\n'
        "var pb = $.NSPasteboard.generalPasteboard;\n"
        f"var fileTxt = $({json.dumps(str(file_txt))});\n"
        f"var pngPath = $({json.dumps(str(png_path))});\n"
        f"var jpgPath = $({json.dumps(str(jpg_path))});\n"
        'var u = pb.stringForType($("public.file-url"));\n'
        "if (u && !u.isNil()) {\n"
        "  var url = $.NSURL.URLWithString(u);\n"
        "  var p = url && !url.isNil() ? url.path : null;\n"
        "  if (p && !p.isNil()) {\n"
        "    p.dataUsingEncoding($.NSUTF8StringEncoding).writeToFileAtomically(fileTxt, true);\n"
        '    "FILE";\n'
        "  }\n"
        "} else {\n"
        '  var png = pb.dataForType($("public.png"));\n'
        "  if (png && !png.isNil()) {\n"
        "    png.writeToFileAtomically(pngPath, true);\n"
        '    "PNG";\n'
        "  } else {\n"
        '    var jpg = pb.dataForType($("public.jpeg"));\n'
        "    if (jpg && !jpg.isNil()) {\n"
        "      jpg.writeToFileAtomically(jpgPath, true);\n"
        '      "JPG";\n'
        "    } else {\n"
        '      var tiff = pb.dataForType($("public.tiff"));\n'
        "      if (tiff && !tiff.isNil()) {\n"
        "        var rep = $.NSBitmapImageRep.imageRepWithData(tiff);\n"
        "        var conv = rep && !rep.isNil() ? rep.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $({})) : null;\n"
        "        if (conv && !conv.isNil()) {\n"
        "          conv.writeToFileAtomically(pngPath, true);\n"
        '          "PNG";\n'
        "        }\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    subprocess.run(["osascript", "-l", "JavaScript", "-e", jxa], capture_output=True, text=True, timeout=5, check=False)
    if file_txt.is_file():
        p_str = file_txt.read_text(encoding="utf-8-sig").strip()
        if p_str:
            p = Path(p_str)
            if p.is_file() and is_image_path(p):
                return load_image_file(p)
        return None
    if png_path.is_file() and png_path.stat().st_size > 0:
        return load_image_file(png_path)
    if jpg_path.is_file() and jpg_path.stat().st_size > 0:
        return load_image_file(jpg_path)

    if shutil.which("pngpaste"):
        res = subprocess.run(["pngpaste", str(png_path)], capture_output=True, timeout=5, check=False)
        if res.returncode == 0 and png_path.is_file() and png_path.stat().st_size > 0:
            return load_image_file(png_path)
    return None


def _read_clipboard_windows(tmp_dir: Path) -> AttachedImage | None:
    png_path = tmp_dir / "clip.png"
    file_txt = tmp_dir / "file_path.txt"
    png_escaped = str(png_path).replace("'", "''")
    file_escaped = str(file_txt).replace("'", "''")
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms\n"
        "Add-Type -AssemblyName System.Drawing\n"
        "$exts = @('.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp')\n"
        "$files = [System.Windows.Forms.Clipboard]::GetFileDropList()\n"
        "if ($null -ne $files -and $files.Count -gt 0) {\n"
        "  foreach ($f in $files) {\n"
        "    if ($exts -contains [System.IO.Path]::GetExtension($f).ToLowerInvariant()) {\n"
        f"      [System.IO.File]::WriteAllText('{file_escaped}', $f, (New-Object System.Text.UTF8Encoding($false)))\n"
        "      break\n"
        "    }\n"
        "  }\n"
        "  exit 0\n"
        "}\n"
        "if ([System.Windows.Forms.Clipboard]::ContainsData('PNG')) {\n"
        "  $data = [System.Windows.Forms.Clipboard]::GetData('PNG')\n"
        "  if ($data -is [System.IO.MemoryStream]) {\n"
        f"    [System.IO.File]::WriteAllBytes('{png_escaped}', $data.ToArray())\n"
        "    exit 0\n"
        "  }\n"
        "}\n"
        "$img = [System.Windows.Forms.Clipboard]::GetImage()\n"
        "if ($null -ne $img) {\n"
        f"  $img.Save('{png_escaped}', [System.Drawing.Imaging.ImageFormat]::Png)\n"
        "  exit 0\n"
        "}\n"
    )
    encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        timeout=8,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )
    if file_txt.is_file():
        p_str = file_txt.read_text(encoding="utf-8-sig").strip()
        if p_str:
            p = Path(p_str)
            if p.is_file() and is_image_path(p):
                return load_image_file(p)
        return None
    if png_path.is_file() and png_path.stat().st_size > 0:
        return load_image_file(png_path)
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
