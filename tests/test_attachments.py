import base64
import io
import json
import os

import pytest
from PIL import Image

from redmine_mcp import images


def _image(fmt, size=(40, 30), mode='RGB', color=(200, 30, 30), **options):
    buffer = io.BytesIO()
    Image.new(mode, size, color).save(buffer, fmt, **options)
    return buffer.getvalue()


def _noise(fmt, size, mode='RGB'):
    buffer = io.BytesIO()
    Image.frombytes(mode, size, os.urandom(size[0] * size[1] * len(mode))).save(buffer, fmt)
    return buffer.getvalue()


def _attachment(filename, content_type, data):
    return {
        'attachment': {
            'id': 5,
            'filename': filename,
            'filesize': len(data),
            'content_type': content_type,
            'content_url': f'https://redmine.test/attachments/download/5/{filename}',
        }
    }


def _shown(result):
    """
    Metadata and the decoded image of a get_attachment result with an image.
    """
    text, image = result.content
    assert image.type == 'image'
    return json.loads(text.text), image.mime_type, Image.open(io.BytesIO(base64.b64decode(image.data)))


def test_attachment_metadata_only(ro):
    ro.respond(_attachment('shot.png', 'image/png', b'x' * 10))

    result = ro.call('get_attachment', attachment_id=5)

    assert result['filename'] == 'shot.png'
    assert len(ro.requests) == 1


def test_small_image_is_returned_unchanged(ro):
    png = _image('PNG')
    ro.respond(_attachment('shot.png', 'image/png', png), png)

    result = ro.call_raw('get_attachment', attachment_id=5, include_content=True)

    meta, mime_type, _ = _shown(result)
    assert mime_type == 'image/png'
    assert base64.b64decode(result.content[1].data) == png
    assert meta['image'] == {'width': 40, 'height': 30}
    assert ro.requests[1][1] == 'https://redmine.test/attachments/download/5/shot.png'


def test_screenshot_uploaded_as_octet_stream(ro):
    jpeg = _image('JPEG')
    ro.respond(_attachment('foto.JPG', 'application/octet-stream', jpeg), jpeg)

    _, mime_type, _ = _shown(ro.call_raw('get_attachment', attachment_id=5, include_content=True))

    assert mime_type == 'image/jpeg'


def test_large_photo_is_scaled_down(ro):
    jpeg = _noise('JPEG', (4000, 3000))
    ro.respond(_attachment('photo.jpg', 'image/jpeg', jpeg), jpeg)

    meta, mime_type, image = _shown(ro.call_raw('get_attachment', attachment_id=5, include_content=True))

    assert mime_type == 'image/jpeg'
    assert image.size == (meta['image']['width'], meta['image']['height'])
    assert image.width * image.height <= images.MAX_PIXELS and max(image.size) <= images.MAX_EDGE
    assert image.width / image.height == pytest.approx(4 / 3, rel=0.01)
    assert meta['image']['original'] == 'JPEG 4000x3000'


def test_bmp_becomes_png(ro):
    bmp = _image('BMP')
    ro.respond(_attachment('scan.bmp', 'image/bmp', bmp), bmp)

    meta, mime_type, image = _shown(ro.call_raw('get_attachment', attachment_id=5, include_content=True))

    assert mime_type == 'image/png'
    assert image.size == (40, 30)
    assert meta['image']['original'] == 'BMP 40x30'


def test_broken_image_is_reported(ro):
    ro.respond(_attachment('shot.png', 'image/png', b'not a png'), b'not a png')

    result = ro.call('get_attachment', attachment_id=5, include_content=True)

    assert result['content_error'].startswith('Image cannot be shown: not a readable image')


def test_huge_image_is_not_downloaded(ro):
    ro.respond({'attachment': {'id': 5, 'filename': 'big.png', 'content_type': 'image/png', 'filesize': 30_000_000}})

    result = ro.call('get_attachment', attachment_id=5, include_content=True)

    assert result['content_error'] == 'Image is larger than 25 MB'
    assert len(ro.requests) == 1


def test_svg_is_returned_as_text(ro):
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
    ro.respond(_attachment('logo.svg', 'image/svg+xml', svg), svg)

    result = ro.call('get_attachment', attachment_id=5, include_content=True)

    assert result['content'] == svg.decode()


def test_other_binaries_are_refused(ro):
    ro.respond(_attachment('offer.pdf', 'application/pdf', b'%PDF'))

    result = ro.call('get_attachment', attachment_id=5, include_content=True)

    assert result['content_error'] == 'Content of application/pdf files is not returned'
    assert len(ro.requests) == 1


def test_get_attachment_has_no_output_schema(ro):
    import asyncio

    tool = next(t for t in asyncio.run(ro.mcp.list_tools()) if t.name == 'get_attachment')

    assert tool.output_schema is None


def test_noisy_screenshot_falls_back_to_jpeg():
    png = _noise('PNG', (2400, 1600), mode='RGBA')
    assert len(png) > images.MAX_BYTES

    data, fmt, info = images.prepare(png)

    assert fmt == 'jpeg' and len(data) <= images.MAX_BYTES
    assert Image.open(io.BytesIO(data)).mode == 'RGB'
    assert info['original'] == 'PNG 2400x1600'


def test_exif_orientation_is_applied():
    exif = Image.Exif()
    exif[0x0112] = 6  # rotated 90 degrees, as phones store portrait photos
    jpeg = _image('JPEG', size=(3000, 2000), exif=exif)

    data, fmt, info = images.prepare(jpeg)

    image = Image.open(io.BytesIO(data))
    assert image.height > image.width
    assert (info['width'], info['height']) == image.size


def test_animated_gif_passes_unchanged():
    buffer = io.BytesIO()
    frames = [Image.new('P', (20, 20), i) for i in range(3)]
    frames[0].save(buffer, 'GIF', save_all=True, append_images=frames[1:])
    gif = buffer.getvalue()

    data, fmt, _ = images.prepare(gif)

    assert (data, fmt) == (gif, 'gif')


def test_too_many_pixels_are_refused_before_decoding(monkeypatch):
    # A few KB of PNG, 56 megapixels once decoded
    png = _image('PNG', size=(8000, 7000), mode='1', color=0)
    assert len(png) < 100_000
    monkeypatch.setattr(Image.Image, 'load', lambda self: pytest.fail('decoded'))

    with pytest.raises(images.ImageError, match='8000x7000 px, more than 50 megapixels'):
        images.prepare(png)


@pytest.mark.parametrize('fmt', ['PNG', 'JPEG'])
def test_truncated_image_is_refused(fmt):
    data = _noise(fmt, (200, 150))

    with pytest.raises(images.ImageError, match='not a readable image'):
        images.prepare(data[: len(data) * 2 // 3])


@pytest.mark.parametrize('size', [(1937, 1937), (2577, 100), (4000, 3000), (3001, 1999), (100, 40_000)])
def test_target_size_stays_within_the_limits(size):
    width, height = images._target_size(*size)

    assert width * height <= images.MAX_PIXELS
    assert max(width, height) <= images.MAX_EDGE
    # Aspect ratio kept: rounding down takes less than a pixel off each side,
    # width * H - height * W = b * W - a * H with a, b in [0, 1)
    assert abs(width * size[1] - height * size[0]) < max(size)


def test_large_jpeg_is_decoded_at_reduced_size():
    jpeg = _image('JPEG', size=(6000, 4000), mode='L', color=128)

    data, fmt, info = images.prepare(jpeg)

    image = Image.open(io.BytesIO(data))
    assert (fmt, image.size) == ('jpeg', images._target_size(6000, 4000))
    assert (info['width'], info['height']) == image.size
