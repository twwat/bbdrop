"""FileJoker's picture captcha ("xcaptcha"): reading and solving the challenge.

The script at ``/xcaptcha/api.js`` lists the pictures (8 or 12 in practice),
each with a ``val``, shows one example picture, and builds the answer as
``text: '<challenge_id>_' + answer.join('-')``.

The challenge asks for every picture whose shape has the same number of sides
as the example's shape. A circle counts as 0. The pictures are small, flat-
coloured and not anti-aliased, so the shape is told apart from the background
by colour and its sides are counted from the outline alone (Pillow and the
standard library only).
"""

import io
import math
import re
from dataclasses import dataclass
from typing import Optional, Sequence

from PIL import Image

_PICTURE_RE = re.compile(r'url:\s*"([^"]+)"\s*,\s*val:\s*"([0-9a-f]+)"')
_EXAMPLE_RE = re.compile(r"example_pic[^;]*?src:\s*[\"']([^\"']+)[\"']", re.DOTALL)
_ID_RE = re.compile(r"text:\s*'([0-9a-f]+)_'")

# Pictures outside this size range are not a captcha shape we know how to read.
MIN_SIZE = 20
MAX_SIZE = 100
# Colour that transparent pixels are composited over before comparing colours.
_COMPOSITE_BACKGROUND = (255, 255, 255, 255)
# Summed RGB difference from the background above which a pixel is "shape".
# Real pictures are two flat colours, so any clear gap works; the closest
# tested pair (R differs by 40) has to stay above it.
MASK_THRESHOLD = 24
# A shape smaller than this is a speck, not a captcha picture.
MIN_MASK_PIXELS = 30

# Radial profile (distance from centroid to edge, as a fraction of its mean):
# a spread (tallest minus lowest) at or below this is a circle. Pixel noise puts
# real and drawn circles at 0.055 at most; the flattest hexagon seen is 0.135.
CIRCLE_MAX = 0.08
# A spread at or above this is a polygon; in between the shape is undecidable.
POLYGON_MIN = 0.10
# The winning harmonic must beat the runner-up by this factor, so a shape that
# is not a clean polygon is refused instead of guessed. Saved pictures score
# 2.1 or more; a hexagon of radius 8 drawn at a bad angle can fall to 1.4.
HARMONIC_MARGIN = 1.5

_MIN_SIDES = 3
_MAX_SIDES = 8
# Counts above this are ranked (so 7 and 8 can win over a smaller count) but
# never returned.
_MAX_ANSWER_SIDES = 6
_ANGLE_BINS = 180
# Fewest occupied angle bins for a profile to mean anything (a tiny shape has
# only about 40 edge pixels, so most of the 180 bins are empty and interpolated).
_MIN_KNOWN_BINS = 16


@dataclass(frozen=True)
class Challenge:
    """One captcha challenge, exactly as the script describes it."""

    challenge_id: str
    example_url: str
    # (url, val) pairs in script order; URLs are kept as written in the script.
    pictures: tuple[tuple[str, str], ...]


def parse_challenge(js: str) -> Optional[Challenge]:
    """Read a challenge from ``api.js``.

    Returns None unless the id, the example picture and at least one picture
    are all found, so a changed script is noticed rather than half-read.
    """
    id_match = _ID_RE.search(js)
    example_match = _EXAMPLE_RE.search(js)
    pictures = tuple(_PICTURE_RE.findall(js))
    if not (id_match and example_match and pictures):
        return None
    return Challenge(
        challenge_id=id_match.group(1),
        example_url=example_match.group(1),
        pictures=pictures,
    )


def _load_boundary(png: bytes):
    """Return ``(mask_pixels, boundary_points)`` of the shape, or None.

    ``mask_pixels`` is a list of (x, y) for every shape pixel, ``boundary_points``
    those with a 4-neighbour outside the shape, leaving out the picture's outer
    rows and columns because a shape clipped by the picture edge has no side
    there.
    """
    try:
        image = Image.open(io.BytesIO(png))
        width, height = image.size  # read from the header, before decoding
        if not (MIN_SIZE <= width <= MAX_SIZE and MIN_SIZE <= height <= MAX_SIZE):
            return None
        image.load()
    except Exception:
        return None
    rgba = image.convert("RGBA")
    flat = Image.alpha_composite(Image.new("RGBA", rgba.size, _COMPOSITE_BACKGROUND), rgba)
    data = flat.convert("RGB").tobytes()

    def pixel(x: int, y: int) -> tuple[int, int, int]:
        i = (y * width + x) * 3
        return data[i], data[i + 1], data[i + 2]

    border = [pixel(x, 0) for x in range(width)] + [pixel(x, height - 1) for x in range(width)]
    border += [pixel(0, y) for y in range(1, height - 1)]
    border += [pixel(width - 1, y) for y in range(1, height - 1)]
    background = max(set(border), key=border.count)
    br, bg, bb = background

    inside = [False] * (width * height)
    for y in range(height):
        for x in range(width):
            r, g, b = pixel(x, y)
            if abs(r - br) + abs(g - bg) + abs(b - bb) > MASK_THRESHOLD:
                inside[y * width + x] = True
    mask = [(i % width, i // width) for i, on in enumerate(inside) if on]
    if len(mask) < MIN_MASK_PIXELS:
        return None

    boundary = []
    for x, y in mask:
        if x in (0, width - 1) or y in (0, height - 1):
            continue
        i = y * width + x
        if not (inside[i - 1] and inside[i + 1] and inside[i - width] and inside[i + width]):
            boundary.append((x, y))
    if len(boundary) < 3:
        return None
    return mask, boundary


def _radial_profile(mask, boundary) -> list[float]:
    """Edge distance from the centroid in each 2 degree bin, smoothed, mean 1."""
    cx = sum(x for x, _ in mask) / len(mask)
    cy = sum(y for _, y in mask) / len(mask)
    bins: list[Optional[float]] = [None] * _ANGLE_BINS
    for x, y in boundary:
        dx, dy = x - cx, y - cy
        index = int((math.atan2(dy, dx) % (2 * math.pi)) / (2 * math.pi) * _ANGLE_BINS)
        radius = math.hypot(dx, dy)
        if bins[index] is None or radius > bins[index]:
            bins[index] = radius
    known = [i for i, v in enumerate(bins) if v is not None]
    if len(known) < _MIN_KNOWN_BINS:
        return []
    filled = list(bins)
    for i in range(_ANGLE_BINS):
        if filled[i] is not None:
            continue
        lo = next(d for d in range(1, _ANGLE_BINS) if bins[(i - d) % _ANGLE_BINS] is not None)
        hi = next(d for d in range(1, _ANGLE_BINS) if bins[(i + d) % _ANGLE_BINS] is not None)
        a, b = bins[(i - lo) % _ANGLE_BINS], bins[(i + hi) % _ANGLE_BINS]
        filled[i] = a + (b - a) * lo / (lo + hi)
    half = 2
    smooth = [
        sum(filled[(i + d) % _ANGLE_BINS] for d in range(-half, half + 1)) / (2 * half + 1)
        for i in range(_ANGLE_BINS)
    ]
    mean = sum(smooth) / len(smooth)
    return [v / mean for v in smooth]


def _harmonics(profile) -> dict[int, float]:
    """Size of the k-th harmonic of the profile for k from 3 to 8.

    A k-sided shape bulges k times per turn, so its k-th harmonic stands out.
    """
    out = {}
    n = len(profile)
    for k in range(_MIN_SIDES, _MAX_SIDES + 1):
        re_ = sum(v * math.cos(2 * math.pi * k * i / n) for i, v in enumerate(profile))
        im_ = sum(v * math.sin(2 * math.pi * k * i / n) for i, v in enumerate(profile))
        out[k] = math.hypot(re_, im_) / n
    return out


def count_sides(png: bytes) -> Optional[int]:
    """Count the sides of the shape in a captcha picture.

    Returns 0 for a circle, 3 to 6 for a polygon, and None when the picture is
    not a size we read, has no shape, the shape is not clearly either, or its
    outline reads as 7 or 8 sides. 7 and 8 are ranked only so that they can
    outvote the smaller counts; a regular octagon is too close to a circle or
    a square to answer, and a wrong answer is worse than none.
    """
    loaded = _load_boundary(png)
    if loaded is None:
        return None
    profile = _radial_profile(*loaded)
    if not profile:
        return None
    spread = max(profile) - min(profile)
    if spread <= CIRCLE_MAX:
        return 0
    if spread < POLYGON_MIN:
        return None
    ranked = sorted(_harmonics(profile).items(), key=lambda item: item[1], reverse=True)
    (sides, best), (_other, runner_up) = ranked[0], ranked[1]
    if best < runner_up * HARMONIC_MARGIN:
        return None
    if sides > _MAX_ANSWER_SIDES:
        return None
    return sides


def solve(example_png: bytes, pictures: Sequence[tuple[bytes, str]]) -> list[str]:
    """Return the vals of the pictures with as many sides as the example, in order.

    Returns an empty list when the example or any picture cannot be counted, or
    when nothing matches: a part answer would only be a wrong answer.
    """
    wanted = count_sides(example_png)
    if wanted is None:
        return []
    matches = []
    for png, val in pictures:
        sides = count_sides(png)
        if sides is None:
            return []
        if sides == wanted:
            matches.append(val)
    return matches
