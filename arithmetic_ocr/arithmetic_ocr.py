"""Train and run an offline OCR model for images of printed arithmetic expressions.

Install PyTorch and Pillow with: python -m pip install torch Pillow
Use a UTF-8 CSV with columns filename,expression (or 文件名,正确算式).
Image paths are relative to the CSV. Use labels such as 12+7 or 12+7=?
according to the visible text. Run this file with --help for commands.
"""

import argparse
import csv
import operator
import random
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from PIL import Image, ImageOps
import torch
from torch import nn
from torch.utils.data import DataLoader, Dataset


IMAGE_HEIGHT = 32
IMAGE_WIDTH = 160
ALPHABET = "0123456789+-*/=?"
CHAR_IDS = {char: idx for idx, char in enumerate(ALPHABET, start=1)}
ALIASES = str.maketrans({
    "×": "*", "÷": "/", "−": "-", "–": "-",
    "加": "+", "减": "-", "乘": "*", "除": "/",
})
EXPRESSION = re.compile(r"([+-]?[0-9]+)([+*/-])([+-]?[0-9]+)(?:=\??)?")
OPERATIONS = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": Fraction}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}


def scan_labels(csv_path):
    samples = []
    unlabeled = []
    seen = set()
    with csv_path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        fields = set(reader.fieldnames or [])
        if {"filename", "expression"} <= fields:
            path_key, label_key = "filename", "expression"
        elif {"文件名", "正确算式"} <= fields:
            path_key, label_key = "文件名", "正确算式"
        else:
            raise ValueError(f"{csv_path}: expected filename,expression or 文件名,正确算式")

        for row in reader:
            location = f"{csv_path}:{reader.line_num}"
            filename = (row[path_key] or "").strip()
            if not filename:
                raise ValueError(f"{location}: missing image filename")
            path = (csv_path.parent / filename).resolve()
            if not path.is_file() or path in seen:
                raise ValueError(f"{location}: missing or repeated image: {path}")
            seen.add(path)
            label = unicodedata.normalize("NFKC", row[label_key] or "").translate(ALIASES)
            label = "".join(label.split())
            if not label:
                unlabeled.append(reader.line_num)
                continue
            if not EXPRESSION.fullmatch(label):
                raise ValueError(f"{location}: invalid expression {label!r}")
            # CTC needs a blank between adjacent copies of the same character.
            required_steps = len(label) + sum(a == b for a, b in zip(label, label[1:]))
            if required_steps > IMAGE_WIDTH // 4:
                raise ValueError(f"{location}: expression is too long for the model")
            samples.append((path, label))
    return samples, unlabeled


def load_labels(csv_path):
    samples, unlabeled = scan_labels(csv_path)
    if unlabeled:
        raise ValueError(
            f"{csv_path}:{unlabeled[0]}: missing expression "
            f"({len(unlabeled)} blank labels in this CSV)"
        )
    if not samples:
        raise ValueError(f"{csv_path}: no labeled images")
    return samples


def check_labels(args):
    samples, unlabeled = scan_labels(args.labels)
    print(f"Valid labels: {len(samples)} | Blank labels: {len(unlabeled)}")
    if unlabeled:
        print(f"First blank label: {args.labels}:{unlabeled[0]}")


def image_tensor(path):
    with Image.open(path) as image:
        rgba = ImageOps.exif_transpose(image).convert("RGBA")
        white = Image.new("RGBA", rgba.size, "white")
        gray = Image.alpha_composite(white, rgba).convert("L")
    # Locate the ink without thresholding the pixels passed to the model.
    bounds = gray.point(lambda value: 255 if value < 245 else 0).getbbox()
    if bounds is not None:
        gray = gray.crop(bounds)
    scale = min(IMAGE_WIDTH / gray.width, IMAGE_HEIGHT / gray.height)
    size = (max(1, round(gray.width * scale)), max(1, round(gray.height * scale)))
    resized = gray.resize(size, Image.Resampling.BILINEAR)
    canvas = Image.new("L", (IMAGE_WIDTH, IMAGE_HEIGHT), 255)
    canvas.paste(resized, (0, (IMAGE_HEIGHT - resized.height) // 2))
    pixels = torch.frombuffer(bytearray(canvas.tobytes()), dtype=torch.uint8)
    return 1.0 - pixels.reshape(1, IMAGE_HEIGHT, IMAGE_WIDTH).float() / 255.0


class Expressions(Dataset):
    def __init__(self, samples):
        self.samples = samples

    def __len__(self):
        return len(self.samples)

    def __getitem__(self, index):
        path, label = self.samples[index]
        try:
            image = image_tensor(path)
        except (OSError, Image.DecompressionBombError) as error:
            raise ValueError(f"Cannot read {path}: {error}") from error
        return image, label


class ArithmeticRecognizer(nn.Module):
    def __init__(self):
        super().__init__()
        self.features = nn.Sequential(
            nn.Conv2d(1, 32, 3, padding=1), nn.BatchNorm2d(32), nn.ReLU(), nn.MaxPool2d(2),
            nn.Conv2d(32, 64, 3, padding=1), nn.BatchNorm2d(64), nn.ReLU(), nn.MaxPool2d(2),
        )
        self.sequence = nn.GRU(64 * (IMAGE_HEIGHT // 4), 96, batch_first=True, bidirectional=True)
        self.classifier = nn.Linear(192, len(ALPHABET) + 1)

    def forward(self, images):
        features = self.features(images).permute(0, 3, 1, 2).flatten(2)
        sequence, _ = self.sequence(features)
        return self.classifier(sequence)


def decode(logits):
    predictions = []
    for path in logits.argmax(dim=-1).tolist():
        chars = []
        previous = 0
        for token in path:
            if token and token != previous:
                chars.append(ALPHABET[token - 1])
            previous = token
        predictions.append("".join(chars))
    return predictions


def device_for(name):
    has_cuda = torch.cuda.is_available()
    if name == "cuda" and not has_cuda:
        raise ValueError("CUDA unavailable. Use --device cpu or install a CUDA-enabled PyTorch build.")
    return torch.device(("cuda" if has_cuda else "cpu") if name == "auto" else name)


def load_weights(model, path):
    with path.open("rb") as source:
        model.load_state_dict(torch.load(source, map_location="cpu", weights_only=True))


def save_weights(model, path):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as target:
        temporary_path = Path(target.name)
        try:
            torch.save(model.state_dict(), target)
            target.close()
            temporary_path.replace(path)
        finally:
            target.close()
            temporary_path.unlink(missing_ok=True)


def run_epoch(model, loader, criterion, device, optimizer=None):
    training = optimizer is not None
    model.train(training)
    total_loss = exact = operators_correct = 0
    with torch.set_grad_enabled(training):
        for images, labels in loader:
            targets = torch.tensor([CHAR_IDS[c] for label in labels for c in label], device=device)
            logits = model(images.to(device))
            input_lengths = torch.full((len(labels),), logits.size(1), dtype=torch.long)
            target_lengths = torch.tensor([len(label) for label in labels])
            loss = criterion(logits.log_softmax(-1).transpose(0, 1), targets, input_lengths, target_lengths)
            if optimizer is not None:
                optimizer.zero_grad(set_to_none=True)
                loss.backward()
                optimizer.step()
            else:
                for predicted, expected in zip(decode(logits), labels):
                    exact += predicted == expected
                    match = EXPRESSION.fullmatch(predicted)
                    operators_correct += bool(match and match[2] == EXPRESSION.fullmatch(expected)[2])
            total_loss += loss.item() * len(labels)
    count = len(loader.dataset)
    return total_loss / count, exact / count, operators_correct / count


def train(args):
    training = load_labels(args.labels)
    if args.validation_labels:
        validation = load_labels(args.validation_labels)
        if {path for path, _ in training} & {path for path, _ in validation}:
            raise ValueError("Training and validation CSVs contain the same image paths.")
    else:
        if len(training) < 2:
            raise ValueError("Supply a validation CSV or at least two labeled images for an automatic split.")
        random.Random(args.seed).shuffle(training)
        count = max(1, round(len(training) * 0.2))
        validation, training = training[:count], training[count:]

    if args.model.resolve() in {args.labels.resolve(), *(path for path, _ in training + validation)}:
        raise ValueError("Model path must be separate from training data.")
    if args.validation_labels and args.model.resolve() == args.validation_labels.resolve():
        raise ValueError("Model path must be separate from the validation CSV.")

    torch.manual_seed(args.seed)
    device = device_for(args.device)
    model = ArithmeticRecognizer().to(device)
    if args.init_model:
        load_weights(model, args.init_model)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.learning_rate)
    criterion = nn.CTCLoss()
    training_loader = DataLoader(Expressions(training), batch_size=args.batch_size, shuffle=True)
    validation_loader = DataLoader(Expressions(validation), batch_size=args.batch_size)
    print(f"Device: {device} | Training images: {len(training)} | Validation images: {len(validation)}")

    best = (-1.0, float("-inf"))
    args.model.parent.mkdir(parents=True, exist_ok=True)
    for epoch in range(1, args.epochs + 1):
        loss, _, _ = run_epoch(model, training_loader, criterion, device, optimizer)
        val_loss, exact, operators_correct = run_epoch(model, validation_loader, criterion, device)
        print(f"Epoch {epoch:>2}: train loss {loss:.3f}, val loss {val_loss:.3f}, "
              f"exact {exact:.1%}, operator {operators_correct:.1%}", flush=True)
        if (exact, -val_loss) > best:
            save_weights(model, args.model)
            best = (exact, -val_loss)
    print(f"Saved model: {args.model} (best validation exact: {best[0]:.1%})")


@dataclass(frozen=True)
class OCRPrediction:
    expression: str
    result: int | Fraction | None
    status: str


class ArithmeticOCR:
    """Load local weights once and reuse them for arithmetic image files."""

    def __init__(self, model_path: str | Path, device: str = "auto"):
        self.device = device_for(device)
        self.model = ArithmeticRecognizer().to(self.device)
        load_weights(self.model, Path(model_path))
        self.model.eval()

    @torch.inference_mode()
    def predict(self, image_path: str | Path) -> OCRPrediction:
        image = image_tensor(Path(image_path))
        expression = decode(self.model(image.unsqueeze(0).to(self.device)))[0]
        match = EXPRESSION.fullmatch(expression)
        if not match:
            return OCRPrediction(expression, None, "invalid_format")

        left, symbol, right = int(match[1]), match[2], int(match[3])
        if symbol == "/" and right == 0:
            return OCRPrediction(expression, None, "division_by_zero")
        return OCRPrediction(expression, OPERATIONS[symbol](left, right), "valid_format")


def predict(args):
    is_directory = args.images.is_dir()
    if is_directory:
        paths = sorted(p for p in args.images.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS)
    elif args.images.is_file():
        paths = [args.images]
    else:
        raise ValueError(f"Image path does not exist: {args.images}")
    if not paths:
        raise ValueError(f"No supported images found in {args.images}")
    if args.output.resolve() in {args.model.resolve(), *(path.resolve() for path in paths)}:
        raise ValueError("Output CSV must be separate from input images and the model.")

    recognizer = ArithmeticOCR(args.model, args.device)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8-sig", newline="") as target:
        writer = csv.writer(target)
        writer.writerow(["filename", "expression", "result", "status"])
        for path in paths:
            name = path.relative_to(args.images).as_posix() if is_directory else path.name
            try:
                prediction = recognizer.predict(path)
            except (OSError, Image.DecompressionBombError) as error:
                print(f"Cannot read {path}: {error}")
                writer.writerow([name, "", "", "image_error"])
                continue
            writer.writerow([name, prediction.expression, prediction.result, prediction.status])
    print(f"Wrote {len(paths)} rows to {args.output}")


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    label_check = commands.add_parser("check-labels", help="Check image paths and labels, and count blank labels")
    label_check.add_argument("--labels", type=Path, required=True)
    label_check.set_defaults(run=check_labels)

    training = commands.add_parser("train", help="Train on labeled images and save the best validation model")
    training.add_argument("--labels", type=Path, required=True)
    training.add_argument("--validation-labels", type=Path, help="Optional separate CSV. Defaults to a seeded 80/20 split.")
    training.add_argument("--model", type=Path, required=True, help="Output model weights")
    training.add_argument("--init-model", type=Path, help="Optional weights from a previous run of this script")
    training.add_argument("--epochs", type=positive_int, default=30)
    training.add_argument("--batch-size", type=positive_int, default=32)
    training.add_argument("--learning-rate", type=float, default=0.001)
    training.add_argument("--seed", type=int, default=42)
    training.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    training.set_defaults(run=train)

    inference = commands.add_parser("predict", help="Read local image files and export predictions to CSV")
    inference.add_argument("--images", type=Path, required=True, help="Image file or directory")
    inference.add_argument("--model", type=Path, required=True)
    inference.add_argument("--output", type=Path, required=True)
    inference.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    inference.set_defaults(run=predict)

    args = parser.parse_args()
    try:
        args.run(args)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
