"""CAPTCHA solving on the portal with ddddocr and Tesseract OCR."""

import io
import base64
import re
import threading
import collections

import numpy as np
import pytesseract
from PIL import Image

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
_DDDDOCR = None
_DDDDOCR_TRIED = False
_DDDDOCR_LOCK = threading.Lock()


def _get_ddddocr():
    """Lazily build one DdddOcr instance (loads a ~76MB ONNX model once).
    Returns None if ddddocr isn't installed."""
    global _DDDDOCR, _DDDDOCR_TRIED
    with _DDDDOCR_LOCK:
        if _DDDDOCR_TRIED:
            return _DDDDOCR
        _DDDDOCR_TRIED = True
        try:
            import ddddocr
            _DDDDOCR = ddddocr.DdddOcr(show_ad=False)
        except Exception:
            _DDDDOCR = None
        return _DDDDOCR


# Letters whose lowercase form is x-height ONLY (no ascender/descender). For
# these, upper- vs lower-case differs essentially by height, which ddddocr can't
# see — so we recover case from the glyph's height. Every other letter (b,d,k,t,
# g,p,… and shape-distinct A/B/D/E…) is left to ddddocr's shape-based reading.
_XHEIGHT_LETTERS = set("acemnorsuvwxz")


def _ddddocr_read(png_bytes, ocr):
    """ddddocr reading of the (colour-cleaned) captcha, with case recovered from
    per-character glyph height. eTenders' captcha is case-sensitive but ddddocr
    lowercases its output, so this restores the upper-case characters."""
    gray = _base_gray(png_bytes)          # 255 = background, text is dark
    h, w = gray.shape
    buf = io.BytesIO()
    Image.fromarray(gray).convert("RGB").save(buf, format="PNG")
    res = ocr.classification(buf.getvalue(), probability=True)
    text = re.sub(r"[^A-Za-z0-9]", "", res.get("text", "") if isinstance(res, dict) else str(res))
    if not text:
        return ""

    # Map ddddocr's CTC slices to per-character x-ranges (greedy decode).
    try:
        charset = res["charset"]
        probs = np.array(res["probabilities"])
        probs = probs[:, 0, :] if probs.ndim == 3 else probs
        n_slices = probs.shape[0]
        idx = probs.argmax(1)
        runs = []
        i = 0
        while i < n_slices:
            k = int(idx[i])
            ch = charset[k] if 0 <= k < len(charset) else ""
            if ch.strip():
                j = i
                while j < n_slices and int(idx[j]) == k:
                    j += 1
                runs.append((ch, i, j))
                i = j
            else:
                i += 1
        run_text = re.sub(r"[^A-Za-z0-9]", "", "".join(r[0] for r in runs))
        if run_text != text:
            return text  # decode mismatch — don't risk wrong case edits

        mask = gray < 150
        rows_any = np.where(mask.any(1))[0]
        if len(rows_any) == 0:
            return text
        cap_line, base_line = int(rows_any.min()), int(rows_any.max())
        full_h = max(base_line - cap_line + 1, 1)

        out = []
        for ch, s, e in runs:
            if ch.lower() not in _XHEIGHT_LETTERS:
                out.append(ch)
                continue
            x0 = int(s / n_slices * w)
            x1 = max(int(np.ceil(e / n_slices * w)), x0 + 1)
            sub = mask[:, max(0, x0):min(w, x1)]
            rows = np.where(sub.any(1))[0]
            if len(rows) == 0:
                out.append(ch)
                continue
            rel_top = (int(rows.min()) - cap_line) / full_h
            # Glyph reaching up to the cap line is upper-case; x-height is lower.
            out.append(ch.upper() if rel_top < 0.18 else ch.lower())
        return "".join(out)
    except Exception:
        return text


def _read_captcha(png_bytes):
    """Best text reading of a captcha PNG.

    Primary engine is ddddocr (a CNN trained for distorted captchas) with
    height-based case recovery; Tesseract multi-pass voting is the fallback.
    """
    ocr = _get_ddddocr()
    if ocr is not None:
        try:
            guess = _ddddocr_read(png_bytes, ocr)
            if guess:
                return guess
        except Exception:
            pass

    return _best_guess(_ocr_candidates(png_bytes))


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


def _best_guess(candidates):
    """Majority-vote a final guess, biased toward the expected captcha length."""
    if not candidates:
        return None
    # Prefer 6-char reads (the real length), then nearby lengths.
    for length in (_CAPTCHA_LEN, _CAPTCHA_LEN - 1, _CAPTCHA_LEN + 1, 4):
        same = [c for c in candidates if len(c) == length]
        if same:
            return collections.Counter(same).most_common(1)[0][0]
    return collections.Counter(candidates).most_common(1)[0][0]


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

    guess = _read_captcha(png)
    if not guess:
        logger(f"   attempt {attempt}: OCR unreadable — refreshing captcha...")
        _refresh_captcha(scope, page)
        return "retry", None

    try:
        maxlen = int(field.get_attribute("maxlength") or 0)
    except Exception:
        maxlen = 0
    if maxlen > 0:
        guess = guess[:maxlen]

    if not _fill_captcha(field, guess, logger):
        logger(f"   attempt {attempt}: typed '{guess}' but the box stayed EMPTY "
               "(field not editable / detached). Refreshing and retrying...")
        _refresh_captcha(scope, page)
        return "retry", None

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
            logger(f" CAPTCHA solved on attempt {attempt}.")
            return True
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
