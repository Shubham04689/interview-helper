# Code Review — ghost_merged.py
> Generated via `code-review-graph` (Tree-sitter AST, 233 nodes, 2144 edges)  
> File: `e:\interview_helper\ghost_merged.py` · 4909 lines · Python 3.11

---

## Graph Summary

| Metric | Value |
|--------|-------|
| Total nodes | 233 (1 File, 9 Classes, 223 Functions) |
| Total edges | 2144 (1868 CALLS, 232 CONTAINS, 39 IMPORTS, 5 INHERITS) |
| Largest class | `GhostOverlay` — 2239 lines |
| Largest function | `_build_ui` — 284 lines |
| Hottest call target | `AnswerCache.get` — 130 call sites |
| Duplicate definitions | `_get_session` × 2, `_combo_css` × 2 |

---

## 🔴 Critical Bugs

### 1. `_get_session` defined twice (L157 and L176)
The entire function block — including `_HTTP_SESSIONS` dict and `_SESSION_LOCK` — is copy-pasted verbatim. The second definition silently overwrites the first. Any session pool built by the first call is discarded.

```python
# L157-168  ← first definition
_HTTP_SESSIONS: dict = {}
_SESSION_LOCK  = threading.Lock()
def _get_session(label: str) -> "requests.Session": ...

# L176-187  ← exact duplicate — DELETE THIS BLOCK
_HTTP_SESSIONS: dict = {}
_SESSION_LOCK  = threading.Lock()
def _get_session(label: str) -> "requests.Session": ...
```

**Fix:** Delete lines 172–187 entirely.

---

### 2. `_combo_css` defined twice on `GhostOverlay` (L3214 and L4085)
The method at L4085 uses a hardcoded dark style that ignores the active theme. It silently overrides the theme-aware version at L3214. Any widget that happens to call the method after Python resolves it gets the wrong (non-themed) CSS.

```python
# L3214 — theme-aware (KEEP)
def _combo_css(self) -> str:
    t = self.THEMES.get(self._active_theme, ...)
    ...

# L4085 — hardcoded dark (DELETE)
def _combo_css(self):
    return """QComboBox{background:rgba(20,30,55,200);..."""
```

**Fix:** Delete the method at L4085–4094.

---

### 3. `FALLBACK_CHAIN` mutated as a global from an instance method (L4197–4204)
`_rebuild_fallback_chain` does `global FALLBACK_CHAIN; FALLBACK_CHAIN = chain`. `AIWorker` threads read `FALLBACK_CHAIN` at the module level. If the user switches provider while a query is in-flight, the worker mid-run sees the new chain and may skip providers it already tried, or retry providers it already failed.

```python
def _rebuild_fallback_chain(self, primary: str):
    global FALLBACK_CHAIN          # ← mutating shared state from UI thread
    FALLBACK_CHAIN = chain
```

**Fix:** Pass the chain as a constructor argument to `AIWorker` so each worker owns its own immutable copy.

---

### 4. `AnswerCache.get` called 130 times but `AnswerCache` is a module-level singleton
Every call to `ANSWER_CACHE.get(q_type, screen_text)` inside `_start_query` runs a full O(n) linear scan with `SequenceMatcher` over all cached entries. With `max_size=40` and long texts this is fine, but the 130 call-site count from the graph shows the cache is also being hit from `_flush`, `_fmt`, and other render paths — which is unintentional. Verify only `_start_query` calls `ANSWER_CACHE.get`.

---

## 🟠 High-Priority Issues

### 5. `GhostOverlay` is a 2239-line God Class
The graph shows `GhostOverlay` contains 97 methods spanning UI building, theme management, OCR, voice, PTT, clipboard, hotkeys, history, project editing, and AI dispatch. This makes it impossible to test any single concern in isolation and creates high coupling between unrelated features.

**Recommended split:**

| New class | Methods to move |
|-----------|----------------|
| `ThemeManager` | `_t`, `_apply_theme`, `_apply_*_style` (8 methods) |
| `HotkeyManager` | `_register_*`, `_toggle_*`, `_check_ctrl`, `_register_panic_hide` |
| `VoiceController` | `_start_voice`, `_voice_hold_*`, `_on_voice_*`, `_voice_debounce_fire`, `_toggle_ptt`, `_ptt_*` |
| `QueryDispatcher` | `_start_query`, `_run_ai_query`, `_on_chunk`, `_flush`, `_render_response`, `_on_done` |
| `MarkdownRenderer` | `_fmt`, `_inline`, `_normal_line` |

---

### 6. `_build_ui` is 284 lines — entire UI built in one method
All widget creation, layout, signal connections, and initial styling happen in a single method. Any change to one section risks breaking another. The graph shows it makes 40+ `addWidget` calls and 43 `connect` calls.

**Fix:** Break into focused builders:
```python
def _build_ui(self):
    self._build_window_frame()
    self._build_header_row()
    self._build_provider_row()
    self._build_trigger_row()
    self._build_output_area()
    self._build_action_row()
    self._build_status_bar()
```

---

### 7. `classify_question` is 175 lines with no early-exit optimisation
The function runs every regex group sequentially even after a high-confidence match. HR patterns (checked first) are fine, but the coding block has 30+ patterns that all run even when the question is clearly behavioural.

```python
# Current: all groups always evaluated
hr_hits = sum(1 for p in hr_patterns if _re.search(p, t))
if hr_hits >= 1: return QT_HR, ...
# ... still evaluates all remaining groups even after return
```

The `return` does exit early — but the `sum(1 for p in ...)` comprehension evaluates ALL patterns before the `if`. Use `any()` for single-hit checks:

```python
# Fast path — stops at first match
if any(_re.search(p, t) for p in hr_patterns):
    return QT_HR, 0.75
```

---

### 8. `_stream_audio` (VoiceWorker) is 109 lines with nested async complexity
The method mixes device enumeration, resampling, WebSocket management, and retry logic. The retry loop (`while self._running and retry < 5`) contains a `try/except` that catches all exceptions and increments `retry`, but the inner `try/except websockets.exceptions.ConnectionClosed` also increments `retry` — so a single disconnect increments `retry` twice.

```python
# L2218 — inner handler
except websockets.exceptions.ConnectionClosed as e:
    retry += 1          # ← first increment

# L2228 — outer handler  
except Exception as exc:
    retry += 1          # ← second increment on same disconnect
```

**Fix:** Use a single retry counter path, or restructure with a dedicated `_connect_with_retry` coroutine.

---

### 9. API keys stored in plain text in `config.ini`
The graph shows 6 providers with keys read directly from `config.ini` at module load time. The file is in the workspace root with no `.gitignore` protection visible.

**Minimum fix:** Add to `.gitignore`:
```
config.ini
*.ini
session_context.json
```

**Better fix:** Read keys from environment variables with `config.ini` as fallback:
```python
GROQ_API_KEY = os.environ.get("GROQ_API_KEY") or _keys("Groq", "api_key", "")
```

---

### 10. `_make_system_prompt` builds a 88-line string on every single query
The function is called for every OCR snap, voice transcript, and follow-up. It re-reads `qa_config.json` via `_qa()` on every call (which itself does a dict traversal). The result is never cached.

**Fix:** Cache the result keyed on `(q_type, profile_name, speak_mode)`:
```python
@functools.lru_cache(maxsize=64)
def _make_system_prompt_cached(q_type, profile_name, speak_mode):
    profile = load_profiles()[profile_name]
    return _make_system_prompt(profile, q_type, speak_mode)
```

---

## 🟡 Medium Issues

### 11. `_show_project_editor` is 139 lines of inline dialog code inside `GhostOverlay`
Nested function definitions (`_load_proj`, `_save_current`, `_on_select`, `_add_proj`, `_del_proj`) are defined inside the method body. This makes them uncallable from tests and creates a new closure on every dialog open.

**Fix:** Move to a standalone `ProjectEditorDialog(QDialog)` class.

---

### 12. `QT_TEMPERATURE` and `QT_AUTO_TOKENS` are hardcoded dicts that duplicate `config.ini`
The config file has `[Tokens]` and `[Temperature]` sections, but the code reads them into `QT_AUTO_TOKENS` and `QT_TEMPERATURE` only at module load. If the user edits `config.ini` at runtime, the dicts are stale. Worse, the dicts are defined twice — once as module-level constants and once as the config-read values — and it's unclear which one wins.

**Fix:** Remove the hardcoded dicts. Read exclusively from config:
```python
QT_AUTO_TOKENS = {qt: _i("Tokens", qt, default) for qt, default in _DEFAULTS.items()}
```

---

### 13. `_voice_memory` and `_voice_summary` are instance state but reset inconsistently
`_toggle_voice` clears both. `_toggle_ptt` clears `_voice_memory` but not `_voice_summary`. `_on_done` appends to `_voice_memory` regardless of whether PTT or continuous voice was used. This means PTT sessions can accumulate a stale summary from a previous continuous voice session.

---

### 14. `_flush` incremental renderer has an off-by-one on code fence detection
```python
for idx, ln in enumerate(lines):
    stripped = ln.strip()
    if stripped.startswith("```"):
        if fence_open == -1:
            fence_open = idx
        else:
            fence_open = -1   # closed
```
If the response contains two separate code blocks, the second opening fence sets `fence_open` back to that index, but the first block was already rendered. The `_last_flush_pos` pointer advances by `len(safe_text)` which is character count, but `safe_text` is built from `"\n".join(lines[:fence_open])` — the join adds `\n` separators that may not match the original buffer exactly if the original had `\r\n` line endings.

---

### 15. `_save_screenshot` uses `os.makedirs` but `Paths.screenshot_dir` from config is ignored
The method hardcodes `"screenshots"` instead of reading `_s("Paths", "screenshot_dir", "screenshots")`. Same issue in `_save_history_md` which hardcodes `"history"`.

```python
# Current
os.makedirs("screenshots", exist_ok=True)

# Should be
SCREENSHOT_DIR = _s("Paths", "screenshot_dir", "screenshots")
os.makedirs(SCREENSHOT_DIR, exist_ok=True)
```

---

### 16. `prewarm_connections` hardcodes `llama-3.1-8b-instant` regardless of config
```python
json={"model": "llama-3.1-8b-instant", ...}  # L202
```
If the user removes this model from `config.ini`, the prewarm still fires it, consuming rate-limit quota on a model that won't be used.

**Fix:** Use `GROQ_MODELS[0]` or `GROQ_VOICE_MODEL`.

---

### 17. `_on_done` appends to `_chat_history` without checking `_worker` is still valid
```python
if self._worker and self._worker.full_response:
    self._last_answer = self._worker.full_response
```
`_worker` is set to a new instance in `_run_ai_query` before the old one finishes. If two queries overlap (queued text fires immediately after `_on_done`), `self._worker` may already point to the new worker when `_on_done` runs for the old one.

**Fix:** Capture the worker reference in the closure:
```python
worker = self._worker
self._worker.finished.connect(lambda: self._handle_done(worker))
```

---

## 🟢 Low / Style Issues

### 18. Imports scattered across the file
Standard library imports (`re`, `os`, `json`, `hashlib`, `collections`) appear at lines 25–33 and again at lines 395–397 and 466–467. PEP 8 requires all imports at the top.

### 19. `_do` nested function in `prewarm_connections` is never type-annotated
Minor, but the daemon thread target has no return type hint and captures `GROQ_API_KEYS` from the enclosing scope — if `GROQ_API_KEYS` is reassigned (it isn't currently, but could be), the closure captures the name not the value.

### 20. `DEFAULT_OPACITY` read from config but `op_sl` min/max are hardcoded
```python
self.op_sl.setMinimum(20); self.op_sl.setMaximum(100)
```
The new `[Overlay]` config keys `min_opacity` and `max_opacity` are defined but not wired up here.

### 21. `_OCRRegionPicker` imports `QApplication` and `QPainter` inside methods
`from PyQt5.QtWidgets import QApplication as _QApp` inside `__init__` and `from PyQt5.QtGui import QPainter, ...` inside `paintEvent`. These should be top-level imports.

### 22. No zero-division guard in `ocr_quality_ok`
```python
ratio = alpha / max(len(text), 1)  # ← max(len,1) is correct
```
This is fine — just noting it's already guarded.

### 23. `_preprocess_np` dark threshold is hardcoded to `80`
```python
if np.median(arr) < 80:
```
The config has `[OCRQuality] dark_threshold = 80` but the code doesn't read it. Should be:
```python
DARK_THRESHOLD = _i("OCRQuality", "dark_threshold", 80)
...
if np.median(arr) < DARK_THRESHOLD:
```

---

## Refactor Priority Order

| Priority | Issue | Effort | Impact |
|----------|-------|--------|--------|
| 🔴 Now | Delete duplicate `_get_session` (L172–187) | 2 min | Fixes silent session pool bug |
| 🔴 Now | Delete duplicate `_combo_css` (L4085–4094) | 2 min | Fixes theme override bug |
| 🔴 Now | Fix `FALLBACK_CHAIN` global mutation | 30 min | Thread safety |
| 🟠 Soon | Wire `config.ini` new settings to code | 1 hr | Completes config work |
| 🟠 Soon | Fix double `retry` increment in `_stream_audio` | 20 min | Voice stability |
| 🟠 Soon | Cache `_make_system_prompt` result | 20 min | Latency reduction |
| 🟠 Soon | Use `any()` in `classify_question` | 15 min | CPU reduction |
| 🟡 Later | Split `GhostOverlay` into focused classes | 2–3 days | Maintainability |
| 🟡 Later | Move `_show_project_editor` to its own `QDialog` | 2 hr | Testability |
| 🟡 Later | Move all imports to top of file | 30 min | PEP 8 |
| 🟢 Polish | Read `DARK_THRESHOLD`, `SCREENSHOT_DIR`, `HISTORY_DIR` from config | 15 min | Config completeness |
| 🟢 Polish | Protect API keys via env vars / `.gitignore` | 15 min | Security |
