"""Page annotation using Pillow."""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageDraw, ImageFont


def annotate_image(image_bytes: bytes, marks: list[tuple[int, list]]) -> bytes:
    with Image.open(BytesIO(image_bytes)) as opened:
        image = opened.convert("RGB")
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    overlay_draw = ImageDraw.Draw(overlay)
    font = ImageFont.load_default()
    width, height = image.size
    for sequence, groups in marks:
        for box in groups:
            if not isinstance(box, (list, tuple)) or len(box) != 4:
                continue
            x0, y0, x1, y1 = (int(float(value)) for value in box)
            x0 = max(0, min(x0, width - 1))
            x1 = max(x0 + 1, min(x1, width - 1))
            y0 = max(0, min(y0, height - 1))
            y1 = max(y0 + 1, min(y1, height - 1))
            overlay_draw.rectangle(
                (x0, y0, x1, y1),
                fill=(220, 32, 32, 40),
                outline=(220, 32, 32, 230),
                width=5,
            )
    image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(image)
    for sequence, groups in marks:
        for box in groups:
            if not isinstance(box, (list, tuple)) or len(box) != 4:
                continue
            x0, y0, _, _ = (int(float(value)) for value in box)
            x0 = max(0, min(x0, width - 1))
            y0 = max(0, min(y0, height - 1))
            radius = 14
            cx = max(radius, min(x0, width - radius))
            cy = max(radius, min(y0, height - radius))
            draw.ellipse(
                (cx - radius, cy - radius, cx + radius, cy + radius),
                fill=(220, 32, 32),
            )
            label = str(sequence)
            bounds = draw.textbbox((0, 0), label, font=font)
            text_width = bounds[2] - bounds[0]
            text_height = bounds[3] - bounds[1]
            draw.text(
                (cx - text_width / 2, cy - text_height / 2 - bounds[1]),
                label,
                fill="white",
                font=font,
            )
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
