#!/usr/bin/env python3
"""
Audio Device Lister — Find the correct device index for voice capture

This script lists all available audio devices on your system.
Use it to find the device index for browser audio capture (usually device 3).

Usage:
    python list_audio_devices.py
"""

try:
    import pyaudiowpatch as p
except ImportError:
    print("❌ PyAudioWPatch not installed")
    print("Install: pip install PyAudioWPatch")
    exit(1)

print("=" * 70)
print("Audio Devices on Your System")
print("=" * 70)

audio = p.PyAudio()

print(f"\nTotal devices: {audio.get_device_count()}\n")

for i in range(audio.get_device_count()):
    try:
        info = audio.get_device_info_by_index(i)
        
        # Device type indicators
        is_input = info['maxInputChannels'] > 0
        is_output = info['maxOutputChannels'] > 0
        is_loopback = info.get('isLoopbackDevice', False)
        
        # Type string
        types = []
        if is_loopback:
            types.append("🔄 LOOPBACK")
        if is_input:
            types.append("🎤 INPUT")
        if is_output:
            types.append("🔊 OUTPUT")
        
        type_str = " | ".join(types) if types else "❓ UNKNOWN"
        
        # Highlight device 3 (common browser audio capture)
        prefix = ">>> " if i == 3 else "    "
        
        print(f"{prefix}Device {i}: {info['name']}")
        print(f"    Type: {type_str}")
        print(f"    Channels: In={info['maxInputChannels']}, Out={info['maxOutputChannels']}")
        print(f"    Sample Rate: {int(info['defaultSampleRate'])} Hz")
        
        if i == 3:
            print(f"    ⭐ This is likely your browser audio capture device!")
        
        print()
        
    except Exception as e:
        print(f"    Device {i}: Error reading info - {e}\n")

audio.terminate()

print("=" * 70)
print("Configuration Instructions")
print("=" * 70)
print("\n1. Find the device you want to capture from above")
print("2. Note its device number (e.g., 3)")
print("3. Edit config.ini:")
print("   [AssemblyAI]")
print("   device_index = 3  # Replace 3 with your device number")
print("\n4. Use -1 for auto-detect WASAPI loopback (default)")
print("\nFor browser audio (Zoom, Teams, Meet), device 3 is usually correct.")
print("=" * 70)
