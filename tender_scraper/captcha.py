"""CAPTCHA solving on the portal with ddddocr and Tesseract OCR."""

import io
import os
import json
import time
import uuid
import base64
import re
import threading
import collections

import numpy as np
import pytesseract
from PIL import Image

from .config import CAPTCHA_DATASET_DIR, SAVE_CAPTCHAS

# --------------------------------------------------------------------------- #
# CAPTCHA solving (OCR)
# --------------------------------------------------------------------------- #
SEL_CAPTCHA_IMG = (
    "#captchaImage, img#captchaImage, img[src*='captcha'], img[src*='Captcha'], "
    "img[id*='aptcha'], img[name*='aptcha'], img[alt*='aptcha' i]"
)
SEL_CAPTCHA_INPUT = (
    "#captchaText, input[id*='aptcha'], input[name*='aptcha'], "
    "input[id*='Captcha'], input[name*='Captcha']"
)
SEL_CAPTCHA_SUBMIT = (
    # Match "Submit" specifically — NOT the adjacent "Cancel" button, so we never
    # use a bare input[type='submit'] (which would also match Cancel).
    "#Submit, input[value='Submit' i], input[name='Submit' i], "
    "button:has-text('Submit'), a:has-text('Submit'), "
    # New (Dec 2026) portal dialogs use plain Vuetify buttons.
    "button:text-is('Download'), button:text-is('Verify'), button:text-is('OK')"
)
# The "Refresh" button (id="captcha") swaps in a new captcha image.
# On the new portal the refresh control is an image and "#captcha" is the
# text box itself, so the image selector comes first and inputs are excluded.
SEL_CAPTCHA_REFRESH = "img[src*='refresh'], #captcha:not(input), button:has-text('Refresh')"


def _vis(page, selector):
    """Return the first matching locator if it exists and is visible, else None."""
    loc = page.locator(selector).first
    try:
        if loc.count() > 0 and loc.is_visible():
            return loc
    except Exception:
        pass
    return None


_CAPTCHA_LEN = 6  # eTenders captcha input has maxlength="6"
_WHITELIST = (
    "-c tessedit_char_whitelist="
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
)


def _base_gray(png_bytes, sat_thr=35):
    """Flatten the captcha onto white and strip COLOURED noise.

    The eTenders captcha is dark-grey text on transparency, peppered with
    coloured dots and coloured strike-through lines. The text is near-greyscale
    (low saturation) while the noise is strongly coloured (high saturation), so
    we wipe any pixel whose saturation exceeds ``sat_thr`` to white. Returns a
    uint8 greyscale array (255 = background).
    """
    im = Image.open(io.BytesIO(png_bytes))
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        flat = Image.alpha_composite(bg, im).convert("RGB")
    else:
        flat = im.convert("RGB")
    arr = np.asarray(flat).astype(np.int16)
    sat = arr.max(2) - arr.min(2)
    gray = np.asarray(flat.convert("L")).astype(np.uint8)
    return np.where(sat > sat_thr, 255, gray).astype(np.uint8)


# --- ddddocr: purpose-built offline captcha OCR (primary engine) ----------- #
# ddddocr is a CNN + CTC model. Its own decoder takes the single most likely
# symbol in each column of the image from a charset of ~8,000 symbols (mostly
# Chinese) and the old code then deleted anything that was not a letter or
# digit. That is how a 6-character captcha came out as 5: a stroke read as a
# Chinese character or symbol was dropped, a faint character lost to the
# "blank" symbol, or a double letter ("ss") was merged into one. Here we read
# the model's per-column probabilities ourselves, keep only letters and
# digits, and pick the most likely reading with EXACTLY the captcha's length.
_ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"

# Image versions read by every model; their probabilities are averaged.
_VARIANTS = ("clean", "flat", "binary")
# ddddocr models to combine ("default", "beta"). Each one is ~76MB in memory.
# Adding "beta" made test captchas worse, so only the default model is used.
_MODEL_NAMES = ("default",)

_MODELS = {}  # name -> DdddOcr, or None if it could not be loaded
_COLUMNS = {}  # charset fingerprint -> column indices of [blank] + _ALNUM
_DDDDOCR_LOCK = threading.Lock()


def _get_model(name="default"):
    """Lazily build one DdddOcr instance per model name (each loads its ONNX
    model once). Returns None if ddddocr isn't installed or fails to load."""
    with _DDDDOCR_LOCK:
        if name in _MODELS:
            return _MODELS[name]
        try:
            import ddddocr
            kwargs = {"beta": True} if name == "beta" else {}
            _MODELS[name] = ddddocr.DdddOcr(show_ad=False, **kwargs)
        except Exception:
            _MODELS[name] = None
        return _MODELS[name]


def _get_ddddocr():
    """The default ddddocr model, or None if ddddocr isn't installed."""
    return _get_model("default")


def _columns(charset):
    """Indices of the CTC blank ('') and of every letter and digit."""
    # ddddocr hands out a fresh copy of its charset on every call, so key the
    # cache on the contents, not on the list object.
    key = (len(charset), tuple(charset[:4]), tuple(charset[-4:]))
    cols = _COLUMNS.get(key)
    if cols is None:
        where = {ch: i for i, ch in enumerate(charset)}
        blank = where.get("", 0)
        cols = np.array([blank] + [where[c] for c in _ALNUM if c in where])
        if len(cols) != len(_ALNUM) + 1:
            raise ValueError("ddddocr charset is missing letters or digits")
        _COLUMNS[key] = cols
    return cols


def _alnum_probs(ocr, png_bytes):
    """Per-column probabilities over [blank] + _ALNUM, shape (T, 63)."""
    res = ocr.classification(png_bytes, probability=True)
    probs = np.asarray(res["probabilities"], dtype=np.float64)
    if probs.ndim == 3:
        probs = probs[:, 0, :] if probs.shape[1] == 1 else probs[0]
    sub = probs[:, _columns(res["charset"])]
    return sub / (sub.sum(1, keepdims=True) + 1e-12)


def _png(arr):
    buf = io.BytesIO()
    Image.fromarray(arr).convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def _variant_images(png_bytes):
    """The captcha in a few cleaned-up versions, as PNG bytes, plus the
    colour-cleaned greyscale array used for case recovery."""
    gray = _base_gray(png_bytes)
    out = {}
    if "clean" in _VARIANTS:
        out["clean"] = _png(gray)
    if "flat" in _VARIANTS:
        out["flat"] = _png(_base_gray(png_bytes, sat_thr=256))
    if "binary" in _VARIANTS:
        mask = _remove_small_blobs(gray < _otsu(gray), 8)
        out["binary"] = _png(np.where(mask, 0, 255).astype(np.uint8))
    return out, gray


def _decode_fixed(logp, n):
    """Best CTC path that emits exactly ``n`` characters.

    ``logp`` is (T, K) log-probabilities with column 0 = blank. Returns
    (indices, spans, score): the n class indices (1..K-1), each one's
    (first, last + 1) column span, and the path's log-probability. Returns
    None if the image is too narrow for n characters.
    """
    T, K = logp.shape
    if T < n:
        return None
    neg = -1e18
    dp = np.full((n + 1, K), neg)
    dp[0, 0] = logp[0, 0]
    dp[1, 1:] = logp[0, 1:]
    # back[t][k, c] = (prev_k, prev_c) for the best way into state (k, c) at t.
    back = []
    ks = np.arange(n + 1)
    for t in range(1, T):
        new = np.full((n + 1, K), neg)
        bk = np.zeros((n + 1, K), dtype=np.int64)
        bc = np.zeros((n + 1, K), dtype=np.int64)
        # Blank: from any state with the same count.
        arg = dp.argmax(1)
        new[:, 0] = dp[ks, arg] + logp[t, 0]
        bk[:, 0], bc[:, 0] = ks, arg
        # Same character continuing.
        stay = dp[:, 1:] + logp[t, 1:]
        new[:, 1:] = stay
        bk[:, 1:] = ks[:, None]
        bc[:, 1:] = np.arange(1, K)[None, :]
        # A new character: from count k-1, any state except the same char.
        prev = dp[:-1]
        order = np.argsort(prev, axis=1)
        top1, top2 = order[:, -1], order[:, -2]
        best1 = prev[np.arange(n), top1]
        best2 = prev[np.arange(n), top2]
        for c in range(1, K):
            src = np.where(top1 == c, top2, top1)
            val = np.where(top1 == c, best2, best1) + logp[t, c]
            better = val > new[1:, c]
            new[1:, c] = np.where(better, val, new[1:, c])
            bk[1:, c] = np.where(better, np.arange(n), bk[1:, c])
            bc[1:, c] = np.where(better, src, bc[1:, c])
        dp = new
        back.append((bk, bc))

    c = int(dp[n].argmax())
    score = float(dp[n, c])
    if score <= neg / 2:
        return None
    k = n
    path = [(k, c)]
    for t in range(T - 1, 0, -1):
        bk, bc = back[t - 1]
        k, c = int(bk[k, c]), int(bc[k, c])
        path.append((k, c))
    path.reverse()

    indices, spans = [], []
    prev = (0, 0)
    for t, (k, c) in enumerate(path):
        if c != 0 and (k, c) != prev:
            indices.append(c)
            spans.append([t, t + 1])
        elif c != 0:
            spans[-1][1] = t + 1
        prev = (k, c)
    return indices, [tuple(s) for s in spans], score


# ddddocr reads letters case-blind (it mostly answers lower case), but the
# eTenders captcha is case-sensitive. The case is recovered from each glyph's
# shape and position on the text line, per letter group:
_XHEIGHT_LETTERS = set("acemnorsuvwxz")  # lower case is short: top below cap line
_DESCENDER_LETTERS = set("gjpqy")        # lower case drops below the baseline
_ASCENDER_LETTERS = set("bdhk")          # lower case has a lone stem at the top
_LINE_REFS = set("0123456789bdhkl")      # always cap height, sitting on the baseline


def _components(mask):
    """Label 8-connected ink components. Returns (labels, sizes)."""
    h, w = mask.shape
    labels = np.zeros((h, w), dtype=np.int32)
    sizes = [0]
    neigh = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))
    for sy, sx in zip(*np.nonzero(mask)):
        if labels[sy, sx]:
            continue
        lab = len(sizes)
        labels[sy, sx] = lab
        dq = collections.deque([(sy, sx)])
        n = 0
        while dq:
            y, x = dq.popleft()
            n += 1
            for dy, dx in neigh:
                ny, nx = y + dy, x + dx
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not labels[ny, nx]:
                    labels[ny, nx] = lab
                    dq.append((ny, nx))
        sizes.append(n)
    return labels, sizes


def _measure(glyph):
    """(top, bottom, width/height, top-band extent) of one glyph mask."""
    ys, xs = np.nonzero(glyph)
    top, bottom = int(ys.min()), int(ys.max())
    gh, gw = bottom - top + 1, int(xs.max() - xs.min() + 1)
    band = glyph[top:top + max(1, int(round(0.25 * gh)))]
    cols = np.nonzero(band.any(0))[0]
    extent = (cols.max() - cols.min() + 1) / gw if len(cols) else 0.0
    return top, bottom, gw / gh, float(extent)


def _glyph_boxes(gray, spans, n_cols):
    """Measure each character's glyph (see _measure), or None where no glyph
    was found.

    When the text splits into exactly one large ink blob per character, the
    blobs are the glyphs. Otherwise the image is cut between the characters,
    using the model's column positions for them (shifted so they line up
    with the ink) and moving each cut to the emptiest nearby column.
    """
    h, w = gray.shape
    n = len(spans)
    mask = _remove_small_blobs(gray < _otsu(gray), 8)
    labels, sizes = _components(mask)
    if len(sizes) > 1:
        big_min = max(15, 0.25 * float(np.median(sorted(sizes[1:])[-n:])))
        big = [i for i in range(1, len(sizes)) if sizes[i] >= big_min]
        if len(big) == n:
            xs = []
            for i in big:
                xs.append((np.nonzero(labels == i)[1].mean(), i))
            return [_measure(labels == i) for _, i in sorted(xs)]

    ink_cols = np.nonzero(mask.any(0))[0]
    if len(ink_cols) == 0:
        return [None] * n
    centres = np.array([((s + e) / 2) / n_cols * w for s, e in spans])
    centres += (ink_cols.min() + ink_cols.max()) / 2 - (centres[0] + centres[-1]) / 2
    profile = mask.sum(0)
    pitch = (ink_cols.max() - ink_cols.min()) / max(n, 1)
    cuts = [0]
    for a, b in zip(centres, centres[1:]):
        mid = int(round((a + b) / 2))
        lo, hi = max(cuts[-1] + 1, int(mid - pitch / 4)), min(w - 1, int(mid + pitch / 4))
        cuts.append(lo + int(profile[lo:hi + 1].argmin()) if hi >= lo else mid)
    cuts.append(w)
    boxes = []
    for x0, x1 in zip(cuts, cuts[1:]):
        seg = labels[:, x0:max(x1, x0 + 1)]
        ids, counts = np.unique(seg[seg > 0], return_counts=True)
        boxes.append(_measure(seg == ids[counts.argmax()]) if len(ids) else None)
    return boxes


def _case_cues(text, spans, n_cols, gray):
    """How strongly each letter's glyph looks upper case, judged from its
    shape and position on the text line: > 0 upper, < 0 lower, about +-1 at
    a typical glyph, None where there is no usable cue (digits, i/I, or no
    clear text line)."""
    cues = [None] * len(text)
    boxes = _glyph_boxes(gray, spans, n_cols)
    refs = [b for ch, b in zip(text, boxes) if b and ch in _LINE_REFS]
    on_base = [b for ch, b in zip(text, boxes) if b and ch.lower() not in _DESCENDER_LETTERS]
    if not refs or not on_base:
        return cues  # nothing tells us where the cap line is
    cap = float(np.median([b[0] for b in refs]))
    base = float(np.median([b[1] for b in on_base]))
    line_h = base - cap
    if line_h < 5:
        return cues
    for k, (ch, b) in enumerate(zip(text, boxes)):
        lc = ch.lower()
        if b is None:
            continue
        top, bottom, ratio, extent = b
        if lc in _XHEIGHT_LETTERS:      # C vs c: reaches the cap line?
            cues[k] = (0.25 - (top - cap) / line_h) / 0.25
        elif lc in _DESCENDER_LETTERS:  # P vs p: drops below the baseline?
            cues[k] = (0.12 - (bottom - base) / line_h) / 0.12
        elif lc in _ASCENDER_LETTERS:   # B vs b: wide at the top or a lone stem?
            cues[k] = (extent - 0.55) / 0.4
        elif lc == "f":
            cues[k] = (extent - 0.9) / 0.15
        elif lc == "t":                 # T is much wider than t
            cues[k] = (ratio - 0.62) / 0.25
        elif lc == "l":                 # L has a foot, l is a bare stroke
            cues[k] = (ratio - 0.35) / 0.25
    return cues


_CASELESS = "abcdefghijklmnopqrstuvwxyz0123456789"
# How clear a glyph-shape cue must be to make a letter upper case when the
# model reads it as lower case.
_CUE_MIN = 0.5


def _ddddocr_read(png_bytes, length=None):
    """Read the captcha with ddddocr, forcing exactly ``length`` characters.

    Every loaded model reads every image version and their per-column
    probabilities are averaged. Letters are first read case-blind (upper and
    lower case probabilities added), which is much more reliable, and the
    case is chosen afterwards: upper case where the model leans that way
    (it is rarely wrong when it does), otherwise from the glyph's shape.
    Returns (text, confidence) or ("", 0.0) if nothing could be read.
    """
    length = length or _CAPTCHA_LEN
    images, gray = _variant_images(png_bytes)
    total, count = None, 0
    for name in _MODEL_NAMES:
        ocr = _get_model(name)
        if ocr is None:
            continue
        for img in images.values():
            try:
                p = _alnum_probs(ocr, img)
            except Exception:
                continue
            if total is None:
                total, count = p, 1
            elif p.shape == total.shape:
                total, count = total + p, count + 1
    if total is None:
        return "", 0.0
    probs = total / count
    upper, lower = probs[:, 1:27], probs[:, 27:53]
    merged = np.concatenate([probs[:, :1], upper + lower, probs[:, 53:]], axis=1)
    decoded = _decode_fixed(np.log(merged + 1e-9), length)
    if decoded is None:
        return "", 0.0
    indices, spans, _score = decoded
    text = "".join(_CASELESS[i - 1] for i in indices)
    # Confidence: mean probability of each character at its strongest column.
    conf = float(np.mean([merged[s:e, i].max() for i, (s, e) in zip(indices, spans)]))

    try:
        cues = _case_cues(text, spans, probs.shape[0], gray)
    except Exception:
        cues = [None] * len(text)
    out = []
    for ch, cue, i, (s, e) in zip(text, cues, indices, spans):
        model_upper = i <= 26 and upper[s:e, i - 1].sum() > lower[s:e, i - 1].sum()
        out.append(ch.upper() if model_upper or (cue is not None and cue > _CUE_MIN) else ch)
    return "".join(out), conf


def _read_captcha(png_bytes, length=None):
    """Best text reading of a captcha PNG, always ``length`` characters long
    (6 by default), or None if it could not be read.

    Primary engine is ddddocr (CNNs trained for distorted captchas) with
    length-forced decoding and height-based case recovery; Tesseract
    multi-pass voting is the fallback.
    """
    length = length or _CAPTCHA_LEN
    if _get_ddddocr() is not None:
        try:
            guess, _conf = _ddddocr_read(png_bytes, length)
            if len(guess) == length:
                return guess
        except Exception:
            pass

    guess = _best_guess(_ocr_candidates(png_bytes), length)
    return guess if guess and len(guess) == length else None


def _captcha_ocr_available():
    """True if at least one OCR engine (ddddocr or Tesseract) is usable."""
    return _get_ddddocr() is not None or _tesseract_ok()


def _otsu(gray):
    """Otsu's threshold for a uint8 greyscale array."""
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    total = gray.size
    sum_total = np.dot(np.arange(256), hist)
    sum_b = w_b = 0.0
    best_var, thr = -1.0, 127
    for i in range(256):
        w_b += hist[i]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += i * hist[i]
        m_b = sum_b / w_b
        m_f = (sum_total - sum_b) / w_f
        between = w_b * w_f * (m_b - m_f) ** 2
        if between > best_var:
            best_var, thr = between, i
    return thr


def _remove_small_blobs(mask, min_area):
    """Drop connected components smaller than ``min_area`` (8-connected).

    Pure-NumPy flood fill (the captcha is tiny, so this is instant) — kills
    leftover noise specks without the stroke-breaking damage a median filter does.
    """
    h, w = mask.shape
    seen = np.zeros_like(mask)
    out = np.zeros_like(mask)
    neigh = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))
    for sy, sx in zip(*np.nonzero(mask)):
        if seen[sy, sx]:
            continue
        comp = []
        dq = collections.deque([(sy, sx)])
        seen[sy, sx] = True
        while dq:
            y, x = dq.popleft()
            comp.append((y, x))
            for dy, dx in neigh:
                ny, nx = y + dy, x + dx
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    dq.append((ny, nx))
        if len(comp) >= min_area:
            for y, x in comp:
                out[y, x] = True
    return out


def _ocr_candidates(png_bytes):
    """Run several preprocess + OCR passes and return all cleaned guesses."""
    try:
        gray = _base_gray(png_bytes)
    except Exception:
        return []

    thresholds = sorted({_otsu(gray), 130, 150})
    h, w = gray.shape
    results = []
    for thr in thresholds:
        for min_area in (0, 10):
            mask = gray < thr
            if min_area:
                mask = _remove_small_blobs(mask, min_area)
            img = Image.fromarray(np.where(mask, 0, 255).astype(np.uint8))
            img = img.resize((w * 4, h * 4), Image.LANCZOS)
            for psm in (7, 8):
                try:
                    txt = pytesseract.image_to_string(
                        img, config=f"--oem 3 --psm {psm} {_WHITELIST}"
                    )
                except Exception:
                    txt = ""
                clean = re.sub(r"[^A-Za-z0-9]", "", txt)
                if clean:
                    results.append(clean)
    return results


def _best_guess(candidates, length=_CAPTCHA_LEN):
    """Majority-vote the reads that have the captcha's length; None if no
    read has it (a guess of the wrong length can never be right)."""
    same = [c for c in candidates if len(c) == length]
    if not same:
        return None
    return collections.Counter(same).most_common(1)[0][0]


def _captcha_png_bytes(img):
    """Get the captcha image as PNG bytes.

    eTenders embeds the captcha as a base64 ``data:`` URI on #captchaImage, so we
    decode that directly. This is immune to Dark Reader colour inversion, page
    zoom and screenshot artefacts that would otherwise corrupt OCR. Falls back to
    an element screenshot only if the src isn't a data URI.
    """
    try:
        src = img.get_attribute("src") or ""
    except Exception:
        src = ""
    if src.startswith("data:image") and "," in src:
        try:
            b64 = re.sub(r"\s+", "", src.split(",", 1)[1])
            return base64.b64decode(b64)
        except Exception:
            pass
    try:
        return img.screenshot()
    except Exception:
        return None


def _tesseract_ok():
    """Return True if the tesseract binary is callable (cached)."""
    global _TESS_OK
    try:
        return _TESS_OK
    except NameError:
        pass
    try:
        pytesseract.get_tesseract_version()
        ok = True
    except Exception:
        ok = False
    globals()["_TESS_OK"] = ok
    return ok


# Open popups (Vuetify overlays / dialogs). On the new portal a CAPTCHA can
# be in a popup while the search form's own CAPTCHA is still on the page,
# and both inputs have id="captcha", so the popup must win.
SEL_CAPTCHA_DIALOG = ".v-overlay--active .v-card, .v-overlay--active [role='dialog'], [role='dialog']"


def _captcha_dialog(page):
    """The visible popup holding a CAPTCHA, as a locator, or None."""
    try:
        dialogs = page.locator(SEL_CAPTCHA_DIALOG).filter(has=page.locator(SEL_CAPTCHA_IMG))
        for i in range(dialogs.count() - 1, -1, -1):
            dialog = dialogs.nth(i)
            if dialog.is_visible():
                return dialog
    except Exception:
        pass
    return None


def _captcha_scope(page):
    """Find where the visible captcha lives: a popup first, then the page or
    any child frame. Returns a locator/frame to work in, or None if there is
    no captcha right now.
    """
    dialog = _captcha_dialog(page)
    if dialog is not None:
        return dialog
    for frame in [page] + list(page.frames):
        try:
            loc = frame.locator(SEL_CAPTCHA_IMG).first
            if loc.count() > 0 and loc.is_visible():
                return frame
        except Exception:
            continue
    return None


def _scope_vis(scope, selector):
    """Like _vis but bound to a specific page/frame scope."""
    try:
        loc = scope.locator(selector).first
        if loc.count() > 0 and loc.is_visible():
            return loc
    except Exception:
        pass
    return None


def _fill_captcha(field, value, logger):
    """Type `value` into the captcha box, trying several strategies and
    verifying via input_value() that it actually stuck. Returns True on success.
    """
    strategies = ("fill", "type", "js")
    for strat in strategies:
        try:
            if strat == "fill":
                field.fill("")
                field.fill(value)
            elif strat == "type":
                field.click()
                field.press("Control+A")
                field.press("Delete")
                field.type(value, delay=40)
            else:  # js: set value + fire input/change events
                field.evaluate(
                    "(el, v) => { el.value = v;"
                    " el.dispatchEvent(new Event('input', {bubbles: true}));"
                    " el.dispatchEvent(new Event('change', {bubbles: true})); }",
                    value,
                )
            current = (field.input_value() or "").strip()
            if current:
                if strat != "fill":
                    logger(f"      (filled via '{strat}' strategy)")
                return True
        except Exception as e:
            logger(f"      fill strategy '{strat}' failed: {e}")
            continue
    return False


def _captcha_src(scope):
    try:
        return scope.locator(SEL_CAPTCHA_IMG).first.get_attribute("src", timeout=1000) or ""
    except Exception:
        return ""


def close_captcha_dialog(page):
    """Close an open CAPTCHA popup with its close (X) button, else Escape."""
    dialog = _captcha_dialog(page)
    if dialog is None:
        return True
    try:
        buttons = dialog.locator("button").filter(has_not_text=re.compile(r"\S"))
        if buttons.count():
            buttons.first.click(timeout=3000)
        else:
            page.keyboard.press("Escape")
    except Exception:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
    page.wait_for_timeout(700)
    return _captcha_dialog(page) is None


def _new_captcha(scope, page, old_src, logger):
    """Make sure a fresh CAPTCHA image is showing after a wrong answer.

    The portal does not always change the image after a wrong answer, and
    reading the same image again gives the same wrong text. Returns False if
    no new image could be loaded.
    """
    if _captcha_src(scope) not in ("", old_src):
        return True
    _refresh_captcha(scope, page)
    for _ in range(6):
        if _captcha_src(scope) not in ("", old_src):
            return True
        page.wait_for_timeout(500)
    logger("   the CAPTCHA image did not change after a wrong answer.")
    return False


def _refresh_captcha(scope, page):
    """Click the Refresh button to load a fresh captcha image, if present."""
    btn = _scope_vis(scope, SEL_CAPTCHA_REFRESH) or _scope_vis(page, SEL_CAPTCHA_REFRESH)
    if btn is not None:
        try:
            btn.click()
            page.wait_for_timeout(700)
        except Exception:
            pass


def _expected_length(field):
    """Characters the captcha box takes: its maxlength, or 6."""
    try:
        maxlen = int(field.get_attribute("maxlength") or 0)
    except Exception:
        maxlen = 0
    return maxlen if 4 <= maxlen <= 8 else _CAPTCHA_LEN


# --------------------------------------------------------------------------- #
# Saving captchas for measuring and training (SCRAPER_SAVE_CAPTCHAS=true)
# --------------------------------------------------------------------------- #
_LAST_ATTEMPT = None  # (png bytes, guess) of the last captcha typed in


def _remember_attempt(png, guess):
    global _LAST_ATTEMPT
    _LAST_ATTEMPT = (png, guess)


def record_captcha_result(accepted):
    """Save the last captcha image with our guess and whether the portal
    accepted it, when SCRAPER_SAVE_CAPTCHAS is on. Accepted guesses are
    labelled; rejected ones get label null for labelling by hand. Uses the
    captcha_dataset/ format that scripts/label_captchas.py and
    scripts/evaluate_captcha.py read.
    """
    global _LAST_ATTEMPT
    attempt, _LAST_ATTEMPT = _LAST_ATTEMPT, None
    if attempt is None or not SAVE_CAPTCHAS:
        return
    png, guess = attempt
    try:
        os.makedirs(CAPTCHA_DATASET_DIR, exist_ok=True)
        name = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        with open(os.path.join(CAPTCHA_DATASET_DIR, name + ".png"), "wb") as f:
            f.write(png)
        meta = {"filename": name + ".png", "guess": guess, "correct": bool(accepted),
                "label": guess if accepted else None}
        with open(os.path.join(CAPTCHA_DATASET_DIR, name + ".json"), "w") as f:
            json.dump(meta, f)
    except Exception:
        pass


def _fill_captcha_once(page, logger, attempt):
    """OCR the current captcha and type it in (without submitting).

    Returns (status, submit_locator):
      status == "none"   -> no captcha present right now
      status == "noinput"-> captcha image but no input box found
      status == "retry"  -> OCR/fill failed; a fresh captcha was requested
      status == "filled" -> box now holds a guess; submit_locator may be clicked
    """
    scope = _captcha_scope(page)
    if scope is None:
        return "none", None

    img = scope.locator(SEL_CAPTCHA_IMG).first
    field = _scope_vis(scope, SEL_CAPTCHA_INPUT)
    if field is None:
        logger(f"   attempt {attempt}: captcha image visible but NO input box "
               f"matched ({SEL_CAPTCHA_INPUT!r}). Please share the input HTML.")
        return "noinput", None

    page.wait_for_timeout(300)
    png = _captcha_png_bytes(img)
    if not png:
        logger(f"   attempt {attempt}: could not read captcha image bytes.")
        return "retry", None

    length = _expected_length(field)
    guess = _read_captcha(png, length)
    if not guess or len(guess) != length:
        # A guess of the wrong length can never be right, so don't spend a
        # submit on it: load a new image instead.
        logger(f"   attempt {attempt}: could not read {length} characters, "
               "refreshing the captcha...")
        _refresh_captcha(scope, page)
        return "retry", None

    if not _fill_captcha(field, guess, logger):
        logger(f"   attempt {attempt}: typed '{guess}' but the box stayed EMPTY "
               "(field not editable / detached). Refreshing and retrying...")
        _refresh_captcha(scope, page)
        return "retry", None

    typed = (field.input_value() or "").strip()
    if typed.lower() != guess.lower():
        # The box cut the text short or kept old text; never submit that.
        logger(f"   attempt {attempt}: the box holds '{typed}' instead of '{guess}', "
               "refreshing the captcha...")
        _refresh_captcha(scope, page)
        return "retry", None

    _remember_attempt(png, guess)
    logger(f"   attempt {attempt}: entered '{guess}' ✓")
    submit = _scope_vis(scope, SEL_CAPTCHA_SUBMIT) or _scope_vis(page, SEL_CAPTCHA_SUBMIT)
    return "filled", submit


def solve_captcha(page, logger, max_attempts=10, stop_check=None):
    """Detect the text CAPTCHA, OCR it, submit, and retry until it clears.

    `stop_check` is an optional callable; when it returns True (e.g. a download
    has already started) we stop and report success. Each wrong submit reloads a
    fresh captcha, so retries are effectively new attempts.
    """
    if _captcha_scope(page) is None:
        return True  # no captcha on this page

    if not _captcha_ocr_available():
        logger(" No CAPTCHA OCR engine available (ddddocr / tesseract). "
               "Install one: pip install ddddocr.")
        return False

    # A popup CAPTCHA counts as solved once the popup closes, even if the
    # page behind it has its own CAPTCHA (the search form does).
    in_dialog = _captcha_dialog(page) is not None

    def cleared():
        return (_captcha_dialog(page) is None) if in_dialog else (_captcha_scope(page) is None)

    logger(" CAPTCHA detected — solving with OCR...")
    for attempt in range(1, max_attempts + 1):
        if stop_check and stop_check():
            return True
        if cleared():
            logger(" CAPTCHA cleared.")
            return True

        status, submit = _fill_captcha_once(page, logger, attempt)
        if status == "none":
            return True
        if status == "noinput":
            return False
        if status == "retry":
            continue

        scope = _captcha_scope(page)
        old_src = _captcha_src(scope) if scope is not None else ""
        logger(f"   attempt {attempt}: submitting...")
        try:
            if submit is not None:
                submit.click()
            else:
                page.keyboard.press("Enter")
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(800)

        if (stop_check and stop_check()) or cleared():
            record_captcha_result(True)
            logger(f" CAPTCHA solved on attempt {attempt}.")
            return True
        record_captcha_result(False)
        logger(f"   attempt {attempt}: incorrect — getting a new CAPTCHA and retrying.")
        scope = _captcha_scope(page)
        if scope is not None and not _new_captcha(scope, page, old_src, logger):
            if in_dialog:
                # Close the popup; the caller repeats its click, which opens
                # the popup again with a new image.
                close_captcha_dialog(page)
                logger("   closed the CAPTCHA popup to start over.")
                return False

    logger(" Could not solve CAPTCHA after retries.")
    return False


def _solve_captcha_anywhere(page, logger, stop_check=None):
    """Solve a captcha on `page` or on any other page in the same context
    (covers captchas that open in a new tab/popup). Returns True if a captcha
    was found and handled (or none was present)."""
    pages = [page]
    try:
        pages += [p for p in page.context.pages if p is not page]
    except Exception:
        pass
    for p in pages:
        try:
            if _captcha_scope(p) is not None:
                return solve_captcha(p, logger, stop_check=stop_check)
        except Exception:
            continue
    return False
