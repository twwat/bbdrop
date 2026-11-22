"""FileJoker's picture captcha ("xcaptcha"): reading the challenge script.

The script at ``/xcaptcha/api.js`` lists eight pictures, each with a ``val``,
shows one example picture, and builds the answer as
``text: '<challenge_id>_' + answer.join('-')``.
"""

import re
from dataclasses import dataclass
from typing import Optional

_PICTURE_RE = re.compile(r'url:\s*"([^"]+)"\s*,\s*val:\s*"([0-9a-f]+)"')
_EXAMPLE_RE = re.compile(r"example_pic[^;]*?src:\s*[\"']([^\"']+)[\"']", re.DOTALL)
_ID_RE = re.compile(r"text:\s*'([0-9a-f]+)_'")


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
