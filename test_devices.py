import pyaudiowpatch as p

audio = p.PyAudio()
print(f"Total devices: {audio.get_device_count()}\n")

for i in range(audio.get_device_count()):
    info = audio.get_device_info_by_index(i)
    is_loopback = info.get('isLoopbackDevice', False)
    print(f"Device {i}: {info['name']}")
    print(f"  Loopback: {is_loopback}")
    print(f"  Input channels: {info['maxInputChannels']}")
    print(f"  Output channels: {info['maxOutputChannels']}")
    print(f"  Sample rate: {int(info['defaultSampleRate'])} Hz")
    print()

audio.terminate()
