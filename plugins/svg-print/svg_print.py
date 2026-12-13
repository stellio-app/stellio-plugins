"""Stellio — plugin signé « SVG vers 3D » (catalogue stellio-plugins)

Transforme un dessin SVG en pièce imprimable : extrusion, plaque + relief, ou pochoir découpé. Le SVG est lu localement (chemins, formes,
transformations), mis à l'échelle en millimètres, puis enregistré en STL ou 3MF dans une source de la bibliothèque.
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
        root = ET.fromstring(text.strip().encode('utf-8'))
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
    if mode in ('plate', 'stencil'):
        margin = max(0.0, float(opts.get('margin') or 0))
        shape = opts.get('plate_shape', 'rect')
        minx, miny, maxx, maxy = g.bounds
        if shape == 'outline':
            plate = g.buffer(margin, join_style=1)
            plate = unary_union([Polygon(p.exterior) for p in (plate.geoms if hasattr(plate, 'geoms') else [plate])])
        elif shape == 'round':
            cx, cy = (minx + maxx) / 2, (miny + maxy) / 2
            r = max(math.hypot(maxx - minx, maxy - miny) / 2 + margin, 1.0)
            plate = Point(cx, cy).buffer(r, quad_segs=32)
        else:
            top = margin
            if float(opts.get('hole_mm') or 0) > 0:
                top = max(margin, float(opts['hole_mm']) + 3.5)
            plate = box(minx - margin, miny - margin, maxx + margin, maxy + top)
            rr = float(opts.get('corner') or 0)
            if rr > 0:
                rr = min(rr, (plate.bounds[2] - plate.bounds[0]) / 2, (plate.bounds[3] - plate.bounds[1]) / 2)
                plate = plate.buffer(-rr, join_style=1).buffer(rr, quad_segs=10)
        hd = float(opts.get('hole_mm') or 0)
        if hd > 0:
            pb = plate.bounds
            hx = (pb[0] + pb[2]) / 2
            hy = pb[3] - hd / 2 - 1.5
            hole = Point(hx, hy).buffer(hd / 2, quad_segs=16)
            if not plate.contains(hole):
                raise SvgError('Le trou de suspension ne tient pas dans la plaque : augmentez la marge')
            if hole.intersects(g.buffer(0.8)):
                raise SvgError('Le trou de suspension chevauche le dessin : augmentez la marge')
            res['hole'] = hole
            plate = plate.difference(hole)
        res['plate'] = plate
        if mode == 'stencil':
            res['plate'] = plate.difference(g)
            res['relief'] = None
    return res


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
    if mode == 'extrude':
        add(shapes['relief'], 0.0, height)
    elif mode == 'plate':
        if base <= 0:
            raise SvgError('Épaisseur de plaque invalide')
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
    for e in ('.stl', '.3mf'):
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
    if mode not in ('extrude', 'plate', 'stencil'):
        raise ValueError("Mode inconnu")
    shape = str(data.get('plate_shape') or 'rect')
    if shape not in ('rect', 'round', 'outline'):
        raise ValueError("Forme de plaque inconnue")
    return {
        'mode': mode, 'plate_shape': shape,
        'height_mm': _num(data, 'height_mm', 3, 0.2, 500),
        'base_mm': _num(data, 'base_mm', 2, 0.2, 100), 'margin': _num(data, 'margin', 4, 0, 200),
        'corner': _num(data, 'corner', 0, 0, 100), 'hole_mm': _num(data, 'hole_mm', 0, 0, 50),
        'simplify': _num(data, 'simplify', 0.05, 0, 5), 'min_feature': _num(data, 'min_feature', 0, 0, 10),
        'mirror': bool(data.get('mirror')), 'strokes': data.get('strokes', True) is not False, 'skip_white': data.get('skip_white', True) is not False,
    }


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
            "relief": geom_to_path(flip(shapes['relief'])), "plate": geom_to_path(flip(shapes['plate'])),
            "area": round(float(allg.area), 1), "warnings": warns,
        })
    except (ValueError, SvgError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[SVG vers 3D] aperçu impossible : {e}")
        return jsonify({"error": f"Aperçu impossible : {e}"}), 500


def api_svg_print_convert():
    data = request.get_json(silent=True) or {}
    try:
        opts, shapes, warns = _shapes_from(data)
        v, f = build_mesh(shapes, opts)
        fmt = str(data.get('format') or 'stl').lower()
        if fmt not in ('stl', '3mf'):
            raise ValueError("Format inconnu")
        folder = _dest_dir(str(data.get('source_id') or '').strip() or None, data.get('target_subfolder'))
        name = _clean_name(data.get('filename') or data.get('source_name') or 'svg', '.' + fmt)
        blob = to_stl(v, f) if fmt == 'stl' else to_3mf(v, f, name)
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
    size = (v.max(axis=0) - v.min(axis=0)).tolist()
    return jsonify({"output_path": out_path, "output_filename": os.path.basename(_unc(out_path)), "size": [round(x, 2) for x in size], "faces": int(len(f)), "warnings": warns})


_ROUTES = (
    ('/api/x/svg-print/folders', ['GET'], 'api_svg_print_folders', ('login_required', )),
    ('/api/x/svg-print/browse', ['POST'], 'api_svg_print_browse', ('login_required', '_owner_post')),
    ('/api/x/svg-print/mkdir', ['POST'], 'api_svg_print_mkdir', ('login_required', '_owner_post')),
    ('/api/x/svg-print/preview', ['POST'], 'api_svg_print_preview', ('login_required', '_owner_post')),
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
