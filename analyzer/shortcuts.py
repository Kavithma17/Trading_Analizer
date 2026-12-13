"""Put "Futures Scanner" and "Stop Futures Scanner" icons on the Windows desktop.

python -m analyzer.shortcuts
The start icon runs the dashboard with no window, opens it in the browser and starts the
4h schedule. Clicking it again just opens the page.
"""
import struct
import subprocess
import sys

from . import config as C

ICON = C.ROOT / "web" / "scanner.ico"


def make_icon(path, size=32):
    """A small blue square with a white rising line, saved as a Windows .ico file."""
    blue, white = (0xC2, 0x5F, 0x1D, 0xFF), (0xFF, 0xFF, 0xFF, 0xFF)  # BGRA
    points = [(5, 23), (12, 16), (18, 20), (27, 9)]
    pixels = []
    for y in range(size - 1, -1, -1):  # .ico rows go from the bottom up
        for x in range(size):
            corner = min(x, size - 1 - x) + min(y, size - 1 - y)
            if corner < 3:
                pixels.append((0, 0, 0, 0))  # rounded corners
                continue
            on_line = False
            for (x1, y1), (x2, y2) in zip(points, points[1:]):
                if x1 <= x <= x2:
                    line_y = y1 + (y2 - y1) * (x - x1) / (x2 - x1)
                    on_line |= abs(y - line_y) <= 1.6
            pixels.append(white if on_line else blue)
    image = b"".join(bytes(p) for p in pixels)
    mask = bytes(size * size // 8)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(image) + len(mask), 0, 0, 0, 0)
    body = header + image + mask
    path.write_bytes(struct.pack("<HHH", 0, 1, 1)
                     + struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(body), 22) + body)


def make_shortcut(name, arguments):
    pythonw = C.ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if not pythonw.exists():
        pythonw = sys.executable.replace("python.exe", "pythonw.exe")
    script = (
        "$d = [Environment]::GetFolderPath('Desktop');"
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d '{name}.lnk'));"
        f"$s.TargetPath = '{pythonw}'; $s.Arguments = '{arguments}';"
        f"$s.WorkingDirectory = '{C.ROOT}'; $s.IconLocation = '{ICON}';"
        "$s.Description = 'Futures Scanner (paper trading research)'; $s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)


def main():
    make_icon(ICON)
    make_shortcut("Futures Scanner", "-m analyzer.server")
    make_shortcut("Stop Futures Scanner", "-m analyzer.server --stop")
    print('Added "Futures Scanner" and "Stop Futures Scanner" to your desktop.')


if __name__ == "__main__":
    main()
