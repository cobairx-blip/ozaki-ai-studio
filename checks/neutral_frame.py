"""Create a simple synthetic ocean test frame without downloads or model calls."""
from pathlib import Path
import math
from PIL import Image, ImageDraw

def create(destination):
    image = Image.new('RGB', (640, 384))
    draw = ImageDraw.Draw(image)
    for y in range(384):
        color = (126 + y // 12, 177 + y // 20, 202 + y // 32) if y < 182 else (35, 99 + (y-182)//13, 126 + (y-182)//14)
        draw.line((0, y, 639, y), fill=color)
    for row in range(6):
        base = 211 + 26*row
        points = [(x, int(base + 3*math.sin(x/31 + row))) for x in range(0,640,4)]
        draw.line(points, fill=(123,178,184), width=2)
    path = Path(destination)
    if path.exists():
        raise FileExistsError(path)
    image.save(path, format='PNG')

if __name__ == '__main__':
    import sys
    if len(sys.argv) != 2:
        raise SystemExit('Usage: neutral_frame.py NEW_FILE.png')
    create(sys.argv[1])
