"""
Prepares image attachments for the model. JPEG, PNG, GIF and WebP within the limits pass unchanged, everything
else is scaled down and re-encoded.
"""

import io
import math

from PIL import Image, ImageOps, UnidentifiedImageError

# Pillow format -> format of the image content, the formats the Claude API reads
MODEL_FORMATS = {'PNG': 'png', 'JPEG': 'jpeg', 'GIF': 'gif', 'WEBP': 'webp'}
# The API scales larger images down anyway (long edge 2576 px, 4784 visual tokens of 28x28 px), and the image is
# resent with every turn of the conversation
MAX_EDGE = 2576
MAX_PIXELS = 4784 * 28 * 28
# 5 MB after base64 (which adds a third) is the per image limit of Amazon Bedrock, the Claude API allows 10 MB
MAX_BYTES = 3_750_000
JPEG_QUALITIES = (85, 70, 50)


class ImageError(Exception):
    pass


def prepare(data):
    """
    Returns (bytes, format, info) for an image the model can read, info holds the size and, if the image was
    changed, its original size and format.
    """
    try:
        image = Image.open(io.BytesIO(data))
        width, height = image.size
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as e:
        raise ImageError(f'not a readable image ({e.__class__.__name__})') from e

    original_format = image.format
    scale = min(1.0, MAX_EDGE / max(width, height), math.sqrt(MAX_PIXELS / (width * height)))

    if original_format in MODEL_FORMATS and scale == 1.0 and len(data) <= MAX_BYTES:
        return data, MODEL_FORMATS[original_format], {'width': width, 'height': height}

    try:
        result, fmt, size = _convert(image, scale)
    except (Image.DecompressionBombError, OSError, ValueError) as e:
        raise ImageError(f'could not convert the image ({e.__class__.__name__}: {e})') from e

    info = {'width': size[0], 'height': size[1], 'original': f'{original_format} {width}x{height}'}
    return result, fmt, info


def _convert(image, scale):
    photo = image.format == 'JPEG' or image.mode == 'CMYK'
    # Animations: the model only sees the first frame anyway
    image.seek(0)
    # Photos from phones are stored sideways with an EXIF orientation
    image = ImageOps.exif_transpose(image)
    image = image.convert('RGBA' if _has_alpha(image) else 'RGB')

    if scale < 1.0:
        size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        image = image.resize(size, Image.Resampling.LANCZOS)

    if not photo:
        # Screenshots stay lossless as long as they fit
        data = _encode(image, 'PNG', optimize=True)

        if len(data) <= MAX_BYTES:
            return data, 'png', image.size

    if image.mode == 'RGBA':
        flat = Image.new('RGB', image.size, 'white')
        flat.paste(image, mask=image.getchannel('A'))
        image = flat

    for quality in JPEG_QUALITIES:
        data = _encode(image, 'JPEG', quality=quality, optimize=True)

        if len(data) <= MAX_BYTES:
            return data, 'jpeg', image.size

    raise ValueError(f'still larger than {MAX_BYTES} bytes as JPEG')


def _has_alpha(image):
    return image.mode in ('RGBA', 'LA', 'PA') or 'transparency' in image.info


def _encode(image, fmt, **options):
    buffer = io.BytesIO()
    image.save(buffer, fmt, **options)
    return buffer.getvalue()
