"""Synthetic pictures: the same 'frame' rendered at different resolutions behaves like the
thumbnails Telegram makes for 360p / 480p / 720p / 1080p uploads of one video."""
import io
import random

from PIL import Image, ImageDraw, ImageFilter


def frame(seed: int, w: int = 1920, h: int = 1080) -> Image.Image:
    rnd = random.Random(seed)
    im = Image.new("RGB", (w, h), tuple(rnd.randrange(256) for _ in range(3)))
    d = ImageDraw.Draw(im)
    for _ in range(25):
        x0, y0 = rnd.randrange(w), rnd.randrange(h)
        x1, y1 = x0 + rnd.randrange(w // 8, w // 2), y0 + rnd.randrange(h // 8, h // 2)
        color = tuple(rnd.randrange(256) for _ in range(3))
        (d.ellipse if rnd.random() < 0.5 else d.rectangle)([x0, y0, x1, y1], fill=color)
    return im.filter(ImageFilter.GaussianBlur(radius=w / 400))


def thumb_bytes(im: Image.Image, src_res: int, box: int = 320, quality: int = 80) -> bytes:
    """Downscale to the 'video resolution', then make a Telegram-like thumbnail of it."""
    w, h = im.size
    scale = src_res / min(w, h)
    video = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.BILINEAR)
    video.thumbnail((box, box))
    buf = io.BytesIO()
    video.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def flat_bytes(color=(0, 0, 0), size=(320, 180)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG", quality=80)
    return buf.getvalue()
