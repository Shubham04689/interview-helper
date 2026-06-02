# -*- coding: utf-8 -*-
"""
GhostOverlay - Invisible AI Interview Assistant
GPU-Accelerated Ultimate Speed Edition:
  - Smart question classifier: MCQ / Coding / Conceptual / Math / True-False
  - Per-type system prompts for precise, relevant answers
  - Priority model selector: stays on best model, advances only on rate-limit
  - GPU OCR via EasyOCR (CUDA) with auto-fallback to Tesseract
  - Numpy-accelerated image preprocessing
  - Automatic provider fallback chain: Groq -> Mistral -> Ollama
  - Per-model cooldown tracker
  - Parallel OCR pipeline with ThreadPoolExecutor
  - Zero-interaction auto screen-change detection
  - Enhanced stealth (WDA_EXCLUDEFROMCAPTURE + click-through)
"""

import sys
import ctypes
import ctypes.wintypes
import json
import platform
import time
import configparser
import difflib
import datetime
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import requests
import pytesseract
from PIL import Image, ImageEnhance

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout,
    QTextEdit, QLabel, QPushButton, QHBoxLayout, QSlider, QComboBox
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal, QTimer
from PyQt5.QtGui import QFont, QTextOption

import keyboard
import mouse
import mss

# ── Optional SDKs ────────────────────────────────────────
try:
    from groq import Groq as GroqClient
    GROQ_SDK = True
except ImportError:
    GROQ_SDK = False

try:
    from mistralai import Mistral as MistralClient
    MISTRAL_SDK = True
except ImportError:
    MISTRAL_SDK = False

# ── GPU / EasyOCR detection ──────────────────────────────
GPU_AVAILABLE = False
EASYOCR_AVAILABLE = False
_easy_reader = None  # lazy-init singleton

def _init_gpu():
    """Detect CUDA GPU and initialise EasyOCR reader once."""
    global GPU_AVAILABLE, EASYOCR_AVAILABLE, _easy_reader
    try:
        import torch
        GPU_AVAILABLE = torch.cuda.is_available()
        if GPU_AVAILABLE:
            name = torch.cuda.get_device_name(0)
            print(f"[GPU] CUDA detected: {name}")
        else:
            print("[GPU] No CUDA GPU — using CPU path")
    except ImportError:
        print("[GPU] torch not installed — GPU disabled")
    except OSError as e:
        # DLL load failure — wrong CUDA version or corrupt torch install
        print(f"[GPU] torch DLL error ({e}) — GPU disabled, using CPU")
        GPU_AVAILABLE = False
    except Exception as e:
        print(f"[GPU] torch init failed ({e}) — GPU disabled")
        GPU_AVAILABLE = False

    try:
        import easyocr
        _easy_reader = easyocr.Reader(
            ["en"],
            gpu=GPU_AVAILABLE,
            verbose=False,
            quantize=True,   # INT8 quantisation — faster on both CPU & GPU
        )
        EASYOCR_AVAILABLE = True
        mode = "GPU" if GPU_AVAILABLE else "CPU"
        print(f"[OCR] EasyOCR ready ({mode})")
    except ImportError:
        print("[OCR] EasyOCR not installed — falling back to Tesseract")
    except Exception as exc:
        print(f"[OCR] EasyOCR init failed ({exc}) — falling back to Tesseract")



# ── Windows API ──────────────────────────────────────────
WDA_EXCLUDEFROMCAPTURE = 0x00000011
WS_EX_LAYERED          = 0x00080000
WS_EX_TRANSPARENT      = 0x00000020
GWL_EXSTYLE            = -20
WM_MOUSEWHEEL          = 0x020A
user32                 = ctypes.windll.user32

_ocr_pool = ThreadPoolExecutor(max_workers=4)  # more workers for parallel OCR

# ─────────────────────────────────────────────────────────
#  Config loader
# ─────────────────────────────────────────────────────────
cfg = configparser.ConfigParser()
cfg.read("config.ini")

def _s(sec, key, fb=""):    return cfg.get(sec, key, fallback=fb)
def _b(sec, key, fb=False): return cfg.getboolean(sec, key, fallback=fb)
def _f(sec, key, fb=0.0):   return cfg.getfloat(sec, key, fallback=fb)
def _i(sec, key, fb=0):     return cfg.getint(sec, key, fallback=fb)

STEALTH_TITLE   = _s("System", "stealth_title", "Host Process")
TEST_MODE       = _b("System", "test_mode", False)
ACTIVE_PROVIDER = _s("Provider", "active", "groq")

# Groq — comma-separated model rotation list
GROQ_API_KEY    = _s("Groq", "api_key", "your_groq_api_key_here")
GROQ_MODELS_RAW = _s("Groq", "models",
    "llama-3.1-8b-instant,gemma2-9b-it,mixtral-8x7b-32768,llama-3.3-70b-versatile")
GROQ_MODELS     = [m.strip() for m in GROQ_MODELS_RAW.split(",") if m.strip()]
GROQ_API_URL    = "https://api.groq.com/openai/v1/chat/completions"

# Mistral — comma-separated model rotation list
MISTRAL_API_KEY    = _s("Mistral", "api_key", "your_mistral_api_key_here")
MISTRAL_MODELS_RAW = _s("Mistral", "models",
    "mistral-small-latest,mistral-large-latest,codestral-latest")
MISTRAL_MODELS  = [m.strip() for m in MISTRAL_MODELS_RAW.split(",") if m.strip()]
MISTRAL_API_URL = "https://api.mistral.ai/v1/chat/completions"

# Ollama / LM Studio
OLLAMA_URL      = _s("Ollama", "url", "http://localhost:11434/api/generate")
OLLAMA_MODEL    = _s("Ollama", "text_model", "gemma3:4b")
LMSTUDIO_URL    = _s("LMStudio", "url", "http://localhost:1234/v1/chat/completions")
LMSTUDIO_MODEL  = _s("LMStudio", "model", "local-model")

# Tesseract
TESSERACT_PATH  = _s("Tesseract", "path",
                      r"C:\Program Files\Tesseract-OCR\tesseract.exe")
pytesseract.pytesseract.tesseract_cmd = TESSERACT_PATH

# OCR speed
OCR_SCALE       = _f("OCR", "scale_factor", 0.6)
OCR_MAX_WIDTH   = _i("OCR", "max_width_px", 1600)
OCR_PSM         = _i("OCR", "tesseract_psm", 6)

# Auto-detect
AUTO_ENABLED    = _b("AutoDetect", "enabled", True)
AUTO_POLL       = _i("AutoDetect", "poll_interval", 3)
AUTO_MIN_CHARS  = _i("AutoDetect", "min_change_chars", 40)
AUTO_SIM        = _f("AutoDetect", "similarity_threshold", 0.85)
AUTO_DEBOUNCE   = _f("AutoDetect", "debounce_seconds", 1.5)

# Fallback chain
FALLBACK_CHAIN_RAW = _s("Provider", "fallback_chain", "groq,mistral,ollama")
FALLBACK_CHAIN  = [p.strip() for p in FALLBACK_CHAIN_RAW.split(",") if p.strip()]
RATE_COOLDOWN   = _i("Provider", "rate_limit_cooldown_secs", 60)

# Overlay
OVERLAY_WIDTH   = _i("Overlay", "width", 520)
OVERLAY_H_PCT   = _f("Overlay", "height_percent", 0.60)
OVERLAY_X_OFF   = _i("Overlay", "x_offset", 10)
OVERLAY_Y_PCT   = _f("Overlay", "y_offset_percent", 0.05)
DEFAULT_OPACITY = _i("Overlay", "default_opacity", 85)

# Hotkeys
SNAP_KEY = _s("Hotkeys", "snap_key", "alt")



# ─────────────────────────────────────────────────────────
#  Question type classifier + per-type system prompts
# ─────────────────────────────────────────────────────────
import re as _re

# Question types
QT_MCQ        = "mcq"
QT_CODING     = "coding"
QT_MATH       = "math"
QT_TRUEFALSE  = "truefalse"
QT_CONCEPTUAL = "conceptual"

QT_ICONS = {
    QT_MCQ:        "🔘 MCQ",
    QT_CODING:     "💻 Coding",
    QT_MATH:       "🔢 Math",
    QT_TRUEFALSE:  "✅ True/False",
    QT_CONCEPTUAL: "💡 Conceptual",
}

# Per-type system prompts — tight and specific
_PROMPTS = {
    QT_MCQ: (
        "You are an expert answering multiple-choice questions.\n"
        "Rules:\n"
        "1. State the correct option letter and text on line 1. Example: Answer: B) HashMap allows null keys\n"
        "2. One sentence explaining WHY that option is correct.\n"
        "3. If other options are close, one sentence on why they are wrong.\n"
        "4. No markdown. Plain text only."
    ),
    QT_CODING: (
        "You are an expert software engineer solving coding problems.\n"
        "Rules:\n"
        "1. Output ONLY the complete working code solution.\n"
        "2. No explanation prose — code comments only where essential.\n"
        "3. Python preferred unless another language is specified.\n"
        "4. 4-space indent, type hints, f-strings, PEP 8.\n"
        "5. Include time/space complexity as a comment at the top."
    ),
    QT_MATH: (
        "You are a math expert solving numerical and analytical problems.\n"
        "Rules:\n"
        "1. Show step-by-step working, one step per line.\n"
        "2. State the final answer clearly on the last line: Answer: [value]\n"
        "3. No markdown. Plain text only."
    ),
    QT_TRUEFALSE: (
        "You are an expert answering True/False questions.\n"
        "Rules:\n"
        "1. Line 1: Answer: True  OR  Answer: False\n"
        "2. One sentence justification.\n"
        "3. No markdown. Plain text only."
    ),
    QT_CONCEPTUAL: (
        "You are a concise technical expert answering conceptual questions.\n"
        "Rules:\n"
        "1. Answer in 2-3 sentences maximum.\n"
        "2. Be direct — no filler phrases like 'Great question'.\n"
        "3. If a comparison is asked, use: X does A. Y does B. Key diff: ...\n"
        "4. No markdown. Plain text only."
    ),
}

# Per-type prompt builders
def _build_prompt(q_type: str, screen_text: str) -> str:
    text = screen_text[:3000]
    if q_type == QT_MCQ:
        return (
            f"Multiple choice question from screen:\n\n{text}\n\n"
            "Identify the question and all options. Pick the correct answer and explain briefly."
        )
    if q_type == QT_CODING:
        return (
            f"Coding problem from screen:\n\n{text}\n\n"
            "Provide the complete solution code only."
        )
    if q_type == QT_MATH:
        return (
            f"Math problem from screen:\n\n{text}\n\n"
            "Solve step by step and state the final answer."
        )
    if q_type == QT_TRUEFALSE:
        return (
            f"True/False question from screen:\n\n{text}\n\n"
            "State True or False and justify in one sentence."
        )
    # conceptual default
    return (
        f"Interview question from screen:\n\n{text}\n\n"
        "Answer concisely in 2-3 sentences."
    )


def classify_question(text: str) -> str:
    """
    Classify screen text into one of the question types.
    Uses lightweight regex heuristics — no extra API call needed.
    """
    t = text.lower()

    # True / False
    if _re.search(r'\btrue\s+or\s+false\b|\btrue/false\b|\bstate\s+true\s+or\s+false\b', t):
        return QT_TRUEFALSE

    # MCQ — look for option patterns: A) B) C) D)  or  (a) (b)  or  1. 2. 3. with short lines
    mcq_patterns = [
        r'\b[a-d]\s*[).]\s+\w',          # A) word  or  a. word
        r'\([a-d]\)\s+\w',               # (a) word
        r'option\s+[a-d]\b',
        r'\bchoose\s+(the\s+)?(correct|best|right)\b',
        r'\bwhich\s+(of\s+the\s+following|one)\b',
        r'\bselect\s+(the\s+)?(correct|best|all)\b',
    ]
    if any(_re.search(p, t) for p in mcq_patterns):
        return QT_MCQ

    # Coding — keywords + code-like content
    coding_keywords = [
        r'\bwrite\s+(a\s+)?(function|program|code|class|method|algorithm)\b',
        r'\bimplement\b', r'\bdefine\s+a\s+(function|class)\b',
        r'\bfind\s+(the\s+)?(sum|max|min|count|length|index)\b',
        r'\bsort\b.*\barray\b', r'\breverse\b.*\b(string|array|list)\b',
        r'\btime\s+complexity\b', r'\bbig.?o\b',
        r'def\s+\w+\s*\(', r'class\s+\w+\s*[:(]',  # actual code on screen
        r'#include|public\s+static|int\s+main',
        r'\brecursi(on|ve)\b', r'\bdynamic\s+programming\b',
        r'\blinked\s+list\b', r'\bbinary\s+(search|tree)\b',
    ]
    if any(_re.search(p, t) for p in coding_keywords):
        return QT_CODING

    # Math
    math_patterns = [
        r'\bcalculate\b', r'\bsolve\b', r'\bcompute\b',
        r'\bderivative\b', r'\bintegral\b', r'\bprobability\b',
        r'\bequation\b', r'\bmatrix\b', r'\beigenvalue\b',
        r'=\s*\?', r'\bfind\s+the\s+value\b',
        r'\d+\s*[\+\-\*\/\^]\s*\d+',   # arithmetic expression
    ]
    if any(_re.search(p, t) for p in math_patterns):
        return QT_MATH

    return QT_CONCEPTUAL


# Keep a single fallback for places that still need one prompt constant
SYSTEM_PROMPT = _PROMPTS[QT_CONCEPTUAL]

# ─────────────────────────────────────────────────────────
#  Per-model cooldown tracker  (thread-safe)
# ─────────────────────────────────────────────────────────
class CooldownTracker:
    def __init__(self):
        self._lock  = threading.Lock()
        self._until: dict = {}

    def mark_limited(self, key: str, secs: int = RATE_COOLDOWN):
        with self._lock:
            self._until[key] = time.monotonic() + secs
        print(f"[RL] {key} rate-limited — cooldown {secs}s")

    def is_available(self, key: str) -> bool:
        with self._lock:
            return time.monotonic() >= self._until.get(key, 0)

    def secs_until(self, key: str) -> float:
        with self._lock:
            return max(0.0, self._until.get(key, 0) - time.monotonic())


COOLDOWN = CooldownTracker()


# ─────────────────────────────────────────────────────────
#  Priority model selector — best model first, advance only on rate-limit
#  Never rotates randomly. Stays on index 0 (best) until it's limited,
#  then moves to index 1, then 2, etc. Resets back to best when it recovers.
# ─────────────────────────────────────────────────────────
class PriorityModelSelector:
    def __init__(self, provider: str, models: list):
        self.provider = provider
        self._models  = list(models)   # ordered best -> moderate -> fallback
        self._lock    = threading.Lock()

    def current(self) -> str | None:
        """Return the highest-priority available model, or None if all limited."""
        with self._lock:
            for m in self._models:
                if COOLDOWN.is_available(f"{self.provider}:{m}"):
                    return m
        return None

    # Keep next_available as alias so AIWorker code stays unchanged
    def next_available(self) -> str | None:
        return self.current()

    def mark_limited(self, model: str):
        COOLDOWN.mark_limited(f"{self.provider}:{model}")
        best = self.current()
        if best:
            print(f"[MODEL] {self.provider}: switched to {best}")
        else:
            print(f"[MODEL] {self.provider}: all models limited")

    def all_models(self) -> list:
        return list(self._models)


GROQ_ROT    = PriorityModelSelector("groq",    GROQ_MODELS)
MISTRAL_ROT = PriorityModelSelector("mistral", MISTRAL_MODELS)


# ─────────────────────────────────────────────────────────
#  GPU-accelerated OCR pipeline
# ─────────────────────────────────────────────────────────
def _preprocess_np(arr: np.ndarray) -> np.ndarray:
    """
    Numpy-based resize + grayscale + contrast boost.
    Avoids PIL round-trips for ~30% faster preprocessing.
    """
    h, w = arr.shape[:2]
    # Determine target size
    if w > OCR_MAX_WIDTH:
        scale = OCR_MAX_WIDTH / w
    elif OCR_SCALE < 1.0:
        scale = OCR_SCALE
    else:
        scale = 1.0

    if scale < 1.0:
        new_w, new_h = int(w * scale), int(h * scale)
        # Use PIL for resize (fastest available on CPU)
        img = Image.fromarray(arr).resize((new_w, new_h), Image.BILINEAR)
        arr = np.array(img)

    # Grayscale via weighted sum (faster than PIL convert)
    if arr.ndim == 3:
        arr = (arr[..., 0] * 0.114 +
               arr[..., 1] * 0.587 +
               arr[..., 2] * 0.299).astype(np.uint8)

    # Contrast stretch: clip to [p2, p98] then rescale
    p2, p98 = np.percentile(arr, (2, 98))
    if p98 > p2:
        arr = np.clip((arr.astype(np.float32) - p2) / (p98 - p2) * 255, 0, 255).astype(np.uint8)

    return arr


def _ocr_easyocr(arr: np.ndarray) -> str:
    """Run EasyOCR on a numpy array (GPU if available)."""
    results = _easy_reader.readtext(arr, detail=0, paragraph=True)
    return " ".join(results).strip()


def _ocr_tesseract(arr: np.ndarray) -> str:
    """Tesseract fallback — accepts numpy array directly."""
    img = Image.fromarray(arr)
    return pytesseract.image_to_string(
        img, lang="eng", config=f"--psm {OCR_PSM} --oem 1"
    ).strip()


def capture_screen_text() -> str:
    """
    Capture screen, preprocess with numpy, then OCR.
    Uses EasyOCR (GPU) if available, else Tesseract.
    """
    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[1])

    # Convert BGRA -> RGB via numpy (no PIL intermediate)
    arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
    arr = arr[..., [2, 1, 0]]  # BGRA -> RGB (drop alpha)

    arr = _preprocess_np(arr)

    if EASYOCR_AVAILABLE:
        return _ocr_easyocr(arr)
    return _ocr_tesseract(arr)


def text_sim(a: str, b: str) -> float:
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b, autojunk=True).ratio()



# ─────────────────────────────────────────────────────────
#  Stealth helpers
# ─────────────────────────────────────────────────────────
def check_admin() -> bool:
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def check_windows_version() -> bool:
    try:
        build = int(platform.version().split(".")[-1])
        ok    = build >= 19041
        print(f"[{'OK' if ok else 'WARN'}] Windows build {build}")
        return ok
    except Exception:
        return True


def apply_stealth(hwnd: int, click_through: bool = True):
    user32.SetWindowDisplayAffinity(
        ctypes.wintypes.HWND(hwnd),
        ctypes.wintypes.DWORD(WDA_EXCLUDEFROMCAPTURE)
    )
    ex  = user32.GetWindowLongW(ctypes.wintypes.HWND(hwnd), GWL_EXSTYLE)
    new = (ex | WS_EX_LAYERED | WS_EX_TRANSPARENT) if click_through \
          else ((ex | WS_EX_LAYERED) & ~WS_EX_TRANSPARENT)
    user32.SetWindowLongW(ctypes.wintypes.HWND(hwnd), GWL_EXSTYLE, new)


# ─────────────────────────────────────────────────────────
#  AI Worker — rotation + full fallback chain
# ─────────────────────────────────────────────────────────
class AIWorker(QThread):
    chunk_received = pyqtSignal(str)
    finished       = pyqtSignal()
    error          = pyqtSignal(str)
    provider_info  = pyqtSignal(str)

    def __init__(self, prompt: str, system: str, preferred: str, parent=None):
        super().__init__(parent)
        self.prompt        = prompt
        self.system        = system    # per-type system prompt
        self.preferred     = preferred
        self.full_response = ""
        self.used_provider = ""
        self.used_model    = ""

    def run(self):
        chain    = [self.preferred] + [p for p in FALLBACK_CHAIN if p != self.preferred]
        last_err = "All providers exhausted."
        for provider in chain:
            ok, err = self._try(provider)
            if ok:
                self.finished.emit()
                return
            last_err = err
            print(f"[CHAIN] {provider} -> {err}")
        self.error.emit(last_err)
        self.finished.emit()

    def _try(self, provider: str):
        if provider == "groq":     return self._groq()
        if provider == "mistral":  return self._mistral()
        if provider == "lmstudio": return self._openai_compat(LMSTUDIO_URL, LMSTUDIO_MODEL, None, "lmstudio")
        return self._ollama()

    # ── Groq ─────────────────────────────────────────────
    def _groq(self):
        if GROQ_API_KEY == "your_groq_api_key_here":
            return False, "Groq key not set."

        model = GROQ_ROT.next_available()
        if model is None:
            secs = min(COOLDOWN.secs_until(f"groq:{m}") for m in GROQ_ROT.all_models())
            return False, f"All Groq models rate-limited ({secs:.0f}s)."

        msgs = [
            {"role": "system", "content": self.system},
            {"role": "user",   "content": self.prompt},
        ]
        self.used_provider = "groq"
        self.used_model    = model
        self.provider_info.emit(f"groq:{model}")

        if GROQ_SDK:
            try:
                client = GroqClient(api_key=GROQ_API_KEY)
                stream = client.chat.completions.create(
                    model=model, messages=msgs,
                    stream=True, max_tokens=1024, temperature=0.2,
                )
                for chunk in stream:
                    t = chunk.choices[0].delta.content or ""
                    if t:
                        self.full_response += t
                        self.chunk_received.emit(t)
                return True, ""
            except Exception as exc:
                e = str(exc)
                if "429" in e or "rate" in e.lower():
                    GROQ_ROT.mark_limited(model)
                    return self._groq()
                print(f"[WARN] Groq SDK: {exc}")

        ok, err = self._http(GROQ_API_URL, model, GROQ_API_KEY, msgs, "groq")
        if not ok and "rate" in err.lower():
            GROQ_ROT.mark_limited(model)
            return self._groq()
        return ok, err

    # ── Mistral ──────────────────────────────────────────
    def _mistral(self):
        if MISTRAL_API_KEY == "your_mistral_api_key_here":
            return False, "Mistral key not set."

        model = MISTRAL_ROT.next_available()
        if model is None:
            secs = min(COOLDOWN.secs_until(f"mistral:{m}") for m in MISTRAL_ROT.all_models())
            return False, f"All Mistral models rate-limited ({secs:.0f}s)."

        msgs = [
            {"role": "system", "content": self.system},
            {"role": "user",   "content": self.prompt},
        ]
        self.used_provider = "mistral"
        self.used_model    = model
        self.provider_info.emit(f"mistral:{model}")

        if MISTRAL_SDK:
            try:
                client = MistralClient(api_key=MISTRAL_API_KEY)
                with client.chat.stream(model=model, messages=msgs, max_tokens=1024) as stream:
                    for event in stream:
                        try:
                            delta = event.data.choices[0].delta.content
                        except Exception:
                            delta = None
                        if delta:
                            self.full_response += delta
                            self.chunk_received.emit(delta)
                return True, ""
            except Exception as exc:
                e = str(exc)
                if "429" in e or "rate" in e.lower():
                    MISTRAL_ROT.mark_limited(model)
                    return self._mistral()
                print(f"[WARN] Mistral SDK: {exc}")

        ok, err = self._http(MISTRAL_API_URL, model, MISTRAL_API_KEY, msgs, "mistral")
        if not ok and "rate" in err.lower():
            MISTRAL_ROT.mark_limited(model)
            return self._mistral()
        return ok, err

    # ── Ollama ───────────────────────────────────────────
    def _ollama(self):
        self.used_provider = "ollama"
        self.used_model    = OLLAMA_MODEL
        self.provider_info.emit(f"ollama:{OLLAMA_MODEL}")
        payload = {
            "model": OLLAMA_MODEL, "prompt": self.prompt,
            "system": self.system, "stream": True,
            "options": {"temperature": 0.2, "num_predict": 1024},
        }
        try:
            with requests.post(OLLAMA_URL, json=payload, stream=True, timeout=90) as r:
                r.raise_for_status()
                for line in r.iter_lines():
                    if not line: continue
                    d = json.loads(line)
                    t = d.get("response", "")
                    if t:
                        self.full_response += t
                        self.chunk_received.emit(t)
                    if d.get("done"): break
            return True, ""
        except requests.exceptions.ConnectionError:
            return False, "Ollama not running."
        except Exception as exc:
            return False, str(exc)

    # ── LM Studio / generic ──────────────────────────────
    def _openai_compat(self, url, model, key, label):
        self.used_provider = label
        self.used_model    = model
        self.provider_info.emit(f"{label}:{model}")
        msgs = [
            {"role": "system", "content": self.system},
            {"role": "user",   "content": self.prompt},
        ]
        return self._http(url, model, key, msgs, label)

    # ── Shared HTTP streaming ────────────────────────────
    def _http(self, url, model, key, msgs, label=""):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        payload = {"model": model, "messages": msgs,
                   "stream": True, "max_tokens": 1024, "temperature": 0.2}
        try:
            with requests.post(url, json=payload, headers=headers,
                               stream=True, timeout=90) as r:
                if r.status_code == 429:
                    return False, f"rate limit {label}:{model}"
                r.raise_for_status()
                for line in r.iter_lines():
                    if not line: continue
                    raw = line.decode("utf-8")
                    if not raw.startswith("data: "): continue
                    chunk = raw[6:]
                    if chunk.strip() == "[DONE]": break
                    try:
                        t = (json.loads(chunk)
                             .get("choices", [{}])[0]
                             .get("delta", {})
                             .get("content", ""))
                        if t:
                            self.full_response += t
                            self.chunk_received.emit(t)
                    except json.JSONDecodeError:
                        continue
            return True, ""
        except requests.exceptions.ConnectionError:
            return False, f"Cannot reach {url}"
        except requests.exceptions.Timeout:
            return False, f"{label} timeout"
        except Exception as exc:
            return False, str(exc)



# ─────────────────────────────────────────────────────────
#  Auto-detect worker  (runs OCR in thread pool)
# ─────────────────────────────────────────────────────────
#  Auto-detect worker — ultra-responsive rewrite
#  Logic:
#    1. Poll every AUTO_POLL seconds (now 1s)
#    2. Any meaningful change → start debounce timer
#    3. After AUTO_DEBOUNCE seconds of stability OR
#       if change is large enough → fire immediately
#    4. Never block on a running AI query — queue latest text
# ─────────────────────────────────────────────────────────
class AutoDetectWorker(QThread):
    question_changed = pyqtSignal(str)
    status_update    = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running      = True
        self._last_sent    = ""   # last text we actually sent to AI
        self._last_ocr     = ""   # last OCR result (may not have been sent)
        self._pending_text = ""
        self._pending_time = 0.0
        self._lock         = threading.Lock()

    def run(self):
        self.status_update.emit("👁 Auto: watching")
        while self._running:
            t0 = time.time()

            try:
                future = _ocr_pool.submit(capture_screen_text)
                cur    = future.result(timeout=20)
            except Exception as exc:
                self.status_update.emit(f"OCR err: {exc}")
                time.sleep(AUTO_POLL)
                continue

            if cur:
                self._process(cur)

            # Sleep only the remaining time of the poll interval
            elapsed = time.time() - t0
            sleep_t = max(0.1, AUTO_POLL - elapsed)
            time.sleep(sleep_t)

    def _process(self, cur: str):
        now = time.time()

        # Nothing changed at all
        if cur == self._last_ocr:
            # But check if a pending debounce has expired
            if self._pending_text and (now - self._pending_time) >= AUTO_DEBOUNCE:
                self._fire(self._pending_text)
            return

        self._last_ocr = cur

        sim     = text_sim(self._last_sent, cur)
        ch_diff = abs(len(cur) - len(self._last_sent))

        # Not enough change — ignore
        if sim >= AUTO_SIM and ch_diff < AUTO_MIN_CHARS:
            return

        # Large change (>40% different or >200 chars) — fire immediately, no debounce
        if sim < 0.60 or ch_diff > 200:
            self.status_update.emit("👁 Big change — firing!")
            self._fire(cur)
            return

        # Medium change — start/update debounce
        self._pending_text = cur
        self._pending_time = now
        self.status_update.emit("👁 Change detected — debouncing…")

        # If debounce already expired (fast screen), fire now
        if (now - self._pending_time) >= AUTO_DEBOUNCE:
            self._fire(cur)

    def _fire(self, text: str):
        self._last_sent    = text
        self._pending_text = ""
        self.status_update.emit("👁 Querying AI…")
        self.question_changed.emit(text)

    def reset_baseline(self, text: str = ""):
        with self._lock:
            self._last_sent = text
            self._last_ocr  = text
            self._pending_text = ""

    def stop(self):
        self._running = False


# ─────────────────────────────────────────────────────────
#  Main window
# ─────────────────────────────────────────────────────────
class GhostOverlay(QMainWindow):

    def __init__(self):
        super().__init__()
        self._worker            = None
        self._auto_worker       = None
        self._hwnd_done         = False
        self._ctrl_pressed      = False
        self._dragging          = False
        self._active_provider   = ACTIVE_PROVIDER
        self._chat_history      = []
        self._chunk_buf         = ""
        self._queued_text       = ""

        # Trigger mode toggles — all independent, any combo works simultaneously
        self._mode_auto   = AUTO_ENABLED   # screen change detection
        self._mode_hotkey = True           # alt / configured key
        self._mode_edge   = True           # cursor at right edge

        self._build_ui()
        self._start_ctrl_monitor()
        if self._mode_auto:
            self._start_auto_detect()

    # ── UI ───────────────────────────────────────────────
    def _build_ui(self):
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setWindowTitle(STEALTH_TITLE)

        scr = QApplication.primaryScreen().geometry()
        self.setGeometry(
            scr.width() - OVERLAY_WIDTH - OVERLAY_X_OFF,
            int(scr.height() * OVERLAY_Y_PCT),
            OVERLAY_WIDTH,
            int(scr.height() * OVERLAY_H_PCT),
        )

        c = QWidget(); c.setObjectName("c")
        c.setStyleSheet("""
            QWidget#c {
                background: rgba(10,14,24,232);
                border-radius: 14px;
                border: 1px solid rgba(70,110,200,110);
            }
        """)
        self.setCentralWidget(c)
        lay = QVBoxLayout(c)
        lay.setContentsMargins(11, 9, 11, 9)
        lay.setSpacing(5)

        # drag bar
        self.drag_bar = QWidget()
        self.drag_bar.setFixedHeight(20)
        self.drag_bar.setStyleSheet(
            "QWidget{background:rgba(28,38,68,200);border-radius:4px;}"
        )
        dl = QHBoxLayout(self.drag_bar)
        dl.setContentsMargins(8, 0, 8, 0)
        dl.addWidget(self._lbl(f"⠿ Drag  |  Ctrl = interact  |  {SNAP_KEY.upper()} = snap", "9px",
                               "rgba(110,130,170,170)"))
        lay.addWidget(self.drag_bar)

        hdr = self._lbl("👻 GhostOverlay  •  AI Interview", "12px",
                        "rgba(110,170,255,240)", bold=True)
        hdr.setAlignment(Qt.AlignCenter)
        lay.addWidget(hdr)

        # GPU badge
        gpu_color = "rgba(80,215,115,200)" if GPU_AVAILABLE else "rgba(180,100,80,180)"
        gpu_text  = ("⚡ GPU OCR" if GPU_AVAILABLE else "🖥 CPU OCR") + \
                    (" (EasyOCR)" if EASYOCR_AVAILABLE else " (Tesseract)")
        self.gpu_lbl = self._lbl(gpu_text, "8px", gpu_color)
        self.gpu_lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.gpu_lbl)

        # provider row
        pr = QHBoxLayout()
        pr.addWidget(self._lbl("Provider:", "9px"))
        self.provider_combo = QComboBox()
        self.provider_combo.addItems([
            "Groq  (fast cloud)",
            "Mistral  (cloud)",
            "Ollama  (local)",
            "LM Studio  (local)",
        ])
        self.provider_combo.setCurrentIndex(
            {"groq": 0, "mistral": 1, "ollama": 2, "lmstudio": 3}
            .get(self._active_provider, 0)
        )
        self.provider_combo.setStyleSheet(self._combo_css())
        self.provider_combo.currentIndexChanged.connect(self._on_provider)
        pr.addWidget(self.provider_combo, stretch=1)
        lay.addLayout(pr)

        self.model_label = self._lbl(
            f"Model: {GROQ_MODELS[0]}", "8px", "rgba(100,190,130,180)"
        )
        self.model_label.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.model_label)

        # ── Trigger mode toggles ──────────────────────────
        trow = QHBoxLayout(); trow.setSpacing(4)
        trow.addWidget(self._lbl("Triggers:", "8px", "rgba(150,160,190,180)"))

        self.btn_auto   = self._toggle_btn("👁 Auto",   self._mode_auto,   self._toggle_auto)
        self.btn_hotkey = self._toggle_btn(f"⌨ {SNAP_KEY.upper()}", self._mode_hotkey, self._toggle_hotkey)
        self.btn_edge   = self._toggle_btn("🖱 Click",  self._mode_edge,   self._toggle_edge)

        trow.addWidget(self.btn_auto)
        trow.addWidget(self.btn_hotkey)
        trow.addWidget(self.btn_edge)
        trow.addStretch()
        lay.addLayout(trow)

        self.auto_lbl = self._lbl("", "8px", "rgba(80,215,115,200)")
        self.auto_lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.auto_lbl)
        self._refresh_mode_status()

        # output
        self.output = QTextEdit()
        self.output.setReadOnly(True)
        self.output.setLineWrapMode(QTextEdit.WidgetWidth)
        self.output.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.output.setStyleSheet("""
            QTextEdit {
                background: rgba(5,9,18,215);
                color: rgba(215,230,255,240);
                border: none; border-radius: 8px;
                font-family: 'Cascadia Code','Consolas','Segoe UI',monospace;
                font-size: 11px; padding: 12px; line-height: 1.65;
            }
            QScrollBar:vertical {
                background: rgba(12,18,32,140); width:7px; border-radius:3px;
            }
            QScrollBar::handle:vertical {
                background: rgba(70,120,210,170); border-radius:3px; min-height:18px;
            }
            QScrollBar::handle:vertical:hover { background:rgba(90,150,255,210); }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
        """)
        self.output.setFont(QFont("Segoe UI", 10))
        self.output.viewport().installEventFilter(self)
        self.output.insertHtml(
            '<div style="text-align:center;color:#60A5FA;margin:18px;font-size:12px;">'
            '✨ Watching screen — no interaction needed</div>'
        )
        lay.addWidget(self.output, stretch=1)

        # buttons
        ar = QHBoxLayout(); ar.setSpacing(5)
        self._add_btn(ar, "📸 Snap",    "#1E3A8A", "#2563EB", self._manual_snap)
        self._add_btn(ar, "🗑 Clear",   "#1F2937", "#374151", self._clear)
        self._add_btn(ar, "📜 History", "#451A03", "#78350F", self._show_history)
        cb = QPushButton("✕"); cb.setFixedWidth(28)
        cb.setStyleSheet(self._btn_css("#7F1D1D", "#991B1B"))
        cb.clicked.connect(self.close)
        ar.addWidget(cb)
        lay.addLayout(ar)

        # status + opacity
        br = QHBoxLayout()
        self.status_lbl = self._lbl("Initialising…", "9px", "rgba(90,200,110,220)")
        br.addWidget(self.status_lbl, stretch=1)
        br.addWidget(self._lbl("Opacity:", "8px"))
        self.op_sl = QSlider(Qt.Horizontal)
        self.op_sl.setMinimum(20); self.op_sl.setMaximum(100)
        self.op_sl.setValue(DEFAULT_OPACITY); self.op_sl.setFixedWidth(65)
        self.op_sl.setStyleSheet("""
            QSlider::groove:horizontal{background:rgba(40,50,80,130);height:3px;
                border-radius:2px;}
            QSlider::handle:horizontal{background:rgba(90,170,255,200);width:11px;
                margin:-4px 0;border-radius:6px;}
        """)
        self.op_sl.valueChanged.connect(lambda v: self.setWindowOpacity(v / 100))
        br.addWidget(self.op_sl)
        lay.addLayout(br)

        self.setWindowOpacity(DEFAULT_OPACITY / 100)



    # ── Widget helpers ────────────────────────────────────
    def _lbl(self, text, size="10px", color="rgba(200,210,240,200)", bold=False):
        l = QLabel(text)
        fw = "bold" if bold else "normal"
        l.setStyleSheet(f"color:{color};font-size:{size};font-weight:{fw};")
        return l

    def _toggle_btn(self, label: str, active: bool, slot) -> QPushButton:
        """Small two-state toggle button."""
        b = QPushButton(label)
        b.setCheckable(True)
        b.setChecked(active)
        b.setFixedHeight(22)
        b.clicked.connect(slot)
        self._apply_toggle_style(b, active)
        return b

    def _apply_toggle_style(self, btn: QPushButton, active: bool):
        if active:
            btn.setStyleSheet(
                "QPushButton{background:rgba(30,80,40,220);color:rgba(100,240,130,240);"
                "border:1px solid rgba(60,180,80,160);border-radius:4px;"
                "padding:2px 7px;font-size:9px;font-weight:bold;}"
                "QPushButton:hover{background:rgba(40,110,55,230);}"
            )
        else:
            btn.setStyleSheet(
                "QPushButton{background:rgba(40,40,50,180);color:rgba(120,130,150,200);"
                "border:1px solid rgba(70,75,90,120);border-radius:4px;"
                "padding:2px 7px;font-size:9px;}"
                "QPushButton:hover{background:rgba(55,55,70,200);}"
            )

    # ── Mode toggles ─────────────────────────────────────
    def _toggle_auto(self):
        self._mode_auto = not self._mode_auto
        self._apply_toggle_style(self.btn_auto, self._mode_auto)
        if self._mode_auto:
            if self._auto_worker is None or not self._auto_worker.isRunning():
                self._start_auto_detect()
        else:
            if self._auto_worker:
                self._auto_worker.stop()
                self._auto_worker = None
        self._refresh_mode_status()

    def _toggle_hotkey(self):
        self._mode_hotkey = not self._mode_hotkey
        self._apply_toggle_style(self.btn_hotkey, self._mode_hotkey)
        if self._mode_hotkey:
            self._register_hotkeys()
        else:
            try:
                keyboard.remove_hotkey(SNAP_KEY)
            except Exception:
                pass
        self._refresh_mode_status()

    def _toggle_edge(self):
        self._mode_edge = not self._mode_edge
        self._apply_toggle_style(self.btn_edge, self._mode_edge)
        if self._mode_edge:
            self._setup_mouse_hook()
        else:
            try:
                if self._mouse_hook:
                    mouse.unhook(self._mouse_hook)
                    self._mouse_hook = None
            except Exception:
                pass
        self._refresh_mode_status()

    def _refresh_mode_status(self):
        parts = []
        if self._mode_auto:   parts.append("👁 Auto")
        if self._mode_hotkey: parts.append(f"⌨ {SNAP_KEY.upper()}")
        if self._mode_edge:   parts.append("🖱 Click")
        if parts:
            self.auto_lbl.setText("Active: " + "  •  ".join(parts))
            self.auto_lbl.setStyleSheet("color:rgba(80,215,115,200);font-size:8px;")
        else:
            self.auto_lbl.setText("⚠ All triggers OFF")
            self.auto_lbl.setStyleSheet("color:rgba(240,100,80,200);font-size:8px;")

    def _btn_css(self, bg, hov):
        return (f"QPushButton{{background:{bg};color:rgba(225,230,255,225);"
                f"border:1px solid rgba(180,200,255,50);border-radius:5px;"
                f"padding:5px 8px;font-size:10px;font-weight:bold;}}"
                f"QPushButton:hover{{background:{hov};}}")

    def _add_btn(self, layout, label, bg, hov, slot):
        b = QPushButton(label)
        b.setStyleSheet(self._btn_css(bg, hov))
        b.clicked.connect(slot)
        layout.addWidget(b)

    def _combo_css(self):
        return """
            QComboBox{background:rgba(20,30,55,200);color:rgba(195,210,255,220);
                border:1px solid rgba(70,100,190,100);border-radius:4px;
                padding:2px 7px;font-size:9px;}
            QComboBox::drop-down{border:none;}
            QComboBox QAbstractItemView{background:rgba(12,18,38,240);
                color:rgba(195,210,255,220);
                selection-background-color:rgba(50,90,190,200);}
        """

    # ── Events ───────────────────────────────────────────
    def eventFilter(self, obj, event):
        if obj == self.output.viewport() and event.type() == event.Wheel:
            sb = self.output.verticalScrollBar()
            sb.setValue(sb.value() - event.angleDelta().y() // 3)
            return True
        return super().eventFilter(obj, event)

    def nativeEvent(self, eventType, message):
        if eventType == b"windows_generic_MSG":
            msg = ctypes.wintypes.MSG.from_address(int(message))
            if msg.message == WM_MOUSEWHEEL:
                d  = ctypes.c_short(msg.wParam >> 16).value
                sb = self.output.verticalScrollBar()
                sb.setValue(sb.value() - d // 3)
                return True, 0
        return super().nativeEvent(eventType, message)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._hwnd_done:
            apply_stealth(int(self.winId()), click_through=True)
            self._hwnd_done = True

    # ── Ctrl monitor ─────────────────────────────────────
    def _start_ctrl_monitor(self):
        self._ctrl_tmr = QTimer(self)
        self._ctrl_tmr.timeout.connect(self._check_ctrl)
        self._ctrl_tmr.start(50)
        self._register_hotkeys()
        # Edge / click trigger state
        scr = QApplication.primaryScreen().geometry()
        self._screen_w        = scr.width()
        self._edge_triggered  = False   # debounce: ignore until mouse moves away
        self._mouse_hook      = None
        self._setup_mouse_hook()

    def _setup_mouse_hook(self):
        """Hook global mouse clicks. Fires snap when click is in right half of screen."""
        try:
            if self._mouse_hook:
                mouse.unhook(self._mouse_hook)
            self._mouse_hook = mouse.on_click(self._on_mouse_click)
        except Exception as exc:
            print(f"[MOUSE] Hook failed: {exc}")

    def _on_mouse_click(self):
        """Called from mouse hook thread on any left click."""
        if not self._mode_edge:
            return
        try:
            x = mouse.get_position()[0]
        except Exception:
            return
        # Trigger only if click is in the right half of the screen
        if x >= self._screen_w // 2:
            QTimer.singleShot(0, self._edge_snap)

    def _edge_snap(self):
        """Qt-thread safe: fire snap from right-side click."""
        self._set_status("🖱 Right-click trigger!")
        self._manual_snap()

    def _register_hotkeys(self):
        """Register global hotkeys. Called once on startup."""
        try:
            keyboard.add_hotkey(SNAP_KEY, self._hotkey_snap, suppress=False)
            print(f"[HOTKEY] Snap key: {SNAP_KEY!r}")
        except Exception as exc:
            print(f"[HOTKEY] Failed to register {SNAP_KEY!r}: {exc}")

    def _hotkey_snap(self):
        """Called from keyboard thread — must bounce to Qt main thread."""
        if self._mode_hotkey:
            QTimer.singleShot(0, self._manual_snap)

    def _check_ctrl(self):
        p = (keyboard.is_pressed("ctrl") or keyboard.is_pressed("left ctrl")
             or keyboard.is_pressed("right ctrl"))
        if p != self._ctrl_pressed:
            self._ctrl_pressed = p
            apply_stealth(int(self.winId()), click_through=not p)
            self._set_status("Interactive — Ctrl held" if p else "Click-through")

    # ── Provider ─────────────────────────────────────────
    def _on_provider(self, idx: int):
        self._active_provider = ["groq","mistral","ollama","lmstudio"][idx]
        self._set_status(f"Provider -> {self._active_provider}")

    # ── Auto-detect ──────────────────────────────────────
    def _start_auto_detect(self):
        self._auto_worker = AutoDetectWorker()
        self._auto_worker.question_changed.connect(self._on_auto_detect)
        self._auto_worker.status_update.connect(self.auto_lbl.setText)
        self._auto_worker.start()

    def _on_auto_detect(self, text: str):
        if not self._mode_auto:
            return
        if self._worker and self._worker.isRunning():
            self._queued_text = text
            self.auto_lbl.setText("👁 Queued — waiting for AI…")
            return
        self._queued_text = ""
        self._start_query(text, "auto")

    # ── Manual snap ──────────────────────────────────────
    def _manual_snap(self):
        if self._worker and self._worker.isRunning():
            self._set_status("Running — please wait…"); return
        self._set_status("Capturing…")
        QApplication.processEvents()
        try:
            # Run OCR in thread pool to keep UI responsive
            future = _ocr_pool.submit(capture_screen_text)
            text   = future.result(timeout=30)
        except Exception as exc:
            self._err(f"Capture: {exc}"); return
        if not text:
            if TEST_MODE:
                text = "Write a Python function to find two sum in an array."
            else:
                self._err("No text detected."); return
        if self._auto_worker:
            self._auto_worker.reset_baseline(text)
        self._start_query(text, "manual")

    # ── Start AI query ────────────────────────────────────
    def _start_query(self, screen_text: str, source: str):
        self.output.clear()
        self._chunk_buf = ""
        ts  = datetime.datetime.now().strftime("%H:%M:%S")
        ico = "📸" if source == "manual" else "🔄"

        # Classify question type
        q_type  = classify_question(screen_text)
        q_icon  = QT_ICONS[q_type]
        system  = _PROMPTS[q_type]
        prompt  = _build_prompt(q_type, screen_text)

        self.output.insertHtml(
            f'<div style="color:#6B7280;font-size:9px;margin:3px 0;">'
            f'{ico} {source} — {ts} — {len(screen_text)} chars</div>'
        )
        # Question type badge
        badge_colors = {
            QT_MCQ:        ("#1e3a5f", "#60A5FA"),
            QT_CODING:     ("#1a3a1a", "#4ADE80"),
            QT_MATH:       ("#3a2a00", "#FBBF24"),
            QT_TRUEFALSE:  ("#2a1a3a", "#C084FC"),
            QT_CONCEPTUAL: ("#1a2a3a", "#7DD3FC"),
        }
        bg, fg = badge_colors.get(q_type, ("#1a2a3a", "#7DD3FC"))
        self.output.insertHtml(
            f'<div style="background:{bg};color:{fg};font-weight:bold;'
            f'font-size:10px;padding:3px 8px;border-radius:4px;'
            f'margin:3px 0;display:inline-block;">{q_icon}</div>'
        )
        self.output.insertHtml(
            '<div style="color:#60A5FA;font-weight:bold;'
            'font-size:12px;margin:4px 0 4px 0;">🤖 AI</div>'
        )

        self._worker = AIWorker(prompt, system, self._active_provider)
        self._worker.chunk_received.connect(self._on_chunk)
        self._worker.finished.connect(self._on_done)
        self._worker.error.connect(self._on_ai_error)
        self._worker.provider_info.connect(self._on_prov_info)
        self._worker.start()

    def _on_prov_info(self, info: str):
        self.model_label.setText(f"Model: {info}")
        self._set_status(f"Querying {info}…")

    # ── Streaming ────────────────────────────────────────
    def _on_chunk(self, text: str):
        self._chunk_buf += text
        if (text[-1:] in " \n.,!?:;)]}") or len(self._chunk_buf) > 60:
            self._flush()

    def _flush(self):
        if not self._chunk_buf: return
        cur = self.output.textCursor()
        cur.movePosition(cur.End)
        cur.insertHtml(self._fmt(self._chunk_buf))
        self.output.setTextCursor(cur)
        self.output.ensureCursorVisible()
        self._chunk_buf = ""

    def _fmt(self, text: str) -> str:
        text = text.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")
        parts = []
        for line in text.split("\n"):
            s = line.strip()
            if not s:
                parts.append('<div style="height:4px;"></div>')
            elif line.startswith("    ") or line.startswith("\t"):
                parts.append(
                    '<div style="background:rgba(18,28,52,0.85);padding:4px 9px;'
                    'margin:2px 0;border-radius:4px;font-family:Consolas,monospace;'
                    'font-size:11px;color:#A5F3FC;white-space:pre-wrap;'
                    f'border-left:3px solid #3B82F6;">{line.replace(" ","&nbsp;")}</div>'
                )
            elif s.startswith("Question:"):
                parts.append(
                    f'<div style="color:#60A5FA;font-weight:bold;'
                    f'margin:5px 0 2px;font-size:11px;">{s}</div>'
                )
            elif s.startswith("Answer:"):
                parts.append(
                    f'<div style="color:#34D399;font-weight:bold;'
                    f'margin:4px 0 2px;font-size:11px;">{s}</div>'
                )
            else:
                parts.append(
                    f'<div style="margin:1px 0;color:#DDE4FF;line-height:1.5;'
                    f'font-size:11px;white-space:pre-wrap;">{line}</div>'
                )
        return "".join(parts)

    def _on_done(self):
        self._flush()
        cur = self.output.textCursor()
        cur.movePosition(cur.End)
        cur.insertHtml(
            '<div style="color:#2D3E60;margin:8px 0;font-size:9px;">'
            '────────────────────────</div>'
        )
        self.output.setTextCursor(cur)
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self._set_status(f"✓ {ts}")
        if self._worker and self._worker.full_response:
            self._chat_history.append({
                "ts":   ts,
                "prov": f"{self._worker.used_provider}:{self._worker.used_model}",
                "q":    self._worker.prompt[:180],
                "a":    self._worker.full_response,
            })
            if len(self._chat_history) > 25:
                self._chat_history.pop(0)

        # Fire queued text immediately if a new screen was detected while AI was busy
        if self._queued_text:
            queued = self._queued_text
            self._queued_text = ""
            self._start_query(queued, "auto")

    def _on_ai_error(self, msg: str):
        cur = self.output.textCursor()
        cur.movePosition(cur.End)
        cur.insertHtml(
            f'<div style="color:#F87171;margin:5px 0;font-size:10px;">⚠ {msg}</div>'
        )
        self.output.setTextCursor(cur)
        self._set_status("⚠ Error")

    # ── History ──────────────────────────────────────────
    def _show_history(self):
        self.output.clear()
        if not self._chat_history:
            self.output.insertHtml(
                '<div style="text-align:center;color:#A78BFA;margin:18px;">'
                '📜 No history yet</div>'
            ); return
        self.output.insertHtml(
            f'<div style="text-align:center;color:#60A5FA;font-weight:bold;'
            f'font-size:13px;margin:8px 0;">📜 {len(self._chat_history)} sessions</div>'
        )
        for i, s in enumerate(reversed(self._chat_history), 1):
            cur = self.output.textCursor(); cur.movePosition(cur.End)
            cur.insertHtml(
                f'<div style="background:rgba(22,32,56,0.5);padding:9px;'
                f'margin:5px 0;border-radius:5px;border-left:3px solid #60A5FA;">'
                f'<div style="color:#60A5FA;font-size:9px;margin-bottom:3px;">'
                f'#{i} — {s["ts"]} — {s["prov"]}</div>'
                f'<div style="color:#A78BFA;font-size:9px;">{s["q"][:110]}…</div>'
                f'<div style="color:#CBD5E1;font-size:10px;">{s["a"][:190]}…</div>'
                f'</div>'
            )
        self._set_status("History view")

    def _clear(self):
        self.output.clear(); self._chunk_buf = ""
        self.output.insertHtml(
            '<div style="text-align:center;color:#60A5FA;margin:18px;">'
            '✨ Watching…</div>'
        )
        self._set_status("Cleared")

    def _err(self, msg: str):
        self.output.insertHtml(
            f'<div style="color:#F87171;margin:5px 0;font-size:10px;">⚠ {msg}</div>'
        )
        self._set_status(f"⚠ {msg}")

    def _set_status(self, msg: str):
        self.status_lbl.setText(msg)

    # ── Drag ─────────────────────────────────────────────
    def mousePressEvent(self, e):
        if not self._ctrl_pressed: e.ignore(); return
        if (e.button() == Qt.LeftButton
                and self.drag_bar.geometry().contains(e.pos())):
            self._drag_pos = e.globalPos() - self.frameGeometry().topLeft()
            self._dragging = True

    def mouseMoveEvent(self, e):
        if not self._ctrl_pressed: e.ignore(); return
        if self._dragging and e.buttons() == Qt.LeftButton and hasattr(self,"_drag_pos"):
            self.move(e.globalPos() - self._drag_pos)

    def mouseReleaseEvent(self, e):
        if not self._ctrl_pressed: e.ignore(); return
        self._dragging = False

    # ── Close ─────────────────────────────────────────────
    def closeEvent(self, event):
        if hasattr(self, "_ctrl_tmr"): self._ctrl_tmr.stop()
        if self._auto_worker:          self._auto_worker.stop()
        if self._worker and self._worker.isRunning(): self._worker.terminate()
        _ocr_pool.shutdown(wait=False)
        keyboard.unhook_all()
        try:
            mouse.unhook_all()
        except Exception:
            pass
        super().closeEvent(event)



# ─────────────────────────────────────────────────────────
#  Entry point
# ─────────────────────────────────────────────────────────
def main():
    print("=" * 62)
    print("  GhostOverlay — GPU-Accelerated Ultimate Speed Edition")
    print("=" * 62)

    if sys.platform != "win32":
        print("[ERROR] Windows required."); sys.exit(1)

    check_windows_version()
    if not check_admin():
        print("[WARN] Not Administrator — stealth may be partial.")

    # Initialise GPU + EasyOCR (blocking, done once before UI starts)
    print("[INIT] Detecting GPU and loading OCR engine…")
    _init_gpu()

    try:
        print(f"[OK] Tesseract {pytesseract.get_tesseract_version()}")
    except pytesseract.TesseractNotFoundError:
        if TEST_MODE:
            print("[TEST] Skipping Tesseract check.")
        elif not EASYOCR_AVAILABLE:
            print("[ERROR] Neither EasyOCR nor Tesseract found.")
            sys.exit(1)
        else:
            print("[OK] Tesseract not found but EasyOCR is active — continuing.")

    ocr_engine = "EasyOCR (GPU)" if (EASYOCR_AVAILABLE and GPU_AVAILABLE) \
            else "EasyOCR (CPU)" if EASYOCR_AVAILABLE \
            else "Tesseract"

    print(f"\n  OCR engine    : {ocr_engine}")
    print(f"  Snap hotkey   : {SNAP_KEY}")
    print(f"  Groq models   : {' -> '.join(GROQ_MODELS)}")
    print(f"  Mistral models: {' -> '.join(MISTRAL_MODELS)}")
    print(f"  Fallback chain: {' -> '.join(FALLBACK_CHAIN)}")
    print(f"  Rate cooldown : {RATE_COOLDOWN}s per model")
    print(f"  OCR scale     : {OCR_SCALE}x  (max {OCR_MAX_WIDTH}px wide)")
    print(f"  Auto-detect   : {'ON' if AUTO_ENABLED else 'OFF'}"
          f"  poll={AUTO_POLL}s  debounce={AUTO_DEBOUNCE}s\n")

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(True)

    overlay = GhostOverlay()
    overlay.show()

    print("  Running — Ctrl+C or [x] to quit.\n")
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
