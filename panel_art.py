"""High-resolution Telegram photo headers, rendered locally. Pillow is optional."""
from functools import lru_cache
from io import BytesIO
from math import cos, sin, pi

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except ImportError:
    Image = None

INK = '#172333'
SLATE = '#596876'
PAPER = '#F3F5F7'


@lru_cache(maxsize=64)
def font(size, bold=False):
    for name, index in [('/System/Library/Fonts/HelveticaNeue.ttc', 1 if bold else 0),
                        ('DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf', 0),
                        ('C:/Windows/Fonts/arialbd.ttf' if bold else 'C:/Windows/Fonts/arial.ttf', 0)]:
        try: return ImageFont.truetype(name, size, index=index)
        except OSError: continue
    raise OSError('Нет шрифта с кириллицей')


def label(draw, x, y, text, size, color=INK, bold=False, width=None, anchor='lm'):
    f = font(size, bold)
    text = str(text).replace('\n', ' ')
    if width and draw.textlength(text, font=f) > width:
        while text and draw.textlength(text + '…', font=f) > width: text = text[:-1]
        text += '…'
    draw.text((x, y), text, fill=color, font=f, anchor=anchor)


def jpeg(img):
    output = BytesIO()
    img.convert('RGB').save(output, 'JPEG', quality=91, subsampling=0)
    return output.getvalue()


def mix(a, b, f):
    return tuple(round(x + (y - x) * f) for x, y in zip(a, b))


def reel(color):
    # Oblique projection. The two flanges, winding and hub share an axis.
    layer = Image.new('RGBA', (490, 425))
    draw = ImageDraw.Draw(layer)
    try: rgb = tuple(bytes.fromhex(color[:6]))
    except ValueError: rgb = (112, 147, 205)
    if len(rgb) != 3: rgb = (112, 147, 205)
    def disk(cx, radius, fill, ratio=.51, cy=205):
        rx = radius * ratio
        draw.ellipse((cx-rx, cy-radius, cx+rx, cy+radius), fill=fill)
    for x in range(130, 151):
        disk(x, 178, (42+x-130, 52+x-130, 62+x-130))
    disk(151, 176, '#29343D')
    disk(152, 169, '#17202C')
    # Discrete filament turns with a broad highlight across the curved surface.
    for y in range(-145, 146):
        side = 73 * max(0, 1 - (y / 145) ** 2) ** .5
        shine = .68 + .25 * cos((y + 50) / 88) + .16 * cos((y + 48) / 28)
        base = mix(rgb, (10, 18, 25), min(.8, max(0, 1-shine)))
        base = mix(base, (255, 255, 255), max(0, shine-.91) * .95)
        for i in range(0, 201, 4):
            xy = 151 + i - side
            draw.line((xy, 205+y, xy+3, 205+y), fill=base)
            draw.point((xy, 205+y), fill=mix(base, (0, 0, 0), .25))
            draw.point((xy+1, 205+y), fill=mix(base, (255, 255, 255), .16))
    for x in range(330, 351): disk(x, 178, mix((22, 30, 39), (97, 111, 120), (x - 330)/21))
    disk(351, 178, '#1B232E')
    disk(352, 173, '#404B58')
    disk(352, 168, '#28313C')
    disk(352, 153, '#35414B')
    disk(352, 149, '#27313C')
    for i in range(12):
        ang = 2*pi*i/12
        pts = [(352 + .51*r*cos(ang+a), 205+r*sin(ang+a))
               for r, a in ((89, -.12), (140, -.14), (140, .14), (89, .12))]
        draw.polygon(pts, fill='#131F29')
        draw.polygon([(x+2,y+1) for x,y in pts], fill=mix(rgb, (16, 22, 33), .35))
    disk(352, 78, '#1A242E')
    disk(353, 68, '#56616B')
    disk(354, 62, '#202835')
    disk(355, 51, '#101720')
    disk(362, 41, '#313B47')
    disk(369, 29, PAPER)
    return layer.rotate(-13, resample=Image.Resampling.BICUBIC, expand=True)


def spool_card(sp, left, active):
    if Image is None: return
    img = Image.new('RGB', (1080, 480), PAPER)
    d = ImageDraw.Draw(img)
    shadow = Image.new('RGBA', img.size)
    ImageDraw.Draw(shadow).ellipse((650, 383, 1012, 437), fill=(8, 30, 55, 72))
    shadow = shadow.filter(ImageFilter.GaussianBlur(21))
    img.paste(shadow, mask=shadow.getchannel('A'))
    r = reel(sp['color']).resize((509, 464), Image.Resampling.LANCZOS)
    img.paste(r, (563, 12), r)
    label(d, 54, 64, 'НА ПРИНТЕРЕ' if active else 'В ЗАПАСЕ', 30, '#177451' if active else SLATE, True)
    label(d, 54, 144, sp['name'] or sp['type'], 54, INK, True, 532)
    label(d, 54, 207, f"{sp['type']}  ·  № {sp['id']}", 35, SLATE, width=490)
    label(d, 50, 315, f'{max(0, left):.0f} г', 99, INK if left >= 100 else '#AD462A', True, 515)
    net = sp.get('net_g')
    price = sp.get('price_rub')
    bottom = f'{price:g} ₽ за {net:g} г' if price is not None and net else 'Остаток пластика'
    label(d, 54, 419, bottom, 34, SLATE, width=505)
    return jpeg(img)


def status_card(state, name, pct, remaining, end, layer):
    if Image is None: return
    img = Image.new('RGB', (1080, 480), '#142334')
    d = ImageDraw.Draw(img)
    active = state in ('RUNNING', 'PAUSE', 'PREPARE')
    accent = {'PAUSE': '#FFBE6C', 'FAILED': '#FFA491', 'PREPARE': '#A5C5FF'}.get(state, '#7AE3C2')
    state_title = {'RUNNING': 'ПЕЧАТЬ', 'PAUSE': 'ПАУЗА', 'PREPARE': 'ПОДГОТОВКА',
                   'FINISH': 'ГОТОВО', 'FAILED': 'ОСТАНОВЛЕНО', 'IDLE': 'СВОБОДЕН'}.get(state, 'ЖДУ ДАННЫЕ')
    d.rounded_rectangle((56, 51, 78, 73), radius=11, fill=accent)
    label(d, 96, 62, state_title, 32, accent, True)
    label(d, 54, 145, name or 'Bambu Lab A1', 48, '#F3F8FF', True, 570)
    label(d, 51, 253, remaining if active or state == 'FINISH' else 'Bambu A1', 78, '#F3F8FF', True, 555)
    label(d, 54, 336, end, 35, '#C7D4E2', width=570)
    label(d, 54, 412, layer, 34, '#A3B8CF', width=576)
    x, y, radius = 834, 240, 175
    for i in range(60):
        a = 2*pi*i/60
        r = radius+23 if i%5 else radius+31
        d.line((x+(radius+15)*cos(a), y+(radius+15)*sin(a), x+r*cos(a), y+r*sin(a)), '#567083', 3)
    bounds = (x-radius, y-radius, x+radius, y+radius)
    d.ellipse(bounds, outline='#2F4356', width=23)
    if pct: d.arc(bounds, -90, -90+3.6*min(100, pct), fill=accent, width=23)
    if state == 'FINISH':
        points = [(x-77, y), (x-22, y+55), (x+83, y-57)]
        d.line(points, fill=accent, width=26, joint='curve')
        for px, py in points: d.ellipse((px-12, py-12, px+12, py+12), fill=accent)
    else:
        label(d, x, y-5, f'{pct}%' if active or state == 'FAILED' else 'A1', 87, '#F4FAFF', True, anchor='mm')
    return jpeg(img)
