"""Reading FileJoker's picture captcha (xcaptcha) challenge script."""

import json
import re
from pathlib import Path

import pytest

from src.network.captcha.xcaptcha import Challenge, parse_challenge

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "xcaptcha"
CHALLENGE_DIRS = sorted(p for p in FIXTURES.iterdir() if p.is_dir())


def _script(challenge_dir: Path) -> str:
    return (challenge_dir / "api.js").read_text(encoding="utf-8")


def test_fixtures_exist():
    assert CHALLENGE_DIRS


@pytest.mark.parametrize("challenge_dir", CHALLENGE_DIRS, ids=lambda p: p.name)
def test_parse_every_saved_challenge(challenge_dir):
    challenge = parse_challenge(_script(challenge_dir))

    assert isinstance(challenge, Challenge)
    assert challenge.challenge_id == challenge_dir.name
    # FileJoker serves 8 or 12 pictures per challenge.
    assert len(challenge.pictures) in (8, 12)
    example_name = challenge.example_url.rsplit("/", 1)[1]
    assert (challenge_dir / example_name).is_file()
    assert challenge.example_url not in [url for url, _ in challenge.pictures]
    for url, _val in challenge.pictures:
        assert (challenge_dir / url.rsplit("/", 1)[1]).is_file()


def test_labels_match_saved_challenges():
    labels = json.loads((FIXTURES / "labels.json").read_text(encoding="utf-8"))

    assert sorted(labels) == [p.name for p in CHALLENGE_DIRS]
    for challenge_dir in CHALLENGE_DIRS:
        challenge = parse_challenge(_script(challenge_dir))
        label = labels[challenge_dir.name]
        vals = [val for _url, val in challenge.pictures]
        assert label["example_sides"] in (0, 3, 4, 5, 6)
        assert label["answer"], "every challenge has a matching picture"
        assert all(val in vals for val in label["answer"])
        # the answer is listed in script order
        assert label["answer"] == [val for val in vals if val in label["answer"]]


def test_parse_keeps_script_order():
    first = CHALLENGE_DIRS[0]
    js = _script(first)
    expected = re.findall(r'url:\s*"([^"]+)"\s*,\s*val:\s*"([0-9a-f]+)"', js)

    challenge = parse_challenge(js)

    assert challenge is not None
    assert list(challenge.pictures) == expected
    assert all(url.startswith("/xcaptcha/i/") for url, _ in challenge.pictures)


def test_parse_changed_script_is_none():
    js = _script(CHALLENGE_DIRS[0])
    no_id = re.sub(r"text:\s*'[0-9a-f]+_'", "text: 'x'", js)
    no_example = js.replace("example_pic", "example_img")

    assert no_id != js
    assert no_example != js
    assert parse_challenge("") is None
    assert parse_challenge(no_id) is None
    assert parse_challenge(no_example) is None
