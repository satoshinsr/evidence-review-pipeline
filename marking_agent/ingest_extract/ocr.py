"""OCR with fallbacks for small, low-contrast and dark-mode screenshots."""
from __future__ import annotations

import io
import os
import shutil

from PIL import Image, ImageOps

_COMMON_PATHS = [
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
]
MAX_PIXELS = 60_000_000


class OcrEngine:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.available, self.reason = False, ""
        if not cfg.get("enabled", True):
            self.reason = "OCR disabled in config"
            return
        try:
            import pytesseract
            command = cfg.get("tesseract_cmd") or shutil.which("tesseract") or next(
                (p for p in _COMMON_PATHS if os.path.exists(p)), None)
            if command:
                pytesseract.pytesseract.tesseract_cmd = command
            self.version = str(pytesseract.get_tesseract_version())
            self.tess, self.available = pytesseract, True
        except Exception as exc:  # missing package or binary
            self.reason = f"OCR unavailable: {exc}"

    def _attempt(self, image):
        data = self.tess.image_to_data(
            image, lang=self.cfg.get("language", "eng"),
            timeout=self.cfg.get("timeout_seconds", 90), output_type=self.tess.Output.DICT)
        lines, confidences = {}, []
        for i, word in enumerate(data["text"]):
            conf = float(data["conf"][i])
            if word.strip() and conf >= 0:
                key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
                lines.setdefault(key, []).append(word)
                confidences.append(conf)
        text = "\n".join(" ".join(words) for _, words in sorted(lines.items()))
        mean = sum(confidences) / len(confidences) if confidences else 0.0
        return text, mean

    @staticmethod
    def _variants(image):
        grey = ImageOps.grayscale(image)
        yield "greyscale", grey
        factor = 3 if max(grey.size) < 900 else 2
        if grey.width * grey.height * factor * factor <= MAX_PIXELS:
            big = ImageOps.autocontrast(
                grey.resize((grey.width * factor, grey.height * factor), Image.LANCZOS))
            yield "upscaled", big
        else:
            big = ImageOps.autocontrast(grey)
        yield "threshold", big.point(lambda p: 255 if p > 150 else 0)
        yield "inverted", ImageOps.invert(big)  # dark-mode screenshots

    def read(self, data: bytes):
        """Return (text, status, note). status: ok | sparse | unreadable."""
        try:
            with Image.open(io.BytesIO(data)) as source:
                if source.width * source.height > MAX_PIXELS:
                    return "", "unreadable", "image too large to OCR safely"
                if source.mode in ("RGBA", "LA", "P"):
                    rgba = source.convert("RGBA")
                    image = Image.new("RGB", rgba.size, "white")
                    image.paste(rgba, mask=rgba.getchannel("A"))
                else:
                    image = source.convert("RGB")
        except Exception as exc:
            return "", "unreadable", f"image could not be opened: {exc}"
        size = f"{image.width}x{image.height}px"
        if not self.available:
            return "", "unreadable", f"{self.reason}; {size} image needs visual review"
        min_chars, min_conf = self.cfg.get("min_chars", 15), self.cfg.get("min_confidence", 45)
        best, best_score, used = ("", 0.0), -1.0, ""
        errors = []
        for label, variant in self._variants(image):
            try:
                text, conf = self._attempt(variant)
            except Exception as exc:
                errors.append(f"{label}: {exc}")
                continue
            score = sum(ch.isalnum() for ch in text) * (conf / 100)
            if score > best_score:
                best, best_score, used = (text, conf), score, label
            if len(text.strip()) >= min_chars and conf >= min_conf:
                break
        text, conf = best
        if len(text.strip()) < min_chars or conf < min_conf / 2:
            detail = f"; errors: {'; '.join(errors)[:200]}" if errors else ""
            return text, "sparse", f"little or no readable text in {size} image; needs visual review{detail}"
        return text, "ok", f"OCR confidence {conf:.0f} ({used})"
