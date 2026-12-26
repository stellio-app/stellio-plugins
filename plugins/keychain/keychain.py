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
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import nearest_points, unary_union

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
    if not text.strip():
        raise ValueError('Écrivez un texte (prénom, mot…)')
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
        'shape': sel('shape', 'contour', ('contour', 'rect', 'rounded', 'pill', 'ellipse', 'hex', 'octagon')),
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
    if sh == 'rounded':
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
    glyphs = text_glyphs(o['text'], o['font'], o['cap'], o['spacing'], o['line_gap'], o['align'], steps=max(4, q))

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
        hx, hy = _hole_center((minx, miny, maxx, maxy), o, back)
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
    return {'T': T, 'back': back, 'body': _clean(body, 0.05, 0.0), 'letters': letters, 'glyphs': gl, 'ring': ring, 'hole': hole_cut, 'o': o}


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

    def text_layers(zlet):
        groups = _groups(S)
        res = []
        for gi, (c, g) in enumerate(groups):
            res.append({'name': n2 if len(groups) == 1 else f'{n2} {gi + 1}', 'color': c, 'type': o['t2'], 'geoms': [(g,) + zlet]})
        if not ring.is_empty:
            tgt = next((r for r in res if r['color'] == c2), None)
            if tgt is None:
                res.append({'name': n2, 'color': c2, 'type': o['t2'], 'geoms': [(ring, base, base + o['border_h'])]})
            else:
                tgt['geoms'].append((ring, base, base + o['border_h']))
        return res
    if mode == 'relief':
        out.append({'name': n1, 'color': c1, 'type': o['t1'], 'geoms': [(body, 0.0, base)]})
        out.extend(text_layers((base, base + rel)))
    elif mode == 'flat':
        out.append({'name': n1, 'color': c1, 'type': o['t1'], 'geoms': [(body.difference(let), 0.0, base)]})
        out.extend(text_layers((0.0, base)))
    elif mode in ('inlay', 'engrave'):
        out.append({'name': n1, 'color': c1, 'type': o['t1'], 'geoms': [(body, 0.0, base - dep), (body.difference(let), base - dep, base)]})
        out.extend(text_layers((base - dep, base) if mode == 'inlay' else (base - dep, base - dep + fl)))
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
    o = S['o']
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
