"""Measure how well the CAPTCHA solver reads real portal CAPTCHAs.

Collect samples first: set SCRAPER_SAVE_CAPTCHAS=true in .env and run a
scan. Every CAPTCHA the scraper answers is saved in captcha_dataset/ as a
PNG plus a JSON file with its guess and whether the portal accepted it.
Label the rejected ones by hand with scripts/label_captchas.py.

    python scripts/evaluate_captcha.py                # captcha_dataset/
    python scripts/evaluate_captcha.py path/to/dir --json results.json

It reports two things:

1. Live acceptance rate: the share of answers the portal accepted. This is
   the number that matters in practice.
2. Offline accuracy: the current solver re-reads every labelled image and
   is compared with the label (exact match, ignoring case, and per
   character). Run it again after changing captcha.py to see whether the
   change helped. Hand-labelled images (ones the portal rejected) are
   reported on their own too, because accepted images are labelled with the
   solver's own earlier answer and so favour it.
"""

import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load_samples(folder):
    samples = []
    for meta_path in sorted(glob.glob(os.path.join(folder, "*.json"))):
        try:
            with open(meta_path) as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        image = os.path.join(folder, meta.get("filename") or "")
        if os.path.isfile(image):
            meta["path"] = image
            samples.append(meta)
    return samples


def evaluate(folder):
    from tender_scraper.captcha import _read_captcha
    from tender_scraper.evaluation import captcha_scores

    samples = load_samples(folder)
    accepted = sum(1 for s in samples if s.get("correct"))
    labelled, hand = [], []
    for s in samples:
        label = s.get("label")
        if not label:
            continue
        with open(s["path"], "rb") as f:
            guess = _read_captcha(f.read(), len(label))
        labelled.append((label, guess))
        if not s.get("correct"):
            hand.append((label, guess))
    return {
        "samples": len(samples),
        "live_acceptance_rate": accepted / len(samples) if samples else None,
        "unlabelled": sum(1 for s in samples if not s.get("label")),
        "offline_all_labelled": captcha_scores(labelled),
        "offline_hand_labelled": captcha_scores(hand),
    }


def _pct(value):
    return "n/a" if value is None else f"{value * 100:.1f}%"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("folder", nargs="?", default="captcha_dataset")
    parser.add_argument("--json", help="also write the results to this file")
    args = parser.parse_args()

    if not os.path.isdir(args.folder):
        sys.exit(f"No folder {args.folder}. Set SCRAPER_SAVE_CAPTCHAS=true and run a scan first.")
    result = evaluate(args.folder)

    print(f"Samples: {result['samples']} ({result['unlabelled']} still need a label)")
    print(f"Live acceptance rate: {_pct(result['live_acceptance_rate'])}")
    for key, title in (("offline_all_labelled", "Offline, all labelled"),
                       ("offline_hand_labelled", "Offline, hand-labelled only")):
        s = result[key]
        if s["count"]:
            print(f"{title} ({s['count']}): exact {_pct(s['exact'])}, "
                  f"ignoring case {_pct(s['ignoring_case'])}, per character {_pct(s['per_character'])}")
        else:
            print(f"{title}: no samples")
    if args.json:
        with open(args.json, "w") as f:
            json.dump(result, f, indent=2)


if __name__ == "__main__":
    main()
