"""Render the private Quest panel URL supplied on stdin."""
import sys
import cv2

qr = cv2.QRCodeEncoder_create().encode(sys.stdin.read())
# OpenCV includes two white modules. Add two more and pad to an even height.
qr = cv2.copyMakeBorder(qr, 2, 3, 2, 2, cv2.BORDER_CONSTANT, value=255)
for top, bottom in zip(qr[::2], qr[1::2]):
    row = "".join("█▄▀ "[int(a > 0) + 2 * int(b > 0)] for a, b in zip(top, bottom))
    print("\033[30;107m" + row + "\033[0m")
