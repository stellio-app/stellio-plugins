"""Stellio — plugin signé « SVG vers 3D » (catalogue stellio-plugins)

Transforme un dessin SVG en pièce imprimable : extrusion, plaque + relief, ou pochoir découpé. Le SVG est lu localement (chemins, formes,
transformations), mis à l'échelle en millimètres, puis enregistré en STL ou 3MF dans une source de la bibliothèque, ou en SVG / DXF 2D pour une découpeuse laser.
Plugin à code hôte : installé signé par une clé de confiance (voir docs/plugins.md). Routes : /api/x/svg-print/… ; page : svg.html.
"""
import math
import os
import re
import struct
import xml.etree.ElementTree as ET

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
from shapely.ops import unary_union
from shapely.validation import make_valid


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
_POLYGONS = {'hexagon': (6, 0.0), 'octagon': (8, -math.pi / 8), 'diamond': (4, 0.0)}


def _round_corners(plate, rr):
    minx, miny, maxx, maxy = plate.bounds
    rr = min(rr, (maxx - minx) / 2 - 0.01, (maxy - miny) / 2 - 0.01)
    if rr <= 0:
        return plate
    return plate.buffer(-rr, join_style=1).buffer(rr, quad_segs=10)


def _stadium(cx, cy, hw, hh):
    if abs(hw - hh) < 1e-6:
        return Point(cx, cy).buffer(hw, quad_segs=32)
    if hw > hh:
        return LineString([(cx - hw + hh, cy), (cx + hw - hh, cy)]).buffer(hh, quad_segs=16)
    return LineString([(cx, cy - hh + hw), (cx, cy + hh - hw)]).buffer(hw, quad_segs=16)


def _regular(cx, cy, hw, hh, sides, rot):
    """Polygone régulier (sommet à l'angle rot) le plus petit qui contient le rectangle de demi-côtés (hw, hh) centré en (cx, cy)."""
    normals = [rot + math.pi / sides + 2 * math.pi * k / sides for k in range(sides)]
    reach = max(sx * hw * math.cos(n) + sy * hh * math.sin(n) for n in normals for sx in (-1, 1) for sy in (-1, 1))
    radius = reach / math.cos(math.pi / sides)
    return Polygon([(cx + radius * math.cos(rot + 2 * math.pi * k / sides), cy + radius * math.sin(rot + 2 * math.pi * k / sides)) for k in range(sides)])


def _plate_geom(g, opts):
    """Plaque autour du dessin g : forme choisie, marge, dimensions imposées (0 = automatique) et coins arrondis."""
    margin = max(0.0, float(opts.get('margin') or 0))
    shape = opts.get('plate_shape', 'rect')
    pw = float(opts.get('plate_w') or 0)
    ph = float(opts.get('plate_h') or 0)
    minx, miny, maxx, maxy = g.bounds
    cx, cy = (minx + maxx) / 2, (miny + maxy) / 2
    w, h = maxx - minx, maxy - miny
    if shape == 'outline':
        plate = g.buffer(margin, join_style=1)
        return unary_union([Polygon(p.exterior) for p in (plate.geoms if hasattr(plate, 'geoms') else [plate])])
    hw, hh = w / 2 + margin, h / 2 + margin
    if shape == 'square':
        if float(opts.get('hole_mm') or 0) > 0:
            hh = max(hh, h / 2 + float(opts['hole_mm']) + 3.5)
        hw = hh = max(hw, hh)
    if shape == 'round':
        hw = hh = max(math.hypot(w, h) / 2 + margin, 1.0)
    if shape in ('square', 'round') and (pw > 0 or ph > 0):
        hw = hh = max(pw, ph) / 2
    elif pw > 0 or ph > 0:
        hw = pw / 2 if pw > 0 else hw
        hh = ph / 2 if ph > 0 else hh
    forced = pw > 0 or ph > 0
    if shape in ('rect', 'square'):
        top = 0.0
        if shape == 'rect' and not forced and float(opts.get('hole_mm') or 0) > 0:
            top = max(0.0, float(opts['hole_mm']) + 3.5 - margin)
        plate = box(cx - hw, cy - hh, cx + hw, cy + hh + top)
        rr = float(opts.get('corner') or 0)
        if rr > 0:
            plate = _round_corners(plate, rr)
    elif shape == 'round':
        plate = Point(cx, cy).buffer(hw, quad_segs=32)
    elif shape == 'ellipse':
        k = 1.0 if forced else math.sqrt(2.0)
        plate = affinity.scale(Point(cx, cy).buffer(1.0, quad_segs=32), hw * k, hh * k)
    elif shape == 'stadium':
        top = 0.0
        if not forced:
            if float(opts.get('hole_mm') or 0) > 0:
                top = max(0.0, float(opts['hole_mm']) + 3.5 - margin)
                hh += top / 2
            if hw >= hh:
                hw = hw + hh
            else:
                hh = hh + hw
        plate = _stadium(cx, cy + top / 2, hw, hh)
    elif shape in _POLYGONS:
        sides, rot = _POLYGONS[shape]
        plate = _regular(cx, cy, w / 2 + margin, h / 2 + margin, sides, rot)
        if forced:
            b = plate.bounds
            plate = affinity.scale(plate, (2 * hw) / (b[2] - b[0]), (2 * hh) / (b[3] - b[1]), origin=((b[0] + b[2]) / 2, (b[1] + b[3]) / 2))
    else:
        raise SvgError('Forme de plaque inconnue')
    if forced and not plate.buffer(1e-4).contains(g):
        raise SvgError('La plaque est plus petite que le dessin : agrandissez ses dimensions ou changez de forme')
    return plate


def _hang_hole(plate, g, hd):
    """Trou de suspension au centre du haut de la plaque, descendu si besoin jusqu'à la première position où il tient avec au moins 1 mm de paroi."""
    pb = plate.bounds
    hx = (pb[0] + pb[2]) / 2
    keep = g.buffer(0.8)
    top = pb[3] - hd / 2 - 1.5
    steps = int(max(0.0, (pb[3] - pb[1]) * 0.6) / 0.5) + 1
    seen_inside = False
    for i in range(steps):
        hole = Point(hx, top - 0.5 * i).buffer(hd / 2, quad_segs=16)
        if not plate.buffer(1e-6).contains(hole.buffer(1.0 if i else 0.0)):
            continue
        seen_inside = True
        if not hole.intersects(keep):
            return hole
    if seen_inside:
        raise SvgError('Le trou de suspension chevauche le dessin : augmentez la marge')
    raise SvgError('Le trou de suspension ne tient pas dans la plaque : augmentez la marge')


def _bridge_line(a, b, width):
    return LineString([a, b]).buffer(width / 2.0, cap_style=3)


def _join_islands(geom, width, count=2):
    """Relie chaque morceau isolé au plus gros par 1 ou 2 ponts droits, dont la largeur s'adapte à la taille du morceau (au plus `width`)."""
    from shapely.geometry import Point
    from shapely.ops import nearest_points
    pg = _polys_only(geom)
    polys = sorted(pg.geoms if hasattr(pg, 'geoms') else [pg], key=lambda q: -q.area)
    if len(polys) < 2:
        return geom
    main = polys[0]
    rest = polys[1:]
    width = max(0.4, min(3.0, float(width)))
    while rest:
        k = min(range(len(rest)), key=lambda i: main.distance(rest[i]))
        q = rest.pop(k)
        x0, y0, x1, y1 = q.bounds
        small, large = min(x1 - x0, y1 - y0), max(x1 - x0, y1 - y0)
        bw = max(min(0.6, width), min(width, 0.3 * small))
        parts = [main, q]
        links = []
        if int(count) >= 2 and large >= 12.0 * bw:
            horiz = (x1 - x0) >= (y1 - y0)
            for d in (((-1.0, 0.0), (1.0, 0.0)) if horiz else ((0.0, -1.0), (0.0, 1.0))):
                o = max(q.exterior.coords, key=lambda c: c[0] * d[0] + c[1] * d[1])
                span = max(x1 - x0, y1 - y0) + 1.0e4
                hit = LineString([o, (o[0] + d[0] * span, o[1] + d[1] * span)]).intersection(main)
                if not hit.is_empty:
                    links.append(nearest_points(Point(o), hit))
        if len(links) < 2:
            links = [nearest_points(q, main)]
        for a, b in links:
            if a.distance(b) > 1e-6:
                parts.append(_bridge_line(a, b, bw))
        main = unary_union(parts)
    return main


def _keyholes(area, opts):
    """Trous d'accrochage en serrure (grand trou en bas, fente étroite au-dessus) placés dans le haut de la zone `area`."""
    from shapely.geometry import Point
    d = float(opts['lamp_hang_d'])
    x0, y0, x1, y1 = area.bounds
    slot = d * 1.1
    top = y1 - 6.0
    cy = top - slot
    xs = [(x0 + x1) / 2.0] if int(opts.get('lamp_hang_n') or 1) < 2 else [x0 + (x1 - x0) * 0.25, x0 + (x1 - x0) * 0.75]
    parts = []
    for x in xs:
        parts.append(Point(x, cy).buffer(d / 2.0, 24))
        parts.append(box(x - d * 0.2, cy, x + d * 0.2, top))
    return unary_union(parts).intersection(area.buffer(-1.0))


def lamp_parts(shapes, opts, assembled):
    """Lampe : face avant (cadre + silhouette + paroi + pied, d'un seul tenant) et diffuseur arrière ; renvoie [(nom, couleur, [(géométrie, z0, z1)])]."""
    outer, front = shapes['outer'], shapes['plate']
    depth = float(opts['lamp_depth'])
    wall = float(opts['lamp_wall'])
    ft = float(opts['lamp_front'])
    bt = float(opts['lamp_back'])
    inner = outer.buffer(-wall, join_style=1)
    if inner.is_empty:
        raise SvgError('Paroi trop épaisse pour cette taille de lampe')
    minx, miny, maxx, maxy = outer.bounds
    cx, cy = (minx + maxx) / 2.0, (miny + maxy) / 2.0
    body = outer.difference(inner)
    if opts.get('lamp_foot'):
        fw = (maxx - minx) * 0.45
        foot = box(cx - fw / 2.0, miny - float(opts['lamp_foot_h']), cx + fw / 2.0, cy).difference(inner)
        body = unary_union([body, foot])
    nh = max(1.0, min(6.0, depth - ft - 1.0))
    upper = body
    if opts.get('lamp_notch'):
        nw = min(14.0, (maxx - minx) * 0.2)
        upper = body.difference(box(cx - nw / 2.0, miny - float(opts['lamp_foot_h']) - 1.0, cx + nw / 2.0, miny + wall * 2.0))
    face = unary_union([front, body])
    items = [(face, 0.0, ft), (body, ft, depth - nh), (upper, depth - nh, depth)]
    diff = inner.buffer(-float(opts['lamp_clear']), join_style=1)
    if diff.is_empty:
        raise SvgError('Jeu trop grand pour cette taille de lampe')
    shift = (maxx - minx) + 12.0
    hang = None
    if opts.get('lamp_hang'):
        hang = _keyholes(diff.buffer(-float(opts['lamp_box_wall']) if opts.get('lamp_box') else 0.0, join_style=1), opts)
    floor = diff.difference(hang) if hang is not None and not hang.is_empty else diff
    if opts.get('lamp_box'):
        bh = max(bt + 2.0, min(float(opts['lamp_box_h']), depth - ft - 1.0))
        bw = float(opts['lamp_box_wall'])
        cav = diff.buffer(-bw, join_style=1)
        walls = diff.difference(cav) if not cav.is_empty else diff
        if opts.get('lamp_notch'):
            nw = min(14.0, (maxx - minx) * 0.2)
            walls = walls.difference(box(cx - nw / 2.0, miny - float(opts['lamp_foot_h']) - 1.0, cx + nw / 2.0, miny + wall * 2.0 + float(opts['lamp_clear'])))
        if assembled:
            bitems = [(floor, depth - bt, depth), (walls, depth - bh, depth - bt)]
        else:
            bitems = [(affinity.translate(floor, shift, 0.0), 0.0, bt), (affinity.translate(walls, shift, 0.0), bt, bh)]
        return [('Face avant', '#1a1a1a', items), ('Boîte arrière', '#fff4d6', bitems)]
    z0 = depth - bt if assembled else 0.0
    if not assembled:
        floor = affinity.translate(floor, shift, 0.0)
    return [('Face avant', '#1a1a1a', items), ('Diffuseur', '#fff4d6', [(floor, z0, z0 + bt)])]


def lamp_meshes(shapes, opts, assembled):
    out = []
    for name, hx, items in lamp_parts(shapes, opts, assembled):
        subs = []
        for g, z0, z1 in items:
            for q in (g.geoms if hasattr(g, 'geoms') else [g]):
                if q.is_empty or q.area < 1e-6 or z1 - z0 < 1e-6:
                    continue
                subs.append(_tri_poly(q, z0, z1))
        if not subs:
            continue
        v = np.vstack([a for a, _b in subs])
        offs = np.cumsum([0] + [len(a) for a, _b in subs[:-1]])
        f = np.vstack([b + o for (_a, b), o in zip(subs, offs)])
        if len(subs) > 1:
            try:
                import trimesh
                from trimesh.boolean import union
                u = union([trimesh.Trimesh(a, b, process=True) for a, b in subs], engine='manifold')
                if len(u.faces):
                    v, f = np.asarray(u.vertices, dtype=float), np.asarray(u.faces, dtype=np.int64)
            except Exception:
                pass
        out.append((name, hx, v, f))
    if not out:
        raise SvgError('Rien à imprimer avec ces réglages')
    lo = np.vstack([m[2] for m in out]).min(axis=0)
    return [(n, h, v - np.array([lo[0], lo[1], 0.0]), f) for n, h, v, f in out]


def to_3mf_parts(parts, name):
    import io
    import zipfile
    from xml.sax.saxutils import quoteattr
    mats = ''.join('<base name=%s displaycolor="%sFF"/>' % (quoteattr(n), h.upper()) for n, h, _v, _f in parts)
    objs, items = [], []
    for k, (n, h, v, f) in enumerate(parts):
        verts = ''.join('<vertex x="%.5f" y="%.5f" z="%.5f"/>' % (x, y, z) for x, y, z in v.tolist())
        tris = ''.join('<triangle v1="%d" v2="%d" v3="%d"/>' % (a, b, c) for a, b, c in f.tolist())
        objs.append('<object id="%d" type="model" name=%s pid="1" pindex="%d"><mesh><vertices>%s</vertices><triangles>%s</triangles></mesh></object>' % (k + 2, quoteattr(n), k, verts, tris))
        items.append('<item objectid="%d"/>' % (k + 2))
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
             '<metadata name="Title">' + quoteattr(name)[1:-1] + '</metadata><resources><basematerials id="1">' + mats + '</basematerials>' + ''.join(objs) +
             '</resources><build>' + ''.join(items) + '</build></model>')
    ct = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', ct)
        z.writestr('_rels/.rels', rels)
        z.writestr('3D/3dmodel.model', model)
    return buf.getvalue()


def build_shapes(geom, opts):
    """Applique taille, miroir, simplification et plaque ; renvoie dict(relief, plate, holes, size)."""
    minx, miny, maxx, maxy = geom.bounds
    width = maxx - minx
    height = maxy - miny
    if width <= 0 or height <= 0:
        raise SvgError('Dessin de taille nulle')
    if width > MAX_SIZE_MM or height > MAX_SIZE_MM:
        raise SvgError(f'Dessin trop grand ({width:.0f} × {height:.0f} mm) : {MAX_SIZE_MM:.0f} mm maximum par côté')
    g = affinity.translate(geom, -minx, -miny)
    if opts.get('mirror'):
        g = affinity.scale(g, -1.0, 1.0, origin=(width / 2.0, 0))
    tol = float(opts.get('simplify') or 0)
    if tol > 0:
        g = g.simplify(tol, preserve_topology=True)
    mn = float(opts.get('min_feature') or 0)
    if mn > 0:
        g = g.buffer(-mn / 2, join_style=1).buffer(mn / 2, join_style=1)
        g = _polys_only(g) if not g.is_empty else None
        if g is None:
            raise SvgError('Les détails sont plus petits que la taille minimale choisie')
    mode = opts.get('mode', 'extrude')
    res = {'relief': g, 'plate': None, 'hole': None}
    if mode == 'lamp':
        ring = float(opts.get('lamp_ring') or 8)
        o2 = dict(opts)
        o2['margin'] = float(opts.get('margin') or 0) + ring
        o2['hole_mm'] = 0
        outer = _plate_geom(g, o2)
        window = outer.buffer(-ring, join_style=1)
        if window.is_empty or not window.buffer(1e-4).contains(g):
            raise SvgError('Le dessin dépasse la fenêtre de la lampe : augmentez la marge ou la taille')
        if opts.get('lamp_stencil'):
            front = outer.difference(g.intersection(window))
        else:
            front = unary_union([outer.difference(window), g.intersection(window)])
        if opts.get('lamp_stencil'):
            res['plate'] = front
        else:
            res['plate'] = _join_islands(front, float(opts.get('lamp_bridge') or 1.0), int(opts.get('lamp_bridge_n') or 2))
        res['relief'] = None
        res['outer'] = outer
    if mode in ('plate', 'stencil'):
        plate = _plate_geom(g, opts)
        hd = float(opts.get('hole_mm') or 0)
        if hd > 0:
            hole = _hang_hole(plate, g, hd)
            res['hole'] = hole
            plate = plate.difference(hole)
        res['plate'] = plate
        if mode == 'stencil':
            res['plate'] = plate.difference(g)
            res['relief'] = None
            bw = float(opts.get('bridge_mm') or 0)
            if bw > 0:
                res['plate'], res['bridges'] = _stencil_bridges(res['plate'], bw)
    _b = unary_union([x for x in (res.get('plate'), res.get('relief')) if x is not None]).bounds
    res['anchor'] = [round(_b[0], 3), round(_b[3], 3)]
    res['base_size'] = [round(_b[2] - _b[0], 3), round(_b[3] - _b[1], 3)]
    if opts.get('ring'):
        _add_ring(res, opts)
    return res


def _thickness(poly):
    per = poly.length
    return 2.0 * poly.area / per if per > 1e-9 else 0.0


def _stencil_bridges(plate, bw):
    """Pochoir : chaque îlot (ex. le centre d'un O) est relié par un pont fin à la partie principale, comme sur un vrai pochoir."""
    from shapely.ops import nearest_points
    from shapely.geometry import LineString
    polys = [p for p in (list(plate.geoms) if hasattr(plate, 'geoms') else [plate]) if not p.is_empty and p.area > 1e-6]
    if len(polys) < 2:
        return plate, 0
    polys.sort(key=lambda p: -p.area)
    linked = [polys[0]]
    todo = polys[1:]
    bridges = []
    while todo:
        base = unary_union(linked)
        best = None
        for i, q in enumerate(todo):
            a, b = nearest_points(base, q)
            d = a.distance(b)
            if best is None or d < best[0]:
                best = (d, i, a, b)
        d, i, a, b = best
        q = todo.pop(i)
        if d < 1e-6:
            linked.append(q)
            continue
        dx, dy = (b.x - a.x) / d, (b.y - a.y) / d
        src = min(linked, key=lambda m: m.distance(a))
        w = min(bw, 0.6 * _thickness(q), 0.6 * _thickness(src))
        w = max(w, min(0.2, bw))
        ext = max(w * 0.5, 0.2)
        line = LineString([(a.x - dx * ext, a.y - dy * ext), (b.x + dx * ext, b.y + dy * ext)])
        bridges.append(line.buffer(w / 2.0, cap_style=2))
        linked.append(q)
    out = unary_union([plate] + bridges)
    return out, len(bridges)


def _add_ring(res, opts):
    """Anneau de porte-clés : disque externe fusionné à la plaque (ou au dessin en extrusion), trou débouchant percé dans le tout.
    Position (ring_x, ring_y) en mm depuis le coin haut-gauche de la pièce avant l'anneau (Y vers le bas, comme l'aperçu)."""
    parts = [x for x in (res.get('plate'), res.get('relief')) if x is not None]
    base = unary_union(parts)
    minx, miny, maxx, maxy = base.bounds
    od = float(opts.get('ring_od') or 10)
    idm = float(opts.get('ring_id') or 4)
    if idm >= od - 1.0:
        raise SvgError("Le trou de l'anneau doit être plus petit que son diamètre extérieur (au moins 1 mm de paroi)")
    cx = minx + float(opts.get('ring_x') or 0)
    cy = maxy - float(opts.get('ring_y') or 0)
    err = "L'anneau ne touche pas la pièce : rapprochez-le du dessin ou de la plaque"
    from shapely.ops import nearest_points

    def place(piece, x, y):
        wall = Point(x, y).buffer(od / 2.0, quad_segs=32).difference(Point(x, y).buffer(idm / 2.0, quad_segs=24))
        if wall.intersects(piece) and wall.intersection(piece).area >= 0.5:
            return x, y
        near = nearest_points(piece, Point(x, y))[0]
        dx, dy = x - near.x, y - near.y
        dist = (dx * dx + dy * dy) ** 0.5
        if dist < 1e-9 or dist > max(maxx - minx, maxy - miny) * 2 + od:
            raise SvgError(err)
        want = idm / 2.0 + (od - idm) / 4.0
        x, y = near.x + dx / dist * want, near.y + dy / dist * want
        wall = Point(x, y).buffer(od / 2.0, quad_segs=32).difference(Point(x, y).buffer(idm / 2.0, quad_segs=24))
        if wall.intersection(piece).area < 0.5:
            raise SvgError(err)
        return x, y
    pieces = list(base.geoms) if hasattr(base, 'geoms') else [base]
    centers = []
    if opts.get('ring_all') and len(pieces) > 1:
        ref = min(pieces, key=lambda g: g.distance(Point(cx, cy)))
        rx, ry = place(ref, cx, cy)
        ox, oy = rx - ref.bounds[0], ry - ref.bounds[3]
        for g in pieces:
            if g is ref:
                centers.append((rx, ry))
            else:
                centers.append(place(g, g.bounds[0] + ox, g.bounds[3] + oy))
        cx, cy = rx, ry
    else:
        cx, cy = place(base, cx, cy)
        centers.append((cx, cy))
    outer = unary_union([Point(x, y).buffer(od / 2.0, quad_segs=32) for x, y in centers])
    hole = unary_union([Point(x, y).buffer(idm / 2.0, quad_segs=24) for x, y in centers])
    res['ring_pos'] = [round(cx - minx, 2), round(maxy - cy, 2)]
    key = 'plate' if res.get('plate') is not None else 'relief'
    res[key] = unary_union([res[key], outer])
    for k in ('plate', 'relief'):
        if res.get(k) is not None:
            g2 = res[k].difference(hole)
            res[k] = _polys_only(g2) if not g2.is_empty else None
    if res.get('plate') is None and res.get('relief') is None:
        raise SvgError('Rien à imprimer avec ces réglages')


def _tri_poly(poly, z0, z1):
    """Prisme d'un polygone (avec trous) entre z0 et z1, par triangulation Shapely/earcut ; renvoie (sommets, faces)."""
    from trimesh.creation import extrude_polygon
    m = extrude_polygon(poly, z1 - z0)
    v = np.asarray(m.vertices, dtype=float).copy()
    v[:, 2] += z0
    return v, np.asarray(m.faces, dtype=np.int64)


def build_mesh(shapes, opts):
    height = float(opts.get('height_mm') or 0)
    base = float(opts.get('base_mm') or 0)
    mode = opts.get('mode', 'extrude')
    if height <= 0 or height > 500:
        raise SvgError('Hauteur invalide')
    parts = []

    def add(poly, z0, z1):
        geoms = poly.geoms if hasattr(poly, 'geoms') else [poly]
        for p in geoms:
            if p.is_empty or p.area < 1e-6:
                continue
            parts.append(_tri_poly(p, z0, z1))
    if mode == 'lamp':
        ms = lamp_meshes(shapes, opts, True)
        vs, fs, off = [], [], 0
        for _n, _h, v, f in ms:
            vs.append(v)
            fs.append(f + off)
            off += len(v)
        return np.vstack(vs), np.vstack(fs)
    if mode == 'extrude':
        add(shapes['relief'], 0.0, height)
    elif mode == 'plate':
        if base <= 0:
            raise SvgError('Épaisseur de plaque invalide')
        eg = float(opts.get('engrave_mm') or 0)
        if eg > 0:
            add(shapes['plate'], 0.0, base - eg)
            add(shapes['plate'].difference(shapes['relief']), base - eg, base)
        else:
            add(shapes['plate'], 0.0, base)
            add(shapes['relief'], base, base + height)
    elif mode == 'stencil':
        if base <= 0:
            raise SvgError('Épaisseur de plaque invalide')
        add(shapes['plate'], 0.0, base)
    else:
        raise SvgError('Mode inconnu')
    if not parts:
        raise SvgError('Rien à imprimer avec ces réglages')
    vs, fs, off = [], [], 0
    for v, f in parts:
        vs.append(v)
        fs.append(f + off)
        off += len(v)
    v = np.vstack(vs)
    f = np.vstack(fs)
    if mode == 'plate':
        try:
            import trimesh
            from trimesh.boolean import union
            ms = [trimesh.Trimesh(vv, ff, process=True) for vv, ff in parts]
            u = union(ms, engine='manifold')
            if len(u.faces):
                v, f = np.asarray(u.vertices, dtype=float), np.asarray(u.faces, dtype=np.int64)
        except Exception:
            pass
    lo = v.min(axis=0)
    v = v - np.array([lo[0], lo[1], 0.0])
    return v, f


def to_stl(v, f):
    tri = v[f]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1)
    ln[ln == 0] = 1.0
    n = n / ln[:, None]
    rec = np.zeros(len(f), dtype=[('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')])
    rec['n'] = n
    rec['v'] = tri
    return b'Stellio SVG to 3D'.ljust(80, b' ') + struct.pack('<I', len(f)) + rec.tobytes()


def to_3mf(v, f, name):
    import io
    import zipfile
    from xml.sax.saxutils import quoteattr
    verts = ''.join('<vertex x="%.5f" y="%.5f" z="%.5f"/>' % (x, y, z) for x, y, z in v.tolist())
    tris = ''.join('<triangle v1="%d" v2="%d" v3="%d"/>' % (a, b, c) for a, b, c in f.tolist())
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
             '<metadata name="Title">' + quoteattr(name)[1:-1] + '</metadata><resources><object id="1" type="model"><mesh><vertices>' + verts + '</vertices><triangles>' + tris +
             '</triangles></mesh></object></resources><build><item objectid="1"/></build></model>')
    ct = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', ct)
        z.writestr('_rels/.rels', rels)
        z.writestr('3D/3dmodel.model', model)
    return buf.getvalue()


def _laser_layers(shapes):
    """Couches 2D pour la découpe laser : contour à découper (plaque, ou dessin seul) et dessin à graver sur la plaque."""
    plate = shapes.get('plate')
    if plate is not None and not plate.is_empty:
        relief = shapes.get('relief')
        return plate, (relief if relief is not None and not relief.is_empty else None)
    relief = shapes.get('relief')
    return (relief if relief is not None and not relief.is_empty else None), None


def _laser_frame(cut, engrave):
    ref = unary_union([g for g in (cut, engrave) if g is not None])
    minx, miny, maxx, maxy = ref.bounds
    w, h = maxx - minx, maxy - miny

    def norm(g, flip):
        if g is None:
            return None
        g = affinity.translate(g, -minx, -miny)
        return affinity.scale(g, 1.0, -1.0, origin=(0, h / 2.0)) if flip else g
    return w, h, norm


def to_laser_svg(cut, engrave):
    """SVG à l'échelle réelle (mm) : couche « cut » en trait rouge fin, couche « engrave » en remplissage noir."""
    w, h, norm = _laser_frame(cut, engrave)
    body = '<g id="cut" fill="none" stroke="#ff0000" stroke-width="0.1"><path fill-rule="evenodd" d="%s"/></g>' % geom_to_path(norm(cut, True), 3) if cut is not None else ''
    if engrave is not None:
        body += '<g id="engrave" fill="#000000" stroke="none"><path fill-rule="evenodd" d="%s"/></g>' % geom_to_path(norm(engrave, True), 3)
    svg = ('<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="%.3fmm" height="%.3fmm" viewBox="0 0 %.3f %.3f">%s</svg>\n'
           % (w, h, w, h, body))
    return svg.encode('utf-8'), w, h


def to_laser_dxf(cut, engrave):
    """DXF (R12, millimètres, axe Y vers le haut) : polylignes fermées sur les calques CUT et ENGRAVE."""
    w, h, norm = _laser_frame(cut, engrave)
    rows = ['0', 'SECTION', '2', 'TABLES', '0', 'TABLE', '2', 'LAYER', '70', '2',
            '0', 'LAYER', '2', 'CUT', '70', '0', '62', '1', '0', 'LAYER', '2', 'ENGRAVE', '70', '0', '62', '5',
            '0', 'ENDTAB', '0', 'ENDSEC', '0', 'SECTION', '2', 'ENTITIES']
    for layer, color, g in (('CUT', 1, norm(cut, False)), ('ENGRAVE', 5, norm(engrave, False))):
        if g is None:
            continue
        for poly in (g.geoms if hasattr(g, 'geoms') else [g]):
            for ring in [poly.exterior] + list(poly.interiors):
                pts = list(ring.coords)[:-1]
                if len(pts) < 3:
                    continue
                rows += ['0', 'POLYLINE', '8', layer, '62', str(color), '66', '1', '70', '1']
                for x, y in pts:
                    rows += ['0', 'VERTEX', '8', layer, '10', '%.4f' % x, '20', '%.4f' % y]
                rows += ['0', 'SEQEND', '8', layer]
    rows += ['0', 'ENDSEC', '0', 'EOF']
    return ('\n'.join(rows) + '\n').encode('ascii'), w, h


def geom_to_path(geom, digits=2):
    """Contours en chemin SVG (mm, Y vers le bas pour l'affichage) pour l'aperçu."""
    if geom is None or geom.is_empty:
        return ''
    out = []
    polys = geom.geoms if hasattr(geom, 'geoms') else [geom]
    for p in polys:
        for ring in [p.exterior] + list(p.interiors):
            c = list(ring.coords)
            out.append('M' + 'L'.join('%.*f %.*f' % (digits, x, digits, y) for x, y in c) + 'Z')
    return ''.join(out)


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


def api_svg_print_folders():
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
        app_logger.warning(f"[SVG vers 3D] dossiers illisibles : {e}")
        return jsonify({"error": "Dossier illisible"}), 400


def api_svg_print_mkdir():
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
        app_logger.warning(f"[SVG vers 3D] création de dossier impossible : {e}")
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


def api_svg_print_browse():
    """Ouvre l'explorateur de fichiers de Stellio (application de bureau) pour choisir le dossier d'enregistrement.
    Le dossier doit se trouver dans une source de la bibliothèque : on renvoie la source et le sous-dossier correspondants."""
    try:
        import webview
        dlg = _wv_dialog(webview, 'FOLDER') if _wv_dialog else webview.FOLDER_DIALOG
        result = webview.windows[0].create_file_dialog(dlg)
    except (ImportError, IndexError, AttributeError):
        return jsonify({"error": "L'explorateur n'est disponible que dans l'application de bureau", "code": "no_picker"}), 501
    except Exception as e:
        app_logger.warning(f"[SVG vers 3D] explorateur : {e}")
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
    for e in ('.stl', '.3mf', '.svg', '.dxf'):
        if name.lower().endswith(e):
            name = name[:-len(e)].rstrip('. ')
    return (name or 'svg')[:120]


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


def _options(data):
    mode = str(data.get('mode') or 'extrude')
    if mode not in ('extrude', 'plate', 'stencil', 'lamp'):
        raise ValueError("Mode inconnu")
    shape = str(data.get('plate_shape') or 'rect')
    if shape not in PLATE_SHAPES:
        raise ValueError("Forme de plaque inconnue")
    backing = _num(data, 'backing_mm', 0, 0, 50)
    base_mm = _num(data, 'base_mm', 2, 0.2, 100)
    if mode == 'extrude' and backing > 0:
        mode, base_mm = 'plate', max(0.2, backing)
    engrave = _num(data, 'engrave_mm', 0, 0, 50) if (mode == 'plate' and backing > 0) else 0
    if engrave > 0:
        engrave = min(engrave, max(0.0, base_mm - 0.2))
    return {
        'engrave_mm': engrave,
        'ring': bool(data.get('ring')), 'ring_all': data.get('ring_all') is not False, 'ring_x': _num(data, 'ring_x', 0, -1000, 3000), 'ring_y': _num(data, 'ring_y', 0, -1000, 3000),
        'ring_od': _num(data, 'ring_od', 10, 3, 80), 'ring_id': _num(data, 'ring_id', 4, 1, 70),
        'mode': mode, 'plate_shape': shape,
        'height_mm': _num(data, 'height_mm', 3, 0.2, 500),
        'base_mm': base_mm, 'margin': _num(data, 'margin', 4, 0, 200),
        'corner': _num(data, 'corner', 0, 0, 100), 'plate_w': _num(data, 'plate_w', 0, 0, 2000), 'plate_h': _num(data, 'plate_h', 0, 0, 2000), 'hole_mm': _num(data, 'hole_mm', 0, 0, 50),
        'simplify': _num(data, 'simplify', 0.05, 0, 5), 'min_feature': _num(data, 'min_feature', 0, 0, 10),
        'bridge_mm': _num(data, 'bridge_mm', 1.0, 0, 10),
        'lamp_depth': _num(data, 'lamp_depth', 35, 10, 120), 'lamp_wall': _num(data, 'lamp_wall', 2.0, 1.2, 6), 'lamp_front': _num(data, 'lamp_front', 2.0, 1, 6),
        'lamp_back': _num(data, 'lamp_back', 1.2, 0.8, 4), 'lamp_ring': _num(data, 'lamp_ring', 8, 2, 40), 'lamp_foot': data.get('lamp_foot', True) is not False,
        'lamp_foot_h': _num(data, 'lamp_foot_h', 12, 4, 60), 'lamp_clear': _num(data, 'lamp_clear', 0.25, 0, 1), 'lamp_notch': data.get('lamp_notch', True) is not False,
        'lamp_bridge': _num(data, 'lamp_bridge', 1.0, 0.6, 3), 'lamp_bridge_n': int(_num(data, 'lamp_bridge_n', 2, 1, 2)),
        'lamp_box': data.get('lamp_box', True) is not False, 'lamp_stencil': data.get('lamp_stencil') is True, 'lamp_hang': data.get('lamp_hang') is True, 'lamp_hang_d': _num(data, 'lamp_hang_d', 9.0, 4, 20), 'lamp_hang_n': int(_num(data, 'lamp_hang_n', 1, 1, 2)), 'lamp_box_h': _num(data, 'lamp_box_h', 20, 4, 100), 'lamp_box_wall': _num(data, 'lamp_box_wall', 1.6, 0.8, 5),
        'mirror': bool(data.get('mirror')), 'strokes': data.get('strokes', True) is not False, 'skip_white': data.get('skip_white', True) is not False,
    }


MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_IMAGE_SIDE = 1400
MAX_IMAGE_PIXELS = 40_000_000


def _decode_image(data):
    import base64
    import io
    from PIL import Image
    raw = data.get('image')
    if not isinstance(raw, str) or not raw:
        raise ValueError("Choisissez une image")
    if raw.startswith('data:'):
        raw = raw.split(',', 1)[-1]
    try:
        blob = base64.b64decode(raw, validate=False)
    except Exception:
        raise ValueError("Image illisible")
    if not blob or len(blob) > MAX_IMAGE_BYTES:
        raise ValueError("Image trop volumineuse (12 Mo maximum)")
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        img = Image.open(io.BytesIO(blob))
        img.load()
    except Exception:
        raise ValueError("Ce fichier n'est pas une image lisible (PNG, JPG, WebP, BMP, GIF)")
    return img


def trace_image(img, threshold=0, invert=False, smooth=0.0, min_speck=12, simplify=0.6, width_mm=60.0):
    """Vectorise une image en SVG : binarisation (seuil fixe ou automatique d'Otsu), contours par marching squares, trous gérés par parité."""
    from PIL import Image
    from scipy import ndimage
    from skimage import filters, measure
    if img.mode in ('RGBA', 'LA', 'P'):
        rgba = img.convert('RGBA')
        bg = Image.new('RGBA', rgba.size, (255, 255, 255, 255))
        bg.alpha_composite(rgba)
        img = bg
    gray = np.asarray(img.convert('L'), dtype=np.float32)
    h0, w0 = gray.shape
    if max(h0, w0) > MAX_IMAGE_SIDE:
        k = MAX_IMAGE_SIDE / float(max(h0, w0))
        gray = np.asarray(Image.fromarray(gray.astype(np.uint8)).resize((max(1, int(w0 * k)), max(1, int(h0 * k))), Image.LANCZOS), dtype=np.float32)
    h, w = gray.shape
    if smooth > 0:
        gray = ndimage.gaussian_filter(gray, float(smooth))
    t = float(threshold)
    if t <= 0:
        t = float(filters.threshold_otsu(gray)) if gray.max() > gray.min() else 127.5
    dark = gray < t
    if invert:
        dark = ~dark
    if min_speck > 0:
        lab, n = ndimage.label(dark)
        if n:
            sizes = ndimage.sum(dark, lab, index=np.arange(1, n + 1))
            dark = np.isin(lab, np.nonzero(sizes >= min_speck)[0] + 1)
        lab, n = ndimage.label(~dark)
        if n:
            sizes = ndimage.sum(~dark, lab, index=np.arange(1, n + 1))
            dark = ~np.isin(lab, np.nonzero(sizes >= min_speck)[0] + 1)
    if not dark.any():
        raise ValueError("Aucune forme trouvée : changez le seuil ou inversez l'image")
    padded = np.pad(dark.astype(np.float32), 1)
    geom = None
    for c in measure.find_contours(padded, 0.5):
        if len(c) < 4:
            continue
        pts = [(float(x) - 1.0, float(y) - 1.0) for y, x in c]
        try:
            poly = Polygon(pts)
            if not poly.is_valid:
                poly = make_valid(poly)
            if poly.is_empty or poly.area < 1.0:
                continue
        except Exception:
            continue
        geom = poly if geom is None else geom.symmetric_difference(poly)
    if geom is None or geom.is_empty:
        raise ValueError("Aucune forme trouvée : changez le seuil ou inversez l'image")
    if simplify > 0:
        geom = geom.simplify(float(simplify), preserve_topology=True)
    geom = _polys_only(geom)
    d = geom_to_path(geom, 2)
    if not d:
        raise ValueError("Aucune forme trouvée : changez le seuil ou inversez l'image")
    wmm = max(1.0, min(float(width_mm), MAX_SIZE_MM))
    hmm = wmm * h / float(w)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{wmm:.2f}mm" height="{hmm:.2f}mm" viewBox="0 0 {w} {h}">'
           f'<path d="{d}" fill="#000000" fill-rule="evenodd"/></svg>')
    return svg, w, h


def api_svg_print_trace():
    data = request.get_json(silent=True) or {}
    try:
        img = _decode_image(data)
        svg, w, h = trace_image(
            img,
            threshold=_num(data, 'threshold', 0, 0, 255),
            invert=bool(data.get('invert')),
            smooth=_num(data, 'smooth', 0, 0, 5),
            min_speck=_num(data, 'min_speck', 12, 0, 5000),
            simplify=_num(data, 'simplify', 0.6, 0, 5),
            width_mm=_num(data, 'width_mm', 60, 1, MAX_SIZE_MM),
        )
        return jsonify({"svg": svg, "width_px": w, "height_px": h})
    except (ValueError, SvgError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[SVG vers 3D] vectorisation impossible : {e}")
        return jsonify({"error": f"Vectorisation impossible : {e}"}), 500


def _shapes_from(data):
    svg = data.get('svg')
    if not isinstance(svg, str) or not svg.strip():
        raise ValueError("Choisissez un fichier SVG")
    opts = _options(data)
    geom, warns = load_svg(svg, opts)
    return opts, build_shapes(geom, opts), warns


def api_svg_print_preview():
    try:
        opts, shapes, warns = _shapes_from(request.get_json(silent=True) or {})
        allg = shapes['plate'] if shapes['plate'] is not None else shapes['relief']
        if shapes['plate'] is not None and shapes['relief'] is not None:
            allg = shapes['plate'].union(shapes['relief'])
        minx, miny, maxx, maxy = allg.bounds
        h = maxy
        from shapely import affinity as _aff
        flip = lambda g: None if g is None else _aff.scale(g, 1.0, -1.0, origin=(0, h / 2.0))
        return jsonify({
            "width": round(maxx - minx, 2), "depth": round(maxy - miny, 2), "view": [round(minx, 2), 0, round(maxx - minx, 2), round(maxy - miny, 2)],
            "top": round(maxy, 3), "anchor": shapes.get('anchor'), "base_size": shapes.get('base_size'),
            "ring_pos": shapes.get("ring_pos"),
            "relief": geom_to_path(flip(shapes['relief'])), "plate": geom_to_path(flip(shapes['plate'])),
            "area": round(float(allg.area), 1), "warnings": warns,
        })
    except (ValueError, SvgError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[SVG vers 3D] aperçu impossible : {e}")
        return jsonify({"error": f"Aperçu impossible : {e}"}), 500


MAX_VIEW_FACES = 150000


def api_svg_print_mesh():
    try:
        opts, shapes, warns = _shapes_from(request.get_json(silent=True) or {})
        v, f = build_mesh(shapes, opts)
        if len(f) > MAX_VIEW_FACES:
            raise SvgError(f"Pièce trop détaillée pour la vue 3D ({len(f)} triangles) : augmentez la simplification")
        return jsonify({
            "vertices": [round(float(x), 2) for x in np.asarray(v).reshape(-1)],
            "faces": [int(x) for x in np.asarray(f).reshape(-1)],
            "warnings": warns,
        })
    except (ValueError, SvgError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[SVG vers 3D] vue 3D impossible : {e}")
        return jsonify({"error": f"Vue 3D impossible : {e}"}), 500


def api_svg_print_convert():
    data = request.get_json(silent=True) or {}
    try:
        opts, shapes, warns = _shapes_from(data)
        fmt = str(data.get('format') or 'stl').lower()
        if fmt not in ('stl', '3mf', 'svg', 'dxf'):
            raise ValueError("Format inconnu")
        folder = _dest_dir(str(data.get('source_id') or '').strip() or None, data.get('target_subfolder'))
        name = _clean_name(data.get('filename') or data.get('source_name') or 'svg', '.' + fmt)
        flat = fmt in ('svg', 'dxf')
        if flat:
            cut, engrave = _laser_layers(shapes)
            if cut is None:
                raise SvgError('Rien à découper avec ces réglages')
            blob, fw, fh = (to_laser_svg if fmt == 'svg' else to_laser_dxf)(cut, engrave)
            name = name + '_laser'
            size, faces = [fw, fh, 0.0], 0
        elif opts['mode'] == 'lamp':
            ms = lamp_meshes(shapes, opts, False)
            v = np.vstack([m[2] for m in ms])
            f = np.vstack([m[3] + sum(len(x[2]) for x in ms[:i]) for i, m in enumerate(ms)])
            blob = to_stl(v, f) if fmt == 'stl' else to_3mf_parts([(n, h, vv, ff) for n, h, vv, ff in ms], name)
            size, faces = (v.max(axis=0) - v.min(axis=0)).tolist(), int(len(f))
        else:
            v, f = build_mesh(shapes, opts)
            blob = to_stl(v, f) if fmt == 'stl' else to_3mf(v, f, name)
            size, faces = (v.max(axis=0) - v.min(axis=0)).tolist(), int(len(f))
        out_path = _out_path(folder, name, '.' + fmt)
        _write_bytes(out_path, blob)
    except (ValueError, SvgError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[SVG vers 3D] échec : {e}")
        return jsonify({"error": f"Échec de la création du fichier : {e}"}), 500
    try:
        invalidate_cache()
    except Exception:
        pass
    return jsonify({"output_path": out_path, "output_filename": os.path.basename(_unc(out_path)), "size": [round(x, 2) for x in size], "faces": faces, "flat": flat, "warnings": warns})


_ROUTES = (
    ('/api/x/svg-print/folders', ['GET'], 'api_svg_print_folders', ('login_required', )),
    ('/api/x/svg-print/browse', ['POST'], 'api_svg_print_browse', ('login_required', '_owner_post')),
    ('/api/x/svg-print/mkdir', ['POST'], 'api_svg_print_mkdir', ('login_required', '_owner_post')),
    ('/api/x/svg-print/preview', ['POST'], 'api_svg_print_preview', ('login_required', '_owner_post')),
    ('/api/x/svg-print/trace', ['POST'], 'api_svg_print_trace', ('login_required', '_owner_post')),
    ('/api/x/svg-print/mesh', ['POST'], 'api_svg_print_mesh', ('login_required', '_owner_post')),
    ('/api/x/svg-print/convert', ['POST'], 'api_svg_print_convert', ('login_required', '_owner_post', '_asyncable')),
)


def init(ns, routes=True):
    """Reçoit les services de main.py (dict des globals) et enregistre les routes Flask."""
    g = globals()
    g['_MAIN'] = ns
    missing = [n for n in _REQUIRED if n not in ns]
    if missing:
        raise RuntimeError(f"svg_print.init : services manquants : {missing}")
    for n in _REQUIRED + _OPTIONAL + _OVERRIDABLE:
        if n in ns:
            g[n] = ns[n]
    if routes:
        for rule, methods, fname, decos in _ROUTES:
            view = g[fname]
            for d in reversed(decos):
                view = g[d](view)
            g['app'].add_url_rule(rule, endpoint='svg_print_' + fname, view_func=view, methods=methods)
    return {}
