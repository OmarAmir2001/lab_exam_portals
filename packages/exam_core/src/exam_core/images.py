"""Images uploaded with a question bank: a zip of PNG/JPEG/WebP files (no SVG).

The zip and every entry are hostile until proven otherwise: no path tricks, no symlinks,
no encryption, bounded counts and sizes measured on the bytes actually read, and each
image must be the type its extension and magic bytes claim and must fully decode.
Entry names are only lookup keys (the sheet refers to them); nothing is written to disk.
"""

import hashlib
import io
import posixpath
import re
import stat
import zipfile
from dataclasses import dataclass, field

from PIL import Image, UnidentifiedImageError

from exam_core.enums import ImageMediaType, IssueCode, IssueSeverity
from exam_core.limits import ImportLimits
from exam_core.report import Issue

_EXTENSIONS = {
    ".png": ImageMediaType.PNG,
    ".jpg": ImageMediaType.JPEG,
    ".jpeg": ImageMediaType.JPEG,
    ".webp": ImageMediaType.WEBP,
}
_PIL_FORMATS = {ImageMediaType.PNG: "PNG", ImageMediaType.JPEG: "JPEG", ImageMediaType.WEBP: "WEBP"}
_NAME_ALLOWED = re.compile(r"^[\w\-. ()]{1,255}$")
_SKIPPED_PREFIXES = ("__MACOSX/",)
ZIP_ENCRYPTED_FLAG = 0x1


@dataclass(frozen=True)
class ImageBlob:
    name: str
    sha256: str
    media_type: ImageMediaType
    width: int
    height: int
    data: bytes = field(repr=False)


@dataclass
class ImageSet:
    images: dict[str, ImageBlob] = field(default_factory=dict)  # keyed by casefolded file name
    issues: list[Issue] = field(default_factory=list)

    def get(self, name: str) -> ImageBlob | None:
        return self.images.get(name.casefold())


def sniff_media_type(data: bytes) -> ImageMediaType | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ImageMediaType.PNG
    if data.startswith(b"\xff\xd8\xff"):
        return ImageMediaType.JPEG
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ImageMediaType.WEBP
    return None


def check_image(name: str, data: bytes, limits: ImportLimits) -> ImageBlob:
    """Validate one image's bytes. Raises ImageRejected with an issue code."""
    if len(data) > limits.image_max_bytes:
        raise ImageRejected(
            IssueCode.IMAGE_TOO_LARGE, f"is larger than {limits.image_max_bytes} bytes"
        )
    claimed = _EXTENSIONS.get(posixpath.splitext(name)[1].lower())
    if claimed is None:
        raise ImageRejected(IssueCode.IMAGE_TYPE_NOT_ALLOWED, "must be .png, .jpg, .jpeg or .webp")
    actual = sniff_media_type(data)
    if actual is not claimed:
        raise ImageRejected(IssueCode.IMAGE_INVALID, "content does not match its file extension")
    try:
        with Image.open(io.BytesIO(data), formats=[_PIL_FORMATS[actual]]) as img:
            width, height = img.size
            if width * height > limits.image_max_pixels:
                raise ImageRejected(
                    IssueCode.IMAGE_TOO_LARGE, f"is {width}x{height}; too many pixels"
                )
            img.load()  # full decode: truncated or corrupt files fail here
    except ImageRejected:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ImageRejected(IssueCode.IMAGE_INVALID, "is not a readable image") from exc
    return ImageBlob(
        name=name,
        sha256=hashlib.sha256(data).hexdigest(),
        media_type=actual,
        width=width,
        height=height,
        data=data,
    )


class ImageRejected(ValueError):
    def __init__(self, code: IssueCode, message: str) -> None:
        super().__init__(message)
        self.code = code


def _zip_issue(code: IssueCode, message: str, entry: str | None = None) -> Issue:
    where = f"{entry}: " if entry else ""
    return Issue(severity=IssueSeverity.ERROR, code=code, sheet=None, message=f"{where}{message}")


def read_images_zip(data: bytes, limits: ImportLimits) -> ImageSet:
    """Read and validate every image in the zip. Bad entries become issues; good ones are kept."""
    result = ImageSet()
    if len(data) > limits.images_zip_max_bytes:
        result.issues.append(_zip_issue(IssueCode.ZIP_TOO_LARGE, "the images zip is too large"))
        return result
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        result.issues.append(
            _zip_issue(IssueCode.ZIP_INVALID, "the images file is not a valid zip")
        )
        return result

    with archive:
        entries = [i for i in archive.infolist() if not i.is_dir()]
        if len(entries) > limits.images_zip_max_entries:
            result.issues.append(
                _zip_issue(
                    IssueCode.ZIP_TOO_LARGE,
                    f"the zip has {len(entries)} files; "
                    f"the limit is {limits.images_zip_max_entries}",
                )
            )
            return result
        total = 0
        for info in entries:
            name = info.filename
            if name.startswith(_SKIPPED_PREFIXES) or posixpath.basename(name).startswith("._"):
                continue
            unsafe = _unsafe_reason(info)
            if unsafe:
                result.issues.append(_zip_issue(IssueCode.ZIP_UNSAFE_ENTRY, unsafe, name))
                continue
            base = posixpath.basename(name)
            if not _NAME_ALLOWED.fullmatch(base):
                result.issues.append(
                    _zip_issue(
                        IssueCode.ZIP_UNSAFE_ENTRY, "file name has unsupported characters", name
                    )
                )
                continue
            if base.casefold() in result.images:
                result.issues.append(
                    _zip_issue(
                        IssueCode.DUPLICATE, "another file in the zip has the same name", name
                    )
                )
                continue
            with archive.open(info) as f:
                content = f.read(limits.image_max_bytes + 1)  # never trust the declared size
            total += len(content)
            if total > limits.images_max_total_bytes:
                result.issues.append(
                    _zip_issue(IssueCode.ZIP_TOO_LARGE, "the images add up to more than the limit")
                )
                break
            try:
                result.images[base.casefold()] = check_image(base, content, limits)
            except ImageRejected as exc:
                result.issues.append(_zip_issue(exc.code, str(exc), name))
    return result


def _unsafe_reason(info: zipfile.ZipInfo) -> str | None:
    name = info.filename
    if "\x00" in name or "\\" in name:
        return "file name contains a forbidden character"
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return "absolute paths are not allowed"
    if ".." in name.split("/"):
        return "paths with .. are not allowed"
    if stat.S_ISLNK(info.external_attr >> 16):
        return "symbolic links are not allowed"
    if info.flag_bits & ZIP_ENCRYPTED_FLAG:
        return "encrypted files are not allowed"
    return None
