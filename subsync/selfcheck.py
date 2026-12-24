"""Check that this PC has what SubSync needs. Run: python -m subsync.selfcheck"""
import sys

try:
    import numpy as np

    from . import stremio
    from .audio import FRAME, SpeechDetector, find_tool
    SpeechDetector()(np.zeros(FRAME * 2, np.float32))
except ImportError as e:
    print(f"A part of Windows is missing ({e}).\nInstall https://aka.ms/vs/17/release/vc_redist.x64.exe and start setup again.")
    sys.exit(1)
try:
    find_tool("ffmpeg"), find_tool("ffprobe")
except FileNotFoundError as e:
    print(f"{e}. It comes with the Stremio desktop app. Install that from https://www.stremio.com and start setup again.")
    sys.exit(1)
if not stremio.storage_folders():
    print("Stremio was not used on this PC yet. Start the Stremio desktop app once, then start setup again.")
    sys.exit(1)
print("Check passed.")
