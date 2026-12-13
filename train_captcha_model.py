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

CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
BLANK = 0
CHAR_TO_IDX = {c: i + 1 for i, c in enumerate(CHARS)}
IDX_TO_CHAR = {i + 1: c for i, c in enumerate(CHARS)}
NUM_CLASSES = len(CHARS) + 1

IMG_H = 64
IMG_W = 200

class CaptchaDataset(Dataset):
    def __init__(self, root_dir, transform=None):
        self.root = Path(root_dir)
        self.transform = transform or transforms.Compose([
            transforms.Resize((IMG_H, IMG_W)),
            transforms.RandomApply([transforms.RandomRotation(5)], p=0.5),
            transforms.RandomApply([transforms.GaussianBlur(3)], p=0.2),
            transforms.Grayscale(),
            transforms.ToTensor(),
            transforms.Normalize([0.5], [0.5]),
        ])
        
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
        
        encoded = [CHAR_TO_IDX[c] for c in label if c in CHAR_TO_IDX]
        return img, torch.tensor(encoded, dtype=torch.long), len(encoded)

def collate_fn(batch):
    images, targets, lengths = zip(*batch)
    images = torch.stack(images)
    target_lengths = torch.tensor(lengths, dtype=torch.long)
    targets = torch.cat(targets)
    return images, targets, target_lengths

class CRNN(nn.Module):
    def __init__(self, num_classes, hidden_size=256):
        super().__init__()
        
        self.cnn = nn.Sequential(
            nn.Conv2d(1, 64, 3, 1, 1), nn.BatchNorm2d(64), nn.ReLU(True),
            nn.MaxPool2d(2, 2),
            
            nn.Conv2d(64, 128, 3, 1, 1), nn.BatchNorm2d(128), nn.ReLU(True),
            nn.MaxPool2d(2, 2),
            
            nn.Conv2d(128, 256, 3, 1, 1), nn.BatchNorm2d(256), nn.ReLU(True),
            nn.Conv2d(256, 256, 3, 1, 1), nn.BatchNorm2d(256), nn.ReLU(True),
            nn.MaxPool2d((2, 2), (2, 1), (0, 1)),
            
            nn.Conv2d(256, 512, 3, 1, 1), nn.BatchNorm2d(512), nn.ReLU(True),
            nn.Conv2d(512, 512, 3, 1, 1), nn.BatchNorm2d(512), nn.ReLU(True),
            nn.MaxPool2d((2, 2), (2, 1), (0, 1)),
            
            nn.Conv2d(512, 512, 2, 1, 0), nn.BatchNorm2d(512), nn.ReLU(True),
        )
        
        self.hidden_size = hidden_size
        
        self.rnn = nn.LSTM(512, hidden_size, num_layers=2,
                           bidirectional=True, batch_first=False, dropout=0.2)
        
        self.classifier = nn.Linear(hidden_size * 2, num_classes)
    
    def forward(self, x):
        conv = self.cnn(x)
        b, c, h, w = conv.size()
        conv = conv.mean(dim=2)
        conv = conv.permute(2, 0, 1)
        rnn_out, _ = self.rnn(conv)
        output = self.classifier(rnn_out)
        return output

def train(args):
    device = torch.device("mps" if torch.backends.mps.is_available()
                          else "cuda" if torch.cuda.is_available()
                          else "cpu")
    print(f"Training on: {device}")
    
    dataset = CaptchaDataset(args.data)
    if len(dataset) == 0:
        print("ERROR: No labelled samples found!")
        return
    
    n_val = max(1, len(dataset) // 10)
    n_train = len(dataset) - n_val
    train_ds, val_ds = torch.utils.data.random_split(dataset, [n_train, n_val])
    
    train_loader = DataLoader(train_ds, batch_size=args.batch, shuffle=True,
                              collate_fn=collate_fn, num_workers=0)
    val_loader = DataLoader(val_ds, batch_size=args.batch, shuffle=False,
                            collate_fn=collate_fn, num_workers=0)
    
    model = CRNN(NUM_CLASSES).to(device)
    
    if Path("captcha_model_best.pth").exists():
        print("Loading existing weights for fine-tuning...")
        model.load_state_dict(torch.load("captcha_model_best.pth", weights_only=True, map_location=device))
    
    criterion = nn.CTCLoss(blank=BLANK, zero_infinity=True)
    optimizer = optim.Adam(model.parameters(), lr=args.lr)
    scheduler = optim.lr_scheduler.ReduceLROnPlateau(optimizer, patience=5, factor=0.5)
    
    best_acc = -1.0
    
    for epoch in range(1, args.epochs + 1):
        model.train()
        total_loss = 0
        for images, targets, target_lengths in train_loader:
            images = images.to(device)
            targets = targets.to(device)
            
            output = model(images)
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
        
        model.eval()
        correct = 0
        total = 0
        with torch.no_grad():
            for images, targets, target_lengths in val_loader:
                images = images.to(device)
                output = model(images)
                log_probs = output.log_softmax(2)
                
                preds = log_probs.argmax(2).permute(1, 0)
                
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
        
        print(f"Epoch {epoch:3d}/{args.epochs} | Loss: {avg_loss:.4f} | Val Accuracy: {acc:.1f}% ({correct}/{total})")
        
        if acc >= best_acc:
            best_acc = acc
            torch.save(model.state_dict(), "captcha_model_best.pth")
            print(f"  -> Saved best model (accuracy: {best_acc:.1f}%)")
            
    if not Path("captcha_model_best.pth").exists():
        torch.save(model.state_dict(), "captcha_model_best.pth")
        print("  -> Saved final model (failsafe triggered)")
    
    model.load_state_dict(torch.load("captcha_model_best.pth", weights_only=True))
    model.eval()
    dummy = torch.randn(1, 1, IMG_H, IMG_W).to(device)
    torch.onnx.export(model, dummy, "captcha_model.onnx",
                      input_names=["image"], output_names=["output"],
                      dynamic_axes={"image": {0: "batch"}, "output": {1: "batch"}})
    print(f"\nTraining complete! Best accuracy: {best_acc:.1f}%")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default="captcha_dataset")
    parser.add_argument("--epochs", type=int, default=200)
    parser.add_argument("--batch", type=int, default=32)
    parser.add_argument("--lr", type=float, default=0.001)
    args = parser.parse_args()
    train(args)