import os
import json
import time
import uuid
import random
import string
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

def generate_eprocure_captchas(num_images=10000, out_dir="captcha_dataset"):
    out_path = Path(out_dir)
    out_path.mkdir(exist_ok=True)
    
    chars = string.ascii_letters + string.digits
    
    try:
        font = ImageFont.truetype("arial.ttf", 44)
    except IOError:
        font = ImageFont.load_default()

    for _ in range(num_images):
        label = "".join(random.choices(chars, k=6))
        unique_id = uuid.uuid4().hex[:8]
        ts = int(time.time() * 1000)
        
        img_filename = f"{ts}_{unique_id}.png"
        json_filename = f"{ts}_{unique_id}.json"
        
        img = Image.new('RGBA', (200, 64), color=(0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        
        base_y = random.randint(5, 12)
        cell_width = 200 / 6
        
        for i, char in enumerate(label):
            bbox = font.getbbox(char)
            char_width = bbox[2] - bbox[0]
            char_x = (i * cell_width) + ((cell_width - char_width) / 2)
            draw.text((char_x, base_y), char, font=font, fill=(0, 0, 0, 255))
            
        num_lines = random.choices([0, 1, 2], weights=[0.25, 0.65, 0.10], k=1)[0]
        for _ in range(num_lines):
            start_x = random.randint(0, 120)
            end_x = start_x + random.randint(30, 70)
            start_y = random.randint(0, 64)
            end_y = random.randint(0, 64)
            color = (random.randint(100, 255), random.randint(100, 255), random.randint(100, 255), 255)
            draw.line([(start_x, start_y), (end_x, end_y)], fill=color, width=1)
        
        for _ in range(random.randint(10, 20)):
            bx = random.randint(0, 190)
            by = random.randint(0, 54)
            bw = random.randint(4, 10)
            bh = random.randint(4, 10)
            fill_color = (random.randint(0, 5), random.randint(0, 5), random.randint(0, 5), 255)
            draw.rectangle([bx, by, bx+bw, by+bh], fill=fill_color)
        
        for _ in range(random.randint(10, 20)):
            cx = random.randint(0, 190)
            cy = random.randint(0, 54)
            r = random.randint(3, 8)
            fill_color = (random.randint(0, 5), random.randint(0, 5), random.randint(0, 5), 255)
            draw.ellipse([cx, cy, cx+r, cy+r], fill=fill_color)
            
        for _ in range(random.randint(40, 70)):
            dx = random.randint(0, 198)
            dy = random.randint(0, 62)
            blue_val = random.randint(150, 255)
            size = random.choice([1, 2])
            draw.rectangle([dx, dy, dx+(size-1), dy+(size-1)], fill=(0, 0, blue_val, 255))
        
        img.save(out_path / img_filename)
        
        meta = {
            "filename": img_filename,
            "guess": label,
            "correct": True,
            "label": label
        }
        (out_path / json_filename).write_text(json.dumps(meta))

if __name__ == "__main__":
    generate_eprocure_captchas(10000)