# 0005. Decode the CAPTCHA to exactly 6 characters ourselves

- Status: Accepted
- Date: 2026-12-15
- Pull request: #7

## Context

The portal CAPTCHA is always 6 case-sensitive letters and digits. The solver used ddddocr's own decoding, which picks the best symbol per column from about 8,000 symbols (including Chinese characters) and then dropped non-alphanumeric ones. It often produced 5 characters, which the portal always rejects, wasting attempts and triggering rate limits.

## Decision

Take ddddocr's per-column probabilities and decode them ourselves (`_decode_fixed`) over only blank + `A-Za-z0-9`, forcing the result to exactly the input's `maxlength` (6). Read letters case-blind, then decide case from the model when it leans upper case, otherwise from glyph shape (height, descender, top stroke). Average three image variants. If no 6-character reading is possible, load a new CAPTCHA instead of submitting.

## Options considered

1. Keep ddddocr's decoder and pad or trim the output. Rejected: guesses which character is missing.
2. Train our own CRNN model. An old one existed, trained on synthetic images only; without real labelled samples it would not generalise.
3. Constrained decoding on ddddocr's output (chosen), plus saving real samples (`SCRAPER_SAVE_CAPTCHAS=true`) for later measurement and training.

## Consequences

- No more short guesses; the user reported a clear improvement in live use.
- Accuracy so far was measured on synthetic images only. `scripts/evaluate_captcha.py` now measures it on real saved samples; see [testing](../testing.md).
