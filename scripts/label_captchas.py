"""Label the saved CAPTCHAs that the portal rejected, for evaluation.

    python scripts/label_captchas.py                  # captcha_dataset/

Opens each unlabelled image in your image viewer and asks what it says.
Type the 6 characters exactly (case matters), press Enter to skip one,
or type q to stop. Labels are written back into each image's JSON file.
"""

import glob
import json
import os
import sys

from PIL import Image


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else "captcha_dataset"
    todo = []
    for meta_path in sorted(glob.glob(os.path.join(folder, "*.json"))):
        with open(meta_path) as f:
            meta = json.load(f)
        if not meta.get("label"):
            todo.append((meta_path, meta))
    print(f"{len(todo)} CAPTCHA(s) to label.")
    for i, (meta_path, meta) in enumerate(todo, 1):
        Image.open(os.path.join(folder, meta["filename"])).show()
        answer = input(f"[{i}/{len(todo)}] solver guessed {meta.get('guess')!r}, real text: ").strip()
        if answer.lower() == "q":
            break
        if not answer:
            continue
        meta["label"] = answer
        with open(meta_path, "w") as f:
            json.dump(meta, f)


if __name__ == "__main__":
    main()
