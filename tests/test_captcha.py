"""CAPTCHA reading: always exactly 6 characters, never a short guess typed in."""
import base64
import io
import json
import os
import random
import string

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from tender_scraper import captcha

ALNUM = captcha._ALNUM


def _probs(columns):
    """Build (T, 63) probabilities from a list of column symbols ('' = blank),
    each column 90% sure of its symbol."""
    p = np.full((len(columns), len(ALNUM) + 1), 0.1 / len(ALNUM))
    for t, sym in enumerate(columns):
        p[t, 0 if sym == "" else ALNUM.index(sym) + 1] = 0.9
    return p / p.sum(1, keepdims=True)


def _text(decoded):
    return "".join(ALNUM[i - 1] for i in decoded[0])


def test_decode_splits_a_merged_double_letter():
    # "ss" where the gap between the two s's is only a weak blank: greedy CTC
    # reads one long s run ("asbcd", 5 characters); forced to 6 it must
    # split the run at the gap.
    cols = ["", "a", "", "s", "s", "s", "", "b", "", "c", "", "d", ""]
    p = _probs(cols)
    p[4, 0], p[4, ALNUM.index("s") + 1] = 0.4, 0.5
    p[4] /= p[4].sum()
    assert captcha._decode_fixed(np.log(p), 5) is not None
    assert _text(captcha._decode_fixed(np.log(p), 6)) == "assbcd"


def test_decode_recovers_a_faint_character():
    # The 4th character is weaker than blank in its column, so greedy decoding
    # drops it; the 6-character decode brings back the most likely one.
    p = _probs(["", "A", "", "B", "", "C", "", "", "", "E", "", "F", ""])
    p[7, ALNUM.index("D") + 1] = 0.4
    p[7] /= p[7].sum()
    out = captcha._decode_fixed(np.log(p), 6)
    assert _text(out) == "ABCDEF"
    assert len(out[1]) == 6  # one column span per character


def test_decode_drops_an_extra_character():
    cols = ["", "A", "", "B", "", "C", "", "D", "", "E", "", "F", "", "G", ""]
    p = _probs(cols)
    p[13] = p[13] * 0 + 0.1 / len(ALNUM)
    p[13, ALNUM.index("G") + 1] = 0.5
    p[13, 0] = 0.4
    p[13] /= p[13].sum()
    assert _text(captcha._decode_fixed(np.log(p), 6)) == "ABCDEF"


def test_decode_too_narrow_image():
    assert captcha._decode_fixed(np.log(_probs(["a", "b"])), 6) is None


def _captcha_png(text, seed):
    """A rough stand-in for the portal captcha: grey text, coloured noise."""
    try:
        font = ImageFont.load_default(size=36)
    except TypeError:
        pytest.skip("Pillow too old for a scalable default font")
    rnd = random.Random(seed)
    img = Image.new("RGBA", (200, 60), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    x = 8
    for ch in text:
        draw.text((x, 10), ch, font=font, fill=(60, 60, 60, 255))
        x += 30
    for _ in range(60):
        dx, dy = rnd.randint(0, 197), rnd.randint(0, 57)
        draw.ellipse([dx, dy, dx + 2, dy + 2], fill=(rnd.randint(150, 255), 0, rnd.randint(0, 255), 255))
    draw.line([(0, rnd.randint(15, 45)), (200, rnd.randint(15, 45))], fill=(0, 200, 90, 255), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_read_captcha_always_six_characters():
    pytest.importorskip("ddddocr")
    if captcha._get_ddddocr() is None:
        pytest.skip("ddddocr model could not be loaded")
    rnd = random.Random(7)
    for seed in range(12):
        label = "".join(rnd.choices(string.ascii_letters + string.digits, k=6))
        guess = captcha._read_captcha(_captcha_png(label, seed))
        assert guess is not None and len(guess) == 6, (label, guess)
        assert guess.isalnum()


def test_best_guess_rejects_wrong_lengths():
    assert captcha._best_guess(["abcde", "abcde", "abcdefg"]) is None
    assert captcha._best_guess(["abcdef", "abcde", "abcdef", "abcdeg"]) == "abcdef"


def test_record_captcha_result_saves_samples(tmp_path, monkeypatch):
    monkeypatch.setattr(captcha, "SAVE_CAPTCHAS", True)
    monkeypatch.setattr(captcha, "CAPTCHA_DATASET_DIR", str(tmp_path))
    captcha._remember_attempt(b"png-bytes", "Ab12Cd")
    captcha.record_captcha_result(False)
    captcha.record_captcha_result(True)  # nothing pending any more: no file
    metas = [json.loads(p.read_text()) for p in tmp_path.glob("*.json")]
    assert len(metas) == 1
    assert metas[0]["guess"] == "Ab12Cd" and metas[0]["correct"] is False
    assert metas[0]["label"] is None
    assert (tmp_path / metas[0]["filename"]).read_bytes() == b"png-bytes"


def test_record_captcha_result_off_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(captcha, "SAVE_CAPTCHAS", False)
    monkeypatch.setattr(captcha, "CAPTCHA_DATASET_DIR", str(tmp_path))
    captcha._remember_attempt(b"png", "Ab12Cd")
    captcha.record_captcha_result(True)
    assert not list(tmp_path.iterdir())


@pytest.fixture()
def page(monkeypatch):
    sync_api = pytest.importorskip("playwright.sync_api")
    path = os.getenv("PW_CHROMIUM_PATH")
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch(**({"executable_path": path} if path else {}))
        pg = browser.new_page()
        src = "data:image/png;base64," + base64.b64encode(_captcha_png("Ab12Cd", 1)).decode()
        pg.set_content(
            f'<img alt="Captcha image" src="{src}">'
            '<input id="captcha" maxlength="6"><button>Submit</button>'
        )
        yield pg
        browser.close()


def test_fill_never_types_a_short_guess(page, monkeypatch):
    monkeypatch.setattr(captcha, "_read_captcha", lambda png, length=None: "Ab12C")
    refreshed = []
    monkeypatch.setattr(captcha, "_refresh_captcha", lambda scope, pg: refreshed.append(1))
    status, submit = captcha._fill_captcha_once(page, lambda m: None, 1)
    assert status == "retry" and submit is None
    assert refreshed
    assert page.locator("#captcha").input_value() == ""


def test_fill_types_six_characters(page, monkeypatch):
    seen = {}

    def fake_read(png, length=None):
        seen["length"] = length
        return "Ab12Cd"

    monkeypatch.setattr(captcha, "_read_captcha", fake_read)
    status, submit = captcha._fill_captcha_once(page, lambda m: None, 1)
    assert status == "filled" and submit is not None
    assert seen["length"] == 6  # taken from the box's maxlength
    assert page.locator("#captcha").input_value() == "Ab12Cd"
