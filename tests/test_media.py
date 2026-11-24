from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr

from app.core.errors import APIError
from app.models import MediaAsset
from app.services import media


def image_bytes(format="PNG", mode="RGB", size=(320, 240)):
    output = BytesIO()
    Image.new(mode, size, "red").save(output, format=format)
    return output.getvalue()


@pytest.mark.parametrize(
    "format,mode", [("JPEG", "RGB"), ("PNG", "RGBA"), ("GIF", "P"), ("WEBP", "RGB")]
)
def test_prepares_supported_formats_as_widescreen_webp(format, mode):
    result = media.prepare_image(image_bytes(format, mode))
    with Image.open(BytesIO(result)) as image:
        assert image.format == "WEBP"
        assert image.size == (1600, 900)


def test_crop_keeps_center_without_stretching():
    source = Image.new("RGB", (1600, 1600), "blue")
    source.paste("red", (0, 350, 1600, 1250))
    output = BytesIO()
    source.save(output, format="PNG")
    with Image.open(BytesIO(media.prepare_image(output.getvalue()))) as image:
        for point in [(800, 0), (800, 450), (800, 899)]:
            red, green, blue = image.getpixel(point)
            assert red > 240 and green < 15 and blue < 15


def test_transparency_is_preserved():
    output = BytesIO()
    Image.new("RGBA", (160, 90), (255, 0, 0, 0)).save(output, format="PNG")
    with Image.open(BytesIO(media.prepare_image(output.getvalue()))) as image:
        assert image.getpixel((800, 450))[3] == 0


def test_exif_orientation_is_applied_and_metadata_removed():
    source = Image.new("RGB", (900, 1600), "red")
    source.paste("blue", (0, 800, 900, 1600))
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90 degrees clockwise for display.
    exif[315] = "Private author"
    output = BytesIO()
    source.save(output, format="JPEG", exif=exif)
    with Image.open(BytesIO(media.prepare_image(output.getvalue()))) as image:
        assert image.getpixel((100, 450))[2] > 240
        assert image.getpixel((1500, 450))[0] > 240
        assert not image.getexif()


def test_animated_images_use_first_frame():
    output = BytesIO()
    first = Image.new("RGB", (160, 90), "red")
    second = Image.new("RGB", (160, 90), "blue")
    first.save(output, format="GIF", save_all=True, append_images=[second], duration=100)
    with Image.open(BytesIO(media.prepare_image(output.getvalue()))) as image:
        assert image.n_frames == 1
        assert image.getpixel((800, 450))[0] > 240


@pytest.mark.parametrize("data", [b"GIF89a", b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"])
async def test_corrupt_images_never_reach_storage(settings, monkeypatch, data):
    cloud = AsyncMock()
    monkeypatch.setattr(media, "cloud_request", cloud)
    session = session_for(None)
    with pytest.raises(APIError) as error:
        await media.upload_image(session, SimpleNamespace(id=uuid4()), data, configured(settings))
    assert error.value.code == "invalid_image"
    session.add.assert_not_called()
    cloud.assert_not_awaited()


def test_oversized_pixel_dimensions_are_rejected(monkeypatch):
    monkeypatch.setattr(media, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(APIError) as error:
        media.prepare_image(image_bytes())
    assert error.value.code == "invalid_image"


def configured(settings):
    settings.cloudinary_cloud_name = "test-cloud"
    settings.cloudinary_api_key = "test-key"
    settings.cloudinary_api_secret = SecretStr("test-secret")
    return settings


def session_for(asset, references=()):
    rows = MagicMock()
    rows.__aiter__.return_value = references
    rows.close = AsyncMock()
    return SimpleNamespace(
        stream=AsyncMock(return_value=rows),
        commit=AsyncMock(),
        rollback=AsyncMock(),
        add=Mock(),
        execute=AsyncMock(return_value=references),
        scalars=AsyncMock(return_value=[asset]),
        scalar=AsyncMock(side_effect=[asset, None]),
    )


def asset_record():
    return MediaAsset(
        public_id="blog_uploads/example",
        secure_url="https://res.cloudinary.com/test/image/upload/example.png",
        unused_since=datetime.now(UTC) - timedelta(days=2),
        deleted=False,
        deletion_pending=False,
    )


@pytest.mark.parametrize(
    "data,expected",
    [
        (b"\x89PNG\r\n\x1a\n", "png"),
        (b"\xff\xd8\xff", "jpg"),
        (b"GIF89a", "gif"),
        (b"RIFF0000WEBP", "webp"),
    ],
)
def test_supported_images(data, expected):
    assert media.image_type(data) == expected


def test_svg_and_arbitrary_files_rejected():
    for data in [b"<svg></svg>", b"hello", b"RIFF0000WAVE"]:
        with pytest.raises(APIError):
            media.image_type(data)


def test_extracts_featured_and_inline_images_with_entities():
    assert media.content_urls(
        '<img src="https://a.test/i?a=1&amp;b=2"><img src="/second"/>', "/featured"
    ) == {"https://a.test/i?a=1&b=2", "/second", "/featured"}


async def test_missing_configuration_is_explicit(settings):
    settings.cloudinary_cloud_name = None
    with pytest.raises(APIError) as error:
        await media.upload_image(
            session_for(None), SimpleNamespace(id=uuid4()), b"GIF89a", settings
        )
    assert error.value.code == "media_not_configured"


async def test_upload_records_asset_before_cloudinary_and_returns_url(settings, monkeypatch):
    session = session_for(None)
    cloud = AsyncMock(
        return_value={
            "resource_type": "image",
            "secure_url": "https://res.cloudinary.com/test/image.png",
        }
    )
    monkeypatch.setattr(media, "cloud_request", cloud)
    result = await media.upload_image(
        session, SimpleNamespace(id=uuid4()), image_bytes(), configured(settings)
    )
    assert result.secure_url == "https://res.cloudinary.com/test/image.png"
    assert result.public_id.startswith("blog_uploads/")
    assert session.commit.await_count == 2
    assert result.unused_since is not None
    assert cloud.call_args.args[2]["allowed_formats"] == "webp"
    filename, payload, content_type = cloud.call_args.args[3]["file"]
    assert filename == "image.webp"
    assert content_type == "image/webp"
    with Image.open(BytesIO(payload)) as image:
        assert image.format == "WEBP"
        assert image.size == (1600, 900)


async def test_oversize_image_never_reaches_cloudinary(settings, monkeypatch):
    settings = configured(settings)
    settings.cloudinary_max_image_bytes = 1024
    cloud = AsyncMock()
    monkeypatch.setattr(media, "cloud_request", cloud)
    with pytest.raises(APIError) as error:
        await media.upload_image(
            session_for(None), SimpleNamespace(id=uuid4()), b"GIF89a" + b"x" * 1024, settings
        )
    assert error.value.status == 413
    cloud.assert_not_awaited()


async def test_ten_mib_image_is_converted_and_uploaded(settings, monkeypatch):
    settings = configured(settings)
    assert settings.cloudinary_max_image_bytes == settings.max_body_bytes == 10 * 1024 * 1024
    cloud = AsyncMock(
        return_value={"resource_type": "image", "secure_url": "https://test/image.webp"}
    )
    monkeypatch.setattr(media, "cloud_request", cloud)
    original = image_bytes()
    data = original + b"\0" * (10 * 1024 * 1024 - len(original))
    await media.upload_image(session_for(None), SimpleNamespace(id=uuid4()), data, settings)
    assert len(cloud.call_args.args[3]["file"][1]) < len(data)


async def test_above_ten_mib_is_rejected_before_conversion(settings, monkeypatch):
    cloud = AsyncMock()
    prepare = Mock()
    monkeypatch.setattr(media, "cloud_request", cloud)
    monkeypatch.setattr(media, "prepare_image", prepare)
    with pytest.raises(APIError) as error:
        await media.upload_image(
            session_for(None),
            SimpleNamespace(id=uuid4()),
            b"x" * (10 * 1024 * 1024 + 1),
            configured(settings),
        )
    assert error.value.status == 413
    prepare.assert_not_called()
    cloud.assert_not_awaited()


async def test_request_body_limit_allows_ten_mib(client):
    # An allowed body reaches route authentication; an oversized one stops in middleware.
    response = await client.post("/api/v1/media/images", content=b"x" * (10 * 1024 * 1024))
    assert response.status_code == 401
    response = await client.post("/api/v1/media/images", content=b"x" * (10 * 1024 * 1024 + 1))
    assert response.status_code == 413


async def test_shared_saved_image_is_retained(settings, monkeypatch):
    asset = asset_record()
    session = session_for(asset, [(f'<img src="{asset.secure_url}">', None)])
    monkeypatch.setattr(media, "advisory_lock", AsyncMock())
    cloud = AsyncMock()
    monkeypatch.setattr(media, "cloud_request", cloud)
    assert await media.cleanup_media(session, configured(settings)) == 0
    assert asset.unused_since is None
    cloud.assert_not_awaited()


async def test_saved_removal_starts_grace_period():
    asset = asset_record()
    asset.unused_since = None
    await media.reconcile_media(session_for(asset), {asset.secure_url})
    assert asset.unused_since >= datetime.now(UTC) - timedelta(seconds=1)


async def test_failed_deletion_stays_retryable_and_blocks_stale_save(settings, monkeypatch):
    asset = asset_record()
    session = session_for(asset)
    monkeypatch.setattr(media, "advisory_lock", AsyncMock())
    cloud = AsyncMock(side_effect=APIError(503, "unavailable", "Try again"))
    monkeypatch.setattr(media, "cloud_request", cloud)
    with pytest.raises(APIError):
        await media.cleanup_media(session, configured(settings))
    assert asset.deletion_pending and not asset.deleted
    with pytest.raises(APIError) as error:
        await media.reconcile_media(
            session_for(asset, [("", asset.secure_url)]), {asset.secure_url}
        )
    assert error.value.code == "image_deleted"
    cloud.side_effect = None
    cloud.return_value = {"result": "not found"}
    assert await media.cleanup_media(session_for(asset), settings) == 1
    assert asset.deleted
    assert cloud.call_args.args[2]["invalidate"] == "true"


async def test_media_routes_require_authentication(client: httpx.AsyncClient):
    assert (await client.post("/api/v1/media/images", content=b"GIF89a")).status_code == 401
    assert (await client.post("/api/v1/media/cleanup")).status_code == 401
