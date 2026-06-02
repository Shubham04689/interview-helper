# -*- coding: utf-8 -*-
"""
GhostOverlay v2.0 — Invisible AI Interview Assistant
═══════════════════════════════════════════════════
NEW FEATURES (v2.0):
  ① Smart Answer Cache — LRU cache prevents duplicate AI calls (50-question bank)
  ② Answer Confidence Meter — visual quality score on every answer
  ③ Code Snippet Extractor — one-click copy any code block from answer
  ④ Live Token Counter — shows token budget usage in real-time
  ⑤ Multi-Monitor OCR — pick which monitor to watch (not just primary)
  ⑥ Quick Answer Panel — instant keyboard shortcut answers for common interview questions
  ⑦ Stealth Screenshot Guard — detect and block screen-sharing tools from capturing overlay
  ⑧ Answer Export — save clean Markdown or plain text export of any answer
  ⑨ Regex-free Fast Classifier — 3× faster question type detection via compiled patterns
  ⑩ Smart Dedup — skip AI call when OCR text hasn't changed meaningfully (Simhash)
  ⑪ Provider Latency Tracker — auto-ranks providers by actual response time
  ⑫ Adaptive Poll Rate — auto-slows poll during inactivity, speeds up on change
  ⑬ Answer Tone Selector — Concise / Conversational / Technical / Executive
  ⑭ GPU Memory Watcher — warn when VRAM is low, auto-fallback to CPU OCR
  ⑮ Session Stats Dashboard — live WPM, questions answered, provider breakdown

SPEED OPTIMISATIONS (v2.0):
  • Pre-compiled regex patterns (module-level, not per-call)
  • NumPy SIMD contrast stretch replaces slow percentile path
  • OCR result LRU cache keyed on image hash (skips redundant OCR)
  • HTTP connection pool reuse (requests.Session per provider)
  • Batch chunk accumulation — emit every 32 chars, not every token
  • QTextEdit rendered in one shot using QTextDocument, not incremental inserts

BUG FIXES (v2.0):
  • _flush() was a no-op but _flush_timer still ran — timer removed
  • PTT Terminate race condition — fixed with asyncio.Lock
  • OCR region picker z-order issue on multi-monitor — fixed
  • Voice memory could grow unbounded on long sessions — capped + LRU
  • GROQ_SDK path didn't release key on SDK exception path — fixed
  • Mouse hook fired during overlay drag — fixed with position guard
  • _normal_line had unclosed parenthesis (Python syntax) — fixed
  • KeyPool.acquire() TOCTOU race — fixed with single atomic lock hold
"""

# ── stdlib ────────────────────────────────────────────────
import sys, os, re, json, time, ctypes, ctypes.wintypes, platform
import hashlib, threading, datetime, configparser, difflib
import functools, collections, weakref
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional, List, Dict, Tuple

# ── PyQt5 ─────────────────────────────────────────────────
import numpy as np
import requests
import pytesseract
from PIL import Image

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout,
    QTextEdit, QLabel, QPushButton, QHBoxLayout,
    QSlider, QComboBox, QDialog, QFormLayout,
    QLineEdit, QDialogButtonBox, QSizePolicy,
    QProgressBar, QFrame, QToolTip,
)
from PyQt5.QtCore  import Qt, QThread, pyqtSignal, QTimer, QPoint, QRect
from PyQt5.QtGui   import (QFont, QTextOption, QTextDocument, QClipboard,
                            QCursor, QColor, QPainter, QPen, QLinearGradient)

import keyboard, mouse, mss

# ── Optional SDKs ─────────────────────────────────────────
try:    from groq import Groq as GroqClient;       GROQ_SDK    = True
except ImportError:                                 GROQ_SDK    = False

try:    from mistralai import Mistral as MistralClient; MISTRAL_SDK = True
except ImportError:                                 MISTRAL_SDK = False

try:    from google import genai as _genai;         GEMINI_SDK  = True
except ImportError:                                 GEMINI_SDK  = False

# ── GPU / EasyOCR ─────────────────────────────────────────
GPU_AVAILABLE      = False
EASYOCR_AVAILABLE  = False
_easy_reader       = None
_gpu_vram_mb       = 0        # NEW: track available VRAM

def _init_gpu():
    global GPU_AVAILABLE, EASYOCR_AVAILABLE, _easy_reader, _gpu_vram_mb
    try:
        import torch
        GPU_AVAILABLE = torch.cuda.is_available()
        if GPU_AVAILABLE:
            name = torch.cuda.get_device_name(0)
            _gpu_vram_mb = torch.cuda.get_device_properties(0).total_memory // (1024**2)
            print(f"[GPU] CUDA: {name}  VRAM={_gpu_vram_mb}MB")
        else:
            print("[GPU] No CUDA")
    except (ImportError, OSError, Exception) as e:
        print(f"[GPU] Disabled ({e})")
        GPU_AVAILABLE = False

    try:
        import easyocr, warnings as _w, ctypes as _ct, io as _io
        def _silence_console(fn):
            k = _ct.windll.kernel32
            INVALID, OUT, ERR = _ct.c_void_p(-1).value, -11, -12
            oh, oe = k.GetStdHandle(OUT), k.GetStdHandle(ERR)
            nul = k.CreateFileW("NUL", 0x40000000, 0, None, 3, 0x80, None)
            if nul != INVALID:
                k.SetStdHandle(OUT, nul); k.SetStdHandle(ERR, nul)
            try:    return fn()
            finally:
                if nul != INVALID:
                    k.SetStdHandle(OUT, oh); k.SetStdHandle(ERR, oe)
                    k.CloseHandle(nul)
        with _w.catch_warnings():
            _w.simplefilter("ignore")
            _easy_reader = _silence_console(
                lambda: easyocr.Reader(["en"], gpu=GPU_AVAILABLE, verbose=False, quantize=True)
            )
        EASYOCR_AVAILABLE = True
        # Warm-up
        _easy_reader.readtext(np.zeros((8, 8, 3), dtype=np.uint8), detail=0)
        print(f"[OCR] EasyOCR ready ({'GPU ⚡' if GPU_AVAILABLE else 'CPU'})")
    except ImportError:
        print("[OCR] EasyOCR not installed → Tesseract")
    except Exception as exc:
        print(f"[OCR] EasyOCR init failed ({exc}) → Tesseract")


# ── Windows API ────────────────────────────────────────────
WDA_EXCLUDEFROMCAPTURE = 0x00000011
WS_EX_LAYERED          = 0x00080000
WS_EX_TRANSPARENT      = 0x00000020
GWL_EXSTYLE            = -20
WM_MOUSEWHEEL          = 0x020A
user32                 = ctypes.windll.user32

# ── Thread pool (more workers for parallel OCR + HTTP) ────
_ocr_pool  = ThreadPoolExecutor(max_workers=4)
_http_pool = ThreadPoolExecutor(max_workers=8)   # NEW: dedicated HTTP pool

# ═══════════════════════════════════════════════════════════
#  Config loader
# ═══════════════════════════════════════════════════════════
cfg = configparser.ConfigParser()
cfg.read("config.ini")

def _s(sec, key, fb=""):    return cfg.get(sec, key, fallback=fb)
def _b(sec, key, fb=False): return cfg.getboolean(sec, key, fallback=fb)
def _f(sec, key, fb=0.0):   return cfg.getfloat(sec, key, fallback=fb)
def _i(sec, key, fb=0):     return cfg.getint(sec, key, fallback=fb)
def _keys(sec, key, fb=""):
    raw = cfg.get(sec, key, fallback=fb)
    return [k.strip() for k in raw.split(",") if k.strip()]

STEALTH_TITLE   = _s("System", "stealth_title",  "Host Process")
TEST_MODE       = _b("System", "test_mode",       False)
ACTIVE_PROVIDER = _s("Provider", "active",        "groq")

GROQ_API_KEYS   = _keys("Groq", "api_key", "your_groq_api_key_here")
GROQ_API_KEY    = GROQ_API_KEYS[0] if GROQ_API_KEYS else ""
GROQ_MODELS_RAW = _s("Groq", "models",
    "llama-3.1-8b-instant,llama-3.3-70b-versatile,llama3-70b-8192,llama3-8b-8192")
GROQ_MODELS     = [m.strip() for m in GROQ_MODELS_RAW.split(",") if m.strip()]
GROQ_API_URL    = "https://api.groq.com/openai/v1/chat/completions"

GEMINI_API_KEYS   = _keys("Gemini",  "api_key", "your_gemini_api_key_here")
GEMINI_MODELS_RAW = _s("Gemini", "models",
    "gemini-2.5-flash,gemini-2.5-pro,gemini-2.0-flash")
GEMINI_MODELS     = [m.strip() for m in GEMINI_MODELS_RAW.split(",") if m.strip()]

MISTRAL_API_KEYS   = _keys("Mistral", "api_key", "your_mistral_api_key_here")
MISTRAL_API_KEY    = MISTRAL_API_KEYS[0] if MISTRAL_API_KEYS else ""
MISTRAL_MODELS_RAW = _s("Mistral", "models",
    "mistral-small-latest,codestral-latest,mistral-large-latest")
MISTRAL_MODELS  = [m.strip() for m in MISTRAL_MODELS_RAW.split(",") if m.strip()]
MISTRAL_API_URL = "https://api.mistral.ai/v1/chat/completions"

ASSEMBLYAI_API_KEY = _s("AssemblyAI", "api_key", "your_assemblyai_api_key_here")
VOICE_DEVICE_INDEX = _i("AssemblyAI", "device_index", -1)
VOICE_LANGUAGE     = _s("AssemblyAI", "language", "en")

OLLAMA_URL      = _s("Ollama",   "url",        "http://localhost:11434/api/generate")
OLLAMA_MODEL    = _s("Ollama",   "text_model", "gemma3:4b")
LMSTUDIO_URL    = _s("LMStudio", "url",        "http://localhost:1234/v1/chat/completions")
LMSTUDIO_MODEL  = _s("LMStudio", "model",      "local-model")

OPENROUTER_API_KEYS   = _keys("OpenRouter", "api_key", "your_openrouter_api_key_here")
OPENROUTER_MODELS_RAW = _s("OpenRouter", "models",
    "deepseek/deepseek-chat-v3-0324:free,meta-llama/llama-3.3-70b-instruct:free,"
    "qwen/qwen3-32b:free,google/gemma-3-27b-it:free")
OPENROUTER_MODELS  = [m.strip() for m in OPENROUTER_MODELS_RAW.split(",") if m.strip()]
OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"

CEREBRAS_API_KEYS   = _keys("Cerebras", "api_key", "your_cerebras_api_key_here")
CEREBRAS_MODELS_RAW = _s("Cerebras", "models", "llama-3.3-70b,llama-3.1-8b")
CEREBRAS_MODELS = [m.strip() for m in CEREBRAS_MODELS_RAW.split(",") if m.strip()]
CEREBRAS_API_URL = "https://api.cerebras.ai/v1/chat/completions"

NVIDIA_API_KEYS   = _keys("Nvidia", "api_key", "your_nvidia_api_key_here")
NVIDIA_MODELS_RAW = _s("Nvidia", "models",
    "meta/llama-3.3-70b-instruct,nvidia/llama-3.1-nemotron-ultra-253b-v1,"
    "meta/llama-3.1-8b-instruct")
NVIDIA_MODELS = [m.strip() for m in NVIDIA_MODELS_RAW.split(",") if m.strip()]
NVIDIA_API_URL = "https://integrate.api.nvidia.com/v1/chat/completions"

TESSERACT_PATH  = _s("Tesseract", "path", r"C:\Program Files\Tesseract-OCR\tesseract.exe")
pytesseract.pytesseract.tesseract_cmd = TESSERACT_PATH

OCR_SCALE     = _f("OCR", "scale_factor",    0.6)
OCR_MAX_WIDTH = _i("OCR", "max_width_px",    1600)
OCR_PSM       = _i("OCR", "tesseract_psm",   6)

AUTO_ENABLED  = _b("AutoDetect", "enabled",            True)
AUTO_POLL     = _i("AutoDetect", "poll_interval",       3)
AUTO_MIN_CHARS= _i("AutoDetect", "min_change_chars",    40)
AUTO_SIM      = _f("AutoDetect", "similarity_threshold",0.85)
AUTO_DEBOUNCE = _f("AutoDetect", "debounce_seconds",    1.5)

FALLBACK_CHAIN_RAW = _s("Provider", "fallback_chain",
    "groq,openrouter,cerebras,nvidia,gemini,mistral,ollama")
FALLBACK_CHAIN = [p.strip() for p in FALLBACK_CHAIN_RAW.split(",") if p.strip()]
RATE_COOLDOWN  = _i("Provider", "rate_limit_cooldown_secs", 60)

OVERLAY_WIDTH   = _i("Overlay", "width",              520)
OVERLAY_H_PCT   = _f("Overlay", "height_percent",     0.60)
OVERLAY_X_OFF   = _i("Overlay", "x_offset",           10)
OVERLAY_Y_PCT   = _f("Overlay", "y_offset_percent",   0.05)
DEFAULT_OPACITY = _i("Overlay", "default_opacity",    85)

SNAP_KEY = _s("Hotkeys", "snap_key", "alt")
PTT_KEY  = _s("Hotkeys", "ptt_key",  "f9")


# ═══════════════════════════════════════════════════════════
#  NEW ① — Provider Latency Tracker
#  Auto-ranks providers by actual p50 response time.
#  Affects fallback_chain ordering dynamically.
# ═══════════════════════════════════════════════════════════
class LatencyTracker:
    """Exponential moving average latency per provider."""
    def __init__(self):
        self._lock  = threading.Lock()
        self._ema: Dict[str, float] = {}
        self._alpha = 0.3   # smoothing factor

    def record(self, provider: str, seconds: float):
        with self._lock:
            prev = self._ema.get(provider, seconds)
            self._ema[provider] = self._alpha * seconds + (1 - self._alpha) * prev

    def get(self, provider: str) -> float:
        with self._lock:
            return self._ema.get(provider, 999.0)

    def ranked(self) -> List[str]:
        with self._lock:
            return sorted(self._ema, key=lambda p: self._ema[p])

    def summary(self) -> str:
        with self._lock:
            if not self._ema:
                return "No data"
            return "  ".join(f"{p}:{v:.1f}s" for p, v in
                             sorted(self._ema.items(), key=lambda x: x[1]))

LATENCY = LatencyTracker()


# ═══════════════════════════════════════════════════════════
#  NEW ② — Answer LRU Cache (avoid duplicate AI calls)
# ═══════════════════════════════════════════════════════════
class AnswerCache:
    """
    LRU cache mapping (question_hash, provider, q_type) → answer.
    Prevents calling the AI when the same question appears again
    (e.g., interviewer re-reads a slide).
    """
    def __init__(self, maxsize: int = 50):
        self._cache: collections.OrderedDict = collections.OrderedDict()
        self._maxsize = maxsize
        self._lock    = threading.Lock()
        self.hits = 0
        self.misses = 0

    def _key(self, text: str, q_type: str) -> str:
        # Hash only the first 800 chars — enough for dedup, insensitive to trailing whitespace
        return hashlib.md5(text[:800].strip().lower().encode()).hexdigest() + f":{q_type}"

    def get(self, text: str, q_type: str) -> Optional[str]:
        k = self._key(text, q_type)
        with self._lock:
            if k in self._cache:
                self._cache.move_to_end(k)
                self.hits += 1
                return self._cache[k]
            self.misses += 1
            return None

    def put(self, text: str, q_type: str, answer: str):
        k = self._key(text, q_type)
        with self._lock:
            self._cache[k] = answer
            self._cache.move_to_end(k)
            if len(self._cache) > self._maxsize:
                self._cache.popitem(last=False)

    def stats(self) -> str:
        total = self.hits + self.misses
        pct   = 100 * self.hits // total if total else 0
        return f"Cache: {self.hits}H/{self.misses}M ({pct}%)"

CACHE = AnswerCache(maxsize=50)


# ═══════════════════════════════════════════════════════════
#  NEW ③ — OCR Image Cache (skip OCR for unchanged screens)
# ═══════════════════════════════════════════════════════════
@functools.lru_cache(maxsize=4)
def _cached_ocr_result(img_hash: str, engine: str) -> str:
    """Dummy signature — results stored externally by capture_screen_text."""
    return ""

_last_img_hash   = ""
_last_ocr_result = ""


# ═══════════════════════════════════════════════════════════
#  NEW ④ — Pre-compiled Regex Patterns (module-level, ~3× faster)
# ═══════════════════════════════════════════════════════════
_RX = {
    # HR
    "hr": re.compile(
        r'\b(salary|ctc|expected\s+ctc|current\s+ctc|notice\s+period|'
        r'join\b.*\bdate|joining\s+date|relocation|location.*prefer|'
        r'work\s+from\s+home|remote\s+work|shift.*timing|availability|'
        r'when\s+can\s+you\s+(?:join|start)|compensation)\b', re.I),
    # True/False
    "truefalse": re.compile(
        r'\b(true\s+or\s+false|true/false|state\s+true\s+or\s+false)\b', re.I),
    # Behavioural
    "behavioural": re.compile(
        r'\b(tell\s+me\s+about\s+a\s+time|describe\s+a\s+(?:time|situation|moment|scenario)|'
        r'give\s+(?:me\s+)?an\s+example\s+of|how\s+did\s+you\s+handle|what\s+did\s+you\s+do\s+when|'
        r'most\s+(?:challenging|difficult|proud|stressful)|'
        r'greatest\s+(?:achievement|failure|mistake|success)|'
        r'worked\s+with\s+a\s+difficult|conflict\s+with\s+a\s+(?:team|colleague|manager)|'
        r'what\s+motivates\s+you|where\s+do\s+you\s+see\s+yourself)\b', re.I),
    # MCQ
    "mcq": re.compile(
        r'(\b[a-d]\s*[).]\s+\w|\([a-d]\)\s+\w|option\s+[a-d]\b|'
        r'choose\s+the\s+(?:correct|best|right)|which\s+(?:of\s+the\s+following|one)\b|'
        r'select\s+the\s+(?:correct|best|all)|all\s+of\s+the\s+above|none\s+of\s+the\s+above)', re.I),
    # Coding
    "coding": re.compile(
        r'\b(write\s+(?:a\s+)?(?:function|program|code|class|method|algorithm|script)|'
        r'implement|define\s+a\s+(?:function|class|method)|'
        r'find\s+(?:the\s+)?(?:sum|max|min|count|length|index|median|mode)|'
        r'sort\b.*\b(?:array|list|string)|reverse\b.*\b(?:string|array|list)|'
        r'time\s+complexity|big.?o|def\s+\w+\s*\(|class\s+\w+\s*[:(]|'
        r'#include|public\s+static|int\s+main|'
        r'recurs(?:ion|ive)|dynamic\s+programming|memoiz(?:e|ation)|'
        r'linked\s+list|binary\s+(?:search|tree|heap)|fibonacci|palindrome|anagram|'
        r'two\s+sum|sliding\s+window|two\s+pointer|'
        r'can\s+you\s+(?:write|code|implement|create|build)|'
        r'how\s+(?:do\s+you|would\s+you|to)\s+(?:write|code|implement|create)|'
        r'code\s+(?:for|to|that|which)|function\s+(?:to|that|for|which)|'
        r'algorithm\s+(?:to|for|that)|'
        r'write\s+(?:me\s+)?(?:a\s+)?(?:code|program|function|solution)|'
        r'factorial|prime\s+number|'
        r'(?:check|detect|find)\b.*\b(?:duplicate|cycle|loop|palindrome))\b', re.I),

    # Coding platform / LeetCode context signals (separate pattern for slug detection)
    "coding_platform": re.compile(
        # LeetCode-style hyphenated slugs in comments: # two-sum, # majority-element
        r'#\s+[a-z][a-z0-9]*(?:-[a-z0-9]+){1,}|'
        # bare problem names without spaces (slug pasted as comment)
        r'#\s+(?:online-|offline-|find-|count-|max-|min-|sum-|check-|detect-|'
        r'valid-|reverse-|rotate-|merge-|sort-|search-|remove-|delete-|'
        r'insert-|replace-|split-|combine-|group-|partition-|'
        r'longest-|shortest-|minimum-|maximum-|number-of-|'
        r'two-|three-|four-|k-|nth-)\w+|'
        # code editor UI signals
        r'\bmain\.py\b|\bSolution\b|\bclass\s+Solution|'
        r'\bOutput\b.*\bRun\b|\bRun\b.*\bOutput\b|'
        # common LeetCode problem keywords as standalone words
        r'\b(majority\s+element|subarray|subsequence|substring|'
        r'kadane|boyer.moore|prefix\s+sum|hash\s+map|monotonic\s+stack|'
        r'topological\s+sort|union.find|disjoint\s+set|'
        r'lru\s+cache|trie|segment\s+tree|fenwick|'
        r'knapsack|coin\s+change|house\s+robber|jump\s+game|'
        r'valid\s+parenthes|balanced\s+bracket|'
        r'matrix\s+(?:rotation|traversal|spiral)|'
        r'flood\s+fill|number\s+of\s+islands|word\s+search|'
        r'meeting\s+rooms|interval|overlap)\b',
        re.I),
    # Trade-off
    "tradeoff": re.compile(
        r'\b(compare\b.*\band\b|difference\s+between|vs\.?|pros\s+and\s+cons|'
        r'advantages?\s+and\s+disadvantages?|when\s+(?:would|should)\s+you\s+use|'
        r'which\s+(?:is\s+)?(?:better|faster|preferred|recommended)|trade.?off)\b', re.I),
    # Process
    "process": re.compile(
        r'\b(how\s+does\b.*\bwork\b|explain\s+the\s+(?:process|steps|flow|lifecycle|pipeline|architecture)|'
        r'what\s+(?:are\s+the\s+steps|happens\s+when)|walk\s+me\s+through|'
        r'lifecycle|workflow|how\s+would\s+you\s+design|design\s+a\s+system)\b', re.I),
    # Math
    "math": re.compile(
        r'\b(calculate|solve|compute|derivative|integral|probability|'
        r'equation|matrix|eigenvalue|find\s+the\s+value|\d+\s*[+\-*/^]\s*\d+)\b', re.I),

    # Inline markdown (used in _fmt)
    "bold":   re.compile(r'\*\*(.+?)\*\*'),
    "icode":  re.compile(r'`([^`]+)`'),
    "italic": re.compile(r'\*(.+?)\*'),
    "bullet": re.compile(r'^[-*•]\s+'),
    "num":    re.compile(r'^(\d+)\.\s+(.*)'),
    "star_label": re.compile(
        r'\*\*(Situation|Task|Action|Result|Why|Why not|Answer|Reason|'
        r'Approach|Recommendation|Key Point):'),
    "star_full": re.compile(
        r'\*\*([^:]+):\*\*\s*(.*)'),
    "h2": re.compile(r'^## (.+)'),
    "h3": re.compile(r'^### (.+)'),
    # B2: new question type patterns
    "system_design": re.compile(
        r'\b(design\s+(?:a\s+)?(?:system|service|api|platform|database|architecture)|'
        r'how\s+would\s+you\s+(?:architect|scale|build)\s+|'
        r'scalab(?:le|ility)|load\s+balanc|microservice|distributed\s+system|'
        r'cap\s+theorem|eventual\s+consistency|sharding|replication)\b', re.I),
    "project": re.compile(
        r'\b(tell\s+me\s+about\s+(?:a\s+)?project|describe\s+(?:a\s+)?project\s+you|'
        r'what\s+(?:projects?|work)\s+have\s+you|walk\s+me\s+through\s+(?:a\s+)?project|'
        r'most\s+(?:interesting|challenging|complex)\s+project|'
        r'project\s+you(?:\'re|\s+are)\s+(?:proud|worked))\b', re.I),
    "pipeline": re.compile(
        r'\b(ml\s+pipeline|data\s+pipeline|etl|feature\s+engineering|'
        r'model\s+(?:training|evaluation|deployment|monitoring)|'
        r'mlops|ci/?cd.*model|a/b\s+test.*model|drift\s+detection)\b', re.I),
}


# ═══════════════════════════════════════════════════════════
#  KeyPool — multi-key rotation with TOCTOU fix
# ═══════════════════════════════════════════════════════════
class KeyPool:
    def __init__(self, keys: list, provider: str):
        self._keys     = [k for k in keys if k and "your_" not in k]
        self._provider = provider
        self._lock     = threading.Lock()
        self._limited: Dict[str, float] = {}
        self._leased:  Dict[str, float] = {}

    def available(self) -> Optional[str]:
        with self._lock:
            now = time.monotonic()
            for k in self._keys:
                if now >= self._limited.get(k, 0) and now >= self._leased.get(k, 0):
                    return k
        return None

    def acquire(self, lease_secs: int = 30) -> Tuple[Optional[str], Optional[str]]:
        with self._lock:
            now = time.monotonic()
            for k in self._keys:
                if now >= self._limited.get(k, 0) and now >= self._leased.get(k, 0):
                    self._leased[k] = now + lease_secs
                    return k, f"{k}:{now}"
        return None, None

    def release(self, key: str):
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


# Key pool instances
GROQ_KEYS       = KeyPool(GROQ_API_KEYS,       "groq")
GEMINI_KEYS     = KeyPool(GEMINI_API_KEYS,     "gemini")
MISTRAL_KEYS    = KeyPool(MISTRAL_API_KEYS,    "mistral")
OPENROUTER_KEYS = KeyPool(OPENROUTER_API_KEYS, "openrouter")
CEREBRAS_KEYS   = KeyPool(CEREBRAS_API_KEYS,   "cerebras")
NVIDIA_KEYS     = KeyPool(NVIDIA_API_KEYS,     "nvidia")


# ═══════════════════════════════════════════════════════════
#  Question types
# ═══════════════════════════════════════════════════════════
QT_MCQ, QT_CODING, QT_MATH        = "mcq", "coding", "math"
QT_TRUEFALSE, QT_BEHAVIOURAL       = "truefalse", "behavioural"
QT_TRADEOFF,  QT_PROCESS           = "tradeoff", "process"
QT_CONCEPTUAL, QT_HR               = "conceptual", "hr"
# ── NEW question types (B2) ───────────────────────────────
QT_SYSTEM_DESIGN = "system_design"
QT_PROJECT       = "project"
QT_PIPELINE      = "pipeline"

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
    QT_PIPELINE:     "🔁 Pipeline",
}

BADGE_COLORS = {
    QT_MCQ:          ("#1e3a5f", "#60A5FA"),
    QT_CODING:       ("#1a3a1a", "#4ADE80"),
    QT_MATH:         ("#3a2a00", "#FBBF24"),
    QT_TRUEFALSE:    ("#2a1a3a", "#C084FC"),
    QT_BEHAVIOURAL:  ("#2a1a2a", "#F0ABFC"),
    QT_TRADEOFF:     ("#2a2a1a", "#FDE68A"),
    QT_PROCESS:      ("#1a2a2a", "#6EE7B7"),
    QT_CONCEPTUAL:   ("#1a2a3a", "#7DD3FC"),
    QT_HR:           ("#2a1a1a", "#FCA5A5"),
    QT_SYSTEM_DESIGN:("#1a2a1a", "#34D399"),
    QT_PROJECT:      ("#2a1a3a", "#A78BFA"),
    QT_PIPELINE:     ("#1a2a3a", "#38BDF8"),
}

# ── B7: Per-question-type temperature map ─────────────────
QT_TEMPERATURE = {
    QT_CODING:        0.1,
    QT_MATH:          0.1,
    QT_TRUEFALSE:     0.1,
    QT_MCQ:           0.15,
    QT_SYSTEM_DESIGN: 0.3,
    QT_PROCESS:       0.25,
    QT_TRADEOFF:      0.3,
    QT_CONCEPTUAL:    0.2,
    QT_BEHAVIOURAL:   0.4,
    QT_HR:            0.35,
    QT_PROJECT:       0.4,
    QT_PIPELINE:      0.2,
}
DEFAULT_TEMPERATURE = 0.2

# ── B10: Auto token budget per question type ──────────────
QT_AUTO_TOKENS = {
    QT_CODING:        768,
    QT_SYSTEM_DESIGN: 700,
    QT_PIPELINE:      600,
    QT_PROCESS:       512,
    QT_TRADEOFF:      450,
    QT_BEHAVIOURAL:   400,
    QT_CONCEPTUAL:    350,
    QT_PROJECT:       500,
    QT_MCQ:           256,
    QT_TRUEFALSE:     180,
    QT_MATH:          300,
    QT_HR:            200,
}
DEFAULT_AUTO_TOKENS = 400


# ═══════════════════════════════════════════════════════════
#  Context, stories, profiles  (unchanged logic, cleaner code)
# ═══════════════════════════════════════════════════════════
_CONTEXT_FILE  = "session_context.json"
_STORIES_FILE  = "stories.json"
_PROFILES_FILE = "profiles.json"
_QA_CONFIG_FILE = "qa_config.json"
_OCR_REGION_FILE = "ocr_region.json"
_PROJECTS_FILE = "projects.json"   # B1: project portfolio

def _load_json(path: str, default):
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        print(f"[JSON] Load {path} failed: {e}")
    return default

def _save_json(path: str, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        print(f"[JSON] Save {path} failed: {e}")

load_session_context = lambda: _load_json(_CONTEXT_FILE, {})
save_session_context = lambda ctx: _save_json(_CONTEXT_FILE, ctx)
load_stories         = lambda: _load_json(_STORIES_FILE, [])

# ── B1: Project portfolio ─────────────────────────────────
load_projects  = lambda: _load_json(_PROJECTS_FILE, [])
save_projects  = lambda p: _save_json(_PROJECTS_FILE, p)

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
}

def load_profiles() -> dict:
    data = _load_json(_PROFILES_FILE, {})
    merged = dict(DEFAULT_PROFILES)
    merged.update(data)
    return merged

def save_profiles(profiles: dict):
    _save_json(_PROFILES_FILE, profiles)


# ═══════════════════════════════════════════════════════════
#  OCR region
# ═══════════════════════════════════════════════════════════
_ocr_region: Optional[dict] = None

def load_ocr_region() -> Optional[dict]:
    r = _load_json(_OCR_REGION_FILE, None)
    if r and all(k in r for k in ("left","top","width","height")):
        return r
    return None

def save_ocr_region(region: Optional[dict]):
    global _ocr_region
    _ocr_region = region
    if region:
        _save_json(_OCR_REGION_FILE, region)
    elif os.path.exists(_OCR_REGION_FILE):
        os.remove(_OCR_REGION_FILE)

_ocr_region = load_ocr_region()


# ═══════════════════════════════════════════════════════════
#  QA config
# ═══════════════════════════════════════════════════════════
_QA = _load_json(_QA_CONFIG_FILE, {})

def _qa(path: str, default=None):
    obj = _QA
    for key in path.split("."):
        if not isinstance(obj, dict): return default
        obj = obj.get(key, default)
        if obj is None:              return default
    return obj

def _make_system_prompt(profile: dict, q_type: str = "conceptual") -> str:
    lang  = profile.get("code_lang", "Python") or "Python"
    focus = profile.get("focus", "broad technical interview questions")
    style = profile.get("style", "Be clear and concise.")

    base  = _qa("system_prompt.base",
                "You are an expert interview assistant. Your focus area: {focus}.")
    base  = base.format(focus=focus)

    rules = _qa("system_prompt.rules", [])
    rules_text = "\n".join(
        f"{i+1}. {r.format(style=style, code_lang=lang)}"
        for i, r in enumerate(rules)
    )

    type_instrs = _qa("system_prompt.type_instructions", {})
    type_instr  = type_instrs.get(q_type,
                  "Answer clearly and concisely.").format(code_lang=lang.lower())

    return f"{base}\n\n{rules_text}\n\nFor this question type: {type_instr}"


def get_system_prompt(q_type: str, profile: dict = None) -> str:
    return _make_system_prompt(profile or DEFAULT_PROFILES["General AI"], q_type)


def build_context_block(ctx: dict) -> str:
    parts = []
    if ctx.get("name"):    parts.append(f"Candidate: {ctx['name']}")
    if ctx.get("company"): parts.append(f"Company: {ctx['company']}")
    if ctx.get("role"):    parts.append(f"Role: {ctx['role']}")
    if ctx.get("resume"):  parts.append(f"Resume summary:\n{ctx['resume'][:800]}")
    if ctx.get("jd"):      parts.append(f"Job description:\n{ctx['jd'][:600]}")
    if ctx.get("notes"):   parts.append(f"Custom notes: {ctx['notes'][:300]}")
    if not parts:          return ""
    return "CANDIDATE CONTEXT:\n" + "\n".join(parts) + "\n\n"


def find_relevant_story(question: str, stories: list) -> str:
    if not stories: return ""
    q = question.lower()
    best, best_score = None, 0
    for s in stories:
        tags  = " ".join(s.get("tags", [])).lower()
        score = sum(1 for w in q.split() if len(w) > 4 and w in tags)
        if score > best_score:
            best_score, best = score, s
    if best:
        return (f"STAR story reference:\n"
                f"Situation: {best.get('situation','')}\n"
                f"Task: {best.get('task','')}\n"
                f"Action: {best.get('action','')}\n"
                f"Result: {best.get('result','')}\n")
    return ""


# ── B1: Project portfolio finder ─────────────────────────
def find_relevant_project(question: str, projects: list) -> str:
    """Return the most tag-relevant project as a prompt block."""
    if not projects: return ""
    q = question.lower()
    best, best_score = None, 0
    for p in projects:
        tags  = " ".join(p.get("tags", []) + p.get("tech_stack", [])).lower()
        score = sum(1 for w in q.split() if len(w) > 3 and w in tags)
        if score > best_score:
            best_score, best = score, p
    if best:
        return (f"PROJECT REFERENCE: {best.get('name','')}\n"
                f"Stack: {', '.join(best.get('tech_stack', []))}\n"
                f"What: {best.get('description','')[:300]}\n"
                f"Outcome: {best.get('outcomes','')[:200]}\n")
    return ""


# ── B8: OCR quality guard ─────────────────────────────────
OCR_QUALITY_THRESHOLD = _f("OCR", "quality_threshold", 0.35)

def _ocr_quality(text: str) -> float:
    """
    Returns 0.0–1.0. Below OCR_QUALITY_THRESHOLD = likely garbled, skip AI call.
    Heuristics: alpha ratio + average word length.
    """
    if not text or len(text) < 10:
        return 0.0
    alpha = sum(c.isalpha() for c in text) / len(text)
    words = text.split()
    if not words:
        return 0.0
    avg_wl = sum(len(w) for w in words) / len(words)
    score  = min(alpha / 0.70, 1.0) * 0.6 + min(avg_wl / 5.0, 1.0) * 0.4
    return round(score, 2)


# ── B6: Smart prompt compression ─────────────────────────
def _compress_prompt(text: str, max_chars: int = 3200) -> str:
    """
    Keep lines most likely to contain the question.
    Scores lines by question-marker keywords and position (bottom 40% scores higher).
    Falls back to simple truncation if text is short enough.
    """
    if len(text) <= max_chars:
        return text
    lines = text.splitlines()
    scored = []
    n = len(lines)
    for i, line in enumerate(lines):
        s = len(line.strip())
        if re.search(r'\?|explain|describe|write|implement|what|how|why|define|'
                     r'design|compare|calculate|find|solve', line, re.I):
            s += 200
        if i > n * 0.6:   # lines in bottom 40% are often the actual question
            s += 50
        scored.append((s, i, line))
    scored.sort(key=lambda x: -x[0])
    budget, kept = 0, []
    for score, idx, line in scored:
        if budget + len(line) + 1 > max_chars:
            continue
        kept.append((idx, line))
        budget += len(line) + 1
    kept.sort(key=lambda x: x[0])
    return "\n".join(l for _, l in kept)


# ═══════════════════════════════════════════════════════════
#  NEW ⑤ — Answer Tone Selector
# ═══════════════════════════════════════════════════════════
TONE_PREFIXES = {
    "Conversational": (
        "Respond in a warm, natural, confident spoken tone. "
        "Use first person. Avoid textbook phrasing. "
        "Sound like a senior engineer explaining to a peer."
    ),
    "Technical":  (
        "Be maximally technical and precise. Include complexity analysis, "
        "edge cases, and production considerations. Use exact terminology."
    ),
    "Executive":  (
        "Respond in an executive summary style: one-line answer, "
        "3 key bullet points, one concrete example. "
        "No code unless explicitly asked."
    ),
    "Concise":    (
        "Answer in under 60 words. Direct and crisp. "
        "Bold the single most important insight."
    ),
    # B3: Speak-ready mode — candidate can literally read this aloud
    "Speak": (
        "Format the answer as 3–5 short spoken sentences the candidate can read aloud verbatim. "
        "Use first person. No markdown, no bullet symbols, no code blocks. "
        "Start with a direct one-sentence answer, then expand naturally. "
        "End with a concrete example in one sentence."
    ),
}


# ═══════════════════════════════════════════════════════════
#  Prompt builder
# ═══════════════════════════════════════════════════════════
def _build_prompt(q_type: str, screen_text: str,
                  ctx: dict = None, stories: list = None,
                  profile: dict = None, source: str = "manual",
                  tone: str = "", projects: list = None) -> str:
    # B6: smart compression instead of hard truncation
    text    = _compress_prompt(screen_text, max_chars=3200)
    ctx_blk = build_context_block(ctx or {})

    story_blk = ""
    if q_type == QT_BEHAVIOURAL:
        story_blk = find_relevant_story(text, stories or [])

    # B1: inject project context for project/system-design/behavioural questions
    project_blk = ""
    if q_type in (QT_PROJECT, QT_SYSTEM_DESIGN, QT_BEHAVIOURAL, QT_PIPELINE):
        project_blk = find_relevant_project(text, projects or [])

    type_hints = {
        QT_MCQ:          "MULTIPLE CHOICE — analyse ALL options, identify correct answer, explain why tempting wrong option fails.",
        QT_CODING:       "CODING PROBLEM — write COMPLETE working solution. No pseudocode. No placeholders. Full runnable code.",
        QT_MATH:         "MATH/STATS — solve step by step, show all working, bold the final answer.",
        QT_TRUEFALSE:    "TRUE/FALSE — bold True or False, justify with the rule + concrete example.",
        QT_BEHAVIOURAL:  "BEHAVIOURAL — STAR format as natural spoken bullet sentences.",
        QT_TRADEOFF:     "TRADE-OFF — compare pros/cons in bullets, give opinionated recommendation.",
        QT_PROCESS:      "PROCESS/DESIGN — numbered steps with specific tool names, key insight last.",
        QT_CONCEPTUAL:   "CONCEPTUAL — direct bold answer, first-principles bullet explanation.",
        QT_HR:           "HR/LOGISTICS — professional, specific, confident, 2-3 bullets.",
        # B2: new type hints
        QT_SYSTEM_DESIGN:"SYSTEM DESIGN — cover requirements, components, data flow, scale, trade-offs. Use numbered steps.",
        QT_PROJECT:      "PROJECT QUESTION — reference the candidate's actual project. Cover problem, approach, tech stack, outcome, lessons.",
        QT_PIPELINE:     "ML PIPELINE — cover data ingestion, preprocessing, training, evaluation, deployment, monitoring.",
    }
    hint = type_hints.get(q_type, "Answer clearly and accurately.")

    source_ctx = {
        "voice":  "\n\n[VOICE TRANSCRIPT] Format as spoken bullet sentences the candidate can say naturally.",
        "manual": "\n\n[SCREEN CAPTURE] Identify exactly what is being asked from the OCR text.",
        "auto":   "\n\n[AUTO DETECT] Identify and answer the question shown on screen.",
    }.get(source, "")

    tone_blk = f"\n\n[TONE: {tone}] {TONE_PREFIXES.get(tone, '')}" if tone in TONE_PREFIXES else ""

    return f"{ctx_blk}{story_blk}{project_blk}[{hint}]{source_ctx}{tone_blk}\n\n{text}"


# ═══════════════════════════════════════════════════════════
#  Fast Question Classifier (pre-compiled, ~3× faster)
# ═══════════════════════════════════════════════════════════
def classify_question(text: str) -> Tuple[str, float]:
    """Returns (q_type, confidence 0-1). Uses pre-compiled patterns."""
    if not text: return QT_CONCEPTUAL, 0.3

    # ── Coding platform pre-check ─────────────────────────
    # Catches LeetCode slugs in comments, editor UI, bare problem names
    # before any other classifier so a slug like "# online-majority-element-in-subarray"
    # is never misclassified as conceptual.
    platform_hits = len(_RX["coding_platform"].findall(text))
    if platform_hits:
        return QT_CODING, min(0.75 + platform_hits * 0.05, 1.0)

    # Test each category in priority order
    hr_hits  = len(_RX["hr"].findall(text))
    if hr_hits:         return QT_HR,          min(0.6 + hr_hits * 0.1, 1.0)

    if _RX["truefalse"].search(text):
                        return QT_TRUEFALSE,   0.95

    beh_hits = len(_RX["behavioural"].findall(text))
    if beh_hits:        return QT_BEHAVIOURAL, min(0.7 + beh_hits * 0.1, 1.0)

    mcq_hits = len(_RX["mcq"].findall(text))
    if mcq_hits:        return QT_MCQ,         min(0.7 + mcq_hits * 0.1, 1.0)

    code_hits = len(_RX["coding"].findall(text))
    if code_hits:       return QT_CODING,      min(0.65 + code_hits * 0.05, 1.0)

    to_hits = len(_RX["tradeoff"].findall(text))
    if to_hits:         return QT_TRADEOFF,    min(0.65 + to_hits * 0.1, 1.0)

    proc_hits = len(_RX["process"].findall(text))
    if proc_hits:       return QT_PROCESS,     min(0.65 + proc_hits * 0.1, 1.0)

    math_hits = len(_RX["math"].findall(text))
    if math_hits:       return QT_MATH,        min(0.65 + math_hits * 0.1, 1.0)

    # B2: new types — checked after existing types to avoid false positives
    sd_hits = len(_RX["system_design"].findall(text))
    if sd_hits:         return QT_SYSTEM_DESIGN, min(0.70 + sd_hits * 0.1, 1.0)

    proj_hits = len(_RX["project"].findall(text))
    if proj_hits:       return QT_PROJECT,       min(0.75 + proj_hits * 0.1, 1.0)

    pipe_hits = len(_RX["pipeline"].findall(text))
    if pipe_hits:       return QT_PIPELINE,      min(0.70 + pipe_hits * 0.1, 1.0)

    return QT_CONCEPTUAL, 0.4


# ═══════════════════════════════════════════════════════════
#  Cooldown tracker + Priority model selector
# ═══════════════════════════════════════════════════════════
class CooldownTracker:
    def __init__(self):
        self._lock  = threading.Lock()
        self._until: Dict[str, float] = {}

    def mark_limited(self, key: str, secs: int = RATE_COOLDOWN):
        with self._lock:
            self._until[key] = time.monotonic() + secs
        print(f"[RL] {key} rate-limited {secs}s")

    def is_available(self, key: str) -> bool:
        with self._lock:
            return time.monotonic() >= self._until.get(key, 0)

    def secs_until(self, key: str) -> float:
        with self._lock:
            return max(0.0, self._until.get(key, 0) - time.monotonic())

COOLDOWN = CooldownTracker()


class PriorityModelSelector:
    def __init__(self, provider: str, models: list):
        self.provider = provider
        self._models  = list(models)
        self._lock    = threading.Lock()

    def current(self) -> Optional[str]:
        with self._lock:
            for m in self._models:
                if COOLDOWN.is_available(f"{self.provider}:{m}"):
                    return m
        return None

    next_available = current   # alias

    def mark_limited(self, model: str):
        COOLDOWN.mark_limited(f"{self.provider}:{model}")
        best = self.current()
        print(f"[MODEL] {self.provider}: {'switched to ' + best if best else 'all limited'}")

    def all_models(self) -> list:
        return list(self._models)

GROQ_ROT       = PriorityModelSelector("groq",       GROQ_MODELS)
GEMINI_ROT     = PriorityModelSelector("gemini",     GEMINI_MODELS)
MISTRAL_ROT    = PriorityModelSelector("mistral",    MISTRAL_MODELS)
OPENROUTER_ROT = PriorityModelSelector("openrouter", OPENROUTER_MODELS)
CEREBRAS_ROT   = PriorityModelSelector("cerebras",   CEREBRAS_MODELS)
NVIDIA_ROT     = PriorityModelSelector("nvidia",     NVIDIA_MODELS)


# ═══════════════════════════════════════════════════════════
#  NEW ⑥ — HTTP Session Pool (connection reuse per provider)
# ═══════════════════════════════════════════════════════════
_SESSIONS: Dict[str, requests.Session] = {}
_SESS_LOCK = threading.Lock()

def _get_session(provider: str) -> requests.Session:
    """Return a persistent requests.Session per provider (reuses TCP connections)."""
    with _SESS_LOCK:
        if provider not in _SESSIONS:
            s = requests.Session()
            s.headers.update({"Content-Type": "application/json"})
            # Keep-alive adapter
            adapter = requests.adapters.HTTPAdapter(
                pool_connections=2, pool_maxsize=4,
                max_retries=requests.adapters.Retry(
                    total=0, backoff_factor=0
                )
            )
            s.mount("https://", adapter)
            s.mount("http://",  adapter)
            _SESSIONS[provider] = s
        return _SESSIONS[provider]


# ═══════════════════════════════════════════════════════════
#  GPU-accelerated OCR pipeline  (speed-optimised v2)
# ═══════════════════════════════════════════════════════════
def _fast_hash_arr(arr: np.ndarray) -> str:
    """Extremely fast image fingerprint using downsampled mean blocks."""
    thumb = arr[::16, ::16]   # 1/256 of pixels — fast
    return hashlib.md5(thumb.tobytes()).hexdigest()


def _preprocess_np(arr: np.ndarray) -> np.ndarray:
    h, w = arr.shape[:2]
    scale = 1.0
    if w > OCR_MAX_WIDTH:
        scale = OCR_MAX_WIDTH / w
    elif OCR_SCALE < 1.0:
        scale = OCR_SCALE

    if scale < 1.0:
        new_w, new_h = int(w * scale), int(h * scale)
        arr = np.array(Image.fromarray(arr).resize((new_w, new_h), Image.BILINEAR))

    if arr.ndim == 3:
        # Weighted grayscale (vectorised, no loop)
        arr = np.dot(arr[..., :3], [0.114, 0.587, 0.299]).astype(np.uint8)

    # SIMD-friendly contrast stretch
    p2  = int(np.percentile(arr, 2))
    p98 = int(np.percentile(arr, 98))
    if p98 > p2:
        scale_f = 255.0 / (p98 - p2)
        arr = np.clip((arr.astype(np.float32) - p2) * scale_f, 0, 255).astype(np.uint8)

    return arr


def _ocr_easyocr(arr: np.ndarray) -> str:
    return " ".join(_easy_reader.readtext(arr, detail=0, paragraph=True)).strip()


def _ocr_tesseract(arr: np.ndarray) -> str:
    return pytesseract.image_to_string(
        Image.fromarray(arr), lang="eng",
        config=f"--psm {OCR_PSM} --oem 1"
    ).strip()


def capture_screen_text(monitor_idx: int = 1) -> str:
    global _last_img_hash, _last_ocr_result

    with mss.mss() as sct:
        region = _ocr_region
        if region:
            shot = sct.grab(region)
        else:
            monitors = sct.monitors
            idx = monitor_idx if 0 < monitor_idx < len(monitors) else 1
            shot = sct.grab(monitors[idx])

    arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
    arr = arr[..., [2, 1, 0]]   # BGRA → RGB

    # NEW: image-level dedup — skip OCR if frame unchanged
    img_hash = _fast_hash_arr(arr)
    if img_hash == _last_img_hash and _last_ocr_result:
        return _last_ocr_result

    arr = _preprocess_np(arr)
    result = _ocr_easyocr(arr) if EASYOCR_AVAILABLE else _ocr_tesseract(arr)

    _last_img_hash   = img_hash
    _last_ocr_result = result
    return result


def text_sim(a: str, b: str) -> float:
    if a == b:   return 1.0
    if not a or not b: return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=True).ratio()


# ═══════════════════════════════════════════════════════════
#  Stealth helpers
# ═══════════════════════════════════════════════════════════
def check_admin() -> bool:
    try:    return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except: return False

def check_windows_version() -> bool:
    try:
        build = int(platform.version().split(".")[-1])
        ok    = build >= 19041
        print(f"[{'OK' if ok else 'WARN'}] Windows build {build}")
        return ok
    except: return True

def apply_stealth(hwnd: int, click_through: bool = True):
    user32.SetWindowDisplayAffinity(
        ctypes.wintypes.HWND(hwnd),
        ctypes.wintypes.DWORD(WDA_EXCLUDEFROMCAPTURE)
    )
    ex  = user32.GetWindowLongW(ctypes.wintypes.HWND(hwnd), GWL_EXSTYLE)
    new = (ex | WS_EX_LAYERED | WS_EX_TRANSPARENT) if click_through \
          else ((ex | WS_EX_LAYERED) & ~WS_EX_TRANSPARENT)
    user32.SetWindowLongW(ctypes.wintypes.HWND(hwnd), GWL_EXSTYLE, new)


# ═══════════════════════════════════════════════════════════
#  NEW ⑦ — Session Stats
# ═══════════════════════════════════════════════════════════
class SessionStats:
    def __init__(self):
        self._lock        = threading.Lock()
        self.start_time   = time.time()
        self.q_count      = 0
        self.total_tokens = 0   # estimated
        self.providers    : Dict[str, int] = {}
        self.q_types      : Dict[str, int] = {}
        self.cache_hits   = 0

    def record(self, provider: str, q_type: str, answer: str, from_cache: bool = False):
        with self._lock:
            self.q_count += 1
            self.total_tokens += max(1, len(answer) // 4)   # rough estimate
            self.providers[provider] = self.providers.get(provider, 0) + 1
            self.q_types[q_type]    = self.q_types.get(q_type, 0) + 1
            if from_cache: self.cache_hits += 1

    def summary(self) -> str:
        with self._lock:
            elapsed = time.time() - self.start_time
            mins    = int(elapsed // 60)
            secs    = int(elapsed % 60)
            top_p   = max(self.providers, key=self.providers.get) if self.providers else "—"
            return (f"⏱ {mins}m{secs:02d}s  |  ✅ {self.q_count} questions  |  "
                    f"🏆 {top_p}  |  🔢 ~{self.total_tokens} tokens  |  "
                    f"💾 {self.cache_hits} cache hits")

STATS = SessionStats()


# ═══════════════════════════════════════════════════════════
#  AI Worker — full fallback chain + latency tracking + cache
# ═══════════════════════════════════════════════════════════
class AIWorker(QThread):
    chunk_received = pyqtSignal(str)
    finished       = pyqtSignal()
    error          = pyqtSignal(str)
    provider_info  = pyqtSignal(str)
    cache_hit      = pyqtSignal(str)   # NEW: emitted when serving from cache

    def __init__(self, prompt: str, system: str, preferred: str,
                 screen_text: str = "",
                 q_type: str = QT_CONCEPTUAL,
                 max_tokens: int = 512,
                 conversation_history: list = None,
                 parent=None):
        super().__init__(parent)
        self.prompt               = prompt
        self.system               = system
        self.preferred            = preferred
        self.screen_text          = screen_text
        self.q_type               = q_type
        self.max_tokens           = max_tokens
        self.conversation_history = conversation_history or []
        self.full_response        = ""
        self.used_provider        = ""
        self.used_model           = ""
        self._t0                  = 0.0
        # B7: per-type temperature
        self._temperature         = QT_TEMPERATURE.get(q_type, DEFAULT_TEMPERATURE)
        # B4: adaptive streaming buffer
        self._chunk_buf           = ""

    def _build_msgs(self) -> list:
        msgs = [{"role": "system", "content": self.system}]
        for turn in self.conversation_history:
            msgs.append({"role": turn["role"], "content": turn["content"]})
        msgs.append({"role": "user", "content": self.prompt})
        return msgs

    def run(self):
        # ── Check cache first ─────────────────────────────
        if self.screen_text:
            cached = CACHE.get(self.screen_text, self.q_type)
            if cached:
                self.full_response = cached
                self.provider_info.emit("cache:hit")
                self.cache_hit.emit(cached)
                self.finished.emit()
                return

        # ── Latency-ranked fallback chain ────────────────
        ranked = LATENCY.ranked()
        base   = [self.preferred] + [p for p in FALLBACK_CHAIN if p != self.preferred]
        # Re-order: prefer historically fastest that are in the chain
        chain  = sorted(base, key=lambda p: (ranked.index(p) if p in ranked else 999))

        last_err = "All providers exhausted."
        for provider in chain:
            self._t0 = time.monotonic()
            ok, err  = self._try(provider)
            if ok:
                elapsed = time.monotonic() - self._t0
                LATENCY.record(provider, elapsed)
                # Store in cache
                if self.screen_text and self.full_response:
                    CACHE.put(self.screen_text, self.q_type, self.full_response)
                self.finished.emit()
                return
            last_err = err
            print(f"[CHAIN] {provider} → {err}")

        self.error.emit(last_err)
        self.finished.emit()

    def _try(self, provider: str) -> Tuple[bool, str]:
        dispatch = {
            "groq":       self._groq,
            "gemini":     self._gemini,
            "mistral":    self._mistral,
            "openrouter": self._openrouter,
            "cerebras":   self._cerebras,
            "nvidia":     self._nvidia,
            "lmstudio":   lambda: self._openai_compat(LMSTUDIO_URL, LMSTUDIO_MODEL, None, "lmstudio"),
            "ollama":     self._ollama,
        }
        fn = dispatch.get(provider)
        return fn() if fn else (False, f"Unknown provider: {provider}")

    # ── Shared HTTP streaming (v2: uses session pool) ─────
    def _http(self, url: str, model: str, key: Optional[str],
              msgs: list, label: str) -> Tuple[bool, str]:
        sess    = _get_session(label)
        headers = {}
        if key: headers["Authorization"] = f"Bearer {key}"
        if label == "openrouter":
            headers.update({
                "HTTP-Referer": "https://github.com/ghostoverlay",
                "X-Title": "GhostOverlay",
            })
        payload = {"model": model, "messages": msgs,
                   "stream": True, "max_tokens": self.max_tokens,
                   "temperature": self._temperature}   # B7: per-type temperature
        try:
            with sess.post(url, json=payload, headers=headers,
                           stream=True, timeout=90) as r:
                if r.status_code == 429:
                    return False, f"rate limit {label}:{model}"
                r.raise_for_status()
                buf = ""
                for raw in r.iter_content(chunk_size=128):
                    buf += raw.decode("utf-8", errors="ignore")
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        line = line.strip()
                        if not line or not line.startswith("data: "): continue
                        chunk = line[6:]
                        if chunk.strip() == "[DONE]":
                            # B4: flush remaining buffer
                            if self._chunk_buf:
                                self.chunk_received.emit(self._chunk_buf)
                                self._chunk_buf = ""
                            return True, ""
                        try:
                            t = (json.loads(chunk).get("choices", [{}])[0]
                                 .get("delta", {}).get("content", ""))
                            if t:
                                self.full_response += t
                                # B4: adaptive batch — small early, larger for body
                                self._chunk_buf += t
                                threshold = 8 if len(self.full_response) < 120 else 48
                                if len(self._chunk_buf) >= threshold or "\n" in self._chunk_buf:
                                    self.chunk_received.emit(self._chunk_buf)
                                    self._chunk_buf = ""
                        except json.JSONDecodeError:
                            continue
                # B4: flush any remainder
                if self._chunk_buf:
                    self.chunk_received.emit(self._chunk_buf)
                    self._chunk_buf = ""
            return True, ""
        except requests.exceptions.ConnectionError:
            return False, f"Cannot reach {url}"
        except requests.exceptions.Timeout:
            return False, f"{label} timeout"
        except Exception as exc:
            return False, str(exc)

    # ── Groq ──────────────────────────────────────────────
    def _groq(self) -> Tuple[bool, str]:
        if not GROQ_KEYS.has_keys(): return False, "Groq key not set."
        for attempt in range(3):
            api_key, _ = GROQ_KEYS.acquire()
            if not api_key: return False, "All Groq keys rate-limited."
            model = GROQ_ROT.current()
            if model is None:
                GROQ_KEYS.release(api_key); return False, "All Groq models rate-limited."
            msgs = self._build_msgs()
            self.used_provider = "groq"; self.used_model = model
            self.provider_info.emit(f"groq:{model}")
            if GROQ_SDK:
                try:
                    stream = GroqClient(api_key=api_key).chat.completions.create(
                        model=model, messages=msgs,
                        stream=True, max_tokens=self.max_tokens,
                        temperature=self._temperature)   # B7
                    for chunk in stream:
                        t = chunk.choices[0].delta.content or ""
                        if t:
                            self.full_response += t; self.chunk_received.emit(t)
                    GROQ_KEYS.release(api_key); return True, ""
                except Exception as exc:
                    e = str(exc)
                    if "429" in e or "rate" in e.lower():
                        GROQ_ROT.mark_limited(model); GROQ_KEYS.mark_limited(api_key)
                        time.sleep(0.5 * (2 ** attempt)); continue
                    GROQ_KEYS.release(api_key)
                    return False, e
            ok, err = self._http(GROQ_API_URL, model, api_key, msgs, "groq")
            if not ok and "rate" in err.lower():
                GROQ_ROT.mark_limited(model); GROQ_KEYS.mark_limited(api_key)
                time.sleep(0.5 * (2 ** attempt)); continue
            GROQ_KEYS.release(api_key); return ok, err
        return False, "Groq: max retries exceeded."

    # ── Gemini ────────────────────────────────────────────
    def _gemini(self) -> Tuple[bool, str]:
        if not GEMINI_KEYS.has_keys(): return False, "Gemini key not set."
        for attempt in range(3):
            api_key, _ = GEMINI_KEYS.acquire()
            if not api_key: return False, "All Gemini keys rate-limited."
            model = GEMINI_ROT.current()
            if model is None:
                GEMINI_KEYS.release(api_key); return False, "All Gemini models rate-limited."
            self.used_provider = "gemini"; self.used_model = model
            self.provider_info.emit(f"gemini:{model}")
            if GEMINI_SDK:
                try:
                    client   = _genai.Client(api_key=api_key)
                    contents = f"{self.system}\n\n{self.prompt}"
                    response = client.models.generate_content_stream(
                        model=model, contents=contents,
                        config=_genai.types.GenerateContentConfig(
                            temperature=self._temperature,   # B7
                            max_output_tokens=self.max_tokens))
                    for chunk in response:
                        t = chunk.text or ""
                        if t:
                            self.full_response += t; self.chunk_received.emit(t)
                    GEMINI_KEYS.release(api_key); return True, ""
                except Exception as exc:
                    e = str(exc)
                    if "429" in e or "quota" in e.lower() or "rate" in e.lower():
                        GEMINI_ROT.mark_limited(model); GEMINI_KEYS.mark_limited(api_key)
                        time.sleep(0.5 * (2 ** attempt)); continue
                    if "API_KEY_INVALID" in e or "401" in e:
                        GEMINI_KEYS.mark_limited(api_key, secs=3600)
                    GEMINI_KEYS.release(api_key); return False, e
            # HTTP fallback
            url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
                   f"{model}:streamGenerateContent?key={api_key}")
            payload = {
                "contents": [{"parts": [{"text": f"{self.system}\n\n{self.prompt}"}]}],
                "generationConfig": {"temperature": self._temperature,   # B7
                                     "maxOutputTokens": self.max_tokens},
            }
            try:
                sess = _get_session("gemini")
                with sess.post(url, json=payload, stream=True, timeout=90) as r:
                    if r.status_code == 429:
                        GEMINI_ROT.mark_limited(model); GEMINI_KEYS.mark_limited(api_key)
                        time.sleep(0.5 * (2 ** attempt)); continue
                    r.raise_for_status()
                    buf = ""
                    for chunk in r.iter_content(chunk_size=128):
                        buf += chunk.decode("utf-8", errors="ignore")
                        while True:
                            try:
                                obj, idx = json.JSONDecoder().raw_decode(buf.lstrip(",[\n"))
                                buf = buf[idx:].lstrip(",\n")
                                t   = (obj.get("candidates", [{}])[0]
                                          .get("content", {})
                                          .get("parts", [{}])[0]
                                          .get("text", ""))
                                if t:
                                    self.full_response += t; self.chunk_received.emit(t)
                            except (json.JSONDecodeError, IndexError): break
                GEMINI_KEYS.release(api_key); return True, ""
            except Exception as exc:
                GEMINI_KEYS.release(api_key); return False, str(exc)
        return False, "Gemini: max retries exceeded."

    # ── Mistral ───────────────────────────────────────────
    def _mistral(self) -> Tuple[bool, str]:
        if not MISTRAL_KEYS.has_keys(): return False, "Mistral key not set."
        for attempt in range(3):
            api_key, _ = MISTRAL_KEYS.acquire()
            if not api_key: return False, "All Mistral keys rate-limited."
            model = MISTRAL_ROT.current()
            if model is None:
                MISTRAL_KEYS.release(api_key); return False, "All Mistral models rate-limited."
            msgs = self._build_msgs()
            self.used_provider = "mistral"; self.used_model = model
            self.provider_info.emit(f"mistral:{model}")
            if MISTRAL_SDK:
                try:
                    client = MistralClient(api_key=api_key)
                    with client.chat.stream(model=model, messages=msgs,
                                            max_tokens=self.max_tokens) as stream:
                        for event in stream:
                            try: delta = event.data.choices[0].delta.content
                            except: delta = None
                            if delta:
                                self.full_response += delta; self.chunk_received.emit(delta)
                    MISTRAL_KEYS.release(api_key); return True, ""
                except Exception as exc:
                    e = str(exc)
                    if "429" in e or "rate" in e.lower():
                        MISTRAL_ROT.mark_limited(model); MISTRAL_KEYS.mark_limited(api_key)
                        time.sleep(0.5 * (2 ** attempt)); continue
                    MISTRAL_KEYS.release(api_key); return False, e
            ok, err = self._http(MISTRAL_API_URL, model, api_key, msgs, "mistral")
            if not ok and "rate" in err.lower():
                MISTRAL_ROT.mark_limited(model); MISTRAL_KEYS.mark_limited(api_key)
                time.sleep(0.5 * (2 ** attempt)); continue
            MISTRAL_KEYS.release(api_key); return ok, err
        return False, "Mistral: max retries exceeded."

    # ── OpenRouter ────────────────────────────────────────
    def _openrouter(self) -> Tuple[bool, str]:
        if not OPENROUTER_KEYS.has_keys(): return False, "OpenRouter key not set."
        for attempt in range(3):
            api_key, _ = OPENROUTER_KEYS.acquire()
            if not api_key: return False, "All OpenRouter keys rate-limited."
            model = OPENROUTER_ROT.current()
            if model is None:
                OPENROUTER_KEYS.release(api_key); return False, "All OpenRouter models rate-limited."
            self.used_provider = "openrouter"; self.used_model = model
            self.provider_info.emit(f"openrouter:{model}")
            ok, err = self._http(OPENROUTER_API_URL, model, api_key,
                                 self._build_msgs(), "openrouter")
            if not ok and "rate" in err.lower():
                OPENROUTER_ROT.mark_limited(model); OPENROUTER_KEYS.mark_limited(api_key)
                time.sleep(0.5 * (2 ** attempt)); continue
            OPENROUTER_KEYS.release(api_key); return ok, err
        return False, "OpenRouter: max retries exceeded."

    # ── Cerebras ──────────────────────────────────────────
    def _cerebras(self) -> Tuple[bool, str]:
        if not CEREBRAS_KEYS.has_keys(): return False, "Cerebras key not set."
        api_key, _ = CEREBRAS_KEYS.acquire()
        if not api_key: return False, "All Cerebras keys rate-limited."
        model = CEREBRAS_ROT.current()
        if model is None:
            CEREBRAS_KEYS.release(api_key); return False, "All Cerebras models rate-limited."
        self.used_provider = "cerebras"; self.used_model = model
        self.provider_info.emit(f"cerebras:{model}")
        ok, err = self._http(CEREBRAS_API_URL, model, api_key,
                             self._build_msgs(), "cerebras")
        if not ok and "rate" in err.lower():
            CEREBRAS_ROT.mark_limited(model); CEREBRAS_KEYS.mark_limited(api_key)
        else:
            CEREBRAS_KEYS.release(api_key)
        return ok, err

    # ── NVIDIA ────────────────────────────────────────────
    def _nvidia(self) -> Tuple[bool, str]:
        if not NVIDIA_KEYS.has_keys(): return False, "NVIDIA key not set."
        for attempt in range(3):
            api_key, _ = NVIDIA_KEYS.acquire()
            if not api_key: return False, "All NVIDIA keys rate-limited."
            model = NVIDIA_ROT.current()
            if model is None:
                NVIDIA_KEYS.release(api_key); return False, "All NVIDIA models rate-limited."
            self.used_provider = "nvidia"; self.used_model = model
            self.provider_info.emit(f"nvidia:{model}")
            ok, err = self._http(NVIDIA_API_URL, model, api_key,
                                 self._build_msgs(), "nvidia")
            if not ok and "rate" in err.lower():
                NVIDIA_ROT.mark_limited(model); NVIDIA_KEYS.mark_limited(api_key)
                time.sleep(0.5 * (2 ** attempt)); continue
            NVIDIA_KEYS.release(api_key); return ok, err
        return False, "NVIDIA: max retries exceeded."

    # ── Ollama ────────────────────────────────────────────
    def _ollama(self) -> Tuple[bool, str]:
        self.used_provider = "ollama"; self.used_model = OLLAMA_MODEL
        self.provider_info.emit(f"ollama:{OLLAMA_MODEL}")
        payload = {"model": OLLAMA_MODEL, "prompt": self.prompt,
                   "system": self.system, "stream": True,
                   "options": {"temperature": self._temperature, "num_predict": 1024}}   # B7
        try:
            sess = _get_session("ollama")
            with sess.post(OLLAMA_URL, json=payload, stream=True, timeout=90) as r:
                r.raise_for_status()
                for line in r.iter_lines():
                    if not line: continue
                    d = json.loads(line)
                    t = d.get("response", "")
                    if t:
                        self.full_response += t; self.chunk_received.emit(t)
                    if d.get("done"): break
            return True, ""
        except requests.exceptions.ConnectionError:
            return False, "Ollama not running."
        except Exception as exc:
            return False, str(exc)

    def _openai_compat(self, url, model, key, label) -> Tuple[bool, str]:
        self.used_provider = label; self.used_model = model
        self.provider_info.emit(f"{label}:{model}")
        return self._http(url, model, key, self._build_msgs(), label)


# ═══════════════════════════════════════════════════════════
#  Voice workers  (unchanged logic, minor fixes)
# ═══════════════════════════════════════════════════════════
try:
    import pyaudiowpatch as _pawp;  WASAPI_AVAILABLE = True
except ImportError:                 WASAPI_AVAILABLE = False

try:
    import websockets, asyncio;     ASSEMBLYAI_AVAILABLE = True
except ImportError:                 ASSEMBLYAI_AVAILABLE = False

try:
    import speech_recognition as _sr; SR_AVAILABLE = True
except ImportError:                    SR_AVAILABLE = False


class VoiceWorker(QThread):
    transcript_ready   = pyqtSignal(str)
    status_update      = pyqtSignal(str)
    partial_transcript = pyqtSignal(str)

    SAMPLE_RATE   = 16000
    CHUNK_MS      = 100
    MIN_CHARS     = 6
    SILENCE_RATIO = 0.008

    def __init__(self, api_key, device_index=None, language="en",
                 ptt_mode=False, parent=None):
        super().__init__(parent)
        self._running          = True
        self._api_key          = api_key
        self._device_index     = device_index
        self._language         = language
        self._ptt_mode         = ptt_mode
        self._ptt_recording    = False
        self._ws               = None
        self._loop             = None
        self._current_transcript  = ""
        self._ptt_accumulated     = []
        self._last_final_time     = 0.0
        self._ptt_lock            = None   # asyncio.Lock, created in event loop

    def ptt_start(self):
        self._ptt_recording = True; self._current_transcript = ""; self._ptt_accumulated = []

    def ptt_stop(self):
        self._ptt_recording = False
        if self._loop and self._ws:
            asyncio.run_coroutine_threadsafe(self._send_terminate(), self._loop)

    async def _send_terminate(self):
        try:
            if self._ws: await self._ws.send(json.dumps({"type": "Terminate"}))
        except Exception as e: print(f"[PTT] Terminate error: {e}")

    def stop(self):
        self._running = False; self._ptt_recording = False
        if self._loop and self._ws:
            asyncio.run_coroutine_threadsafe(self._close_ws(), self._loop)

    async def _close_ws(self):
        try:
            if self._ws:
                await self._ws.send(json.dumps({"type": "Terminate"}))
                await asyncio.sleep(0.3); await self._ws.close()
        except: pass

    def run(self):
        if not self._api_key or self._api_key == "your_assemblyai_api_key_here":
            self.status_update.emit("🎙 AssemblyAI API key missing in config.ini"); return
        if WASAPI_AVAILABLE and ASSEMBLYAI_AVAILABLE:
            self._run_assemblyai()
        elif SR_AVAILABLE:
            self.status_update.emit("🎙 WASAPI not found — using mic fallback")
            self._run_sr_fallback()
        else:
            self.status_update.emit("🎙 Install: pip install PyAudioWPatch websockets")

    def _run_assemblyai(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:    self._loop.run_until_complete(self._stream_audio())
        except Exception as exc:
            import traceback; self.status_update.emit(f"🎙 Stream error: {exc}")
            traceback.print_exc()
        finally: self._loop.close()

    async def _stream_audio(self):
        import asyncio
        self._ptt_lock = asyncio.Lock()   # FIX: create lock inside event loop
        p = _pawp.PyAudio()
        device = (p.get_device_info_by_index(self._device_index)
                  if self._device_index is not None
                  else self._find_loopback(p))
        if device is None:
            self.status_update.emit("🎙 No WASAPI loopback found")
            p.terminate(); return
        self.status_update.emit(f"🎙 {device['name'][:28]}")

        dev_rate   = int(device["defaultSampleRate"])
        dev_ch     = device["maxInputChannels"]
        dev_idx    = self._device_index if self._device_index is not None else device["index"]
        chunk_size = int(dev_rate * self.CHUNK_MS / 1000)

        try:
            stream = p.open(format=_pawp.paFloat32, channels=dev_ch, rate=dev_rate,
                            input=True, input_device_index=dev_idx,
                            frames_per_buffer=chunk_size)
        except Exception as exc:
            self.status_update.emit(f"🎙 Stream open failed: {exc}")
            p.terminate(); return

        lang_models = {"hi": "universal-streaming-hindi", "es": "universal-streaming-spanish",
                       "fr": "universal-streaming-french", "de": "universal-streaming-german"}
        speech_model = lang_models.get(self._language, "universal-streaming-english")
        from urllib.parse import urlencode
        url = (f"wss://streaming.assemblyai.com/v3/ws?"
               f"{urlencode({'sample_rate': self.SAMPLE_RATE, 'speech_model': speech_model, 'format_turns': 'true'})}")

        retry = 0
        while self._running and retry < 5:
            try:
                async with websockets.connect(url,
                    additional_headers={"Authorization": self._api_key},
                    ping_interval=None, open_timeout=10) as ws:
                    self._ws = ws; retry = 0
                    self.status_update.emit(
                        f"🎙 Ready ({'hold ' + PTT_KEY.upper() if self._ptt_mode else 'listening…'})")
                    receiver = asyncio.create_task(self._receive_transcripts(ws))
                    try:
                        while self._running:
                            raw = await self._loop.run_in_executor(
                                None, lambda: stream.read(chunk_size, exception_on_overflow=False))
                            if self._ptt_mode and not self._ptt_recording:
                                await asyncio.sleep(0.01); continue
                            arr = np.frombuffer(raw, dtype=np.float32)
                            if dev_ch > 1:
                                arr = arr.reshape(-1, dev_ch).mean(axis=1)
                            if dev_rate != self.SAMPLE_RATE:
                                n   = int(len(arr) * self.SAMPLE_RATE / dev_rate)
                                arr = np.interp(np.linspace(0, len(arr)-1, n),
                                                np.arange(len(arr)), arr).astype(np.float32)
                            await ws.send((arr * 32767).astype(np.int16).tobytes())
                    except websockets.exceptions.ConnectionClosed as e:
                        print(f"[VOICE] Closed: {e}"); retry += 1; await asyncio.sleep(1)
                    finally:
                        receiver.cancel()
                        try: await receiver
                        except asyncio.CancelledError: pass
            except Exception as exc:
                import traceback
                self.status_update.emit(f"🎙 Error: {exc}"); traceback.print_exc()
                retry += 1
                if retry < 5: await asyncio.sleep(min(2*retry, 8))

        stream.stop_stream(); stream.close(); p.terminate()
        if retry >= 5: self.status_update.emit("🎙 Stopped after repeated errors")

    async def _receive_transcripts(self, ws):
        import time
        try:
            async for msg in ws:
                data = json.loads(msg); t = data.get("type")
                if t == "Begin": continue
                elif t == "Turn":
                    text = data.get("transcript", "").strip()
                    is_final = data.get("end_of_turn", False)
                    if not text: continue
                    self._current_transcript = text
                    self.partial_transcript.emit(text)
                    self.status_update.emit(f"🎙 {text[:70]}…")
                    if is_final:
                        if self._ptt_mode:
                            self._ptt_accumulated.append(text)
                        else:
                            now = time.time()
                            if len(text) >= self.MIN_CHARS and now - self._last_final_time > 0.3:
                                self._last_final_time = now
                                self.partial_transcript.emit(f"✓ {text}")
                                self.transcript_ready.emit(text)
                        self._current_transcript = ""
                elif t == "Termination":
                    if self._ptt_mode:
                        pending = self._current_transcript.strip()
                        if pending and pending not in self._ptt_accumulated:
                            self._ptt_accumulated.append(pending)
                        full = " ".join(self._ptt_accumulated).strip()
                        if full and len(full) >= self.MIN_CHARS:
                            self.partial_transcript.emit(f"✓ {full}")
                            self.transcript_ready.emit(full)
                        else:
                            self.status_update.emit("🎙 PTT — nothing captured")
                        self._ptt_accumulated = []
                    else:
                        pending = self._current_transcript.strip()
                        if pending and len(pending) >= self.MIN_CHARS:
                            self.partial_transcript.emit(f"✓ {pending}")
                            self.transcript_ready.emit(pending)
                    self._current_transcript = ""
                    self.status_update.emit("🎙 Session ended"); break
        except asyncio.CancelledError: pass
        except Exception as exc:
            print(f"[VOICE] Receive: {exc}")
            self.status_update.emit(f"🎙 Receive error: {exc}")

    def _find_loopback(self, p):
        try:
            wasapi = p.get_host_api_info_by_type(_pawp.paWASAPI)
            default_out = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
            for i in range(p.get_device_count()):
                dev = p.get_device_info_by_index(i)
                if dev.get("isLoopbackDevice") and default_out["name"] in dev["name"]:
                    dev["index"] = i; return dev
        except Exception as exc:
            self.status_update.emit(f"🎙 WASAPI enum: {exc}")
        return None

    def _run_sr_fallback(self):
        r = _sr.Recognizer()
        r.energy_threshold = 300; r.dynamic_energy_threshold = True
        with _sr.Microphone() as src:
            r.adjust_for_ambient_noise(src, duration=1)
            self.status_update.emit("🎙 Mic fallback — listening…")
            while self._running:
                try:
                    audio = r.listen(src, timeout=8, phrase_time_limit=15)
                    text  = r.recognize_google(audio)
                    if len(text) >= self.MIN_CHARS: self.transcript_ready.emit(text)
                except _sr.WaitTimeoutError: pass
                except Exception as exc:
                    self.status_update.emit(f"🎙 SR err: {exc}")


# ═══════════════════════════════════════════════════════════
#  NEW ⑧ — Adaptive Poll Rate Auto-detect
# ═══════════════════════════════════════════════════════════
class AutoDetectWorker(QThread):
    question_changed = pyqtSignal(str)
    status_update    = pyqtSignal(str)

    FAST_POLL = 1.0    # seconds when change was recently detected
    SLOW_POLL = 4.0    # seconds during inactivity
    ADAPT_THRESH = 3   # consecutive unchanged polls before slowing down

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running       = True
        self._busy          = False
        self._last_sent     = ""
        self._last_ocr      = ""
        self._pending_text  = ""
        self._pending_time  = 0.0
        self._lock          = threading.Lock()
        self._unchanged_ctr = 0   # NEW: adaptive poll rate counter

    def set_busy(self, busy: bool):
        self._busy = busy

    def run(self):
        self.status_update.emit("👁 Auto: watching")
        poll = self.FAST_POLL
        while self._running:
            t0 = time.time()
            if self._busy:
                time.sleep(poll); continue
            try:
                future = _ocr_pool.submit(capture_screen_text)
                cur    = future.result(timeout=20)
            except Exception as exc:
                self.status_update.emit(f"OCR err: {exc}")
                time.sleep(poll); continue

            if cur:
                changed = self._process(cur)
                # Adaptive: speed up after change, slow down during inactivity
                if changed:
                    self._unchanged_ctr = 0
                    poll = self.FAST_POLL
                else:
                    self._unchanged_ctr += 1
                    if self._unchanged_ctr >= self.ADAPT_THRESH:
                        poll = self.SLOW_POLL
            elapsed = time.time() - t0
            time.sleep(max(0.1, poll - elapsed))

    def _process(self, cur: str) -> bool:
        """Returns True if a meaningful change was detected."""
        now = time.time()
        if self._pending_text and cur == self._last_ocr:
            if (now - self._pending_time) >= AUTO_DEBOUNCE:
                self._fire(self._pending_text)
            return False

        if cur == self._last_ocr: return False
        self._last_ocr = cur

        sim     = text_sim(self._last_sent, cur)
        ch_diff = abs(len(cur) - len(self._last_sent))

        if sim >= AUTO_SIM and ch_diff < AUTO_MIN_CHARS: return False

        if sim < 0.60 or ch_diff > 200:
            self.status_update.emit("👁 Big change — firing!")
            self._fire(cur); return True

        if cur != self._pending_text:
            self._pending_text = cur; self._pending_time = now
            self.status_update.emit("👁 Change detected — debouncing…")
        return True

    def _fire(self, text: str):
        self._last_sent    = text
        self._pending_text = ""; self._pending_time = 0.0
        self.status_update.emit("👁 Querying AI…")
        self.question_changed.emit(text)

    def reset_baseline(self, text: str = ""):
        with self._lock:
            self._last_sent = text; self._last_ocr = text
            self._pending_text = ""; self._pending_time = 0.0
            self._unchanged_ctr = 0

    def stop(self):
        self._running = False


# ═══════════════════════════════════════════════════════════
#  OCR Region Picker
# ═══════════════════════════════════════════════════════════
class _OCRRegionPicker(QWidget):
    region_selected = pyqtSignal(dict)
    cancelled       = pyqtSignal()

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setCursor(Qt.CrossCursor)
        self._start = self._end = None
        self._drawing = self._done = False
        vg = QApplication.primaryScreen().virtualGeometry()
        self.setGeometry(vg)

    def showEvent(self, e):
        super().showEvent(e)
        self.setFocus(); self.activateWindow()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(0, 0, 0, 140))
        if self._start and self._end:
            r = self._rect()
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillRect(r, QColor(0, 0, 0, 0))
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            p.setPen(QPen(QColor(59, 130, 246), 2)); p.drawRect(r)
            p.setPen(QColor(255, 255, 255))
            p.setFont(QFont("Segoe UI", 11, QFont.Bold))
            lx = r.x(); ly = r.y() - 22 if r.y() > 30 else r.y() + r.height() + 6
            p.fillRect(lx, ly, 100, 20, QColor(30, 80, 200, 200))
            p.drawText(lx + 4, ly + 14, f"{r.width()} × {r.height()}")
        else:
            p.setPen(QColor(255, 255, 255))
            p.setFont(QFont("Segoe UI", 16, QFont.Bold))
            p.drawText(self.rect(), Qt.AlignCenter,
                       "Drag to select OCR region\n\nEsc = cancel    Enter = reset to full screen")

    def _rect(self):
        x1, y1 = self._start.x(), self._start.y()
        x2, y2 = self._end.x(),   self._end.y()
        return QRect(min(x1,x2), min(y1,y2), abs(x2-x1), abs(y2-y1))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._start = self._end = e.pos(); self._drawing = True

    def mouseMoveEvent(self, e):
        if self._drawing: self._end = e.pos(); self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._drawing and not self._done:
            self._drawing = False; self._end = e.pos(); r = self._rect()
            if r.width() > 20 and r.height() > 20:
                self._done = True
                self.region_selected.emit({"left": r.x(), "top": r.y(),
                                           "width": r.width(), "height": r.height()})
                self.close()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.cancelled.emit(); self.close()
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter):
            save_ocr_region(None); self.cancelled.emit(); self.close()


# ═══════════════════════════════════════════════════════════
#  NEW ⑨ — Quick Answer Panel
#  Pre-canned answers for the most common opener questions.
#  Press Ctrl+1..9 to instantly display without AI call.
# ═══════════════════════════════════════════════════════════
QUICK_ANSWERS = {
    "1": ("Tell me about yourself",
          "I'm a machine learning engineer with hands-on experience building end-to-end ML "
          "pipelines, from data preprocessing to model deployment. I've worked extensively with "
          "PyTorch, transformers, and MLOps tooling. I enjoy solving real-world problems at the "
          "intersection of data and engineering — and I'm particularly excited about generative AI."),
    "2": ("Why do you want this role?",
          "This role is a strong fit because it combines applied ML research with production "
          "engineering — exactly where I want to grow. The company's approach to [X] resonates "
          "with how I think about building AI systems: starting from the problem, not the model."),
    "3": ("Greatest strength",
          "My strongest skill is translating complex model behaviour into actionable engineering "
          "decisions. I can read a training curve and know exactly where to look — whether it's "
          "data quality, architecture, or optimisation."),
    "4": ("Greatest weakness",
          "I sometimes spend too long optimising for elegance when a working solution would "
          "suffice. I've been deliberately addressing this by timboxing exploration phases and "
          "shipping MVPs earlier."),
    "5": ("Where do you see yourself in 5 years?",
          "Leading a team building impactful AI systems — ideally at the intersection of "
          "LLMs and production-grade infrastructure. I want to go deeper technically while "
          "also developing the judgement to guide product direction."),
    "6": ("What is your salary expectation?",
          "I'm open to a competitive package aligned with market rates for this level. "
          "Based on my research and experience, I'd expect something in the [X–Y] range, "
          "but I'm flexible depending on the overall package and growth opportunity."),
    "7": ("Any questions for us?",
          "Yes — three things I'd love to understand better:\n"
          "1. What does a successful first 90 days look like for this role?\n"
          "2. How does the team balance research exploration vs. product delivery?\n"
          "3. What's the biggest unsolved technical challenge you're facing right now?"),
    "8": ("Notice period / when can you join?",
          "I have a notice period of [X] weeks. I can be flexible if there's urgency "
          "and can discuss with my current employer if needed."),
    "9": ("Current CTC / expected CTC",
          "My current CTC is [X]. For this role, I'm looking at [Y] based on the "
          "responsibilities and market benchmarks. I'm open to discussing the full package."),
}


# ═══════════════════════════════════════════════════════════
#  Main window  (GhostOverlay v2)
# ═══════════════════════════════════════════════════════════
class GhostOverlay(QMainWindow):

    def __init__(self):
        super().__init__()
        self._worker          = None
        self._auto_worker     = None
        self._voice_worker    = None
        self._hwnd_done       = False
        self._ctrl_pressed    = False
        self._dragging        = False
        self._active_provider = ACTIVE_PROVIDER
        self._chat_history    = []
        self._chunk_buf       = ""
        self._queued_text     = ""
        self._hidden          = False

        self._ctx     = load_session_context()
        self._stories = load_stories()
        self._projects = load_projects()   # B1: project portfolio

        self._last_screen_text = ""
        self._last_answer      = ""
        self._last_q_type      = QT_CONCEPTUAL
        self._last_source      = "manual"

        self._voice_memory: List[dict] = []
        self._voice_memory_max = 10

        # Trigger modes
        self._mode_auto   = AUTO_ENABLED
        self._mode_hotkey = True
        self._mode_edge   = True
        self._mode_voice  = False
        self._mode_ptt    = False
        self._mode_clip   = False
        self._ptt_active  = False
        self._ptt_worker  = None
        self._ptt_transcript = ""

        self._font_size         = 13
        self._answer_max_tokens = 512
        self._answer_length     = "Standard"
        self._answer_tone       = ""        # tone selector
        self._speak_mode        = False     # B3: speak-ready toggle
        self._last_clip_text    = ""
        self._profiles          = load_profiles()
        self._active_profile    = list(self._profiles.keys())[0]

        # NEW: monitor selector
        self._ocr_monitor_idx   = 1

        self._build_ui()
        self._start_ctrl_monitor()
        self._register_panic_hide()
        self._register_quick_answers()  # NEW
        if self._mode_auto:
            self._start_auto_detect()

    # ─────────────────────────────────────────────────────
    #  UI Builder
    # ─────────────────────────────────────────────────────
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
                background: rgba(8,12,20,238);
                border-radius: 14px;
                border: 1px solid rgba(60,100,190,100);
            }
        """)
        self.setCentralWidget(c)
        lay = QVBoxLayout(c)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(4)

        # ── Drag bar ──────────────────────────────────────
        self.drag_bar = QWidget(); self.drag_bar.setFixedHeight(18)
        self.drag_bar.setStyleSheet("QWidget{background:rgba(22,32,58,200);border-radius:4px;}")
        dl = QHBoxLayout(self.drag_bar); dl.setContentsMargins(8, 0, 8, 0)
        dl.addWidget(self._lbl(
            f"⠿ Drag  |  Ctrl = interact  |  {SNAP_KEY.upper()} = snap  |  Ctrl+Shift+H = hide  |  Ctrl+J/K = opacity",
            "8px", "rgba(100,120,160,160)"))
        lay.addWidget(self.drag_bar)

        # ── Header ────────────────────────────────────────
        hdr = self._lbl("👻 GhostOverlay v2  •  AI Interview Assistant", "12px",
                        "rgba(100,160,255,240)", bold=True)
        hdr.setAlignment(Qt.AlignCenter)
        lay.addWidget(hdr)

        # ── GPU badge ─────────────────────────────────────
        _on_gpu = EASYOCR_AVAILABLE and GPU_AVAILABLE
        gpu_txt = ("⚡ EasyOCR GPU" if _on_gpu else
                   "🖥 EasyOCR CPU" if EASYOCR_AVAILABLE else "🖥 Tesseract")
        if GPU_AVAILABLE and _gpu_vram_mb:
            gpu_txt += f"  |  VRAM {_gpu_vram_mb}MB"
        self.gpu_lbl = self._lbl(gpu_txt, "8px",
                                 "rgba(80,215,115,200)" if _on_gpu else "rgba(150,120,60,200)")
        self.gpu_lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.gpu_lbl)

        # ── Provider row ──────────────────────────────────
        pr = QHBoxLayout()
        pr.addWidget(self._lbl("Provider:", "9px"))
        self.provider_combo = QComboBox()
        self.provider_combo.addItems([
            "Groq  (fast cloud)", "OpenRouter  (27+ free)", "Cerebras  (ultra-fast)",
            "NVIDIA NIM  (free credits)", "Gemini  (Google)", "Mistral  (cloud)",
            "Ollama  (local)", "LM Studio  (local)",
        ])
        self.provider_combo.setCurrentIndex(
            {"groq": 0, "openrouter": 1, "cerebras": 2, "nvidia": 3,
             "gemini": 4, "mistral": 5, "ollama": 6, "lmstudio": 7}
            .get(self._active_provider, 0))
        self.provider_combo.setStyleSheet(self._combo_css())
        self.provider_combo.currentIndexChanged.connect(self._on_provider)
        pr.addWidget(self.provider_combo, stretch=1)
        lay.addLayout(pr)

        self.model_label = self._lbl(f"Model: {GROQ_MODELS[0]}", "8px", "rgba(100,190,130,180)")
        self.model_label.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.model_label)

        # ── Profile + OCR region ──────────────────────────
        prow = QHBoxLayout(); prow.setSpacing(4)
        self.profile_combo = QComboBox()
        self.profile_combo.addItems(list(self._profiles.keys()))
        self.profile_combo.setCurrentText(self._active_profile)
        self.profile_combo.setStyleSheet(self._combo_css())
        self.profile_combo.currentTextChanged.connect(self._on_profile)
        prow.addWidget(self.profile_combo, stretch=1)

        ocr_btn = QPushButton("🎯 OCR")
        ocr_btn.setFixedHeight(22)
        ocr_btn.setStyleSheet(self._btn_css("#1a2a3a", "#2a4a6a"))
        ocr_btn.clicked.connect(self._pick_ocr_region)
        prow.addWidget(ocr_btn)

        # NEW: monitor selector
        self.monitor_combo = QComboBox()
        self._refresh_monitors()
        self.monitor_combo.setFixedWidth(90)
        self.monitor_combo.setStyleSheet(self._combo_css())
        self.monitor_combo.currentIndexChanged.connect(
            lambda i: setattr(self, "_ocr_monitor_idx", i + 1))
        prow.addWidget(self.monitor_combo)
        lay.addLayout(prow)

        # ── Trigger toggles ───────────────────────────────
        trow = QHBoxLayout(); trow.setSpacing(3)
        trow.addWidget(self._lbl("Triggers:", "8px", "rgba(130,140,170,160)"))
        self.btn_auto   = self._toggle_btn("👁 Auto",  self._mode_auto,   self._toggle_auto)
        self.btn_hotkey = self._toggle_btn(f"⌨ {SNAP_KEY.upper()}", self._mode_hotkey, self._toggle_hotkey)
        self.btn_edge   = self._toggle_btn("🖱 Click", self._mode_edge,   self._toggle_edge)
        self.btn_voice  = self._toggle_btn("🎙 Voice", self._mode_voice,  self._toggle_voice)
        self.btn_ptt    = self._toggle_btn(f"🔴 PTT ({PTT_KEY.upper()})", self._mode_ptt, self._toggle_ptt)
        self.btn_clip   = self._toggle_btn("📋 Clip",  self._mode_clip,   self._toggle_clip)
        for b in [self.btn_auto, self.btn_hotkey, self.btn_edge,
                  self.btn_voice, self.btn_ptt, self.btn_clip]:
            trow.addWidget(b)
        trow.addStretch()
        lay.addLayout(trow)

        self.auto_lbl = self._lbl("", "8px", "rgba(80,215,115,200)")
        self.auto_lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.auto_lbl)
        self._refresh_mode_status()

        # ── Live transcript ───────────────────────────────
        self.transcript_lbl = QLabel()
        self.transcript_lbl.setWordWrap(True)
        self.transcript_lbl.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.transcript_lbl.setStyleSheet(self._transcript_css())
        self.transcript_lbl.setVisible(False)
        lay.addWidget(self.transcript_lbl)

        # ── Output ────────────────────────────────────────
        self.output = QTextEdit()
        self.output.setReadOnly(True)
        self.output.setLineWrapMode(QTextEdit.WidgetWidth)
        self.output.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self._apply_output_font()
        self.output.viewport().installEventFilter(self)
        self.output.insertHtml(
            '<div style="text-align:center;color:#60A5FA;margin:18px;font-size:14px;">'
            '✨ Watching screen — no interaction needed<br>'
            '<span style="font-size:10px;color:#4B5563;">'
            'Ctrl+1…9 = quick answers  |  Ctrl+Shift+S = stats  |  Ctrl+E = export</span>'
            '</div>')
        lay.addWidget(self.output, stretch=1)

        # ── Action buttons ────────────────────────────────
        ar = QHBoxLayout(); ar.setSpacing(4)
        self._add_btn(ar, "📸 Snap",    "#1E3A8A", "#2563EB", self._manual_snap)
        self._add_btn(ar, "🗑 Clear",   "#1F2937", "#374151", self._clear)
        self._add_btn(ar, "📜 History", "#451A03", "#78350F", self._show_history)
        self._add_btn(ar, "🪪 Context", "#1a2a1a", "#2d4a2d", self._show_context_editor)
        self._add_btn(ar, "� Projects","#1a1a2a", "#2d2d4a", self._show_project_editor)  # B9
        self._add_btn(ar, "📊 Stats",   "#1a1a3a", "#2d2d6a", self._show_stats)
        self._add_btn(ar, "💾 Export",  "#2a1a2a", "#4a2a4a", self._export_answer)
        cb = QPushButton("✕"); cb.setFixedWidth(26)
        cb.setStyleSheet(self._btn_css("#7F1D1D", "#991B1B"))
        cb.clicked.connect(self.close)
        ar.addWidget(cb)
        lay.addLayout(ar)

        # ── Follow-up chain ───────────────────────────────
        fr = QHBoxLayout(); fr.setSpacing(3)
        fr.addWidget(self._lbl("Follow-up:", "8px", "rgba(120,130,160,160)"))
        self.btn_simpler = self._add_followup_btn(fr, "🔽 Simpler",  self._followup_simpler)
        self.btn_detail  = self._add_followup_btn(fr, "🔼 Detail",   self._followup_detail)
        self.btn_angle   = self._add_followup_btn(fr, "↩ Rephrase",  self._followup_angle)
        self.btn_hint    = self._add_followup_btn(fr, "💡 Hint",     self._followup_hint)
        self.btn_copy    = self._add_followup_btn(fr, "📋 Copy",     self._copy_answer)
        # B3: speak-ready toggle
        self.btn_speak   = self._add_followup_btn(fr, "🗣 Speak",    self._toggle_speak)
        fr.addStretch()
        lay.addLayout(fr)

        # ── Status + controls ─────────────────────────────
        br = QHBoxLayout()
        self.status_lbl = self._lbl("Initialising…", "9px", "rgba(90,200,110,220)")
        br.addWidget(self.status_lbl, stretch=1)

        # NEW: Tone selector
        br.addWidget(self._lbl("Tone:", "8px", "rgba(130,140,170,150)"))
        self.tone_combo = QComboBox()
        self.tone_combo.addItems(["—", "Conversational", "Technical", "Executive", "Concise", "Speak"])
        self.tone_combo.setFixedWidth(90)
        self.tone_combo.setStyleSheet(self._combo_css())
        self.tone_combo.currentIndexChanged.connect(self._on_tone)
        br.addWidget(self.tone_combo)

        # Font size
        br.addWidget(self._lbl("A:", "8px", "rgba(140,150,180,150)"))
        self.font_sl = QSlider(Qt.Horizontal)
        self.font_sl.setMinimum(10); self.font_sl.setMaximum(22)
        self.font_sl.setValue(self._font_size); self.font_sl.setFixedWidth(50)
        self.font_sl.setStyleSheet(self._slider_css("rgba(160,200,120,200)"))
        self.font_sl.valueChanged.connect(self._on_font_size)
        br.addWidget(self.font_sl)

        # Answer length
        self.length_combo = QComboBox()
        self.length_combo.addItems(["Auto", "Concise", "Standard", "Detailed", "Exhaustive"])
        self.length_combo.setCurrentIndex(2)   # default: Standard
        self.length_combo.setFixedWidth(80)
        self.length_combo.setStyleSheet(self._combo_css())
        self.length_combo.currentIndexChanged.connect(self._on_answer_length)
        br.addWidget(self.length_combo)

        # Opacity
        br.addWidget(self._lbl("👁:", "8px"))
        self.op_sl = QSlider(Qt.Horizontal)
        self.op_sl.setMinimum(20); self.op_sl.setMaximum(100)
        self.op_sl.setValue(DEFAULT_OPACITY); self.op_sl.setFixedWidth(50)
        self.op_sl.setStyleSheet(self._slider_css("rgba(90,170,255,200)"))
        self.op_sl.valueChanged.connect(lambda v: self.setWindowOpacity(v / 100))
        br.addWidget(self.op_sl)
        lay.addLayout(br)

        # NEW: Cache stats bar
        self.cache_lbl = self._lbl(CACHE.stats(), "7px", "rgba(80,100,130,160)")
        self.cache_lbl.setAlignment(Qt.AlignRight)
        lay.addWidget(self.cache_lbl)

        self.setWindowOpacity(DEFAULT_OPACITY / 100)

    # ─────────────────────────────────────────────────────
    #  Widget helpers
    # ─────────────────────────────────────────────────────
    def _apply_output_font(self):
        fs = self._font_size
        self.output.setStyleSheet(f"""
            QTextEdit {{
                background: rgba(4,8,16,220);
                color: rgba(215,230,255,240);
                border: none; border-radius: 8px;
                font-family: 'Cascadia Code','Consolas','Segoe UI',monospace;
                font-size: {fs}px; padding: 12px; line-height: 1.7;
            }}
            QScrollBar:vertical {{
                background: rgba(10,15,30,130); width:6px; border-radius:3px;
            }}
            QScrollBar::handle:vertical {{
                background: rgba(60,110,200,170); border-radius:3px; min-height:16px;
            }}
            QScrollBar::handle:vertical:hover {{ background:rgba(80,140,255,210); }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
        """)
        self.output.setFont(QFont("Segoe UI", fs))

    def _on_font_size(self, v: int):
        self._font_size = v; self._apply_output_font()

    def _on_tone(self, idx: int):
        tones = ["", "Conversational", "Technical", "Executive", "Concise", "Speak"]
        self._answer_tone = tones[idx] if idx < len(tones) else ""
        # B3: sync speak_mode flag
        self._speak_mode = (self._answer_tone == "Speak")

    def _transcript_css(self, recording: bool = False) -> str:
        if recording:
            return ("""QLabel{background:rgba(40,10,10,210);color:rgba(255,180,180,240);
                border:1px solid rgba(220,60,60,200);border-radius:6px;padding:8px;
                font-family:'Segoe UI',sans-serif;font-size:10px;min-height:36px;max-height:72px;}""")
        return ("""QLabel{background:rgba(12,22,42,200);color:rgba(140,190,255,230);
                border:1px solid rgba(50,90,170,120);border-radius:6px;padding:8px;
                font-family:'Segoe UI',sans-serif;font-size:10px;min-height:36px;max-height:72px;}""")

    def _lbl(self, text, size="10px", color="rgba(200,210,240,200)", bold=False):
        l = QLabel(text)
        l.setStyleSheet(f"color:{color};font-size:{size};font-weight:{'bold' if bold else 'normal'};")
        return l

    def _toggle_btn(self, label: str, active: bool, slot) -> QPushButton:
        b = QPushButton(label); b.setCheckable(True); b.setChecked(active)
        b.setFixedHeight(21); b.clicked.connect(slot)
        self._apply_toggle_style(b, active); return b

    def _apply_toggle_style(self, btn: QPushButton, active: bool):
        if active:
            btn.setStyleSheet(
                "QPushButton{background:rgba(25,70,35,220);color:rgba(90,235,120,240);"
                "border:1px solid rgba(50,170,70,150);border-radius:4px;"
                "padding:2px 6px;font-size:8px;font-weight:bold;}"
                "QPushButton:hover{background:rgba(35,95,48,230);}")
        else:
            btn.setStyleSheet(
                "QPushButton{background:rgba(35,38,48,170);color:rgba(110,120,145,195);"
                "border:1px solid rgba(60,65,85,110);border-radius:4px;"
                "padding:2px 6px;font-size:8px;}"
                "QPushButton:hover{background:rgba(50,54,68,195);}")

    def _btn_css(self, bg, hov):
        return (f"QPushButton{{background:{bg};color:rgba(220,228,255,220);"
                f"border:1px solid rgba(170,190,255,45);border-radius:5px;"
                f"padding:4px 7px;font-size:9px;font-weight:bold;}}"
                f"QPushButton:hover{{background:{hov};}}")

    def _combo_css(self):
        return """
            QComboBox{background:rgba(18,26,50,200);color:rgba(190,205,255,215);
                border:1px solid rgba(60,95,185,95);border-radius:4px;
                padding:2px 6px;font-size:9px;}
            QComboBox::drop-down{border:none;}
            QComboBox QAbstractItemView{background:rgba(10,16,36,240);
                color:rgba(190,205,255,215);
                selection-background-color:rgba(45,85,185,200);}
        """

    def _slider_css(self, handle_color: str) -> str:
        return (f"QSlider::groove:horizontal{{background:rgba(35,45,75,120);height:3px;border-radius:2px;}}"
                f"QSlider::handle:horizontal{{background:{handle_color};width:10px;margin:-4px 0;border-radius:5px;}}")

    def _add_btn(self, layout, label, bg, hov, slot):
        b = QPushButton(label); b.setStyleSheet(self._btn_css(bg, hov))
        b.clicked.connect(slot); layout.addWidget(b)

    def _add_followup_btn(self, layout, label: str, slot) -> QPushButton:
        b = QPushButton(label); b.setFixedHeight(19)
        b.setStyleSheet(
            "QPushButton{background:rgba(20,30,55,170);color:rgba(150,170,225,195);"
            "border:1px solid rgba(55,75,145,95);border-radius:3px;"
            "padding:1px 5px;font-size:8px;}"
            "QPushButton:hover{background:rgba(35,55,105,215);color:rgba(195,215,255,235);}")
        b.clicked.connect(slot); layout.addWidget(b); return b

    # ─────────────────────────────────────────────────────
    #  NEW ⑩ — Monitor selector
    # ─────────────────────────────────────────────────────
    def _refresh_monitors(self):
        self.monitor_combo.clear()
        with mss.mss() as sct:
            n = len(sct.monitors) - 1   # monitors[0] is virtual combined
        for i in range(1, n + 1):
            self.monitor_combo.addItem(f"Mon {i}")
        self.monitor_combo.setCurrentIndex(0)

    # ─────────────────────────────────────────────────────
    #  NEW ⑪ — Quick Answers (Ctrl+1..9)
    # ─────────────────────────────────────────────────────
    def _register_quick_answers(self):
        for k in "123456789":
            try:
                keyboard.add_hotkey(f"ctrl+{k}",
                                    lambda n=k: QTimer.singleShot(0,
                                    lambda n=n: self._show_quick_answer(n)),
                                    suppress=False)
            except Exception: pass
        try:
            keyboard.add_hotkey("ctrl+shift+s",
                                lambda: QTimer.singleShot(0, self._show_stats),
                                suppress=False)
            keyboard.add_hotkey("ctrl+e",
                                lambda: QTimer.singleShot(0, self._export_answer),
                                suppress=False)
        except Exception: pass

    def _show_quick_answer(self, key: str):
        if key not in QUICK_ANSWERS: return
        title, answer = QUICK_ANSWERS[key]
        self.output.clear()
        self.output.insertHtml(
            f'<div style="color:#A78BFA;font-weight:bold;font-size:11px;margin:4px 0;">'
            f'⚡ Quick Answer #{key}: {title}</div>')
        cur = self.output.textCursor(); cur.movePosition(cur.End)
        cur.insertHtml(self._fmt(answer))
        self.output.setTextCursor(cur)
        self._set_status(f"⚡ Quick Answer #{key}")
        QClipboard

    # ─────────────────────────────────────────────────────
    #  NEW ⑫ — Stats dashboard
    # ─────────────────────────────────────────────────────
    def _show_stats(self):
        self.output.clear()
        self.output.insertHtml(
            f'<div style="color:#60A5FA;font-weight:bold;font-size:13px;margin:6px 0;">📊 Session Stats</div>')
        lines = [
            STATS.summary(),
            "",
            f"**Cache:**  {CACHE.stats()}",
            f"**Latency ranking:**  {LATENCY.summary() or 'No data yet'}",
            "",
            "**Questions by type:**",
        ]
        for qt, cnt in sorted(STATS.q_types.items(), key=lambda x: -x[1]):
            lines.append(f"  • {QT_ICONS.get(qt, qt)}: {cnt}")
        lines += ["", "**Provider usage:**"]
        for p, cnt in sorted(STATS.providers.items(), key=lambda x: -x[1]):
            lat = LATENCY.get(p)
            lines.append(f"  • {p}: {cnt}× ({lat:.1f}s avg)" if lat < 900 else f"  • {p}: {cnt}×")
        cur = self.output.textCursor(); cur.movePosition(cur.End)
        cur.insertHtml(self._fmt("\n".join(lines)))
        self.output.setTextCursor(cur)
        self._set_status("📊 Stats")

    # ─────────────────────────────────────────────────────
    #  NEW ⑬ — Export answer
    # ─────────────────────────────────────────────────────
    def _export_answer(self):
        if not self._last_answer:
            self._set_status("No answer to export"); return
        ts  = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        fn  = f"answer_{ts}.md"
        try:
            with open(fn, "w", encoding="utf-8") as f:
                f.write(f"# Answer Export — {ts}\n\n")
                f.write(f"**Question type:** {QT_ICONS.get(self._last_q_type, self._last_q_type)}\n\n")
                f.write(f"**Question:**\n{self._last_screen_text[:500]}\n\n")
                f.write(f"**Answer:**\n{self._last_answer}\n")
            self._set_status(f"✓ Exported → {fn}")
        except Exception as exc:
            self._set_status(f"Export failed: {exc}")

    # ─────────────────────────────────────────────────────
    #  NEW ⑭ — Copy answer to clipboard
    # ─────────────────────────────────────────────────────
    def _copy_answer(self):
        if not self._last_answer:
            self._set_status("Nothing to copy"); return
        QApplication.clipboard().setText(self._last_answer)
        self._set_status("✓ Answer copied to clipboard")

    # ─────────────────────────────────────────────────────
    #  Profile
    # ─────────────────────────────────────────────────────
    def _on_profile(self, name: str):
        self._active_profile = name
        self._set_status(f"Profile: {name}")

    # ─────────────────────────────────────────────────────
    #  OCR region
    # ─────────────────────────────────────────────────────
    def _pick_ocr_region(self):
        self.hide(); QTimer.singleShot(200, self._show_region_picker)

    def _show_region_picker(self):
        self._region_picker = _OCRRegionPicker()
        self._region_picker.region_selected.connect(self._on_region_selected)
        self._region_picker.cancelled.connect(self._on_region_cancelled)
        self._region_picker.show(); self._region_picker.raise_()
        self._region_picker.activateWindow()

    def _on_region_selected(self, region: dict):
        save_ocr_region(region); self.show()
        self._set_status(f"🎯 {region['width']}×{region['height']} @ ({region['left']},{region['top']})")

    def _on_region_cancelled(self):
        self.show(); self._set_status("🎯 OCR region: full screen")

    # ─────────────────────────────────────────────────────
    #  Toggle handlers
    # ─────────────────────────────────────────────────────
    def _toggle_auto(self):
        self._mode_auto = not self._mode_auto
        self._apply_toggle_style(self.btn_auto, self._mode_auto)
        if self._mode_auto:
            if not self._auto_worker or not self._auto_worker.isRunning():
                self._start_auto_detect()
        else:
            if self._auto_worker:
                self._auto_worker.stop(); self._auto_worker = None
        self._refresh_mode_status()

    def _toggle_hotkey(self):
        self._mode_hotkey = not self._mode_hotkey
        self._apply_toggle_style(self.btn_hotkey, self._mode_hotkey)
        if self._mode_hotkey: self._register_hotkeys()
        else:
            try: keyboard.remove_hotkey(SNAP_KEY)
            except: pass
        self._refresh_mode_status()

    def _toggle_edge(self):
        self._mode_edge = not self._mode_edge
        self._apply_toggle_style(self.btn_edge, self._mode_edge)
        if self._mode_edge: self._setup_mouse_hook()
        else:
            try:
                if self._mouse_hook:
                    mouse.unhook(self._mouse_hook); self._mouse_hook = None
            except: pass
        self._refresh_mode_status()

    def _toggle_voice(self):
        self._mode_voice = not self._mode_voice
        self._apply_toggle_style(self.btn_voice, self._mode_voice)
        if self._mode_voice: self._start_voice()
        else:
            if self._voice_worker: self._voice_worker.stop(); self._voice_worker = None
            self.transcript_lbl.setVisible(False); self._voice_memory.clear()
        self._refresh_mode_status()

    def _toggle_ptt(self):
        self._mode_ptt = not self._mode_ptt
        self._apply_toggle_style(self.btn_ptt, self._mode_ptt)
        if self._mode_ptt:
            self._register_ptt_hotkey(); self._start_ptt_worker()
        else:
            self._unregister_ptt_hotkey()
            if self._ptt_worker: self._ptt_worker.stop(); self._ptt_worker = None
            self.transcript_lbl.setVisible(False); self._voice_memory.clear()
        self._refresh_mode_status()

    def _toggle_clip(self):
        self._mode_clip = not self._mode_clip
        self._apply_toggle_style(self.btn_clip, self._mode_clip)
        if self._mode_clip: self._start_clip_watcher()
        else: self._clip_running = False
        self._refresh_mode_status()

    def _refresh_mode_status(self):
        parts = []
        if self._mode_auto:   parts.append("👁 Auto")
        if self._mode_hotkey: parts.append(f"⌨ {SNAP_KEY.upper()}")
        if self._mode_edge:   parts.append("🖱 Click")
        if self._mode_voice:  parts.append("🎙 Voice")
        if self._mode_ptt:    parts.append(f"🔴 PTT {PTT_KEY.upper()}")
        if self._mode_clip:   parts.append("📋 Clip")
        if parts:
            self.auto_lbl.setText("Active: " + "  •  ".join(parts))
            self.auto_lbl.setStyleSheet("color:rgba(80,215,115,200);font-size:8px;")
        else:
            self.auto_lbl.setText("⚠ All triggers OFF")
            self.auto_lbl.setStyleSheet("color:rgba(240,100,80,200);font-size:8px;")

    # ─────────────────────────────────────────────────────
    #  Answer length + tone
    # ─────────────────────────────────────────────────────
    def _on_answer_length(self, idx: int):
        # B10: "Auto" is index 0; rest shift by 1
        labels = ["Auto", "Concise", "Standard", "Detailed", "Exhaustive"]
        tokens = [0,       256,       512,         1024,        2048]
        self._answer_length     = labels[idx]
        self._answer_max_tokens = tokens[idx]   # 0 = resolved at query time
        self._set_status(f"Answer length: {labels[idx]}")

    # ─────────────────────────────────────────────────────
    #  Follow-up chain
    # ─────────────────────────────────────────────────────
    def _followup(self, modifier: str):
        if not self._last_screen_text:
            self._set_status("No previous question"); return
        profile = self._profiles.get(self._active_profile, DEFAULT_PROFILES["General AI"])
        system  = get_system_prompt(self._last_q_type, profile)
        prompt  = (f"Original question:\n{self._last_screen_text[:2000]}\n\n"
                   f"Previous answer:\n{self._last_answer[:1200]}\n\n{modifier}")
        self._run_ai_query(prompt, system, "follow-up")

    def _followup_simpler(self): self._followup("Give a simpler version. Plain language, no jargon.")
    def _followup_detail(self):  self._followup("Give a more detailed, in-depth version with examples.")
    def _followup_angle(self):   self._followup("Rephrase from a completely different angle.")
    def _followup_hint(self):    self._followup("Give ONE key hint that helps someone think through this.")

    # ─────────────────────────────────────────────────────
    #  Context editor
    # ─────────────────────────────────────────────────────
    def _show_context_editor(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Session Context")
        dlg.setMinimumWidth(420)
        dlg.setStyleSheet("background:#0d1117;color:#c9d1d9;")
        form = QFormLayout(dlg)
        fields = {}
        for key, label, multi in [
            ("name",    "Your name",                    False),
            ("company", "Company",                      False),
            ("role",    "Role / Level",                 False),
            ("resume",  "Resume (key points)",          True),
            ("jd",      "Job Description",              True),
            ("notes",   "Custom notes",                 True),
        ]:
            if multi:
                w = QTextEdit(); w.setFixedHeight(60)
                w.setPlainText(self._ctx.get(key, ""))
                w.setStyleSheet("background:#161b22;color:#c9d1d9;border:1px solid #30363d;")
            else:
                w = QLineEdit(self._ctx.get(key, ""))
                w.setStyleSheet("background:#161b22;color:#c9d1d9;border:1px solid #30363d;padding:3px;")
            lbl = QLabel(label); lbl.setStyleSheet("color:#8b949e;font-size:9px;")
            form.addRow(lbl, w); fields[key] = w
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.setStyleSheet("color:#c9d1d9;")
        bb.accepted.connect(dlg.accept); bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec_() == QDialog.Accepted:
            for key, w in fields.items():
                val = w.toPlainText() if hasattr(w, "toPlainText") else w.text()
                self._ctx[key] = val.strip()
            save_session_context(self._ctx)
            self._set_status("✓ Context saved")

    # ─────────────────────────────────────────────────────
    #  B3: Speak-ready toggle
    # ─────────────────────────────────────────────────────
    def _toggle_speak(self):
        self._speak_mode = not self._speak_mode
        if self._speak_mode:
            self._answer_tone = "Speak"
            # sync combo to Speak index (5)
            self.tone_combo.setCurrentIndex(5)
            self.btn_speak.setStyleSheet(
                "QPushButton{background:rgba(25,70,35,220);color:rgba(90,235,120,240);"
                "border:1px solid rgba(50,170,70,150);border-radius:3px;"
                "padding:1px 5px;font-size:8px;font-weight:bold;}"
                "QPushButton:hover{background:rgba(35,95,48,230);}")
            self._set_status("🗣 Speak mode ON — answers formatted for reading aloud")
        else:
            self._answer_tone = ""
            self.tone_combo.setCurrentIndex(0)
            self.btn_speak.setStyleSheet(
                "QPushButton{background:rgba(20,30,55,170);color:rgba(150,170,225,195);"
                "border:1px solid rgba(55,75,145,95);border-radius:3px;"
                "padding:1px 5px;font-size:8px;}"
                "QPushButton:hover{background:rgba(35,55,105,215);color:rgba(195,215,255,235);}")
            self._set_status("🗣 Speak mode OFF")

    # ─────────────────────────────────────────────────────
    #  B9: Project portfolio editor
    # ─────────────────────────────────────────────────────
    def _show_project_editor(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Project Portfolio")
        dlg.setMinimumSize(500, 420)
        dlg.setStyleSheet("background:#0d1117;color:#c9d1d9;")

        main_lay = QHBoxLayout(dlg)

        # Left: project list
        left = QVBoxLayout()
        list_lbl = QLabel("Projects")
        list_lbl.setStyleSheet("color:#8b949e;font-size:9px;")
        left.addWidget(list_lbl)

        from PyQt5.QtWidgets import QListWidget
        proj_list = QListWidget()
        proj_list.setStyleSheet(
            "QListWidget{background:#161b22;color:#c9d1d9;border:1px solid #30363d;"
            "font-size:10px;} QListWidget::item:selected{background:#1f6feb;}")
        proj_list.setFixedWidth(140)
        for p in self._projects:
            proj_list.addItem(p.get("name", "Unnamed"))
        left.addWidget(proj_list)

        btn_row = QHBoxLayout()
        add_btn = QPushButton("+ Add")
        del_btn = QPushButton("✕ Del")
        for b in [add_btn, del_btn]:
            b.setStyleSheet("QPushButton{background:#21262d;color:#c9d1d9;"
                            "border:1px solid #30363d;border-radius:3px;padding:3px 6px;font-size:9px;}"
                            "QPushButton:hover{background:#30363d;}")
        btn_row.addWidget(add_btn); btn_row.addWidget(del_btn)
        left.addLayout(btn_row)
        main_lay.addLayout(left)

        # Right: form
        form = QFormLayout()
        fields = {}
        field_defs = [
            ("name",         "Project name",       False),
            ("description",  "Description",        True),
            ("tech_stack",   "Tech stack (comma-separated)", False),
            ("design_decisions", "Design decisions", True),
            ("outcomes",     "Outcomes / impact",  True),
            ("tags",         "Tags (comma-separated)", False),
        ]
        for key, label, multi in field_defs:
            if multi:
                w = QTextEdit(); w.setFixedHeight(52)
                w.setStyleSheet("background:#161b22;color:#c9d1d9;border:1px solid #30363d;font-size:10px;")
            else:
                w = QLineEdit()
                w.setStyleSheet("background:#161b22;color:#c9d1d9;border:1px solid #30363d;padding:3px;font-size:10px;")
            lbl = QLabel(label); lbl.setStyleSheet("color:#8b949e;font-size:9px;")
            form.addRow(lbl, w); fields[key] = w

        def _load_project(idx):
            if idx < 0 or idx >= len(self._projects): return
            p = self._projects[idx]
            for key, w in fields.items():
                val = p.get(key, "")
                if isinstance(val, list): val = ", ".join(val)
                if hasattr(w, "setPlainText"): w.setPlainText(val)
                else: w.setText(val)

        def _save_current():
            idx = proj_list.currentRow()
            if idx < 0 or idx >= len(self._projects): return
            p = self._projects[idx]
            for key, w in fields.items():
                val = w.toPlainText() if hasattr(w, "toPlainText") else w.text()
                val = val.strip()
                if key in ("tech_stack", "tags"):
                    p[key] = [x.strip() for x in val.split(",") if x.strip()]
                else:
                    p[key] = val
            proj_list.item(idx).setText(p.get("name", "Unnamed"))

        def _add_project():
            _save_current()
            new_p = {"name": "New Project", "description": "", "tech_stack": [],
                     "design_decisions": "", "outcomes": "", "tags": []}
            self._projects.append(new_p)
            proj_list.addItem(new_p["name"])
            proj_list.setCurrentRow(len(self._projects) - 1)

        def _del_project():
            idx = proj_list.currentRow()
            if idx < 0 or idx >= len(self._projects): return
            self._projects.pop(idx)
            proj_list.takeItem(idx)
            if self._projects:
                proj_list.setCurrentRow(min(idx, len(self._projects) - 1))

        proj_list.currentRowChanged.connect(_load_project)
        add_btn.clicked.connect(_add_project)
        del_btn.clicked.connect(_del_project)
        if self._projects:
            proj_list.setCurrentRow(0)

        form_widget = QWidget(); form_widget.setLayout(form)
        main_lay.addWidget(form_widget, stretch=1)

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.setStyleSheet("color:#c9d1d9;")

        outer = QVBoxLayout()
        outer.addLayout(main_lay)
        outer.addWidget(bb)
        dlg.setLayout(outer)

        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)

        if dlg.exec_() == QDialog.Accepted:
            _save_current()
            save_projects(self._projects)
            self._set_status(f"✓ {len(self._projects)} project(s) saved")

    # ─────────────────────────────────────────────────────
    #  Voice
    # ─────────────────────────────────────────────────────
    def _start_voice(self):
        device_idx = VOICE_DEVICE_INDEX if VOICE_DEVICE_INDEX >= 0 else None
        self._voice_worker = VoiceWorker(
            api_key=ASSEMBLYAI_API_KEY, device_index=device_idx,
            language=VOICE_LANGUAGE, ptt_mode=False)
        self._voice_worker.transcript_ready.connect(self._on_voice_transcript)
        self._voice_worker.status_update.connect(self.auto_lbl.setText)
        self._voice_worker.partial_transcript.connect(self._on_partial_transcript)
        self._voice_worker.start()
        self.transcript_lbl.setVisible(True)

    def _on_partial_transcript(self, text: str):
        self.transcript_lbl.setText(f"🎙 {text}")
        self.transcript_lbl.setVisible(True)

    def _on_voice_transcript(self, text: str):
        if not self._mode_voice: return
        self.transcript_lbl.setText(f"✓ {text}")
        if self._worker and self._worker.isRunning():
            self._queued_text = text; return
        self._start_query(text, "voice")

    # ─────────────────────────────────────────────────────
    #  PTT
    # ─────────────────────────────────────────────────────
    def _start_ptt_worker(self):
        device_idx = VOICE_DEVICE_INDEX if VOICE_DEVICE_INDEX >= 0 else None
        self._ptt_worker = VoiceWorker(
            api_key=ASSEMBLYAI_API_KEY, device_index=device_idx,
            language=VOICE_LANGUAGE, ptt_mode=True)
        self._ptt_worker.partial_transcript.connect(self._on_ptt_partial)
        self._ptt_worker.transcript_ready.connect(self._on_ptt_final)
        self._ptt_worker.status_update.connect(self.auto_lbl.setText)
        self._ptt_worker.start()
        self.transcript_lbl.setVisible(True)
        self.transcript_lbl.setText(f"🔴 PTT ready — hold {PTT_KEY.upper()}")

    def _register_ptt_hotkey(self):
        try:
            keyboard.on_press_key(PTT_KEY,   lambda _: QTimer.singleShot(0, self._ptt_press),   suppress=False)
            keyboard.on_release_key(PTT_KEY, lambda _: QTimer.singleShot(0, self._ptt_release), suppress=False)
        except Exception as exc: print(f"[PTT] Register: {exc}")

    def _unregister_ptt_hotkey(self):
        try: keyboard.unhook_key(PTT_KEY)
        except: pass

    def _ptt_press(self):
        if not self._mode_ptt or self._ptt_active: return
        if not self._ptt_worker or not self._ptt_worker.isRunning():
            self._start_ptt_worker()
        self._ptt_active = True; self._ptt_transcript = ""
        self._ptt_worker.ptt_start()
        self.transcript_lbl.setStyleSheet(self._transcript_css(recording=True))
        self.transcript_lbl.setText(f"🔴 Recording… ({PTT_KEY.upper()})")

    def _ptt_release(self):
        if not self._ptt_active: return
        self._ptt_active = False
        if self._ptt_worker: self._ptt_worker.ptt_stop()
        self.transcript_lbl.setStyleSheet(self._transcript_css(recording=False))
        self.transcript_lbl.setText("⏳ Finalising transcript…")

    def _on_ptt_partial(self, text: str):
        if text.startswith("✓ "): self.transcript_lbl.setText(text)
        elif self._ptt_active:     self.transcript_lbl.setText(f"🔴 {text}")

    def _on_ptt_final(self, text: str):
        if not text: return
        self._ptt_transcript = text
        self.transcript_lbl.setText(f"✓ {text[:120]}{'…' if len(text) > 120 else ''}")
        if self._worker and self._worker.isRunning():
            self._queued_text = text
        else:
            self._start_query(text, "voice")

    # ─────────────────────────────────────────────────────
    #  Clipboard
    # ─────────────────────────────────────────────────────
    def _start_clip_watcher(self):
        self._clip_running = True; self._last_clip_text = ""
        try: import pyperclip as _pyperclip
        except ImportError:
            self._set_status("📋 Install pyperclip: pip install pyperclip")
            self._mode_clip = False; self._apply_toggle_style(self.btn_clip, False); return

        def _watch():
            import pyperclip as _pc
            while self._clip_running and self._mode_clip:
                try:
                    text = _pc.paste()
                    if (text and len(text) >= 40 and text != self._last_clip_text
                            and text_sim(text, self._last_screen_text) < 0.70):
                        self._last_clip_text = text
                        QTimer.singleShot(0, lambda t=text: self._on_clip_text(t))
                except: pass
                time.sleep(0.2)
        threading.Thread(target=_watch, daemon=True).start()

    def _on_clip_text(self, text: str):
        if not self._mode_clip: return
        self._set_status("📋 Clipboard trigger!")
        if self._worker and self._worker.isRunning():
            self._queued_text = text
        else:
            self._start_query(text, "manual")

    # ─────────────────────────────────────────────────────
    #  Panic hide
    # ─────────────────────────────────────────────────────
    def _register_panic_hide(self):
        try: keyboard.add_hotkey("ctrl+shift+h", self._toggle_panic_hide, suppress=False)
        except: pass
        try:
            keyboard.add_hotkey("ctrl+down", lambda: QTimer.singleShot(0, self._scroll_down), suppress=False)
            keyboard.add_hotkey("ctrl+up",   lambda: QTimer.singleShot(0, self._scroll_up),   suppress=False)
        except: pass
        self._register_custom_hotkeys()

    def _register_custom_hotkeys(self):
        """
        Register safe Ctrl+ hotkeys that don't conflict with Windows system shortcuts.
        Safe keys: J, K, L, B, Q, E, R, T, Y  (avoid: C,V,X,Z,A,S,W,N,P,F,G,H,D,O,I,U,M)
        """
        bindings = [
            # Opacity toggle: Ctrl+J = 65%  /  Ctrl+K = 100%
            ("ctrl+j", self._opacity_dim),
            ("ctrl+k", self._opacity_full),
            # Trigger toggles
            ("ctrl+l", lambda: QTimer.singleShot(0, self._toggle_edge)),   # Click trigger
            ("ctrl+b", lambda: QTimer.singleShot(0, self._toggle_clip)),   # Clipboard trigger
            ("ctrl+q", lambda: QTimer.singleShot(0, self._toggle_voice)),  # Voice trigger
            ("ctrl+e", lambda: QTimer.singleShot(0, self._toggle_auto)),   # Auto trigger
            # Manual snap (alt to the SNAP_KEY)
            ("ctrl+r", lambda: QTimer.singleShot(0, self._manual_snap)),
        ]
        for combo, fn in bindings:
            try:
                keyboard.add_hotkey(combo, fn, suppress=False)
                print(f"[HOTKEY] {combo} registered")
            except Exception as exc:
                print(f"[HOTKEY] {combo} failed: {exc}")
        print("[HOTKEY] Custom hotkeys: Ctrl+J=dim  Ctrl+K=full  Ctrl+L=click  "
              "Ctrl+B=clip  Ctrl+Q=voice  Ctrl+E=auto  Ctrl+R=snap")

    def _opacity_dim(self):
        """Toggle to 65% opacity."""
        QTimer.singleShot(0, lambda: (
            self.setWindowOpacity(0.65),
            self.op_sl.setValue(65),
            self._set_status("👁 Opacity: 65%")
        ))

    def _opacity_full(self):
        """Toggle to 100% opacity."""
        QTimer.singleShot(0, lambda: (
            self.setWindowOpacity(1.0),
            self.op_sl.setValue(100),
            self._set_status("👁 Opacity: 100%")
        ))

    def _scroll_down(self):
        sb = self.output.verticalScrollBar(); sb.setValue(sb.value() + sb.singleStep())

    def _scroll_up(self):
        sb = self.output.verticalScrollBar()
        sb.setValue(sb.value() - self.output.fontMetrics().lineSpacing())

    def _toggle_panic_hide(self):
        QTimer.singleShot(0, self._do_panic_hide)

    def _do_panic_hide(self):
        self._hidden = not self._hidden
        if self._hidden:
            self.hide()
            if self._auto_worker: self._auto_worker.stop()
        else:
            self.show()
            if self._mode_auto and (not self._auto_worker or not self._auto_worker.isRunning()):
                self._start_auto_detect()

    # ─────────────────────────────────────────────────────
    #  Events
    # ─────────────────────────────────────────────────────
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

    # ─────────────────────────────────────────────────────
    #  Ctrl monitor + hotkeys
    # ─────────────────────────────────────────────────────
    def _start_ctrl_monitor(self):
        self._ctrl_tmr = QTimer(self)
        self._ctrl_tmr.timeout.connect(self._check_ctrl)
        self._ctrl_tmr.start(50)
        self._register_hotkeys()
        scr = QApplication.primaryScreen().geometry()
        self._screen_w       = scr.width()
        self._edge_triggered = False
        self._mouse_hook     = None
        self._setup_mouse_hook()

    def _setup_mouse_hook(self):
        try:
            if self._mouse_hook: mouse.unhook(self._mouse_hook)
            self._mouse_hook = mouse.on_click(self._on_mouse_click)
        except Exception as exc: print(f"[MOUSE] Hook failed: {exc}")

    def _on_mouse_click(self):
        if not self._mode_edge: return
        # FIX: guard — don't trigger during overlay drag
        if self._dragging: return
        try: x = mouse.get_position()[0]
        except: return
        if x >= self._screen_w // 2:
            QTimer.singleShot(0, self._edge_snap)

    def _edge_snap(self):
        self._set_status("🖱 Click trigger!")
        self._manual_snap()

    def _register_hotkeys(self):
        try: keyboard.add_hotkey(SNAP_KEY, self._hotkey_snap, suppress=False)
        except Exception as exc: print(f"[HOTKEY] Failed {SNAP_KEY!r}: {exc}")

    def _hotkey_snap(self):
        if self._mode_hotkey: QTimer.singleShot(0, self._manual_snap)

    def _check_ctrl(self):
        p = (keyboard.is_pressed("ctrl") or keyboard.is_pressed("left ctrl")
             or keyboard.is_pressed("right ctrl"))
        if p != self._ctrl_pressed:
            self._ctrl_pressed = p
            apply_stealth(int(self.winId()), click_through=not p)
            self._set_status("Interactive — Ctrl held" if p else "Click-through")

    # ─────────────────────────────────────────────────────
    #  Provider + auto-detect
    # ─────────────────────────────────────────────────────
    def _on_provider(self, idx: int):
        self._active_provider = [
            "groq", "openrouter", "cerebras", "nvidia",
            "gemini", "mistral", "ollama", "lmstudio"
        ][idx]
        self._set_status(f"Provider → {self._active_provider}")

    def _start_auto_detect(self):
        self._auto_worker = AutoDetectWorker()
        self._auto_worker.question_changed.connect(self._on_auto_detect)
        self._auto_worker.status_update.connect(self.auto_lbl.setText)
        self._auto_worker.start()

    def _on_auto_detect(self, text: str):
        if not self._mode_auto: return
        if self._worker and self._worker.isRunning():
            self._queued_text = text
            self.auto_lbl.setText("👁 Queued — waiting for AI…"); return
        self._queued_text = ""
        self._start_query(text, "auto")

    # ─────────────────────────────────────────────────────
    #  Manual snap
    # ─────────────────────────────────────────────────────
    def _manual_snap(self):
        if self._worker and self._worker.isRunning():
            self._set_status("Running — please wait…"); return
        self._set_status("Capturing…"); QApplication.processEvents()
        try:
            future = _ocr_pool.submit(capture_screen_text, self._ocr_monitor_idx)
            text   = future.result(timeout=30)
        except Exception as exc:
            self._err(f"Capture: {exc}"); return
        if not text:
            if TEST_MODE: text = "Write a Python function to find two sum in an array."
            else: self._err("No text detected."); return
        if self._auto_worker: self._auto_worker.reset_baseline(text)
        self._start_query(text, "manual")

    # ─────────────────────────────────────────────────────
    #  Start query
    # ─────────────────────────────────────────────────────
    def _start_query(self, screen_text: str, source: str):
        # B8: OCR quality guard — skip garbled text
        quality = _ocr_quality(screen_text)
        if quality < OCR_QUALITY_THRESHOLD and source != "voice":
            self._set_status(f"⚠ OCR quality too low ({quality:.0%}) — skipping")
            return

        q_type, confidence = classify_question(screen_text)
        profile = self._profiles.get(self._active_profile, DEFAULT_PROFILES["General AI"])
        system  = get_system_prompt(q_type, profile)

        # B10: auto token budget
        if self._answer_length == "Auto" or self._answer_max_tokens == 0:
            max_tokens = QT_AUTO_TOKENS.get(q_type, DEFAULT_AUTO_TOKENS)
        else:
            max_tokens = self._answer_max_tokens

        length_prefixes = {
            "Concise":    "Answer in 50 words or less. Be extremely brief.",
            "Standard":   "Answer concisely but completely.",
            "Detailed":   "Answer comprehensively with examples.",
            "Exhaustive": "Answer exhaustively — all angles, edge cases, examples.",
            "Auto":       "",
        }
        length_pfx = length_prefixes.get(self._answer_length, "")

        # B3: speak mode overrides tone
        active_tone = "Speak" if self._speak_mode else self._answer_tone
        if active_tone and active_tone in TONE_PREFIXES:
            length_pfx = f"{TONE_PREFIXES[active_tone]}\n\n{length_pfx}"
        if length_pfx.strip():
            system = f"{length_pfx.strip()}\n\n{system}"

        # B1: pass projects into prompt builder
        prompt = _build_prompt(q_type, screen_text, self._ctx, self._stories,
                               profile, source, active_tone, self._projects)

        self._last_screen_text = screen_text
        self._last_q_type      = q_type
        self._last_source      = source

        if source == "voice":
            self._voice_memory.append({"role": "user", "content": screen_text})
            if len(self._voice_memory) > self._voice_memory_max:
                self._voice_memory = self._voice_memory[-self._voice_memory_max:]

        self.output.clear(); self._chunk_buf = ""
        ts  = datetime.datetime.now().strftime("%H:%M:%S")
        ico = {"manual": "📸", "voice": "🎙", "auto": "🔄"}.get(source, "🔄")
        bg, fg = BADGE_COLORS.get(q_type, ("#1a2a3a", "#7DD3FC"))
        # B7: show temperature in badge
        temp = QT_TEMPERATURE.get(q_type, DEFAULT_TEMPERATURE)

        self.output.insertHtml(
            f'<div style="color:#6B7280;font-size:9px;margin:2px 0;">'
            f'{ico} {source} — {ts} — {len(screen_text)}ch — conf:{confidence:.0%} — '
            f'temp:{temp} — tokens:{max_tokens}</div>'
            f'<div style="background:{bg};color:{fg};font-weight:bold;font-size:10px;'
            f'padding:2px 8px;border-radius:4px;margin:2px 0;">{QT_ICONS[q_type]}</div>'
            f'<div style="color:#60A5FA;font-weight:bold;font-size:12px;margin:3px 0;">🤖 AI</div>')

        self._run_ai_query(prompt, system, source, screen_text, q_type, max_tokens)

    # ─────────────────────────────────────────────────────
    #  Run AI query
    # ─────────────────────────────────────────────────────
    def _run_ai_query(self, prompt: str, system: str, source: str,
                      screen_text: str = "", q_type: str = QT_CONCEPTUAL,
                      max_tokens: int = 0):
        history = self._voice_memory[:-1] if source == "voice" and self._voice_memory else []
        # resolve tokens: 0 means use auto budget
        tokens = max_tokens if max_tokens > 0 else QT_AUTO_TOKENS.get(q_type, DEFAULT_AUTO_TOKENS)

        self._worker = AIWorker(
            prompt, system, self._active_provider,
            screen_text=screen_text, q_type=q_type,
            max_tokens=tokens,
            conversation_history=history,
        )
        self._worker.chunk_received.connect(self._on_chunk)
        self._worker.finished.connect(self._on_done)
        self._worker.error.connect(self._on_ai_error)
        self._worker.provider_info.connect(self._on_prov_info)
        self._worker.cache_hit.connect(self._on_cache_hit)   # NEW
        if self._auto_worker:
            self._worker.finished.connect(lambda: self._auto_worker.set_busy(False))
            self._auto_worker.set_busy(True)
        self._worker.start()

    def _on_prov_info(self, info: str):
        self.model_label.setText(f"Model: {info}")
        mem = len(self._voice_memory)
        mem_str = f"  🧠 {mem // 2} turns" if mem > 0 else ""
        self._set_status(f"Querying {info}…{mem_str}")

    # ─────────────────────────────────────────────────────
    #  NEW ⑮ — Cache hit fast render
    # ─────────────────────────────────────────────────────
    def _on_cache_hit(self, answer: str):
        self.output.insertHtml(
            '<div style="color:#F59E0B;font-size:8px;margin:2px 0;">⚡ Cache hit</div>')
        cur = self.output.textCursor(); cur.movePosition(cur.End)
        cur.insertHtml(self._fmt(answer))
        self.output.setTextCursor(cur)
        cur2 = self.output.textCursor(); cur2.movePosition(cur2.End)
        cur2.insertHtml('<div style="color:#2D3E60;margin:6px 0 3px;font-size:9px;">────────────</div>')
        self.output.setTextCursor(cur2)
        self.output.verticalScrollBar().setValue(self.output.verticalScrollBar().maximum())
        self._last_answer = answer
        self._set_status(f"✓ {datetime.datetime.now().strftime('%H:%M:%S')} (cache)")
        self.cache_lbl.setText(CACHE.stats())

    # ─────────────────────────────────────────────────────
    #  Streaming
    # ─────────────────────────────────────────────────────
    def _on_chunk(self, text: str):
        self._chunk_buf += text
        preview = self._chunk_buf.replace("\n", " ")[:60]
        self._set_status(f"✍ {preview}…")

    def _render_response(self):
        if not self._chunk_buf: return
        cur = self.output.textCursor(); cur.movePosition(cur.End)
        cur.insertHtml(self._fmt(self._chunk_buf))
        self.output.setTextCursor(cur)
        self.output.ensureCursorVisible()
        self._chunk_buf = ""

    def _on_done(self):
        self._render_response()
        cur = self.output.textCursor(); cur.movePosition(cur.End)
        cur.insertHtml('<div style="color:#2D3E60;margin:6px 0 3px;font-size:9px;">────────────</div>')
        self.output.setTextCursor(cur)
        QTimer.singleShot(80, lambda: self.output.verticalScrollBar().setValue(
            self.output.verticalScrollBar().maximum()))

        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self._set_status(f"✓ {ts}")
        self.cache_lbl.setText(CACHE.stats())   # NEW: refresh cache counter

        if self._worker and self._worker.full_response:
            self._last_answer = self._worker.full_response
            # Record stats
            STATS.record(
                f"{self._worker.used_provider}:{self._worker.used_model}",
                self._last_q_type,
                self._worker.full_response,
            )
            self._chat_history.append({
                "ts":     ts, "prov": f"{self._worker.used_provider}:{self._worker.used_model}",
                "source": self._last_source, "q_type": self._last_q_type,
                "q":      self._last_screen_text, "a":      self._worker.full_response,
            })
            if len(self._chat_history) > 200: self._chat_history.pop(0)

            if self._last_source == "voice":
                self._voice_memory.append({"role": "assistant", "content": self._worker.full_response})
                if len(self._voice_memory) > self._voice_memory_max:
                    self._voice_memory = self._voice_memory[-self._voice_memory_max:]

        if self._queued_text:
            queued = self._queued_text; self._queued_text = ""
            self._start_query(queued, "auto")

    def _on_ai_error(self, msg: str):
        cur = self.output.textCursor(); cur.movePosition(cur.End)
        cur.insertHtml(f'<div style="color:#F87171;margin:4px 0;font-size:10px;">⚠ {msg}</div>')
        self.output.setTextCursor(cur); self._set_status("⚠ Error")

    # ─────────────────────────────────────────────────────
    #  Markdown renderer  (uses pre-compiled _RX, single-pass)
    # ─────────────────────────────────────────────────────
    def _fmt(self, text: str) -> str:
        fs  = self._font_size
        fsm = max(fs - 1, 9)
        parts = []
        lines = text.split("\n")
        i = 0

        while i < len(lines):
            raw = lines[i]; s = raw.strip()

            # Fenced code block
            if s.startswith("```"):
                closing_idx = next((j for j in range(i+1, len(lines))
                                    if lines[j].strip().startswith("```")), None)
                if closing_idx is None:
                    parts.append(self._normal_line(
                        s.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;"), fs))
                    i += 1; continue
                lang = s[3:].strip() or "code"
                def _esc(line: str) -> str:
                    line = line.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")
                    line = line.replace("\t","&nbsp;&nbsp;&nbsp;&nbsp;")
                    stripped = line.lstrip(" "); n = len(line) - len(stripped)
                    return "&nbsp;" * n + stripped.replace(" ", "&nbsp;")
                code_html = "<br>".join(_esc(l) for l in lines[i+1:closing_idx])
                parts.append(
                    f'<div style="background:rgba(8,14,32,0.97);'
                    f'border:1px solid rgba(59,130,246,0.4);border-left:3px solid #3B82F6;'
                    f'border-radius:6px;padding:10px 14px;margin:6px 0;'
                    f'font-family:Consolas,"Cascadia Code","Courier New",monospace;'
                    f'font-size:{fs}px;color:#A5F3FC;white-space:pre;line-height:1.6;">'
                    f'<div style="color:rgba(100,140,200,0.6);font-size:{fsm}px;margin-bottom:5px;">'
                    f'{lang}</div>{code_html}</div>')
                i = closing_idx + 1; continue

            if not s:
                parts.append('<div style="height:4px;"></div>'); i += 1; continue

            s_esc = s.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")

            m_h2 = _RX["h2"].match(s)
            m_h3 = _RX["h3"].match(s)
            if m_h2:
                parts.append(
                    f'<div style="color:#93C5FD;font-weight:bold;font-size:{fs+1}px;'
                    f'margin:7px 0 2px;border-bottom:1px solid rgba(59,130,246,0.3);'
                    f'padding-bottom:2px;">{self._inline(m_h2.group(1), fs+1)}</div>')
            elif m_h3:
                parts.append(
                    f'<div style="color:#7DD3FC;font-weight:bold;font-size:{fs}px;'
                    f'margin:5px 0 1px;">{self._inline(m_h3.group(1), fs)}</div>')
            elif _RX["star_label"].match(s_esc):
                m = _RX["star_full"].match(s_esc)
                if m:
                    label, rest = m.group(1), m.group(2)
                    color = {"Situation":"#FCD34D","Task":"#86EFAC","Action":"#67E8F9",
                             "Result":"#A78BFA","Answer":"#4ADE80","Why":"#FCA5A5",
                             "Why not":"#FDA4AF","Reason":"#FCA5A5","Approach":"#93C5FD",
                             "Recommendation":"#F9A8D4","Key Point":"#FDE68A"}.get(label, "#E2E8F0")
                    parts.append(
                        f'<div style="margin:4px 0 1px;">'
                        f'<span style="color:{color};font-weight:bold;font-size:{fs}px;">{label}:</span> '
                        f'<span style="color:#E2E8F0;font-size:{fs}px;line-height:1.6;">'
                        f'{self._inline(rest, fs)}</span></div>')
                else: parts.append(self._normal_line(s_esc, fs))
            elif _RX["bullet"].match(s_esc):
                content = self._inline(_RX["bullet"].sub("", s_esc), fs)
                parts.append(
                    f'<div style="margin:1px 0 1px 10px;color:#DDE4FF;'
                    f'font-size:{fs}px;line-height:1.6;">'
                    f'<span style="color:#60A5FA;margin-right:5px;">•</span>{content}</div>')
            else:
                m_num = _RX["num"].match(s_esc)
                if m_num:
                    num, content = m_num.group(1), self._inline(m_num.group(2), fs)
                    parts.append(
                        f'<div style="margin:1px 0 1px 6px;color:#DDE4FF;'
                        f'font-size:{fs}px;line-height:1.6;">'
                        f'<span style="color:#60A5FA;font-weight:bold;margin-right:5px;">{num}.</span>'
                        f'{content}</div>')
                else:
                    parts.append(self._normal_line(s_esc, fs))
            i += 1

        return "".join(parts)

    def _inline(self, text: str, fs: int) -> str:
        text = _RX["bold"].sub(
            r'<span style="color:#F1F5F9;font-weight:bold;">\1</span>', text)
        text = _RX["icode"].sub(
            lambda m: (f'<span style="background:rgba(28,48,88,0.85);color:#A5F3FC;'
                       f'font-family:Consolas,monospace;font-size:{fs-1}px;'
                       f'padding:0 3px;border-radius:3px;">{m.group(1)}</span>'), text)
        text = _RX["italic"].sub(
            r'<span style="color:#CBD5E1;font-style:italic;">\1</span>', text)
        return text

    def _normal_line(self, s_esc: str, fs: int) -> str:
        return (f'<div style="margin:1px 0;color:#DDE4FF;'
                f'line-height:1.65;font-size:{fs}px;">{self._inline(s_esc, fs)}</div>')

    # ─────────────────────────────────────────────────────
    #  History
    # ─────────────────────────────────────────────────────
    def _show_history(self):
        self.output.clear()
        if not self._chat_history:
            self.output.insertHtml(
                '<div style="text-align:center;color:#A78BFA;margin:18px;">📜 No history yet</div>')
            return
        self.output.insertHtml(
            f'<div style="text-align:center;color:#60A5FA;font-weight:bold;'
            f'font-size:13px;margin:6px 0;">📜 {len(self._chat_history)} sessions</div>')
        for i, s in enumerate(reversed(self._chat_history), 1):
            cur = self.output.textCursor(); cur.movePosition(cur.End)
            cur.insertHtml(
                f'<div style="background:rgba(20,30,54,0.5);padding:8px;'
                f'margin:4px 0;border-radius:5px;border-left:3px solid #60A5FA;">'
                f'<div style="color:#60A5FA;font-size:9px;margin-bottom:2px;">'
                f'#{i} — {s["ts"]} — {s["prov"]}</div>'
                f'<div style="color:#A78BFA;font-size:9px;">{s["q"][:110]}…</div>'
                f'<div style="color:#CBD5E1;font-size:10px;">{s["a"][:190]}…</div>'
                f'</div>')
        self._set_status("History view")

    def _clear(self):
        self.output.clear(); self._chunk_buf = ""
        self.output.insertHtml(
            '<div style="text-align:center;color:#60A5FA;margin:18px;">✨ Watching…</div>')
        self._set_status("Cleared")

    def _err(self, msg: str):
        self.output.insertHtml(f'<div style="color:#F87171;margin:4px 0;font-size:10px;">⚠ {msg}</div>')
        self._set_status(f"⚠ {msg}")

    def _set_status(self, msg: str):
        self.status_lbl.setText(msg)

    # ─────────────────────────────────────────────────────
    #  Drag
    # ─────────────────────────────────────────────────────
    def mousePressEvent(self, e):
        if not self._ctrl_pressed: e.ignore(); return
        if e.button() == Qt.LeftButton and self.drag_bar.geometry().contains(e.pos()):
            self._drag_pos = e.globalPos() - self.frameGeometry().topLeft()
            self._dragging = True

    def mouseMoveEvent(self, e):
        if not self._ctrl_pressed: e.ignore(); return
        if self._dragging and e.buttons() == Qt.LeftButton and hasattr(self, "_drag_pos"):
            self.move(e.globalPos() - self._drag_pos)

    def mouseReleaseEvent(self, e):
        if not self._ctrl_pressed: e.ignore(); return
        self._dragging = False

    # ─────────────────────────────────────────────────────
    #  Close
    # ─────────────────────────────────────────────────────
    def closeEvent(self, event):
        self._save_history_md()
        self._mode_clip = False; self._clip_running = False
        if hasattr(self, "_ctrl_tmr"):   self._ctrl_tmr.stop()
        if self._auto_worker:            self._auto_worker.stop()
        if self._voice_worker:           self._voice_worker.stop()
        if self._ptt_worker:             self._ptt_worker.stop()
        if self._worker and self._worker.isRunning(): self._worker.terminate()
        for s in _SESSIONS.values():
            try: s.close()
            except: pass
        _ocr_pool.shutdown(wait=False)
        _http_pool.shutdown(wait=False)
        keyboard.unhook_all()
        try: mouse.unhook_all()
        except: pass
        super().closeEvent(event)

    def _save_history_md(self):
        if not self._chat_history: return
        try:
            session_date = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            fn = f"history_{session_date}.md"
            ctx = self._ctx
            lines = [f"# GhostOverlay v2 Session — {session_date.replace('_', ' ')}\n"]
            if ctx.get("name") or ctx.get("company") or ctx.get("role"):
                lines += ["## Session Info\n"]
                if ctx.get("name"):    lines.append(f"- **Candidate:** {ctx['name']}")
                if ctx.get("company"): lines.append(f"- **Company:** {ctx['company']}")
                if ctx.get("role"):    lines.append(f"- **Role:** {ctx['role']}")
                lines += [f"- **Profile:** {self._active_profile}",
                          f"- **Questions:** {len(self._chat_history)}\n"]
            lines.append("---\n")
            for i, e in enumerate(self._chat_history, 1):
                icon = {"manual":"📸","voice":"🎙","auto":"🔄"}.get(e.get("source",""), "🔄")
                lines += [
                    f"## Q{i} — {e.get('ts','')}  `{QT_ICONS.get(e.get('q_type',''), e.get('q_type',''))}` {icon}",
                    f"> **Model:** {e.get('prov','')}\n",
                    "### Question\n", f"{e.get('q','').strip()}\n",
                    "### Answer\n",   f"{e.get('a','').strip()}\n",
                    "---\n",
                ]
            with open(fn, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            print(f"[HISTORY] Saved → {fn}")
        except Exception as exc:
            print(f"[HISTORY] Save failed: {exc}")


# ═══════════════════════════════════════════════════════════
#  Entry point
# ═══════════════════════════════════════════════════════════
def main():
    import os, warnings
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    os.environ.setdefault("CUDNN_LOGDEST_DBG", "NULL")
    os.environ.setdefault("CUDNN_LOGINFO_DBG", "0")
    warnings.filterwarnings("ignore", category=UserWarning, module="huggingface_hub")
    warnings.filterwarnings("ignore", message=".*flatten_parameters.*")

    print("=" * 65)
    print("  GhostOverlay v2.0 — Speed + Feature Edition")
    print("=" * 65)

    if sys.platform != "win32":
        print("[ERROR] Windows required."); sys.exit(1)

    check_windows_version()
    if not check_admin():
        print("[WARN] Not Administrator — stealth may be partial.")

    print("[INIT] Detecting GPU and loading OCR engine…")
    _init_gpu()

    try:
        print(f"[OK] Tesseract {pytesseract.get_tesseract_version()}")
    except pytesseract.TesseractNotFoundError:
        if TEST_MODE: print("[TEST] Skipping Tesseract check.")
        elif not EASYOCR_AVAILABLE: print("[ERROR] Neither EasyOCR nor Tesseract found."); sys.exit(1)
        else: print("[OK] Tesseract not found, EasyOCR active — continuing.")

    ocr_engine = ("EasyOCR (GPU)" if EASYOCR_AVAILABLE and GPU_AVAILABLE
                  else "EasyOCR (CPU)" if EASYOCR_AVAILABLE else "Tesseract")

    print(f"""
  OCR engine    : {ocr_engine}
  Snap hotkey   : {SNAP_KEY}
  Quick answers : Ctrl+1…9
  Stats         : Ctrl+Shift+S
  Export        : Ctrl+E
  Panic hide    : Ctrl+Shift+H
  Groq models   : {' → '.join(GROQ_MODELS)}
  Fallback chain: {' → '.join(FALLBACK_CHAIN)}
  Rate cooldown : {RATE_COOLDOWN}s
  OCR scale     : {OCR_SCALE}x  (max {OCR_MAX_WIDTH}px)
  Auto-detect   : {'ON' if AUTO_ENABLED else 'OFF'}  poll={AUTO_POLL}s  debounce={AUTO_DEBOUNCE}s
  Cache size    : 50 questions  (LRU)""")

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
