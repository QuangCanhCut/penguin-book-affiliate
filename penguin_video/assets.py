"""Non-destructive asset and environment preflight."""

import importlib.metadata
import sys
from pathlib import Path

from .io_utils import PipelineError, write_json, write_text
from .paths import relative, resolve_repo

CHARACTERS = (
    "01_exhausted_overwhelmed", "02_melancholic_lonely", "03_anxious_overthinking", "04_shocked_realization",
    "05_focused_curious", "06_hopeful_relieved", "07_warmly_encouraging", "08_peaceful_content",
)
BACKGROUNDS = (
    "01_ban_hoc_dem", "02_quan_cafe_mua", "03_thu_vien_am_ap", "04_phong_ngu_dem", "05_ban_hoc_nang_sang",
    "06_ban_cong_hoang_hon", "07_can_bep_am_ap", "08_tram_xe_buyt_mua", "09_cong_vien_mua_thu", "10_tau_dien",
)
IMAGE_FORMATS = {"PNG", "WEBP", "JPEG"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aiff"}


def check(report: dict, status: str, name: str, detail: str) -> None:
    report["checks"].append({"status": status, "name": name, "detail": detail})


def report_markdown(title: str, report: dict) -> str:
    return f"# {title}\n\n" + "".join(
        f"- **{row['status']}** {row['name']} — {row['detail']}\n" for row in report["checks"]
    )


def inspect_image(path: Path) -> dict:
    from PIL import Image

    try:
        with Image.open(path) as image:
            fmt = image.format
            width, height = image.size
            alpha = "A" in image.getbands() or "transparency" in image.info
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise PipelineError(f"Unreadable image {path.name}: {exc}") from exc
    if fmt not in IMAGE_FORMATS or min(width, height) < 16:
        raise PipelineError(f"Unsupported image format or dimensions: {path.name} ({fmt}, {width}x{height})")
    return {"format": fmt, "width": width, "height": height, "aspect_ratio": width / height, "alpha": alpha}


def _images(root: Path, report: dict, kind: str, expected: tuple, required: bool) -> None:
    folder = root / "assets" / kind
    files = sorted(path for path in folder.iterdir() if path.is_file()) if folder.is_dir() else []
    for index, stem in enumerate(expected, 1):
        asset_id = f"{'CH' if kind == 'character' else 'BG'}{index:02d}"
        candidates = [path for path in files if path.name.startswith(f"{index:02d}_")
                      and (kind == "character" or path.stem == stem)]
        candidates = [path for path in candidates if path.suffix.lower() in {".png", ".webp", ".jpg", ".jpeg"}]
        preferred = [path for path in candidates if path.stem == stem]
        candidates = preferred or candidates
        if len(candidates) != 1:
            check(report, "FAIL" if required else "WARNING", asset_id,
                  f"Expected one image for {stem}; found {', '.join(path.name for path in candidates) or 'none'}")
            continue
        path = candidates[0]
        try:
            info = inspect_image(resolve_repo(root, f"assets/{kind}/{path.name}", folder))
        except (PipelineError, ImportError) as exc:
            check(report, "FAIL" if required else "WARNING", asset_id, str(exc))
            continue
        report[kind].append({"id": asset_id, "path": relative(root, path), **info})
        detail = f"{path.name}, {info['width']}x{info['height']}, {info['format']}, alpha={info['alpha']}"
        warning = (kind == "character" and not info["alpha"]) or (
            kind == "backgrounds" and abs(info["aspect_ratio"] - 9 / 16) > 0.035)
        check(report, "WARNING" if warning else "PASS", asset_id, detail)


def _audio(root: Path, report: dict, kind: str, media) -> None:
    folder = root / "assets" / kind
    files = sorted(path for path in folder.iterdir() if path.is_file() and not path.name.startswith(".")) if folder.is_dir() else []
    if not files:
        check(report, "WARNING", kind, f"Missing or empty: assets/{kind}")
    for path in files:
        try:
            if path.suffix.lower() not in AUDIO_EXTENSIONS:
                raise PipelineError("unsupported audio extension")
            info = media.probe(resolve_repo(root, f"assets/{kind}/{path.name}", folder))
            audio = info["audio"]
            if not audio or not audio["codec"] or not audio["sample_rate"] or audio["duration_s"] <= 0:
                raise PipelineError("missing or unusable audio stream")
            media.decode(path, video=False)
            report[kind].append({"path": relative(root, path), **audio, "rights": "unverified"})
            check(report, "WARNING", path.name, f"{audio['codec']}, {audio['duration_s']:.2f}s; commercial rights unverified")
        except PipelineError as exc:
            check(report, "WARNING", path.name, str(exc))


def environment(root: Path, settings: dict, media, *, require_edge: bool = False) -> dict:
    from .subtitles import find_font

    report = {"checks": [], "versions": {}}
    check(report, "PASS" if sys.version_info >= (3, 11) else "FAIL", "Python", sys.version.split()[0])
    for package, mandatory in (("Pillow", True), ("jsonschema", True), ("edge-tts", require_edge), ("pytest", False)):
        try:
            version = importlib.metadata.version(package)
            report["versions"][package] = version
            check(report, "PASS", package, version)
        except importlib.metadata.PackageNotFoundError:
            check(report, "FAIL" if mandatory else "WARNING", package, "Install requirements.txt in the virtual environment")
    for package in ("faster-whisper", "openai-whisper", "librosa"):
        try:
            version = importlib.metadata.version(package)
            report["versions"][package] = version
            check(report, "PASS", f"MODE B optional ({package})", version)
        except importlib.metadata.PackageNotFoundError:
            check(report, "WARNING", f"MODE B optional ({package})",
                  "Optional for Audio-first local ASR/tempo; install via pip install -r requirements-audio.txt")
    for name in ("ffmpeg", "ffprobe"):
        try:
            version = media.run(name, ["-version"], timeout=30).stdout.splitlines()[0]
            report["versions"][name] = version
            check(report, "PASS", name, version)
        except PipelineError as exc:
            check(report, "FAIL", name, str(exc))
    if "ffmpeg" in report["versions"]:
        try:
            for group in media.features().values():
                for feature, available in group.items():
                    check(report, "PASS" if available else "FAIL", feature, "Available" if available else "Use a full FFmpeg build")
        except PipelineError as exc:
            check(report, "FAIL", "FFmpeg capabilities", str(exc))
    try:
        font = find_font(settings, root)
        report["font"] = str(font) if font else None
        check(report, "PASS" if font else "FAIL", "Vietnamese font",
              str(font) if font else f"Install {settings['subtitles']['font']} or put a licensed font in assets/fonts")
    except (PipelineError, ImportError) as exc:
        check(report, "FAIL", "Vietnamese font", str(exc))
    return report


def inspect_assets(root: Path, settings: dict, media, *, required: bool = True) -> dict:
    report = environment(root, settings, media, require_edge=required and settings["voice"]["provider"] == "edge")
    report.update(character=[], backgrounds=[], music=[], sfx=[])
    _images(root, report, "character", CHARACTERS, required)
    _images(root, report, "backgrounds", BACKGROUNDS, required)
    for kind in ("music", "sfx"):
        _audio(root, report, kind, media)
    report["status"] = "FAIL" if any(row["status"] == "FAIL" for row in report["checks"]) else "PASS"
    return report


def save_asset_report(folder: Path, report: dict) -> None:
    write_json(folder / "asset_manifest.json", report)
    write_text(folder / "asset_report.md", report_markdown("Kiểm tra môi trường và tài nguyên", report))
