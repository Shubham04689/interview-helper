# Voice Debugging Guide

## Issue Summary
Voice mode not showing live transcription and not capturing audio from browser.

## Root Cause Found
**Device 3 is NOT the loopback device!**

From device listing:
- Device 3: Speakers (Realtek(R) Audio) — OUTPUT only, NOT loopback
- **Device 10: Speakers (Realtek(R) Audio) [Loopback]** — This is the correct device!

## Fix Applied
Updated `config.ini`:
```ini
[AssemblyAI]
device_index = 10  # Changed from 3 to 10
```

## Debug Features Added

The code now prints detailed debug messages to console:

### When Voice Mode Starts
```
[UI] Starting voice worker with device_index=10, language=en
[VOICE] Using device 10: Speakers (Realtek(R) Audio) [Loopback]
[VOICE] Loopback: True
[VOICE] Input channels: 2
[VOICE] Opening stream: rate=48000, channels=2, chunk=4800
[VOICE] Stream opened successfully
[UI] Voice worker started, transcript label visible
```

### When Audio is Detected
```
[VOICE] Audio detected: RMS=0.0234
[VOICE] Audio detected: RMS=0.0456
```

### When Transcription Happens
```
[VOICE] Partial: Hello, can you hear me?
[UI] Partial transcript received: Hello, can you hear me?
[VOICE] Final: Hello, can you hear me?
[UI] Final transcript received: Hello, can you hear me?
[UI] Starting query with transcript
```

## Testing Steps

### 1. Run the Application
```bash
python main.py
```

Watch the console for debug messages.

### 2. Enable Voice Mode
Click the **🎙 Voice** button in the UI.

Expected console output:
```
[UI] Starting voice worker with device_index=10, language=en
[VOICE] Using device 10: Speakers (Realtek(R) Audio) [Loopback]
...
[UI] Voice worker started, transcript label visible
```

### 3. Play Audio in Browser
Open YouTube, Zoom, Teams, or any browser audio.

Expected console output:
```
[VOICE] Audio detected: RMS=0.0234
[VOICE] Audio detected: RMS=0.0456
```

If you see this, audio capture is working!

### 4. Speak or Play Speech
Play a video with speech or join a test call.

Expected console output:
```
[VOICE] Partial: This is a test
[UI] Partial transcript received: This is a test
```

Expected UI:
- Blue transcript box appears below trigger buttons
- Shows: "🎙 This is a test"

### 5. Wait for Speech to End
When speech stops, AssemblyAI sends final transcript.

Expected console output:
```
[VOICE] Final: This is a test
[UI] Final transcript received: This is a test
[UI] Starting query with transcript
```

Expected UI:
- Transcript box shows: "✓ This is a test"
- AI starts processing the question

## Troubleshooting

### No "[VOICE] Using device..." message
- Voice mode not starting
- Check if AssemblyAI API key is valid
- Check console for error messages

### "[VOICE ERROR] Device 10 not found"
- Device index wrong for your system
- Run: `python test_devices.py`
- Find the device with `Loopback: True`
- Update `device_index` in config.ini

### No "[VOICE] Audio detected" messages
- Audio not being captured
- Possible causes:
  1. No audio playing in browser
  2. System audio muted
  3. Wrong device selected
  4. Loopback device not working

**Fix:**
1. Play audio in browser (YouTube, etc.)
2. Check system volume is not muted
3. Run `python test_devices.py` to verify device
4. Try device_index = -1 for auto-detect

### "[VOICE] Audio detected" but no transcription
- Audio captured but not sent to AssemblyAI
- Possible causes:
  1. No internet connection
  2. AssemblyAI API key invalid
  3. WebSocket connection failed

**Fix:**
1. Check internet connection
2. Verify API key in config.ini
3. Check console for "[VOICE ERROR]" messages

### Transcription in console but not in UI
- Signal connection issue
- Check console for "[UI] Partial transcript received"
- If missing, signal not connected properly

**Fix:**
1. Restart the application
2. Check console for "[UI] Voice worker started"
3. Verify transcript_lbl is visible

### Transcript box not visible
- UI element hidden or not created
- Check console for "[UI] Voice worker started, transcript label visible"

**Fix:**
1. Ensure voice mode is enabled (button should be green)
2. Check if transcript_lbl exists in UI
3. Restart application

## Quick Diagnostic Commands

### List all devices
```bash
python test_devices.py
```

### Test audio capture (10 seconds)
```bash
python test_voice.py
```
Play audio in browser during the test.

### Check config
```bash
python -c "import configparser; c=configparser.ConfigParser(); c.read('config.ini'); print(f'Device: {c.get(\"AssemblyAI\", \"device_index\")}'); print(f'Language: {c.get(\"AssemblyAI\", \"language\")}'); print(f'API Key: {c.get(\"AssemblyAI\", \"api_key\")[:20]}...')"
```

## Expected Behavior

### When Working Correctly

1. **Voice mode enabled**
   - Console: `[UI] Starting voice worker...`
   - Console: `[VOICE] Using device 10...`
   - Console: `[VOICE] Stream opened successfully`
   - UI: Blue transcript box appears (may be empty)

2. **Audio playing**
   - Console: `[VOICE] Audio detected: RMS=0.0234` (repeated)
   - No UI change yet (waiting for speech)

3. **Speech detected**
   - Console: `[VOICE] Partial: [text]` (updates in real-time)
   - UI: Transcript box shows "🎙 [text]" (updates live)

4. **Speech ends**
   - Console: `[VOICE] Final: [text]`
   - Console: `[UI] Final transcript received: [text]`
   - Console: `[UI] Starting query with transcript`
   - UI: Transcript box shows "✓ [text]"
   - UI: AI answer appears in main window

## Common Issues and Solutions

### Issue: Device 10 doesn't exist on my system
**Solution:** Run `python test_devices.py` and find the device with `Loopback: True`. Update `device_index` in config.ini.

### Issue: Multiple loopback devices
**Solution:** Try each one. Usually the one matching your default output device works best.

### Issue: No loopback devices found
**Solution:** 
1. Check if you're on Windows (WASAPI loopback is Windows-only)
2. Update audio drivers
3. Use `device_index = -1` for auto-detect
4. As last resort, use mic fallback (will capture your voice too)

### Issue: Hindi not transcribing
**Solution:**
1. Verify `language = hi` in config.ini
2. Try `language = auto` for auto-detection
3. Check AssemblyAI dashboard for language support

### Issue: Transcription too slow
**Solution:**
1. Check internet speed
2. Reduce `CHUNK_MS` in code (default: 100ms)
3. Increase `MIN_CHARS` to reduce false triggers

### Issue: Too many false triggers
**Solution:**
1. Increase `MIN_CHARS` (default: 15)
2. Increase `SILENCE_RATIO` (default: 0.015)
3. Use specific language instead of auto-detect

## Success Indicators

✅ Console shows device connection
✅ Console shows audio detection
✅ Console shows partial transcripts
✅ UI shows blue transcript box
✅ UI updates in real-time
✅ Console shows final transcript
✅ AI responds to transcript

If all above work, voice mode is functioning correctly!

## Still Not Working?

1. Check all console output for "[VOICE ERROR]" or "[UI]" messages
2. Run `python test_voice.py` to isolate audio capture
3. Verify AssemblyAI API key at https://www.assemblyai.com/dashboard
4. Check AssemblyAI service status
5. Try `device_index = -1` for auto-detect
6. Try different loopback devices from `test_devices.py`

## Contact Info

If issues persist, provide:
1. Full console output from startup to error
2. Output of `python test_devices.py`
3. Output of `python test_voice.py` (with audio playing)
4. config.ini settings (hide API key)
