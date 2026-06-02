"""
Test voice capture to debug issues
"""
import pyaudiowpatch as p
import numpy as np
import time

# Configuration
DEVICE_INDEX = 10  # Device 10: Speakers (Realtek(R) Audio) [Loopback]
SAMPLE_RATE = 16000
CHUNK_MS = 100

print("=" * 70)
print("Voice Capture Test")
print("=" * 70)

audio = p.PyAudio()

# Get device info
device = audio.get_device_info_by_index(DEVICE_INDEX)
print(f"\nUsing Device {DEVICE_INDEX}:")
print(f"  Name: {device['name']}")
print(f"  Loopback: {device.get('isLoopbackDevice', False)}")
print(f"  Input channels: {device['maxInputChannels']}")
print(f"  Sample rate: {int(device['defaultSampleRate'])} Hz")

dev_rate = int(device["defaultSampleRate"])
dev_ch = device["maxInputChannels"]
chunk_size = int(dev_rate * CHUNK_MS / 1000)

print(f"\nOpening audio stream...")
print(f"  Chunk size: {chunk_size} samples")
print(f"  Channels: {dev_ch}")
print(f"  Rate: {dev_rate} Hz")

try:
    stream = audio.open(
        format=p.paFloat32,
        channels=dev_ch,
        rate=dev_rate,
        input=True,
        input_device_index=DEVICE_INDEX,
        frames_per_buffer=chunk_size,
    )
    
    print("\n✓ Stream opened successfully!")
    print("\nListening for 10 seconds...")
    print("Play some audio in your browser to test...\n")
    
    start_time = time.time()
    max_rms = 0
    total_chunks = 0
    non_silent_chunks = 0
    
    while time.time() - start_time < 10:
        raw = stream.read(chunk_size, exception_on_overflow=False)
        arr = np.frombuffer(raw, dtype=np.float32)
        
        # Stereo → mono
        if dev_ch > 1:
            arr = arr.reshape(-1, dev_ch).mean(axis=1)
        
        # Calculate RMS
        rms = float(np.sqrt(np.mean(arr ** 2)))
        max_rms = max(max_rms, rms)
        total_chunks += 1
        
        if rms > 0.015:  # Silence threshold
            non_silent_chunks += 1
            print(f"[{time.time() - start_time:.1f}s] Audio detected! RMS: {rms:.4f}")
    
    stream.stop_stream()
    stream.close()
    
    print("\n" + "=" * 70)
    print("Test Results")
    print("=" * 70)
    print(f"Total chunks: {total_chunks}")
    print(f"Non-silent chunks: {non_silent_chunks}")
    print(f"Max RMS: {max_rms:.4f}")
    
    if non_silent_chunks == 0:
        print("\n⚠ WARNING: No audio detected!")
        print("Possible issues:")
        print("  1. No audio playing in browser")
        print("  2. Wrong device selected")
        print("  3. System audio muted")
        print("  4. Loopback device not working")
    else:
        print(f"\n✓ Audio capture working! Detected {non_silent_chunks} chunks with audio")
    
except Exception as exc:
    print(f"\n❌ Error: {exc}")
    import traceback
    traceback.print_exc()

finally:
    audio.terminate()
    print("\nTest complete.")
