"""Pure bitmap artwork shared by the active AI-control indicator.

The indicator is only a bright blue line frame around each screen plus a
blue glow around the cursor (and a brief blue ring where a click lands).
There is no on-screen text: no "AI is controlling this computer" banner and
no label on the cursor.
"""

import math

from PIL import Image, ImageDraw

from windows_mcp.desktop.overlay_bitmap import premultiplied_bgra

_BORDER = 56
# Solid bright-blue line at the very edge, fading into a soft glow inward.
_LINE = 4
_CURSOR_SIZE = 88
_RIPPLE_SIZE = 96
_RIPPLE_FRAMES = 9
_BREATH_PERIOD_SECONDS = 3.0
_BREATH_MIN_ALPHA = 140


def _breath_opacity(elapsed: float) -> int:
    """Start bright and cycle smoothly while keeping the control cue visible."""
    strength = (1 + math.cos(2 * math.pi * elapsed / _BREATH_PERIOD_SECONDS)) / 2
    return round(_BREATH_MIN_ALPHA + (255 - _BREATH_MIN_ALPHA) * strength)


def _glow_alpha(depth: int, extent: int = _BORDER) -> int:
    """Solid line at the edge, then fade continuously to transparency inward."""
    if depth < _LINE:
        return 255
    if depth >= extent - 1:
        return 0
    return round(240 * (1 - depth / (extent - 1)) ** 1.4)


def _edge_bitmap(width: int, height: int, side: str, color: tuple[int, int, int]) -> bytes:
    """Pre-render the blue line frame, joining corners at one strength."""
    image = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(image)
    extent = min(_BORDER, height if side in ("top", "bottom") else width)
    corner_width = min(extent, width // 2)
    for depth in range(extent):
        alpha = _glow_alpha(depth, extent)
        if side in ("top", "bottom"):
            y = depth if side == "top" else height - 1 - depth
            draw.line((0, y, width - 1, y), fill=(*color, alpha))
            # The side strips start below/above these corner squares. Use the
            # nearest screen edge as the depth, matching the straight strips
            # without blending two windows or drawing a diagonal bright seam.
            for side_depth in range(corner_width):
                corner_alpha = _glow_alpha(min(depth, side_depth), extent)
                draw.point((side_depth, y), fill=(*color, corner_alpha))
                draw.point((width - 1 - side_depth, y), fill=(*color, corner_alpha))
        elif side == "left":
            draw.line((depth, 0, depth, height - 1), fill=(*color, alpha))
        else:
            x = width - 1 - depth
            draw.line((x, 0, x, height - 1), fill=(*color, alpha))
    return premultiplied_bgra(image, 1.0)


def _cursor_bitmap(color: tuple[int, int, int]) -> bytes:
    """Build a broad blue cursor aura with no label or sharp contour."""
    half = (_CURSOR_SIZE - 1) / 2
    pixels = []
    for y in range(_CURSOR_SIZE):
        for x in range(_CURSOR_SIZE):
            radius = math.hypot(x - half, y - half)
            clear_center = 1 - math.exp(-0.5 * (max(0.0, radius - 1) / 5) ** 2)
            outer_glow = math.exp(-0.5 * (radius / 20) ** 2)
            edge_fade = min(1.0, max(0.0, (half - radius) / 8))
            alpha = round(230 * clear_center * outer_glow * edge_fade)
            pixels.append((*color, alpha))
    image = Image.new("RGBA", (_CURSOR_SIZE, _CURSOR_SIZE))
    image.putdata(pixels)
    return premultiplied_bgra(image, 1.0)


def _ripple_frames(color: tuple[int, int, int]) -> list[bytes]:
    """Render an expanding, fading ring that marks where AI clicked."""
    scale = 4  # Supersample so the thin ring stays smooth after downsizing.
    size = _RIPPLE_SIZE * scale
    frames = []
    for index in range(_RIPPLE_FRAMES):
        progress = (index + 1) / _RIPPLE_FRAMES
        radius = (6 + progress * (_RIPPLE_SIZE / 2 - 9)) * scale
        image = Image.new("RGBA", (size, size), (*color, 0))
        ImageDraw.Draw(image).ellipse(
            (size / 2 - radius, size / 2 - radius, size / 2 + radius, size / 2 + radius),
            outline=(*color, round(240 * (1 - progress) ** 0.7)),
            width=3 * scale,
        )
        image = image.resize((_RIPPLE_SIZE, _RIPPLE_SIZE), Image.Resampling.LANCZOS)
        frames.append(premultiplied_bgra(image, 1.0))
    return frames
