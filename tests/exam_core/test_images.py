import io
import stat
import zipfile

import pytest
from exam_core.enums import ImageMediaType, IssueCode
from exam_core.images import ImageRejected, check_image, read_images_zip
from exam_core.limits import ImportLimits
from PIL import Image

LIMITS = ImportLimits()


def image_bytes(fmt: str, size: tuple[int, int] = (8, 6)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buffer, format=fmt)
    return buffer.getvalue()


def make_zip(
    entries: dict[str, bytes], *, symlink: str | None = None, encrypted: str | None = None
) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name)
            if name == symlink:
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, data)
    raw = buffer.getvalue()
    if encrypted is not None:  # zipfile clears the flag on write, so set it in the headers
        raw = _set_encrypted_flag(raw)
    return raw


def _set_encrypted_flag(raw: bytes) -> bytes:
    data = bytearray(raw)
    for signature, flag_offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = data.find(signature)
        data[start + flag_offset] |= 0x1
    return bytes(data)


def codes(result) -> list[IssueCode]:
    return [i.code for i in result.issues]


def test_accepts_png_jpeg_webp_and_hashes_content() -> None:
    result = read_images_zip(
        make_zip(
            {
                "diagrams/tree.png": image_bytes("PNG"),
                "photo.JPG": image_bytes("JPEG"),
                "شكل-1.webp": image_bytes("WEBP"),
            }
        ),
        LIMITS,
    )
    assert result.issues == []
    assert {i.media_type for i in result.images.values()} == set(ImageMediaType)
    tree = result.get("TREE.png")
    assert tree is not None and len(tree.sha256) == 64 and (tree.width, tree.height) == (8, 6)
    assert result.get("شكل-1.webp") is not None


@pytest.mark.parametrize(
    "name, data, code",
    [
        (
            "evil.svg",
            b"<svg xmlns='http://www.w3.org/2000/svg'/>",
            IssueCode.IMAGE_TYPE_NOT_ALLOWED,
        ),
        ("fake.png", image_bytes("JPEG"), IssueCode.IMAGE_INVALID),
        ("cut.png", image_bytes("PNG", (64, 64))[:60], IssueCode.IMAGE_INVALID),
        ("text.png", b"\x89PNG\r\n\x1a\nnot really", IssueCode.IMAGE_INVALID),
    ],
)
def test_rejects_bad_images(name: str, data: bytes, code: IssueCode) -> None:
    with pytest.raises(ImageRejected) as exc:
        check_image(name, data, LIMITS)
    assert exc.value.code is code


def test_rejects_too_many_bytes_and_pixels() -> None:
    with pytest.raises(ImageRejected) as exc:
        check_image("a.png", image_bytes("PNG"), ImportLimits(image_max_bytes=10))
    assert exc.value.code is IssueCode.IMAGE_TOO_LARGE
    with pytest.raises(ImageRejected) as exc:
        check_image("a.png", image_bytes("PNG", (100, 100)), ImportLimits(image_max_pixels=999))
    assert exc.value.code is IssueCode.IMAGE_TOO_LARGE


@pytest.mark.parametrize(
    "entries, kwargs",
    [
        ({"../up.png": image_bytes("PNG")}, {}),
        ({"/abs.png": image_bytes("PNG")}, {}),
        ({"C:/win.png": image_bytes("PNG")}, {}),
        ({"link.png": b"/etc/passwd"}, {"symlink": "link.png"}),
        ({"locked.png": image_bytes("PNG")}, {"encrypted": "locked.png"}),
        ({"bad<name>.png": image_bytes("PNG")}, {}),
    ],
)
def test_unsafe_entries_are_reported_not_read(entries, kwargs) -> None:
    result = read_images_zip(make_zip(entries, **kwargs), LIMITS)
    assert result.images == {}
    assert codes(result) == [IssueCode.ZIP_UNSAFE_ENTRY]


def test_duplicates_counts_and_totals() -> None:
    png = image_bytes("PNG")
    dup = read_images_zip(make_zip({"a/x.png": png, "b/X.png": png}), LIMITS)
    assert len(dup.images) == 1 and codes(dup) == [IssueCode.DUPLICATE]

    many = read_images_zip(
        make_zip({f"{i}.png": png for i in range(4)}), ImportLimits(images_zip_max_entries=3)
    )
    assert many.images == {} and codes(many) == [IssueCode.ZIP_TOO_LARGE]

    total = read_images_zip(
        make_zip({f"{i}.png": png for i in range(4)}),
        ImportLimits(images_max_total_bytes=len(png) * 2 + 1),
    )
    assert len(total.images) == 2 and codes(total) == [IssueCode.ZIP_TOO_LARGE]


def test_mac_metadata_is_skipped_and_garbage_is_not_a_zip() -> None:
    result = read_images_zip(
        make_zip({"__MACOSX/._a.png": b"junk", "._b.png": b"junk", "a.png": image_bytes("PNG")}),
        LIMITS,
    )
    assert result.issues == [] and list(result.images) == ["a.png"]
    assert codes(read_images_zip(b"not a zip", LIMITS)) == [IssueCode.ZIP_INVALID]
    assert codes(read_images_zip(b"x" * 11, ImportLimits(images_zip_max_bytes=10))) == [
        IssueCode.ZIP_TOO_LARGE
    ]
