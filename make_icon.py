"""Generate icon.ico (a simple thermometer) for the Windows exe. Needs Pillow."""

from PIL import Image, ImageDraw

S = 256
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((8, 8, S - 8, S - 8), radius=56, fill=(30, 31, 34, 255))
# thermometer: tube + bulb
d.rounded_rectangle((104, 36, 152, 176), radius=24, fill=(232, 232, 232, 255))
d.ellipse((84, 150, 172, 238), fill=(232, 232, 232, 255))
d.rounded_rectangle((118, 80, 138, 180), radius=10, fill=(255, 138, 61, 255))
d.ellipse((98, 164, 158, 224), fill=(255, 138, 61, 255))
for y in (60, 84, 108, 132):
    d.line((160, y, 180, y), fill=(154, 156, 163, 255), width=6)
img.save("icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("wrote icon.ico")
