# -*- coding: utf-8 -*-
"""Генерирует иконку приложения assets/funpay.ico (запускается вручную или build_exe.bat)."""
import os

from PIL import Image, ImageDraw, ImageFont


def build_icon(output_path: str) -> None:
    size = 256
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((10, 10, size - 10, size - 10), radius=52, fill="#1f6aa5")

    font = None
    for candidate in ("arialbd.ttf", "C:/Windows/Fonts/arialbd.ttf"):
        try:
            font = ImageFont.truetype(candidate, 148)
            break
        except OSError:
            continue
    if font is None:
        font = ImageFont.load_default()

    text = "F"
    bbox = draw.textbbox((0, 0), text, font=font)
    x = (size - (bbox[2] - bbox[0])) / 2 - bbox[0]
    y = (size - (bbox[3] - bbox[1])) / 2 - bbox[1]
    draw.text((x, y), text, fill="white", font=font)

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    image.save(output_path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32),
                                                 (48, 48), (64, 64), (128, 128), (256, 256)])


if __name__ == "__main__":
    project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    build_icon(os.path.join(project_dir, "assets", "funpay.ico"))
    print("Создано: assets/funpay.ico")
