# -*- coding: utf-8 -*-
"""
GhostOverlay - Invisible AI Interview Assistant
GPU-Accelerated Ultimate Speed Edition v2:
  - Smart question classifier: MCQ / Coding / Conceptual / Math / True-False
    + System Design / Project / Pipeline (NEW)
  - Per-type system prompts + per-type temperature tuning (NEW)
  - Per-type auto token budget — no manual slider needed (NEW)
  - Project Portfolio system — auto-injects your real project details into answers (NEW)
  - Answer Cache (LRU) — instant replay for near-duplicate questions (NEW)
  - OCR Quality Guard — skips garbled captures before wasting an LLM call (NEW)
  - Speak Mode — reformats answers as natural spoken bullet sentences (NEW)
  - Live incremental streaming render — text appears as it streams, code blocks held safe (NEW)
  - Priority model selector: stays on best model, advances only on rate-limit
  - GPU OCR via EasyOCR (CUDA) with auto-fallback to Tesseract
  - Numpy-accelerated image preprocessing
  - Automatic provider fallback chain: Groq -> Mistral -> Ollama
  - Per-model cooldown tracker
  - Parallel OCR pipeline with ThreadPoolExecutor
  - Zero-interaction auto screen-change detection
  - Enhanced stealth (WDA_EXCLUDEFROMCAPTURE + click-through)
  - Projects editor UI — edit all project details without touching JSON (NEW)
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
        import easyocr, warnings as _w, ctypes as _ct, io as _io

        def _silence_console(fn):
            """
            Redirect the Win32 console stdout handle to NUL around fn().
            This catches DLL-level writes that bypass Python's sys.stdout/stderr.
            """
            kernel32   = _ct.windll.kernel32
            INVALID    = _ct.c_void_p(-1).value
            STD_OUT    = -11
            STD_ERR    = -12
            old_out    = kernel32.GetStdHandle(STD_OUT)
            old_err    = kernel32.GetStdHandle(STD_ERR)
            nul        = kernel32.CreateFileW(
                "NUL", 0x40000000, 0, None, 3, 0x80, None
            )
            if nul != INVALID:
                kernel32.SetStdHandle(STD_OUT, nul)
                kernel32.SetStdHandle(STD_ERR, nul)
            try:
                return fn()
            finally:
                if nul != INVALID:
                    kernel32.SetStdHandle(STD_OUT, old_out)
                    kernel32.SetStdHandle(STD_ERR, old_err)
                    kernel32.CloseHandle(nul)

        with _w.catch_warnings():
            _w.simplefilter("ignore")
            _easy_reader = _silence_console(
                lambda: easyocr.Reader(["en"], gpu=GPU_AVAILABLE, verbose=False, quantize=True)
            )
        EASYOCR_AVAILABLE = True
        mode = "GPU ⚡" if GPU_AVAILABLE else "CPU"
        print(f"[OCR] EasyOCR ready ({mode})")
        # Warm-up: run a blank image through the model to eliminate cold-start penalty
        try:
            _easy_reader.readtext(np.zeros((8, 8, 3), dtype=np.uint8), detail=0)
            print("[OCR] EasyOCR warm-up complete")
        except Exception:
            pass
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

try:
    user32 = ctypes.windll.user32
except Exception:
    user32 = None

class _AccentPolicy(ctypes.Structure):
    _fields_ = [("AccentState", ctypes.c_uint), ("AccentFlags", ctypes.c_uint), ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_uint)]
class _WindowCompositionAttributeData(ctypes.Structure):
    _fields_ = [("Attribute", ctypes.c_int), ("Data", ctypes.POINTER(_AccentPolicy)), ("SizeOfData", ctypes.c_uint)]

def _apply_blur(hwnd):
    if user32:
        try:
            accent = _AccentPolicy()
            accent.AccentState = 3  # ACCENT_ENABLE_BLURBEHIND
            accent.AccentFlags = 0
            accent.GradientColor = 0
            accent.AnimationId = 0
            data = _WindowCompositionAttributeData()
            data.Attribute = 19  # WCA_ACCENT_POLICY
            data.Data = ctypes.pointer(accent)
            data.SizeOfData = ctypes.sizeof(accent)
            user32.SetWindowCompositionAttribute(int(hwnd), ctypes.pointer(data))
        except Exception:
            pass

def _apply_stealth(hwnd):
    """Apply WDA_EXCLUDEFROMCAPTURE to hide the window from screen sharing."""
    if user32:
        try:
            user32.SetWindowDisplayAffinity(int(hwnd), WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass

_ocr_pool = ThreadPoolExecutor(max_workers=4)  # more workers for parallel OCR

# ─────────────────────────────────────────────────────────
#  Persistent HTTP session pool — keep-alive saves 50-80ms per call
# ─────────────────────────────────────────────────────────
_HTTP_SESSIONS: dict = {}
_SESSION_LOCK  = threading.Lock()

def _get_session(label: str) -> "requests.Session":
    with _SESSION_LOCK:
        if label not in _HTTP_SESSIONS:
            s = requests.Session()
            s.headers.update({"Connection": "keep-alive"})
            adapter = requests.adapters.HTTPAdapter(
                pool_connections=4, pool_maxsize=8, max_retries=0
            )
            s.mount("https://", adapter)
            s.mount("http://",  adapter)
            _HTTP_SESSIONS[label] = s
        return _HTTP_SESSIONS[label]

def prewarm_connections():
    """Fire a 1-token dummy request to Groq on startup to pre-establish TCP/TLS."""
    def _do():
        if not GROQ_API_KEYS:
            return
        key = next((k for k in GROQ_API_KEYS if "your_" not in k), None)
        if not key:
            return
        # Use the configured voice model (fastest) — falls back to first available model
        model = GROQ_VOICE_MODEL if GROQ_VOICE_MODEL in GROQ_MODELS else (GROQ_MODELS[0] if GROQ_MODELS else "llama-3.1-8b-instant")
        try:
            sess = _get_session("groq")
            sess.post(
                "https://api.groq.com/openai/v1/chat/completions",
                json={"model": model,
                      "messages": [{"role": "user", "content": "hi"}],
                      "max_tokens": 1, "stream": False},
                headers={"Authorization": f"Bearer {key}",
                         "Content-Type": "application/json"},
                timeout=8,
            )
            print("[PREWARM] Groq connection warmed ✓")
        except Exception as e:
            print(f"[PREWARM] {e}")
    threading.Thread(target=_do, daemon=True).start()

# ─────────────────────────────────────────────────────────
#  App Data Directories
# ─────────────────────────────────────────────────────────
import os
import shutil

def get_app_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

def get_data_dir():
    # Use APPDATA (roaming) so user data follows the user across machines
    appdata = os.getenv('APPDATA') or os.getenv('LOCALAPPDATA') or os.path.expanduser('~')
    data_dir = os.path.join(appdata, 'GhostOverlay')
    os.makedirs(data_dir, exist_ok=True)
    return data_dir

APP_DIR = get_app_dir()
DATA_DIR = get_data_dir()

# ─────────────────────────────────────────────────────────
#  Logging Setup
# ─────────────────────────────────────────────────────────
import logging
log_file = os.path.join(DATA_DIR, "ghostoverlay.log")
handlers_list = [logging.FileHandler(log_file, encoding='utf-8', mode='a')]
if sys.__stdout__ is not None:
    handlers_list.append(logging.StreamHandler(sys.__stdout__))

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=handlers_list
)
class LogRedirect:
    def __init__(self, logger, level):
        self.logger = logger
        self.level = level
    def write(self, message):
        if message.rstrip() != "":
            self.logger.log(self.level, message.rstrip())
    def flush(self): pass

sys.stdout = LogRedirect(logging.getLogger(), logging.INFO)
sys.stderr = LogRedirect(logging.getLogger(), logging.ERROR)

# ─────────────────────────────────────────────────────────
#  Config loader
# ─────────────────────────────────────────────────────────
CONFIG_FILE = os.path.join(DATA_DIR, "config.ini")
if not os.path.exists(CONFIG_FILE):
    base_config = os.path.join(APP_DIR, "config.ini")
    if os.path.exists(base_config):
        shutil.copy(base_config, CONFIG_FILE)
    else:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            f.write("[System]\nstealth_title = Host Process\n")

# Seed bundled JSON defaults to DATA_DIR on first run (no-op if already present)
for _seed_name in ("profiles.json", "projects.json", "qa_config.json",
                   "ocr_region.json", "stories.json"):
    _dst = os.path.join(DATA_DIR, _seed_name)
    if not os.path.exists(_dst):
        _src = os.path.join(APP_DIR, _seed_name)
        if os.path.exists(_src):
            shutil.copy(_src, _dst)

cfg = configparser.ConfigParser()
cfg.read(CONFIG_FILE, encoding="utf-8")

def _s(sec, key, fb=""):    return cfg.get(sec, key, fallback=fb)
def _b(sec, key, fb=False): return cfg.getboolean(sec, key, fallback=fb)
def _f(sec, key, fb=0.0):   return cfg.getfloat(sec, key, fallback=fb)
def _i(sec, key, fb=0):     return cfg.getint(sec, key, fallback=fb)
def _keys(sec, key, fb=""):
    """Parse comma-separated API keys, return list of non-empty stripped keys."""
    raw = cfg.get(sec, key, fallback=fb)
    return [k.strip() for k in raw.split(",") if k.strip()]

STEALTH_TITLE   = _s("System", "stealth_title", "Host Process")
TEST_MODE       = _b("System", "test_mode", False)
# Unified under FALLBACK_CHAIN near the bottom

# ── Groq ──────────────────────────────────────────────────
GROQ_API_KEYS   = _keys("Groq", "api_key", "your_groq_api_key_here")
GROQ_API_KEY    = GROQ_API_KEYS[0] if GROQ_API_KEYS else ""
GROQ_MODELS_RAW = _s("Groq", "models",
    "openai/gpt-oss-20b,llama-3.1-8b-instant,llama-3.3-70b-versatile,openai/gpt-oss-120b")
GROQ_MODELS     = [m.strip() for m in GROQ_MODELS_RAW.split(",") if m.strip()]
GROQ_API_URL    = "https://api.groq.com/openai/v1/chat/completions"
# Per-use-case model routing
GROQ_VOICE_MODEL   = _s("Groq", "voice_model",   "openai/gpt-oss-20b")
GROQ_GENERAL_MODEL = _s("Groq", "general_model",  "llama-3.3-70b-versatile")
GROQ_CODING_MODEL  = _s("Groq", "coding_model",   "openai/gpt-oss-120b")

# ── Gemini ────────────────────────────────────────────────
GEMINI_API_KEYS   = _keys("Gemini", "api_key", "your_gemini_api_key_here")
GEMINI_MODELS_RAW = _s("Gemini", "models",
    "gemini-2.5-flash,gemini-2.0-flash,gemini-2.5-pro")
GEMINI_MODELS     = [m.strip() for m in GEMINI_MODELS_RAW.split(",") if m.strip()]
GEMINI_VOICE_MODEL   = _s("Gemini", "voice_model",   "gemini-2.0-flash")
GEMINI_GENERAL_MODEL = _s("Gemini", "general_model",  "gemini-2.5-flash")
GEMINI_CODING_MODEL  = _s("Gemini", "coding_model",   "gemini-2.5-pro")

# ── Mistral ───────────────────────────────────────────────
MISTRAL_API_KEYS   = _keys("Mistral", "api_key", "your_mistral_api_key_here")
MISTRAL_API_KEY    = MISTRAL_API_KEYS[0] if MISTRAL_API_KEYS else ""
MISTRAL_MODELS_RAW = _s("Mistral", "models",
    "mistral-small-latest,mistral-large-latest,codestral-latest")
MISTRAL_MODELS  = [m.strip() for m in MISTRAL_MODELS_RAW.split(",") if m.strip()]
MISTRAL_API_URL = "https://api.mistral.ai/v1/chat/completions"
MISTRAL_VOICE_MODEL   = _s("Mistral", "voice_model",   "mistral-small-latest")
MISTRAL_GENERAL_MODEL = _s("Mistral", "general_model",  "mistral-large-latest")
MISTRAL_CODING_MODEL  = _s("Mistral", "coding_model",   "codestral-latest")

# ── AssemblyAI ────────────────────────────────────────────
ASSEMBLYAI_API_KEY = _s("AssemblyAI", "api_key", "your_assemblyai_api_key_here")
VOICE_DEVICE_INDEX = _i("AssemblyAI", "device_index", -1)
VOICE_LANGUAGE     = _s("AssemblyAI", "language", "en")

# ── Ollama / LM Studio ────────────────────────────────────
OLLAMA_URL      = _s("Ollama", "url", "http://localhost:11434/api/generate")
OLLAMA_MODEL    = _s("Ollama", "text_model", "gemma3:4b")
LMSTUDIO_URL    = _s("LMStudio", "url", "http://localhost:1234/v1/chat/completions")
LMSTUDIO_MODEL  = _s("LMStudio", "model", "local-model")

# ── OpenRouter (27+ free models, OpenAI-compatible) ───────
OPENROUTER_API_KEYS   = _keys("OpenRouter", "api_key", "your_openrouter_api_key_here")
OPENROUTER_MODELS_RAW = _s("OpenRouter", "models",
    "deepseek/deepseek-chat-v3-0324:free,meta-llama/llama-3.3-70b-instruct:free,"
    "qwen/qwen3-32b:free,google/gemma-3-27b-it:free")
OPENROUTER_MODELS = [m.strip() for m in OPENROUTER_MODELS_RAW.split(",") if m.strip()]
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"

# ── Cerebras (ultra-fast, OpenAI-compatible, free tier) ───
CEREBRAS_API_KEYS   = _keys("Cerebras", "api_key", "your_cerebras_api_key_here")
CEREBRAS_MODELS_RAW = _s("Cerebras", "models",
    "llama-3.3-70b,llama-3.1-8b")
CEREBRAS_MODELS = [m.strip() for m in CEREBRAS_MODELS_RAW.split(",") if m.strip()]
CEREBRAS_API_URL = "https://api.cerebras.ai/v1/chat/completions"

# ── NVIDIA NIM (1000 free credits, OpenAI-compatible, 100+ models) ──
NVIDIA_API_KEYS   = _keys("Nvidia", "api_key", "your_nvidia_api_key_here")
NVIDIA_MODELS_RAW = _s("Nvidia", "models",
    "meta/llama-3.3-70b-instruct,nvidia/llama-3.1-nemotron-ultra-253b-v1,"
    "meta/llama-3.1-8b-instruct")
NVIDIA_MODELS = [m.strip() for m in NVIDIA_MODELS_RAW.split(",") if m.strip()]
NVIDIA_API_URL = "https://integrate.api.nvidia.com/v1/chat/completions"

# ── Tesseract ─────────────────────────────────────────────
TESSERACT_PATH  = _s("Tesseract", "path", r"C:\Program Files\Tesseract-OCR\tesseract.exe")
pytesseract.pytesseract.tesseract_cmd = TESSERACT_PATH

# ── OCR ───────────────────────────────────────────────────
OCR_SCALE       = _f("OCR", "scale_factor", 0.6)
OCR_MAX_WIDTH   = _i("OCR", "max_width_px", 1600)
OCR_PSM         = _i("OCR", "tesseract_psm", 6)

# ── OCR Quality Guard thresholds (from config) ────────────
OCR_MIN_CHARS   = _i("OCRQuality", "min_chars", 20)
OCR_MIN_ALPHA   = _f("OCRQuality", "min_alpha_ratio", 0.45)
DARK_THRESHOLD  = _i("OCRQuality", "dark_threshold", 80)

# ── Paths ─────────────────────────────────────────────────
SCREENSHOT_DIR  = os.path.join(DATA_DIR, _s("Paths", "screenshot_dir", "screenshots"))
HISTORY_DIR     = os.path.join(DATA_DIR, _s("Paths", "history_dir", "history"))

# ── Auto-detect ───────────────────────────────────────────
AUTO_ENABLED    = _b("AutoDetect", "enabled", True)
AUTO_POLL       = _i("AutoDetect", "poll_interval", 3)
AUTO_MIN_CHARS  = _i("AutoDetect", "min_change_chars", 40)
AUTO_SIM        = _f("AutoDetect", "similarity_threshold", 0.85)
AUTO_DEBOUNCE   = _f("AutoDetect", "debounce_seconds", 1.5)

# ── Fallback chain ────────────────────────────────────────
FALLBACK_CHAIN_RAW = _s("Provider", "fallback_chain",
    "groq,mistral,gemini")
FALLBACK_CHAIN  = [p.strip() for p in FALLBACK_CHAIN_RAW.split(",") if p.strip()]
RATE_COOLDOWN   = _i("Provider", "rate_limit_cooldown_secs", 60)

# ── Overlay ───────────────────────────────────────────────
OVERLAY_WIDTH   = _i("Overlay", "width", 520)
OVERLAY_H_PCT   = _f("Overlay", "height_percent", 0.60)
OVERLAY_X_OFF   = _i("Overlay", "x_offset", 10)
OVERLAY_Y_PCT   = _f("Overlay", "y_offset_percent", 0.05)
DEFAULT_OPACITY = _i("Overlay", "default_opacity", 85)
OVERLAY_MIN_OP  = _i("Overlay", "min_opacity", 20)
OVERLAY_MAX_OP  = _i("Overlay", "max_opacity", 100)
OVERLAY_CORNER  = _i("Overlay", "corner_radius", 16)
OVERLAY_BORDER  = _i("Overlay", "border_width", 1)

# ── UI startup flags ──────────────────────────────────────
UI_ALWAYS_ON_TOP   = _b("UI", "always_on_top", True)
UI_START_MINIMIZED = _b("UI", "start_minimized", False)
UI_FONT_SIZE       = _i("UI", "font_size", 13)
UI_CODE_FONT       = _s("UI", "code_font", "Consolas")
UI_FONT            = _s("UI", "ui_font", "Segoe UI Variable")
UI_THEME           = _s("UI", "theme", "Liquid Glass")
UI_ANSWER_LENGTH   = _s("UI", "answer_length", "Detailed")
UI_SPEAK_MODE      = _b("UI", "speak_mode", True)
UI_VOICE_ON        = _b("UI", "voice_on", True)
UI_CLICK_TRIGGER   = _b("UI", "click_trigger", False)

# ── Hotkeys ───────────────────────────────────────────────
SNAP_KEY     = _s("Hotkeys",     "snap_key",      "alt")
PTT_KEY      = _s("Hotkeys",     "ptt_key",       "f9")
NEXT_Q_KEY   = _s("HotkeyExtras","next_question", "ctrl+shift+n")


# ─────────────────────────────────────────────────────────
#  KeyPool — cycles through multiple API keys per provider
#  Marks exhausted keys on 429, auto-recovers after cooldown
# ─────────────────────────────────────────────────────────
class KeyPool:
    """Thread-safe pool of API keys. Rotates on rate-limit, recovers after cooldown."""
    def __init__(self, keys: list, provider: str):
        self._keys     = [k for k in keys if k and "your_" not in k]
        self._provider = provider
        self._lock     = threading.Lock()
        self._limited  : dict = {}   # key -> time.monotonic() until available
        self._leased   : dict = {}   # key -> lease_expiry (TOCTOU fix)

    def available(self) -> str | None:
        """Return first non-limited, non-leased key, or None if all exhausted."""
        with self._lock:
            now = time.monotonic()
            for k in self._keys:
                if now >= self._limited.get(k, 0) and now >= self._leased.get(k, 0):
                    return k
        return None

    def acquire(self, lease_secs: int = 30) -> tuple[str, str] | tuple[None, None]:
        """Atomically reserve a key for up to lease_secs. Returns (key, token) or (None, None)."""
        with self._lock:
            now = time.monotonic()
            for k in self._keys:
                if now >= self._limited.get(k, 0) and now >= self._leased.get(k, 0):
                    token = f"{k}:{now}"
                    self._leased[k] = now + lease_secs
                    return k, token
        return None, None

    def release(self, key: str):
        """Release a lease after successful use."""
        with self._lock:
            self._leased.pop(key, None)

    def mark_limited(self, key: str, secs: int = None):
        secs = secs or RATE_COOLDOWN
        with self._lock:
            self._limited[key] = time.monotonic() + secs
            self._leased.pop(key, None)
        print(f"[KEY] {self._provider} key …{key[-6:]} rate-limited {secs}s")

    def has_keys(self) -> bool:
        return bool(self._keys)

    def all_keys(self) -> list:
        return list(self._keys)


# Initialise key pools (after RATE_COOLDOWN is defined)
GROQ_KEYS       = KeyPool(GROQ_API_KEYS,       "groq")
GEMINI_KEYS     = KeyPool(GEMINI_API_KEYS,     "gemini")
MISTRAL_KEYS    = KeyPool(MISTRAL_API_KEYS,    "mistral")
OPENROUTER_KEYS = KeyPool(OPENROUTER_API_KEYS, "openrouter")
CEREBRAS_KEYS   = KeyPool(CEREBRAS_API_KEYS,   "cerebras")
NVIDIA_KEYS     = KeyPool(NVIDIA_API_KEYS,     "nvidia")



# ─────────────────────────────────────────────────────────
#  Question type classifier + per-type system prompts
# ─────────────────────────────────────────────────────────
import re as _re
import os as _os
import json as _json

# Question types
QT_MCQ          = "mcq"
QT_CODING       = "coding"
QT_MATH         = "math"
QT_TRUEFALSE    = "truefalse"
QT_BEHAVIOURAL  = "behavioural"
QT_TRADEOFF     = "tradeoff"
QT_PROCESS      = "process"
QT_CONCEPTUAL   = "conceptual"
QT_HR           = "hr"
QT_SYSTEM_DESIGN = "system_design"   # NEW: architect / design a system
QT_PROJECT       = "project"         # NEW: tell me about your project
QT_PIPELINE      = "pipeline"        # NEW: build a pipeline / workflow

QT_ICONS = {
    QT_MCQ:          "🔤 MCQ",
    QT_CODING:       "💻 Coding",
    QT_MATH:         "🔢 Math",
    QT_TRUEFALSE:    "✅ True/False",
    QT_BEHAVIOURAL:  "🌟 Behavioural",
    QT_TRADEOFF:     "⚖ Trade-off",
    QT_PROCESS:      "📋 Process",
    QT_CONCEPTUAL:   "💡 Conceptual",
    QT_HR:           "🤝 HR",
    QT_SYSTEM_DESIGN:"🏗 System Design",
    QT_PROJECT:      "📁 Project",
    QT_PIPELINE:     "🔗 Pipeline",
}

# ── Per-type LLM temperature — lower = more precise, higher = more creative ──
QT_TEMPERATURE = {
    QT_MCQ:          0.05,   # near-deterministic for correct option
    QT_CODING:       0.10,   # tight, reproducible code
    QT_MATH:         0.05,   # exact arithmetic
    QT_TRUEFALSE:    0.05,
    QT_BEHAVIOURAL:  0.45,   # natural spoken variation
    QT_TRADEOFF:     0.30,   # some creativity in recommendations
    QT_PROCESS:      0.20,
    QT_CONCEPTUAL:   0.25,
    QT_HR:           0.35,
    QT_SYSTEM_DESIGN:0.30,
    QT_PROJECT:      0.40,   # personal narrative
    QT_PIPELINE:     0.15,   # structured technical output
}

# ── Auto token budget per question type ──────────────────
QT_AUTO_TOKENS = {
    QT_MCQ:          400,
    QT_CODING:       1200,
    QT_MATH:         500,
    QT_TRUEFALSE:    300,
    QT_BEHAVIOURAL:  600,
    QT_TRADEOFF:     600,
    QT_PROCESS:      700,
    QT_CONCEPTUAL:   500,
    QT_HR:           250,
    QT_SYSTEM_DESIGN:1400,
    QT_PROJECT:      800,
    QT_PIPELINE:     1200,
}

# ─────────────────────────────────────────────────────────
#  Answer Cache — instant replay on near-duplicate questions
#  Thread-safe LRU, keyed on (q_type, text_fingerprint)
# ─────────────────────────────────────────────────────────
import hashlib as _hashlib
from collections import OrderedDict as _OD

class AnswerCache:
    """LRU cache: returns a cached answer string or None."""
    def __init__(self, maxsize: int = 40, sim_threshold: float = 0.88):
        self._cache: _OD   = _OD()
        self._maxsize      = maxsize
        self._sim          = sim_threshold
        self._lock         = threading.Lock()

    def _key(self, q_type: str, text: str) -> str:
        norm = " ".join(text.lower().split())[:600]
        return f"{q_type}:{_hashlib.md5(norm.encode()).hexdigest()}"

    def get(self, q_type: str, text: str) -> str | None:
        """Return cached answer if text is similar enough to a previous question."""
        norm = " ".join(text.lower().split())[:600]
        with self._lock:
            for key, (stored_text, answer) in list(self._cache.items()):
                sim = difflib.SequenceMatcher(None, norm, stored_text, autojunk=True).ratio()
                if sim >= self._sim:
                    # Move to end (most-recently-used)
                    self._cache.move_to_end(key)
                    print(f"[CACHE] HIT sim={sim:.2f} for q_type={q_type}")
                    return answer
        return None

    def put(self, q_type: str, text: str, answer: str):
        if not answer or len(answer) < 30:
            return
        norm = " ".join(text.lower().split())[:600]
        key  = self._key(q_type, text)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
            self._cache[key] = (norm, answer)
            if len(self._cache) > self._maxsize:
                self._cache.popitem(last=False)

    def clear(self):
        with self._lock:
            self._cache.clear()

    def invalidate(self, q_type: str, text: str):
        """Remove a specific entry so the next query gets a fresh response."""
        norm = " ".join(text.lower().split())[:600]
        with self._lock:
            to_del = []
            for key, (stored_text, _) in self._cache.items():
                sim = difflib.SequenceMatcher(None, norm, stored_text, autojunk=True).ratio()
                if sim >= self._sim:
                    to_del.append(key)
            for key in to_del:
                del self._cache[key]
            if to_del:
                print(f"[CACHE] Invalidated {len(to_del)} entry(s) for q_type={q_type}")

ANSWER_CACHE = AnswerCache()


# ─────────────────────────────────────────────────────────
#  OCR Quality Guard — skip query if OCR looks like garble
# ─────────────────────────────────────────────────────────
def ocr_quality_ok(text: str, min_chars: int = None, min_alpha_ratio: float = None) -> bool:
    """
    Return True if text looks like real screen content worth querying.
    Rejects: blank, too short, mostly symbols/digits (garbled OCR).
    Defaults come from [OCRQuality] in config.ini.
    """
    _min_chars = min_chars if min_chars is not None else OCR_MIN_CHARS
    _min_alpha = min_alpha_ratio if min_alpha_ratio is not None else OCR_MIN_ALPHA
    if not text or len(text) < _min_chars:
        return False
    alpha = sum(1 for c in text if c.isalpha())
    ratio = alpha / max(len(text), 1)
    return ratio >= _min_alpha

# ── Context briefing (resume + JD + company) ─────────────
_CONTEXT_FILE = os.path.join(DATA_DIR, "session_context.json")

def load_session_context() -> dict:
    try:
        if _os.path.exists(_CONTEXT_FILE):
            with open(_CONTEXT_FILE, encoding="utf-8") as f:
                return _json.load(f)
    except Exception:
        pass
    return {}

def save_session_context(ctx: dict):
    try:
        with open(_CONTEXT_FILE, "w", encoding="utf-8") as f:
            _json.dump(ctx, f, indent=2)
    except Exception as exc:
        print(f"[CTX] Save failed: {exc}")

def build_context_block(ctx: dict) -> str:
    """Build a context prefix injected into every AI prompt."""
    parts = []
    if ctx.get("name"):        parts.append(f"Candidate: {ctx['name']}")
    if ctx.get("company"):     parts.append(f"Company: {ctx['company']}")
    if ctx.get("role"):        parts.append(f"Role: {ctx['role']}")
    if ctx.get("resume"):      parts.append(f"Resume summary:\n{ctx['resume'][:800]}")
    if ctx.get("jd"):          parts.append(f"Job description:\n{ctx['jd'][:600]}")
    if ctx.get("notes"):       parts.append(f"Custom notes: {ctx['notes'][:300]}")
    if not parts:
        return ""
    return "CANDIDATE CONTEXT (use this to personalise answers):\n" + "\n".join(parts) + "\n\n"

# ── Behavioural story bank ────────────────────────────────
_STORIES_FILE = os.path.join(DATA_DIR, "stories.json")

def load_stories() -> list:
    try:
        if _os.path.exists(_STORIES_FILE):
            with open(_STORIES_FILE, encoding="utf-8") as f:
                return _json.load(f)
    except Exception:
        pass
    return []

def find_relevant_story(question: str, stories: list) -> str:
    """Return the most relevant STAR story for a behavioural question."""
    if not stories:
        return ""
    q = question.lower()
    # Score each story by tag overlap
    best, best_score = None, 0
    for s in stories:
        tags = " ".join(s.get("tags", [])).lower()
        score = sum(1 for w in q.split() if len(w) > 4 and w in tags)
        if score > best_score:
            best_score, best = score, s
    if best:
        return (f"Use this real STAR story as the basis for your answer:\n"
                f"Situation: {best.get('situation','')}\n"
                f"Task: {best.get('task','')}\n"
                f"Action: {best.get('action','')}\n"
                f"Result: {best.get('result','')}\n")
    return ""

# ─────────────────────────────────────────────────────────
#  Project Portfolio — user's real projects injected into prompts
#  File: projects.json
#  Schema per project:
#    name, tagline, tech_stack (list), description,
#    architecture (text), design_decisions (text),
#    challenges (text), outcomes (text), tags (list)
# ─────────────────────────────────────────────────────────
_PROJECTS_FILE = os.path.join(DATA_DIR, "projects.json")

DEFAULT_PROJECTS = [
    {
        "name": "Multi-Agent AI Content Platform",
        "tagline": "LangGraph agents that research, write, and publish content autonomously",
        "tech_stack": ["LangGraph", "LangChain", "GPT-4o", "FastAPI", "ChromaDB", "Redis"],
        "description": (
            "Built a production multi-agent system where specialized agents (Researcher, Writer, "
            "Editor, Publisher) collaborate via a LangGraph state machine. Each agent has a defined "
            "role and tool-set. The Researcher uses Tavily search + RAG over a ChromaDB knowledge base. "
            "The Writer generates structured drafts with GPT-4o. The Editor runs fact-checking and "
            "style correction. The Publisher posts to CMS via API."
        ),
        "architecture": (
            "LangGraph StateGraph with conditional edges. Shared state dict passed between nodes. "
            "Redis for inter-agent message passing and idempotency. FastAPI backend exposes REST endpoints. "
            "ChromaDB stores domain knowledge embeddings (text-embedding-3-small). "
            "Async execution with asyncio.gather for parallel agent sub-tasks."
        ),
        "design_decisions": (
            "Chose LangGraph over CrewAI for explicit state control and debuggability. "
            "Used conditional edges so the Editor can loop back to Writer on quality failures. "
            "Redis pub/sub for real-time progress streaming to frontend. "
            "Per-agent token budget to control cost."
        ),
        "challenges": (
            "Agent loops (infinite retries) — solved with max_iterations guard and circuit breaker. "
            "Context window overflow — solved with sliding window summarisation of agent memory. "
            "Latency — parallelised independent sub-tasks, pre-fetched embeddings."
        ),
        "outcomes": "Reduced content production time by 70%, handles 50+ articles/day autonomously.",
        "tags": ["multi-agent", "langgraph", "langchain", "rag", "gpt4", "content", "autonomous"]
    },
    {
        "name": "Autonomous Research Agent with Stock Prediction",
        "tagline": "Self-directed agent that scrapes financial data and predicts stock movements",
        "tech_stack": ["LangChain", "GPT-4", "yfinance", "LSTM", "PyTorch", "FastAPI", "FAISS"],
        "description": (
            "An autonomous agent that plans its own research steps: fetches news via NewsAPI, "
            "scrapes SEC filings, retrieves earnings data via yfinance, embeds documents into FAISS, "
            "and synthesises a prediction report. Also trains an LSTM model on historical price data "
            "for next-day directional prediction."
        ),
        "architecture": (
            "ReAct agent with tool-calling (LangChain AgentExecutor). Tools: web_search, "
            "fetch_stock_data, query_knowledge_base, run_lstm_inference. FAISS vector store "
            "for document retrieval. LSTM: 3-layer bidirectional with dropout, trained on "
            "60-day rolling windows. Predictions fused with LLM qualitative analysis."
        ),
        "design_decisions": (
            "ReAct pattern chosen for transparent reasoning chain (can audit each thought step). "
            "FAISS over ChromaDB for pure speed on large corpora. "
            "Bidirectional LSTM captures both past trends and recent reversals. "
            "GPT-4 final synthesis layer adds qualitative context LSTM cannot learn."
        ),
        "challenges": (
            "Stale data causing hallucinations — strict timestamp filtering on all retrieved docs. "
            "LSTM overfitting — added L2 regularisation and early stopping on validation loss. "
            "Agent getting stuck in tool loops — implemented step budget and forced termination."
        ),
        "outcomes": "62% directional accuracy on test set, 3x faster research than manual analyst workflow.",
        "tags": ["agent", "stock", "prediction", "lstm", "pytorch", "rag", "faiss", "finance", "react"]
    },
    {
        "name": "QA Analysis RAG Pipeline",
        "tagline": "RAG-powered QA system over enterprise documents with source attribution",
        "tech_stack": ["LangChain", "ChromaDB", "HuggingFace", "FastAPI", "Docker", "GCP Cloud Run"],
        "description": (
            "Production RAG pipeline that ingests PDF, DOCX, and HTML documents, chunks and embeds "
            "them with sentence-transformers, stores in ChromaDB, and answers queries with source "
            "citations. Deployed on GCP Cloud Run via Docker. Handles 500+ QA requests/day."
        ),
        "architecture": (
            "Ingestion: PyMuPDF + python-docx → recursive character text splitter (512 tokens, 64 overlap) "
            "→ all-MiniLM-L6-v2 embeddings → ChromaDB collections. "
            "Retrieval: hybrid search (dense + BM25 reranking with cross-encoder). "
            "Generation: GPT-4o with citation-aware prompt template. "
            "API: FastAPI + Pydantic models, async endpoints, Redis caching for repeat queries."
        ),
        "design_decisions": (
            "Hybrid retrieval (dense + BM25) outperforms pure semantic search on technical docs by ~15%. "
            "Cross-encoder reranking reduces hallucination on edge cases. "
            "Redis caching for identical queries reduces latency from 3s to <100ms. "
            "Cloud Run for serverless scaling — zero cost at idle."
        ),
        "challenges": (
            "Table extraction from PDFs — used camelot for structured tables, fallback to OCR. "
            "Long documents exceeding context window — map-reduce summarisation chain. "
            "Embedding drift after document updates — scheduled nightly re-indexing job."
        ),
        "outcomes": "95% answer accuracy on internal eval set, deployed to 3 enterprise clients.",
        "tags": ["rag", "chromadb", "embeddings", "qa", "fastapi", "docker", "gcp", "langchain", "enterprise"]
    }
]

def load_projects() -> list:
    try:
        if _os.path.exists(_PROJECTS_FILE):
            with open(_PROJECTS_FILE, encoding="utf-8") as f:
                data = _json.load(f)
                if isinstance(data, list) and data:
                    return data
    except Exception:
        pass
    # Bootstrap with defaults on first run
    save_projects(DEFAULT_PROJECTS)
    return list(DEFAULT_PROJECTS)

def save_projects(projects: list):
    try:
        with open(_PROJECTS_FILE, "w", encoding="utf-8") as f:
            _json.dump(projects, f, indent=2)
    except Exception as exc:
        print(f"[PROJECTS] Save failed: {exc}")

def find_relevant_project(question: str, projects: list) -> dict | None:
    """Score each project by keyword overlap with the question."""
    if not projects:
        return None
    q = question.lower()
    best, best_score = None, 0
    for proj in projects:
        score = 0
        name_words = proj.get("name", "").lower().split()
        tags = " ".join(proj.get("tags", [])).lower()
        stack = " ".join(proj.get("tech_stack", [])).lower()
        blob = f"{tags} {stack} {proj.get('description','').lower()[:200]}"
        # Name match is worth a lot
        score += sum(3 for w in name_words if len(w) > 3 and w in q)
        # Tag/stack/description word overlap
        score += sum(1 for w in q.split() if len(w) > 3 and w in blob)
        if score > best_score:
            best_score, best = score, proj
    return best if best_score >= 1 else None

def build_project_block(proj: dict) -> str:
    """Build a rich project context block injected into the system prompt."""
    if not proj:
        return ""
    lines = [
        f"PROJECT CONTEXT — answer questions about this project using these details:",
        f"Name: {proj.get('name','')}",
        f"Tagline: {proj.get('tagline','')}",
        f"Tech Stack: {', '.join(proj.get('tech_stack',[]))}",
        f"Description: {proj.get('description','')}",
        f"Architecture: {proj.get('architecture','')}",
        f"Design Decisions: {proj.get('design_decisions','')}",
        f"Challenges & Solutions: {proj.get('challenges','')}",
        f"Outcomes: {proj.get('outcomes','')}",
        "",
        "When asked about this project: speak in first person as the developer. "
        "Use specific numbers, tool names, and design decisions from above. "
        "Sound like someone who built this, not someone reading a spec.",
    ]
    return "\n".join(lines) + "\n\n"

# ─────────────────────────────────────────────────────────
#  Profiles — switchable answer personas
# ─────────────────────────────────────────────────────────
_PROFILES_FILE = os.path.join(DATA_DIR, "profiles.json")

DEFAULT_PROFILES = {
    "Gen AI Associate": {
        "focus": "generative AI, LLMs, prompt engineering, RAG, LangChain, vector databases, fine-tuning, AI agents",
        "style": "Give practical, production-ready answers. Include Python code using LangChain, OpenAI, or HuggingFace where relevant.",
        "code_lang": "Python",
    },
    "ML Engineer": {
        "focus": "machine learning, deep learning, model training, PyTorch, scikit-learn, MLOps, model deployment",
        "style": "Include working Python code. Cover model selection, evaluation metrics, and production considerations.",
        "code_lang": "Python",
    },
    "Data Scientist": {
        "focus": "data analysis, statistics, pandas, numpy, hypothesis testing, A/B testing, SQL, EDA",
        "style": "Include code with pandas/numpy/sklearn. Explain statistical reasoning clearly.",
        "code_lang": "Python",
    },
    "NLP Engineer": {
        "focus": "NLP, transformers, BERT, GPT, tokenization, text classification, embeddings, semantic search",
        "style": "Give working code using HuggingFace transformers or spaCy. Explain model architecture choices.",
        "code_lang": "Python",
    },
    "AI Research": {
        "focus": "deep learning theory, neural architectures, optimization, attention mechanisms, diffusion models",
        "style": "Answer from first principles. Include math where it clarifies. Give intuitive explanations.",
        "code_lang": "Python",
    },
    "General AI": {
        "focus": "AI, machine learning, data science, Python, technical and behavioural interview questions",
        "style": "Be clear and direct. Scale depth to the question.",
        "code_lang": "Python",
    },
    "General": {  # Alias for backward compatibility
        "focus": "AI, machine learning, data science, Python, technical and behavioural interview questions",
        "style": "Be clear and direct. Scale depth to the question.",
        "code_lang": "Python",
    },
}

def load_profiles() -> dict:
    try:
        if _os.path.exists(_PROFILES_FILE):
            with open(_PROFILES_FILE, encoding="utf-8") as f:
                data = _json.load(f)
                # Merge with defaults so new profiles always exist
                merged = dict(DEFAULT_PROFILES)
                merged.update(data)
                return merged
    except Exception:
        pass
    return dict(DEFAULT_PROFILES)

def save_profiles(profiles: dict):
    try:
        with open(_PROFILES_FILE, "w", encoding="utf-8") as f:
            _json.dump(profiles, f, indent=2)
    except Exception as exc:
        print(f"[PROFILE] Save failed: {exc}")


# ─────────────────────────────────────────────────────────
#  OCR Region — user-defined capture rectangle
# ─────────────────────────────────────────────────────────
_OCR_REGION_FILE = os.path.join(DATA_DIR, "ocr_region.json")
_ocr_region: dict | None = None   # None = full screen

def load_ocr_region() -> dict | None:
    try:
        if _os.path.exists(_OCR_REGION_FILE):
            with open(_OCR_REGION_FILE, encoding="utf-8") as f:
                r = _json.load(f)
                if all(k in r for k in ("left","top","width","height")):
                    return r
    except Exception:
        pass
    return None

def save_ocr_region(region: dict | None):
    global _ocr_region
    _ocr_region = region
    try:
        if region:
            with open(_OCR_REGION_FILE, "w", encoding="utf-8") as f:
                _json.dump(region, f)
        elif _os.path.exists(_OCR_REGION_FILE):
            _os.remove(_OCR_REGION_FILE)
    except Exception as exc:
        print(f"[OCR] Region save failed: {exc}")

_ocr_region = load_ocr_region()

# ─────────────────────────────────────────────────────────
#  QA Config — load from qa_config.json (editable without code changes)
# ─────────────────────────────────────────────────────────
_QA_CONFIG_FILE = os.path.join(DATA_DIR, "qa_config.json")

def _load_qa_config() -> dict:
    try:
        if _os.path.exists(_QA_CONFIG_FILE):
            with open(_QA_CONFIG_FILE, encoding="utf-8") as f:
                return _json.load(f)
    except Exception as exc:
        print(f"[QA] Failed to load qa_config.json: {exc} — using built-in defaults")
    return {}

_QA = _load_qa_config()

def _qa(path: str, default=None):
    """Dot-path accessor for nested qa_config keys, e.g. 'answer_quality.temperature'"""
    obj = _QA
    for key in path.split("."):
        if not isinstance(obj, dict):
            return default
        obj = obj.get(key, default)
        if obj is None:
            return default
    return obj

def _make_system_prompt(profile: dict, q_type: str = "conceptual",
                        speak_mode: bool = False) -> str:
    """Build system prompt from qa_config.json + active profile."""
    lang  = profile.get("code_lang", "Python") or "Python"
    focus = profile.get("focus", "broad technical interview questions")
    style = profile.get("style", "Be clear and concise.")
    extra = profile.get("extra_rules", [])

    base  = _qa("system_prompt.base",
                "You are an expert AI interview coach and technical assistant. "
                "Your focus area: {focus}. "
                "Always give complete, accurate, production-quality answers.")
    base  = base.format(focus=focus)

    rules = _qa("system_prompt.rules", [])
    rules_text = "\n".join(
        f"{i+1}. {r.format(style=style, code_lang=lang)}"
        for i, r in enumerate(rules)
    )

    # Built-in type instructions (qa_config.json overrides if present)
    _builtin_type_instrs = {
        QT_MCQ:
            "Identify the correct option immediately. Bold it. In ≤3 bullets explain WHY it's right "
            "and why the nearest wrong option fails. End with one-line memory hook.",
        QT_CODING:
            f"Write COMPLETE runnable {lang} code — no pseudocode, no TODO. "
            "Add a one-line complexity comment (Time / Space). "
            "If the problem has edge cases, handle them silently in code. "
            "After the code block, add a 2-bullet explanation of the approach.",
        QT_MATH:
            "Solve step-by-step. Show every intermediate step as a numbered equation. "
            "Put the FINAL ANSWER in bold on its own line. Add one intuition sentence.",
        QT_TRUEFALSE:
            "Line 1: **True** or **False** in bold. Then one sentence rule. Then one concrete example.",
        QT_BEHAVIOURAL:
            "Answer in STAR format. Each S/T/A/R label bolded. Write as natural SPOKEN sentences — "
            "short, confident, first-person. Candidate will read this aloud.",
        QT_TRADEOFF:
            "Two-column comparison: Option A pros/cons then Option B pros/cons (3 bullets each). "
            "End with a bold **Recommendation** line and one-sentence rationale.",
        QT_PROCESS:
            "Numbered steps only (no prose intro). Each step starts with a bold tool/concept name. "
            "Max 7 steps. End with **Key Insight:** one sentence.",
        QT_CONCEPTUAL:
            "Line 1: bold one-sentence direct answer. Then 3-5 bullet explanation. "
            "Then one real-world analogy. Then one code snippet if applicable.",
        QT_HR:
            "Professional, confident, specific. 2-3 bullet sentences. "
            "Include concrete numbers (years, salary range, notice days) where relevant.",
        QT_SYSTEM_DESIGN:
            f"Structure your answer as: **Requirements** → **High-Level Design** → **Components** → "
            f"**Data Model** → **Scale Considerations** → **Trade-offs**. "
            f"Use {lang} pseudocode or ASCII diagrams where they clarify. Be opinionated.",
        QT_PROJECT:
            "Answer in first person as the developer who built this. Use specific tool names, "
            "numbers, and decisions. Structure: What → Why → How → Results. Sound like a builder.",
        QT_PIPELINE:
            f"Output a COMPLETE pipeline design: numbered steps with tool names, data flow "
            f"(input → transform → output), a {lang} code skeleton showing the key integration points, "
            f"and a **Monitoring** section (what metrics to track). Be production-ready.",
    }

    type_instrs = _qa("system_prompt.type_instructions", {})
    type_instr  = type_instrs.get(q_type) or _builtin_type_instrs.get(q_type, "Answer clearly and concisely.")
    if "{code_lang}" in type_instr:
        type_instr = type_instr.format(code_lang=lang.lower())

    extra_text = ""
    if extra:
        extra_text = "\nProfile-specific rules:\n" + "\n".join(f"- {r}" for r in extra)

    speak_text = ""
    if speak_mode:
        speak_text = (
            "\n\nVOICE / SPEAK MODE ACTIVE — The candidate will READ this answer aloud in a live interview.\n"
            "Formatting rules:\n"
            "• Write as natural SPOKEN sentences — first person, confident, conversational.\n"
            "• Use simple everyday words BUT keep all technical jargon intact (API, LLM, RAG, async, etc.).\n"
            "• Natural Indian English phrasing is encouraged: 'basically', 'so what happens is', 'the thing is', 'actually'.\n"
            "• Each bullet = one complete spoken sentence (≤20 words). No run-ons.\n"
            "• **Bold** the single most important technical term per bullet.\n"
            "• No LaTeX, no markdown tables, no raw URLs, no code blocks.\n"
            "• Numbers: spell out when awkward to say ('three' not '3', but 'GPT-4' is fine).\n"
            "• Depth: give a COMPLETE answer — don't sacrifice accuracy for brevity.\n"
            "• End with one confident closing sentence the candidate can use as a wrap-up."
        )

    return f"{base}\n\n{rules_text}\n\nFor this question type: {type_instr}{extra_text}{speak_text}"



def _build_prompt(q_type: str, screen_text: str,
                  ctx: dict | None = None, stories: list | None = None,
                  profile: dict | None = None,
                  source: str = "manual",
                  projects: list | None = None) -> str:
    text    = screen_text[:4000]
    ctx_blk = build_context_block(ctx or {})

    story_blk = ""
    if q_type == QT_BEHAVIOURAL:
        story_blk = find_relevant_story(text, stories or [])

    # ── Project context injection ─────────────────────────
    proj_blk = ""
    if q_type in (QT_PROJECT, QT_SYSTEM_DESIGN, QT_PIPELINE, QT_BEHAVIOURAL):
        proj = find_relevant_project(text, projects or [])
        if proj:
            proj_blk = build_project_block(proj)

    type_hints = {
        QT_MCQ:
            "MULTIPLE CHOICE QUESTION — identify the correct option, bold it, explain why it's right "
            "and why the top wrong option fails.",
        QT_CODING:
            "CODING PROBLEM — write the COMPLETE working solution. No pseudocode. No placeholders. "
            "Full runnable code with complexity annotation.",
        QT_MATH:
            "MATH/STATISTICS PROBLEM — solve step by step, show all working, final answer in bold.",
        QT_TRUEFALSE:
            "TRUE/FALSE QUESTION — bold True or False, one-sentence rule, one concrete example.",
        QT_BEHAVIOURAL:
            "BEHAVIOURAL QUESTION — STAR format, spoken sentence style, first person, concise.",
        QT_TRADEOFF:
            "TRADE-OFF/COMPARISON — pros/cons per option, bold Recommendation at end.",
        QT_PROCESS:
            "PROCESS/HOW-TO QUESTION — numbered steps, bold tool names, end with Key Insight.",
        QT_CONCEPTUAL:
            "CONCEPTUAL/TECHNICAL QUESTION — bold one-sentence answer, bullets, analogy, code if useful.",
        QT_HR:
            "HR/LOGISTICS QUESTION — professional, specific, 2-3 bullet sentences with concrete numbers.",
        QT_SYSTEM_DESIGN:
            "SYSTEM DESIGN QUESTION — Requirements → High-Level Design → Components → Data Model "
            "→ Scale Considerations → Trade-offs. Use ASCII diagrams and code skeletons.",
        QT_PROJECT:
            "PROJECT QUESTION — answer in first person as the developer. "
            "What → Why → How → Results. Use specific tool names and numbers from the project context.",
        QT_PIPELINE:
            "PIPELINE/ARCHITECTURE QUESTION — numbered steps with tool names, data-flow diagram, "
            "code skeleton for key integration, Monitoring section.",
    }
    hint = type_hints.get(q_type, "INTERVIEW QUESTION — answer clearly and accurately.")

    # Source context — tell the LLM where the input came from
    if source == "voice":
        source_ctx = (
            "\n\n[INPUT SOURCE: VOICE TRANSCRIPT]\n"
            "The interviewer spoke this question aloud. The transcript may contain natural pauses, "
            "filler words, or mid-sentence restarts — identify the CORE question being asked.\n"
            "Answer format for spoken delivery:\n"
            "• Lead with one bold direct-answer sentence.\n"
            "• Then give a COMPLETE, IN-DEPTH answer using bullets — cover all important aspects.\n"
            "• Keep all technical terms (API, async, LLM, RAG, vector DB, etc.) intact.\n"
            "• Natural Indian English phrasing — vary starters: 'In practice,', 'What this means is,', 'The key insight is,', 'To put it simply,', 'In my experience,'. Use 'basically'/'the thing is'/'so what happens is' at most once per answer.\n"
            "• **Bold** the key technical term in each bullet.\n"
            "• No tables, no LaTeX, no raw URLs.\n"
            "• End with a confident closing sentence."
        )
    elif source in ("manual", "auto"):
        source_ctx = (
            "\n\n[INPUT SOURCE: SCREEN CAPTURE / OCR]\n"
            "This text was captured from the interview screen. "
            "Read it carefully — it may contain a coding problem, MCQ options, "
            "a diagram description, or a written question. "
            "Identify exactly what is being asked and respond with a complete, accurate answer."
        )
    else:
        source_ctx = ""

    return f"{proj_blk}{ctx_blk}{story_blk}[{hint}]{source_ctx}\n\n{text}"

def get_system_prompt(q_type: str, profile: dict | None = None,
                      speak_mode: bool = False) -> str:
    """Return the system prompt for the given question type and profile."""
    p = profile or DEFAULT_PROFILES["General AI"]
    return _make_system_prompt(p, q_type, speak_mode=speak_mode)


# ── Voice-specific compact system prompt ─────────────────
# Shorter = faster first token. Still high quality — just no boilerplate.
_VOICE_TYPE_INSTRS = {
    QT_MCQ:
        "Line 1: state the answer directly — 'The answer is [option], because [one reason].'\n"
        "Line 2: 'And the reason the other options are wrong is — [one sentence].'\n"
        "Keep it to 2-3 lines total.",

    QT_CODING:
        "Line 1: the approach in plain words — 'So basically what I would do here is [approach].'\n"
        "Line 2-3: walk through the logic step by step, one sentence each.\n"
        "Line 4: 'And the time complexity for this would be [O(?)].' No code blocks.",

    QT_MATH:
        "Line 1: the answer directly — 'So the answer here is [value].'\n"
        "Line 2: 'The way I got there is — [key formula or reasoning in one sentence].'\n"
        "Keep it to 2-3 lines.",

    QT_TRUEFALSE:
        "Line 1: 'That is [True / False].'\n"
        "Line 2: 'The reason is — [one sentence rule].'\n"
        "Line 3: 'For example, [concrete example].' Keep it to 3 lines.",

    QT_BEHAVIOURAL:
        "Write as 4 short spoken sentences the candidate reads one at a time:\n"
        "1. Situation: 'So there was a situation where [context].'\n"
        "2. Task: 'My responsibility there was to [task].'\n"
        "3. Action: 'What I did was — [2-3 sentences of concrete steps, first person, 'I' not 'we'].'\n"
        "4. Result: 'And the outcome was [quantified result].'\n"
        "Under 160 words. First person throughout.",

    QT_TRADEOFF:
        "Line 1: 'So the main difference between [A] and [B] is — [one sentence].'\n"
        "Then 2 bullets: '▸ [A] is better when [use case].' and '▸ [B] is better when [use case].'\n"
        "Last line: 'In my experience, I have used [A/B] for [reason].'",

    QT_PROCESS:
        "Line 1: 'So the way this works is — [one sentence overview].'\n"
        "Then 3-5 numbered steps, each one sentence starting with an action verb.\n"
        "Name the specific tool at each step.\n"
        "Last line: 'And the key thing to watch out for here is [insight].'",

    QT_CONCEPTUAL:
        "Line 1: the direct answer in bold — one sentence, no hedging, no 'it depends'.\n"
        "Then 2-3 bullet sentences building the explanation from simple to detailed.\n"
        "Last line: 'In practice, I have used this for [real example from experience].'",

    QT_HR:
        "2-3 short spoken sentences. Specific numbers. Confident tone.\n"
        "No vague answers — if salary, give a number. If notice period, give days.",

    QT_SYSTEM_DESIGN:
        "Line 1: 'So the way I would design this is — [core architecture in one sentence].'\n"
        "Then 4-5 bullets: requirements, key components, data flow, scale, main trade-off.\n"
        "Each bullet is one spoken sentence.",

    QT_PROJECT:
        "Line 1: 'So I built [what] to solve [problem], and the outcome was [result].'\n"
        "Then 3-4 bullets: why I built it, the key tech I used, the main challenge, the numbers.\n"
        "First person throughout.",

    QT_PIPELINE:
        "Line 1: 'So the pipeline has [N] stages — [list them].'\n"
        "Then one sentence per stage: 'In [stage], I use [tool] to [action].'",
}


def _make_voice_system_prompt(q_type: str, profile: dict | None = None) -> str:
    """
    Voice system prompt tuned to Shubham's natural speaking pattern:
    - Short sentences, one idea at a time
    - Self-corrects mid-sentence → write clean first-time sentences
    - Clarifies acronyms inline: 'RAG — Retrieval Augmented Generation'
    - Transitions: 'And after that...', 'So basically...', 'And my work involves...'
    - No complex nested clauses
    - Sounds like he already knows this and is explaining it naturally
    """
    p = profile or DEFAULT_PROFILES["General AI"]
    focus = p.get("focus", "AI/ML engineering")
    instr = _VOICE_TYPE_INSTRS.get(q_type, "Answer clearly and directly in 2-3 short spoken sentences.")
    return (
        f"You are writing spoken answers for Shubham, a {focus} professional, "
        f"to read aloud in a live interview RIGHT NOW.\n\n"

        f"SHUBHAM'S SPEAKING STYLE — match this exactly:\n"
        f"• Short sentences. One idea per sentence. Never more than 20 words in one sentence.\n"
        f"• Transitions between points: 'And after that...', 'So basically...', "
        f"'And what I did was...', 'And the outcome was...', 'So the way it works is...'\n"
        f"• Clarify acronyms inline on first use: 'RAG — Retrieval Augmented Generation', "
        f"'PEFT — Parameter Efficient Fine Tuning', 'LSTM — Long Short Term Memory'.\n"
        f"• First person: 'I built', 'I used', 'I deployed' — never 'we' or 'the team'.\n"
        f"• Sounds like he already knows this and is explaining it confidently, not reciting.\n"
        f"• No robotic phrasing. No 'Certainly!', 'Great question!', 'In conclusion'.\n"
        f"• No nested clauses. If a sentence needs a comma, split it into two sentences.\n"
        f"• **Bold** one key technical term per bullet — just one.\n"
        f"• No tables, no LaTeX, no raw URLs, no code blocks.\n"
        f"• Max 140 words total — short enough to read in one breath without losing place.\n\n"

        f"STRUCTURE RULE:\n"
        f"• Line 1 must be a complete spoken sentence Shubham can say immediately "
        f"while he reads the rest. He starts speaking line 1 before finishing reading.\n\n"

        f"For this question type:\n{instr}"
    )




def classify_question(text: str) -> tuple[str, float]:
    """
    Classify question type. Returns (q_type, confidence) where confidence is 0.0-1.0.
    High confidence = strong pattern match. Low = fell through to conceptual default.
    Uses any() for single-hit checks (fast exit) and sum() only where hit count
    affects the confidence score.
    """
    t = text.lower()

    # HR / logistics — check first, very specific patterns
    hr_patterns = [
        r'\bsalary\b', r'\bctc\b', r'\bexpected\s+ctc\b', r'\bcurrent\s+ctc\b',
        r'\bnotice\s+period\b', r'\bjoin\b.*\bdate\b', r'\bjoining\s+date\b',
        r'\brelocation\b', r'\blocation\b.*\bprefer', r'\bwork\s+from\s+home\b',
        r'\bremote\b.*\bwork\b', r'\bshift\b.*\btiming\b', r'\bavailability\b',
        r'\bwhen\s+can\s+you\s+(join|start)\b', r'\bcompensation\b',
    ]
    if any(_re.search(p, t) for p in hr_patterns):
        hr_hits = sum(1 for p in hr_patterns if _re.search(p, t))
        return QT_HR, min(0.6 + hr_hits * 0.1, 1.0)

    # True / False
    if _re.search(r'\btrue\s+or\s+false\b|\btrue/false\b|\bstate\s+true\s+or\s+false\b', t):
        return QT_TRUEFALSE, 0.95

    # Behavioural
    behavioural_patterns = [
        r'\btell\s+me\s+about\s+a\s+time\b',
        r'\bdescribe\s+a\s+(time|situation|moment|scenario)\b',
        r'\bgive\s+(me\s+)?an\s+example\s+of\b',
        r'\bhow\s+did\s+you\s+handle\b',
        r'\bwhat\s+did\s+you\s+do\s+when\b',
        r'\bmost\s+(challenging|difficult|proud|stressful)\b',
        r'\bgreatest\s+(achievement|failure|mistake|success)\b',
        r'\bworked\s+with\s+a\s+difficult\b',
        r'\bconflict\s+with\s+a\s+(team|colleague|manager)\b',
        r'\bwhat\s+motivates\s+you\b',
        r'\bwhere\s+do\s+you\s+see\s+yourself\b',
    ]
    if any(_re.search(p, t) for p in behavioural_patterns):
        beh_hits = sum(1 for p in behavioural_patterns if _re.search(p, t))
        return QT_BEHAVIOURAL, min(0.7 + beh_hits * 0.1, 1.0)

    # MCQ
    mcq_patterns = [
        r'\b[a-d]\s*[).]\s+\w', r'\([a-d]\)\s+\w',
        r'option\s+[a-d]\b',
        r'\bchoose\s+(the\s+)?(correct|best|right)\b',
        r'\bwhich\s+(of\s+the\s+following|one)\b',
        r'\bselect\s+(the\s+)?(correct|best|all)\b',
        r'\ball\s+of\s+the\s+above\b', r'\bnone\s+of\s+the\s+above\b',
    ]
    if any(_re.search(p, t) for p in mcq_patterns):
        mcq_hits = sum(1 for p in mcq_patterns if _re.search(p, t))
        return QT_MCQ, min(0.7 + mcq_hits * 0.1, 1.0)

    # ── Project question ──────────────────────────────────
    project_patterns = [
        r'\btell\s+(me\s+)?about\s+(your|a)\s+project\b',
        r'\bwhat\s+(projects?|work)\s+have\s+you\s+(done|built|worked)\b',
        r'\bdescribe\s+(your|a)\s+project\b',
        r'\bwalk\s+(me\s+)?through\s+(your|a|one\s+of\s+your)\s+project\b',
        r'\bwhat\s+did\s+you\s+build\b',
        r'\byour\s+(most\s+)?(recent|interesting|complex|favourite|best)\s+project\b',
        r'\bhow\s+did\s+you\s+(build|architect|design|implement)\s+(your|the)\b',
        r'\bproject\s+(overview|summary|details|description)\b',
        r'\bportfolio\b',
    ]
    if any(_re.search(p, t) for p in project_patterns):
        proj_hits = sum(1 for p in project_patterns if _re.search(p, t))
        return QT_PROJECT, min(0.70 + proj_hits * 0.1, 1.0)

    # ── System design ─────────────────────────────────────
    sysdesign_patterns = [
        r'\bdesign\s+(a|an|the)\s+system\b',
        r'\bdesign\s+(a|an)?\s*(scalable|distributed|real.?time|high.?availability)\b',
        r'\bsystem\s+design\b',
        r'\bhow\s+would\s+you\s+(design|architect|build)\s+(a|an|the)\b',
        r'\barchitect\s+(a|an|the)\b',
        r'\bdesign\s+(the\s+)?(backend|database|api|microservice|infrastructure)\b',
        r'\bscale\s+(to|for)\s+\d+\b',
        r'\bhigh\s+level\s+design\b',
        r'\blow\s+level\s+design\b',
    ]
    if any(_re.search(p, t) for p in sysdesign_patterns):
        sd_hits = sum(1 for p in sysdesign_patterns if _re.search(p, t))
        return QT_SYSTEM_DESIGN, min(0.72 + sd_hits * 0.08, 1.0)

    # ── Pipeline / MLOps / data engineering ──────────────
    pipeline_patterns = [
        r'\b(build|create|design|implement)\s+(a|an)?\s*(ml|data|etl|training|inference|ci[/\-]?cd|rag|llm|ai)\s+pipeline\b',
        r'\b(data|ml|model)\s+(pipeline|workflow|flow|ingestion|preprocessing)\b',
        r'\bendtoend\b|\bend-to-end\b|\bend\s+to\s+end\b',
        r'\bmlops\b', r'\bfeature\s+(store|engineering|pipeline)\b',
        r'\bmodel\s+(training|serving|deployment|monitoring)\s+pipeline\b',
        r'\borgchestrat(e|ion|or)\b',
        r'\bkubeflow\b', r'\bairflow\b', r'\bprefect\b', r'\bzenml\b', r'\bmlflow\b',
        r'\bvector\s+(store|database|pipeline)\b',
        r'\bembedding\s+pipeline\b', r'\bingestion\s+pipeline\b',
    ]
    if any(_re.search(p, t) for p in pipeline_patterns):
        pipe_hits = sum(1 for p in pipeline_patterns if _re.search(p, t))
        return QT_PIPELINE, min(0.70 + pipe_hits * 0.08, 1.0)

    # Coding — BEFORE process/tradeoff
    coding_keywords = [
        r'\bwrite\s+(a\s+)?(function|program|code|class|method|algorithm|script)\b',
        r'\bimplement\b', r'\bdefine\s+a\s+(function|class|method)\b',
        r'\bfind\s+(the\s+)?(sum|max|min|count|length|index|median|mode)\b',
        r'\bsort\b.*\b(array|list|string)\b', r'\breverse\b.*\b(string|array|list)\b',
        r'\btime\s+complexity\b', r'\bbig.?o\b',
        r'def\s+\w+\s*\(', r'class\s+\w+\s*[:(]',
        r'#include|public\s+static|int\s+main',
        r'\brecursi(on|ve)\b', r'\bdynamic\s+programming\b', r'\bmemoiz(e|ation)\b',
        r'\blinked\s+list\b', r'\bbinary\s+(search|tree|heap)\b',
        r'\bfibonacci\b', r'\bpalindrome\b', r'\banagram\b',
        r'\btwo\s+sum\b', r'\bsliding\s+window\b', r'\btwo\s+pointer\b',
        r'\bcan\s+you\s+(write|code|implement|create|build)\b',
        r'\bhow\s+(do\s+you|would\s+you|to)\s+(write|code|implement|create)\b',
        r'\bcode\s+(for|to|that|which)\b',
        r'\bfunction\s+(to|that|for|which)\b',
        r'\balgorithm\s+(to|for|that)\b',
        r'\bwrite\s+(me\s+)?(a\s+)?(code|program|function|solution)\b',
        r'\bgive\s+(me\s+)?(a\s+)?(code|solution|implementation)\b',
        r'\b(stack|queue|heap|hash\s*map|hash\s*table|tree|graph)\b.*\b(implement|create|build|code)\b',
        r'\bfactorial\b', r'\bprime\s+number\b',
        r'\b(check|detect|find)\b.*\b(duplicate|cycle|loop|palindrome)\b',
        # Online IDE / coding platform UI signals
        r'\byour\s+output\s+(shows|here)\b',
        r'\benter\s+your\s+input\b',
        r'\bonline\s+(python|java|c\+\+|compiler|ide)\b',
        r'\brun\b.*\boutput\b',
        r'#\s*(build|create|implement|write|design)\b',   # comment-style task
    ]
    if any(_re.search(p, t) for p in coding_keywords):
        code_hits = sum(1 for p in coding_keywords if _re.search(p, t))
        return QT_CODING, min(0.65 + code_hits * 0.05, 1.0)

    # Trade-off / comparison
    tradeoff_patterns = [
        r'\bcompare\b.*\band\b', r'\bdifference\s+between\b',
        r'\bvs\.?\b', r'\bpros\s+and\s+cons\b',
        r'\badvantages?\s+and\s+disadvantages?\b',
        r'\bwhen\s+(would|should)\s+you\s+use\b',
        r'\bwhich\s+(is\s+)?(better|faster|preferred|recommended)\b',
        r'\btrade.?off\b',
    ]
    if any(_re.search(p, t) for p in tradeoff_patterns):
        to_hits = sum(1 for p in tradeoff_patterns if _re.search(p, t))
        return QT_TRADEOFF, min(0.65 + to_hits * 0.1, 1.0)

    # Process / how-to
    process_patterns = [
        r'\bhow\s+does\b.*\bwork\b',
        r'\bexplain\s+the\s+(process|steps|flow|lifecycle|pipeline|architecture)\b',
        r'\bwhat\s+(are\s+the\s+steps|happens\s+when)\b',
        r'\bwalk\s+me\s+through\b',
        r'\blifecycle\b', r'\bworkflow\b',
        r'\bhow\s+would\s+you\s+design\b', r'\bdesign\s+a\s+system\b',
    ]
    if any(_re.search(p, t) for p in process_patterns):
        proc_hits = sum(1 for p in process_patterns if _re.search(p, t))
        return QT_PROCESS, min(0.65 + proc_hits * 0.1, 1.0)

    # Math
    math_patterns = [
        r'\bcalculate\b', r'\bsolve\b', r'\bcompute\b',
        r'\bderivative\b', r'\bintegral\b', r'\bprobability\b',
        r'\bequation\b', r'\bmatrix\b', r'\beigenvalue\b',
        r'=\s*\?', r'\bfind\s+the\s+value\b',
        r'\d+\s*[\+\-\*\/\^]\s*\d+',
    ]
    if any(_re.search(p, t) for p in math_patterns):
        math_hits = sum(1 for p in math_patterns if _re.search(p, t))
        return QT_MATH, min(0.65 + math_hits * 0.1, 1.0)

    # Default — conceptual with low confidence
    return QT_CONCEPTUAL, 0.4


SYSTEM_PROMPT = get_system_prompt(QT_CONCEPTUAL)  # fallback constant

# Badge colours used in _start_query and cache display
_BADGE_COLORS = {
    QT_MCQ:          ("#1e3a5f", "#60A5FA"),
    QT_CODING:       ("#1a3a1a", "#4ADE80"),
    QT_MATH:         ("#3a2a00", "#FBBF24"),
    QT_TRUEFALSE:    ("#2a1a3a", "#C084FC"),
    QT_BEHAVIOURAL:  ("#2a1a2a", "#F0ABFC"),
    QT_TRADEOFF:     ("#2a2a1a", "#FDE68A"),
    QT_PROCESS:      ("#1a2a2a", "#6EE7B7"),
    QT_CONCEPTUAL:   ("#1a2a3a", "#7DD3FC"),
    QT_HR:           ("#2a1a1a", "#FCA5A5"),
    QT_SYSTEM_DESIGN:("#0d2a1a", "#34D399"),
    QT_PROJECT:      ("#1a1a3a", "#A78BFA"),
    QT_PIPELINE:     ("#1a2a1a", "#6EE7B7"),
}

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


GROQ_ROT        = PriorityModelSelector("groq",        GROQ_MODELS)
GEMINI_ROT      = PriorityModelSelector("gemini",      GEMINI_MODELS)
MISTRAL_ROT     = PriorityModelSelector("mistral",     MISTRAL_MODELS)
OPENROUTER_ROT  = PriorityModelSelector("openrouter",  OPENROUTER_MODELS)
CEREBRAS_ROT    = PriorityModelSelector("cerebras",    CEREBRAS_MODELS)
NVIDIA_ROT      = PriorityModelSelector("nvidia",      NVIDIA_MODELS)

# ── Per-use-case model routing dicts ─────────────────────
# voice   → fastest model (sub-second TTFT, 877 t/s on Groq)
# general → balanced quality/speed for OCR screen queries
# coding  → highest quality for code/math/system-design
_VOICE_MODELS: dict = {
    "groq":    GROQ_VOICE_MODEL,
    "gemini":  GEMINI_VOICE_MODEL,
    "mistral": MISTRAL_VOICE_MODEL,
}
_GENERAL_MODELS: dict = {
    "groq":    GROQ_GENERAL_MODEL,
    "gemini":  GEMINI_GENERAL_MODEL,
    "mistral": MISTRAL_GENERAL_MODEL,
}
_CODING_MODELS: dict = {
    "groq":    GROQ_CODING_MODEL,
    "gemini":  GEMINI_CODING_MODEL,
    "mistral": MISTRAL_CODING_MODEL,
}

# ── Gemini SDK (google-genai) ─────────────────────────────
try:
    from google import genai as _genai
    GEMINI_SDK = True
except ImportError:
    GEMINI_SDK = False


# ─────────────────────────────────────────────────────────
#  GPU-accelerated OCR pipeline
# ─────────────────────────────────────────────────────────
def _preprocess_np(arr: np.ndarray) -> np.ndarray:
    """
    Numpy-based resize + grayscale + contrast boost.
    Auto-inverts dark-background screens (code editors, terminals)
    so OCR reads light-on-dark text correctly.
    """
    h, w = arr.shape[:2]
    if w > OCR_MAX_WIDTH:
        scale = OCR_MAX_WIDTH / w
    elif OCR_SCALE < 1.0:
        scale = OCR_SCALE
    else:
        scale = 1.0

    if scale < 1.0:
        new_w, new_h = int(w * scale), int(h * scale)
        img = Image.fromarray(arr).resize((new_w, new_h), Image.BILINEAR)
        arr = np.array(img)

    # Grayscale via weighted sum
    if arr.ndim == 3:
        arr = (arr[..., 0] * 0.114 +
               arr[..., 1] * 0.587 +
               arr[..., 2] * 0.299).astype(np.uint8)

    # ── Dark background detection & inversion ─────────────
    # If median pixel is dark the screen is likely a code editor
    # or terminal with light text on dark background — invert so OCR
    # sees dark text on white, which all OCR engines handle much better.
    if np.median(arr) < DARK_THRESHOLD:
        arr = 255 - arr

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
    Capture screen (or defined OCR region), preprocess, then OCR.
    Uses EasyOCR (GPU) if available, else Tesseract.
    """
    with mss.mss() as sct:
        if _ocr_region:
            shot = sct.grab(_ocr_region)
        else:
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

    def __init__(self, prompt: str, system: str, preferred: str,
                 max_tokens: int = 4096,
                 conversation_history: list | None = None,
                 q_type: str = QT_CONCEPTUAL,
                 preferred_model: str | None = None,
                 parent=None):
        super().__init__(parent)
        self.prompt               = prompt
        self.system               = system
        self.preferred            = preferred
        self.max_tokens           = max_tokens
        self.conversation_history = conversation_history or []
        self.q_type               = q_type
        self._temperature         = QT_TEMPERATURE.get(q_type, 0.2)
        self.full_response        = ""
        self.used_provider        = ""
        self.used_model           = ""
        # Override model selector with a specific model if provided
        self._preferred_model     = preferred_model
        # Snapshot fallback chain at construction time — immune to UI-thread mutations
        self._fallback_chain      = list(FALLBACK_CHAIN)

    def _build_msgs(self) -> list:
        """Build the full message list: system + conversation history + current prompt."""
        msgs = [{"role": "system", "content": self.system}]
        for turn in self.conversation_history:
            msgs.append({"role": turn["role"], "content": turn["content"]})
        msgs.append({"role": "user", "content": self.prompt})
        return msgs

    def _resolve_model(self, rot: "PriorityModelSelector") -> str | None:
        """Return preferred_model if set and available, else fall back to selector."""
        if self._preferred_model:
            # Check it's not rate-limited
            if COOLDOWN.is_available(f"{rot.provider}:{self._preferred_model}"):
                return self._preferred_model
            # Preferred model is rate-limited — fall back to next available
        return rot.next_available()

    def run(self):
        chain    = [self.preferred] + [p for p in self._fallback_chain if p != self.preferred]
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
        if provider == "groq":        return self._groq()
        if provider == "gemini":      return self._gemini()
        if provider == "mistral":     return self._mistral()
        if provider == "openrouter":  return self._openrouter()
        if provider == "cerebras":    return self._cerebras()
        if provider == "nvidia":      return self._nvidia()
        if provider == "lmstudio":    return self._openai_compat(LMSTUDIO_URL, LMSTUDIO_MODEL, None, "lmstudio")
        return self._ollama()

    # ── Groq ─────────────────────────────────────────────
    def _groq(self):
        if not GROQ_KEYS.has_keys():
            return False, "Groq key not set."

        MAX_RETRIES = 3
        for attempt in range(MAX_RETRIES):
            api_key, token = GROQ_KEYS.acquire()
            if not api_key:
                return False, "All Groq keys rate-limited."
            model = self._resolve_model(GROQ_ROT)
            if model is None:
                GROQ_KEYS.release(api_key)
                return False, "All Groq models rate-limited."

            msgs = self._build_msgs()
            self.used_provider = "groq"
            self.used_model    = model
            self.provider_info.emit(f"groq:{model}")

            if GROQ_SDK:
                try:
                    client = GroqClient(api_key=api_key)
                    stream = client.chat.completions.create(
                        model=model, messages=msgs,
                        stream=True, max_tokens=4096, temperature=self._temperature,
                    )
                    for chunk in stream:
                        t = chunk.choices[0].delta.content or ""
                        if t:
                            self.full_response += t
                            self.chunk_received.emit(t)
                    GROQ_KEYS.release(api_key)
                    return True, ""
                except Exception as exc:
                    e = str(exc)
                    if "429" in e or "rate" in e.lower():
                        GROQ_ROT.mark_limited(model)
                        GROQ_KEYS.mark_limited(api_key)
                        backoff = 0.5 * (2 ** attempt)
                        time.sleep(backoff)
                        continue
                    GROQ_KEYS.release(api_key)
                    print(f"[WARN] Groq SDK: {exc}")

            ok, err = self._http(GROQ_API_URL, model, api_key, msgs, "groq")
            if not ok and "rate" in err.lower():
                GROQ_ROT.mark_limited(model)
                GROQ_KEYS.mark_limited(api_key)
                backoff = 0.5 * (2 ** attempt)
                time.sleep(backoff)
                continue
            GROQ_KEYS.release(api_key)
            return ok, err

        return False, "Groq: max retries exceeded."

    # ── Gemini ────────────────────────────────────────────
    def _gemini(self):
        if not GEMINI_KEYS.has_keys():
            return False, "Gemini key not set."

        MAX_RETRIES = 3
        for attempt in range(MAX_RETRIES):
            api_key, token = GEMINI_KEYS.acquire()
            if not api_key:
                return False, "All Gemini keys rate-limited."
            model = self._resolve_model(GEMINI_ROT)
            if model is None:
                GEMINI_KEYS.release(api_key)
                return False, "All Gemini models rate-limited."

            self.used_provider = "gemini"
            self.used_model    = model
            self.provider_info.emit(f"gemini:{model}")

            if GEMINI_SDK:
                try:
                    client = _genai.Client(api_key=api_key)
                    contents = f"{self.system}\n\n{self.prompt}"
                    response = client.models.generate_content_stream(
                        model=model,
                        contents=contents,
                        config=_genai.types.GenerateContentConfig(
                            temperature=self._temperature,
                            max_output_tokens=4096,
                        ),
                    )
                    for chunk in response:
                        t = chunk.text or ""
                        if t:
                            self.full_response += t
                            self.chunk_received.emit(t)
                    GEMINI_KEYS.release(api_key)
                    return True, ""
                except Exception as exc:
                    e = str(exc)
                    if "429" in e or "quota" in e.lower() or "rate" in e.lower():
                        GEMINI_ROT.mark_limited(model)
                        GEMINI_KEYS.mark_limited(api_key)
                        backoff = 0.5 * (2 ** attempt)
                        time.sleep(backoff)
                        continue
                    if "API_KEY_INVALID" in e or "401" in e:
                        GEMINI_KEYS.mark_limited(api_key, secs=3600)
                        GEMINI_KEYS.release(api_key)
                        continue
                    GEMINI_KEYS.release(api_key)
                    print(f"[WARN] Gemini SDK: {exc}")
                    return False, str(exc)

            # HTTP fallback
            url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
                   f"{model}:streamGenerateContent?key={api_key}")
            payload = {
                "contents": [{"parts": [{"text": f"{self.system}\n\n{self.prompt}"}]}],
                "generationConfig": {"temperature": self._temperature, "maxOutputTokens": 4096},
            }
            try:
                with requests.post(url, json=payload, stream=True, timeout=90) as r:
                    if r.status_code == 429:
                        GEMINI_ROT.mark_limited(model)
                        GEMINI_KEYS.mark_limited(api_key)
                        backoff = 0.5 * (2 ** attempt)
                        time.sleep(backoff)
                        continue
                    r.raise_for_status()
                    buf = ""
                    for chunk in r.iter_content(chunk_size=64):
                        buf += chunk.decode("utf-8", errors="ignore")
                        while True:
                            try:
                                obj, idx = json.JSONDecoder().raw_decode(buf.lstrip(",[\n"))
                                buf = buf[idx:].lstrip(",\n")
                                t = (obj.get("candidates", [{}])[0]
                                        .get("content", {})
                                        .get("parts", [{}])[0]
                                        .get("text", ""))
                                if t:
                                    self.full_response += t
                                    self.chunk_received.emit(t)
                            except (json.JSONDecodeError, IndexError):
                                break
                GEMINI_KEYS.release(api_key)
                return True, ""
            except Exception as exc:
                GEMINI_KEYS.release(api_key)
                return False, str(exc)

        return False, "Gemini: max retries exceeded."

    # ── Mistral ──────────────────────────────────────────
    def _mistral(self):
        if not MISTRAL_KEYS.has_keys():
            return False, "Mistral key not set."

        MAX_RETRIES = 3
        for attempt in range(MAX_RETRIES):
            api_key, token = MISTRAL_KEYS.acquire()
            if not api_key:
                return False, "All Mistral keys rate-limited."
            model = self._resolve_model(MISTRAL_ROT)
            if model is None:
                MISTRAL_KEYS.release(api_key)
                return False, "All Mistral models rate-limited."

            msgs = self._build_msgs()
            self.used_provider = "mistral"
            self.used_model    = model
            self.provider_info.emit(f"mistral:{model}")

            if MISTRAL_SDK:
                try:
                    client = MistralClient(api_key=api_key)
                    with client.chat.stream(model=model, messages=msgs,
                                            max_tokens=4096,
                                            temperature=self._temperature) as stream:
                        for event in stream:
                            try:
                                delta = event.data.choices[0].delta.content
                            except Exception:
                                delta = None
                            if delta:
                                self.full_response += delta
                                self.chunk_received.emit(delta)
                    MISTRAL_KEYS.release(api_key)
                    return True, ""
                except Exception as exc:
                    e = str(exc)
                    if "429" in e or "rate" in e.lower():
                        MISTRAL_ROT.mark_limited(model)
                        MISTRAL_KEYS.mark_limited(api_key)
                        backoff = 0.5 * (2 ** attempt)
                        time.sleep(backoff)
                        continue
                    MISTRAL_KEYS.release(api_key)
                    print(f"[WARN] Mistral SDK: {exc}")

            ok, err = self._http(MISTRAL_API_URL, model, api_key, msgs, "mistral")
            if not ok and "rate" in err.lower():
                MISTRAL_ROT.mark_limited(model)
                MISTRAL_KEYS.mark_limited(api_key)
                backoff = 0.5 * (2 ** attempt)
                time.sleep(backoff)
                continue
            MISTRAL_KEYS.release(api_key)
            return ok, err

        return False, "Mistral: max retries exceeded."

    # ── OpenRouter (27+ free models, :free suffix) ───────
    def _openrouter(self):
        if not OPENROUTER_KEYS.has_keys():
            return False, "OpenRouter key not set."
        MAX_RETRIES = 3
        for attempt in range(MAX_RETRIES):
            api_key, _ = OPENROUTER_KEYS.acquire()
            if not api_key:
                return False, "All OpenRouter keys rate-limited."
            model = OPENROUTER_ROT.next_available()
            if model is None:
                OPENROUTER_KEYS.release(api_key)
                return False, "All OpenRouter models rate-limited."
            self.used_provider = "openrouter"
            self.used_model    = model
            self.provider_info.emit(f"openrouter:{model}")
            # OpenRouter requires extra headers for app identification
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
                "HTTP-Referer": "https://github.com/ghostoverlay",
                "X-Title": "GhostOverlay",
            }
            payload = {"model": model, "messages": self._build_msgs(),
                       "stream": True, "max_tokens": self.max_tokens, "temperature": self._temperature}
            try:
                with requests.post(OPENROUTER_API_URL, json=payload,
                                   headers=headers, stream=True, timeout=90) as r:
                    if r.status_code == 429:
                        OPENROUTER_ROT.mark_limited(model)
                        OPENROUTER_KEYS.mark_limited(api_key)
                        time.sleep(0.5 * (2 ** attempt))
                        continue
                    r.raise_for_status()
                    buf = ""
                    for raw_bytes in r.iter_content(chunk_size=64):
                        buf += raw_bytes.decode("utf-8", errors="ignore")
                        while "\n" in buf:
                            line, buf = buf.split("\n", 1)
                            line = line.strip()
                            if not line or not line.startswith("data: "):
                                continue
                            chunk = line[6:]
                            if chunk.strip() == "[DONE]":
                                OPENROUTER_KEYS.release(api_key)
                                return True, ""
                            try:
                                t = (json.loads(chunk).get("choices", [{}])[0]
                                     .get("delta", {}).get("content", ""))
                                if t:
                                    self.full_response += t
                                    self.chunk_received.emit(t)
                            except json.JSONDecodeError:
                                continue
                OPENROUTER_KEYS.release(api_key)
                return True, ""
            except Exception as exc:
                OPENROUTER_KEYS.release(api_key)
                return False, str(exc)
        return False, "OpenRouter: max retries exceeded."

    # ── Cerebras (OpenAI-compatible, ultra-fast) ──────────
    def _cerebras(self):
        if not CEREBRAS_KEYS.has_keys():
            return False, "Cerebras key not set."
        api_key, _ = CEREBRAS_KEYS.acquire()
        if not api_key:
            return False, "All Cerebras keys rate-limited."
        model = CEREBRAS_ROT.next_available()
        if model is None:
            CEREBRAS_KEYS.release(api_key)
            return False, "All Cerebras models rate-limited."
        self.used_provider = "cerebras"
        self.used_model    = model
        self.provider_info.emit(f"cerebras:{model}")
        ok, err = self._http(CEREBRAS_API_URL, model, api_key,
                             self._build_msgs(), "cerebras")
        if not ok and "rate" in err.lower():
            CEREBRAS_ROT.mark_limited(model)
            CEREBRAS_KEYS.mark_limited(api_key)
        else:
            CEREBRAS_KEYS.release(api_key)
        return ok, err

    # ── NVIDIA NIM (OpenAI-compatible, 1000 free credits) ─
    def _nvidia(self):
        if not NVIDIA_KEYS.has_keys():
            return False, "NVIDIA key not set."
        MAX_RETRIES = 3
        for attempt in range(MAX_RETRIES):
            api_key, _ = NVIDIA_KEYS.acquire()
            if not api_key:
                return False, "All NVIDIA keys rate-limited."
            model = NVIDIA_ROT.next_available()
            if model is None:
                NVIDIA_KEYS.release(api_key)
                return False, "All NVIDIA models rate-limited."
            self.used_provider = "nvidia"
            self.used_model    = model
            self.provider_info.emit(f"nvidia:{model}")
            ok, err = self._http(NVIDIA_API_URL, model, api_key,
                                 self._build_msgs(), "nvidia")
            if not ok and "rate" in err.lower():
                NVIDIA_ROT.mark_limited(model)
                NVIDIA_KEYS.mark_limited(api_key)
                time.sleep(0.5 * (2 ** attempt))
                continue
            NVIDIA_KEYS.release(api_key)
            return ok, err
        return False, "NVIDIA: max retries exceeded."

    # ── Ollama ───────────────────────────────────────────
    def _ollama(self):
        self.used_provider = "ollama"
        self.used_model    = OLLAMA_MODEL
        self.provider_info.emit(f"ollama:{OLLAMA_MODEL}")
        payload = {
            "model": OLLAMA_MODEL, "prompt": self.prompt,
            "system": self.system, "stream": True,
            "options": {"temperature": self._temperature, "num_predict": 1024},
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
        msgs = self._build_msgs()
        return self._http(url, model, key, msgs, label)

    # ── Shared HTTP streaming ────────────────────────────
    def _http(self, url, model, key, msgs, label=""):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        payload = {"model": model, "messages": msgs,
                   "stream": True, "max_tokens": 4096, "temperature": self._temperature}
        try:
            sess = _get_session(label)
            with sess.post(url, json=payload, headers=headers,
                           stream=True, timeout=60) as r:
                if r.status_code == 429:
                    return False, f"rate limit {label}:{model}"
                r.raise_for_status()
                # iter_content(32) gives lower TTFT than iter_lines()
                buf = ""
                for raw_bytes in r.iter_content(chunk_size=32):
                    buf += raw_bytes.decode("utf-8", errors="ignore")
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        line = line.strip()
                        if not line or not line.startswith("data: "):
                            continue
                        chunk = line[6:]
                        if chunk.strip() == "[DONE]":
                            return True, ""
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
#  Voice input — AssemblyAI Real-Time Streaming
#  WASAPI loopback (interviewer audio only, no mic)
#  Captures the digital audio stream going to speakers/headphones.
#  Works with Zoom, Teams, Meet, any browser-based interview platform.
#  Ultra-fast LLM response when interviewer stops speaking.
# ─────────────────────────────────────────────────────────
try:
    import pyaudiowpatch as _pawp
    WASAPI_AVAILABLE = True
except ImportError:
    WASAPI_AVAILABLE = False

try:
    import websockets
    import asyncio
    ASSEMBLYAI_AVAILABLE = True
except ImportError:
    ASSEMBLYAI_AVAILABLE = False

# SpeechRecognition mic fallback
try:
    import speech_recognition as _sr
    SR_AVAILABLE = True
except ImportError:
    SR_AVAILABLE = False


class VoiceWorker(QThread):
    """
    WASAPI loopback → AssemblyAI Universal Streaming v3  (MERGED BEST)

    CONTINUOUS mode — Smart Sentence Gate:
      Collects finals into a buffer. Fires LLM when:
        • Natural sentence end (.?!) + 1.2s silence + ≥4 words
        • ≥6 words + 2.2s silence
        • Buffer age ≥ 18s (force-fire)
      Short fragments and mid-sentence pauses are suppressed.

    PTT mode — Zero-lag pre-connected:
      WS connects at toggle time. Key press just gates audio (zero lag).
      Key release sends ForceEndpoint — flushes finals WITHOUT closing WS.
      Session stays alive for the next hold.
    """
    transcript_ready   = pyqtSignal(str)
    status_update      = pyqtSignal(str)
    partial_transcript = pyqtSignal(str)
    ws_connected       = pyqtSignal()    # emitted when WS is live

    SAMPLE_RATE         = 16000
    CHUNK_MS            = 80
    MIN_CHARS           = 8
    SENTENCE_END_CHARS  = frozenset(".?!")
    MIN_WORDS_TO_FIRE   = 4
    SILENCE_FIRE_SECS   = 1.2
    MAX_BUFFER_SECS     = 18.0

    # Question-start words — if a final turn begins with these it's almost certainly
    # a complete question and we fire immediately without waiting for silence
    _Q_STARTERS = frozenset([
        "what", "how", "why", "when", "where", "who", "which", "whose", "whom",
        "can", "could", "would", "should", "will", "do", "does", "did", "is",
        "are", "was", "were", "have", "has", "had",
        "tell", "explain", "describe", "define", "compare", "differentiate",
        "list", "name", "give", "walk", "talk", "discuss", "elaborate",
        "write", "implement", "code", "build", "design", "create",
    ])

    @staticmethod
    def _is_complete_question(text: str) -> bool:
        """
        Return True if this transcript looks like a complete, answerable question.
        Fires the LLM immediately without waiting for silence.

        Heuristics (in priority order):
        1. Ends with ?  → always complete
        2. Starts with a question/command word + has ≥5 words → complete
        3. Ends with . or ! + has ≥8 words → complete statement/instruction
        """
        t = text.strip()
        if not t:
            return False
        words = t.split()
        n = len(words)

        # 1. Explicit question mark
        if t.endswith("?"):
            return True

        # 2. Starts with question/command word and is long enough to be a full question
        first = words[0].lower().rstrip(".,!?")
        if first in VoiceWorker._Q_STARTERS and n >= 5:
            return True

        # 3. Complete declarative sentence (instruction / "tell me about X")
        if t[-1] in ".!" and n >= 8:
            return True

        return False

    def __init__(self, api_key: str, device_index: int = None,
                 language: str = "en", ptt_mode: bool = False, parent=None):
        super().__init__(parent)
        self._running         = True
        self._api_key         = api_key
        self._device_index    = device_index
        self._language        = language
        self._ptt_mode        = ptt_mode
        self._ptt_recording   = False
        self._ws              = None
        self._loop            = None
        self._current_partial = ""
        # Sentence accumulation buffer for smart gate (continuous mode)
        self._sentence_buf    = []
        self._last_final_t    = 0.0
        self._buf_start_t     = 0.0
        # PTT accumulation
        self._ptt_buf         = []
        self._ptt_partial     = ""
        # WS ready event (for UI to check before key press)
        self._ws_ready        = threading.Event()

    # ── PTT controls ──────────────────────────────────────
    def ptt_start(self):
        """Instant — WS already connected, just start gating audio."""
        self._ptt_recording = True
        self._ptt_buf       = []
        self._ptt_partial   = ""
        self._current_partial = ""

    def ptt_stop(self):
        """Key released — send Terminate to flush transcript, then reconnect for next press."""
        self._ptt_recording = False
        if self._loop and self._ws:
            asyncio.run_coroutine_threadsafe(self._terminate_turn(), self._loop)

    async def _terminate_turn(self):
        """
        AssemblyAI v3 PTT flush:
        Send Terminate → server sends back Termination event with final transcript
        → transcript_ready fires → UI calls _start_query.
        After Termination the WS closes; the outer retry loop reconnects automatically
        so the next PTT press has a fresh session ready.
        """
        try:
            if self._ws:
                await self._ws.send(json.dumps({"type": "Terminate"}))
                print("[PTT] Terminate sent — waiting for Termination event")
        except Exception as exc:
            print(f"[PTT] Terminate err: {exc}")

    def stop(self):
        self._running = False
        self._ptt_recording = False
        if self._loop and self._ws:
            asyncio.run_coroutine_threadsafe(self._close_ws(), self._loop)

    async def _close_ws(self):
        try:
            if self._ws:
                await self._ws.send(json.dumps({"type": "Terminate"}))
                await asyncio.sleep(0.2)
                await self._ws.close()
        except Exception:
            pass

    # ── Entry point ───────────────────────────────────────
    def run(self):
        if not self._api_key or self._api_key == "your_assemblyai_api_key_here":
            self.status_update.emit("🎙 AssemblyAI key missing in config.ini")
            return
        if WASAPI_AVAILABLE and ASSEMBLYAI_AVAILABLE:
            self._run_assemblyai()
        elif SR_AVAILABLE:
            self.status_update.emit("🎙 WASAPI unavailable — using mic fallback")
            self._run_sr_fallback()
        else:
            self.status_update.emit("🎙 pip install PyAudioWPatch websockets")

    def _run_assemblyai(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._stream_audio())
        except Exception as exc:
            self.status_update.emit(f"🎙 Stream error: {exc}")
        finally:
            self._loop.close()

    async def _stream_audio(self):
        p = _pawp.PyAudio()

        if self._device_index is not None:
            try:
                device = p.get_device_info_by_index(self._device_index)
                self.status_update.emit(f"🎙 Dev {self._device_index}: {device['name'][:26]}")
            except Exception as exc:
                self.status_update.emit(f"🎙 Device error: {exc}")
                p.terminate(); return
        else:
            device = self._find_loopback(p)
            if device is None:
                self.status_update.emit("🎙 No WASAPI loopback found")
                p.terminate(); return
            self.status_update.emit(f"🎙 Loopback: {device['name'][:26]}")

        dev_rate   = int(device["defaultSampleRate"])
        dev_ch     = device.get("maxInputChannels", 2)
        dev_idx    = self._device_index if self._device_index is not None else device["index"]
        chunk_size = int(dev_rate * self.CHUNK_MS / 1000)

        try:
            stream = p.open(
                format=_pawp.paFloat32, channels=dev_ch, rate=dev_rate,
                input=True, input_device_index=dev_idx,
                frames_per_buffer=chunk_size,
            )
        except Exception as exc:
            self.status_update.emit(f"🎙 Stream open failed: {exc}")
            p.terminate(); return

        lang_models = {
            "hi": "universal-streaming-hindi",
            "es": "universal-streaming-spanish",
            "fr": "universal-streaming-french",
            "de": "universal-streaming-german",
        }
        speech_model = lang_models.get(self._language, "universal-streaming-english")
        from urllib.parse import urlencode
        url = (f"wss://streaming.assemblyai.com/v3/ws?"
               f"{urlencode({'sample_rate': self.SAMPLE_RATE, 'speech_model': speech_model, 'format_turns': 'true'})}")

        # Start silence-detector for continuous mode
        if not self._ptt_mode:
            asyncio.ensure_future(self._silence_ticker())

        retry = 0
        while self._running and retry < 5:
            try:
                async with websockets.connect(
                    url,
                    additional_headers={"Authorization": self._api_key},
                    ping_interval=20,    # keep-alive pings prevent idle disconnect
                    ping_timeout=10,
                    open_timeout=8,
                ) as ws:
                    self._ws = ws
                    retry    = 0
                    self._ws_ready.set()
                    self.ws_connected.emit()
                    label = f"hold {PTT_KEY.upper()} to record" if self._ptt_mode else "listening…"
                    self.status_update.emit(f"🎙 Ready — {label}")

                    receiver = asyncio.create_task(self._receive(ws))
                    try:
                        while self._running:
                            raw = await self._loop.run_in_executor(
                                None,
                                lambda: stream.read(chunk_size, exception_on_overflow=False)
                            )
                            # PTT: send silence bytes when not recording (keeps WS alive)
                            if self._ptt_mode and not self._ptt_recording:
                                silence = bytes(chunk_size * 2)
                                await ws.send(silence)
                                await asyncio.sleep(0.02)
                                continue

                            arr = np.frombuffer(raw, dtype=np.float32)
                            if dev_ch > 1:
                                arr = arr.reshape(-1, dev_ch).mean(axis=1)
                            if dev_rate != self.SAMPLE_RATE:
                                n   = int(len(arr) * self.SAMPLE_RATE / dev_rate)
                                arr = np.interp(
                                    np.linspace(0, len(arr)-1, n),
                                    np.arange(len(arr)), arr
                                ).astype(np.float32)
                            pcm16 = (arr * 32767).astype(np.int16)
                            await ws.send(pcm16.tobytes())

                    except websockets.exceptions.ConnectionClosed as e:
                        print(f"[VOICE] Closed: {e}")
                        self._ws_ready.clear()
                        retry += 1
                        await asyncio.sleep(1)
                    finally:
                        receiver.cancel()
                        try:
                            await receiver
                        except asyncio.CancelledError:
                            pass

            except Exception as exc:
                self.status_update.emit(f"🎙 Error: {exc}")
                self._ws_ready.clear()
                # Only increment retry if ConnectionClosed didn't already do it
                if not isinstance(exc, websockets.exceptions.ConnectionClosed):
                    retry += 1
                if retry < 5:
                    await asyncio.sleep(min(2 * retry, 6))

        stream.stop_stream(); stream.close(); p.terminate()

    # ── Silence ticker — smart gate for continuous mode ───
    async def _silence_ticker(self):
        """
        Fallback for incomplete sentences that didn't trigger instant fire.
        Polls every 200ms. Only fires if the buffered text still hasn't been
        recognised as a complete question after silence.
        """
        while self._running:
            await asyncio.sleep(0.2)
            if not self._sentence_buf:
                continue
            now     = time.monotonic()
            silence = now - self._last_final_t
            age     = now - self._buf_start_t
            text    = " ".join(self._sentence_buf)
            words   = len(text.split())

            # Re-check question completion on accumulated buffer
            # (speaker may have finished the question across multiple turns)
            if self._is_complete_question(text) and silence >= 0.3:
                self._fire_sentence_buf()
                continue

            ends_naturally = text.rstrip()[-1:] in self.SENTENCE_END_CHARS
            if (
                (ends_naturally and silence >= 0.6 and words >= 3) or
                (silence >= self.SILENCE_FIRE_SECS and words >= self.MIN_WORDS_TO_FIRE) or
                (age >= self.MAX_BUFFER_SECS and words >= 3)
            ):
                self._fire_sentence_buf()

    def _fire_sentence_buf(self):
        text = " ".join(self._sentence_buf).strip()
        self._sentence_buf = []
        self._buf_start_t  = 0.0
        if text and len(text) >= self.MIN_CHARS:
            self.partial_transcript.emit(f"✓ {text}")
            self.transcript_ready.emit(text)

    # ── Transcript receiver ───────────────────────────────
    async def _receive(self, ws):
        try:
            async for msg in ws:
                if not self._running:
                    break
                data = json.loads(msg)
                t    = data.get("type")

                if t == "Begin":
                    print(f"[VOICE] Session: {data.get('id','')[:12]}")

                elif t == "Turn":
                    text     = data.get("transcript", "").strip()
                    is_final = data.get("end_of_turn", False)
                    if not text:
                        continue

                    self._current_partial = text
                    self.partial_transcript.emit(text)
                    self.status_update.emit(f"🎙 {text[:65]}…")

                    if is_final:
                        now = time.monotonic()
                        if self._ptt_mode:
                            self._ptt_buf.append(text)
                            self._ptt_partial = ""
                            print(f"[PTT] +final ({len(self._ptt_buf)} turns): {text[:50]}")
                        else:
                            # ── Question-completion detection ─────────────────
                            # Combine any buffered context with this new final turn
                            candidate = " ".join(self._sentence_buf + [text]).strip()

                            if self._is_complete_question(candidate):
                                # Fire immediately — no silence wait needed
                                self._sentence_buf = []
                                self._buf_start_t  = 0.0
                                self._last_final_t = now
                                self._current_partial = ""
                                print(f"[VOICE] ⚡ Instant fire (complete Q): {candidate[:60]}")
                                if len(candidate) >= self.MIN_CHARS:
                                    self.partial_transcript.emit(f"✓ {candidate}")
                                    self.transcript_ready.emit(candidate)
                            else:
                                # Incomplete — accumulate and let silence ticker decide
                                if not self._sentence_buf:
                                    self._buf_start_t = now
                                self._sentence_buf.append(text)
                                self._last_final_t = now
                                self._current_partial = ""
                                print(f"[VOICE] Buf ({len(self._sentence_buf)} turns): {text[:50]}")

                elif t == "Termination":
                    pending = self._current_partial.strip()
                    if self._ptt_mode:
                        # Collect any pending partial not yet in buf
                        if pending and pending not in self._ptt_buf:
                            self._ptt_buf.append(pending)
                        full = " ".join(self._ptt_buf).strip()
                        if full and len(full) >= self.MIN_CHARS:
                            self.partial_transcript.emit(f"✓ {full}")
                            self.transcript_ready.emit(full)
                        else:
                            self.status_update.emit("🎙 PTT — nothing captured")
                        self._ptt_buf     = []
                        self._ptt_partial = ""
                    else:
                        if pending and len(pending) >= self.MIN_CHARS:
                            self.partial_transcript.emit(f"✓ {pending}")
                            self.transcript_ready.emit(pending)
                    self._current_partial = ""
                    self.status_update.emit("🎙 Session ended — reconnecting…")
                    break   # exits _receive; outer loop reconnects WS automatically

                # (ForcedEndpoint was AssemblyAI v2 only — not used in v3)

        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.status_update.emit(f"🎙 Recv error: {exc}")
            print(f"[VOICE ERR] {exc}")

    def _find_loopback(self, p):
        try:
            wasapi      = p.get_host_api_info_by_type(_pawp.paWASAPI)
            default_out = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
            for i in range(p.get_device_count()):
                dev = p.get_device_info_by_index(i)
                if dev.get("isLoopbackDevice") and default_out["name"] in dev["name"]:
                    dev["index"] = i
                    return dev
        except Exception as exc:
            self.status_update.emit(f"🎙 WASAPI enum: {exc}")
        return None

    def _run_sr_fallback(self):
        r = _sr.Recognizer()
        r.energy_threshold = 300
        r.dynamic_energy_threshold = True
        with _sr.Microphone() as src:
            r.adjust_for_ambient_noise(src, duration=1)
            self.status_update.emit("🎙 Mic fallback — listening…")
            while self._running:
                try:
                    audio = r.listen(src, timeout=8, phrase_time_limit=15)
                    text  = r.recognize_google(audio)
                    if len(text) >= self.MIN_CHARS:
                        self.transcript_ready.emit(text)
                except _sr.WaitTimeoutError:
                    pass
                except Exception as exc:
                    self.status_update.emit(f"🎙 SR err: {exc}")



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
        self._busy         = False    # set True while AI is processing
        self._last_sent    = ""
        self._last_ocr     = ""
        self._pending_text = ""
        self._pending_time = 0.0      # time when pending text was first seen
        self._lock         = threading.Lock()

    def set_busy(self, busy: bool):
        """Called from main thread when AI worker starts/finishes."""
        self._busy = busy

    def run(self):
        self.status_update.emit("👁 Auto: watching")
        while self._running:
            t0 = time.time()

            # Skip OCR entirely while AI is busy — saves CPU and avoids queue spam
            if self._busy:
                time.sleep(AUTO_POLL)
                continue

            try:
                future = _ocr_pool.submit(capture_screen_text)
                cur    = future.result(timeout=20)
            except Exception as exc:
                self.status_update.emit(f"OCR err: {exc}")
                time.sleep(AUTO_POLL)
                continue

            if cur:
                self._process(cur)

            elapsed = time.time() - t0
            time.sleep(max(0.1, AUTO_POLL - elapsed))

    def _process(self, cur: str):
        now = time.time()

        # Check if a pending debounce has expired (must check BEFORE updating _last_ocr)
        if self._pending_text and cur == self._last_ocr:
            if (now - self._pending_time) >= AUTO_DEBOUNCE:
                self._fire(self._pending_text)
            return

        # Nothing changed
        if cur == self._last_ocr:
            return

        self._last_ocr = cur

        sim     = text_sim(self._last_sent, cur)
        ch_diff = abs(len(cur) - len(self._last_sent))

        # Not enough change — ignore
        if sim >= AUTO_SIM and ch_diff < AUTO_MIN_CHARS:
            return

        # Large change — fire immediately
        if sim < 0.60 or ch_diff > 200:
            self.status_update.emit("👁 Big change — firing!")
            self._fire(cur)
            return

        # Medium change — start debounce timer (only set _pending_time when text CHANGES)
        if cur != self._pending_text:
            self._pending_text = cur
            self._pending_time = now   # timestamp of first observation of this text
            self.status_update.emit("👁 Change detected — debouncing…")

    def _fire(self, text: str):
        self._last_sent    = text
        self._pending_text = ""
        self._pending_time = 0.0
        self.status_update.emit("👁 Querying AI…")
        self.question_changed.emit(text)

    def reset_baseline(self, text: str = ""):
        with self._lock:
            self._last_sent    = text
            self._last_ocr     = text
            self._pending_text = ""
            self._pending_time = 0.0

    def stop(self):
        self._running = False


# ─────────────────────────────────────────────────────────
#  OCR Region Picker — full-screen drag overlay
# ─────────────────────────────────────────────────────────
#  OCR Region Picker — full-screen drag overlay
# ─────────────────────────────────────────────────────────
class _OCRRegionPicker(QWidget):
    region_selected = pyqtSignal(dict)
    cancelled       = pyqtSignal()

    def __init__(self):
        super().__init__(None)   # top-level, no parent
        self.setWindowFlags(
            Qt.FramelessWindowHint |
            Qt.WindowStaysOnTopHint |
            Qt.Tool
        )
        # Semi-transparent black background — no WA_TranslucentBackground
        # (avoids compositor issues on Windows)
        self.setStyleSheet("background: rgba(0,0,0,0);")
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setCursor(Qt.CrossCursor)
        self._start   = None
        self._end     = None
        self._drawing = False
        self._done    = False   # guard: emit only once

        # Cover all screens
        from PyQt5.QtWidgets import QApplication as _QApp
        vg = _QApp.primaryScreen().virtualGeometry()
        self.setGeometry(vg)

    def showEvent(self, e):
        super().showEvent(e)
        self.setFocus()          # ensure keyboard events arrive
        self.activateWindow()

    def paintEvent(self, e):
        from PyQt5.QtGui import QPainter, QColor, QPen, QFont
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        # Dark overlay over everything
        p.fillRect(self.rect(), QColor(0, 0, 0, 140))

        if self._start and self._end:
            r = self._rect()
            # Cut out selected region (show screen through)
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillRect(r, QColor(0, 0, 0, 0))
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            # Blue border around selection
            p.setPen(QPen(QColor(59, 130, 246), 2))
            p.drawRect(r)
            # Size label above selection
            p.setPen(QColor(255, 255, 255))
            p.setFont(QFont("Segoe UI", 11, QFont.Bold))
            label = f"  {r.width()} × {r.height()}  "
            lx = r.x()
            ly = r.y() - 22 if r.y() > 30 else r.y() + r.height() + 6
            p.fillRect(lx, ly, len(label) * 8, 20, QColor(30, 80, 200, 200))
            p.drawText(lx + 4, ly + 14, f"{r.width()} × {r.height()}")
        else:
            # Instructions
            p.setPen(QColor(255, 255, 255))
            p.setFont(QFont("Segoe UI", 16, QFont.Bold))
            p.drawText(self.rect(), Qt.AlignCenter,
                       "Drag to select OCR region\n\n"
                       "Esc = cancel    Enter = reset to full screen")

    def _rect(self):
        from PyQt5.QtCore import QRect
        x1, y1 = self._start.x(), self._start.y()
        x2, y2 = self._end.x(),   self._end.y()
        return QRect(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._start   = e.pos()
            self._end     = e.pos()
            self._drawing = True

    def mouseMoveEvent(self, e):
        if self._drawing:
            self._end = e.pos()
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._drawing and not self._done:
            self._drawing = False
            self._end = e.pos()
            r = self._rect()
            if r.width() > 20 and r.height() > 20:
                self._done = True
                region = {"left": r.x(), "top": r.y(),
                          "width": r.width(), "height": r.height()}
                # Emit BEFORE close — WA_DeleteOnClose is removed to prevent premature deletion
                self.region_selected.emit(region)
                self.close()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.cancelled.emit()
            self.close()
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter):
            save_ocr_region(None)
            self.cancelled.emit()
            self.close()


# ─────────────────────────────────────────────────────────
#  Settings & JSON Builder Window
# ─────────────────────────────────────────────────────────
class ConfigBuilderWorker(QThread):
    finished = pyqtSignal(str)
    error = pyqtSignal(str)
    
    def __init__(self, prompt: str, provider: str):
        super().__init__()
        self.prompt = prompt
        self.provider = provider.lower()
        
    def run(self):
        try:
            pro_map = {
                "groq": ("Groq", "https://api.groq.com/openai/v1/chat/completions", "llama-3.3-70b-versatile"),
                "mistral": ("Mistral", "https://api.mistral.ai/v1/chat/completions", "mistral-large-latest"),
                "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1/chat/completions", "anthropic/claude-3.5-sonnet"),
                "gemini": ("Gemini", "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent", None)
            }
            if self.provider not in pro_map:
                self.error.emit(f"Unsupported provider: {self.provider}")
                return
                
            cfg_section, endpoint, default_model = pro_map[self.provider]
            keys = [k.strip() for k in cfg.get(cfg_section, "api_key", fallback="").split(",") if k.strip() and "your_" not in k]
            key = keys[0] if keys else ""
            if not key:
                self.error.emit(f"No valid {cfg_section} key available in config.ini")
                return
                
            sys_msg = '''You are an expert technical recruiter and JSON architect.
Based on the user's background, generate a JSON response strictly adhering to this format:
{
  "session_context": {
    "name": "User Name or Role",
    "company": "Target Company",
    "role": "Target Role",
    "resume": "Detailed summary of experience...",
    "jd": "Typical Job description based on prompt...",
    "notes": "Key selling points"
  },
  "projects": [
    {
      "name": "Project Name",
      "tagline": "Short tagline",
      "tech_stack": ["Python", "etc"],
      "description": "...",
      "architecture": "...",
      "design_decisions": "...",
      "challenges": "...",
      "outcomes": "...",
      "tags": ["python", "aws"]
    }
  ],
  "stories": [
    {
      "tags": ["leadership", "conflict", "problem-solving"],
      "situation": "...",
      "task": "...",
      "action": "...",
      "result": "..."
    }
  ]
}
Return ONLY valid JSON. No markdown wrappers. Ensure it contains at least 3 detailed projects and 3 behavioral stories.'''

            import requests, json
            headers = {"Content-Type": "application/json"}
            if self.provider == "gemini":
                headers["x-goog-api-key"] = key
                payload = {
                    "systemInstruction": {"parts": [{"text": sys_msg}]},
                    "contents": [{"parts": [{"text": self.prompt}]}],
                    "generationConfig": {"temperature": 0.5, "responseMimeType": "application/json"}
                }
                r = requests.post(endpoint, json=payload, headers=headers, timeout=90)
                r.raise_for_status()
                res = r.json()
                content = res['candidates'][0]['content']['parts'][0]['text']
            else:
                headers["Authorization"] = f"Bearer {key}"
                if self.provider == "openrouter":
                    headers["HTTP-Referer"] = "https://ghostoverlay.local"
                
                payload = {
                    "model": default_model,
                    "messages": [
                        {"role": "system", "content": sys_msg},
                        {"role": "user", "content": self.prompt}
                    ],
                    "temperature": 0.5
                }
                if self.provider != "openrouter":
                    payload["response_format"] = {"type": "json_object"}
                    
                r = requests.post(endpoint, json=payload, headers=headers, timeout=90)
                r.raise_for_status()
                res = r.json()
                content = res['choices'][0]['message']['content']
                
            # Strip markdown if present
            content = content.replace("```json", "").replace("```", "").strip()
            data = json.loads(content)
            
            def validate(t, d):
                if t == "session_context" and not isinstance(d, dict): return False
                if t == "projects" and not isinstance(d, list): return False
                if t == "stories" and not isinstance(d, list): return False
                return True
            
            saved_anything = False
            if 'session_context' in data and validate('session_context', data['session_context']):
                if "name" in data['session_context'] and "resume" in data['session_context']:
                    with open(_CONTEXT_FILE, "w", encoding="utf-8") as f:
                        json.dump(data['session_context'], f, indent=2)
                    saved_anything = True
            if 'projects' in data and validate('projects', data['projects']):
                with open(_PROJECTS_FILE, "w", encoding="utf-8") as f:
                    json.dump(data['projects'], f, indent=2)
                saved_anything = True
            if 'stories' in data and validate('stories', data['stories']):
                with open(_STORIES_FILE, "w", encoding="utf-8") as f:
                    json.dump(data['stories'], f, indent=2)
                saved_anything = True
            
            if saved_anything:
                self.finished.emit("✓ Configs successfully generated and saved! Restart app to apply.")
            else:
                self.error.emit("Error: LLM generated invalid JSON structure.")
            
        except Exception as e:
            self.error.emit(f"Error: {str(e)}")


class VerifyWorker(QThread):
    result = pyqtSignal(str)
    
    def __init__(self, groq, mistral, gemini, openrouter):
        super().__init__()
        self.keys = {"Groq": groq, "Mistral": mistral, "Gemini": gemini, "OpenRouter": openrouter}
        
    def run(self):
        import requests
        results = []
        for p, key in self.keys.items():
            if not key or "your_" in key: continue
            try:
                # If comma-separated, test the first key
                key = key.split(',')[0].strip()
                endpoints = {
                    "Groq": ("https://api.groq.com/openai/v1/chat/completions", "llama-3.3-70b-versatile"),
                    "Mistral": ("https://api.mistral.ai/v1/chat/completions", "mistral-large-latest"),
                    "OpenRouter": ("https://openrouter.ai/api/v1/chat/completions", "anthropic/claude-3-haiku"),
                    "Gemini": ("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent", "")
                }
                url, mod = endpoints[p]
                if p == "Gemini":
                    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
                    payload = {"contents": [{"parts": [{"text" : "ping"}]}], "generationConfig": {"maxOutputTokens": 1}}
                    r = requests.post(url, headers=headers, json=payload, timeout=10)
                else:
                    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                    payload = {"model": mod, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1}
                    r = requests.post(url, headers=headers, json=payload, timeout=10)
                
                if r.status_code == 200:
                    results.append(f"✓ {p} OK")
                else:
                    results.append(f"✗ {p} FAIL ({r.status_code})")
            except Exception as e:
                results.append(f"✗ {p} ERR")
                
        if not results:
            self.result.emit("No valid keys to verify.")
        else:
            self.result.emit(" | ".join(results))



class SettingsWindow(QWidget):
    def __init__(self):
        super().__init__()
        from PyQt5.QtWidgets import QTabWidget, QFormLayout, QScrollArea, QLineEdit, QFrame, QVBoxLayout, QWidget, QTextEdit, QLabel, QPushButton, QComboBox, QHBoxLayout
        from PyQt5.QtCore import Qt
        import sys
        self.setWindowTitle("Settings & AI Builder")
        self.setWindowFlags(Qt.Window | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        self.setAttribute(Qt.WA_NativeWindow, True)
        self.resize(600, 750)
        self.setStyleSheet("""
            QWidget {
                background-color: rgba(14,18,32,250);
                color: rgba(220,228,255,240);
                font-family: 'Segoe UI Variable', 'Segoe UI', sans-serif;
                font-size: 13px;
            }
            QTabWidget::pane {
                border: 1px solid rgba(100,80,220,160);
                background: rgba(10,11,18,245);
                border-radius: 6px;
            }
            QTabBar::tab {
                background: rgba(20,24,48,210);
                color: rgba(130,145,180,180);
                padding: 10px 18px;
                border: 1px solid rgba(100,80,220,160);
                border-bottom: none;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                margin-right: 4px;
            }
            QTabBar::tab:selected {
                background: rgba(10,11,18,245);
                color: #7C6FFF;
                font-weight: bold;
                border-bottom: 2px solid #7C6FFF;
            }
            QTextEdit, QLineEdit, QComboBox {
                background-color: rgba(6,8,18,220);
                color: rgba(220,228,255,240);
                border: 1px solid rgba(100,80,220,160);
                border-radius: 6px;
                padding: 8px;
                font-size: 14px;
            }
            QPushButton {
                background-color: rgba(20,24,48,210);
                color: rgba(220,228,255,240);
                border: 1px solid rgba(100,80,220,160);
                border-radius: 8px;
                padding: 10px 16px;
                font-size: 13px;
                font-weight: bold;
                letter-spacing: 0.5px;
            }
            QPushButton:hover {
                background-color: rgba(50,45,110,230);
                border-color: #7C6FFF;
            }
            QPushButton:pressed {
                background-color: rgba(10,11,18,245);
            }
            QLabel {
                font-weight: 500;
            }
            QScrollArea {
                border: none;
                background: transparent;
            }
        """)

        main_layout = QVBoxLayout(self)
        
        tabs = QTabWidget()
        main_layout.addWidget(tabs)
        
        # ── Tab 1: API Keys & Chain ──
        tab1 = QWidget()
        key_lay = QVBoxLayout(tab1)
        
        self.groq_key_input = QTextEdit()
        self.groq_key_input.setFixedHeight(40)
        self.groq_key_input.setPlaceholderText("Groq API Key(s)")
        self.groq_key_input.setPlainText(cfg.get("Groq", "api_key", fallback=""))
        key_lay.addWidget(QLabel("Groq API Key(s):"))
        key_lay.addWidget(self.groq_key_input)
        
        self.mistral_key_input = QTextEdit()
        self.mistral_key_input.setFixedHeight(40)
        self.mistral_key_input.setPlaceholderText("Mistral API Key(s)")
        self.mistral_key_input.setPlainText(cfg.get("Mistral", "api_key", fallback=""))
        key_lay.addWidget(QLabel("Mistral API Key(s):"))
        key_lay.addWidget(self.mistral_key_input)

        self.gemini_key_input = QTextEdit()
        self.gemini_key_input.setFixedHeight(40)
        self.gemini_key_input.setPlaceholderText("Gemini API Key(s)")
        self.gemini_key_input.setPlainText(cfg.get("Gemini", "api_key", fallback=""))
        key_lay.addWidget(QLabel("Gemini API Key(s):"))
        key_lay.addWidget(self.gemini_key_input)

        self.openrouter_key_input = QTextEdit()
        self.openrouter_key_input.setFixedHeight(40)
        self.openrouter_key_input.setPlaceholderText("OpenRouter API Key(s)")
        self.openrouter_key_input.setPlainText(cfg.get("OpenRouter", "api_key", fallback=""))
        key_lay.addWidget(QLabel("OpenRouter API Key(s):"))
        key_lay.addWidget(self.openrouter_key_input)

        self.assembly_key_input = QTextEdit()
        self.assembly_key_input.setFixedHeight(40)
        self.assembly_key_input.setPlaceholderText("AssemblyAI API Key (Voice)")
        self.assembly_key_input.setPlainText(cfg.get("AssemblyAI", "api_key", fallback=""))
        key_lay.addWidget(QLabel("AssemblyAI API Key (Voice):"))
        key_lay.addWidget(self.assembly_key_input)

        self.fallback_input = QTextEdit()
        self.fallback_input.setFixedHeight(40)
        self.fallback_input.setPlaceholderText("groq, mistral, gemini, openrouter")
        self.fallback_input.setPlainText(cfg.get("Provider", "fallback_sequence", fallback="groq, mistral, openrouter"))
        key_lay.addWidget(QLabel("Fallback Chain Sequence:"))
        key_lay.addWidget(self.fallback_input)
        
        save_keys_btn = QPushButton("Save Configs & Verify Keys")
        save_keys_btn.setFixedHeight(30)
        save_keys_btn.clicked.connect(self.save_keys)
        key_lay.addWidget(save_keys_btn)
        
        self.verify_label = QLabel("")
        self.verify_label.setStyleSheet("color: green;")
        key_lay.addWidget(self.verify_label)
        
        tabs.addTab(tab1, "API Keys & Sequence")
        
        # ── Tab 2: Model Configuration ──
        tab2 = QWidget()
        mod_lay = QVBoxLayout(tab2)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll_w = QWidget()
        form_lay = QFormLayout(scroll_w)
        
        self.model_inputs = {}
        defaults = {
            "Groq": {"voice_model": getattr(sys.modules[__name__], "GROQ_VOICE_MODEL", "openai/gpt-oss-20b"), "general_model": getattr(sys.modules[__name__], "GROQ_GENERAL_MODEL", "llama-3.3-70b-versatile"), "coding_model": getattr(sys.modules[__name__], "GROQ_CODING_MODEL", "openai/gpt-oss-120b")},
            "Mistral": {"voice_model": getattr(sys.modules[__name__], "MISTRAL_VOICE_MODEL", "mistral-small-latest"), "general_model": getattr(sys.modules[__name__], "MISTRAL_GENERAL_MODEL", "mistral-large-latest"), "coding_model": getattr(sys.modules[__name__], "MISTRAL_CODING_MODEL", "codestral-latest")},
            "Gemini": {"voice_model": getattr(sys.modules[__name__], "GEMINI_VOICE_MODEL", "gemini-2.0-flash"), "general_model": getattr(sys.modules[__name__], "GEMINI_GENERAL_MODEL", "gemini-2.5-flash"), "coding_model": getattr(sys.modules[__name__], "GEMINI_CODING_MODEL", "gemini-2.5-pro")},
            "OpenRouter": {"voice_model": getattr(sys.modules[__name__], "OPENROUTER_VOICE_MODEL", ""), "general_model": getattr(sys.modules[__name__], "OPENROUTER_GENERAL_MODEL", ""), "coding_model": getattr(sys.modules[__name__], "OPENROUTER_CODING_MODEL", "")}
        }
        
        for prov in ["Groq", "Mistral", "Gemini", "OpenRouter"]:
            lbl = QLabel(f"<b style='font-size:14px;color:#8ab4f8'>{prov} Models</b>")
            form_lay.addRow(lbl)
            
            for mtype in ["voice_model", "general_model", "coding_model"]:
                inp = QLineEdit()
                def_v = defaults.get(prov, {}).get(mtype, "")
                if def_v:
                    inp.setPlaceholderText(f"Default: {def_v}")
                inp.setText(cfg.get(prov, mtype, fallback=def_v))
                form_lay.addRow(f"{mtype}:", inp)
                self.model_inputs[f"{prov}_{mtype}"] = (prov, mtype, inp)
            form_lay.addRow(QLabel(""), QLabel("")) # whitespace separator
            
        scroll.setWidget(scroll_w)
        mod_lay.addWidget(scroll)
        save_mod_btn = QPushButton("Save Models (Requires App Restart)")
        save_mod_btn.setFixedHeight(30)
        save_mod_btn.clicked.connect(self.save_keys)
        mod_lay.addWidget(save_mod_btn)
        
        tabs.addTab(tab2, "Model Selector")
        
        # ── Tab 3: JSON Generation & Import ──
        tab3 = QWidget()
        lay3 = QVBoxLayout(tab3)
        
        lay3.addWidget(QLabel("<b>Import Custom Schema (JSON)</b>"))
        imp_row = QHBoxLayout()
        self.import_combo = QComboBox()
        self.import_combo.addItems(["session_context.json", "projects.json", "stories.json", "profiles.json"])
        imp_row.addWidget(self.import_combo)
        
        self.import_btn = QPushButton("Browse & Import")
        self.import_btn.clicked.connect(self.import_schema)
        imp_row.addWidget(self.import_btn)
        lay3.addLayout(imp_row)
        
        self.import_lbl = QLabel("")
        lay3.addWidget(self.import_lbl)
        
        line = QFrame(); line.setFrameShape(QFrame.HLine)
        lay3.addWidget(line)
        
        lay3.addWidget(QLabel("<b>AI Profile Builder</b>"))
        lbl_ai = QLabel("Describe your experience and the specific role. The AI will completely synthesize your GhostOverlay JSON datastore.")
        lbl_ai.setWordWrap(True)
        lay3.addWidget(lbl_ai)
        
        builder_row = QHBoxLayout()
        builder_row.addWidget(QLabel("Builder Provider:"))
        self.builder_provider_combo = QComboBox()
        self.builder_provider_combo.addItems(["Groq", "Mistral", "Gemini", "OpenRouter"])
        builder_row.addWidget(self.builder_provider_combo)
        lay3.addLayout(builder_row)
        
        self.prompt_input = QTextEdit()
        self.prompt_input.setPlaceholderText("E.g. I am a remote Senior Python Developer with 6 years experience in Django and AWS...")
        lay3.addWidget(self.prompt_input)
        
        self.build_btn = QPushButton("Generate & Overwrite All JSON Configs")
        self.build_btn.setFixedHeight(30)
        self.build_btn.setStyleSheet("background-color: #5b21b6; color: white; font-weight: bold;")
        self.build_btn.clicked.connect(self.run_builder)
        lay3.addWidget(self.build_btn)
        
        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        lay3.addWidget(self.status_lbl)
        
        tabs.addTab(tab3, "Schemas & Builder")

        # ── Tab 5: JD & Resume ───────────────────────────────────────────────
        tab5 = QWidget()
        lay5 = QVBoxLayout(tab5)
        lay5.setSpacing(8)

        lay5.addWidget(QLabel(
            "<b>Job Description</b>  <span style='color:#888;font-size:11px;'>"
            "Paste the full JD — replaces current target role automatically</span>"
        ))
        self.jd_input = QTextEdit()
        self.jd_input.setPlaceholderText("Paste job description here…")
        self.jd_input.setPlainText(load_session_context().get("jd", ""))
        self.jd_input.setMinimumHeight(120)
        lay5.addWidget(self.jd_input)

        lay5.addWidget(QLabel(
            "<b>Resume / Profile</b>  <span style='color:#888;font-size:11px;'>"
            "Paste your resume — projects are extracted and saved to projects.json</span>"
        ))
        self.resume_input = QTextEdit()
        self.resume_input.setPlaceholderText("Paste your resume here…")
        self.resume_input.setPlainText(load_session_context().get("resume", ""))
        self.resume_input.setMinimumHeight(160)
        lay5.addWidget(self.resume_input)

        self.jd_status_lbl = QLabel("")
        self.jd_status_lbl.setWordWrap(True)
        self.jd_status_lbl.setStyleSheet("color:#4ADE80; font-size:11px;")
        lay5.addWidget(self.jd_status_lbl)

        save_jd_btn = QPushButton("💾  Save JD + Resume  (auto-extracts projects)")
        save_jd_btn.setFixedHeight(34)
        save_jd_btn.setStyleSheet(
            "background:#1a3a1a; color:#4ADE80; font-weight:bold;"
            "border:1px solid #4ADE80; border-radius:6px; font-size:13px;"
        )
        save_jd_btn.clicked.connect(self._save_jd_resume)
        lay5.addWidget(save_jd_btn)

        tabs.addTab(tab5, "📋 JD & Resume")
        tab4 = QWidget()
        lay4 = QVBoxLayout(tab4)
        lay4.setSpacing(6)

        def _make_path_row(label: str, path: str):
            row_w = QWidget()
            row   = QHBoxLayout(row_w)
            row.setContentsMargins(0, 0, 0, 0)
            lbl = QLabel(label)
            lbl.setFixedWidth(160)
            lbl.setStyleSheet("color:#8ab4f8; font-weight:bold;")
            path_edit = QLineEdit(path)
            path_edit.setReadOnly(True)
            path_edit.setStyleSheet("color:#b0ffb0; background:rgba(6,8,18,200);")
            open_btn = QPushButton("📂")
            open_btn.setFixedWidth(36)
            open_btn.setToolTip("Open in Explorer")
            open_btn.setStyleSheet("padding:4px; font-size:14px;")
            _p = path  # capture for lambda
            open_btn.clicked.connect(lambda _, p=_p: __import__('subprocess').Popen(
                ['explorer', '/select,', p] if os.path.isfile(p)
                else ['explorer', p]
            ))
            row.addWidget(lbl)
            row.addWidget(path_edit)
            row.addWidget(open_btn)
            lay4.addWidget(row_w)

        lay4.addWidget(QLabel("<b>User Data Directory</b>"))
        _make_path_row("Data folder",       DATA_DIR)
        _make_path_row("config.ini",        CONFIG_FILE)
        _make_path_row("session_context",   os.path.join(DATA_DIR, "session_context.json"))
        _make_path_row("profiles.json",     os.path.join(DATA_DIR, "profiles.json"))
        _make_path_row("projects.json",     os.path.join(DATA_DIR, "projects.json"))
        _make_path_row("stories.json",      os.path.join(DATA_DIR, "stories.json"))
        _make_path_row("qa_config.json",    os.path.join(DATA_DIR, "qa_config.json"))
        _make_path_row("ocr_region.json",   os.path.join(DATA_DIR, "ocr_region.json"))
        _make_path_row("Screenshots",       SCREENSHOT_DIR)
        _make_path_row("History",           HISTORY_DIR)
        _make_path_row("Log file",          os.path.join(DATA_DIR, "ghostoverlay.log"))

        lay4.addSpacing(10)
        lay4.addWidget(QLabel("<b>Application Directory</b>"))
        _make_path_row("App folder",        APP_DIR)

        lay4.addStretch()
        tabs.addTab(tab4, "📁 File Locations")
        
        self._builder_worker = None
        self._verify_worker = None

    def _save_jd_resume(self):
        """Save JD + resume to session_context.json and extract projects to projects.json."""
        import json, os, re

        jd     = self.jd_input.toPlainText().strip()
        resume = self.resume_input.toPlainText().strip()

        if not jd and not resume:
            self.jd_status_lbl.setText("⚠ Nothing to save — paste JD or resume first.")
            self.jd_status_lbl.setStyleSheet("color:#F87171; font-size:11px;")
            return

        # ── Load existing context and update ─────────────────────────────────
        ctx = load_session_context()
        if jd:
            ctx["jd"] = jd
        if resume:
            ctx["resume"] = resume[:1200]   # keep compact for prompt injection

        # ── Extract name from resume (first non-empty line) ───────────────────
        if resume:
            first_line = next((l.strip() for l in resume.splitlines() if l.strip()), "")
            # Only update name if it looks like a real name (2-4 words, no special chars)
            if first_line and len(first_line.split()) <= 4 and re.match(r'^[A-Za-z\s]+$', first_line):
                ctx["name"] = first_line

        # ── Extract role from JD (first line or "Role:" pattern) ─────────────
        if jd:
            role_match = re.search(
                r'(?:role|position|title|job title)[:\s]+([^\n]{5,60})',
                jd, re.IGNORECASE
            )
            if role_match:
                ctx["role"] = role_match.group(1).strip()
            else:
                # Use first non-empty line of JD as role
                first_jd = next((l.strip() for l in jd.splitlines() if l.strip()), "")
                if first_jd and len(first_jd) < 80:
                    ctx["role"] = first_jd

        save_session_context(ctx)

        # ── Extract projects from resume ──────────────────────────────────────
        projects = []
        if resume:
            projects = self._extract_projects_from_resume(resume)
            if projects:
                proj_path = os.path.join(DATA_DIR, "projects.json")
                with open(proj_path, "w", encoding="utf-8") as f:
                    json.dump(projects, f, indent=2)

        # ── Status ────────────────────────────────────────────────────────────
        parts = []
        if jd:     parts.append("JD saved")
        if resume: parts.append("resume saved")
        if projects: parts.append(f"{len(projects)} project(s) extracted")
        self.jd_status_lbl.setText("✓ " + " · ".join(parts) + ". Restart not needed — active immediately.")
        self.jd_status_lbl.setStyleSheet("color:#4ADE80; font-size:11px;")

    @staticmethod
    def _extract_projects_from_resume(resume: str) -> list:
        """
        Parse resume text and extract project entries.
        Looks for a PROJECTS section and extracts each project block.
        Returns a list of dicts compatible with projects.json schema.
        """
        import re

        projects = []

        # Find the PROJECTS section
        proj_section_match = re.search(
            r'(?:PROJECTS?|PROJECT\s+PORTFOLIO|KEY\s+PROJECTS?)[:\s]*\n(.*?)(?=\n[A-Z]{3,}|\Z)',
            resume, re.IGNORECASE | re.DOTALL
        )
        if not proj_section_match:
            return projects

        section = proj_section_match.group(1)

        # Split into individual project blocks — each starts with a project name line
        # followed by Stack/Duration/bullet lines
        blocks = re.split(r'\n(?=[A-Z][^\n]{5,80}\n)', section)

        for block in blocks:
            block = block.strip()
            if not block:
                continue

            lines = [l.strip() for l in block.splitlines() if l.strip()]
            if not lines:
                continue

            name = lines[0]
            # Skip if name looks like a section header or bullet
            if name.startswith(('-', '•', '▸', '*')) or len(name) > 100:
                continue

            stack = ""
            duration = ""
            highlights = []
            description_parts = []

            for line in lines[1:]:
                low = line.lower()
                if low.startswith("stack:") or "stack:" in low[:10]:
                    stack = re.sub(r'(?i)stack\s*:', '', line).strip()
                elif low.startswith("duration:") or "duration:" in low[:12]:
                    duration = re.sub(r'(?i)duration\s*:', '', line).strip()
                elif line.startswith(('–', '-', '•', '▸', '*')):
                    clean = re.sub(r'^[–\-•▸\*]\s*', '', line).strip()
                    if clean:
                        highlights.append(clean)
                else:
                    description_parts.append(line)

            if not name or len(name) < 4:
                continue

            projects.append({
                "name":        name,
                "stack":       stack,
                "duration":    duration,
                "description": " ".join(description_parts)[:300] if description_parts else name,
                "highlights":  highlights[:6],
                "challenges":  "",
                "outcomes":    highlights[-1] if highlights else "",
            })

        return projects

    def save_keys(self):
        if not cfg.has_section("Groq"): cfg.add_section("Groq")
        if not cfg.has_section("Mistral"): cfg.add_section("Mistral")
        if not cfg.has_section("Gemini"): cfg.add_section("Gemini")
        if not cfg.has_section("OpenRouter"): cfg.add_section("OpenRouter")
        if not cfg.has_section("AssemblyAI"): cfg.add_section("AssemblyAI")
        if not cfg.has_section("Provider"): cfg.add_section("Provider")
        
        g = self.groq_key_input.toPlainText().strip()
        m = self.mistral_key_input.toPlainText().strip()
        ge = self.gemini_key_input.toPlainText().strip()
        o = self.openrouter_key_input.toPlainText().strip()
        a = self.assembly_key_input.toPlainText().strip()
        
        cfg.set("Groq", "api_key", g)
        cfg.set("Mistral", "api_key", m)
        cfg.set("Gemini", "api_key", ge)
        cfg.set("OpenRouter", "api_key", o)
        cfg.set("AssemblyAI", "api_key", a)
        cfg.set("Provider", "fallback_chain", self.fallback_input.toPlainText().strip())
        
        for k, (prov, mtype, inp) in self.model_inputs.items():
            if inp.text().strip():
                cfg.set(prov, mtype, inp.text().strip())
        
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            cfg.write(f)
            
        self.verify_label.setText("Settings saved! Verifying keys...")
        self._verify_worker = VerifyWorker(g, m, ge, o)
        self._verify_worker.result.connect(self._on_verify_result)
        self._verify_worker.start()

    def _on_verify_result(self, res: str):
        self.verify_label.setText(res)
        if "✗" in res:
            self.verify_label.setStyleSheet("color: red;")
        else:
            self.verify_label.setStyleSheet("color: green;")

    def _validate_json_schema(self, target: str, data: any) -> tuple[bool, str]:
        if target == "session_context.json":
            if not isinstance(data, dict): return False, "Context must be a JSON object."
            req = ["name", "resume", "jd"]
            missing = [k for k in req if k not in data]
            if missing: return False, f"Missing context keys: {','.join(missing)}"
        elif target == "projects.json":
            if not isinstance(data, list): return False, "Projects must be a JSON array."
            for idx, p in enumerate(data):
                if not isinstance(p, dict): return False, f"Item {idx} must be a dictionary."
                if "name" not in p or "description" not in p: return False, f"Project {idx} is missing 'name' or 'description'."
        elif target == "stories.json":
            if not isinstance(data, list): return False, "Stories must be a JSON array."
        return True, ""

    def import_schema(self):
        from PyQt5.QtWidgets import QFileDialog
        import json, os
        file_name, _ = QFileDialog.getOpenFileName(self, "Select JSON Schema File", "", "JSON Files (*.json)")
        if not file_name: return
        
        try:
            with open(file_name, 'r', encoding='utf-8') as infile:
                data = json.load(infile)
            
            target = self.import_combo.currentText()
            valid, err = self._validate_json_schema(target, data)
            if not valid:
                raise ValueError(err)
            
            target_path = os.path.join(DATA_DIR, target)
            with open(target_path, 'w', encoding='utf-8') as outfile:
                json.dump(data, outfile, indent=2)
                
            self.import_lbl.setText(f"✓ Valid imported to {target}. Restart to load.")
            self.import_lbl.setStyleSheet("color: green;")
        except Exception as e:
            self.import_lbl.setText(f"✗ Import failed: {str(e)}")
            self.import_lbl.setStyleSheet("color: red;")

    def run_builder(self):
        prompt = self.prompt_input.toPlainText().strip()
        if not prompt:
            self.status_lbl.setText("Please enter your details.")
            return
        
        self.status_lbl.setText("Building configs... (this takes ~15 seconds)")
        self.build_btn.setEnabled(False)
        
        provider = self.builder_provider_combo.currentText()
        self._builder_worker = ConfigBuilderWorker(prompt, provider)
        self._builder_worker.finished.connect(self.on_build_done)
        self._builder_worker.error.connect(self.on_build_error)
        self._builder_worker.start()

    def on_build_done(self, msg):
        self.status_lbl.setText(msg)
        self.build_btn.setEnabled(True)
        
    def on_build_error(self, err):
        self.status_lbl.setText(err)
        self.build_btn.setEnabled(True)


# ─────────────────────────────────────────────────────────
#  Main window
# ─────────────────────────────────────────────────────────
class GhostOverlay(QMainWindow):

    def __init__(self):
        super().__init__()
        self._worker            = None
        self._auto_worker       = None
        self._voice_worker      = None
        self._hwnd_done         = False
        self._ctrl_pressed      = False
        self._snap_hook         = None
        self._snap_hook_up      = None
        self._snap_ll_hook      = None
        self._snap_ll_hook_up   = None
        self._snap_ll_hook_cb   = None
        self._snap_ll_hook_up_cb= None
        self._snap_firing       = False
        self._snap_hotkey_name  = None
        self._dragging          = False
        self._active_provider   = cfg.get("Provider", "fallback_chain", fallback="groq, mistral, gemini").split(',')[0].strip()
        self._ocr_provider      = self._active_provider   # provider for screen snap
        self._voice_provider    = "groq"             # provider for voice (fast)
        self._chat_history      = []
        self._history_idx       = -1   # -1 = live view; 0..n-1 = browsing history
        self._chunk_buf         = ""
        self._queued_text       = ""
        self._hidden            = False
        self._last_flush_pos    = 0   # incremental render position

        # Session context + story bank (loaded once, editable via UI)
        self._ctx     = load_session_context()
        self._stories = load_stories()
        self._projects = load_projects()   # NEW: project portfolio

        # Last answer + question for follow-up chain
        self._last_screen_text = ""
        self._last_answer      = ""
        self._last_q_type      = QT_CONCEPTUAL
        self._last_source      = "manual"
        self._last_screenshot_path = ""   # path to last saved screenshot

        # Voice conversation memory — full recall across entire interview session
        # Each entry: {"role": "user"|"assistant", "content": str}
        self._voice_memory: list = []
        self._voice_memory_max  = 16   # 8 Q+A pairs — enough for follow-ups
        # Compressed summary of older turns (injected into system prompt)
        self._voice_summary: str = ""

        # Voice debounce — waits N seconds after last final before firing LLM
        # Short enough to feel instant, long enough to catch mid-sentence pauses
        self._voice_debounce_ms  = 1200   # 1.2s — fast but not jumpy
        self._voice_accum: list  = []
        self._voice_hold_active  = False
        self._voice_timer        = QTimer(self)
        self._voice_timer.setSingleShot(True)
        self._voice_timer.timeout.connect(self._voice_debounce_fire)

        # Reading lock — holds new voice questions while user is reading the current answer.
        # New questions are queued and fire automatically after _voice_read_lock_secs.
        self._voice_pending: list   = []   # queued questions received during read lock
        self._answer_done_t: float  = 0.0  # monotonic time when last answer finished
        self._voice_read_lock_secs  = 8.0  # seconds to hold before auto-firing next Q
        self._read_lock_timer       = QTimer(self)
        self._read_lock_timer.setSingleShot(True)
        self._read_lock_timer.timeout.connect(self._fire_pending_voice)

        # Trigger mode toggles
        self._mode_auto   = False
        self._mode_hotkey = True
        self._mode_edge   = False
        self._mode_voice  = True
        self._mode_ptt    = False
        self._mode_clip   = False
        
        self._ptt_active  = False
        self._ptt_worker  = None
        self._ptt_transcript = ""
        self._ptt_display_accum = []
        self._font_size      = UI_FONT_SIZE
        self._answer_length  = UI_ANSWER_LENGTH
        self._answer_max_tokens = 1024
        self._last_clip_text = ""
        self._profiles       = load_profiles()
        self._active_profile = list(self._profiles.keys())[0] if self._profiles else "default"
        self._speak_mode     = UI_SPEAK_MODE
        self._active_theme   = UI_THEME
        self._theme_idx      = 0

        self._load_ui_state()

        self._build_ui()
        # Incremental streaming render timer (120ms interval)
        self._flush_timer = QTimer(self)
        self._flush_timer.timeout.connect(self._flush)
        self._start_ctrl_monitor()
        self._register_panic_hide()
        if self._mode_auto:
            self._start_auto_detect()
        if self._mode_voice:
            QTimer.singleShot(500, self._start_voice)

    def _load_ui_state(self):
        self._mode_auto  = _b("State", "auto", False)
        self._mode_voice = _b("State", "voice", True)
        self._mode_ptt   = _b("State", "ptt", False)
        self._mode_edge  = _b("State", "edge", False)
        self._font_size  = _i("State", "font_size", UI_FONT_SIZE)
        
    def _save_ui_state(self):
        if not cfg.has_section("State"): cfg.add_section("State")
        cfg.set("State", "auto", str(self._mode_auto))
        cfg.set("State", "voice", str(self._mode_voice))
        cfg.set("State", "ptt", str(self._mode_ptt))
        cfg.set("State", "edge", str(self._mode_edge))
        cfg.set("State", "font_size", str(self._font_size))
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            cfg.write(f)

    def closeEvent(self, event):
        self._save_ui_state()
        super().closeEvent(event)

    # ═══════════════════════════════════════════════════════
    #  THEME SYSTEM — Liquid Glass / Neo-Dark / Aurora / Cyber
    # ═══════════════════════════════════════════════════════
    THEMES = {
        "Liquid Glass": {
            "bg":              "rgba(10,11,18,245)",
            "panel":           "rgba(14,18,32,238)",
            "rim":             "rgba(100,80,220,160)",
            "rim2":            "rgba(60,180,255,80)",
            "accent":          "#7C6FFF",
            "accent2":         "#00D4FF",
            "text":            "rgba(220,228,255,240)",
            "text_dim":        "rgba(130,145,180,180)",
            "toggle_on_bg":    "rgba(50,40,120,230)",
            "toggle_on_fg":    "#A89BFF",
            "toggle_on_brd":   "rgba(120,100,255,180)",
            "btn_bg":          "rgba(20,24,48,210)",
            "btn_hov":         "rgba(50,45,110,230)",
            "output_bg":       "rgba(6,8,18,220)",
            "scrollbar":       "rgba(100,80,220,150)",
            "header_grad":     "#7C6FFF",
            "code_border":     "rgba(124,111,255,0.5)",
            "code_left":       "#7C6FFF",
        },
        "Aurora": {
            "bg":              "rgba(8,12,20,248)",
            "panel":           "rgba(10,16,28,240)",
            "rim":             "rgba(0,210,180,140)",
            "rim2":            "rgba(120,240,180,60)",
            "accent":          "#00D4B8",
            "accent2":         "#40FFB0",
            "text":            "rgba(210,245,235,240)",
            "text_dim":        "rgba(100,170,150,180)",
            "toggle_on_bg":    "rgba(0,60,50,230)",
            "toggle_on_fg":    "#00E8C8",
            "toggle_on_brd":   "rgba(0,200,160,180)",
            "btn_bg":          "rgba(8,22,20,210)",
            "btn_hov":         "rgba(0,55,48,230)",
            "output_bg":       "rgba(5,10,14,220)",
            "scrollbar":       "rgba(0,200,160,150)",
            "header_grad":     "#00D4B8",
            "code_border":     "rgba(0,212,184,0.45)",
            "code_left":       "#00D4B8",
        },
        "Cyber Orange": {
            "bg":              "rgba(12,10,8,248)",
            "panel":           "rgba(18,14,10,240)",
            "rim":             "rgba(255,120,20,150)",
            "rim2":            "rgba(255,180,60,60)",
            "accent":          "#FF7814",
            "accent2":         "#FFB830",
            "text":            "rgba(255,240,215,240)",
            "text_dim":        "rgba(180,150,110,180)",
            "toggle_on_bg":    "rgba(60,28,0,230)",
            "toggle_on_fg":    "#FF9040",
            "toggle_on_brd":   "rgba(255,120,20,180)",
            "btn_bg":          "rgba(22,16,8,210)",
            "btn_hov":         "rgba(55,30,5,230)",
            "output_bg":       "rgba(8,6,4,220)",
            "scrollbar":       "rgba(255,120,20,150)",
            "header_grad":     "#FF7814",
            "code_border":     "rgba(255,120,20,0.45)",
            "code_left":       "#FF7814",
        },
        "Neo Dark": {
            "bg":              "rgba(10,10,12,250)",
            "panel":           "rgba(16,16,20,242)",
            "rim":             "rgba(60,200,255,130)",
            "rim2":            "rgba(30,160,255,55)",
            "accent":          "#00C8FF",
            "accent2":         "#40E0FF",
            "text":            "rgba(210,235,255,240)",
            "text_dim":        "rgba(110,140,170,180)",
            "toggle_on_bg":    "rgba(0,35,55,230)",
            "toggle_on_fg":    "#00C8FF",
            "toggle_on_brd":   "rgba(0,180,255,180)",
            "btn_bg":          "rgba(12,18,26,210)",
            "btn_hov":         "rgba(0,38,60,230)",
            "output_bg":       "rgba(5,8,14,220)",
            "scrollbar":       "rgba(0,180,255,150)",
            "header_grad":     "#00C8FF",
            "code_border":     "rgba(0,200,255,0.45)",
            "code_left":       "#00C8FF",
        },
        "Glassmorphism": {
            "bg":              "rgba(28,18,48,230)",
            "panel":           "rgba(255,255,255,18)",
            "rim":             "rgba(255,255,255,45)",
            "rim2":            "rgba(180,140,255,60)",
            "accent":          "#C084FC",
            "accent2":         "#67E8F9",
            "text":            "rgba(255,255,255,242)",
            "text_dim":        "rgba(200,190,230,160)",
            "toggle_on_bg":    "rgba(160,100,255,55)",
            "toggle_on_fg":    "#E9D5FF",
            "toggle_on_brd":   "rgba(200,160,255,120)",
            "btn_bg":          "rgba(255,255,255,12)",
            "btn_hov":         "rgba(255,255,255,28)",
            "output_bg":       "rgba(15,10,35,200)",
            "scrollbar":       "rgba(192,132,252,130)",
            "header_grad":     "#C084FC",
            "code_border":     "rgba(192,132,252,0.4)",
            "code_left":       "#C084FC",
        },
        "Blood Moon": {
            "bg":              "rgba(14,5,5,252)",
            "panel":           "rgba(22,8,8,245)",
            "rim":             "rgba(220,40,40,160)",
            "rim2":            "rgba(255,80,30,60)",
            "accent":          "#E03030",
            "accent2":         "#FF6040",
            "text":            "rgba(255,230,225,240)",
            "text_dim":        "rgba(180,120,110,180)",
            "toggle_on_bg":    "rgba(80,10,10,235)",
            "toggle_on_fg":    "#FF6060",
            "toggle_on_brd":   "rgba(220,40,40,180)",
            "btn_bg":          "rgba(28,8,8,215)",
            "btn_hov":         "rgba(65,15,12,235)",
            "output_bg":       "rgba(8,2,2,225)",
            "scrollbar":       "rgba(220,40,40,150)",
            "header_grad":     "#E03030",
            "code_border":     "rgba(220,40,40,0.45)",
            "code_left":       "#E03030",
        },
        "Sakura": {
            "bg":              "rgba(18,10,14,250)",
            "panel":           "rgba(25,14,20,242)",
            "rim":             "rgba(230,100,150,140)",
            "rim2":            "rgba(255,160,200,60)",
            "accent":          "#FF90C0",
            "accent2":         "#FFB0D0",
            "text":            "rgba(255,230,240,240)",
            "text_dim":        "rgba(180,130,150,180)",
            "toggle_on_bg":    "rgba(80,30,50,230)",
            "toggle_on_fg":    "#FF90C0",
            "toggle_on_brd":   "rgba(230,100,150,180)",
            "btn_bg":          "rgba(35,18,25,210)",
            "btn_hov":         "rgba(60,30,45,230)",
            "output_bg":       "rgba(10,5,8,220)",
            "scrollbar":       "rgba(230,100,150,150)",
            "header_grad":     "#FF90C0",
            "code_border":     "rgba(230,100,150,0.45)",
            "code_left":       "#FF90C0",
        },
        "Deep Space": {
            "bg":              "rgba(4,6,20,255)",
            "panel":           "rgba(8,12,32,248)",
            "rim":             "rgba(180,140,255,110)",
            "rim2":            "rgba(80,60,200,55)",
            "accent":          "#8B60FF",
            "accent2":         "#C0A0FF",
            "text":            "rgba(230,225,255,242)",
            "text_dim":        "rgba(140,130,190,180)",
            "toggle_on_bg":    "rgba(40,25,100,235)",
            "toggle_on_fg":    "#B090FF",
            "toggle_on_brd":   "rgba(160,120,255,180)",
            "btn_bg":          "rgba(12,10,35,215)",
            "btn_hov":         "rgba(38,28,90,235)",
            "output_bg":       "rgba(2,3,14,225)",
            "scrollbar":       "rgba(140,100,255,140)",
            "header_grad":     "#8B60FF",
            "code_border":     "rgba(139,96,255,0.45)",
            "code_left":       "#8B60FF",
        },
        "Acid Lime": {
            "bg":              "rgba(6,10,4,252)",
            "panel":           "rgba(10,18,6,245)",
            "rim":             "rgba(130,240,30,150)",
            "rim2":            "rgba(180,255,60,55)",
            "accent":          "#88FF20",
            "accent2":         "#C0FF60",
            "text":            "rgba(225,255,210,242)",
            "text_dim":        "rgba(120,170,90,180)",
            "toggle_on_bg":    "rgba(25,55,5,235)",
            "toggle_on_fg":    "#AAFF50",
            "toggle_on_brd":   "rgba(120,220,20,180)",
            "btn_bg":          "rgba(8,20,4,215)",
            "btn_hov":         "rgba(22,50,6,235)",
            "output_bg":       "rgba(3,6,2,225)",
            "scrollbar":       "rgba(120,220,20,140)",
            "header_grad":     "#88FF20",
            "code_border":     "rgba(136,255,32,0.45)",
            "code_left":       "#88FF20",
        },
        "Arctic Dawn": {
            "bg":              "rgba(6,12,20,250)",
            "panel":           "rgba(10,18,28,242)",
            "rim":             "rgba(80,160,220,140)",
            "rim2":            "rgba(140,200,255,60)",
            "accent":          "#70C0FF",
            "accent2":         "#90D0FF",
            "text":            "rgba(220,240,255,240)",
            "text_dim":        "rgba(140,170,190,180)",
            "toggle_on_bg":    "rgba(20,50,80,230)",
            "toggle_on_fg":    "#70C0FF",
            "toggle_on_brd":   "rgba(80,160,220,180)",
            "btn_bg":          "rgba(14,24,36,210)",
            "btn_hov":         "rgba(25,45,65,230)",
            "output_bg":       "rgba(4,8,14,220)",
            "scrollbar":       "rgba(80,160,220,150)",
            "header_grad":     "#70C0FF",
            "code_border":     "rgba(80,160,220,0.45)",
            "code_left":       "#70C0FF",
        },
    }
    THEME_NAMES = list(THEMES.keys())

    def _t(self, key: str) -> str:
        """Get a value from the active theme dict."""
        return self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"]).get(key, "")

    def _apply_theme(self):
        """Re-apply all dynamic styles when theme changes."""
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])

        # Main container — corner_radius and border_width from config
        self._container.setStyleSheet(f"""
            QWidget#c {{
                background: {t['panel']};
                border-radius: {OVERLAY_CORNER}px;
                border: {OVERLAY_BORDER}px solid {t['rim']};
                border-top: {OVERLAY_BORDER}px solid {t['rim2']};
            }}
        """)
        # Re-apply all dynamic widget styles
        self._apply_output_font()
        self._apply_drag_bar_style()
        self._apply_header_style()
        self._apply_combo_styles()
        self._apply_slider_styles()
        self._apply_all_btn_styles()
        self._apply_transcript_style()
        self._apply_status_style()

    def _apply_drag_bar_style(self):
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        self.drag_bar.setStyleSheet(
            f"QWidget{{background:rgba(0,0,0,0);border-radius:4px;}}"
            f"QLabel{{color:{t['text_dim']};font-size:9px;}}"
        )

    def _apply_header_style(self):
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        self.hdr_lbl.setStyleSheet(
            f"color:{t['accent']};font-size:13px;font-weight:bold;"
            f"letter-spacing:0.5px;"
        )
        self.gpu_lbl.setStyleSheet(
            f"color:{t['text_dim']};font-size:8px;"
        )
        self.model_label.setStyleSheet(
            f"color:{t['accent2']};font-size:8px;"
        )

    def _apply_combo_styles(self):
        css = self._combo_css()
        for w in (self.provider_combo, self.voice_provider_combo,
                  self.profile_combo, self.length_combo, self.theme_combo):
            w.setStyleSheet(css)

    def _apply_slider_styles(self):
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        sl_css = f"""
            QSlider::groove:horizontal{{background:rgba(40,45,65,140);
                height:3px;border-radius:2px;}}
            QSlider::handle:horizontal{{background:{t['accent']};
                width:12px;height:12px;margin:-5px 0;border-radius:6px;
                border:1px solid {t['rim2']};}}
            QSlider::handle:horizontal:hover{{background:{t['accent2']};}}
        """
        self.font_sl.setStyleSheet(sl_css)
        self.op_sl.setStyleSheet(sl_css)

    def _apply_all_btn_styles(self):
        """Refresh every button's style to match current theme."""
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        # Action buttons
        for btn, accent in self._action_btns:
            btn.setStyleSheet(self._btn_css_themed(accent))
        # Toggle buttons
        for btn, active_state in self._toggle_btns:
            self._apply_toggle_style(btn, active_state())
        # Follow-up buttons
        for btn in self._followup_btns:
            btn.setStyleSheet(self._followup_btn_css())
        # OCR region button
        if hasattr(self, '_ocr_btn'):
            self._ocr_btn.setStyleSheet(self._btn_css_themed(t['accent']))

    def _apply_transcript_style(self):
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        self.transcript_lbl.setStyleSheet(f"""
            QLabel {{
                background: {t['panel']};
                color: {t['accent2']};
                border: 1px solid {t['rim']};
                border-radius: 8px;
                padding: 8px 10px;
                font-family: 'Segoe UI Variable','Segoe UI',sans-serif;
                font-size: 10px;
                min-height: 38px; max-height: 78px;
            }}
        """)

    def _apply_status_style(self):
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        self.status_lbl.setStyleSheet(
            f"color:{t['accent2']};font-size:9px;font-weight:500;"
        )
        self.auto_lbl.setStyleSheet(
            f"color:{t['text_dim']};font-size:8px;"
        )

    # ── UI builder ────────────────────────────────────────
    def _build_ui(self):
        # Build window flags — always_on_top controlled by config
        flags = Qt.FramelessWindowHint | Qt.Tool
        if UI_ALWAYS_ON_TOP:
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setWindowTitle(STEALTH_TITLE)

        _apply_stealth(int(self.winId()))
        _apply_blur(int(self.winId()))

        scr = QApplication.primaryScreen().geometry()
        self.setGeometry(
            scr.width() - OVERLAY_WIDTH - OVERLAY_X_OFF,
            int(scr.height() * OVERLAY_Y_PCT),
            OVERLAY_WIDTH,
            int(scr.height() * OVERLAY_H_PCT),
        )

        # Track buttons for theme re-apply
        self._action_btns   = []   # (btn, accent_color)
        self._toggle_btns   = []   # (btn, active_getter)
        self._followup_btns = []

        t = self._t

        self._container = QWidget(); self._container.setObjectName("c")
        self._container.setStyleSheet(f"""
            QWidget#c {{
                background: {t('panel')};
                border-radius: {OVERLAY_CORNER}px;
                border: {OVERLAY_BORDER}px solid {t('rim')};
                border-top: {OVERLAY_BORDER}px solid {t('rim2')};
            }}
        """)
        self.setCentralWidget(self._container)
        lay = QVBoxLayout(self._container)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        # ── Drag bar ─────────────────────────────────────
        self.drag_bar = QWidget()
        self.drag_bar.setFixedHeight(18)
        dl = QHBoxLayout(self.drag_bar)
        dl.setContentsMargins(6, 0, 6, 0)
        drag_lbl = QLabel(f"⠿  {STEALTH_TITLE}  |  Ctrl=interact  |  {SNAP_KEY.upper()}=snap")
        drag_lbl.setStyleSheet(f"color:{t('text_dim')};font-size:9px;")
        dl.addWidget(drag_lbl)
        dl.addStretch()
        self._apply_drag_bar_style()
        lay.addWidget(self.drag_bar)

        # ── Header ───────────────────────────────────────
        hdr_layout = QHBoxLayout()
        self.kill_btn = QPushButton("⏹ KILL")
        self.kill_btn.setStyleSheet("background-color: darkred; color: white; font-weight: bold; font-size: 8px; padding: 2px 5px; border-radius: 3px;")
        self.kill_btn.setFixedSize(40, 18)
        self.kill_btn.clicked.connect(lambda: os._exit(0))
        
        self.hdr_lbl = QLabel("👻  GhostOverlay  ·  AI Interview Co-Pilot")
        self.hdr_lbl.setAlignment(Qt.AlignCenter)
        self.hdr_lbl.setStyleSheet(
            f"color:{t('accent')};font-size:13px;font-weight:bold;"
            f"letter-spacing:0.5px;"
        )
        
        hdr_layout.addWidget(self.kill_btn)
        hdr_layout.addWidget(self.hdr_lbl, stretch=1)
        lay.addLayout(hdr_layout)

        # ── GPU / OCR badge ───────────────────────────────
        _ocr_on_gpu = EASYOCR_AVAILABLE and GPU_AVAILABLE
        if EASYOCR_AVAILABLE:
            gpu_text = "⚡ EasyOCR GPU" if _ocr_on_gpu else "🖥 EasyOCR CPU"
        else:
            gpu_text = "🖥 Tesseract OCR"
        if GPU_AVAILABLE:
            gpu_text += "  ·  🎙 Whisper GPU"
        self.gpu_lbl = QLabel(gpu_text)
        self.gpu_lbl.setAlignment(Qt.AlignCenter)
        self.gpu_lbl.setStyleSheet(f"color:{t('text_dim')};font-size:8px;")
        lay.addWidget(self.gpu_lbl)

        # ── Provider rows — OCR and Voice separately ─────
        _provider_items = [
            "Groq  (fast)", "Gemini", "Mistral", "Ollama  (local)", "LM Studio",
        ]
        _provider_keys = ["groq", "gemini", "mistral", "ollama", "lmstudio"]

        pr = QHBoxLayout(); pr.setSpacing(5)
        pr.addWidget(self._lbl("📸", "10px"))
        self.provider_combo = QComboBox()
        self.provider_combo.addItems(_provider_items)
        self.provider_combo.setCurrentIndex(
            _provider_keys.index(self._ocr_provider)
            if self._ocr_provider in _provider_keys else 0
        )
        self.provider_combo.setStyleSheet(self._combo_css())
        self.provider_combo.currentIndexChanged.connect(self._on_ocr_provider)
        pr.addWidget(self.provider_combo, stretch=1)

        pr.addWidget(self._lbl("�", "10px"))
        self.voice_provider_combo = QComboBox()
        self.voice_provider_combo.addItems(_provider_items)
        self.voice_provider_combo.setCurrentIndex(
            _provider_keys.index(self._voice_provider)
            if self._voice_provider in _provider_keys else 0
        )
        self.voice_provider_combo.setStyleSheet(self._combo_css())
        self.voice_provider_combo.currentIndexChanged.connect(self._on_voice_provider)
        pr.addWidget(self.voice_provider_combo, stretch=1)

        pr.addWidget(self._lbl("🎨", "10px"))
        self.theme_combo = QComboBox()
        self.theme_combo.addItems(self.THEME_NAMES)
        self.theme_combo.setCurrentText(self._active_theme)
        self.theme_combo.setFixedWidth(100)
        self.theme_combo.setStyleSheet(self._combo_css())
        self.theme_combo.currentTextChanged.connect(self._on_theme_change)
        pr.addWidget(self.theme_combo)
        lay.addLayout(pr)

        self.model_label = QLabel(f"◈  {GROQ_MODELS[0]}")
        self.model_label.setAlignment(Qt.AlignCenter)
        self.model_label.setStyleSheet(f"color:{t('accent2')};font-size:8px;")
        lay.addWidget(self.model_label)

        # ── Profile + OCR Region ──────────────────────────
        prow = QHBoxLayout(); prow.setSpacing(5)
        prow.addWidget(self._lbl("👤", "11px"))
        self.profile_combo = QComboBox()
        self.profile_combo.addItems(list(self._profiles.keys()))
        self.profile_combo.setCurrentText(self._active_profile)
        self.profile_combo.setStyleSheet(self._combo_css())
        self.profile_combo.currentTextChanged.connect(self._on_profile)
        prow.addWidget(self.profile_combo, stretch=1)
        self._ocr_btn = QPushButton("🎯  OCR")
        self._ocr_btn.setFixedHeight(24)
        self._ocr_btn.setStyleSheet(self._btn_css_themed(t("accent")))
        self._ocr_btn.clicked.connect(self._pick_ocr_region)
        prow.addWidget(self._ocr_btn)

        self._settings_btn = QPushButton("⚙ Set")
        self._settings_btn.setFixedHeight(24)
        self._settings_btn.setStyleSheet(self._btn_css_themed(t("accent2")))
        self._settings_btn.clicked.connect(self._open_settings)
        prow.addWidget(self._settings_btn)

        lay.addLayout(prow)

        # ── Trigger toggles (pill row) ────────────────────
        trow = QHBoxLayout(); trow.setSpacing(3)
        self.btn_auto   = self._make_toggle("👁 Auto",   self._mode_auto,   self._toggle_auto)
        self.btn_hotkey = self._make_toggle(f"⌨ {SNAP_KEY.upper()}", self._mode_hotkey, self._toggle_hotkey)
        self.btn_edge   = self._make_toggle("🖱 Click",  self._mode_edge,   self._toggle_edge)
        self.btn_voice  = self._make_toggle("🎙 Voice",  self._mode_voice,  self._toggle_voice)
        self.btn_ptt    = self._make_toggle(f"🔴 {PTT_KEY.upper()}", self._mode_ptt, self._toggle_ptt)
        self.btn_clip   = self._make_toggle("📋 Clip",   self._mode_clip,   self._toggle_clip)
        for b, getter in [
            (self.btn_auto,   lambda: self._mode_auto),
            (self.btn_hotkey, lambda: self._mode_hotkey),
            (self.btn_edge,   lambda: self._mode_edge),
            (self.btn_voice,  lambda: self._mode_voice),
            (self.btn_ptt,    lambda: self._mode_ptt),
            (self.btn_clip,   lambda: self._mode_clip),
        ]:
            trow.addWidget(b)
            self._toggle_btns.append((b, getter))
        trow.addStretch()
        lay.addLayout(trow)

        # Active triggers status
        self.auto_lbl = QLabel("")
        self.auto_lbl.setAlignment(Qt.AlignCenter)
        self.auto_lbl.setStyleSheet(f"color:{t('text_dim')};font-size:8px;")
        lay.addWidget(self.auto_lbl)
        self._refresh_mode_status()

        # ── Live transcript box (voice / PTT) ─────────────
        self.transcript_lbl = QLabel()
        self.transcript_lbl.setWordWrap(True)
        self.transcript_lbl.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self._apply_transcript_style()
        self.transcript_lbl.setVisible(False)
        lay.addWidget(self.transcript_lbl)

        # ── Answer output ─────────────────────────────────
        self.output = QTextEdit()
        self.output.setReadOnly(True)
        self.output.setLineWrapMode(QTextEdit.WidgetWidth)
        self.output.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self._font_size = 13
        self._apply_output_font()
        self.output.viewport().installEventFilter(self)
        self.output.insertHtml(
            f'<div style="text-align:center;color:{t("accent")};'
            f'margin:22px;font-size:14px;letter-spacing:0.3px;">'
            f'✦ Watching screen — ready</div>'
        )
        lay.addWidget(self.output, stretch=1)

        # ── Action buttons row ────────────────────────────
        ar = QHBoxLayout(); ar.setSpacing(4)
        for label, slot in [
            ("📸  Snap",     self._manual_snap),
            ("🗑  Clear",    self._clear),
            ("📜  History",  self._show_history),
            ("🪪  Context",  self._show_context_editor),
            ("📁  Projects", self._show_project_editor),
        ]:
            b = QPushButton(label)
            b.setStyleSheet(self._btn_css_themed(t("accent")))
            b.clicked.connect(slot)
            ar.addWidget(b)
            self._action_btns.append((b, t("accent")))

        close_btn = QPushButton("✕")
        close_btn.setFixedWidth(30)
        close_btn.setFixedHeight(28)
        close_btn.setStyleSheet(
            "QPushButton{background:rgba(120,20,20,180);color:rgba(255,160,160,230);"
            "border:1px solid rgba(200,50,50,120);border-radius:8px;"
            "font-size:11px;font-weight:bold;}"
            "QPushButton:hover{background:rgba(180,30,30,220);}"
        )
        close_btn.clicked.connect(self.close)
        ar.addWidget(close_btn)
        lay.addLayout(ar)

        # ── Follow-up + Speak row ─────────────────────────
        fr = QHBoxLayout(); fr.setSpacing(3)
        fr.addWidget(self._lbl("↩ Follow", "8px", t("text_dim")))
        for label, slot in [
            ("Simpler", self._followup_simpler),
            ("Detail",  self._followup_detail),
            ("Rephrase",self._followup_angle),
            ("Hint",    self._followup_hint),
            ("🔁 Fresh", self._followup_fresh),
        ]:
            b = QPushButton(label)
            b.setStyleSheet(self._followup_btn_css())
            b.clicked.connect(slot)
            fr.addWidget(b)
            self._followup_btns.append(b)

        fr.addSpacing(4)
        self.btn_speak = self._make_toggle("🎤 Speak", self._speak_mode, self._toggle_speak)
        self._toggle_btns.append((self.btn_speak, lambda: self._speak_mode))
        fr.addWidget(self.btn_speak)
        fr.addStretch()
        lay.addLayout(fr)

        # ── Status bar row ────────────────────────────────
        br = QHBoxLayout(); br.setSpacing(5)
        self.status_lbl = QLabel("Initialising…")
        self.status_lbl.setStyleSheet(f"color:{t('accent2')};font-size:9px;font-weight:500;")
        br.addWidget(self.status_lbl, stretch=1)

        br.addWidget(self._lbl("A", "8px", t("text_dim")))
        self.font_sl = QSlider(Qt.Horizontal)
        self.font_sl.setMinimum(10); self.font_sl.setMaximum(22)
        self.font_sl.setValue(self._font_size)
        self.font_sl.setFixedWidth(50)
        self.font_sl.valueChanged.connect(self._on_font_size)
        br.addWidget(self.font_sl)

        self.length_combo = QComboBox()
        _length_labels = ["Auto","Concise","Standard","Detailed","Exhaustive"]
        self.length_combo.addItems(_length_labels)
        # Set initial index from config
        _length_idx = _length_labels.index(UI_ANSWER_LENGTH) if UI_ANSWER_LENGTH in _length_labels else 3
        self.length_combo.setCurrentIndex(_length_idx)
        self.length_combo.setFixedWidth(88)
        self.length_combo.setStyleSheet(self._combo_css())
        self.length_combo.currentIndexChanged.connect(self._on_answer_length)
        br.addWidget(self.length_combo)

        br.addWidget(self._lbl("👁", "9px", t("text_dim")))
        self.op_sl = QSlider(Qt.Horizontal)
        self.op_sl.setMinimum(OVERLAY_MIN_OP)
        self.op_sl.setMaximum(OVERLAY_MAX_OP)
        self.op_sl.setValue(DEFAULT_OPACITY)
        self.op_sl.setFixedWidth(50)
        self.op_sl.valueChanged.connect(self._on_opacity_change)
        br.addWidget(self.op_sl)

        # ── Voice debounce input ──────────────────────────
        from PyQt5.QtWidgets import QLineEdit
        br.addWidget(self._lbl("🎙⏱", "9px", t("text_dim")))
        self.debounce_input = QLineEdit("1.2")
        self.debounce_input.setFixedWidth(36)
        self.debounce_input.setFixedHeight(20)
        self.debounce_input.setToolTip("Voice debounce seconds (e.g. 1.5)\nWaits this long after last speech before firing AI")
        self.debounce_input.setStyleSheet(f"""
            QLineEdit {{
                background: {t('btn_bg')};
                color: {t('text')};
                border: 1px solid {t('rim')};
                border-radius: 4px;
                padding: 1px 4px;
                font-size: 9px;
            }}
        """)
        self.debounce_input.editingFinished.connect(self._on_debounce_changed)
        br.addWidget(self.debounce_input)

        lay.addLayout(br)

        self._apply_slider_styles()
        self.setWindowOpacity(1.0)
        self._on_opacity_change(self.op_sl.value())

    def _on_opacity_change(self, val):
        self._set_status(f"👁 Opacity: {val}%")
        self.setWindowOpacity(val / 100.0)
        self._apply_theme()

    # ── Theme change handler ──────────────────────────────
    def _on_theme_change(self, name: str):
        self._active_theme = name
        self._apply_theme()
        self._set_status(f"🎨 Theme: {name}")

    # ── Widget factory helpers ────────────────────────────
    def _make_toggle(self, label: str, active: bool, slot) -> QPushButton:
        """Pill-shaped two-state toggle."""
        b = QPushButton(label)
        b.setCheckable(True)
        b.setChecked(active)
        b.setFixedHeight(24)
        b.clicked.connect(slot)
        self._apply_toggle_style(b, active)
        return b

    def _apply_output_font(self):
        fs = self._font_size
        t  = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        self.output.setStyleSheet(f"""
            QTextEdit {{
                background: {t['output_bg']};
                color: {t['text']};
                border: none;
                border-radius: 10px;
                font-family: 'Cascadia Code','Consolas','Segoe UI Variable','Segoe UI',monospace;
                font-size: {fs}px;
                padding: 13px;
                line-height: 1.75;
            }}
            QScrollBar:vertical {{
                background: rgba(0,0,0,0);
                width: 6px;
                border-radius: 3px;
                margin: 3px 0;
            }}
            QScrollBar::handle:vertical {{
                background: {t['scrollbar']};
                border-radius: 3px;
                min-height: 20px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {t['accent']};
            }}
            QScrollBar::add-line:vertical,
            QScrollBar::sub-line:vertical {{ height: 0; }}
        """)
        self.output.setFont(QFont("Segoe UI Variable", fs))

    def _on_font_size(self, v: int):
        self._font_size = v
        self._apply_output_font()

    def _lbl(self, text, size="10px", color=None, bold=False):
        l = QLabel(text)
        c = color or self._t("text_dim")
        fw = "600" if bold else "normal"
        l.setStyleSheet(f"color:{c};font-size:{size};font-weight:{fw};background:transparent;")
        return l

    def _combo_css(self) -> str:
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        return f"""
            QComboBox {{
                background: {t['btn_bg']};
                color: {t['text']};
                border: 1px solid {t['rim']};
                border-radius: 8px;
                padding: 3px 9px;
                font-size: 9px;
                font-family: 'Segoe UI Variable','Segoe UI',sans-serif;
            }}
            QComboBox::drop-down {{ border: none; width: 16px; }}
            QComboBox::down-arrow {{
                image: none;
                border-left: 4px solid transparent;
                border-right: 4px solid transparent;
                border-top: 5px solid {t['accent']};
                margin-right: 5px;
            }}
            QComboBox:hover {{ border-color: {t['accent']}; }}
            QComboBox QAbstractItemView {{
                background: {t['panel']};
                color: {t['text']};
                border: 1px solid {t['rim']};
                border-radius: 6px;
                selection-background-color: {t['btn_hov']};
                padding: 2px;
            }}
        """

    def _btn_css_themed(self, accent: str = None) -> str:
        t  = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        ac = accent or t['accent']
        return f"""
            QPushButton {{
                background: {t['btn_bg']};
                color: {t['text']};
                border: 1px solid rgba(255,255,255,18);
                border-top: 1px solid rgba(255,255,255,35);
                border-radius: 9px;
                padding: 5px 12px;
                font-size: 11px;
                font-weight: 600;
                font-family: 'Segoe UI Variable','Segoe UI',sans-serif;
                letter-spacing: 0.2px;
            }}
            QPushButton:hover {{
                background: {t['btn_hov']};
                border: 1px solid {ac};
                color: {ac};
            }}
            QPushButton:pressed {{
                background: rgba(0,0,0,60);
                border-top: 1px solid rgba(0,0,0,80);
                border-bottom: 1px solid rgba(255,255,255,20);
                padding-top: 6px;
                padding-bottom: 4px;
            }}
        """

    # Legacy alias used by project editor and other dialogs
    def _btn_css(self, bg, hov):
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        return f"""
            QPushButton {{
                background: {t['btn_bg']};
                color: {t['text']};
                border: 1px solid rgba(255,255,255,18);
                border-top: 1px solid rgba(255,255,255,30);
                border-radius: 9px;
                padding: 5px 12px;
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background: {t['btn_hov']};
                border-color: {t['accent']};
                color: {t['accent']};
            }}
            QPushButton:pressed {{
                padding-top: 6px; padding-bottom: 4px;
            }}
        """

    def _followup_btn_css(self) -> str:
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        return f"""
            QPushButton {{
                background: rgba(0,0,0,0);
                color: {t['text_dim']};
                border: 1px solid rgba(255,255,255,12);
                border-radius: 7px;
                padding: 3px 9px;
                font-size: 10px;
                font-weight: 500;
            }}
            QPushButton:hover {{
                background: {t['btn_hov']};
                color: {t['accent']};
                border-color: {t['accent']};
            }}
        """

    def _apply_toggle_style(self, btn: QPushButton, active: bool):
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        if active:
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: {t['toggle_on_bg']};
                    color: {t['toggle_on_fg']};
                    border: 1px solid {t['toggle_on_brd']};
                    border-top: 1px solid {t['rim2']};
                    border-radius: 10px;
                    padding: 3px 10px;
                    font-size: 11px;
                    font-weight: 700;
                    letter-spacing: 0.1px;
                }}
                QPushButton:hover {{
                    background: {t['btn_hov']};
                    border-color: {t['accent']};
                }}
            """)
        else:
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(255,255,255,4);
                    color: {t['text_dim']};
                    border: 1px solid rgba(255,255,255,10);
                    border-radius: 10px;
                    padding: 3px 10px;
                    font-size: 11px;
                    font-weight: 400;
                }}
                QPushButton:hover {{
                    background: {t['btn_bg']};
                    color: {t['text']};
                    border-color: rgba(255,255,255,25);
                }}
            """)

    # Keep old name as alias so other code that calls it still works
    def _toggle_btn(self, label: str, active: bool, slot) -> QPushButton:
        return self._make_toggle(label, active, slot)

    def _add_btn(self, layout, label, bg, hov, slot):
        b = QPushButton(label)
        b.setStyleSheet(self._btn_css_themed())
        b.clicked.connect(slot)
        layout.addWidget(b)
        self._action_btns.append((b, self._t("accent")))

    def _add_followup_btn(self, layout, label: str, slot) -> QPushButton:
        b = QPushButton(label)
        b.setStyleSheet(self._followup_btn_css())
        b.clicked.connect(slot)
        layout.addWidget(b)
        self._followup_btns.append(b)
        return b

    # ── Profile ───────────────────────────────────────────
    def _on_profile(self, name: str):
        self._active_profile = name
        p = self._profiles.get(name, {})
        self._set_status(f"Profile: {name}")
        print(f"[PROFILE] Switched to: {name} — {p.get('focus','')[:50]}")

    # ── OCR Region picker ─────────────────────────────────
    def _pick_ocr_region(self):
        """Show a full-screen transparent overlay for the user to drag a region."""
        self.hide()
        QTimer.singleShot(200, self._show_region_picker)

    def _show_region_picker(self):
        self._region_picker = _OCRRegionPicker()
        self._region_picker.region_selected.connect(self._on_region_selected)
        self._region_picker.cancelled.connect(self._on_region_cancelled)
        self._region_picker.show()
        self._region_picker.raise_()
        self._region_picker.activateWindow()

    def _on_region_selected(self, region: dict):
        save_ocr_region(region)
        self.show()
        self._set_status(
            f"🎯 OCR region: {region['width']}×{region['height']} "
            f"@ ({region['left']},{region['top']})"
        )

    def _on_region_cancelled(self):
        self.show()
        self._set_status("🎯 OCR region: full screen")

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
            self._snap_cleanup()
        self._refresh_mode_status()

    def _toggle_edge(self):
        self._mode_edge = not self._mode_edge
        self._apply_toggle_style(self.btn_edge, self._mode_edge)
        # _setup_mouse_hook handles both install and uninstall based on _mode_edge
        self._setup_mouse_hook()
        self._refresh_mode_status()

    def _toggle_voice(self):
        self._mode_voice = not self._mode_voice
        self._apply_toggle_style(self.btn_voice, self._mode_voice)
        if self._mode_voice:
            self._start_voice()
        else:
            self._unregister_voice_hold_key()
            if self._voice_worker:
                self._voice_worker.stop()
                self._voice_worker = None
            self.transcript_lbl.setVisible(False)
            self.transcript_lbl.setText("")
            self._voice_timer.stop()
            self._voice_accum.clear()
            self._voice_hold_active = False
            self._read_lock_timer.stop()
            self._voice_pending.clear()
            self._answer_done_t = 0.0
            self._voice_memory.clear()
            self._voice_summary = ""
            print("[VOICE] Stopped and memory cleared")
        self._refresh_mode_status()

    def _refresh_mode_status(self):
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        parts = []
        if self._mode_auto:   parts.append("👁 Auto")
        if self._mode_hotkey: parts.append(f"⌨ {SNAP_KEY.upper()}")
        if self._mode_edge:   parts.append("🖱 Click")
        if self._mode_voice:  parts.append("🎙 Voice")
        if self._mode_ptt:    parts.append(f"🔴 PTT {PTT_KEY.upper()}")
        if self._mode_clip:   parts.append("📋 Clip")
        if parts:
            self.auto_lbl.setText("● " + "  ·  ".join(parts))
            self.auto_lbl.setStyleSheet(f"color:{t['accent2']};font-size:8px;font-weight:500;")
        else:
            self.auto_lbl.setText("⚠ All triggers OFF")
            self.auto_lbl.setStyleSheet("color:#F87171;font-size:8px;font-weight:600;")

    # ── Follow-up chain ───────────────────────────────────
    def _followup(self, modifier: str):
        if not self._last_screen_text:
            self._set_status("No previous question"); return
        profile = self._profiles.get(self._active_profile, DEFAULT_PROFILES["General AI"])
        system  = get_system_prompt(self._last_q_type, profile, speak_mode=self._speak_mode)
        prompt = (f"Original question:\n{self._last_screen_text[:2000]}\n\n"
                  f"Previous answer:\n{self._last_answer[:1200]}\n\n"
                  f"{modifier}")
        max_tok = QT_AUTO_TOKENS.get(self._last_q_type, 600)
        self.output.clear(); self._chunk_buf = ""
        self.output.insertHtml('<div style="color:#60A5FA;font-weight:bold;font-size:12px;margin:4px 0;">🤖 Follow-up</div>')
        self._run_ai_query(prompt, system, "follow-up",
                           q_type=self._last_q_type, max_tokens=max_tok)

    def _followup_simpler(self):
        self._followup("Now give a simpler version of the answer. Use plain language, no jargon.")

    def _followup_detail(self):
        self._followup("Now give a more detailed, in-depth version of the answer with examples.")

    def _followup_angle(self):
        self._followup("Rephrase the answer from a completely different angle or perspective.")

    def _followup_hint(self):
        self._followup("Give just ONE key hint or insight that would help someone think through this themselves.")

    def _followup_fresh(self):
        """Bypass cache and get a completely new response for the same question."""
        if not self._last_screen_text:
            self._set_status("No previous question"); return
        ANSWER_CACHE.invalidate(self._last_q_type, self._last_screen_text)
        self._start_query(self._last_screen_text, self._last_source)

    # ── Context editor ────────────────────────────────────
    def _show_context_editor(self):
        from PyQt5.QtWidgets import QDialog, QFormLayout, QLineEdit, QTextEdit as QTE, QDialogButtonBox
        dlg = QDialog(self)
        dlg.setWindowTitle("Session Context")
        dlg.setMinimumWidth(420)
        dlg.setAttribute(Qt.WA_QuitOnClose, False)
        _apply_stealth(int(dlg.winId()))
        dlg.setStyleSheet("background:#0d1117;color:#c9d1d9;")
        form = QFormLayout(dlg)

        fields = {}
        for key, label, multi in [
            ("name",    "Your name",     False),
            ("company", "Company",       False),
            ("role",    "Role / Level",  False),
            ("resume",  "Resume (paste key points)", True),
            ("jd",      "Job Description (paste)", True),
            ("notes",   "Custom notes",  True),
        ]:
            if multi:
                w = QTE(); w.setFixedHeight(60)
                w.setPlainText(self._ctx.get(key, ""))
                w.setStyleSheet("background:#161b22;color:#c9d1d9;border:1px solid #30363d;")
            else:
                w = QLineEdit(self._ctx.get(key, ""))
                w.setStyleSheet("background:#161b22;color:#c9d1d9;border:1px solid #30363d;padding:3px;")
            lbl = QLabel(label); lbl.setStyleSheet("color:#8b949e;font-size:9px;")
            form.addRow(lbl, w)
            fields[key] = w

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.setStyleSheet("color:#c9d1d9;")
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)

        if dlg.exec_() == QDialog.Accepted:
            for key, w in fields.items():
                val = w.toPlainText() if hasattr(w, "toPlainText") else w.text()
                self._ctx[key] = val.strip()
            save_session_context(self._ctx)
            self._set_status("✓ Context saved")

    # ── Speak Mode ────────────────────────────────────────
    def _toggle_speak(self):
        self._speak_mode = not self._speak_mode
        self._apply_toggle_style(self.btn_speak, self._speak_mode)
        self._set_status("🎤 Speak mode ON — answers formatted for speaking" if self._speak_mode
                         else "🎤 Speak mode OFF")

    # ── Project Portfolio Editor ──────────────────────────
    def _show_project_editor(self):
        from PyQt5.QtWidgets import (
            QDialog, QVBoxLayout, QHBoxLayout as QHL, QListWidget,
            QListWidgetItem, QFormLayout, QLineEdit, QTextEdit as QTE,
            QDialogButtonBox, QSplitter, QPushButton as QPB
        )
        dlg = QDialog(self)
        dlg.setWindowTitle("📁 Project Portfolio")
        dlg.setMinimumSize(700, 520)
        dlg.setAttribute(Qt.WA_QuitOnClose, False)
        _apply_stealth(int(dlg.winId()))
        dlg.setStyleSheet("background:#0d1117;color:#c9d1d9;")
        outer = QVBoxLayout(dlg)

        splitter = QSplitter(Qt.Horizontal)

        # ── Left panel: project list ──────────────────────
        left = QWidget(); left.setMaximumWidth(200)
        left.setStyleSheet("background:#0d1117;")
        ll = QVBoxLayout(left); ll.setContentsMargins(0,0,4,0)
        self._proj_list = QListWidget()
        self._proj_list.setStyleSheet(
            "QListWidget{background:#161b22;color:#c9d1d9;border:1px solid #30363d;}"
            "QListWidget::item:selected{background:#1f6feb;}"
        )
        for p in self._projects:
            self._proj_list.addItem(QListWidgetItem(p.get("name", "Unnamed")))
        ll.addWidget(self._proj_list)
        btn_row = QHL()
        add_btn = QPB("+ Add"); del_btn = QPB("− Del")
        for b in (add_btn, del_btn):
            b.setStyleSheet("QPushButton{background:#21262d;color:#c9d1d9;border:1px solid #30363d;"
                            "padding:3px 8px;border-radius:3px;font-size:9px;}"
                            "QPushButton:hover{background:#30363d;}")
        btn_row.addWidget(add_btn); btn_row.addWidget(del_btn)
        ll.addLayout(btn_row)
        splitter.addWidget(left)

        # ── Right panel: project fields ───────────────────
        right = QWidget()
        right.setStyleSheet("background:#0d1117;")
        rl = QVBoxLayout(right)
        form = QFormLayout()
        _css_line = "background:#161b22;color:#c9d1d9;border:1px solid #30363d;padding:3px;"
        _css_area = "background:#161b22;color:#c9d1d9;border:1px solid #30363d;"

        self._pf = {}   # field widgets
        for key, label, multi, height in [
            ("name",             "Name",             False, 0),
            ("tagline",          "Tagline",           False, 0),
            ("tech_stack_str",   "Tech Stack (CSV)",  False, 0),
            ("description",      "Description",       True,  70),
            ("architecture",     "Architecture",      True,  70),
            ("design_decisions", "Design Decisions",  True,  60),
            ("challenges",       "Challenges",        True,  60),
            ("outcomes",         "Outcomes",          False, 0),
            ("tags_str",         "Tags (CSV)",        False, 0),
        ]:
            if multi:
                w = QTE(); w.setFixedHeight(height)
                w.setStyleSheet(_css_area)
            else:
                w = QLineEdit(); w.setStyleSheet(_css_line)
            lbl = QLabel(label); lbl.setStyleSheet("color:#8b949e;font-size:9px;")
            form.addRow(lbl, w)
            self._pf[key] = w
        rl.addLayout(form)

        # ── Load project into form ────────────────────────
        def _load_proj(idx: int):
            if idx < 0 or idx >= len(self._projects):
                return
            p = self._projects[idx]
            self._pf["name"].setText(p.get("name", ""))
            self._pf["tagline"].setText(p.get("tagline", ""))
            self._pf["tech_stack_str"].setText(", ".join(p.get("tech_stack", [])))
            self._pf["description"].setPlainText(p.get("description", ""))
            self._pf["architecture"].setPlainText(p.get("architecture", ""))
            self._pf["design_decisions"].setPlainText(p.get("design_decisions", ""))
            self._pf["challenges"].setPlainText(p.get("challenges", ""))
            self._pf["outcomes"].setText(p.get("outcomes", ""))
            self._pf["tags_str"].setText(", ".join(p.get("tags", [])))

        def _save_current():
            idx = self._proj_list.currentRow()
            if idx < 0 or idx >= len(self._projects):
                return
            p = self._projects[idx]
            p["name"]             = self._pf["name"].text().strip()
            p["tagline"]          = self._pf["tagline"].text().strip()
            p["tech_stack"]       = [x.strip() for x in self._pf["tech_stack_str"].text().split(",") if x.strip()]
            p["description"]      = self._pf["description"].toPlainText().strip()
            p["architecture"]     = self._pf["architecture"].toPlainText().strip()
            p["design_decisions"] = self._pf["design_decisions"].toPlainText().strip()
            p["challenges"]       = self._pf["challenges"].toPlainText().strip()
            p["outcomes"]         = self._pf["outcomes"].text().strip()
            p["tags"]             = [x.strip() for x in self._pf["tags_str"].text().split(",") if x.strip()]
            self._proj_list.item(idx).setText(p["name"] or "Unnamed")

        def _on_select():
            _load_proj(self._proj_list.currentRow())

        def _add_proj():
            new_p = {"name": "New Project", "tagline": "", "tech_stack": [],
                     "description": "", "architecture": "", "design_decisions": "",
                     "challenges": "", "outcomes": "", "tags": []}
            self._projects.append(new_p)
            self._proj_list.addItem(QListWidgetItem("New Project"))
            self._proj_list.setCurrentRow(len(self._projects) - 1)
            _load_proj(len(self._projects) - 1)

        def _del_proj():
            idx = self._proj_list.currentRow()
            if idx < 0 or len(self._projects) <= 1:
                return
            self._projects.pop(idx)
            self._proj_list.takeItem(idx)
            new_idx = max(0, idx - 1)
            self._proj_list.setCurrentRow(new_idx)
            _load_proj(new_idx)

        self._proj_list.currentRowChanged.connect(lambda: _on_select())
        add_btn.clicked.connect(_add_proj)
        del_btn.clicked.connect(_del_proj)

        if self._projects:
            self._proj_list.setCurrentRow(0)
            _load_proj(0)

        splitter.addWidget(right)
        outer.addWidget(splitter)

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.setStyleSheet("color:#c9d1d9;")
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        outer.addWidget(bb)

        if dlg.exec_() == QDialog.Accepted:
            _save_current()
            save_projects(self._projects)
            self._set_status(f"✓ {len(self._projects)} projects saved")

    def _open_settings(self):
        if not hasattr(self, '_settings_win') or self._settings_win is None:
            self._settings_win = SettingsWindow()
        self._settings_win.show()
        self._settings_win.raise_()
        self._settings_win.activateWindow()
        
        # Enforce stealth immediately, and again after a defer loop to guarantee OS HWND attachment.
        _apply_stealth(int(self._settings_win.winId()))
        QTimer.singleShot(100, lambda: _apply_stealth(int(self._settings_win.winId())))

    # ── Voice ─────────────────────────────────────────────
    def _start_voice(self):
        """Start unified voice worker — continuous listening + hold-key accumulation."""
        device_idx = VOICE_DEVICE_INDEX if VOICE_DEVICE_INDEX >= 0 else None
        self._voice_worker = VoiceWorker(
            api_key=ASSEMBLYAI_API_KEY,
            device_index=device_idx,
            language=VOICE_LANGUAGE,
            ptt_mode=False,   # continuous mode — PTT hold handled in UI layer
        )
        self._voice_worker.transcript_ready.connect(self._on_voice_transcript)
        self._voice_worker.status_update.connect(self.auto_lbl.setText)
        self._voice_worker.partial_transcript.connect(self._on_partial_transcript)
        self._voice_worker.ws_connected.connect(self._on_voice_ws_ready)
        self._voice_worker.start()
        self.transcript_lbl.setVisible(True)
        self.transcript_lbl.setText("⏳ Connecting to AssemblyAI…")
        # Register hold-key for accumulation mode
        self._register_voice_hold_key()
        print("[UI] Unified voice worker started")

    def _on_voice_ws_ready(self):
        self.transcript_lbl.setText(f"🎙 Listening… (hold {PTT_KEY.upper()} to accumulate)")
        self._set_status("🎙 Voice connected")

    def _register_voice_hold_key(self):
        """Register PTT_KEY as hold-to-accumulate within continuous voice mode.
        Only registers if PTT mode is NOT active (PTT mode owns the key exclusively)."""
        if self._mode_ptt:
            return   # PTT mode owns this key — don't double-hook
        self._unregister_voice_hold_key()
        try:
            keyboard.on_press_key(PTT_KEY,
                lambda _: QTimer.singleShot(0, self._voice_hold_start),
                suppress=False)
            keyboard.on_release_key(PTT_KEY,
                lambda _: QTimer.singleShot(0, self._voice_hold_stop),
                suppress=False)
            print(f"[VOICE] Hold key registered: {PTT_KEY.upper()}")
        except Exception as exc:
            print(f"[VOICE] Hold key failed: {exc}")

    def _unregister_voice_hold_key(self):
        try:
            keyboard.unhook_key(PTT_KEY)
        except Exception:
            pass

    def _voice_hold_start(self):
        """PTT_KEY held in continuous voice mode — pause debounce, accumulate until release."""
        if not self._mode_voice or self._mode_ptt:
            return   # PTT mode owns this key — don't interfere
        self._voice_hold_active = True
        self._voice_timer.stop()   # pause auto-fire
        # Show hold indicator
        self.transcript_lbl.setStyleSheet("""
            QLabel {
                background: rgba(40,8,8,220); color: #FF8080;
                border: 1px solid rgba(220,50,50,200);
                border-radius: 8px; padding: 8px 10px;
                font-family: 'Segoe UI Variable','Segoe UI',sans-serif; font-size: 10px;
                min-height: 38px; max-height: 78px;
            }
        """)
        accumulated = " ".join(self._voice_accum)
        self.transcript_lbl.setText(
            f"🔴 Holding… {accumulated[:80]}{'…' if len(accumulated) > 80 else ''}"
        )
        print("[VOICE] Hold started — debounce paused")

    def _voice_hold_stop(self):
        """F9 released — fire LLM immediately with everything accumulated."""
        if not self._mode_voice or not self._voice_hold_active:
            return
        self._voice_hold_active = False
        self._apply_transcript_style()
        # Fire immediately — don't wait for debounce
        self._voice_debounce_fire()
        print("[VOICE] Hold released — firing LLM immediately")

    def _on_partial_transcript(self, text: str):
        """Display live transcription as interviewer speaks"""
        print(f"[UI] Partial transcript received: {text[:50]}...")
        self.transcript_lbl.setText(f"🎙 {text}")
        self.transcript_lbl.setVisible(True)

    def _on_voice_transcript(self, text: str):
        if not self._mode_voice:
            return
        self._voice_accum.append(text)
        accumulated = " ".join(self._voice_accum)
        if self._voice_hold_active:
            self.transcript_lbl.setText(
                f"🔴 {accumulated[:110]}{'…' if len(accumulated) > 110 else ''}"
            )
        else:
            # Every new final resets the timer — mid-sentence pauses extend the window
            # so the full question is captured before firing
            self._voice_timer.start(self._voice_debounce_ms)
            self.transcript_lbl.setText(
                f"🎙 {accumulated[:110]}{'…' if len(accumulated) > 110 else ''}"
            )

    def _voice_debounce_fire(self):
        """Fires after debounce silence — sends full accumulated question to LLM."""
        if not self._voice_accum:
            return
        full_text = " ".join(self._voice_accum).strip()
        self._voice_accum.clear()

        # ── Lightweight voice quality guard ──────────────
        words       = full_text.split()
        alpha_ratio = sum(c.isalpha() for c in full_text) / max(len(full_text), 1)

        if len(words) < 3 or alpha_ratio < 0.45:
            self.transcript_lbl.setText("⚠ Too short — listening…")
            self._set_status("🎙 Skipped (too short)")
            return

        text_lower = full_text.lower().strip()
        pure_filler = (
            "oh", "ah", "um", "uh", "hmm", "okay", "ok", "yeah", "yes", "no",
            "right", "sure", "alright", "fine", "good", "great", "nice",
        )
        if len(words) <= 2 and all(w.strip(".,!?") in pure_filler for w in words):
            self.transcript_lbl.setText("⚠ Filler — listening…")
            self._set_status("🎙 Skipped (filler)")
            return

        self.transcript_lbl.setText(f"✓ {full_text}")

        # ── LLM still running — queue it ─────────────────
        if self._worker and self._worker.isRunning():
            self._queued_text = full_text
            self._set_status("⏸ Queued — LLM busy")
            return

        # ── Reading lock — answer just finished, user is reading ─────────────
        # Hold the next question for _voice_read_lock_secs so the user can read
        # the current answer before it gets replaced.
        import time as _time
        elapsed = _time.monotonic() - self._answer_done_t
        if self._answer_done_t > 0 and elapsed < self._voice_read_lock_secs:
            self._voice_pending.append(full_text)
            remaining = int(self._voice_read_lock_secs - elapsed)
            self._set_status(f"⏸ Next Q held — {remaining}s to read")
            self.transcript_lbl.setText(
                f"⏸ Next: {full_text[:80]}{'…' if len(full_text) > 80 else ''}"
            )
            # Start/restart the lock timer for the remaining window
            self._read_lock_timer.start(int((self._voice_read_lock_secs - elapsed) * 1000))
            return

        self._start_query(full_text, "voice")

    def _fire_pending_voice(self):
        """Fire the held next question. Called by Ctrl+Shift+N or when read lock expires."""
        self._read_lock_timer.stop()
        self._answer_done_t = 0.0
        if not self._voice_pending:
            # No pending question — just release the lock silently
            self._set_status("🎙 Listening…")
            return
        full_text = self._voice_pending[-1]
        self._voice_pending.clear()
        self._set_status("🎙 Firing next question…")
        self.transcript_lbl.setText(f"🎙 {full_text[:110]}")
        self._start_query(full_text, "voice")

    def _on_debounce_changed(self):
        """Called when user edits the debounce seconds input box."""
        try:
            secs = float(self.debounce_input.text().strip())
            secs = max(0.3, min(secs, 10.0))   # clamp 0.3s – 10s
            self._voice_debounce_ms = int(secs * 1000)
            self.debounce_input.setText(f"{secs:.1f}")
            self._set_status(f"🎙 Debounce: {secs:.1f}s")
        except ValueError:
            self.debounce_input.setText("1.5")
            self._voice_debounce_ms = 1500

    # ── Push-to-Talk ──────────────────────────────────────
    def _toggle_ptt(self):
        self._mode_ptt = not self._mode_ptt
        self._apply_toggle_style(self.btn_ptt, self._mode_ptt)
        if self._mode_ptt:
            self._register_ptt_hotkey()
            # Pre-connect the PTT worker so key press has zero lag
            self._start_ptt_worker()
        else:
            self._unregister_ptt_hotkey()
            if self._ptt_worker:
                self._ptt_worker.stop()
                self._ptt_worker = None
            self.transcript_lbl.setVisible(False)
            self.transcript_lbl.setText("")
            # Clear voice memory when PTT session ends
            self._voice_memory.clear()
            print("[PTT] Memory cleared")
        self._refresh_mode_status()

    def _start_ptt_worker(self):
        """Pre-connect AssemblyAI so PTT key press has no connection lag."""
        device_idx = VOICE_DEVICE_INDEX if VOICE_DEVICE_INDEX >= 0 else None
        self._ptt_worker = VoiceWorker(
            api_key=ASSEMBLYAI_API_KEY,
            device_index=device_idx,
            language=VOICE_LANGUAGE,
            ptt_mode=True,
        )
        self._ptt_worker.partial_transcript.connect(self._on_ptt_partial)
        self._ptt_worker.transcript_ready.connect(self._on_ptt_final)
        self._ptt_worker.status_update.connect(self.auto_lbl.setText)
        self._ptt_worker.ws_connected.connect(self._on_ptt_ws_ready)
        self._ptt_worker.start()
        self.transcript_lbl.setVisible(True)
        self.transcript_lbl.setText(f"⏳ Connecting to AssemblyAI…")
        print(f"[PTT] Worker pre-connecting…")

    def _on_ptt_ws_ready(self):
        """Called when AssemblyAI WebSocket is live — update UI."""
        self._ptt_active = False   # reset in case previous session left it True
        self.transcript_lbl.setText(f"� PTT ready — hold {PTT_KEY.upper()} to record")
        self._set_status(f"🎙 PTT ready — hold {PTT_KEY.upper()}")

    def _register_ptt_hotkey(self):
        # Remove any existing hooks for this key first (voice hold may have registered it)
        self._unregister_ptt_hotkey()
        try:
            # on_press_key fires on key-repeat — guard with _ptt_active in handler
            keyboard.on_press_key(PTT_KEY,
                lambda _: QTimer.singleShot(0, self._ptt_press),
                suppress=False)
            keyboard.on_release_key(PTT_KEY,
                lambda _: QTimer.singleShot(0, self._ptt_release),
                suppress=False)
            print(f"[PTT] Registered: hold {PTT_KEY.upper()} to record, release to query")
        except Exception as exc:
            print(f"[PTT] Register failed: {exc}")

    def _unregister_ptt_hotkey(self):
        try:
            keyboard.unhook_key(PTT_KEY)
        except Exception:
            pass

    def _ptt_press(self):
        """Key held — start recording. Guard against key-repeat firing multiple times."""
        if not self._mode_ptt or self._ptt_active:
            return   # key-repeat or already recording — ignore
        # Restart worker if it died
        if not self._ptt_worker or not self._ptt_worker.isRunning():
            self._start_ptt_worker()
            self.transcript_lbl.setText("⏳ Reconnecting…")
            return
        if not self._ptt_worker._ws_ready.is_set():
            self.transcript_lbl.setText("⏳ Waiting for connection…")
            QTimer.singleShot(200, self._ptt_press)
            return
        self._ptt_active        = True
        self._ptt_transcript    = ""
        self._ptt_display_accum = []
        self._ptt_worker.ptt_start()
        self.transcript_lbl.setStyleSheet("""
            QLabel {
                background: rgba(40,8,8,220);
                color: #FF8080;
                border: 1px solid rgba(220,50,50,200);
                border-top: 1px solid rgba(255,80,80,120);
                border-radius: 8px; padding: 8px 10px;
                font-family: 'Segoe UI Variable','Segoe UI',sans-serif; font-size: 10px;
                min-height: 38px; max-height: 78px;
            }
        """)
        self.transcript_lbl.setText(f"🔴 Recording… ({PTT_KEY.upper()})")
        self.transcript_lbl.setVisible(True)
        print("[PTT] Recording started")

    def _ptt_release(self):
        """Key released — send Terminate to AssemblyAI, which triggers Termination
        event → transcript_ready → _on_ptt_final → LLM query."""
        if not self._ptt_active:
            return
        self._ptt_active = False
        if self._ptt_worker:
            self._ptt_worker.ptt_stop()
        self._apply_transcript_style()
        self.transcript_lbl.setText("⏳ Processing speech…")
        print("[PTT] Key released — Terminate sent, waiting for transcript")

    def _on_ptt_partial(self, text: str):
        """Show live transcription while key is held.
        Rolling partials replace the current-in-progress line.
        Locked sentences (✓) are prepended as a stable prefix.
        """
        self.transcript_lbl.setVisible(True)
        if text.startswith("✓ "):
            # Full accumulated text on Termination — just show it
            self.transcript_lbl.setText(text)
        elif self._ptt_active:
            # Rolling partial — show locked sentences + current partial on one line
            prefix = "  ".join(self._ptt_display_accum)
            if prefix:
                self.transcript_lbl.setText(f"🔴 {prefix} | {text}")
            else:
                self.transcript_lbl.setText(f"🔴 {text}")

    def _on_ptt_final(self, text: str):
        """Full accumulated transcript from entire PTT hold — fire LLM directly."""
        if not text:
            return
        self._ptt_transcript = text
        self.transcript_lbl.setText(f"✓ {text[:120]}{'…' if len(text) > 120 else ''}")
        print(f"[PTT] Sending to LLM ({len(text)} chars): {text[:80]}…")
        # PTT uses same voice memory as continuous voice for follow-up context
        self._voice_memory.append({"role": "user", "content": text})
        if len(self._voice_memory) > self._voice_memory_max:
            self._voice_memory = self._voice_memory[-self._voice_memory_max:]
        if self._worker and self._worker.isRunning():
            self._queued_text = text
        else:
            self._start_query(text, "voice")

    # ── Clipboard trigger ─────────────────────────────────
    def _toggle_clip(self):
        self._mode_clip = not self._mode_clip
        self._apply_toggle_style(self.btn_clip, self._mode_clip)
        if self._mode_clip:
            self._start_clip_watcher()
        else:
            self._clip_running = False
        self._refresh_mode_status()

    def _start_clip_watcher(self):
        """Poll clipboard every 200ms in a daemon thread."""
        self._clip_running = True
        self._last_clip_text = ""
        try:
            import pyperclip as _pyperclip
        except ImportError:
            self._set_status("📋 Install pyperclip: pip install pyperclip")
            self._mode_clip = False
            self._apply_toggle_style(self.btn_clip, False)
            return

        def _watch():
            import pyperclip as _pc
            while self._clip_running and self._mode_clip:
                try:
                    text = _pc.paste()
                    if (text and len(text) >= 40
                            and text != self._last_clip_text
                            and text != self._last_screen_text):
                        sim = difflib.SequenceMatcher(
                            None, text, self._last_screen_text
                        ).ratio()
                        if sim < 0.70:
                            self._last_clip_text = text
                            QTimer.singleShot(0, lambda t=text: self._on_clip_text(t))
                except Exception:
                    pass
                time.sleep(0.2)

        t = threading.Thread(target=_watch, daemon=True)
        t.start()

    def _on_clip_text(self, text: str):
        if not self._mode_clip:
            return
        self._set_status("📋 Clipboard trigger!")
        if self._worker and self._worker.isRunning():
            self._queued_text = text
        else:
            self._start_query(text, "manual")

    # ── Answer length control ─────────────────────────────
    def _on_answer_length(self, idx: int):
        labels   = ["Auto", "Concise", "Standard", "Detailed", "Exhaustive"]
        tokens   = [None,   256,       512,         1024,       2048]
        self._answer_length      = labels[idx]
        self._answer_max_tokens  = tokens[idx]  # None = resolved per q_type in _start_query
        self._set_status(f"Answer length: {labels[idx]}")

    # ── Panic hide ────────────────────────────────────────
    def _register_panic_hide(self):
        try:
            keyboard.add_hotkey("ctrl+shift+h", self._toggle_panic_hide, suppress=False)
            print("[HOTKEY] Panic hide: Ctrl+Shift+H")
        except Exception as exc:
            print(f"[HOTKEY] Panic hide failed: {exc}")
        try:
            keyboard.add_hotkey("ctrl+down", lambda: QTimer.singleShot(0, self._scroll_down), suppress=False)
            keyboard.add_hotkey("ctrl+up",   lambda: QTimer.singleShot(0, self._scroll_up),   suppress=False)
            print("[HOTKEY] Scroll: Ctrl+Down (down)  Ctrl+Up (up)")
        except Exception as exc:
            print(f"[HOTKEY] Scroll hotkey failed: {exc}")
        try:
            keyboard.add_hotkey(NEXT_Q_KEY,
                lambda: QTimer.singleShot(0, self._fire_pending_voice),
                suppress=False)
            print(f"[HOTKEY] Next question: {NEXT_Q_KEY.upper()}")
        except Exception as exc:
            print(f"[HOTKEY] Next question hotkey failed: {exc}")
        try:
            keyboard.add_hotkey("ctrl+left",  lambda: QTimer.singleShot(0, self._history_prev), suppress=False)
            keyboard.add_hotkey("ctrl+right", lambda: QTimer.singleShot(0, self._history_next), suppress=False)
            print("[HOTKEY] History nav: Ctrl+Left (prev)  Ctrl+Right (next/live)")
        except Exception as exc:
            print(f"[HOTKEY] History nav failed: {exc}")

    def _scroll_down(self):
        sb = self.output.verticalScrollBar()
        sb.setValue(sb.value() + sb.singleStep())

    def _scroll_up(self):
        """Scroll up by one line (pixel-precise)."""
        sb = self.output.verticalScrollBar()
        fm = self.output.fontMetrics()
        line_height = fm.lineSpacing()
        sb.setValue(sb.value() - line_height)

    # ── History navigation ────────────────────────────────
    def _history_prev(self):
        """Ctrl+Left — go to previous Q&A in history."""
        if not self._chat_history:
            return
        n = len(self._chat_history)
        if self._history_idx == -1:
            # Currently on live view — go to most recent history entry
            self._history_idx = n - 1
        elif self._history_idx > 0:
            self._history_idx -= 1
        else:
            # Already at oldest — do nothing
            self._set_status("⏮ Oldest answer")
            return
        self._show_history_entry(self._history_idx)

    def _history_next(self):
        """Ctrl+Right — go to next Q&A, or back to live view if at most recent."""
        if not self._chat_history or self._history_idx == -1:
            return   # already on live view — nothing to do
        n = len(self._chat_history)
        if self._history_idx < n - 1:
            self._history_idx += 1
            self._show_history_entry(self._history_idx)
        else:
            # At most recent history entry — return to live view
            self._history_idx = -1
            self._restore_live_view()

    def _show_history_entry(self, idx: int):
        """Render a single history entry into the output panel."""
        entry = self._chat_history[idx]
        n     = len(self._chat_history)
        t     = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        acc   = t["accent"]; acc2 = t["accent2"]; dim = t["text_dim"]
        qt    = entry.get("q_type", QT_CONCEPTUAL)
        bg, fg = _BADGE_COLORS.get(qt, ("#1a2a3a", "#7DD3FC"))
        q_icon = QT_ICONS.get(qt, "💡")

        self.output.clear()
        self._chunk_buf = ""

        # Navigation header
        self.output.insertHtml(
            f'<div style="border-left:3px solid {acc};background:rgba(0,0,0,0.25);'
            f'border-radius:0 6px 6px 0;padding:6px 10px;margin:0 0 6px 0;">'
            f'<span style="background:{bg};color:{fg};font-weight:700;font-size:10px;'
            f'padding:2px 7px;border-radius:3px;margin-right:7px;">{q_icon}</span>'
            f'<span style="color:{acc2};font-size:10px;font-weight:600;">'
            f'◀ {idx+1} / {n} ▶</span>'
            f'<span style="color:{dim};font-size:9px;margin-left:8px;">'
            f'{entry.get("ts","")} · {entry.get("prov","")}</span>'
            f'<span style="color:{dim};font-size:9px;margin-left:8px;">'
            f'Ctrl+Left/Right to navigate</span>'
            f'</div>'
        )

        # Question
        q = entry.get("q", "")
        if q:
            self.output.insertHtml(
                f'<div style="color:{dim};font-size:10px;font-style:italic;'
                f'margin:0 0 6px 0;padding:4px 8px;'
                f'border-left:2px solid rgba(255,255,255,0.1);">'
                f'Q: {q[:200]}{"…" if len(q)>200 else ""}</div>'
            )

        # Answer
        cur = self.output.textCursor()
        cur.movePosition(cur.End)
        cur.insertHtml(self._fmt(entry.get("a", "")))
        self.output.setTextCursor(cur)
        self.output.verticalScrollBar().setValue(0)
        self._set_status(f"◀ {idx+1}/{n} — Ctrl+Left/Right to browse")

    def _restore_live_view(self):
        """Return to the current live answer after browsing history."""
        self.output.clear()
        self._chunk_buf = ""
        if self._last_answer:
            t   = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
            dim = t["text_dim"]
            self.output.insertHtml(
                f'<div style="color:{dim};font-size:9px;margin:0 0 4px 0;">'
                f'↩ Live view</div>'
            )
            cur = self.output.textCursor()
            cur.movePosition(cur.End)
            cur.insertHtml(self._fmt(self._last_answer))
            self.output.setTextCursor(cur)
            self.output.verticalScrollBar().setValue(0)
        else:
            self.output.insertHtml(
                '<div style="text-align:center;color:#60A5FA;margin:18px;">✨ Watching…</div>'
            )
        self._set_status("↩ Live view")

    def _toggle_panic_hide(self):
        QTimer.singleShot(0, self._do_panic_hide)

    def _do_panic_hide(self):
        self._hidden = not self._hidden
        if self._hidden:
            self.hide()
            if self._auto_worker: self._auto_worker.stop()
        else:
            self.show()
            if self._mode_auto and (self._auto_worker is None or not self._auto_worker.isRunning()):
                self._start_auto_detect()

    def _combo_css(self) -> str:
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        return f"""
            QComboBox {{
                background: {t['btn_bg']};
                color: {t['text']};
                border: 1px solid {t['rim']};
                border-radius: 8px;
                padding: 3px 9px;
                font-size: 9px;
                font-family: 'Segoe UI Variable','Segoe UI',sans-serif;
            }}
            QComboBox::drop-down {{ border: none; width: 16px; }}
            QComboBox::down-arrow {{
                image: none;
                border-left: 4px solid transparent;
                border-right: 4px solid transparent;
                border-top: 5px solid {t['accent']};
                margin-right: 5px;
            }}
            QComboBox:hover {{ border-color: {t['accent']}; }}
            QComboBox QAbstractItemView {{
                background: {t['panel']};
                color: {t['text']};
                border: 1px solid {t['rim']};
                border-radius: 6px;
                selection-background-color: {t['btn_hov']};
                padding: 2px;
            }}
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
        """Install global click hook only when click-trigger mode is active."""
        # Always unhook first to avoid stacking hooks
        if self._mouse_hook:
            try:
                mouse.unhook(self._mouse_hook)
            except Exception:
                pass
            self._mouse_hook = None

        if not self._mode_edge:
            return

        try:
            self._mouse_hook = mouse.on_click(self._on_mouse_click)
            print("[MOUSE] Click hook installed")
        except Exception as exc:
            print(f"[MOUSE] Hook failed: {exc}")

    def _on_mouse_click(self):
        """Called from mouse hook thread on any left click — bounces to Qt thread."""
        if not self._mode_edge:
            return
        try:
            x = mouse.get_position()[0]
        except Exception:
            return
        if x >= self._screen_w // 2:
            QTimer.singleShot(0, self._edge_snap)

    def _edge_snap(self):
        """Qt-thread safe: fire snap from right-side click."""
        self._set_status("🖱 Right-click trigger!")
        self._manual_snap()

    def _register_hotkeys(self):
        """
        Register the snap key from config.ini [Hotkeys] snap_key.
        Supports ANY key: f-keys, insert, home, caps lock, scroll lock,
        single letters, alt, ctrl, shift, space, tab, grave, etc.

        Alt (and any key that generates WM_SYSKEYDOWN) is handled via a raw
        WH_KEYBOARD_LL ctypes hook because the keyboard library's add_hotkey /
        on_press do not fire for WM_SYSKEYDOWN events.

        All other keys use keyboard.add_hotkey which is simpler and reliable.

        Config example (config.ini):
            [Hotkeys]
            snap_key = alt          ; default
            snap_key = f9
            snap_key = insert
            snap_key = caps lock
            snap_key = scroll lock
            snap_key = f8
            snap_key = grave        ; the ` key
        """
        self._snap_cleanup()          # remove any existing hooks first
        self._snap_firing = False

        snap_raw  = SNAP_KEY.lower().strip()

        # Keys that generate WM_SYSKEYDOWN — must use raw LL hook
        # Alt is the main one; add others here if needed in future
        _SYSKEYDOWN_KEYS = {
            "alt", "left alt", "right alt",
        }

        # ── WH_KEYBOARD_LL path (Alt and SYSKEYDOWN keys) ─────────────────────
        if snap_raw in _SYSKEYDOWN_KEYS:
            # Resolve scan codes for the configured key
            try:
                _scan_codes = set(keyboard.key_to_scan_codes(snap_raw))
            except Exception:
                _scan_codes = {56, 57400}   # fallback: left+right alt

            WH_KEYBOARD_LL = 13
            WM_KEYDOWN     = 0x0100
            WM_SYSKEYDOWN  = 0x0104
            WM_KEYUP       = 0x0101
            WM_SYSKEYUP    = 0x0105

            # Use c_void_p for lParam — avoids 64-bit overflow on Windows x64
            HOOKPROC = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_int,
                ctypes.wintypes.WPARAM, ctypes.c_void_p)

            class _KBDLL(ctypes.Structure):
                _fields_ = [
                    ("vkCode",      ctypes.wintypes.DWORD),
                    ("scanCode",    ctypes.wintypes.DWORD),
                    ("flags",       ctypes.wintypes.DWORD),
                    ("time",        ctypes.wintypes.DWORD),
                    ("dwExtraInfo", ctypes.POINTER(ctypes.wintypes.ULONG)),
                ]

            def _proc(nCode, wParam, lParam):
                try:
                    if nCode >= 0:
                        kb = ctypes.cast(lParam, ctypes.POINTER(_KBDLL)).contents
                        if kb.scanCode in _scan_codes:
                            if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                                if self._mode_hotkey and not self._snap_firing:
                                    self._snap_firing = True
                                    QTimer.singleShot(0, self._manual_snap)
                            elif wParam in (WM_KEYUP, WM_SYSKEYUP):
                                self._snap_firing = False
                except Exception:
                    # Never let an exception kill the hook — always reset firing flag
                    self._snap_firing = False
                try:
                    return ctypes.windll.user32.CallNextHookEx(None, nCode, wParam, lParam)
                except Exception:
                    return 0
            # Fix CallNextHookEx return type for 64-bit Windows
            ctypes.windll.user32.CallNextHookEx.restype = ctypes.c_long

            # Store callback reference — must not be GC'd while hook is active
            self._ll_hook_cb   = HOOKPROC(_proc)
            self._snap_ll_hook = ctypes.windll.user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._ll_hook_cb, None, 0)
            print(f"[HOTKEY] snap_key={snap_raw!r} via WH_KEYBOARD_LL "
                  f"scancodes={_scan_codes} hook={self._snap_ll_hook}")

        # ── keyboard.add_hotkey path (all other keys) ─────────────────────────
        else:
            def _fired():
                if self._mode_hotkey and not self._snap_firing:
                    self._snap_firing = True
                    QTimer.singleShot(0, self._manual_snap)

            def _released():
                self._snap_firing = False

            try:
                keyboard.add_hotkey(snap_raw, _fired,
                                    suppress=False, trigger_on_release=False)
                # Reset debounce on key-up so next press fires again
                keyboard.add_hotkey(snap_raw, _released,
                                    suppress=False, trigger_on_release=True)
                self._snap_hotkey_name = snap_raw   # remember for cleanup
                print(f"[HOTKEY] snap_key={snap_raw!r} via keyboard.add_hotkey")
            except Exception as exc:
                print(f"[HOTKEY] Failed to register {snap_raw!r}: {exc}")

    def _snap_cleanup(self):
        """Remove all snap-key hooks regardless of type."""
        # Raw LL hook
        for attr in ("_snap_ll_hook", "_snap_ll_hook_up"):
            h = getattr(self, attr, None)
            if h:
                try:
                    ctypes.windll.user32.UnhookWindowsHookEx(h)
                except Exception:
                    pass
                setattr(self, attr, None)
        self._ll_hook_cb    = None
        self._ll_hook_up_cb = None

        # keyboard-lib hooks
        for attr in ("_snap_hook", "_snap_hook_up"):
            h = getattr(self, attr, None)
            if h:
                try:
                    keyboard.unhook(h)
                except Exception:
                    pass
                setattr(self, attr, None)

        # keyboard.add_hotkey registrations
        name = getattr(self, "_snap_hotkey_name", None)
        if name:
            try:
                keyboard.remove_hotkey(name)
            except Exception:
                pass
            self._snap_hotkey_name = None

    def _hotkey_snap(self):
        """Called from keyboard thread — must bounce to Qt main thread."""
        if self._mode_hotkey:
            QTimer.singleShot(0, self._manual_snap)

    def _check_ctrl(self):
        p = (keyboard.is_pressed("ctrl") or
             keyboard.is_pressed("left ctrl") or
             keyboard.is_pressed("right ctrl"))
        if p != self._ctrl_pressed:
            self._ctrl_pressed = p
            apply_stealth(int(self.winId()), click_through=not p)
            self._set_status("Interactive — Ctrl held" if p else "Click-through")

    # ── Provider ─────────────────────────────────────────
    def _on_provider(self, idx: int):
        # Legacy — kept for any code that still calls it
        self._on_ocr_provider(idx)

    def _on_ocr_provider(self, idx: int):
        _keys = ["groq", "gemini", "mistral", "ollama", "lmstudio"]
        self._ocr_provider    = _keys[idx] if idx < len(_keys) else "groq"
        self._active_provider = self._ocr_provider   # keep backward compat
        self._rebuild_fallback_chain(self._ocr_provider)
        self._set_status(f"📸 OCR → {self._ocr_provider}")

    def _on_voice_provider(self, idx: int):
        _keys = ["groq", "gemini", "mistral", "ollama", "lmstudio"]
        self._voice_provider = _keys[idx] if idx < len(_keys) else "groq"
        self._set_status(f"🎙 Voice → {self._voice_provider}")

    def _rebuild_fallback_chain(self, primary: str):
        """Put chosen provider first, keep rest in speed order."""
        base = ["groq", "mistral", "gemini", "ollama"]
        chain = [primary] + [p for p in base if p != primary]
        # Update the module-level FALLBACK_CHAIN used by AIWorker
        global FALLBACK_CHAIN
        FALLBACK_CHAIN = chain
        print(f"[CHAIN] Fallback order: {' → '.join(chain)}")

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
        # Save screenshot for history reference
        self._last_screenshot_path = self._save_screenshot()
        self._start_query(text, "manual")

    def _save_screenshot(self) -> str:
        """Capture and save a PNG screenshot. Returns the file path or empty string."""
        try:
            import os
            os.makedirs(SCREENSHOT_DIR, exist_ok=True)
            ts   = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            path = f"{SCREENSHOT_DIR}/snap_{ts}.png"
            with mss.mss() as sct:
                if _ocr_region:
                    shot = sct.grab(_ocr_region)
                else:
                    shot = sct.grab(sct.monitors[1])
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            img.save(path)
            print(f"[SNAP] Screenshot saved → {path}")
            return path
        except Exception as exc:
            print(f"[SNAP] Screenshot save failed: {exc}")
            return ""

    # ── Start AI query ────────────────────────────────────
    def _start_query(self, screen_text: str, source: str):
        # ── OCR quality guard — skip garbage captures ────
        if source in ("auto", "manual") and not ocr_quality_ok(screen_text):
            self._set_status("⚠ OCR quality too low — skipped")
            return

        q_type, confidence = classify_question(screen_text)
        profile = self._profiles.get(self._active_profile, DEFAULT_PROFILES["General AI"])

        # Voice uses a compact system prompt for faster TTFT
        # Screen snap uses the full rich system prompt for maximum quality
        if source == "voice":
            system = _make_voice_system_prompt(q_type, profile)
        else:
            system = get_system_prompt(q_type, profile, speak_mode=self._speak_mode)
        prompt  = _build_prompt(q_type, screen_text, self._ctx, self._stories,
                                profile, source, projects=self._projects)

        # ── Auto token budget ────────────────────────────
        if self._answer_max_tokens is None:
            max_tok = QT_AUTO_TOKENS.get(q_type, 600)
        else:
            max_tok = self._answer_max_tokens

        # ── Inject answer length instruction into system prompt ──
        length_prefixes = {
            "Concise":     "Answer in 60 words or less. Be extremely brief.",
            "Standard":    "Answer concisely but completely.",
            "Detailed":    "Answer comprehensively with examples and explanation.",
            "Exhaustive":  "Answer exhaustively — cover all angles, edge cases, and examples.",
            "Auto":        "",   # type-specific instructions handle it
        }
        length_prefix = length_prefixes.get(self._answer_length, "")
        if length_prefix:
            system = f"{length_prefix}\n\n{system}"

        self._last_screen_text = screen_text
        self._last_q_type      = q_type
        self._last_source      = source

        # ── Answer cache — instant replay for repeat questions ──
        cached = ANSWER_CACHE.get(q_type, screen_text)
        if cached and source != "voice":   # don't cache voice (conversational)
            self.output.clear()
            self._chunk_buf = ""
            ts  = datetime.datetime.now().strftime("%H:%M:%S")
            ico = {"manual": "📸", "voice": "🎙", "auto": "🔄"}.get(source, "🔄")
            t   = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
            acc = t["accent"]; acc2 = t["accent2"]; dim = t["text_dim"]
            bg, fg = _BADGE_COLORS.get(q_type, ("#1a2a3a", "#7DD3FC"))
            q_icon = QT_ICONS.get(q_type, "💡")
            self.output.insertHtml(
                f'<div style="border-left:3px solid {acc};background:rgba(0,0,0,0.25);'
                f'border-radius:0 6px 6px 0;padding:6px 10px;margin:0 0 6px 0;">'
                f'<span style="background:{bg};color:{fg};font-weight:700;font-size:10px;'
                f'padding:2px 7px;border-radius:3px;margin-right:7px;">{q_icon}</span>'
                f'<span style="color:{acc2};font-size:10px;font-weight:600;">⚡ cached</span>'
                f'<span style="color:{dim};font-size:9px;margin-left:8px;">'
                f'{ico} {ts} · conf: {confidence:.0%}</span>'
                f'</div>'
            )
            cur = self.output.textCursor(); cur.movePosition(cur.End)
            cur.insertHtml(self._fmt(cached))
            self.output.setTextCursor(cur)
            self.output.verticalScrollBar().setValue(self.output.verticalScrollBar().maximum())
            self._last_answer = cached
            self._set_status(f"⚡ Cache hit — {ts}")
            return

        # For voice queries, append the question to memory before sending
        if source == "voice":
            self._voice_memory.append({"role": "user", "content": screen_text})
            # When memory exceeds max, compress oldest half into a rolling summary
            if len(self._voice_memory) > self._voice_memory_max:
                half = len(self._voice_memory) // 2
                old  = self._voice_memory[:half]
                self._voice_memory = self._voice_memory[half:]
                summary_parts = []
                for entry in old:
                    role = "Q" if entry["role"] == "user" else "A"
                    summary_parts.append(f"{role}: {entry['content'][:120]}")
                new_summary = " | ".join(summary_parts)
                self._voice_summary = (
                    (self._voice_summary + " | " + new_summary)[-600:]
                    if self._voice_summary else new_summary[:600]
                )
                print(f"[MEM] Compressed {half} turns into summary")

        self.output.clear()
        self._chunk_buf = ""
        ts  = datetime.datetime.now().strftime("%H:%M:%S")
        ico = {"manual": "📸", "voice": "🎙", "auto": "🔄"}.get(source, "🔄")

        t   = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        acc = t["accent"]
        acc2= t["accent2"]
        dim = t["text_dim"]
        bg, fg = _BADGE_COLORS.get(q_type, ("#1a2a3a", "#7DD3FC"))
        q_icon = QT_ICONS.get(q_type, "💡")

        self.output.insertHtml(
            f'<div style="border-left:3px solid {acc};background:rgba(0,0,0,0.25);'
            f'border-radius:0 6px 6px 0;padding:6px 10px;margin:0 0 6px 0;">'
            f'<span style="background:{bg};color:{fg};font-weight:700;font-size:10px;'
            f'padding:2px 7px;border-radius:3px;margin-right:7px;">{q_icon}</span>'
            f'<span style="color:{acc2};font-size:10px;font-weight:600;">{ico} {source}</span>'
            f'<span style="color:{dim};font-size:9px;margin-left:8px;">{ts}'
            f'{" · speak" if self._speak_mode else ""}'
            f' · {len(screen_text)}c · {confidence:.0%}</span>'
            f'</div>'
        )
        self._run_ai_query(prompt, system, source, q_type=q_type, max_tokens=max_tok)

    def _run_ai_query(self, prompt: str, system: str, source: str,
                      q_type: str = QT_CONCEPTUAL, max_tokens: int = 700):
        """Shared AI dispatch — routes to the right model based on source + question type."""
        if source in ("voice",) and self._voice_memory:
            history = self._voice_memory[:-1]
            if self._voice_summary:
                system = (
                    f"{system}\n\n[INTERVIEW HISTORY — earlier in this session: "
                    f"{self._voice_summary}]"
                )
        else:
            history = []

        # ── Model routing by use-case ─────────────────────
        # voice          → fastest model (sub-second TTFT)
        # coding/complex → highest quality model
        # general OCR    → balanced model
        is_coding = q_type in (QT_CODING, QT_SYSTEM_DESIGN, QT_PIPELINE, QT_MATH)

        if source == "voice":
            provider  = self._voice_provider
            voice_max = min(max_tokens, 600)
            # Override model to voice-specific fast model
            preferred_model = _VOICE_MODELS.get(provider)
        elif is_coding:
            provider  = self._ocr_provider
            voice_max = max_tokens
            preferred_model = _CODING_MODELS.get(provider)
        else:
            provider  = self._ocr_provider
            voice_max = max_tokens
            preferred_model = _GENERAL_MODELS.get(provider)

        self._worker = AIWorker(
            prompt, system, provider,
            max_tokens=voice_max,
            conversation_history=history,
            q_type=q_type,
            preferred_model=preferred_model,
        )
        self._worker.chunk_received.connect(self._on_chunk)
        # Capture worker reference in closure so _on_done always reads the right instance
        _w = self._worker
        self._worker.finished.connect(lambda: self._on_done(_w))
        self._worker.error.connect(self._on_ai_error)
        self._worker.provider_info.connect(self._on_prov_info)
        if self._auto_worker:
            self._worker.finished.connect(lambda: self._auto_worker.set_busy(False))
            self._auto_worker.set_busy(True)
        self._last_flush_pos = 0
        self._worker.start()

    def _on_prov_info(self, info: str):
        self.model_label.setText(f"Model: {info}")
        mem = len(self._voice_memory)
        mem_str = f"  🧠 {mem // 2}t" if mem > 0 else ""
        temp = getattr(self._worker, '_temperature', 0.2) if self._worker else 0.2
        speak = "  🎤" if self._speak_mode else ""
        self._set_status(f"⏳ {info}  t={temp}{mem_str}{speak}")

    # ── Streaming ────────────────────────────────────────
    def _on_chunk(self, text: str):
        self._chunk_buf += text
        preview = self._chunk_buf.replace("\n", " ")[:60]
        self._set_status(f"✍ {preview}…")
        # Kick the flush timer if not already running (renders every 40ms — fast, no lag)
        if not self._flush_timer.isActive():
            self._flush_timer.start(40)

    def _flush(self):
        """
        Incremental render: emit all complete lines accumulated since last flush.
        Holds back any incomplete fenced code block (no closing ```) until it arrives,
        preventing half-rendered code blocks. Everything else streams in live.
        """
        buf = self._chunk_buf[self._last_flush_pos:]
        if not buf:
            return

        # If there is an unclosed code fence, hold everything from the opening ``` onward
        lines = buf.split("\n")
        fence_open = -1
        for idx, ln in enumerate(lines):
            stripped = ln.strip()
            if stripped.startswith("```"):
                # Toggle: if we were inside a fence this closes it; otherwise opens one
                if fence_open == -1:
                    fence_open = idx
                else:
                    fence_open = -1   # properly closed

        # If fence is open (no matching close yet), only emit lines before the fence
        if fence_open > 0:
            safe_lines = lines[:fence_open]
            safe_text  = "\n".join(safe_lines)
        elif fence_open == 0:
            # Code block starts at very first line — hold everything
            return
        else:
            safe_text = buf

        if not safe_text:
            return

        # Render safe_text into the output widget
        cur = self.output.textCursor()
        cur.movePosition(cur.End)
        cur.insertHtml(self._fmt(safe_text))
        self.output.setTextCursor(cur)
        # Do NOT call ensureCursorVisible() — it forces scroll to bottom on every chunk
        # which makes the user lose their reading position

        # Advance the pointer by exactly how many characters we rendered
        self._last_flush_pos += len(safe_text)

    def _render_response(self):
        """Render any remaining buffered content at completion (the part _flush held back)."""
        self._flush_timer.stop()
        remaining = self._chunk_buf[self._last_flush_pos:]
        if remaining.strip():
            cur = self.output.textCursor()
            cur.movePosition(cur.End)
            cur.insertHtml(self._fmt(remaining))
            self.output.setTextCursor(cur)
            # No ensureCursorVisible — don't steal scroll position
        self._chunk_buf = ""
        self._last_flush_pos = 0

    def _fmt(self, text: str) -> str:
        """Render LLM markdown as styled HTML. Fast: single pass, theme-matched colors."""
        t    = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        fs   = self._font_size
        fsm  = max(fs - 2, 8)
        fss  = max(fs - 1, 9)
        acc  = t["accent"]
        acc2 = t["accent2"]
        cb   = t["code_border"]
        cl   = t["code_left"]
        txt  = t["text"]
        dim  = t["text_dim"]

        # Language → border color (theme-aware fallback to code_left)
        _LANG_COLORS = {
            "py": ("#3B82F6", "#93C5FD"),
            "python": ("#3B82F6", "#93C5FD"),
            "js": ("#F59E0B", "#FCD34D"),
            "javascript": ("#F59E0B", "#FCD34D"),
            "ts": ("#3B82F6", "#7DD3FC"),
            "typescript": ("#3B82F6", "#7DD3FC"),
            "java": ("#F59E0B", "#FCD34D"),
            "html": ("#EF4444", "#FCA5A5"),
            "xml": ("#EF4444", "#FCA5A5"),
            "css": ("#A78BFA", "#C4B5FD"),
            "c": ("#8B5CF6", "#C4B5FD"),
            "cpp": ("#8B5CF6", "#C4B5FD"),
            "sh": ("#10B981", "#6EE7B7"),
            "bash": ("#10B981", "#6EE7B7"),
            "sql": ("#F97316", "#FDBA74"),
            "json": ("#22D3EE", "#A5F3FC"),
            "yaml": ("#22D3EE", "#A5F3FC"),
        }

        _LABEL_COLORS = {
            "Situation": "#FCD34D", "Task": "#86EFAC", "Action": "#67E8F9",
            "Result": "#A78BFA",   "Answer": "#4ADE80", "Why": "#FCA5A5",
            "Why not": "#FDA4AF",  "Reason": "#FCA5A5", "Approach": "#93C5FD",
            "Recommendation": "#F9A8D4", "Key Point": "#FDE68A",
            "Note": acc2, "Warning": "#F87171", "Tip": "#4ADE80",
        }

        def _esc(s):
            return (s.replace("&", "&amp;")
                     .replace("<", "&lt;")
                     .replace(">", "&gt;"))

        def _code_line(line):
            e = _esc(line)
            e = e.replace("\t", "&nbsp;&nbsp;&nbsp;&nbsp;")
            n = len(line) - len(line.lstrip(" "))
            return "&nbsp;" * n + e.lstrip(" ").replace(" ", "&nbsp;")

        parts = []
        # ── Pre-process: join soft-wrapped lines into paragraphs ──────────────
        # The LLM sometimes wraps long sentences mid-word across newlines.
        # Join consecutive non-empty, non-special lines with a space so they
        # render as one paragraph instead of two concatenated divs with no space.
        joined_lines = []
        buf = ""
        _SPECIAL_STARTS = ("```", "## ", "### ", "- ", "* ", "• ", "▸ ")
        _NUMBERED = _re.compile(r"^\d+\.\s")

        for raw_line in text.split("\n"):
            s_line = raw_line.strip()
            is_special = (
                not s_line or
                any(s_line.startswith(p) for p in _SPECIAL_STARTS) or
                bool(_NUMBERED.match(s_line)) or
                s_line.startswith("**") and s_line.endswith("**")
            )
            if is_special:
                if buf:
                    joined_lines.append(buf)
                    buf = ""
                joined_lines.append(raw_line)
            else:
                buf = (buf + " " + s_line).strip() if buf else s_line

        if buf:
            joined_lines.append(buf)

        lines = joined_lines
        i = 0

        while i < len(lines):
            raw = lines[i]
            s   = raw.strip()

            # ── Fenced code block ──────────────────────────
            if s.startswith("```"):
                closing = None
                for j in range(i + 1, len(lines)):
                    if lines[j].strip().startswith("```"):
                        closing = j; break
                if closing is None:
                    parts.append(self._normal_line(_esc(s), fs))
                    i += 1; continue

                lang = s[3:].strip().lower() or "code"
                lc, lt = _LANG_COLORS.get(lang, (cl, acc2))
                code_html = "<br>".join(_code_line(l) for l in lines[i+1:closing])
                parts.append(
                    f'<div style="background:rgba(0,0,0,0.50);'
                    f'border:1px solid {cb};border-left:3px solid {lc};'
                    f'border-radius:6px;padding:10px 13px;margin:7px 0 5px;'
                    f'font-family:Consolas,"Cascadia Code","Courier New",monospace;'
                    f'font-size:{fss}px;color:{lt};line-height:1.6;">'
                    f'<div style="color:{dim};font-size:{fsm}px;margin-bottom:5px;'
                    f'font-family:{UI_FONT},sans-serif;letter-spacing:0.3px;">'
                    f'◈ {lang}</div>{code_html}</div>'
                )
                i = closing + 1; continue

            # ── Blank line ─────────────────────────────────
            if not s:
                parts.append(f'<div style="height:4px;"></div>')
                i += 1; continue

            se = _esc(s)

            # ── H2 heading ─────────────────────────────────
            if s.startswith("## "):
                parts.append(
                    f'<div style="color:{acc};font-weight:700;font-size:{fs+1}px;'
                    f'margin:10px 0 3px;border-bottom:1px solid rgba(255,255,255,0.07);'
                    f'padding-bottom:3px;letter-spacing:0.2px;">'
                    f'{self._inline(se[3:], fs)}</div>')
                i += 1; continue

            # ── H3 heading ─────────────────────────────────
            if s.startswith("### "):
                parts.append(
                    f'<div style="color:{acc2};font-weight:600;font-size:{fs}px;'
                    f'margin:7px 0 2px;">{self._inline(se[4:], fs)}</div>')
                i += 1; continue

            # ── Horizontal rule ────────────────────────────
            if s in ("---", "***", "___"):
                parts.append(
                    f'<div style="border-top:1px solid rgba(255,255,255,0.08);'
                    f'margin:8px 0;"></div>')
                i += 1; continue

            # ── Labelled line (Situation:, Result:, etc.) ──
            m = _re.match(r'\*\*([A-Za-z ]+):\*\*\s*(.*)', se)
            if m and m.group(1) in _LABEL_COLORS:
                label, rest = m.group(1), m.group(2)
                color = _LABEL_COLORS[label]
                parts.append(
                    f'<div style="margin:4px 0 2px;">'
                    f'<span style="color:{color};font-weight:700;font-size:{fs}px;">'
                    f'{label}:</span> '
                    f'<span style="color:{txt};font-size:{fs}px;line-height:1.75;">'
                    f'{self._inline(rest, fs)}</span></div>')
                i += 1; continue

            # ── Bullet ─────────────────────────────────────
            if _re.match(r'^[-*•]\s+', se):
                content = self._inline(_re.sub(r'^[-*•]\s+', '', se), fs)
                parts.append(
                    f'<div style="margin:2px 0 2px 8px;color:{txt};'
                    f'font-size:{fs}px;line-height:1.75;display:flex;">'
                    f'<span style="color:{acc};margin-right:6px;flex-shrink:0;">▸</span>'
                    f'<span>{content}</span></div>')
                i += 1; continue

            # ── Numbered list ──────────────────────────────
            m = _re.match(r'^(\d+)\.\s+(.*)', se)
            if m:
                num, content = m.group(1), self._inline(m.group(2), fs)
                parts.append(
                    f'<div style="margin:2px 0 2px 8px;color:{txt};'
                    f'font-size:{fs}px;line-height:1.75;">'
                    f'<span style="color:{acc};font-weight:700;margin-right:6px;">'
                    f'{num}.</span>{content}</div>')
                i += 1; continue

            # ── Normal paragraph ───────────────────────────
            parts.append(self._normal_line(se, fs))
            i += 1

        return "".join(parts)

    def _inline(self, text: str, fs: int) -> str:
        """Inline markdown: bold, italic, inline-code — theme-matched."""
        t    = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        acc2 = t["accent2"]
        txt  = t["text"]
        fss  = max(fs - 1, 9)
        # Bold
        text = _re.sub(
            r'\*\*(.+?)\*\*',
            rf'<span style="color:{txt};font-weight:700;">\1</span>',
            text)
        # Inline code
        text = _re.sub(
            r'`([^`]+)`',
            lambda m: (
                f'<span style="background:rgba(0,0,0,0.40);color:{acc2};'
                f'font-family:Consolas,monospace;font-size:{fss}px;'
                f'padding:1px 5px;border-radius:3px;">'
                f'{m.group(1)}</span>'),
            text)
        # Italic
        text = _re.sub(
            r'\*(.+?)\*',
            r'<span style="font-style:italic;opacity:0.82;">\1</span>',
            text)
        return text

    def _normal_line(self, s_esc: str, fs: int) -> str:
        t = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        return (
            f'<div style="margin:1px 0;color:{t["text"]};'
            f'line-height:1.80;font-size:{fs}px;">'
            f'{self._inline(s_esc, fs)}</div>'
        )
    # ── FIX 2: Removed duplicate/garbled lines in _on_done ──
    def _on_done(self, worker=None):
        # Use the passed worker reference; fall back to self._worker for safety
        w = worker if worker is not None else self._worker
        # Render the full buffered response with complete markdown support
        self._render_response()
        t   = self.THEMES.get(self._active_theme, self.THEMES["Liquid Glass"])
        dim = t["text_dim"]
        acc = t["accent"]
        cur = self.output.textCursor()
        cur.movePosition(cur.End)
        # Footer: provider · model · timing
        prov_info = ""
        if w and w.used_provider:
            prov_info = f' · {w.used_provider}'
            if w.used_model:
                prov_info += f':{w.used_model.split("/")[-1]}'
        cur.insertHtml(
            f'<div style="color:{dim};font-size:8px;margin:8px 0 2px;'
            f'border-top:1px solid rgba(255,255,255,0.06);padding-top:4px;">'
            f'✓ done{prov_info}</div>'
        )
        self.output.setTextCursor(cur)

        # For voice: scroll to TOP so the answer is readable from the first word
        # For screen snap: stay where the user is (don't steal scroll position)
        if self._last_source == "voice":
            QTimer.singleShot(50, lambda: self.output.verticalScrollBar().setValue(0))
            # Start reading lock — hold next voice question for _voice_read_lock_secs
            import time as _time
            self._answer_done_t = _time.monotonic()
            self._read_lock_timer.start(int(self._voice_read_lock_secs * 1000))

        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self._set_status(f"✓ {ts}")

        if w and w.full_response:
            self._last_answer = w.full_response
            self._history_idx = -1   # new answer — reset to live view
            self._chat_history.append({
                "ts":     ts,
                "prov":   f"{w.used_provider}:{w.used_model}",
                "source": self._last_source,
                "q_type": self._last_q_type,
                "q":      self._last_screen_text,
                "a":      w.full_response,
            })
            if len(self._chat_history) > 200:
                self._chat_history.pop(0)

            # Store to answer cache (non-voice only — voice answers are conversational)
            if self._last_source != "voice":
                ANSWER_CACHE.put(self._last_q_type, self._last_screen_text,
                                 w.full_response)

            # Append assistant response to voice memory so follow-ups have context
            if self._last_source == "voice":
                self._voice_memory.append({
                    "role": "assistant",
                    "content": w.full_response
                })
                if len(self._voice_memory) > self._voice_memory_max:
                    self._voice_memory = self._voice_memory[-self._voice_memory_max:]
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
            qt = s.get("q_type", QT_CONCEPTUAL)
            bg, fg = _BADGE_COLORS.get(qt, ("#1a2a3a", "#7DD3FC"))
            icon   = QT_ICONS.get(qt, "💡")
            src_icon = {"manual": "📸", "voice": "🎙", "auto": "🔄"}.get(s.get("source",""), "🔄")
            cur = self.output.textCursor(); cur.movePosition(cur.End)
            cur.insertHtml(
                f'<div style="background:rgba(22,32,56,0.5);padding:9px;'
                f'margin:5px 0;border-radius:5px;border-left:3px solid {fg};">'
                f'<div style="display:flex;gap:6px;margin-bottom:3px;">'
                f'<span style="background:{bg};color:{fg};font-size:8px;'
                f'font-weight:bold;padding:1px 5px;border-radius:3px;">{icon}</span>'
                f'<span style="color:#60A5FA;font-size:9px;">#{i} {src_icon} {s["ts"]} — {s["prov"]}</span>'
                f'</div>'
                f'<div style="color:#A78BFA;font-size:9px;margin:2px 0;">'
                f'{s["q"][:120]}{"…" if len(s["q"])>120 else ""}</div>'
                f'<div style="color:#CBD5E1;font-size:10px;">'
                f'{s["a"][:200]}{"…" if len(s["a"])>200 else ""}</div>'
                f'</div>'
            )
        self._set_status(f"History — {len(self._chat_history)} entries")

    def _clear(self):
        self.output.clear(); self._chunk_buf = ""
        ANSWER_CACHE.clear()
        # Release reading lock — if a question was held, fire it now
        self._read_lock_timer.stop()
        self._answer_done_t = 0.0
        if self._voice_pending:
            pending = self._voice_pending[-1]
            self._voice_pending.clear()
            QTimer.singleShot(100, lambda: self._start_query(pending, "voice"))
            return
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
        self._save_history_md()
        self._mode_clip    = False
        self._clip_running = False
        if hasattr(self, "_flush_timer"):
            self._flush_timer.stop()
        if hasattr(self, "_ctrl_tmr"):   self._ctrl_tmr.stop()
        if self._auto_worker:            self._auto_worker.stop()
        if self._voice_worker:           self._voice_worker.stop()
        if self._ptt_worker:             self._ptt_worker.stop()
        if self._worker and self._worker.isRunning(): self._worker.terminate()
        _ocr_pool.shutdown(wait=False)
        keyboard.unhook_all()
        try:
            mouse.unhook_all()
        except Exception:
            pass
        super().closeEvent(event)
        # Exit with code 1 so watchdog restarts — unless KILL button was used
        # (KILL button calls os._exit(0) directly, bypassing this handler)
        import os as _os; _os._exit(1)

    def _save_history_md(self):
        if not self._chat_history:
            return
        try:
            import os
            os.makedirs(HISTORY_DIR, exist_ok=True)
            session_date = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            filename = f"{HISTORY_DIR}/history_{session_date}.md"

            ctx = self._ctx
            lines = []

            # ── Header ───────────────────────────────────
            lines.append(f"# GhostOverlay Session — {session_date.replace('_', ' ')}\n")

            if ctx.get("name") or ctx.get("company") or ctx.get("role"):
                lines.append("## Session Info\n")
                if ctx.get("name"):    lines.append(f"- **Candidate:** {ctx['name']}")
                if ctx.get("company"): lines.append(f"- **Company:** {ctx['company']}")
                if ctx.get("role"):    lines.append(f"- **Role:** {ctx['role']}")
                lines.append(f"- **Profile:** {self._active_profile}")
                lines.append(f"- **Speak Mode:** {'ON' if self._speak_mode else 'OFF'}")
                lines.append(f"- **Projects loaded:** {len(self._projects)}")
                lines.append(f"- **Questions answered:** {len(self._chat_history)}\n")

            lines.append("---\n")

            # ── Each Q&A entry ────────────────────────────
            for i, entry in enumerate(self._chat_history, 1):
                ts     = entry.get("ts", "")
                prov   = entry.get("prov", "")
                source = entry.get("source", "")
                qtype  = entry.get("q_type", "")
                q      = entry.get("q", "").strip()
                a      = entry.get("a", "").strip()

                src_icon = {"manual": "📸", "voice": "🎙", "auto": "🔄"}.get(source, "🔄")
                type_label = QT_ICONS.get(qtype, qtype).replace("💻 ", "").replace("💡 ", "")

                lines.append(f"## Q{i} — {ts}  `{type_label}`  {src_icon} {source}")
                lines.append(f"> **Model:** {prov}\n")
                lines.append("### Question\n")
                lines.append(f"{q}\n")
                lines.append("### Answer\n")
                lines.append(f"{a}\n")
                lines.append("---\n")

            content = "\n".join(lines)

            with open(filename, "w", encoding="utf-8") as f:
                f.write(content)

            print(f"[HISTORY] Saved → {filename}")
        except Exception as exc:
            print(f"[HISTORY] Save failed: {exc}")



# ─────────────────────────────────────────────────────────
#  Entry point
# ─────────────────────────────────────────────────────────
def main():
    # Suppress HuggingFace symlink + auth warnings before any imports trigger them
    import os, warnings
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    # Suppress cuDNN 9.x "Could not load symbol cudnnGetLibConfig" console print
    os.environ.setdefault("CUDNN_LOGDEST_DBG", "NULL")
    os.environ.setdefault("CUDNN_LOGINFO_DBG", "0")
    warnings.filterwarnings("ignore", category=UserWarning, module="huggingface_hub")
    warnings.filterwarnings("ignore", message=".*flatten_parameters.*")
    warnings.filterwarnings("ignore", message=".*RNN module weights are not part.*")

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

    # Pre-warm Groq TCP/TLS connection so first request has no handshake cost
    prewarm_connections()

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
    app.setApplicationName("Runtime Broker")
    app.setApplicationDisplayName("Runtime Broker")
    # Rename the process in Task Manager so it blends in with system processes
    try:
        import ctypes as _ct
        _ct.windll.kernel32.SetConsoleTitleW("Runtime Broker")
    except Exception:
        pass
    app.setQuitOnLastWindowClosed(True)

    # Set app icon
    _icon_path = os.path.join(APP_DIR, "assets", "icon.ico")
    if os.path.exists(_icon_path):
        from PyQt5.QtGui import QIcon
        app.setWindowIcon(QIcon(_icon_path))

    overlay = GhostOverlay()
    if UI_START_MINIMIZED:
        print("  [UI] start_minimized=true — overlay hidden, use Ctrl+Shift+H to show.")
    else:
        overlay.show()

    print("  Running — Ctrl+C or [x] to quit.\n")
    sys.exit(app.exec_())


if __name__ == "__main__":
    # In-process restart loop — second layer after the watchdog.
    # Catches any unhandled exception in main() and restarts the Qt app.
    # Exit code 0 = intentional kill → break loop.
    _MAX_IN_PROCESS = 5
    _restarts = 0
    while _restarts < _MAX_IN_PROCESS:
        try:
            main()
            break   # clean sys.exit(0) — stop
        except SystemExit as e:
            if e.code == 0:
                break   # intentional kill
            _restarts += 1
            print(f"[RESTART] SystemExit({e.code}) — restarting ({_restarts}/{_MAX_IN_PROCESS})…")
            import time as _t; _t.sleep(0.3)
        except Exception as exc:
            _restarts += 1
            print(f"[RESTART] Unhandled exception: {exc} — restarting ({_restarts}/{_MAX_IN_PROCESS})…")
            import traceback; traceback.print_exc()
            import time as _t; _t.sleep(0.3)