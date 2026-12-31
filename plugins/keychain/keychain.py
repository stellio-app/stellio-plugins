"""Stellio — plugin signé « Porte-clés » (catalogue stellio-plugins)

Génère un porte-clés personnalisé à partir d'un texte (prénom, mot) : polices, taille, fond contourné, relief ou même plan, trou d'anneau,
couleurs du stock de filaments ou des recettes du laboratoire de couleurs. Export STL ou 3MF multi-couleurs dans une source de la bibliothèque.
Plugin à code hôte : installé signé par une clé de confiance (voir docs/plugins.md). Routes : /api/x/keychain/… ; page : keychain.html.
"""
import hashlib
import io
import json
import math
import os
import re
import struct
import threading
import xml.etree.ElementTree as ET
import zipfile
from xml.sax.saxutils import quoteattr

_REQUIRED = (
    'DATA_DIR',
    '_smb_kwargs_for_path',
    'app',
    'app_logger',
    'get_db',
    'invalidate_cache',
    'jsonify',
    'login_required',
    'request',
    'session',
    'smbclient',
)
_OPTIONAL = ('run_view_async', '_wv_dialog')
_OVERRIDABLE = ("os", )

_MAIN = {}
DATA_DIR = None
_smb_kwargs_for_path = None
app = None
app_logger = None
get_db = None
invalidate_cache = None
jsonify = None
login_required = None
request = None
session = None
smbclient = None
run_view_async = None
_wv_dialog = None

import numpy as np
from shapely import affinity
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import nearest_points, unary_union
from shapely.validation import make_valid

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
MAX_TEXT = 60
MAX_LINES = 4
MAX_FACES_VIEW = 160000
DENSITY = 1.24
MAX_FONT_BYTES = 10 * 1024 * 1024


class KeychainError(ValueError):
    pass


from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont

MPL = (
    ('DejaVuSans-Bold', 'DejaVu Sans Gras', 'sans'),
    ('DejaVuSans', 'DejaVu Sans', 'sans'),
    ('DejaVuSerif-Bold', 'DejaVu Serif Gras', 'serif'),
    ('DejaVuSansMono-Bold', 'DejaVu Mono Gras', 'mono'),
)

_lock = threading.RLock()
_fonts = {}
_registry = None
_pack = None
_sys_registry = None
_glyph_cache = {}


def _mpl_dir():
    import matplotlib
    return os.path.join(os.path.dirname(matplotlib.__file__), 'mpl-data', 'fonts', 'ttf')


def _user_dir():
    d = os.path.join(str(DATA_DIR), 'keychain-fonts') if DATA_DIR else ''
    return d


def _pack_load():
    global _pack
    with _lock:
        if _pack is None:
            import lzma
            try:
                with open(os.path.join(PLUGIN_DIR, 'fonts', 'fonts.pack'), 'rb') as fh:
                    raw = lzma.decompress(fh.read())
                n = struct.unpack('<I', raw[4:8])[0]
                idx = json.loads(raw[8:8 + n].decode('utf-8'))
                base = 8 + n
                _pack = ({i['stem']: raw[base + i['off']:base + i['off'] + i['len']] for i in idx}, idx)
            except (OSError, ValueError, struct.error, lzma.LZMAError):
                _pack = ({}, [])
        return _pack


def _pack_index():
    return _pack_load()[1]


def _registry_build():
    reg = {}
    for item in _pack_index():
        key = 'b:' + item['stem']
        reg[key] = {'id': key, 'name': item['name'], 'cat': item['cat'], 'stem': item['stem'], 'src': 'bundled'}
    md = _mpl_dir()
    for stem, name, cat in MPL:
        p = os.path.join(md, stem + '.ttf')
        if os.path.isfile(p):
            reg['m:' + stem] = {'id': 'm:' + stem, 'name': name, 'cat': cat, 'path': p, 'src': 'bundled'}
    ud = _user_dir()
    if ud and os.path.isdir(ud):
        for fn in sorted(os.listdir(ud)):
            if fn.lower().endswith(('.ttf', '.otf')):
                reg['u:' + fn] = {'id': 'u:' + fn, 'name': os.path.splitext(fn)[0], 'cat': 'perso', 'path': os.path.join(ud, fn), 'src': 'user'}
    return reg


def font_registry():
    global _registry
    with _lock:
        if _registry is None:
            _registry = _registry_build()
        return _registry


def _font_name_of(f):
    try:
        nm = f['name']
        return (nm.getDebugName(16) or nm.getDebugName(1) or '').strip()
    except Exception:
        return ''


def _font_name(path):
    try:
        f = TTFont(path, lazy=True, fontNumber=0)
        nm = f['name']
        fam = nm.getDebugName(16) or nm.getDebugName(1) or ''
        sub = nm.getDebugName(17) or nm.getDebugName(2) or ''
        f.close()
        if sub and sub.lower() not in ('regular', 'normal'):
            fam = fam + ' ' + sub
        return fam.strip()
    except Exception:
        return ''


def system_fonts():
    global _sys_registry
    with _lock:
        if _sys_registry is not None:
            return _sys_registry
        out = {}
        try:
            from matplotlib import font_manager
            paths = font_manager.findSystemFonts(fontext='ttf') + font_manager.findSystemFonts(fontext='otf')
        except Exception:
            paths = []
        seen = set()
        for p in sorted(set(paths)):
            if not p.lower().endswith(('.ttf', '.otf')):
                continue
            nm = _font_name(p)
            if not nm or nm.lower() in seen:
                continue
            seen.add(nm.lower())
            fid = 's:' + hashlib.sha1(p.encode('utf-8', 'replace')).hexdigest()[:12]
            out[fid] = {'id': fid, 'name': nm, 'cat': 'système', 'path': p, 'src': 'system'}
            if len(out) >= 700:
                break
        _sys_registry = out
        return out


def _font_entry(fid):
    reg = font_registry()
    if fid in reg:
        return reg[fid]
    sysreg = system_fonts()
    if fid in sysreg:
        return sysreg[fid]
    return reg.get('b:Fredoka-Bold') or next(iter(reg.values()))


def _load_font(fid):
    ent = _font_entry(fid)
    with _lock:
        f = _fonts.get(ent['id'])
        if f is None:
            if ent.get('stem'):
                f = TTFont(io.BytesIO(_pack_load()[0][ent['stem']]), lazy=False)
            else:
                f = TTFont(ent['path'], lazy=False, fontNumber=0)
            _fonts[ent['id']] = f
        return ent['id'], f


class FlatPen(BasePen):
    def __init__(self, glyphSet, steps):
        super().__init__(glyphSet)
        self.steps = steps
        self.contours = []
        self.cur = None

    def _moveTo(self, p):
        self.cur = [p]

    def _lineTo(self, p):
        self.cur.append(p)

    def _curveToOne(self, p1, p2, p3):
        p0 = self.cur[-1]
        n = self.steps
        for i in range(1, n + 1):
            t = i / n
            a = (1 - t) ** 3
            b = 3 * (1 - t) ** 2 * t
            c = 3 * (1 - t) * t * t
            d = t ** 3
            self.cur.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))

    def _qCurveToOne(self, p1, p2):
        p0 = self.cur[-1]
        n = self.steps
        for i in range(1, n + 1):
            t = i / n
            a = (1 - t) ** 2
            b = 2 * (1 - t) * t
            c = t * t
            self.cur.append((a * p0[0] + b * p1[0] + c * p2[0], a * p0[1] + b * p1[1] + c * p2[1]))

    def _closePath(self):
        if self.cur and len(self.cur) >= 3:
            self.contours.append(self.cur)
        self.cur = None

    def _endPath(self):
        self._closePath()


def _signed_area(pts):
    s = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        s += x0 * y1 - x1 * y0
    return s / 2.0


def _glyph_geom(fid, font, ch, steps):
    key = (fid, ch, steps)
    if key in _glyph_cache:
        return _glyph_cache[key]
    cmap = font.getBestCmap() or {}
    gn = cmap.get(ord(ch))
    if gn is None:
        gn = cmap.get(0xFFFD) or '.notdef'
    gs = font.getGlyphSet()
    adv = 0.0
    try:
        adv = float(font['hmtx'][gn][0])
    except Exception:
        adv = float(font['head'].unitsPerEm) * 0.5
    pen = FlatPen(gs, steps)
    try:
        gs[gn].draw(pen)
    except Exception:
        pen.contours = []
    items = []
    for c in pen.contours:
        a = _signed_area(c)
        if abs(a) > 1e-9:
            items.append((abs(a), a, c))
    items.sort(key=lambda t: -t[0])
    geom = None
    if items:
        outer = 1 if items[0][1] > 0 else -1
        for _, a, c in items:
            try:
                poly = Polygon(c)
                if not poly.is_valid:
                    poly = poly.buffer(0)
            except Exception:
                continue
            if poly.is_empty:
                continue
            if (a > 0) == (outer > 0):
                geom = poly if geom is None else geom.union(poly)
            elif geom is not None:
                geom = geom.difference(poly)
    if geom is None:
        geom = Polygon()
    if len(_glyph_cache) > 6000:
        _glyph_cache.clear()
    _glyph_cache[key] = (geom, adv)
    return geom, adv


def _cap_height(font):
    upem = float(font['head'].unitsPerEm)
    try:
        ch = float(font['OS/2'].sCapHeight)
        if ch > upem * 0.3:
            return ch
    except Exception:
        pass
    try:
        cmap = font.getBestCmap()
        gs = font.getGlyphSet()
        from fontTools.pens.boundsPen import BoundsPen
        bp = BoundsPen(gs)
        gs[cmap[ord('H')]].draw(bp)
        if bp.bounds:
            return float(bp.bounds[3])
    except Exception:
        pass
    return upem * 0.7


def text_glyphs(text, fid, cap_mm, spacing_mm=0.0, line_gap=1.25, align='center', steps=8):
    fid, font = _load_font(fid)
    cap = _cap_height(font)
    sc = cap_mm / cap
    lines = [ln for ln in text.replace('\r', '').split('\n')][:MAX_LINES]
    rows = []
    for ln in lines:
        x = 0.0
        parts = []
        for ch in ln:
            if ch == '\t':
                ch = ' '
            g, adv = _glyph_geom(fid, font, ch, steps)
            if not ch.isspace():
                parts.append(affinity.translate(affinity.scale(g, sc, sc, origin=(0, 0)), x, 0) if not g.is_empty else Polygon())
            x += adv * sc + spacing_mm
        rows.append((parts, max(x - spacing_mm, 0.0)))
    wmax = max([w for _, w in rows] + [0.0])
    out = []
    lh = cap_mm * line_gap * 1.55
    for i, (parts, w) in enumerate(rows):
        dx = {'left': 0.0, 'right': wmax - w}.get(align, (wmax - w) / 2.0)
        for g in parts:
            out.append(affinity.translate(g, dx, -i * lh) if not g.is_empty else g)
    if not any(not g.is_empty for g in out):
        raise KeychainError('Texte vide ou sans caractères reconnus dans cette police')
    return out


def text_geometry(text, fid, cap_mm, spacing_mm=0.0, line_gap=1.25, align='center', steps=8):
    return unary_union(text_glyphs(text, fid, cap_mm, spacing_mm, line_gap, align, steps)), cap_mm


def _polys(g):
    if g is None or g.is_empty:
        return []
    if g.geom_type == 'Polygon':
        return [g]
    if g.geom_type in ('MultiPolygon', 'GeometryCollection'):
        out = []
        for x in g.geoms:
            out.extend(_polys(x))
        return out
    return []


def _clean(g, min_area=0.02, simplify=0.012):
    ps = [p for p in _polys(g) if p.area >= min_area]
    if not ps:
        return Polygon()
    g = unary_union(ps)
    if simplify > 0:
        g = g.simplify(simplify, preserve_topology=True)
    return unary_union([p for p in _polys(g) if p.area >= min_area]) if not g.is_empty else Polygon()


def _connect(g, width, limit=40):
    """Relie les morceaux séparés par des ponts de largeur `width` entre leurs points les plus proches."""
    n = 0
    while n < limit:
        ps = _polys(g)
        if len(ps) <= 1:
            return g
        ps.sort(key=lambda p: -p.area)
        main = ps[0]
        best = None
        for p in ps[1:]:
            a, b = nearest_points(main, p)
            d = a.distance(b)
            if best is None or d < best[0]:
                best = (d, a, b)
        _, a, b = best
        if a.distance(b) < 1e-6:
            g = unary_union([g, a.buffer(width / 2.0)])
        else:
            g = unary_union([g, LineString([a, b]).buffer(width / 2.0, cap_style='round', quad_segs=4)])
        n += 1
    return g


def _round_shape(g, r, q):
    if r <= 0 or g.is_empty:
        return g
    a = g.buffer(r, quad_segs=q).buffer(-2 * r, quad_segs=q).buffer(r, quad_segs=q)
    a = unary_union(_polys(a))
    if a.is_empty or a.area < g.area * 0.5:
        return g
    b = a.buffer(-r, quad_segs=q).buffer(r, quad_segs=q)
    b = unary_union(_polys(b))
    if b.is_empty or b.area < a.area * 0.6:
        return a
    return b


def _opts(d):
    def num(k, dv, lo, hi):
        v = d.get(k)
        try:
            x = float(dv if v in (None, '') else v)
        except (TypeError, ValueError):
            raise ValueError(f'Paramètre invalide : {k}')
        return min(max(x, lo), hi)

    def sel(k, dv, allowed):
        v = str(d.get(k) or dv)
        return v if v in allowed else dv
    text = str(d.get('text') or '').replace('\r', '')[:MAX_TEXT * MAX_LINES]
    text = '\n'.join(x[:MAX_TEXT] for x in text.split('\n')[:MAX_LINES])
    if not text.strip() and not any(str(d.get(k) or '').strip() for k in ('svg_left', 'svg_right', 'svg_mid')):
        raise ValueError('Écrivez un texte (prénom, mot…) ou ajoutez un SVG')
    o = {
        'text': text,
        'font': str(d.get('font') or 'b:Fredoka-Bold')[:80],
        'cap': num('cap_mm', 14, 3, 120),
        'spacing': num('spacing_mm', 0.4, -5, 30),
        'line_gap': num('line_gap', 1.0, 0.6, 2.5),
        'align': sel('align', 'center', ('left', 'center', 'right')),
        'bold': num('bold_mm', 0, -1.5, 3),
        'italic': num('italic_deg', 0, -25, 35),
        'round': num('round_mm', 0, 0, 2),
        'mirror': bool(d.get('mirror')),
        'mode': sel('mode', 'relief', ('relief', 'flat', 'inlay', 'engrave', 'cutout', 'letters')),
        'base': num('base_mm', 2.4, 0.6, 20),
        'relief': num('relief_mm', 1.6, 0, 20),
        'depth': num('depth_mm', 1.0, 0.2, 19),
        'shape': sel('shape', 'contour', ('contour', 'rect', 'rounded', 'pill', 'ellipse', 'hex', 'octagon', 'plate', 'initial', 'tiles')),
        'dome': int(num('dome', 0, 0, 4)),
        'halo2': num('halo2_mm', 0, 0, 6),
        'initial': str(d.get('initial_char') or '').strip()[:1],
        'initial_mm': num('initial_mm', 46, 10, 150),
        'tile_gap': num('tile_gap', 0.8, 0, 6),
        'band': bool(d.get('plate_band')),
        'band_code': (str(d.get('plate_code') or 'F').strip() or 'F')[:3],
        'svg_l': str(d.get('svg_left') or '')[:17000000],
        'svg_r': str(d.get('svg_right') or '')[:17000000],
        'svg_m': str(d.get('svg_mid') or '')[:17000000],
        'svg_pl': num('svg_pct_l', 100, 20, 400) / 100.0,
        'svg_pm': num('svg_pct_m', 100, 20, 400) / 100.0,
        'svg_pr': num('svg_pct_r', 100, 20, 400) / 100.0,
        'svg_h': num('svg_h', 0, 0, 150),
        'svg_gap': num('svg_gap', 2.0, -5, 30),
        'icon': sel('icon', 'none', ('none', 'heart', 'star', 'flower', 'paw', 'bolt', 'moon', 'drop')),
        'icon_pos': sel('icon_pos', 'right', ('left', 'right')),
        'icon_scale': num('icon_scale', 1.0, 0.4, 2.5),
        'margin': num('margin_mm', 3.0, 0, 40),
        'margin_x': num('margin_x_mm', 0, -20, 40),
        'join': sel('join', 'round', ('round', 'mitre', 'bevel')),
        'smooth': num('smooth_mm', 2.0, 0, 15),
        'corner': num('corner_mm', 3.0, 0, 40),
        'hole': sel('hole_pos', 'left', ('none', 'left', 'right', 'top', 'top-left', 'top-right', 'bottom', 'bottom-left', 'bottom-right')),
        'hole_d': num('hole_d', 4.0, 1.5, 20),
        'wall': num('wall_mm', 2.4, 0.8, 12),
        'hole_gap': num('hole_gap', 0.8, -6, 20),
        'hole_dx': num('hole_dx', 0, -60, 60),
        'hole_dy': num('hole_dy', 0, -60, 60),
        'halo': num('halo_mm', 0, 0, 8),
        'halo_h': num('halo_h', 1.0, 0.2, 10),
        'c3': _hex(d.get('color_halo'), '#E5484D'),
        't3': str(d.get('type_halo') or 'PLA')[:16],
        'n3': str(d.get('name_halo') or '')[:60],
        'border': num('border_mm', 0, 0, 6),
        'border_gap': num('border_gap', 0.8, 0, 8),
        'border_h': num('border_h', 0.0, 0, 20),
        'link': num('link_mm', 1.6, 0.6, 8),
        'quality': int(num('quality', 8, 3, 24)),
        'c1': _hex(d.get('color_base'), '#FFFFFF'),
        'c2': _hex(d.get('color_text'), '#1A1A1A'),
        't1': str(d.get('type_base') or 'PLA')[:16],
        't2': str(d.get('type_text') or 'PLA')[:16],
        'n1': str(d.get('name_base') or '')[:60],
        'n2': str(d.get('name_text') or '')[:60],
    }
    lc = d.get('letter_colors')
    if isinstance(lc, list) and lc:
        o['lc'] = [_hex(x, o['c2']) for x in lc[:MAX_TEXT * MAX_LINES]]
    if o['border_h'] <= 0:
        o['border_h'] = o['relief']
    return o


_HEX = re.compile(r'^#?[0-9a-fA-F]{6}$')


def _hex(v, default):
    s = str(v or '').strip()
    if not _HEX.match(s):
        s = default
    return '#' + s.lstrip('#').upper()


def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _plain_backing(T, o, q):
    minx, miny, maxx, maxy = T.bounds
    m = o['margin']
    mx = m + o['margin_x']
    w, h = maxx - minx + 2 * mx, maxy - miny + 2 * m
    cx, cy = (minx + maxx) / 2.0, (miny + maxy) / 2.0
    sh = o['shape']
    if sh == 'rect':
        return box(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    if sh in ('rounded', 'plate'):
        r = min(o['corner'], w / 2.0, h / 2.0)
        b = box(cx - w / 2 + r, cy - h / 2 + r, cx + w / 2 - r, cy + h / 2 - r)
        return b.buffer(r, quad_segs=q) if r > 0 else box(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    if sh == 'pill':
        r = h / 2.0
        if w <= h:
            return Point(cx, cy).buffer(max(w, h) / 2.0, quad_segs=q * 2)
        b = LineString([(cx - w / 2 + r, cy), (cx + w / 2 - r, cy)])
        return b.buffer(r, quad_segs=q * 2)
    if sh == 'ellipse':
        e = Point(0, 0).buffer(1.0, quad_segs=q * 3)
        k = math.sqrt(2.0)
        return affinity.translate(affinity.scale(e, w / 2.0 * k * 0.92, h / 2.0 * k * 0.92), cx, cy)
    if sh in ('hex', 'octagon'):
        n = 6 if sh == 'hex' else 8
        k = 1.0 / math.cos(math.pi / n)
        pts = [(math.cos(2 * math.pi * i / n + (0 if sh == 'hex' else math.pi / 8)), math.sin(2 * math.pi * i / n + (0 if sh == 'hex' else math.pi / 8))) for i in range(n)]
        pg = Polygon(pts)
        bx0, by0, bx1, by1 = pg.bounds
        pg = affinity.scale(pg, w / (bx1 - bx0), h / (by1 - by0), origin=(0, 0))
        bx0, by0, bx1, by1 = pg.bounds
        pg = affinity.translate(pg, cx - (bx0 + bx1) / 2.0, cy - (by0 + by1) / 2.0)
        r = min(o['corner'], w / 3.0, h / 3.0) * 0.5
        return pg.buffer(-r, quad_segs=q).buffer(r, quad_segs=q) if r > 0.05 else pg
    return None



try:
    from defusedxml.ElementTree import fromstring as _defused_fromstring
except ImportError:
    _defused_fromstring = None


def _safe_fromstring(data):
    """Analyse un XML non fiable : defusedxml (bombes d'entités, entités externes) ou, à défaut, refus de toute DTD."""
    raw = bytes(data) if isinstance(data, (bytes, bytearray)) else str(data).encode('utf-8')
    if _defused_fromstring is None:
        head = raw[:65536].upper()
        if b'<!DOCTYPE' in head or b'<!ENTITY' in head:
            raise ET.ParseError('DTD ou entités non autorisées')
        return ET.fromstring(raw)
    try:
        return _defused_fromstring(raw)
    except ET.ParseError:
        raise
    except ValueError as e:
        raise ET.ParseError(str(e))

MAX_BYTES = 6 * 1024 * 1024
MAX_POINTS = 400000
CURVE_STEPS = 18
NAMED = {'black': '#000000', 'white': '#ffffff', 'red': '#ff0000', 'green': '#008000', 'blue': '#0000ff', 'yellow': '#ffff00', 'gray': '#808080', 'grey': '#808080',
         'orange': '#ffa500', 'purple': '#800080', 'pink': '#ffc0cb', 'brown': '#a52a2a', 'cyan': '#00ffff', 'magenta': '#ff00ff'}
UNITS = {'': 1.0, 'px': 1.0, 'pt': 96 / 72, 'pc': 16.0, 'mm': 96 / 25.4, 'cm': 96 / 2.54, 'in': 96.0, 'q': 96 / 101.6}
MAX_SIZE_MM = 2000.0
NUM = r'[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?'
TOKEN_RE = re.compile(r'([MmLlHhVvCcSsQqTtAaZz])|(' + NUM + ')')


class SvgError(ValueError):
    pass


def _local(tag):
    return tag.rsplit('}', 1)[-1] if isinstance(tag, str) else ''


def _length(value, default=None):
    if value is None:
        return default
    m = re.match(r'^\s*(' + NUM + r')\s*([a-zA-Z%]*)\s*$', str(value))
    if not m or m.group(2) == '%':
        return default
    return float(m.group(1)) * UNITS.get(m.group(2).lower(), 1.0)


def _mat_mul(a, b):
    return (a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1], a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
            a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5])


def _parse_transform(text):
    m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for name, args in re.findall(r'([a-zA-Z]+)\s*\(([^)]*)\)', text or ''):
        v = [float(x) for x in re.findall(NUM, args)]
        name = name.lower()
        t = None
        if name == 'matrix' and len(v) == 6:
            t = tuple(v)
        elif name == 'translate' and v:
            t = (1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0.0)
        elif name == 'scale' and v:
            t = (v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0)
        elif name == 'rotate' and v:
            a = math.radians(v[0])
            c, s = math.cos(a), math.sin(a)
            t = (c, s, -s, c, 0, 0)
            if len(v) >= 3:
                t = _mat_mul(_mat_mul((1, 0, 0, 1, v[1], v[2]), t), (1, 0, 0, 1, -v[1], -v[2]))
        elif name == 'skewx' and v:
            t = (1, 0, math.tan(math.radians(v[0])), 1, 0, 0)
        elif name == 'skewy' and v:
            t = (1, math.tan(math.radians(v[0])), 0, 1, 0, 0)
        if t:
            m = _mat_mul(m, t)
    return m


def _apply(m, pts):
    a = np.asarray(pts, dtype=float).reshape(-1, 2)
    if not len(a):
        return a
    return np.column_stack((m[0] * a[:, 0] + m[2] * a[:, 1] + m[4], m[1] * a[:, 0] + m[3] * a[:, 1] + m[5]))


def _arc(p0, rx, ry, phi, fa, fs, p1):
    if rx == 0 or ry == 0 or (p0[0] == p1[0] and p0[1] == p1[1]):
        return [p1]
    rx, ry = abs(rx), abs(ry)
    cp, sp = math.cos(math.radians(phi)), math.sin(math.radians(phi))
    dx, dy = (p0[0] - p1[0]) / 2, (p0[1] - p1[1]) / 2
    x1, y1 = cp * dx + sp * dy, -sp * dx + cp * dy
    lam = (x1 * x1) / (rx * rx) + (y1 * y1) / (ry * ry)
    if lam > 1:
        k = math.sqrt(lam)
        rx, ry = rx * k, ry * k
    num = rx * rx * ry * ry - rx * rx * y1 * y1 - ry * ry * x1 * x1
    den = rx * rx * y1 * y1 + ry * ry * x1 * x1
    co = math.sqrt(max(0.0, num / den)) if den else 0.0
    if fa == fs:
        co = -co
    cxp, cyp = co * rx * y1 / ry, -co * ry * x1 / rx
    cx, cy = cp * cxp - sp * cyp + (p0[0] + p1[0]) / 2, sp * cxp + cp * cyp + (p0[1] + p1[1]) / 2

    def ang(ux, uy, vx, vy):
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a
    t1 = ang(1, 0, (x1 - cxp) / rx, (y1 - cyp) / ry)
    dt = ang((x1 - cxp) / rx, (y1 - cyp) / ry, (-x1 - cxp) / rx, (-y1 - cyp) / ry)
    if not fs and dt > 0:
        dt -= 2 * math.pi
    elif fs and dt < 0:
        dt += 2 * math.pi
    n = max(6, int(abs(dt) / (2 * math.pi) * 48) + 2)
    out = []
    for i in range(1, n + 1):
        t = t1 + dt * i / n
        x, y = rx * math.cos(t), ry * math.sin(t)
        out.append((cp * x - sp * y + cx, sp * x + cp * y + cy))
    out[-1] = (p1[0], p1[1])
    return out


def _bez(pts, steps=CURVE_STEPS):
    p = np.asarray(pts, dtype=float)
    t = np.linspace(0, 1, steps + 1)[1:, None]
    if len(p) == 3:
        r = (1 - t) ** 2 * p[0] + 2 * (1 - t) * t * p[1] + t ** 2 * p[2]
    else:
        r = (1 - t) ** 3 * p[0] + 3 * (1 - t) ** 2 * t * p[1] + 3 * (1 - t) * t ** 2 * p[2] + t ** 3 * p[3]
    return [tuple(x) for x in r]


def parse_path(d):
    """Renvoie une liste de sous-chemins [(points, fermé)]."""
    toks = [(a, b) for a, b in TOKEN_RE.findall(d or '')]
    subs, cur = [], []
    i, n = 0, len(toks)
    x = y = sx = sy = 0.0
    cmd = ''
    last_c = None
    last_q = None

    def nums(k):
        nonlocal i
        out = []
        for _ in range(k):
            if i >= n or toks[i][1] == '':
                raise SvgError('chemin invalide')
            out.append(float(toks[i][1]))
            i += 1
        return out

    def flag():
        nonlocal i
        if i >= n or toks[i][1] == '':
            raise SvgError('chemin invalide')
        s = toks[i][1]
        if len(s) > 1 and s[0] in '01' and not s.startswith(('0.', '1.')):
            toks[i] = (toks[i][0], s[1:])
            return float(s[0])
        i += 1
        return float(s)
    while i < n:
        if toks[i][0]:
            cmd = toks[i][0]
            i += 1
            if cmd in 'Zz':
                if cur:
                    subs.append((cur, True))
                    x, y = sx, sy
                    cur = [(x, y)]
                last_c = last_q = None
                continue
        elif not cmd:
            raise SvgError('chemin invalide')
        rel = cmd.islower()
        c = cmd.upper()
        if c == 'M':
            a, b = nums(2)
            if rel:
                a, b = a + x, b + y
            if len(cur) > 1:
                subs.append((cur, False))
            x, y = a, b
            sx, sy = x, y
            cur = [(x, y)]
            cmd = 'l' if rel else 'L'
            last_c = last_q = None
            continue
        if not cur:
            cur = [(x, y)]
        if c == 'L':
            a, b = nums(2)
            x, y = (x + a, y + b) if rel else (a, b)
            cur.append((x, y))
            last_c = last_q = None
        elif c == 'H':
            a, = nums(1)
            x = x + a if rel else a
            cur.append((x, y))
            last_c = last_q = None
        elif c == 'V':
            a, = nums(1)
            y = y + a if rel else a
            cur.append((x, y))
            last_c = last_q = None
        elif c == 'C':
            v = nums(6)
            if rel:
                v = [v[0] + x, v[1] + y, v[2] + x, v[3] + y, v[4] + x, v[5] + y]
            cur += _bez([(x, y), (v[0], v[1]), (v[2], v[3]), (v[4], v[5])])
            last_c = (v[2], v[3])
            last_q = None
            x, y = v[4], v[5]
        elif c == 'S':
            v = nums(4)
            if rel:
                v = [v[0] + x, v[1] + y, v[2] + x, v[3] + y]
            c1 = (2 * x - last_c[0], 2 * y - last_c[1]) if last_c else (x, y)
            cur += _bez([(x, y), c1, (v[0], v[1]), (v[2], v[3])])
            last_c = (v[0], v[1])
            last_q = None
            x, y = v[2], v[3]
        elif c == 'Q':
            v = nums(4)
            if rel:
                v = [v[0] + x, v[1] + y, v[2] + x, v[3] + y]
            cur += _bez([(x, y), (v[0], v[1]), (v[2], v[3])])
            last_q = (v[0], v[1])
            last_c = None
            x, y = v[2], v[3]
        elif c == 'T':
            v = nums(2)
            if rel:
                v = [v[0] + x, v[1] + y]
            q1 = (2 * x - last_q[0], 2 * y - last_q[1]) if last_q else (x, y)
            cur += _bez([(x, y), q1, (v[0], v[1])])
            last_q = q1
            last_c = None
            x, y = v[0], v[1]
        elif c == 'A':
            rx, ry, phi = nums(3)
            fa = flag()
            fs = flag()
            a, b = nums(2)
            if rel:
                a, b = a + x, b + y
            cur += _arc((x, y), rx, ry, phi, int(fa), int(fs), (a, b))
            x, y = a, b
            last_c = last_q = None
        else:
            raise SvgError('commande de chemin inconnue')
        if sum(len(s[0]) for s in subs) + len(cur) > MAX_POINTS:
            raise SvgError('dessin trop détaillé')
    if len(cur) > 1:
        subs.append((cur, False))
    return subs


def _style(el, inherited):
    st = dict(inherited)
    for k in ('fill', 'stroke', 'stroke-width', 'fill-rule', 'display', 'opacity', 'fill-opacity', 'stroke-opacity', 'stroke-linecap', 'stroke-linejoin', 'visibility'):
        if el.get(k) is not None:
            st[k] = el.get(k).strip()
    for part in (el.get('style') or '').split(';'):
        if ':' in part:
            k, v = part.split(':', 1)
            st[k.strip()] = v.strip()
    return st


def _color(value):
    v = (value or '').strip().lower()
    if v in NAMED:
        v = NAMED[v]
    if re.fullmatch(r'#[0-9a-f]{3}', v):
        v = '#' + ''.join(c * 2 for c in v[1:])
    if re.fullmatch(r'#[0-9a-f]{6}', v):
        return v
    m = re.fullmatch(r'rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)', v)
    if m:
        return '#%02x%02x%02x' % tuple(min(255, int(g)) for g in m.groups())
    return None


def _ring_poly(pts):
    if len(pts) < 3:
        return None
    p = Polygon(pts)
    if not p.is_valid:
        p = make_valid(p)
    if p.is_empty or p.area < 1e-9:
        return None
    return p


def _fill_geometry(subs, rule):
    rings = []
    for pts, _closed in subs:
        if len(pts) >= 3:
            rings.append(pts)
    if not rings:
        return None
    polys = []
    for r in rings:
        a = 0.0
        for k in range(len(r)):
            x1, y1 = r[k]
            x2, y2 = r[(k + 1) % len(r)]
            a += x1 * y2 - x2 * y1
        polys.append((_ring_poly(r), a))
    polys = [(p, a) for p, a in polys if p is not None]
    if not polys:
        return None
    if rule == 'evenodd':
        g = polys[0][0]
        for p, _a in polys[1:]:
            g = g.symmetric_difference(p)
        return g
    sign = 1 if max(polys, key=lambda t: abs(t[1]))[1] >= 0 else -1
    pos = [p for p, a in polys if a * sign >= 0]
    neg = [p for p, a in polys if a * sign < 0]
    g = unary_union(pos) if pos else None
    if g is not None and neg:
        g = g.difference(unary_union(neg))
    return g


def load_svg(text, options):
    """Lit le SVG et renvoie (géométrie Shapely en mm, avertissements). Y vers le haut."""
    if not isinstance(text, str):
        raise SvgError('Fichier SVG vide')
    if len(text.encode('utf-8', 'ignore')) > MAX_BYTES:
        raise SvgError('Fichier SVG trop gros (6 Mo maximum)')
    if re.search(r'<!ENTITY|<!DOCTYPE[^>]*\[', text, re.I):
        raise SvgError('SVG refusé : déclarations d\'entités non autorisées')
    try:
        root = _safe_fromstring(text.strip().encode('utf-8'))
    except ET.ParseError:
        raise SvgError('Ce fichier n\'est pas un SVG lisible')
    if _local(root.tag) != 'svg':
        raise SvgError('Ce fichier n\'est pas un SVG')
    ids = {}
    for el in root.iter():
        if el.get('id'):
            ids[el.get('id')] = el
    vb = [float(x) for x in re.findall(NUM, root.get('viewBox') or '')]
    w, h = _length(root.get('width')), _length(root.get('height'))
    base = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    if len(vb) == 4 and vb[2] > 0 and vb[3] > 0:
        sx = (w / vb[2]) if w else 1.0
        sy = (h / vb[3]) if h else sx
        if not w and h:
            sx = sy
        base = (sx, 0, 0, sy, -vb[0] * sx, -vb[1] * sy)
    include_strokes = bool(options.get('strokes', True))
    skip_white = bool(options.get('skip_white', True))
    warnings = []
    shapes = []
    count = [0]

    def emit(geom, st, kind):
        if geom is None or geom.is_empty:
            return
        shapes.append(geom)

    def walk(el, m, inherited, depth=0):
        if depth > 40:
            return
        tag = _local(el.tag)
        if tag in ('defs', 'clipPath', 'mask', 'metadata', 'title', 'desc', 'style', 'symbol', 'marker', 'pattern', 'linearGradient', 'radialGradient', 'filter'):
            return
        st = _style(el, inherited)
        if st.get('display') == 'none' or st.get('visibility') == 'hidden':
            return
        try:
            if float(st.get('opacity', '1')) == 0:
                return
        except ValueError:
            pass
        m2 = _mat_mul(m, _parse_transform(el.get('transform')))
        if tag in ('g', 'svg', 'a', 'switch'):
            for ch in el:
                walk(ch, m2, st, depth + 1)
            return
        if tag == 'use':
            href = (el.get('{http://www.w3.org/1999/xlink}href') or el.get('href') or '').lstrip('#')
            ref = ids.get(href)
            if ref is not None and ref is not el:
                mm = _mat_mul(m2, (1, 0, 0, 1, _length(el.get('x'), 0.0), _length(el.get('y'), 0.0)))
                walk(ref, mm, st, depth + 1)
            return
        subs = None
        if tag == 'path':
            subs = parse_path(el.get('d'))
        elif tag == 'rect':
            x, y, rw, rh = (_length(el.get(k), 0.0) for k in ('x', 'y', 'width', 'height'))
            if rw <= 0 or rh <= 0:
                return
            rx, ry = _length(el.get('rx')), _length(el.get('ry'))
            rx = rx if rx is not None else ry
            ry = ry if ry is not None else rx
            if rx and ry:
                rx, ry = min(rx, rw / 2), min(ry, rh / 2)
                d = f'M{x + rx},{y} H{x + rw - rx} A{rx},{ry} 0 0 1 {x + rw},{y + ry} V{y + rh - ry} A{rx},{ry} 0 0 1 {x + rw - rx},{y + rh} H{x + rx} A{rx},{ry} 0 0 1 {x},{y + rh - ry} V{y + ry} A{rx},{ry} 0 0 1 {x + rx},{y} Z'
                subs = parse_path(d)
            else:
                subs = [([(x, y), (x + rw, y), (x + rw, y + rh), (x, y + rh)], True)]
        elif tag in ('circle', 'ellipse'):
            cx, cy = _length(el.get('cx'), 0.0), _length(el.get('cy'), 0.0)
            rx = _length(el.get('r' if tag == 'circle' else 'rx'), 0.0)
            ry = rx if tag == 'circle' else _length(el.get('ry'), 0.0)
            if rx <= 0 or ry <= 0:
                return
            subs = [([(cx + rx * math.cos(a), cy + ry * math.sin(a)) for a in np.linspace(0, 2 * math.pi, 73)[:-1]], True)]
        elif tag in ('polygon', 'polyline'):
            v = [float(q) for q in re.findall(NUM, el.get('points') or '')]
            pts = list(zip(v[0::2], v[1::2]))
            if len(pts) < 2:
                return
            subs = [(pts, tag == 'polygon')]
        elif tag == 'line':
            subs = [([(_length(el.get('x1'), 0.0), _length(el.get('y1'), 0.0)), (_length(el.get('x2'), 0.0), _length(el.get('y2'), 0.0))], False)]
        elif tag in ('text', 'tspan', 'image', 'foreignObject'):
            if tag in ('text', 'image'):
                warnings.append('text' if tag == 'text' else 'image')
            return
        else:
            return
        count[0] += 1
        tsubs = [(list(map(tuple, _apply(m2, pts))), closed) for pts, closed in subs if len(pts) >= 2]
        fill = st.get('fill', 'black')
        fc = _color(fill)
        try:
            fop = float(st.get('fill-opacity', '1'))
        except ValueError:
            fop = 1.0
        if fill.strip().lower() not in ('none', 'transparent') and fop > 0 and not fill.startswith('url('):
            if not (skip_white and fc == '#ffffff'):
                g = _fill_geometry(tsubs, st.get('fill-rule', 'nonzero').lower())
                emit(g, st, 'fill')
        elif fill.startswith('url('):
            g = _fill_geometry(tsubs, st.get('fill-rule', 'nonzero').lower())
            emit(g, st, 'fill')
        stroke = st.get('stroke', 'none')
        sc = _color(stroke)
        if include_strokes and stroke.strip().lower() not in ('none', '') and not (skip_white and sc == '#ffffff'):
            sw = _length(st.get('stroke-width'), 1.0)
            scale = math.sqrt(abs(m2[0] * m2[3] - m2[1] * m2[2]))
            sw = max(sw * scale, 1e-6)
            cap = {'round': 1, 'square': 3, 'butt': 2}.get(st.get('stroke-linecap', 'butt'), 2)
            join = {'round': 1, 'bevel': 3, 'miter': 2}.get(st.get('stroke-linejoin', 'miter'), 2)
            for pts, closed in tsubs:
                if len(pts) < 2:
                    continue
                ls = LineString(pts + ([pts[0]] if closed and pts[0] != pts[-1] else []))
                if ls.length > 0:
                    emit(ls.buffer(sw / 2, cap_style=cap, join_style=join, quad_segs=6), st, 'stroke')

    walk(root, base, {})
    if not shapes:
        raise SvgError('Aucune forme remplie trouvée dans ce SVG (texte ? convertissez-le en chemins)')
    geom = unary_union([g if g.is_valid else make_valid(g) for g in shapes])
    geom = _polys_only(geom)
    if geom is None or geom.is_empty:
        raise SvgError('Aucune surface exploitable dans ce SVG')
    if 'text' in warnings:
        warnings = [w for w in warnings if w != 'text'] + ['text']
    geom = affinity.scale(geom, 1.0, -1.0, origin=(0, 0))
    k = 25.4 / 96.0
    geom = affinity.scale(geom, k, k, origin=(0, 0))
    return geom, sorted(set(warnings))


def _polys_only(g):
    if g.is_empty:
        return None
    if isinstance(g, Polygon):
        return g
    if isinstance(g, MultiPolygon):
        return g
    parts = [p for p in getattr(g, 'geoms', []) if isinstance(p, (Polygon, MultiPolygon))]
    parts2 = []
    for p in parts:
        parts2.extend(p.geoms if isinstance(p, MultiPolygon) else [p])
    return MultiPolygon(parts2) if parts2 else None


PLATE_SHAPES = ('rect', 'square', 'round', 'ellipse', 'stadium', 'hexagon', 'octagon', 'diamond', 'outline')


MAX_IMAGE_BYTES = 12 * 1024 * 1024
RASTER_SIDE = 1400


def _raster_geom(data_url, height_mm=16.0):
    import base64
    from PIL import Image
    from scipy import ndimage
    from skimage import measure
    raw = data_url.split(',', 1)[-1]
    try:
        blob = base64.b64decode(raw, validate=False)
    except Exception:
        raise SvgError('Image illisible')
    if not blob or len(blob) > MAX_IMAGE_BYTES:
        raise SvgError('Image trop volumineuse (12 Mo maximum)')
    Image.MAX_IMAGE_PIXELS = 40000000
    try:
        img = Image.open(io.BytesIO(blob))
        img.load()
    except Exception:
        raise SvgError('Ce fichier n\'est pas une image lisible (PNG, JPG, WebP, BMP, GIF)')
    rgba = img.convert('RGBA')
    w0, h0 = rgba.size
    if max(w0, h0) > RASTER_SIDE:
        k = RASTER_SIDE / float(max(w0, h0))
        rgba = rgba.resize((max(1, int(w0 * k)), max(1, int(h0 * k))), Image.LANCZOS)
    arr = np.asarray(rgba, dtype=np.float32)
    alpha = arr[:, :, 3] / 255.0
    if float(alpha.min()) < 0.8:
        field = alpha
        level = 0.5
    else:
        gray = (arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114) / 255.0
        lo, hi = float(gray.min()), float(gray.max())
        t = (lo + hi) / 2.0
        try:
            from skimage import filters
            if hi > lo:
                t = float(filters.threshold_otsu(gray))
        except Exception:
            pass
        field = t - gray
        level = 0.0
        if float((field > 0).mean()) > 0.6:
            field = -field
        field = field / max(float(np.abs(field).max()), 1e-6) * 0.5 + 0.5
        level = 0.5 if level == 0.0 else level
    if not (field > level).any():
        raise SvgError('Aucune forme trouvée dans cette image')
    field = ndimage.gaussian_filter(field, 0.9)
    field = np.pad(field, 2, mode='constant', constant_values=0.0)
    h, w = field.shape
    px_mm = max(float(height_mm), 1.0) / float(max(h - 4, 1))
    tol = max(0.02 / px_mm, 0.15)
    geom = None
    for c in measure.find_contours(field, level):
        if len(c) < 4:
            continue
        poly = Polygon([(float(x) - 2.0, float(y) - 2.0) for y, x in c])
        if not poly.is_valid:
            poly = make_valid(poly)
        if poly.is_empty or poly.area < 4.0:
            continue
        geom = poly if geom is None else geom.symmetric_difference(poly)
    if geom is None or geom.is_empty:
        raise SvgError('Aucune forme trouvée dans cette image')
    geom = geom.simplify(tol, preserve_topology=True)
    geom = affinity.scale(geom, 1.0, -1.0, origin=(0, 0))
    return geom, w


def _side_svg(text, height, cap_mm):
    if not text:
        return None
    if text.startswith('data:image/') and not text.startswith('data:image/svg'):
        g, _w = _raster_geom(text, height)
    else:
        g, _w = load_svg(text, {'strokes': True, 'skip_white': True})
    g = unary_union(_polys(g))
    if g.is_empty:
        return None
    x0, y0, x1, y1 = g.bounds
    if y1 - y0 < 1e-6 or x1 - x0 < 1e-6:
        return None
    k = height / (y1 - y0)
    if (x1 - x0) * k > height * 6:
        k = height * 6 / (x1 - x0)
    g = affinity.scale(g, k, k, origin=(0, 0))
    x0, y0, x1, y1 = g.bounds
    g = affinity.translate(g, -(x0 + x1) / 2.0, -(y0 + y1) / 2.0)
    return unary_union(_polys(g.simplify(0.03)))


def _icon_geom(name, size):
    t = np.linspace(0, 2 * np.pi, 180)
    if name == 'heart':
        x = 16 * np.sin(t) ** 3
        y = 13 * np.cos(t) - 5 * np.cos(2 * t) - 2 * np.cos(3 * t) - np.cos(4 * t)
        g = Polygon(np.stack([x, y], axis=1))
    elif name == 'star':
        pts = []
        for i in range(10):
            r = 1.0 if i % 2 == 0 else 0.46
            a = np.pi / 2 + i * np.pi / 5
            pts.append((r * np.cos(a), r * np.sin(a)))
        g = Polygon(pts).buffer(0.06, quad_segs=4).buffer(-0.03, quad_segs=4)
    elif name == 'flower':
        petals = [Point(0.5 * np.cos(2 * np.pi * k / 6), 0.5 * np.sin(2 * np.pi * k / 6)).buffer(0.3, quad_segs=10) for k in range(6)]
        g = unary_union(petals + [Point(0, 0).buffer(0.32, quad_segs=10)])
        g = g.difference(Point(0, 0).buffer(0.12, quad_segs=8))
    elif name == 'paw':
        pad = affinity.scale(Point(0, -0.22).buffer(1.0, quad_segs=12), 0.46, 0.36)
        toes = [affinity.scale(Point(x, y).buffer(1.0, quad_segs=10), 0.15, 0.2) for x, y in ((-0.5, 0.18), (-0.18, 0.46), (0.18, 0.46), (0.5, 0.18))]
        g = unary_union([pad] + toes)
    elif name == 'bolt':
        g = Polygon([(0.15, 1.0), (-0.45, -0.05), (-0.05, -0.05), (-0.2, -1.0), (0.45, 0.12), (0.06, 0.12)])
    elif name == 'moon':
        g = Point(0, 0).buffer(0.5, quad_segs=16).difference(Point(0.24, 0.1).buffer(0.42, quad_segs=16))
    else:
        x = 0.62 * np.sin(t) * np.sin(t / 2.0) ** 1.0
        base = Point(0, -0.28).buffer(0.55, quad_segs=16)
        g = unary_union([base, Polygon([(-0.5, -0.12), (0.5, -0.12), (0.0, 0.95)])])
    g = unary_union(_polys(g))
    x0, y0, x1, y1 = g.bounds
    g = affinity.translate(g, -(x0 + x1) / 2.0, -(y0 + y1) / 2.0)
    k = size / max(y1 - y0, 1e-6)
    return affinity.scale(g, k, k, origin=(0, 0))


def _initial_back(T, o, q):
    ch = o['initial'] or next((c for c in o['text'] if not c.isspace()), 'A')
    g = unary_union(text_glyphs(ch, o['font'], o['initial_mm'], 0.0, 1.0, 'center', steps=max(4, q)))
    b = g.bounds
    tb = T.bounds
    g = affinity.translate(g, (tb[0] + tb[2]) / 2.0 - (b[0] + b[2]) / 2.0, (tb[1] + tb[3]) / 2.0 - (b[1] + b[3]) / 2.0)
    g = g.buffer(max(o['margin'], 0.4), quad_segs=q, join_style='round')
    g = unary_union([g, T.buffer(max(o['halo'], 0.0) + max(o['margin'] * 0.35, 0.8), quad_segs=q)])
    if o['smooth'] > 0:
        s_ = o['smooth']
        g = g.buffer(s_, quad_segs=q).buffer(-s_, quad_segs=q)
    return unary_union(_polys(g))


def _tiles_layout(glyphs, o, q):
    idx = [i for i, g in enumerate(glyphs) if not g.is_empty]
    if not idx:
        return glyphs, None
    allb = unary_union([glyphs[i] for i in idx]).bounds
    cy = (allb[1] + allb[3]) / 2.0
    side = max(o['cap'], max(glyphs[i].bounds[2] - glyphs[i].bounds[0] for i in idx)) + 2 * o['margin']
    pitch = side + o['tile_gap']
    out = list(glyphs)
    tiles = []
    r = min(o['corner'], side / 2.0)
    for k, i in enumerate(idx):
        bx = glyphs[i].bounds
        out[i] = affinity.translate(glyphs[i], k * pitch - (bx[0] + bx[2]) / 2.0, 0.0)
        sq = box(k * pitch - side / 2.0 + r, cy - side / 2.0 + r, k * pitch + side / 2.0 - r, cy + side / 2.0 - r)
        tiles.append(sq.buffer(r, quad_segs=q) if r > 0 else box(k * pitch - side / 2.0, cy - side / 2.0, k * pitch + side / 2.0, cy + side / 2.0))
    return out, unary_union(tiles)


def _hole_center(bounds, o, backing):
    minx, miny, maxx, maxy = bounds
    r = o['hole_d'] / 2.0
    gap = o['hole_gap']
    cx, cy = (minx + maxx) / 2.0, (miny + maxy) / 2.0
    pos = o['hole']
    x, y = cx, cy
    if pos == 'left':
        x = minx - gap - r
        y = cy
    elif pos == 'right':
        x = maxx + gap + r
        y = cy
    elif pos.startswith('top'):
        y = maxy + gap + r
        if pos == 'top-left':
            x = minx + r + o['wall']
        elif pos == 'top-right':
            x = maxx - r - o['wall']
    elif pos.startswith('bottom'):
        y = miny - gap - r
        if pos == 'bottom-left':
            x = minx + r + o['wall']
        elif pos == 'bottom-right':
            x = maxx - r - o['wall']
    return x + o['hole_dx'], y + o['hole_dy']


def build_shapes(o):
    q = o['quality']
    t_all = o['text'].strip()
    n_left = None
    if o['svg_m'] and t_all and '\n' not in t_all:
        spaces = [m.start() for m in re.finditer(r'\s', t_all)]
        cut = min(spaces, key=lambda i: abs(i - len(t_all) / 2.0)) if spaces else len(t_all) // 2
        parts_t = [t_all[:cut].strip(), t_all[cut:].strip()]
        gl_parts = [text_glyphs(x, o['font'], o['cap'], o['spacing'], o['line_gap'], 'left', steps=max(4, q)) if x else [] for x in parts_t]
        n_left = len(gl_parts[0])
        glyphs = gl_parts[0] + gl_parts[1]
    else:
        glyphs = text_glyphs(o['text'], o['font'], o['cap'], o['spacing'], o['line_gap'], o['align'], steps=max(4, q)) if o['text'].strip() else []

    def tf(g):
        if g.is_empty:
            return g
        if o['italic']:
            g = affinity.skew(g, xs=o['italic'], origin=(0, 0))
        if o['bold']:
            g = g.buffer(o['bold'] / 2.0, quad_segs=q, join_style='round')
        if o['round']:
            g = _round_shape(g, o['round'], q)
        return _clean(g, 0.02, 0.01)
    glyphs = [tf(g) for g in glyphs]
    tiles_back = None
    if o['shape'] == 'tiles':
        glyphs, tiles_back = _tiles_layout(glyphs, o, q)
    if o['icon'] != 'none':
        U = unary_union([g for g in glyphs if not g.is_empty])
        if not U.is_empty:
            ub = U.bounds
            ic = _icon_geom(o['icon'], o['cap'] * o['icon_scale'])
            ib = ic.bounds
            gapx = max(o['cap'] * 0.28 + o['spacing'], 0.6)
            cyc = (ub[1] + ub[3]) / 2.0
            if o['icon_pos'] == 'left':
                dx = ub[0] - gapx - ib[2]
            else:
                dx = ub[2] + gapx - ib[0]
            glyphs = glyphs + [affinity.translate(ic, dx, cyc)]
    if o['svg_l'] or o['svg_r'] or o['svg_m']:
        U = unary_union([g for g in glyphs if not g.is_empty]) if glyphs else Polygon()
        ub = U.bounds if not U.is_empty else (0.0, 0.0, 0.0, o['cap'])
        hs = o['svg_h'] or o['cap'] * 1.5
        cyc = (ub[1] + ub[3]) / 2.0
        hs_in = o['svg_h'] or o['cap'] * 1.4
        sm = _side_svg(o['svg_m'], (hs_in if n_left is not None else hs) * o['svg_pm'], o['cap'])
        if sm is not None and n_left is not None:
            mb = sm.bounds
            ymid = o['cap'] / 2.0
            gl_l, gl_r = glyphs[:n_left], glyphs[n_left:]
            ul = unary_union([g for g in gl_l if not g.is_empty]) if gl_l else Polygon()
            ur = unary_union([g for g in gl_r if not g.is_empty]) if gl_r else Polygon()
            gap = o['svg_gap']
            if not ul.is_empty:
                gl_l = [affinity.translate(g, mb[0] - gap - ul.bounds[2], 0.0) if not g.is_empty else g for g in gl_l]
            if not ur.is_empty:
                gl_r = [affinity.translate(g, mb[2] + gap - ur.bounds[0], 0.0) if not g.is_empty else g for g in gl_r]
            sm = affinity.translate(sm, 0.0, ymid)
            glyphs = gl_l + gl_r + [sm]
            allu = unary_union([g for g in glyphs if not g.is_empty])
            ub = allu.bounds
            cyc = ymid
            sm = None
        elif sm is not None:
            mb = sm.bounds
            cyc = 0.0
            if not U.is_empty:
                glyphs = [affinity.translate(g, 0.0, mb[1] - o['svg_gap'] - ub[3]) if not g.is_empty else g for g in glyphs]
                cx0 = (ub[0] + ub[2]) / 2.0
                glyphs = [affinity.translate(g, -cx0, 0.0) if not g.is_empty else g for g in glyphs]
            glyphs = glyphs + [sm]
            ub = (mb[0], mb[1], mb[2], mb[3])
        for key, side in (('svg_l', -1), ('svg_r', 1)):
            sg = _side_svg(o[key], hs * (o['svg_pl'] if side < 0 else o['svg_pr']), o['cap'])
            if sg is None:
                continue
            sb = sg.bounds
            if side < 0:
                dx = ub[0] - o['svg_gap'] - sb[2]
            else:
                dx = ub[2] + o['svg_gap'] - sb[0]
            glyphs = glyphs + [affinity.translate(sg, dx, cyc)]
    T = unary_union(glyphs)
    if T.is_empty:
        raise ValueError('Rien à imprimer avec ces réglages')
    if o['mirror']:
        bx0, _, bx1, _ = T.bounds
        glyphs = [affinity.scale(g, -1, 1, origin=((bx0 + bx1) / 2.0, 0)) if not g.is_empty else g for g in glyphs]
        T = unary_union(glyphs)
    minx, miny, maxx, maxy = T.bounds
    jn = {'round': 'round', 'mitre': 'mitre', 'bevel': 'bevel'}[o['join']]
    mode = o['mode']
    plain = _plain_backing(T, o, q)
    if o['shape'] == 'tiles' and tiles_back is not None:
        plain = tiles_back
    elif o['shape'] == 'initial':
        plain = _initial_back(T, o, q)
    band_poly = Polygon()
    band_letters = Polygon()
    if o['shape'] == 'plate' and o['band'] and plain is not None:
        pb = plain.bounds
        hh_ = pb[3] - pb[1]
        bw = hh_ * 0.34
        r_ = min(o['corner'], (pb[2] - pb[0] + bw) / 2.0, hh_ / 2.0)
        plain = box(pb[0] - bw + r_, pb[1] + r_, pb[2] - r_, pb[3] - r_).buffer(r_, quad_segs=q) if r_ > 0 else box(pb[0] - bw, pb[1], pb[2], pb[3])
        band_poly = plain.intersection(box(pb[0] - bw - 1.0, pb[1] - 1.0, pb[0], pb[3] + 1.0))
        capc = min(o['cap'] * 0.55, bw * 0.62)
        cg = unary_union(text_glyphs(o['band_code'], o['font'], capc, 0.0, 1.0, 'center', steps=max(4, q)))
        cb = cg.bounds
        band_letters = affinity.translate(cg, pb[0] - bw / 2.0 - (cb[0] + cb[2]) / 2.0, pb[1] + hh_ * 0.27 - (cb[1] + cb[3]) / 2.0)
        band_letters = band_letters.intersection(band_poly.buffer(-0.4))
    if mode == 'letters':
        back = T
    elif plain is not None:
        back = plain
    else:
        back = T.buffer(max(o['margin'], 0.01), quad_segs=q, join_style=jn, mitre_limit=2.5)
        if o['smooth'] > 0:
            s = o['smooth']
            back = back.buffer(s, quad_segs=q, join_style='round').buffer(-s, quad_segs=q, join_style='round')
        back = unary_union(_polys(back))
    hole = None
    loop = None
    if o['hole'] != 'none':
        hb = back.bounds if o['shape'] in ('plate', 'initial', 'tiles') and plain is not None else (minx, miny, maxx, maxy)
        hx, hy = _hole_center(hb, o, back)
        r = o['hole_d'] / 2.0
        hole = Point(hx, hy).buffer(r, quad_segs=q * 2)
        loop = Point(hx, hy).buffer(r + o['wall'], quad_segs=q * 2)
        back = unary_union([back, loop])
        if o['smooth'] > 0 and mode != 'letters' and plain is None:
            s = min(o['smooth'], o['wall'])
            back = back.buffer(s, quad_segs=q).buffer(-s, quad_segs=q)
    link = o['link']
    back = _connect(unary_union(_polys(back)), link if mode == 'letters' else max(link, 1.2))
    back = _clean(back, 0.05, 0.01)
    if hole is not None:
        hole_cut = hole
    else:
        hole_cut = Polygon()
    T_in = T.intersection(back) if mode != 'letters' else T
    T_in = _clean(T_in, 0.02, 0.0)
    ring = Polygon()
    if o['border'] > 0 and mode in ('relief', 'flat', 'inlay', 'engrave'):
        outer = back.buffer(-o['border_gap'], quad_segs=q)
        inner = back.buffer(-o['border_gap'] - o['border'], quad_segs=q)
        ring = _clean(outer.difference(inner), 0.05, 0.01)
        if hole is not None:
            ring = ring.difference(hole.buffer(0.01))
        ring = ring.difference(T_in.buffer(0.3, quad_segs=2))
        ring = _clean(ring, 0.05, 0.01)
    body = back.difference(hole_cut) if not hole_cut.is_empty else back
    gl = []
    for g in glyphs:
        if g.is_empty:
            gl.append(g)
            continue
        g2 = g if mode == 'letters' else g.intersection(back)
        if not hole_cut.is_empty:
            g2 = g2.difference(hole_cut)
        gl.append(_clean(g2, 0.02, 0.0))
    letters = _clean(unary_union(gl), 0.02, 0.0)
    halo = Polygon()
    halo_out = Polygon()
    if not band_poly.is_empty:
        band_poly = band_poly.intersection(back)
        if not ring.is_empty:
            band_poly = band_poly.difference(ring.buffer(0.02))
        band_poly = _clean(band_poly.difference(hole_cut.buffer(0.01)) if not hole_cut.is_empty else band_poly, 0.05, 0.01)
        band_letters = _clean(band_letters.intersection(band_poly) if not band_poly.is_empty else Polygon(), 0.02, 0.0)
    if o['halo'] > 0 and o['halo2'] > 0 and mode == 'relief':
        halo_out = T_in.buffer(o['halo'] + o['halo2'], quad_segs=q, join_style='round').intersection(back)
        if not hole_cut.is_empty:
            halo_out = halo_out.difference(hole_cut.buffer(0.01))
        halo_out = _clean(halo_out, 0.05, 0.01)
    if o['halo'] > 0 and mode in ('relief', 'inlay', 'engrave'):
        halo = T_in.buffer(o['halo'], quad_segs=q, join_style='round').intersection(back)
        if not hole_cut.is_empty:
            halo = halo.difference(hole_cut.buffer(0.01))
        halo = _clean(halo, 0.05, 0.01)
    return {'T': T, 'back': back, 'body': _clean(body, 0.05, 0.0), 'letters': letters, 'glyphs': gl, 'ring': ring, 'halo': halo, 'halo_out': halo_out, 'band': band_poly, 'band_letters': band_letters, 'hole': hole_cut, 'o': o}


def _tri_poly(poly, z0, z1):
    from trimesh.creation import extrude_polygon
    m = extrude_polygon(poly, z1 - z0)
    v = np.asarray(m.vertices, dtype=float).copy()
    v[:, 2] += z0
    return v, np.asarray(m.faces, dtype=np.int64)


def _solid(geom, z0, z1):
    vs, fs, off = [], [], 0
    for p in _polys(geom):
        if p.is_empty or p.area < 1e-4 or z1 - z0 < 1e-6:
            continue
        v, f = _tri_poly(p, z0, z1)
        vs.append(v)
        fs.append(f + off)
        off += len(v)
    if not vs:
        return None
    return np.vstack(vs), np.vstack(fs)


def _stencil(S):
    g = S['body'].difference(S['letters'])
    return _connect(unary_union(_polys(g)), max(S['o']['link'], 1.0))


def _groups(S):
    o = S['o']
    c2 = o['c2']
    lc = o.get('lc')
    gl = S['glyphs']
    if not lc:
        return [(c2, S['letters'])]
    acc = {}
    for i, g in enumerate(gl):
        if g.is_empty:
            continue
        c = lc[i] if i < len(lc) else c2
        others = [v for k, v in acc.items() if k != c]
        if others:
            ou = unary_union(others)
            if ou.intersects(g):
                g = g.difference(ou)
        acc.setdefault(c, []).append(g)
        if len(acc) > 12:
            raise ValueError('Trop de couleurs différentes (12 maximum)')
    out = [(c, _clean(unary_union(v), 0.02, 0.0)) for c, v in acc.items()]
    out = [(c, g) for c, g in out if not g.is_empty]
    if not out:
        return [(c2, S['letters'])]
    return out


def layers(S):
    """Pièces à imprimer : liste de dicts {name, color, type, geoms:[(géométrie, z0, z1)]} (de bas en haut)."""
    o = S['o']
    base, rel = o['base'], o['relief']
    dep = max(min(o['depth'], base - 0.2), 0.1)
    fl = min(0.6, dep / 2.0)
    body, let, ring = S['body'], S['letters'], S['ring']
    c1, c2 = o['c1'], o['c2']
    n1 = o['n1'] or 'Fond'
    n2 = o['n2'] or 'Texte'
    out = []
    mode = o['mode']

    def _domed(g, zlet):
        n = o['dome']
        if n <= 0 or zlet[1] - zlet[0] < 0.5:
            return [(g,) + zlet]
        dz = (zlet[1] - zlet[0]) / (n + 1)
        res_ = []
        for k in range(n + 1):
            gk = g if k == 0 else _clean(g.buffer(-0.32 * k, quad_segs=4, join_style='round'), 0.05, 0.01)
            if gk.is_empty:
                break
            res_.append((gk, zlet[0] + k * dz, zlet[0] + (k + 1) * dz if k < n else zlet[1]))
        return res_ or [(g,) + zlet]

    def text_layers(zlet):
        groups = _groups(S)
        res = []
        for gi, (c, g) in enumerate(groups):
            res.append({'name': n2 if len(groups) == 1 else f'{n2} {gi + 1}', 'color': c, 'type': o['t2'], 'geoms': _domed(g, zlet)})
        if not ring.is_empty:
            tgt = next((r for r in res if r['color'] == c2), None)
            if tgt is None:
                res.append({'name': n2, 'color': c2, 'type': o['t2'], 'geoms': [(ring, base, base + o['border_h'])]})
            else:
                tgt['geoms'].append((ring, base, base + o['border_h']))
        return res
    if mode == 'relief':
        out.append({'name': n1, 'color': c1, 'type': o['t1'], 'geoms': [(body, 0.0, base)]})
        halo = S.get('halo')
        if halo is not None and not halo.is_empty:
            hh = min(o['halo_h'], rel) if rel > 0 else o['halo_h']
            hg = [(halo, base, base + hh)]
            ho = S.get('halo_out')
            if ho is not None and not ho.is_empty:
                hg = [(ho, base, base + hh * 0.5), (halo, base + hh * 0.5, base + hh)]
            out.append({'name': o['n3'] or 'Liseré', 'color': o['c3'], 'type': o['t3'], 'geoms': hg})
            out.extend(text_layers((base + hh, base + hh + max(rel - hh, 0.4))))
        else:
            out.extend(text_layers((base, base + rel)))
        bp = S.get('band')
        if bp is not None and not bp.is_empty:
            bh = min(o['halo_h'], max(rel, 0.4))
            out.append({'name': o['n3'] or 'Bande', 'color': o['c3'], 'type': o['t3'], 'geoms': [(bp, base, base + bh)]})
            bl = S.get('band_letters')
            if bl is not None and not bl.is_empty:
                tgt = next((r for r in out if r['color'] == c1 and r['name'] == n1), None)
                if tgt is not None:
                    tgt['geoms'].append((bl, base + bh, base + bh + max(rel - bh, 0.4)))
    elif mode == 'flat':
        out.append({'name': n1, 'color': c1, 'type': o['t1'], 'geoms': [(body.difference(let), 0.0, base)]})
        out.extend(text_layers((0.0, base)))
    elif mode in ('inlay', 'engrave'):
        hal = S.get('halo')
        has_h = hal is not None and not hal.is_empty
        pocket = _clean(unary_union([let, hal]), 0.02, 0.0) if has_h else let
        out.append({'name': n1, 'color': c1, 'type': o['t1'], 'geoms': [(body, 0.0, base - dep), (body.difference(pocket), base - dep, base)]})
        zl = (base - dep, base) if mode == 'inlay' else (base - dep, base - dep + fl)
        out.extend(text_layers(zl))
        if has_h:
            hr = _clean(hal.difference(let.buffer(0.02, quad_segs=2)), 0.05, 0.01)
            if not hr.is_empty:
                out.append({'name': o['n3'] or 'Liseré', 'color': o['c3'], 'type': o['t3'], 'geoms': [(hr, zl[0], zl[1])]})
    elif mode == 'cutout':
        out.append({'name': n1, 'color': c1, 'type': o['t1'], 'geoms': [(_stencil(S), 0.0, base)]})
    else:
        groups = _groups(S)
        rest = _clean(body.difference(unary_union([g for _, g in groups])), 0.05, 0.0)
        res = []
        for gi, (c, g) in enumerate(groups):
            if len(groups) == 1:
                g = body
            elif gi == 0 and not rest.is_empty:
                g = _clean(unary_union([g, rest.buffer(0.03, quad_segs=2)]).intersection(body), 0.02, 0.03)
            res.append({'name': n2 if len(groups) == 1 else f'{n2} {gi + 1}', 'color': c, 'type': o['t2'], 'geoms': [(g, 0.0, base)]})
        out.extend(res)
    return out


def build_parts(S):
    parts = []
    for ly in layers(S):
        vs, fs, off = [], [], 0
        for g, z0, z1 in ly['geoms']:
            r = _solid(g, z0, z1)
            if r is None:
                continue
            vs.append(r[0])
            fs.append(r[1] + off)
            off += len(r[0])
        if not vs:
            continue
        parts.append({'name': ly['name'], 'color': ly['color'], 'type': ly['type'], 'v': np.vstack(vs), 'f': np.vstack(fs)})
    if not parts:
        raise ValueError('Rien à imprimer avec ces réglages')
    allv = np.vstack([p['v'] for p in parts])
    lo = allv.min(axis=0)
    hi = allv.max(axis=0)
    shift = np.array([(lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, lo[2]])
    for p in parts:
        p['v'] = p['v'] - shift
    return parts, [float(hi[0] - lo[0]), float(hi[1] - lo[1]), float(hi[2] - lo[2])]


def geom_path(geom, digits=2):
    if geom is None or geom.is_empty:
        return ''
    out = []
    for p in _polys(geom):
        for ring in [p.exterior] + list(p.interiors):
            c = list(ring.coords)
            out.append('M' + 'L'.join('%.*f %.*f' % (digits, x, digits, -y) for x, y in c) + 'Z')
    return ''.join(out)


def preview_payload(S):
    back = S['back']
    minx, miny, maxx, maxy = back.bounds
    pad = 1.5
    vb = [minx - pad, -maxy - pad, (maxx - minx) + 2 * pad, (maxy - miny) + 2 * pad]
    ly = layers(S)
    items = []
    for item in ly:
        for g, z0, z1 in item['geoms']:
            if g is not None and not g.is_empty:
                items.append((z1, z0, item['color'], g))
    items.sort(key=lambda t: (t[0], t[1]))
    lay = [{'c': c, 'd': geom_path(g)} for _, _, c, g in items]
    grams = []
    for item in ly:
        vol = 0.0
        for g, z0, z1 in item['geoms']:
            vol += g.area * (z1 - z0)
        grams.append({'name': item['name'], 'color': item['color'], 'g': round(vol * DENSITY / 1000.0, 2)})
    th = max([z1 for item in ly for _, _, z1 in item['geoms']] + [0])
    return {'viewbox': vb, 'layers': lay, 'size': [round(maxx - minx, 1), round(maxy - miny, 1), round(th, 1)], 'grams': grams}


def to_stl(parts):
    v = np.vstack([p['v'] for p in parts])
    offs = np.cumsum([0] + [len(p['v']) for p in parts[:-1]])
    f = np.vstack([p['f'] + o for p, o in zip(parts, offs)])
    tri = v[f]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1)
    ln[ln == 0] = 1.0
    n = n / ln[:, None]
    rec = np.zeros(len(f), dtype=[('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')])
    rec['n'] = n
    rec['v'] = tri
    return b'Stellio Porte-cles'.ljust(80, b' ') + struct.pack('<I', len(f)) + rec.tobytes()


def to_3mf(parts, assembly_name, bed=256.0):
    filaments = []
    for p in parts:
        rgb = _rgb(p['color'])
        if rgb not in filaments:
            filaments.append(rgb)
    ftypes = []
    for rgb in filaments:
        t = next((p['type'] for p in parts if _rgb(p['color']) == rgb), 'PLA')
        ftypes.append(t or 'PLA')
    objects, materials, parts_cfg, comps = [], [], [], []
    total = 0
    for k, p in enumerate(parts, start=1):
        v = p['v']
        verts = ''.join('<vertex x="%.5f" y="%.5f" z="%.5f"/>' % (x, y, z) for x, y, z in v.tolist())
        tris = ''.join('<triangle v1="%d" v2="%d" v3="%d"/>' % (a, b, c) for a, b, c in p['f'].tolist())
        r, g_, b_ = _rgb(p['color'])
        mat_id = 100000 + k
        materials.append('<basematerials id="%d"><base name="%02X%02X%02X" displaycolor="#%02X%02X%02XFF"/></basematerials>' % (mat_id, r, g_, b_, r, g_, b_))
        objects.append('<object id="%d" name=%s pid="%d" pindex="0" type="model"><mesh><vertices>%s</vertices><triangles>%s</triangles></mesh></object>' % (k, quoteattr(p['name']), mat_id, verts, tris))
        n_f = len(p['f'])
        parts_cfg.append('<part id="%d" subtype="normal_part"><metadata key="name" value=%s/><metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>'
                         '<metadata key="extruder" value="%d"/><mesh_stat face_count="%d" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/></part>'
                         % (k, quoteattr(p['name']), filaments.index((r, g_, b_)) + 1, n_f))
        comps.append('<component objectid="%d"/>' % k)
        total += n_f
    asm = len(parts) + 1
    objects.append('<object id="%d" name=%s type="model"><components>%s</components></object>' % (asm, quoteattr(assembly_name), ''.join(comps)))
    build = '<item objectid="%d" transform="1 0 0 0 1 0 0 0 1 %.4f %.4f 0" printable="1"/>' % (asm, bed / 2, bed / 2)
    cfg_obj = ('<object id="%d"><metadata key="name" value=%s/><metadata key="extruder" value="1"/><metadata face_count="%d"/>%s</object>' % (asm, quoteattr(assembly_name), total, ''.join(parts_cfg)))
    inst = '<model_instance><metadata key="object_id" value="%d"/><metadata key="instance_id" value="0"/><metadata key="identify_id" value="%d"/></model_instance>' % (asm, asm)
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
             'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" requiredextensions="">\n<metadata name="Application">Stellio</metadata>\n'
             '<metadata name="BambuStudio:3mfVersion">1</metadata>\n<resources>' + ''.join(materials) + ''.join(objects) + '</resources>\n<build>' + build + '</build>\n</model>')
    config = ('<?xml version="1.0" encoding="UTF-8"?>\n<config>' + cfg_obj + '<plate><metadata key="plater_id" value="1"/><metadata key="plater_name" value=""/>'
              '<metadata key="locked" value="false"/>' + inst + '</plate></config>')
    ct = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/><Default Extension="config" ContentType="text/xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    w = int(round(bed))
    project = json.dumps({'from': 'project', 'filament_colour': ['#%02X%02X%02X' % c for c in filaments], 'filament_type': ftypes,
                          'printable_area': ['0x0', '%dx0' % w, '%dx%d' % (w, w), '0x%d' % w]}, indent=2)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', ct)
        zf.writestr('_rels/.rels', rels)
        zf.writestr('3D/3dmodel.model', model)
        zf.writestr('Metadata/model_settings.config', config)
        zf.writestr('Metadata/project_settings.config', project)
    return buf.getvalue()


def _is_unc(path):
    return path.startswith('//') or path.startswith('\\\\')


def _unc(path):
    return path.replace('\\', '/')


def _dest_dir(source_id, sub_rel):
    """Dossier de sortie = source + sous-dossier choisis dans la fenêtre (obligatoire).
    Les dossiers réseau (SMB) sont acceptés. Lève ValueError si le choix manque ou est invalide."""
    if not source_id:
        raise ValueError("Aucun dossier sélectionné : choisissez où enregistrer la pièce")
    conn = get_db()
    try:
        row = conn.execute("SELECT path FROM sources WHERE id = ? AND user_id = ?", (source_id, session['user_id'])).fetchone()
    finally:
        conn.close()
    if not row or not row['path']:
        raise ValueError("Dossier de destination introuvable")
    base = row['path']
    parts = [x for x in (sub_rel or '').replace('\\', '/').strip('/').split('/') if x]
    if any(x in ('.', '..') or re.search(r'[<>:"|?*]', x) for x in parts):
        raise ValueError("Dossier de destination invalide")
    if _is_unc(base):
        folder = '/'.join([_unc(base).rstrip('/')] + parts)
        kw = _smb_kwargs_for_path(session['user_id'], folder)
        if kw is None:
            raise ValueError("Source réseau introuvable pour ce dossier")
        smbclient.makedirs(folder, exist_ok=True, **kw)
    else:
        folder = os.path.join(base, *parts)
        os.makedirs(folder, exist_ok=True)
    return folder


def _resolve_dir(source_id, sub_rel):
    """(dossier, parties) d'un sous-dossier d'une source, SANS rien créer. Lève ValueError si le choix est invalide."""
    conn = get_db()
    try:
        row = conn.execute("SELECT path FROM sources WHERE id = ? AND user_id = ?", (source_id, session['user_id'])).fetchone()
    finally:
        conn.close()
    if not row or not row['path']:
        raise ValueError("Source introuvable")
    base = row['path']
    parts = [x for x in (sub_rel or '').replace('\\', '/').strip('/').split('/') if x]
    if any(x in ('.', '..') or re.search(r'[<>:"|?*\x00-\x1f]', x) for x in parts):
        raise ValueError("Dossier invalide")
    if _is_unc(base):
        folder = '/'.join([_unc(base).rstrip('/')] + parts)
        kw = _smb_kwargs_for_path(session['user_id'], folder)
        if kw is None:
            raise ValueError("Source réseau introuvable pour ce dossier")
        return folder, parts, kw
    return os.path.join(base, *parts), parts, None


def api_keychain_folders():
    """Sous-dossiers d'un dossier d'une source (pour choisir où enregistrer, comme pour les téléchargements)."""
    try:
        folder, parts, kw = _resolve_dir(str(request.args.get('source_id') or ''), request.args.get('sub'))
        names = []
        if kw is not None:
            for e in smbclient.scandir(folder, **kw):
                if e.is_dir() and not e.name.startswith(('.', '$')):
                    names.append(e.name)
        else:
            with os.scandir(folder) as it:
                for e in it:
                    if e.is_dir() and not e.name.startswith('.'):
                        names.append(e.name)
        names.sort(key=str.lower)
        return jsonify({"sub": '/'.join(parts), "folders": names[:500], "truncated": len(names) > 500})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Porte-clés] dossiers illisibles : {e}")
        return jsonify({"error": "Dossier illisible"}), 400


def api_keychain_mkdir():
    """Crée un sous-dossier dans une source (un seul niveau à la fois) et renvoie son chemin relatif."""
    data = request.json or {}
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(data.get('name') or '')).strip('. ')[:80]
    if not name:
        return jsonify({"error": "Nom de dossier invalide"}), 400
    try:
        _f, parts, _kw = _resolve_dir(str(data.get('source_id') or ''), data.get('sub'))
        folder, parts2, kw = _resolve_dir(str(data.get('source_id') or ''), '/'.join(parts + [name]))
        if kw is not None:
            smbclient.makedirs(folder, exist_ok=True, **kw)
        else:
            os.makedirs(folder, exist_ok=True)
        return jsonify({"ok": True, "sub": '/'.join(parts2)})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Porte-clés] création de dossier impossible : {e}")
        return jsonify({"error": "Création du dossier impossible"}), 400


def _asyncable(fn):
    """Corps {"async": true} : le traitement part en tâche de fond (202 + job_id, suivi sur /api/jobs/<id>) si Stellio fournit le service."""
    def wrapper(*a, **k):
        d = request.get_json(silent=True) or {}
        if d.get('async') and run_view_async:
            return run_view_async(fn.__name__, fn)
        return fn(*a, **k)
    wrapper.__name__ = fn.__name__
    return wrapper


def _owner_post(fn):
    def wrapper(*a, **k):
        if session.get('role') == 'viewer':
            return jsonify({"error": "Réservé au compte propriétaire"}), 403
        return fn(*a, **k)
    wrapper.__name__ = fn.__name__
    return wrapper


def api_keychain_browse():
    """Ouvre l'explorateur de fichiers de Stellio (application de bureau) pour choisir le dossier d'enregistrement.
    Le dossier doit se trouver dans une source de la bibliothèque : on renvoie la source et le sous-dossier correspondants."""
    try:
        import webview
        dlg = _wv_dialog(webview, 'FOLDER') if _wv_dialog else webview.FOLDER_DIALOG
        result = webview.windows[0].create_file_dialog(dlg)
    except (ImportError, IndexError, AttributeError):
        return jsonify({"error": "L'explorateur n'est disponible que dans l'application de bureau", "code": "no_picker"}), 501
    except Exception as e:
        app_logger.warning(f"[Porte-clés] explorateur : {e}")
        return jsonify({"error": "Impossible d'ouvrir l'explorateur"}), 500
    folder = (result[0] if result else None)
    if not folder:
        return jsonify({"error": "Annulé", "code": "cancelled"}), 400
    norm = str(folder).replace('\\', '/').rstrip('/')
    conn = get_db()
    try:
        rows = conn.execute("SELECT id, path FROM sources WHERE user_id = ?", (session['user_id'],)).fetchall()
    finally:
        conn.close()
    best = None
    for r in rows:
        base = str(r['path'] or '').replace('\\', '/').rstrip('/')
        if base and (norm.lower() == base.lower() or norm.lower().startswith(base.lower() + '/')):
            if best is None or len(base) > len(best[1]):
                best = (r['id'], base)
    if best is None:
        return jsonify({"error": "Ce dossier n'est dans aucune de tes sources : ajoute-le d'abord comme source, ou choisis un dossier de la liste.", "code": "outside"}), 400
    return jsonify({"source_id": str(best[0]), "sub": norm[len(best[1]):].strip('/'), "path": norm})


def _write_bytes(path, data):
    if not _is_unc(path):
        with open(path, 'wb') as fh:
            fh.write(data)
        return
    kw = _smb_kwargs_for_path(session['user_id'], path)
    if kw is None:
        raise ValueError("Source réseau introuvable pour ce dossier")
    with smbclient.open_file(path, mode='wb', **kw) as fh:
        fh.write(data)


def _num(data, key, default, lo, hi):
    v = data.get(key)
    try:
        x = float(default if v in (None, '') else v)
    except (TypeError, ValueError):
        raise ValueError(f"Paramètre invalide : {key}")
    return min(max(x, lo), hi)

def _clean_name(name, ext):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', (name or '').strip()).strip('. ')
    for e in ('.stl', '.3mf'):
        if name.lower().endswith(e):
            name = name[:-len(e)].rstrip('. ')
    return (name or 'porte-cles')[:120]


def _out_path(folder, name, ext):
    base = _clean_name(name, ext)
    unc = _is_unc(folder)
    kw = (_smb_kwargs_for_path(session['user_id'], folder) or {}) if unc else {}
    join = (lambda n: _unc(folder).rstrip('/') + '/' + n) if unc else (lambda n: os.path.join(folder, n))
    exists = (lambda p: smbclient.path.exists(p, **kw)) if unc else os.path.exists
    candidate = join(base + ext)
    n = 2
    while exists(candidate):
        candidate = join(f'{base}_{n}{ext}')
        n += 1
    return candidate



def _shapes_from(data):
    o = _opts(data)
    return build_shapes(o)


def _err(e):
    return jsonify({"error": str(e)}), 400


def api_keychain_fonts():
    reg = font_registry()
    items = [{'id': f['id'], 'name': f['name'], 'cat': f['cat'], 'src': f['src']} for f in reg.values()]
    sysf = [] if request.args.get('system') != '1' else [{'id': f['id'], 'name': f['name'], 'cat': f['cat'], 'src': f['src']} for f in system_fonts().values()]
    sysf.sort(key=lambda x: x['name'].lower())
    ud = _user_dir()
    return jsonify({"fonts": items, "system": sysf, "user_dir": ud})


def api_keychain_font_samples():
    data = request.get_json(silent=True) or {}
    text = str(data.get('text') or 'Abc')[:MAX_TEXT].split('\n')[0] or 'Abc'
    reg = font_registry()
    ids = data.get('ids')
    if isinstance(ids, list):
        ids = [str(i) for i in ids[:60]]
    else:
        ids = list(reg.keys())[:60]
    out = []
    for fid in ids:
        if fid not in reg:
            continue
        try:
            g, _ = text_geometry(text, fid, 10.0, 0.3, steps=4)
            minx, miny, maxx, maxy = g.bounds
            out.append({'id': fid, 'd': geom_path(g, 1), 'vb': [round(minx - 0.5, 1), round(-maxy - 0.5, 1), round(maxx - minx + 1, 1), round(maxy - miny + 1, 1)]})
        except Exception:
            out.append({'id': fid, 'd': '', 'vb': [0, 0, 1, 1]})
    return jsonify({"samples": out})


def _reset_fonts():
    global _registry
    with _lock:
        _registry = None
        _fonts.clear()
        _glyph_cache.clear()


def api_keychain_font_add():
    import base64
    data = request.get_json(silent=True) or {}
    raw_name = os.path.basename(str(data.get('name') or 'police').replace('\\', '/'))
    stem, ext = os.path.splitext(raw_name)
    ext = ext.lower()
    if ext not in ('.ttf', '.otf'):
        return jsonify({"error": "Format de police non pris en charge (.ttf ou .otf)"}), 400
    try:
        blob = base64.b64decode(str(data.get('data') or ''), validate=False)
    except Exception:
        return jsonify({"error": "Fichier illisible"}), 400
    if not blob or len(blob) > MAX_FONT_BYTES:
        return jsonify({"error": "Fichier de police vide ou trop volumineux (10 Mo maximum)"}), 400
    try:
        f = TTFont(io.BytesIO(blob), lazy=False, fontNumber=0)
        cm = f.getBestCmap() or {}
        if not any(ord(c) in cm for c in 'AaeE'):
            return jsonify({"error": "Cette police ne contient pas de lettres latines"}), 400
        f.getGlyphSet()
        ok = _font_name_of(f)
    except Exception:
        return jsonify({"error": "Police invalide ou corrompue"}), 400
    clean = re.sub(r'[^\w\- ]', '_', stem).strip(' ._')[:60] or 'police'
    folder = _user_dir()
    if not folder:
        return jsonify({"error": "Dossier de polices indisponible"}), 500
    try:
        os.makedirs(folder, exist_ok=True)
        fn = clean + ext
        n = 2
        while os.path.exists(os.path.join(folder, fn)):
            fn = f'{clean}_{n}{ext}'
            n += 1
        with open(os.path.join(folder, fn), 'wb') as fh:
            fh.write(blob)
    except OSError as e:
        app_logger.warning(f"[Porte-clés] police non enregistrée : {e}")
        return jsonify({"error": "Impossible d'enregistrer la police"}), 500
    _reset_fonts()
    return jsonify({"ok": True, "id": 'u:' + fn, "name": os.path.splitext(fn)[0], "label": ok})


def api_keychain_font_delete():
    data = request.get_json(silent=True) or {}
    fid = str(data.get('id') or '')
    if not fid.startswith('u:'):
        return jsonify({"error": "Seules tes polices ajoutées peuvent être supprimées"}), 400
    fn = fid[2:]
    folder = _user_dir()
    if not folder or fn != os.path.basename(fn) or not fn.lower().endswith(('.ttf', '.otf')):
        return jsonify({"error": "Police introuvable"}), 400
    p = os.path.join(folder, fn)
    if not os.path.isfile(p):
        return jsonify({"error": "Police introuvable"}), 400
    try:
        os.remove(p)
    except OSError:
        return jsonify({"error": "Suppression impossible"}), 500
    _reset_fonts()
    return jsonify({"ok": True})


def api_keychain_preview():
    try:
        S = _shapes_from(request.get_json(silent=True) or {})
        return jsonify(preview_payload(S))
    except ValueError as e:
        return _err(e)
    except Exception as e:
        app_logger.warning(f"[Porte-clés] aperçu : {e}")
        return jsonify({"error": "Aperçu impossible avec ces réglages"}), 400


def api_keychain_mesh():
    try:
        S = _shapes_from(request.get_json(silent=True) or {})
        parts, size = build_parts(S)
    except ValueError as e:
        return _err(e)
    except Exception as e:
        app_logger.warning(f"[Porte-clés] maillage : {e}")
        return jsonify({"error": "Maillage impossible avec ces réglages"}), 400
    total = sum(len(p['f']) for p in parts)
    out = []
    step = max(1, int(math.ceil(total / float(MAX_FACES_VIEW))))
    for p in parts:
        f = p['f'][::step] if step > 1 else p['f']
        out.append({'name': p['name'], 'color': p['color'], 'vertices': [round(x, 3) for x in p['v'].ravel().tolist()], 'faces': f.ravel().tolist()})
    return jsonify({"parts": out, "size": [round(x, 2) for x in size], "faces": int(total)})


def api_keychain_convert():
    data = request.get_json(silent=True) or {}
    fmt = str(data.get('format') or '3mf').lower()
    if fmt not in ('stl', '3mf'):
        return jsonify({"error": "Format inconnu"}), 400
    try:
        S = _shapes_from(data)
        parts, size = build_parts(S)
        folder = _dest_dir(str(data.get('source_id') or '').strip() or None, data.get('target_subfolder'))
        ext = '.' + fmt
        base = _clean_name(data.get('filename') or re.sub(r'[^\w\- ]', '', S['o']['text'].split('\n')[0]).strip() or 'porte-cles', ext)
        name = base
        out_path = _out_path(folder, name, ext)
        blob = to_3mf(parts, os.path.splitext(os.path.basename(_unc(out_path)))[0]) if fmt == '3mf' else to_stl(parts)
        _write_bytes(out_path, blob)
    except ValueError as e:
        return _err(e)
    except Exception as e:
        app_logger.warning(f"[Porte-clés] échec : {e}")
        return jsonify({"error": f"Échec de la création du fichier : {e}"}), 500
    try:
        invalidate_cache()
    except Exception:
        pass
    return jsonify({"output_path": out_path, "output_filename": os.path.basename(_unc(out_path)), "faces": int(sum(len(p['f']) for p in parts)), "size": [round(x, 1) for x in size]})


_ROUTES = (
    ('/api/x/keychain/fonts', ['GET'], 'api_keychain_fonts', ('login_required', )),
    ('/api/x/keychain/font_add', ['POST'], 'api_keychain_font_add', ('login_required', '_owner_post')),
    ('/api/x/keychain/font_delete', ['POST'], 'api_keychain_font_delete', ('login_required', '_owner_post')),
    ('/api/x/keychain/font_samples', ['POST'], 'api_keychain_font_samples', ('login_required', '_owner_post')),
    ('/api/x/keychain/folders', ['GET'], 'api_keychain_folders', ('login_required', )),
    ('/api/x/keychain/browse', ['POST'], 'api_keychain_browse', ('login_required', '_owner_post')),
    ('/api/x/keychain/mkdir', ['POST'], 'api_keychain_mkdir', ('login_required', '_owner_post')),
    ('/api/x/keychain/preview', ['POST'], 'api_keychain_preview', ('login_required', '_owner_post')),
    ('/api/x/keychain/mesh', ['POST'], 'api_keychain_mesh', ('login_required', '_owner_post')),
    ('/api/x/keychain/convert', ['POST'], 'api_keychain_convert', ('login_required', '_owner_post', '_asyncable')),
)


def init(ns, routes=True):
    g = globals()
    g['_MAIN'] = ns
    missing = [n for n in _REQUIRED if n not in ns]
    if missing:
        raise RuntimeError(f"keychain.init : services manquants : {missing}")
    for n in _REQUIRED + _OPTIONAL + _OVERRIDABLE:
        if n in ns:
            g[n] = ns[n]
    if routes:
        for rule, methods, fname, decos in _ROUTES:
            view = g[fname]
            for d in reversed(decos):
                view = g[d](view)
            g['app'].add_url_rule(rule, endpoint='keychain_' + fname, view_func=view, methods=methods)
    return {}
