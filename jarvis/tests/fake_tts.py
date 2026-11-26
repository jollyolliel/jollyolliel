import sys, wave
text = sys.stdin.read()
w = wave.open(sys.argv[1], "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050)
w.writeframes(b"\x10\x00" * (22050 // 2 + len(text)))   # ~0.5 s + a little; 22.05 kHz so ffmpeg must resample
