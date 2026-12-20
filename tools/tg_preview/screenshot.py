"""Screenshot gallery pages with headless Chrome, trimmed to content. Usage: screenshot.py PAGES_DIR PNG_DIR [names...]"""
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageChops

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"


def shot(html_path: Path, png_path: Path, height: int = 9000):
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                    f"--window-size=420,{height}", f"--screenshot={png_path}", html_path.resolve().as_uri()],
                   check=True, capture_output=True, timeout=120)
    im = Image.open(png_path).convert("RGB")
    bg = Image.new("RGB", im.size, im.getpixel((2, im.height - 2)))
    box = ImageChops.difference(im, bg).getbbox()
    if box:
        im = im.crop((0, 0, im.width, min(im.height, box[3] + 16)))
    im.save(png_path)
    return im.size


if __name__ == "__main__":
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    dst.mkdir(parents=True, exist_ok=True)
    names = sys.argv[3:] or [p.stem for p in sorted(src.glob("*.html")) if p.stem != "index"]
    for n in names:
        print(n, shot(src / f"{n}.html", dst / f"{n}.png"))
