"""Train a fixed-position 3-head classifier (digit1, operator, digit2) instead of
CTC. Exploits the fixed layout, which is much more data-efficient."""
import csv
import random
import re
import unicodedata
from pathlib import Path

_ALIAS = str.maketrans({"×": "*", "÷": "/", "−": "-", "–": "-", "加": "+", "减": "-", "乘": "*", "除": "/"})


def _norm(lab):
    return unicodedata.normalize("NFKC", lab).translate(_ALIAS).replace(" ", "")

import torch
from torch import nn
from torch.utils.data import DataLoader, Dataset

import arithmetic_ocr as ocr

OP_IDS = {"+": 0, "-": 1, "*": 2}
EXPR = re.compile(r"([0-9]+)([+\-*/])([0-9]+)=?\??")


class Labeled(Dataset):
    def __init__(self, samples):
        self.samples = samples

    def __len__(self):
        return len(self.samples)

    def __getitem__(self, i):
        path, label = self.samples[i]
        m = EXPR.fullmatch(label)
        img = ocr.image_tensor(path)
        return img, torch.tensor([int(m[1]), OP_IDS[m[2]], int(m[3])], dtype=torch.long)


class PositionNet(nn.Module):
    def __init__(self):
        super().__init__()
        self.features = nn.Sequential(
            nn.Conv2d(1, 32, 3, padding=1), nn.BatchNorm2d(32), nn.ReLU(), nn.MaxPool2d(2),
            nn.Conv2d(32, 64, 3, padding=1), nn.BatchNorm2d(64), nn.ReLU(), nn.MaxPool2d(2),
            nn.Conv2d(64, 128, 3, padding=1), nn.BatchNorm2d(128), nn.ReLU(), nn.MaxPool2d(2),
        )
        # 160x32 -> 20x4 -> 128*20*4 = 10240
        self.fc = nn.Sequential(
            nn.Flatten(), nn.Linear(128 * 20 * 4, 256), nn.ReLU(), nn.Dropout(0.2),
        )
        self.d1 = nn.Linear(256, 10)
        self.op = nn.Linear(256, 3)
        self.d2 = nn.Linear(256, 10)

    def forward(self, x):
        h = self.fc(self.features(x))
        return self.d1(h), self.op(h), self.d2(h)


def load_samples(csv_path):
    rows = list(csv.DictReader(Path(csv_path).open(encoding="utf-8")))
    return [(r["filename"], _norm(r["expression"])) for r in rows]


def main():
    train = load_samples("train_aug2.csv")
    val = load_samples("val_clean.csv")
    print("train", len(train), "val", len(val))

    torch.manual_seed(42)
    model = PositionNet()
    opt = torch.optim.AdamW(model.parameters(), lr=0.002)
    crit = nn.CrossEntropyLoss()
    tl = DataLoader(Labeled(train), batch_size=64, shuffle=True)
    vl = DataLoader(Labeled(val), batch_size=64)

    best = -1.0
    for epoch in range(1, 41):
        model.train()
        total = 0.0
        for img, lab in tl:
            d1, op, d2 = model(img)
            loss = crit(d1, lab[:, 0]) + crit(op, lab[:, 1]) + crit(d2, lab[:, 2])
            opt.zero_grad(); loss.backward(); opt.step()
            total += loss.item() * len(img)
        model.eval()
        correct = 0; op_ok = 0
        with torch.no_grad():
            for img, lab in vl:
                d1, op, d2 = model(img)
                p1 = d1.argmax(1); po = op.argmax(1); p2 = d2.argmax(1)
                correct += ((p1 == lab[:, 0]) & (po == lab[:, 1]) & (p2 == lab[:, 2])).sum().item()
                op_ok += (po == lab[:, 1]).sum().item()
        n = len(val)
        acc = correct / n
        if acc > best:
            best = acc
            torch.save(model.state_dict(), "model_pos.pt")
        if epoch % 2 == 0 or acc > 0.5:
            print(f"Epoch {epoch:>2}: train loss {total/len(train):.3f}, "
                  f"val exact {acc:.1%}, val operator {op_ok/n:.1%}")
    print(f"best exact: {best:.1%} -> model_pos.pt")


if __name__ == "__main__":
    main()
