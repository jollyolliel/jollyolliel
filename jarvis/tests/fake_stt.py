import sys, wave
w = wave.open(sys.argv[1])
print(f"heard {w.getnframes()} frames")
