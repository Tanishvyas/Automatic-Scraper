# Training a Custom Captcha Solver for eTenders

## How Your Current Captcha Solver Works

Your scraper in [`str.py`](str.py) uses a **two-engine pipeline**:

1. **Primary — `ddddocr`** (line 304–394): A pre-trained ONNX CNN model (~76 MB) designed for generic captchas. Your code adds a clever **case-recovery layer** on top (since `ddddocr` lowercases everything, but eTenders captchas are case-sensitive).
2. **Fallback — Tesseract OCR** (line 473–512): Multiple preprocessing passes (thresholding, blob removal, upscaling) with majority voting.

The eTenders captcha is 6 characters (alphanumeric, case-sensitive), with dark-grey text on a transparent background, peppered with **coloured dots and strike-through lines** as noise.

### Why It Fails

- `ddddocr` is a **generic** model — it wasn't trained on eTenders' specific font, distortions, or noise patterns
- Case recovery via glyph-height heuristics (line 329–392) is fragile for ambiguous letters
- Tesseract is fundamentally not designed for distorted captcha text

---

## Strategy: Train Your Own Model

The best approach is to **fine-tune or train a CNN-based captcha recognizer** specifically on eTenders captcha images. Here's the full pipeline:

---

## Phase 1: Collect Training Data

You need **2,000–10,000+** labelled captcha images. There are two ways to get them:

### Option A: Harvest Real Captchas (Recommended)

Add a data-collection mode to your scraper that saves every captcha image along with whether the guess was correct:

```python
# Add this to str.py — save captchas for training data
import json
from pathlib import Path

CAPTCHA_DATASET_DIR = Path("captcha_dataset")
CAPTCHA_DATASET_DIR.mkdir(exist_ok=True)

def _save_captcha_for_training(png_bytes, guess, was_correct):
    """Save captcha image + metadata for later training."""
    ts = int(time.time() * 1000)
    img_path = CAPTCHA_DATASET_DIR / f"{ts}.png"
    meta_path = CAPTCHA_DATASET_DIR / f"{ts}.json"
    
    img_path.write_bytes(png_bytes)
    meta = {
        "filename": img_path.name,
        "guess": guess,
        "correct": was_correct,
        "label": guess if was_correct else None  # fill in manually if wrong
    }
    meta_path.write_text(json.dumps(meta))
```

Then hook it into [`_fill_captcha_once`](str.py) — after OCR, save the image, and after submit, record whether the captcha was accepted.

> [!IMPORTANT]
> For images where the guess was **wrong**, you'll need to **manually label** them. Open each image, read the text yourself, and update the JSON. This is the most time-consuming part but gives you the highest-quality data.

### Option B: Semi-Automated Labelling Tool

Build a small Streamlit labelling UI:

```python
# label_captchas.py — run with: streamlit run label_captchas.py
import streamlit as st
import json
from pathlib import Path
from PIL import Image

DATASET = Path("captcha_dataset")

unlabelled = [
    p for p in sorted(DATASET.glob("*.json"))
    if json.loads(p.read_text()).get("label") is None
]

st.title("Captcha Labeller")
st.write(f"{len(unlabelled)} images need labelling")

if unlabelled:
    meta_path = unlabelled[0]
    meta = json.loads(meta_path.read_text())
    img_path = DATASET / meta["filename"]
    
    st.image(str(img_path), width=300)
    st.caption(f"OCR guess was: `{meta['guess']}`")
    
    label = st.text_input("Correct label (6 chars):", max_chars=6)
    if st.button("Save") and len(label) == 6:
        meta["label"] = label
        meta_path.write_text(json.dumps(meta))
        st.rerun()
```

---

## Phase 2: Train the Model

### Recommended Framework: PyTorch + CRNN (CNN + RNN + CTC)

This is the standard architecture for captcha/OCR recognition — the same family `ddddocr` uses internally. Training your own gives you a model tuned to eTenders' exact style.

### Step 1: Install Dependencies

```bash
pip install torch torchvision torchaudio
```

### Step 2: Training Script

Save the following as `train_captcha_model.py` in your project:

```python
"""
Train a CRNN (CNN + BiLSTM + CTC) captcha solver on labelled eTenders images.

Usage:
    python train_captcha_model.py --data captcha_dataset --epochs 50 --batch 32

Expects captcha_dataset/ to contain:
    - *.png  (captcha images)
    - *.json (metadata with "label" field set)
"""
import argparse
import json
import random
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import Dataset, DataLoader
from PIL import Image
from torchvision import transforms


# ─── Character set ──────────────────────────────────────────────────────────
CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
BLANK = 0  # CTC blank token
CHAR_TO_IDX = {c: i + 1 for i, c in enumerate(CHARS)}  # 1-indexed (0 = blank)
IDX_TO_CHAR = {i + 1: c for i, c in enumerate(CHARS)}
NUM_CLASSES = len(CHARS) + 1  # +1 for CTC blank

IMG_H = 64   # resize height
IMG_W = 200  # resize width


# ─── Dataset ────────────────────────────────────────────────────────────────
class CaptchaDataset(Dataset):
    def __init__(self, root_dir, transform=None):
        self.root = Path(root_dir)
        self.transform = transform or transforms.Compose([
            transforms.Resize((IMG_H, IMG_W)),
            transforms.Grayscale(),
            transforms.ToTensor(),
            transforms.Normalize([0.5], [0.5]),
        ])
        
        # Load all labelled samples
        self.samples = []
        for meta_path in sorted(self.root.glob("*.json")):
            meta = json.loads(meta_path.read_text())
            label = meta.get("label")
            if label and len(label) > 0:
                img_path = self.root / meta["filename"]
                if img_path.exists():
                    self.samples.append((img_path, label))
        
        print(f"Loaded {len(self.samples)} labelled captcha samples")
    
    def __len__(self):
        return len(self.samples)
    
    def __getitem__(self, idx):
        img_path, label = self.samples[idx]
        img = Image.open(img_path).convert("RGB")
        img = self.transform(img)
        
        # Encode label
        encoded = [CHAR_TO_IDX[c] for c in label if c in CHAR_TO_IDX]
        return img, torch.tensor(encoded, dtype=torch.long), len(encoded)


def collate_fn(batch):
    images, targets, lengths = zip(*batch)
    images = torch.stack(images)
    target_lengths = torch.tensor(lengths, dtype=torch.long)
    targets = torch.cat(targets)
    return images, targets, target_lengths


# ─── CRNN Model ─────────────────────────────────────────────────────────────
class CRNN(nn.Module):
    """
    CNN feature extractor → BiLSTM sequence model → Linear classifier.
    Trained with CTC loss — no need for character-level alignment.
    """
    def __init__(self, num_classes, hidden_size=256):
        super().__init__()
        
        # CNN backbone (input: 1×64×200 → feature maps)
        self.cnn = nn.Sequential(
            # Block 1
            nn.Conv2d(1, 64, 3, 1, 1), nn.BatchNorm2d(64), nn.ReLU(True),
            nn.MaxPool2d(2, 2),  # → 64×32×100
            
            # Block 2
            nn.Conv2d(64, 128, 3, 1, 1), nn.BatchNorm2d(128), nn.ReLU(True),
            nn.MaxPool2d(2, 2),  # → 128×16×50
            
            # Block 3
            nn.Conv2d(128, 256, 3, 1, 1), nn.BatchNorm2d(256), nn.ReLU(True),
            nn.Conv2d(256, 256, 3, 1, 1), nn.BatchNorm2d(256), nn.ReLU(True),
            nn.MaxPool2d((2, 2), (2, 1), (0, 1)),  # → 256×8×51
            
            # Block 4
            nn.Conv2d(256, 512, 3, 1, 1), nn.BatchNorm2d(512), nn.ReLU(True),
            nn.Conv2d(512, 512, 3, 1, 1), nn.BatchNorm2d(512), nn.ReLU(True),
            nn.MaxPool2d((2, 2), (2, 1), (0, 1)),  # → 512×4×52
            
            # Block 5
            nn.Conv2d(512, 512, 2, 1, 0), nn.BatchNorm2d(512), nn.ReLU(True),
            # → 512×3×51
        )
        
        self.hidden_size = hidden_size
        
        # Map CNN features → sequence (collapse height, keep width as timesteps)
        # After CNN: (batch, 512, H', W') → we'll average-pool height → (batch, 512, W')
        self.rnn = nn.LSTM(512, hidden_size, num_layers=2,
                           bidirectional=True, batch_first=False, dropout=0.2)
        
        self.classifier = nn.Linear(hidden_size * 2, num_classes)
    
    def forward(self, x):
        # x: (batch, 1, 64, 200)
        conv = self.cnn(x)                          # (batch, 512, H', W')
        b, c, h, w = conv.size()
        conv = conv.mean(dim=2)                     # (batch, 512, W') — pool height
        conv = conv.permute(2, 0, 1)                # (W', batch, 512) — seq first
        rnn_out, _ = self.rnn(conv)                  # (W', batch, hidden*2)
        output = self.classifier(rnn_out)            # (W', batch, num_classes)
        return output  # log_softmax applied in CTC loss


# ─── Training Loop ──────────────────────────────────────────────────────────
def train(args):
    device = torch.device("mps" if torch.backends.mps.is_available()
                          else "cuda" if torch.cuda.is_available()
                          else "cpu")
    print(f"Training on: {device}")
    
    dataset = CaptchaDataset(args.data)
    if len(dataset) == 0:
        print("ERROR: No labelled samples found! Label your captchas first.")
        return
    
    # 90/10 train/val split
    n_val = max(1, len(dataset) // 10)
    n_train = len(dataset) - n_val
    train_ds, val_ds = torch.utils.data.random_split(dataset, [n_train, n_val])
    
    train_loader = DataLoader(train_ds, batch_size=args.batch, shuffle=True,
                              collate_fn=collate_fn, num_workers=0)
    val_loader = DataLoader(val_ds, batch_size=args.batch, shuffle=False,
                            collate_fn=collate_fn, num_workers=0)
    
    model = CRNN(NUM_CLASSES).to(device)
    criterion = nn.CTCLoss(blank=BLANK, zero_infinity=True)
    optimizer = optim.Adam(model.parameters(), lr=args.lr)
    scheduler = optim.lr_scheduler.ReduceLROnPlateau(optimizer, patience=5, factor=0.5)
    
    best_acc = 0.0
    
    for epoch in range(1, args.epochs + 1):
        # ── Train ──
        model.train()
        total_loss = 0
        for images, targets, target_lengths in train_loader:
            images = images.to(device)
            targets = targets.to(device)
            
            output = model(images)                          # (T, batch, classes)
            T = output.size(0)
            input_lengths = torch.full((images.size(0),), T, dtype=torch.long)
            
            log_probs = output.log_softmax(2)
            loss = criterion(log_probs, targets, input_lengths, target_lengths)
            
            optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            optimizer.step()
            total_loss += loss.item()
        
        avg_loss = total_loss / len(train_loader)
        
        # ── Validate ──
        model.eval()
        correct = 0
        total = 0
        with torch.no_grad():
            for images, targets, target_lengths in val_loader:
                images = images.to(device)
                output = model(images)
                log_probs = output.log_softmax(2)
                
                # Greedy decode
                preds = log_probs.argmax(2).permute(1, 0)  # (batch, T)
                
                # Reconstruct labels for comparison
                offset = 0
                for i in range(images.size(0)):
                    pred_chars = []
                    prev = BLANK
                    for t in range(preds.size(1)):
                        ch = preds[i, t].item()
                        if ch != BLANK and ch != prev:
                            pred_chars.append(ch)
                        prev = ch
                    
                    tlen = target_lengths[i].item()
                    true_chars = targets[offset:offset + tlen].tolist()
                    offset += tlen
                    
                    pred_str = "".join(IDX_TO_CHAR.get(c, "?") for c in pred_chars)
                    true_str = "".join(IDX_TO_CHAR.get(c, "?") for c in true_chars)
                    
                    if pred_str == true_str:
                        correct += 1
                    total += 1
        
        acc = correct / max(total, 1) * 100
        scheduler.step(avg_loss)
        
        print(f"Epoch {epoch:3d}/{args.epochs} | Loss: {avg_loss:.4f} | "
              f"Val Accuracy: {acc:.1f}% ({correct}/{total})")
        
        if acc > best_acc:
            best_acc = acc
            torch.save(model.state_dict(), "captcha_model_best.pth")
            print(f"  → Saved best model (accuracy: {best_acc:.1f}%)")
    
    # Export to ONNX for fast inference
    model.load_state_dict(torch.load("captcha_model_best.pth", weights_only=True))
    model.eval()
    dummy = torch.randn(1, 1, IMG_H, IMG_W).to(device)
    torch.onnx.export(model, dummy, "captcha_model.onnx",
                      input_names=["image"], output_names=["output"],
                      dynamic_axes={"image": {0: "batch"}, "output": {1: "batch"}})
    print(f"\n✅ Training complete! Best accuracy: {best_acc:.1f}%")
    print("   Saved: captcha_model_best.pth (PyTorch)")
    print("   Saved: captcha_model.onnx (ONNX — for inference)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default="captcha_dataset", help="Path to labelled dataset")
    parser.add_argument("--epochs", type=int, default=50)
    parser.add_argument("--batch", type=int, default=32)
    parser.add_argument("--lr", type=float, default=0.001)
    args = parser.parse_args()
    train(args)
```

### Step 3: Run Training

```bash
cd automatic-scraper
python train_captcha_model.py --data captcha_dataset --epochs 50 --batch 32
```

On a MacBook (Apple Silicon with MPS), expect:
- **~500 samples**: ~5 min, ~70-80% accuracy
- **~2000 samples**: ~15 min, ~85-92% accuracy
- **~5000+ samples**: ~30 min, **~95%+ accuracy**

---

## Phase 3: Integrate Into Your Scraper

Replace `ddddocr` with your custom model in [`str.py`](str.py). The key change is in [`_read_captcha`](str.py):

```python
# Add near the top of str.py, after the existing imports
import onnxruntime as ort

# ─── Custom ONNX captcha model ────────────────────────────────────────────
_CUSTOM_MODEL = None
_CUSTOM_MODEL_TRIED = False
_CUSTOM_MODEL_LOCK = threading.Lock()

_MODEL_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_MODEL_IDX_TO_CHAR = {i + 1: c for i, c in enumerate(_MODEL_CHARS)}
_MODEL_IMG_H, _MODEL_IMG_W = 64, 200


def _get_custom_model():
    """Lazily load the custom ONNX captcha model."""
    global _CUSTOM_MODEL, _CUSTOM_MODEL_TRIED
    with _CUSTOM_MODEL_LOCK:
        if _CUSTOM_MODEL_TRIED:
            return _CUSTOM_MODEL
        _CUSTOM_MODEL_TRIED = True
        model_path = os.path.join(os.path.dirname(__file__), "captcha_model.onnx")
        if os.path.exists(model_path):
            try:
                _CUSTOM_MODEL = ort.InferenceSession(model_path)
            except Exception:
                _CUSTOM_MODEL = None
        return _CUSTOM_MODEL


def _custom_model_read(png_bytes):
    """Run the custom ONNX model on a captcha image."""
    session = _get_custom_model()
    if session is None:
        return ""
    
    gray = _base_gray(png_bytes)
    img = Image.fromarray(gray).resize((_MODEL_IMG_W, _MODEL_IMG_H), Image.LANCZOS)
    arr = np.array(img, dtype=np.float32) / 255.0
    arr = (arr - 0.5) / 0.5  # normalize
    tensor = arr[np.newaxis, np.newaxis, :, :]  # (1, 1, H, W)
    
    output = session.run(None, {"image": tensor})[0]  # (T, 1, classes)
    preds = output[:, 0, :].argmax(axis=1)  # (T,)
    
    # CTC greedy decode
    chars = []
    prev = 0  # blank
    for p in preds:
        if p != 0 and p != prev:
            ch = _MODEL_IDX_TO_CHAR.get(int(p))
            if ch:
                chars.append(ch)
        prev = p
    
    return "".join(chars)
```

Then update [`_read_captcha`](str.py) to try your model first:

```python
def _read_captcha(png_bytes):
    """Best text reading of a captcha PNG.
    
    Priority: Custom model → ddddocr → Tesseract fallback.
    """
    # 1. Try custom trained model (highest accuracy for eTenders)
    try:
        guess = _custom_model_read(png_bytes)
        if guess:
            return guess
    except Exception:
        pass
    
    # 2. Fall back to ddddocr
    ocr = _get_ddddocr()
    if ocr is not None:
        try:
            guess = _ddddocr_read(png_bytes, ocr)
            if guess:
                return guess
        except Exception:
            pass
    
    # 3. Last resort: Tesseract multi-pass
    return _best_guess(_ocr_candidates(png_bytes))
```

Add `onnxruntime` to your requirements:
```
onnxruntime
```

---

## Phase 4: Continuous Improvement Loop

Once deployed, keep improving by:

1. **Log every captcha attempt** — save the image, your model's guess, and whether it passed
2. **Periodically label failures** — use the labelling tool from Phase 1
3. **Retrain** — add the new samples and retrain (takes minutes)
4. **Replace the `.onnx` file** — no code changes needed, just swap the file

---

## Quick-Start Checklist

| Step | Action | Time |
|------|--------|------|
| 1 | Add captcha-saving code to `str.py` | 10 min |
| 2 | Run scraper to collect ~500+ captcha images | 1-2 hours |
| 3 | Label incorrect guesses with the Streamlit tool | 30-60 min |
| 4 | `pip install torch torchvision onnxruntime` | 5 min |
| 5 | Run `python train_captcha_model.py` | 5-30 min |
| 6 | Drop `captcha_model.onnx` into your project root | 1 min |
| 7 | Update `_read_captcha()` in `str.py` | 5 min |
| 8 | Test and iterate | Ongoing |

> [!TIP]
> **Data quality > data quantity.** 500 perfectly labelled images will outperform 5,000 noisy ones. Focus on getting every label right.

> [!TIP]
> **Data augmentation** can 2-3× your effective dataset size. Add random rotations (±5°), slight scaling, brightness jitter, and synthetic noise lines to your training pipeline. The training script above can be extended with `torchvision.transforms.RandomAffine` and `ColorJitter`.
