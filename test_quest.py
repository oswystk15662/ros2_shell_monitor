"""Check the terminal QR with /usr/bin/python3 -I test_quest.py."""
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np

url = "http://192.168.1.1:8765/#panel?key=" + "ab" * 16
result = subprocess.run([sys.executable, "-I", Path(__file__).with_name("quest_qr.py")],
                        input=url, text=True, capture_output=True, check=True)
pixels = []
for row in result.stdout.splitlines():
    blocks = row.removeprefix("\033[30;107m").removesuffix("\033[0m")
    for bit in (1, 2):
        pixels.append([255 if "█▄▀ ".index(c) & bit else 0 for c in blocks])
image = np.array(pixels, dtype=np.uint8).repeat(10, 0).repeat(10, 1)
assert cv2.QRCodeDetector().detectAndDecode(image)[0] == url
print("PASS Quest QR round trip")
