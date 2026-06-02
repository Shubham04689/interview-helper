# Voice Setup Guide — Quick Start

## 🎯 Goal
Capture interviewer's voice from browser (Zoom, Teams, Meet) and get ultra-fast AI responses with live transcription display.

## ⚡ Quick Setup (3 Steps)

### 1. Install Dependencies
```bash
pip install -r requirements.txt
```

### 2. Configure AssemblyAI
Edit `config.ini`:
```ini
[AssemblyAI]
api_key = YOUR_API_KEY_HERE          # Get from https://www.assemblyai.com/dashboard/signup
device_index = 3                      # Device 3 = browser audio (common)
language = en                         # en=English, hi=Hindi, auto=Auto-detect
```

### 3. Run the App
```bash
python main.py
```

Click the **🎙 Voice** button to enable voice mode.

---

## 🔍 Finding Your Audio Device

If device 3 doesn't work, run:
```bash
python list_audio_devices.py
```

This shows all audio devices. Look for:
- **🔄 LOOPBACK** devices (capture system audio)
- Device with "Speakers" or "Headphones" in the name
- Usually device 3 for browser audio

Update `device_index` in config.ini with the correct number.

---

## 🌍 Language Support

### Supported Languages
- **English** (en) — default
- **Hindi** (hi) — fully supported ✓
- Spanish (es)
- French (fr)
- German (de)
- Portuguese (pt)
- Italian (it)
- Japanese (ja)
- Korean (ko)
- Chinese (zh)
- Arabic (ar)
- Russian (ru)
- 100+ more...

### Auto-Detect Mode
Set `language = auto` in config.ini for automatic language detection.

---

## 📺 UI Features

### Live Transcription Box
When voice mode is active, you'll see a blue box showing:
- **🎙 [text]** — Partial transcript (live, as interviewer speaks)
- **✓ [text]** — Final transcript (triggers AI response)

The box automatically:
- Appears when voice mode is enabled
- Updates in real-time as speech is detected
- Hides when voice mode is disabled

### Status Messages
- **🎙 Device 3: [name]** — Audio device connected
- **🎙 Language: English** — Transcription language
- **🎙 Connected to AssemblyAI** — Streaming active
- **🎙 [partial text]...** — Live transcription in progress
- **🎙 ✓ [final text]...** — Final transcript received

---

## 🎤 How It Works

```
Interviewer speaks in browser
         ↓
Device 3 captures audio (no mic!)
         ↓
Sent to AssemblyAI (streaming)
         ↓
Partial transcripts → UI (live)
         ↓
Final transcript → AI query (instant)
         ↓
Answer appears in main window
```

**Key Points:**
- Only captures interviewer's voice (from browser/system audio)
- Your microphone is NOT captured
- Works with any video call platform (Zoom, Teams, Meet, etc.)
- Ultra-fast response (no 3-second delay)

---

## ⚙️ Configuration Options

### Device Index
```ini
device_index = -1    # Auto-detect WASAPI loopback (default output)
device_index = 3     # Specific device (browser audio)
device_index = 5     # Another specific device
```

### Language
```ini
language = en        # English only
language = hi        # Hindi only
language = es        # Spanish only
language = auto      # Auto-detect (any language)
```

### Advanced (in code)
```python
SAMPLE_RATE   = 16000   # Audio sample rate (don't change)
CHUNK_MS      = 100     # Send audio every 100ms
MIN_CHARS     = 15      # Minimum transcript length to trigger AI
SILENCE_RATIO = 0.015   # Silence detection threshold
```

---

## 🐛 Troubleshooting

### No audio captured
1. Run `python list_audio_devices.py`
2. Find the device for browser/system audio
3. Update `device_index` in config.ini
4. Restart the app

### Wrong language detected
- Set specific language code (e.g., `language = hi` for Hindi)
- Don't use `auto` if you want a specific language

### Transcription not showing in UI
- Check voice mode is enabled (🎙 Voice button should be green)
- Look for the blue transcript box below the trigger buttons
- Check status bar for connection messages

### AI not responding
- Ensure transcript is at least 15 characters
- Check status bar for "🎙 ✓ [text]" (final transcript)
- Verify internet connection
- Check AssemblyAI API key is valid

### Hindi not working
- AssemblyAI supports Hindi natively
- Set `language = hi` in config.ini
- Verify API key has multilingual access
- Try `language = auto` for auto-detection

---

## 💰 API Costs

**AssemblyAI Pricing:**
- Free tier: 5 hours/month
- Real-time streaming: $0.00025/second (~$0.015/minute)
- Typical 1-hour interview: ~$0.90

**Tips to save credits:**
- Only enable voice mode during actual interview
- Silence detection skips silent audio (no charge)
- Disable voice mode when not needed

---

## 🚀 Best Practices

1. **Test before interview**: Enable voice mode and speak to verify transcription works
2. **Check device**: Run list_audio_devices.py to confirm correct device
3. **Set language**: Use specific language code for better accuracy
4. **Monitor UI**: Watch the live transcription box to ensure audio is captured
5. **Disable when done**: Turn off voice mode to save API credits

---

## 📞 Support

If you encounter issues:
1. Check the blue transcript box for live updates
2. Check status bar for error messages
3. Run `python list_audio_devices.py` to verify device
4. Check AssemblyAI dashboard for usage/errors
5. Review console output for detailed logs

---

## 🎓 Example Configurations

### English Interview (Browser Audio)
```ini
[AssemblyAI]
api_key = abc123...
device_index = 3
language = en
```

### Hindi Interview (Auto-detect Device)
```ini
[AssemblyAI]
api_key = abc123...
device_index = -1
language = hi
```

### Multilingual Interview (Specific Device)
```ini
[AssemblyAI]
api_key = abc123...
device_index = 3
language = auto
```

---

## ✅ Checklist

Before your interview:
- [ ] AssemblyAI API key added to config.ini
- [ ] Device index configured (run list_audio_devices.py if unsure)
- [ ] Language set correctly
- [ ] Dependencies installed (pip install -r requirements.txt)
- [ ] Test voice mode (enable and speak to verify transcription)
- [ ] Live transcription box appears and updates
- [ ] AI responds to test question

You're ready! 🎉
