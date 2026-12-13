import os
import glob
import json

dataset_dir = "captcha_dataset"
deleted_count = 0
kept_count = 0

for filepath in glob.glob(os.path.join(dataset_dir, "*.json")):
    try:
        with open(filepath, "r") as f:
            data = json.load(f)
        
        if data.get("label") is None:
            img_path = os.path.join(dataset_dir, data.get("filename", ""))
            
            if os.path.exists(img_path):
                os.remove(img_path)
            
            os.remove(filepath)
            deleted_count += 1
        else:
            kept_count += 1
    except Exception:
        pass

print("Cleanup complete!")
print(f"Deleted unlabelled wrong guesses: {deleted_count}")
print(f"Kept labeled captchas: {kept_count}")