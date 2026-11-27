"""Convert a local image to the exact monochrome frame shown in the editor."""

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

import main as backend


def load_image(path):
    with Image.open(path) as source:
        source = ImageOps.exif_transpose(source).convert("RGBA")
        background = Image.new("RGBA", source.size, "white")
        return Image.alpha_composite(background, source).convert("RGB")


def image_frame(source, fit="crop", conversion="dither", threshold=128, *, brightness=100,
                contrast=100, gamma=100, sharpness=0, rotation=0, crop_x=50, crop_y=50,
                invert=False):
    if rotation not in (0, 90, 180, 270):
        raise ValueError("旋转角度应为 0、90、180 或 270。")
    for value, lower, upper in ((brightness, 25, 200), (contrast, 25, 250), (gamma, 30, 250),
                                 (sharpness, 0, 200), (crop_x, 0, 100), (crop_y, 0, 100)):
        if type(value) is not int or not lower <= value <= upper:
            raise ValueError("图片调整参数超出范围。")
    source = source.rotate(-rotation, expand=True)
    size = (backend.WIDTH, backend.HEIGHT)
    content_box = None
    if fit == "crop":
        image = ImageOps.fit(source, size, method=Image.Resampling.LANCZOS,
                            centering=(crop_x / 100, crop_y / 100))
    elif fit == "contain":
        scaled = ImageOps.contain(source, size, method=Image.Resampling.LANCZOS)
        image = Image.new("RGB", size, "white")
        left, top = (size[0] - scaled.width) // 2, (size[1] - scaled.height) // 2
        image.paste(scaled, (left, top))
        content_box = (left, top, left + scaled.width, top + scaled.height)
    else:
        raise ValueError("不支持的图片适配方式。")
    gray = image.convert("L")
    gray = ImageEnhance.Brightness(gray).enhance(brightness / 100)
    gray = ImageEnhance.Contrast(gray).enhance(contrast / 100)
    if gamma != 100:
        gray = gray.point([round(255 * (value / 255) ** (100 / gamma)) for value in range(256)])
    if sharpness:
        gray = gray.filter(ImageFilter.UnsharpMask(radius=1.2, percent=sharpness, threshold=3))
    if invert:
        gray = ImageOps.invert(gray)
    if content_box:
        padded = Image.new("L", size, 255)
        padded.paste(gray.crop(content_box), content_box)
        gray = padded
    if conversion == "dither":
        monochrome = gray.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
    elif conversion == "threshold" and type(threshold) is int and 1 <= threshold <= 255:
        monochrome = gray.point(lambda value: 255 if value >= threshold else 0, "1")
    else:
        raise ValueError("不支持的黑白转换参数。")
    return backend.encode_image(monochrome)
