<div align="center">

```
  ██████  ██   ██  ██████  ███████ ████████
 ██       ██   ██ ██    ██ ██         ██
 ██   ███ ███████ ██    ██ ███████    ██
 ██    ██ ██   ██ ██    ██      ██    ██
  ██████  ██   ██  ██████  ███████    ██
```

# GhostOverlay
### Invisible AI Interview Co-Pilot · GPU-Accelerated · Multi-Provider · Real-Time Voice

[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://python.org)
[![PyQt5](https://img.shields.io/badge/UI-PyQt5-41CD52?style=flat-square&logo=qt&logoColor=white)](https://riverbankcomputing.com/software/pyqt/)
[![Platform](https://img.shields.io/badge/Platform-Windows-0078D4?style=flat-square&logo=windows&logoColor=white)](https://microsoft.com/windows)
[![OCR](https://img.shields.io/badge/OCR-EasyOCR%20%2B%20Tesseract-FF6B35?style=flat-square)](https://github.com/JaidedAI/EasyOCR)
[![Voice](https://img.shields.io/badge/Voice-AssemblyAI%20WASAPI-5A67D8?style=flat-square)](https://assemblyai.com)
[![License](https://img.shields.io/badge/License-MIT-green?style=flat-square)](LICENSE)

*Stealth overlay that watches your screen, hears the interviewer, and streams AI answers — invisible to screen capture.*

</div>

---

## Overview

GhostOverlay is a frameless, always-on-top PyQt5 overlay that:

- **Captures** your screen via OCR (EasyOCR GPU or Tesseract)
- **Classifies** the question type automatically (12 types)
- **Streams** a tailored AI answer in real time
- **Listens** to the interviewer via WASAPI loopback — no mic needed
- **Stays invisible** to Zoom, Teams, Meet screen capture via `WDA_EXCLUDEFROMCAPTURE`

---

## UI Layout

```
┌─────────────────────────────────────────────────────┐
│ ⠿  Host Process  |  Ctrl=interact  |  ALT=snap      │  ← Drag bar
├─────────────────────────────────────────────────────┤
│         👻  GhostOverlay  ·  AI Interview Co-Pilot  │  ← Header
│              ⚡ EasyOCR GPU  ·  🎙 Whisper GPU       │  ← OCR / GPU badge
├──────────────────┬──────────────────┬───────────────┤
│ 📸 [OCR Provider▼]│ 🎙 [Voice Prov▼] │ 🎨 [Theme ▼] │  ← Provider row
├─────────────────────────────────────────────────────┤
│              ◈  groq:openai/gpt-oss-20b              │  ← Active model label
├──────────────────┬──────────────────────────────────┤
│ 👤 [Profile    ▼]│                      🎯 OCR       │  ← Profile + region picker
├─────────────────────────────────────────────────────┤
│ 👁Auto │⌨ALT│🖱Click│🎙Voice│🔴F9│📋Clip            │  ← Trigger toggles
│  ● Auto  ·  ⌨ ALT  ·  🎙 Voice                      │  ← Active mode status
├─────────────────────────────────────────────────────┤
│ 🎙 Listening… (hold F9 to accumulate)               │  ← Live transcript box
├─────────────────────────────────────────────────────┤
│                                                     │
│   💻 Coding                                         │  ← Question type badge
│   🤖 AI                                             │
│                                                     │
│   Answer streams here in real time…                 │  ← Answer output (scrollable)
│                                                     │
│   ────────────────────────                          │
├─────────────────────────────────────────────────────┤
│ 📸 Snap │ 🗑 Clear │ 📜 History │ 🪪 Context │ 📁 Projects │ ✕ │
├─────────────────────────────────────────────────────┤
│ ↩ Follow: Simpler │ Detail │ Rephrase │ Hint │ 🔁 Fresh │ 🎤 Speak │
├─────────────────────────────────────────────────────┤
│ ✓ 14:32:01   A ──── 👁 ────  [Detailed ▼]  🎙⏱ 2.5 │  ← Status bar
└─────────────────────────────────────────────────────┘
```

---

## UI Elements Reference

### Header Zone

| Element | Description |
|---------|-------------|
| **Drag bar** | `⠿ Host Process \| Ctrl=interact \| ALT=snap` — drag while holding Ctrl |
| **Title** | `👻 GhostOverlay · AI Interview Co-Pilot` |
| **OCR badge** | Shows active OCR engine: `⚡ EasyOCR GPU` / `🖥 EasyOCR CPU` / `🖥 Tesseract OCR` |
| **Model label** | `◈ groq:openai/gpt-oss-20b` — updates live as providers switch |

---

### Provider Row

Three dropdowns side by side:

```
📸 [Groq (fast)     ▼]   🎙 [Groq (fast)     ▼]   🎨 [Liquid Glass ▼]
   OCR provider              Voice provider            Theme picker
```

| Dropdown | Options |
|----------|---------|
| 📸 OCR Provider | Groq (fast), Gemini, Mistral, Ollama (local), LM Studio |
| 🎙 Voice Provider | Groq (fast), Gemini, Mistral, Ollama (local), LM Studio |
| 🎨 Theme | Liquid Glass, Aurora, Cyber Orange, Neo Dark, Glassmorphism |

---

### Profile + OCR Region Row

```
👤 [Gen AI Associate ▼]                          🎯 OCR
```

| Element | Description |
|---------|-------------|
| **Profile combo** | Switches answer persona — Gen AI Associate, ML Engineer, Data Scientist, NLP Engineer, AI Research, General AI |
| **🎯 OCR button** | Opens full-screen drag picker to define a capture region — drag a rectangle, Enter = reset to full screen, Esc = cancel |

---

### Trigger Toggle Row

Six pill-shaped two-state buttons:

```
[ 👁 Auto ]  [ ⌨ ALT ]  [ 🖱 Click ]  [ 🎙 Voice ]  [ 🔴 F9 ]  [ 📋 Clip ]
```

| Toggle | What it does when ON |
|--------|----------------------|
| **👁 Auto** | Polls screen every 1s, fires AI on meaningful change |
| **⌨ ALT** | Press Alt to instantly snap screen and query |
| **🖱 Click** | Right-click anywhere in right half of screen triggers snap |
| **🎙 Voice** | WASAPI loopback — listens to interviewer audio continuously |
| **🔴 F9** | Push-to-talk — hold F9 to record, release to fire AI |
| **📋 Clip** | Watches clipboard — pastes trigger a query automatically |

Active mode status line below shows which triggers are live:
```
● Auto  ·  ⌨ ALT  ·  🎙 Voice
```

---

### Live Transcript Box

Appears when Voice or PTT is active. Shows real-time transcription:

```
🎙 Can you explain the difference between RAG and fine-tuning?  [2.5s]
```

States:
- `⏳ Connecting to AssemblyAI…` — on startup
- `🎙 Ready — listening…` — connected, idle
- `🎙 <live text>  [2.5s]` — accumulating, debounce countdown
- `🔴 Recording… (F9)` — PTT held, red background
- `✓ <full transcript>` — fired to AI

---

### Answer Output Panel

Scrollable rich-text area with live streaming render:

```
📸 manual — 14:32:01 — 312 chars — coding — conf: 87%
┌─────────────────────────────────────────────────────┐
│ 💻 Coding                                           │  ← Question type badge
│ 🤖 AI                                               │
│                                                     │
│  The two-sum problem can be solved in O(n) using    │
│  a hash map:                                        │
│                                                     │
│  ◈ python                                           │
│  ┌─────────────────────────────────────────────┐   │
│  │ def two_sum(nums, target):                  │   │  ← Code block (held safe)
│  │     seen = {}                               │   │
│  │     for i, n in enumerate(nums):            │   │
│  │         if target - n in seen:              │   │
│  │             return [seen[target-n], i]      │   │
│  │         seen[n] = i                         │   │
│  └─────────────────────────────────────────────┘   │
│                                                     │
│  ▸ Time: O(n)  Space: O(n)                         │
│  ────────────────────────                           │
└─────────────────────────────────────────────────────┘
```

**Question type badges:**

| Badge | Type | Color |
|-------|------|-------|
| 🔤 MCQ | Multiple choice | Blue |
| 💻 Coding | Code problems | Green |
| 🔢 Math | Calculations | Amber |
| ✅ True/False | T/F questions | Purple |
| 🌟 Behavioural | STAR format | Pink |
| ⚖ Trade-off | Comparisons | Yellow |
| 📋 Process | How-to / steps | Teal |
| 💡 Conceptual | Theory | Sky blue |
| 🤝 HR | Logistics / salary | Red |
| 🏗 System Design | Architecture | Emerald |
| 📁 Project | Portfolio questions | Violet |
| 🔗 Pipeline | MLOps / data flow | Teal |

---

### Action Button Row

```
[ 📸 Snap ]  [ 🗑 Clear ]  [ 📜 History ]  [ 🪪 Context ]  [ 📁 Projects ]  [ ✕ ]
```

| Button | Action |
|--------|--------|
| **📸 Snap** | Manually capture screen and query AI |
| **🗑 Clear** | Clear output panel + flush answer cache |
| **📜 History** | Show all Q&A pairs from this session |
| **🪪 Context** | Edit candidate name, company, role, resume, JD, notes |
| **📁 Projects** | Open project portfolio editor (name, stack, architecture, outcomes) |
| **✕** | Close overlay and save session history to `history/` |

---

### Follow-up Row

```
↩ Follow:  [ Simpler ]  [ Detail ]  [ Rephrase ]  [ Hint ]  [ 🔁 Fresh ]    [ 🎤 Speak ]
```

| Button | Prompt modifier |
|--------|----------------|
| **Simpler** | Re-answer in plain language, no jargon |
| **Detail** | More depth, examples, edge cases |
| **Rephrase** | Different angle / perspective |
| **Hint** | One key insight only |
| **🔁 Fresh** | Bypass cache, get a completely new response |
| **🎤 Speak** | Toggle — reformats answers as natural spoken sentences for reading aloud |

---

### Status Bar

```
✓ 14:32:01    A ──── 👁 ────    [ Detailed ▼ ]    🎙⏱  2.5
```

| Element | Description |
|---------|-------------|
| **Status text** | `✓ time` / `⏳ model t=0.1 🧠 4t 🎤` / `⚠ error` |
| **A slider** | Font size — 10px to 22px |
| **👁 slider** | Window opacity — 20% to 100% |
| **Answer length** | Auto / Concise / Standard / Detailed / Exhaustive |
| **🎙⏱ input** | Voice debounce seconds — how long to wait after speech before firing AI |

---

## Themes

Five built-in themes, switchable live from the 🎨 dropdown or via `config.ini`:

---

### Liquid Glass *(default)*
> Deep space violet — glowing purple rim, electric cyan accents

```
Panel:      rgba(14,18,32,238)     — deep navy glass
Rim:        rgba(100,80,220,160)   — violet border glow
Accent:     #7C6FFF                — soft purple
Accent2:    #00D4FF                — electric cyan
Output bg:  rgba(6,8,18,220)       — near-black
Scrollbar:  rgba(100,80,220,150)   — violet
```

---

### Aurora
> Arctic teal — bioluminescent green-cyan on deep ocean dark

```
Panel:      rgba(10,16,28,240)     — deep ocean
Rim:        rgba(0,210,180,140)    — teal border
Accent:     #00D4B8                — aurora teal
Accent2:    #40FFB0                — bright mint
Output bg:  rgba(5,10,14,220)      — abyss dark
Scrollbar:  rgba(0,200,160,150)    — teal
```

---

### Cyber Orange
> Neon orange on carbon black — hacker terminal energy

```
Panel:      rgba(18,14,10,240)     — carbon black
Rim:        rgba(255,120,20,150)   — neon orange border
Accent:     #FF7814                — hot orange
Accent2:    #FFB830                — amber gold
Output bg:  rgba(8,6,4,220)        — pure black
Scrollbar:  rgba(255,120,20,150)   — orange
```

---

### Neo Dark
> Electric cyan on midnight — clean cyberpunk blue

```
Panel:      rgba(16,16,20,242)     — midnight slate
Rim:        rgba(60,200,255,130)   — electric cyan border
Accent:     #00C8FF                — neon blue
Accent2:    #40E0FF                — ice blue
Output bg:  rgba(5,8,14,220)       — deep black
Scrollbar:  rgba(0,180,255,150)    — cyan
```

---

### Glassmorphism *(new)*
> Frosted glass cards — translucent white panels, purple/cyan blob palette

```
Panel:      rgba(255,255,255,18)   — frosted white glass (7% opacity)
Rim:        rgba(255,255,255,45)   — bright glass edge
Accent:     #C084FC                — soft violet (blob purple)
Accent2:    #67E8F9                — icy cyan (blob blue)
Buttons:    rgba(255,255,255,12)   — ghost glass (barely-there fill)
Output bg:  rgba(15,10,35,200)     — deep purple well
Scrollbar:  rgba(192,132,252,130)  — violet
```

Inspired by the frosted glass UI trend — translucent panels with blurred backgrounds, white text, and soft gradient blob accents.

---

## Hotkeys

| Hotkey | Action |
|--------|--------|
| `Alt` | Snap screen → query AI |
| `F9` (hold) | Push-to-talk record |
| `Ctrl+Shift+H` | Panic hide / show overlay |
| `Ctrl+↓` | Scroll output down |
| `Ctrl+↑` | Scroll output up |
| `Ctrl` (hold) | Enable drag + mouse interaction |

**Extended hotkeys** (configurable in `[HotkeyExtras]`):

| Hotkey | Action |
|--------|--------|
| `Ctrl+Shift+C` | Clear output |
| `Ctrl+Shift+Y` | Copy last answer to clipboard |
| `Ctrl+=` | Font size up |
| `Ctrl+-` | Font size down |
| `Ctrl+Shift+T` | Cycle theme |
| `Ctrl+Shift+↑` | Opacity up |
| `Ctrl+Shift+↓` | Opacity down |
| `Ctrl+Shift+V` | Toggle voice |
| `Ctrl+Shift+S` | Toggle speak mode |

---

## AI Providers

| Provider | Speed | Free Tier | Best For |
|----------|-------|-----------|----------|
| **Groq** | ⚡ 877 t/s | 3 keys × 200K TPD | Voice, real-time |
| **Gemini** | ✨ Fast | 3 keys × 1500 req/day | Quality, coding |
| **Cerebras** | ⚡ 1800 t/s | Free tier | Ultra-fast fallback |
| **NVIDIA NIM** | Fast | 1000 free credits | 100+ models |
| **OpenRouter** | Varies | 50 req/day free | 27+ free models |
| **Mistral** | Fast | Free tier | Coding, multilingual |
| **Ollama** | Local | Unlimited | Offline / privacy |
| **LM Studio** | Local | Unlimited | Custom models |

Per-use-case model routing:
- **Voice** → fastest model (sub-second TTFT)
- **Coding / System Design** → highest quality model
- **General OCR** → balanced model

---

## Answer Modes

### Answer Length
Set via dropdown or `config.ini → [UI] answer_length`:

| Mode | Tokens | Use |
|------|--------|-----|
| Auto | Per question type | Smart budget |
| Concise | 256 | Quick answers |
| Standard | 512 | Balanced |
| Detailed | 1024 | Full explanation |
| Exhaustive | 2048 | Deep dive |

### Speak Mode 🎤
When ON, answers are reformatted as natural spoken sentences:
- First-person, confident, conversational
- No tables, no LaTeX, no raw URLs
- Bold key technical terms
- Ends with a confident closing sentence

---

## OCR Engine

| Engine | Condition | Speed |
|--------|-----------|-------|
| EasyOCR (GPU) | CUDA GPU detected | Fastest |
| EasyOCR (CPU) | No GPU, EasyOCR installed | Fast |
| Tesseract | Fallback | Moderate |

Dark background auto-detection — code editors and terminals are automatically inverted before OCR so light-on-dark text reads correctly.

---

## Session Features

### Context Editor (`🪪 Context`)
Inject candidate info into every AI prompt:
- Name, Company, Role
- Resume summary (800 chars)
- Job description (600 chars)
- Custom notes

### Project Portfolio (`📁 Projects`)
Full editor for your real projects — injected into Project / System Design / Pipeline answers:
- Name, tagline, tech stack
- Architecture, design decisions
- Challenges & solutions, outcomes
- Tags for smart matching

### History (`📜 History`)
All Q&A pairs from the session, saved to `history/history_YYYY-MM-DD_HH-MM-SS.md` on close.

### Answer Cache
LRU cache (40 entries) — near-duplicate questions get instant replay with `⚡ CACHED` badge. Cleared by `🗑 Clear` or `🔁 Fresh`.

---

## Configuration

All settings live in `config.ini` — no code changes needed.

**Key sections:**

| Section | Controls |
|---------|----------|
| `[UI]` | Theme, font, speak mode, voice on, answer length, animations |
| `[Overlay]` | Width, height, opacity, corner radius, border, position |
| `[Hotkeys]` | Snap key, PTT key, recapture key |
| `[HotkeyExtras]` | 11 additional shortcuts |
| `[Voice]` | Debounce, silence gate, buffer size, chunk size |
| `[Tokens]` | Per-question-type token budgets |
| `[Temperature]` | Per-question-type LLM temperatures |
| `[OCRQuality]` | Min chars, alpha ratio, dark threshold |
| `[Cache]` | Max size, similarity threshold |
| `[Paths]` | History dir, screenshot dir |
| `[Streaming]` | Chunk render interval, code block buffering |
| `[Memory]` | Max turns, session persistence |
| `[Notifications]` | Toast messages for rate limits, cache hits |
| `[Logging]` | Level, file logging, query/response logging |

---

## Installation

```bash
git clone https://github.com/your-username/ghost-overlay
cd ghost-overlay
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Add your API keys to `config.ini`, then:

```bash
python ghost_merged.py
```

> Requires Windows 10 build 19041+ for `WDA_EXCLUDEFROMCAPTURE` stealth.  
> Run as Administrator for full hotkey capture.

---

## Stealth

The overlay is excluded from all screen capture software via the Windows `WDA_EXCLUDEFROMCAPTURE` display affinity flag. It is also click-through by default — hold `Ctrl` to interact.

Window title is set to `Host Process` by default (configurable via `[System] stealth_title`).

---

<div align="center">

*Built for speed. Designed to disappear.*

</div>
