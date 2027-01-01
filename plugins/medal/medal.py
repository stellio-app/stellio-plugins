"""Stellio — plugin signé « Médaille » (catalogue stellio-plugins)

Transforme une image (PNG, JPG, WebP…) ou un SVG en médaille : le contour de l'image est détouré puis extrudé, avec une taille réglable, un anneau de suspension,
une bordure en relief et, si on le souhaite, les couleurs de l'image en relief. Enregistre en STL ou en 3MF multicolore dans une source de la bibliothèque.
Plugin à code hôte : installé signé par une clé de confiance (voir docs/plugins.md). Routes : /api/x/medal/… ; page : medal.html.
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
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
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

    painted = []

    def emit(geom, st, kind, color=None):
        if geom is None or geom.is_empty:
            return
        shapes.append(geom)
        painted.append((color or '#808080', geom))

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
                emit(g, st, 'fill', fc)
        elif fill.startswith('url('):
            g = _fill_geometry(tsubs, st.get('fill-rule', 'nonzero').lower())
            emit(g, st, 'fill', _gradient_color(ids, fill))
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
                    emit(ls.buffer(sw / 2, cap_style=cap, join_style=join, quad_segs=6), st, 'stroke', sc)

    walk(root, base, {})
    if not shapes:
        raise SvgError('Aucune forme remplie trouvée dans ce SVG (texte ? convertissez-le en chemins)')
    geom = unary_union([g if g.is_valid else make_valid(g) for g in shapes])
    geom = _polys_only(geom)
    if geom is None or geom.is_empty:
        raise SvgError('Aucune surface exploitable dans ce SVG')
    if 'text' in warnings:
        warnings = [w for w in warnings if w != 'text'] + ['text']
    k = 25.4 / 96.0
    if options.get('keep_colors') is True:
        options['_regions'] = [(h, affinity.scale(affinity.scale(r, 1.0, -1.0, origin=(0, 0)), k, k, origin=(0, 0))) for h, r in _paint_regions(painted)]
    geom = affinity.scale(geom, 1.0, -1.0, origin=(0, 0))
    geom = affinity.scale(geom, k, k, origin=(0, 0))
    return geom, sorted(set(warnings))


def _gradient_color(ids, fill):
    m = re.search(r'url\(\s*[\'"]?#([^\'")\s]+)', fill)
    node = ids.get(m.group(1)) if m else None
    seen = 0
    while node is not None and seen < 6:
        stops = [s for s in node if _local(s.tag) == 'stop']
        if stops:
            cols = [c for c in (_color(_style(s, {}).get('stop-color', '')) for s in stops) if c]
            if cols:
                return cols[len(cols) // 2]
            break
        href = (node.get('{http://www.w3.org/1999/xlink}href') or node.get('href') or '').lstrip('#')
        node = ids.get(href)
        seen += 1
    return None


def _paint_regions(painted):
    """Ordre de peinture : ce qui est dessiné après recouvre ce qui est dessiné avant ; renvoie [(couleur, zone visible)]."""
    acc = None
    by = {}
    for hx, g in reversed(painted):
        g = g if g.is_valid else make_valid(g)
        vis = g if acc is None else g.difference(acc)
        acc = g if acc is None else acc.union(g)
        vis = _polys_only(vis) if not vis.is_empty else None
        if vis is not None and not vis.is_empty:
            by[hx] = vis if hx not in by else by[hx].union(vis)
    return list(by.items())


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



def to_3mf_parts(parts, name, bed=256.0):
    """3MF multi-pièces lisible en couleur par Bambu Studio, OrcaSlicer et PrusaSlicer : un objet assemblé, une pièce par couleur, un filament par couleur."""
    import io
    import json
    import zipfile
    from xml.sax.saxutils import quoteattr
    allv = np.vstack([p[2] for p in parts])
    lo, hi = allv.min(axis=0), allv.max(axis=0)
    shift = np.array([(lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, lo[2]])
    rgbs = [tuple(int(h[i:i + 2], 16) for i in (1, 3, 5)) for _n, h, _v, _f in parts]
    filaments = []
    for rgb in rgbs:
        if rgb not in filaments:
            filaments.append(rgb)
    materials, objects, parts_cfg, comps, total = [], [], [], [], 0
    for k, ((n, _h, v, f), rgb) in enumerate(zip(parts, rgbs), start=1):
        verts = ''.join('<vertex x="%.5f" y="%.5f" z="%.5f"/>' % (x, y, z) for x, y, z in (v - shift).tolist())
        tris = ''.join('<triangle v1="%d" v2="%d" v3="%d"/>' % (a, b, c) for a, b, c in f.tolist())
        r, g_, b_ = rgb
        mat_id = 100000 + k
        materials.append('<basematerials id="%d"><base name="%02X%02X%02X" displaycolor="#%02X%02X%02XFF"/></basematerials>' % (mat_id, r, g_, b_, r, g_, b_))
        objects.append('<object id="%d" name=%s pid="%d" pindex="0" type="model"><mesh><vertices>%s</vertices><triangles>%s</triangles></mesh></object>' % (k, quoteattr(n), mat_id, verts, tris))
        parts_cfg.append('<part id="%d" subtype="normal_part"><metadata key="name" value=%s/><metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>'
                         '<metadata key="extruder" value="%d"/><mesh_stat face_count="%d" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/></part>'
                         % (k, quoteattr(n), filaments.index(rgb) + 1, len(f)))
        comps.append('<component objectid="%d"/>' % k)
        total += len(f)
    asm = len(parts) + 1
    objects.append('<object id="%d" name=%s type="model"><components>%s</components></object>' % (asm, quoteattr(name), ''.join(comps)))
    build = '<item objectid="%d" transform="1 0 0 0 1 0 0 0 1 %.4f %.4f 0" printable="1"/>' % (asm, bed / 2, bed / 2)
    cfg_obj = ('<object id="%d"><metadata key="name" value=%s/><metadata key="extruder" value="1"/><metadata face_count="%d"/>%s</object>' % (asm, quoteattr(name), total, ''.join(parts_cfg)))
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
    project = json.dumps({'from': 'project', 'filament_colour': ['#%02X%02X%02X' % c for c in filaments], 'filament_type': ['PLA'] * len(filaments),
                          'printable_area': ['0x0', '%dx0' % w, '%dx%d' % (w, w), '0x%d' % w]}, indent=2)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', ct)
        z.writestr('_rels/.rels', rels)
        z.writestr('3D/3dmodel.model', model)
        z.writestr('Metadata/model_settings.config', config)
        z.writestr('Metadata/project_settings.config', project)
    return buf.getvalue()


def _tri_poly(poly, z0, z1):
    """Prisme d'un polygone (avec trous) entre z0 et z1, par triangulation Shapely/earcut ; renvoie (sommets, faces)."""
    from trimesh.creation import extrude_polygon
    m = extrude_polygon(poly, z1 - z0)
    v = np.asarray(m.vertices, dtype=float).copy()
    v[:, 2] += z0
    return v, np.asarray(m.faces, dtype=np.int64)


def to_stl(v, f):
    tri = v[f]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1)
    ln[ln == 0] = 1.0
    n = n / ln[:, None]
    rec = np.zeros(len(f), dtype=[('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')])
    rec['n'] = n
    rec['v'] = tri
    return b'Stellio Medal'.ljust(80, b' ') + struct.pack('<I', len(f)) + rec.tobytes()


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


def api_medal_folders():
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
        app_logger.warning(f"[Médaille] dossiers illisibles : {e}")
        return jsonify({"error": "Dossier illisible"}), 400


def api_medal_mkdir():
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
        app_logger.warning(f"[Médaille] création de dossier impossible : {e}")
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


def api_medal_browse():
    """Ouvre l'explorateur de fichiers de Stellio (application de bureau) pour choisir le dossier d'enregistrement.
    Le dossier doit se trouver dans une source de la bibliothèque : on renvoie la source et le sous-dossier correspondants."""
    try:
        import webview
        dlg = _wv_dialog(webview, 'FOLDER') if _wv_dialog else webview.FOLDER_DIALOG
        result = webview.windows[0].create_file_dialog(dlg)
    except (ImportError, IndexError, AttributeError):
        return jsonify({"error": "L'explorateur n'est disponible que dans l'application de bureau", "code": "no_picker"}), 501
    except Exception as e:
        app_logger.warning(f"[Médaille] explorateur : {e}")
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


MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_IMAGE_SIDE = 1400
MAX_COLOR_IMAGE_SIDE = 1400
MAX_COLOR_UPSCALE = 6.0
BG_NEAR = 45.0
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



def trace_image_colors(img, colors=6, smooth=0.0, min_speck=12, simplify=0.6, width_mm=60.0, skip_bg=True):
    """Vectorise une image en SVG couleur : palette réduite à N couleurs, chaque pixel de l'image agrandie reçoit la couleur la plus proche, une forme par couleur (le fond, couleur dominante du bord, peut être ignoré)."""
    from PIL import Image
    from scipy import ndimage
    from skimage import measure
    rgba = img.convert('RGBA')
    w0, h0 = rgba.size
    n = int(max(2, min(16, colors)))
    small = np.asarray(rgba.convert('RGB'), dtype=np.float32).reshape(-1, 3)
    q = rgba.convert('RGB').quantize(colors=n, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    pal = np.asarray(q.getpalette()[:3 * n], dtype=np.float32).reshape(-1, 3)
    pal = pal[:max(1, int(np.asarray(q).max()) + 1)]
    sample = small[::max(1, len(small) // 60000)]
    for _ in range(6):
        near = np.argmin(((sample[:, None, :] - pal[None, :, :]) ** 2).sum(axis=2), axis=1)
        for k in range(len(pal)):
            sel = sample[near == k]
            if len(sel):
                pal[k] = sel.mean(axis=0)
    f = min(MAX_COLOR_UPSCALE, MAX_COLOR_IMAGE_SIDE / float(max(w0, h0)))
    big = rgba
    if abs(f - 1.0) > 0.01:
        size = (max(1, int(round(w0 * f))), max(1, int(round(h0 * f))))
        big = rgba.resize(size, Image.BICUBIC if f > 1 else Image.LANCZOS)
    alpha = np.asarray(big.getchannel('A'), dtype=np.uint8)
    arr = np.asarray(big.convert('RGB'), dtype=np.float32)
    h, w = alpha.shape
    f = max(f, 1.0)
    idx = np.empty((h, w), dtype=np.int32)
    for y0 in range(0, h, 128):
        blk = arr[y0:y0 + 128]
        idx[y0:y0 + 128] = np.argmin(((blk[:, :, None, :] - pal[None, None, :, :]) ** 2).sum(axis=3), axis=2)
    idx = np.where(alpha < 128, -1, idx)
    sigma = 0.3 * f + max(0.0, float(smooth)) * f
    min_area = max(0.0, float(min_speck)) * f * f / 4.0
    tol = float(simplify) * f * 0.35
    if min_area > 0:
        for k in np.unique(idx[idx >= 0]):
            lab, cnt = ndimage.label(idx == k)
            if cnt:
                sizes = ndimage.sum(idx == k, lab, index=np.arange(1, cnt + 1))
                idx = np.where(np.isin(lab, np.nonzero(sizes < min_area)[0] + 1), -2, idx)
        if (idx == -2).any():
            near = ndimage.distance_transform_edt(idx == -2, return_distances=False, return_indices=True)
            idx = np.where(idx == -2, idx[near[0], near[1]], idx)
    ring = np.concatenate([idx[0, :], idx[-1, :], idx[:, 0], idx[:, -1]])
    ring = ring[ring >= 0]
    bg = int(np.bincount(ring).argmax()) if (skip_bg and len(ring)) else -9
    bgcol = pal[bg] if bg >= 0 else None
    labels = [int(k) for k in np.unique(idx) if k >= -1]
    stack = np.stack([ndimage.gaussian_filter((idx == k).astype(np.float32), sigma) for k in labels])
    idx = np.asarray(labels, dtype=np.int32)[stack.argmax(axis=0)]
    shapes = []
    for k in labels:
        if k < 0 or k == bg:
            continue
        col = pal[k]
        if bgcol is not None and float(np.linalg.norm(col - bgcol)) < BG_NEAR:
            continue
        soft = ndimage.gaussian_filter((idx == k).astype(np.float32), 0.6)
        geom = None
        for c in measure.find_contours(np.pad(soft, 1), 0.5):
            if len(c) < 4:
                continue
            try:
                poly = Polygon([(float(x) - 1.0, float(y) - 1.0) for y, x in c])
                if not poly.is_valid:
                    poly = make_valid(poly)
                if poly.is_empty or poly.area < 1.0:
                    continue
            except Exception:
                continue
            geom = poly if geom is None else geom.symmetric_difference(poly)
        if geom is None or geom.is_empty:
            continue
        if tol > 0:
            geom = geom.simplify(tol, preserve_topology=True)
        geom = _polys_only(geom)
        d = geom_to_path(geom, 2) if geom is not None else ''
        if d:
            shapes.append((float(geom.area), '#%02x%02x%02x' % tuple(int(round(float(x))) for x in col), d))
    if not shapes:
        raise ValueError("Aucune forme trouvée : changez le nombre de couleurs ou gardez le fond")
    shapes.sort(key=lambda s: s[0], reverse=True)
    wmm = max(1.0, min(float(width_mm), MAX_SIZE_MM))
    hmm = wmm * h / float(w)
    body = ''.join(f'<path d="{d}" fill="{hx}" fill-rule="evenodd"/>' for _a, hx, d in shapes)
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{wmm:.2f}mm" height="{hmm:.2f}mm" viewBox="0 0 {w} {h}">{body}</svg>', w, h




MAX_SIL_SIDE = 1200
SIL_UPSCALE = 5.0
MAX_MEDAL_COLORS = 10
MERGE_DIST = 28.0
HANG_DIRS = {'top': (0.0, 1.0), 'top-left': (-1.0, 1.0), 'top-right': (1.0, 1.0), 'left': (-1.0, 0.0), 'right': (1.0, 0.0),
             'bottom': (0.0, -1.0), 'bottom-left': (-1.0, -1.0), 'bottom-right': (1.0, -1.0)}
QUAD = 24


def _svg_path(geom):
    out = []
    for p in (geom.geoms if hasattr(geom, 'geoms') else [geom]):
        for ring in [p.exterior] + list(p.interiors):
            out.append('M' + 'L'.join('%.2f %.2f' % (x, y) for x, y in ring.coords) + 'Z')
    return ''.join(out)


def trace_silhouette(img, tol=40.0, smooth=1.0, min_speck=12, width_mm=100.0):
    """Détoure l'image : transparence si elle existe, sinon tout ce qui diffère de la couleur de fond (médiane du bord) ; renvoie un SVG (un chemin, trous conservés)."""
    from PIL import Image
    from scipy import ndimage
    from skimage import measure
    rgba = img.convert('RGBA')
    w0, h0 = rgba.size
    f = min(SIL_UPSCALE, MAX_SIL_SIDE / float(max(w0, h0)))
    big = rgba
    if abs(f - 1.0) > 0.02:
        big = rgba.resize((max(1, int(round(w0 * f))), max(1, int(round(h0 * f)))), Image.BICUBIC if f > 1 else Image.LANCZOS)
    alpha = np.asarray(big.getchannel('A'), dtype=np.float32) / 255.0
    h, w = alpha.shape
    f = max(f, 1.0)
    if float((alpha < 0.8).mean()) > 0.01:
        mask = alpha >= 0.5
    else:
        arr = np.asarray(big.convert('RGB'), dtype=np.float32)
        ring = np.concatenate([arr[0, :], arr[-1, :], arr[:, 0], arr[:, -1]])
        bg = np.median(ring, axis=0)
        dist = np.sqrt(((arr - bg) ** 2).sum(axis=2))
        mask = dist > float(tol)
    area = max(0.0, float(min_speck)) * f * f
    if area > 0:
        lab, n = ndimage.label(mask)
        if n:
            sizes = ndimage.sum(mask, lab, index=np.arange(1, n + 1))
            mask = np.isin(lab, np.nonzero(sizes >= area)[0] + 1)
        lab, n = ndimage.label(~mask)
        if n:
            sizes = ndimage.sum(~mask, lab, index=np.arange(1, n + 1))
            mask = ~np.isin(lab, np.nonzero(sizes >= area)[0] + 1)
    if not mask.any():
        raise ValueError("Aucune forme trouvée : change la tolérance du fond")
    sigma = (0.5 + max(0.0, float(smooth))) * f * 0.6
    soft = ndimage.gaussian_filter(mask.astype(np.float32), sigma)
    geom = None
    for c in measure.find_contours(np.pad(soft, 1), 0.5):
        if len(c) < 4:
            continue
        poly = Polygon([(float(x) - 1.0, float(y) - 1.0) for y, x in c])
        if not poly.is_valid:
            poly = make_valid(poly)
        if poly.is_empty or poly.area < 4.0:
            continue
        geom = poly if geom is None else geom.symmetric_difference(poly)
    if geom is None or geom.is_empty:
        raise ValueError("Aucune forme trouvée : change la tolérance du fond")
    geom = _polys_only(geom.simplify(0.25 * f, preserve_topology=True))
    wmm = max(1.0, min(float(width_mm), MAX_SIZE_MM))
    hmm = wmm * h / float(w)
    return '<svg xmlns="http://www.w3.org/2000/svg" width="%.3fmm" height="%.3fmm" viewBox="0 0 %d %d"><path d="%s" fill="#000000" fill-rule="evenodd"/></svg>' % (wmm, hmm, w, h, _svg_path(geom))


def api_medal_trace():
    data = request.get_json(silent=True) or {}
    try:
        img = _decode_image(data)
        svg = trace_silhouette(img, tol=_num(data, 'tol', 40, 2, 200), smooth=_num(data, 'smooth', 1, 0, 6), min_speck=_num(data, 'min_speck', 12, 0, 5000))
        detail = None
        if data.get('details') is True:
            detail, _w, _h = trace_image_colors(img, colors=int(_num(data, 'ncolors', 4, 2, MAX_MEDAL_COLORS)), smooth=0.0, min_speck=12, simplify=0.6, width_mm=100.0, skip_bg=True)
        return jsonify({"svg": svg, "detail": detail})
    except (ValueError, SvgError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Médaille] détourage impossible : {e}")
        return jsonify({"error": f"Détourage impossible : {e}"}), 500


def _options(data):
    size_by = str(data.get('size_by') or 'max')
    if size_by not in ('width', 'height', 'max'):
        size_by = 'max'
    hang = str(data.get('hang') or 'top')
    if hang != 'none' and hang not in HANG_DIRS:
        hang = 'top'
    return {
        'size_by': size_by, 'size_mm': _num(data, 'size_mm', 50, 5, 500), 'thick': _num(data, 'thick_mm', 3, 0.4, 50),
        'grow': _num(data, 'grow_mm', 0, -20, 40), 'join': _num(data, 'join_mm', 0.8, 0, 30), 'smooth': _num(data, 'smooth_mm', 0.3, 0, 10),
        'fill': data.get('fill_holes') is not False, 'simplify': _num(data, 'simplify', 0.05, 0, 2),
        'rim': bool(data.get('rim')), 'rim_w': _num(data, 'rim_w', 1.2, 0.3, 15), 'rim_h': _num(data, 'rim_h', 0.8, 0.2, 20),
        'hang': hang, 'hole_d': _num(data, 'hole_d', 4, 1.5, 40), 'wall': _num(data, 'wall_mm', 2, 0.8, 20),
        'hole_dx': _num(data, 'hole_dx', 0, -200, 200), 'hole_dy': _num(data, 'hole_dy', 0, -200, 200),
        'c1': _hex(data.get('color_base'), '#D4AF37'), 'c2': _hex(data.get('color_rim'), '#D4AF37'),
        'details': data.get('details') is True, 'relief': _num(data, 'relief_mm', 0.6, 0.1, 10),
        'mirror': bool(data.get('mirror')),
    }


_HEX = re.compile(r'^#?[0-9a-fA-F]{6}$')


def _hex(v, default):
    s = str(v or '').strip()
    if not _HEX.match(s):
        s = default
    return '#' + s.lstrip('#').upper()


def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _count(g):
    return len(g.geoms) if hasattr(g, 'geoms') else (0 if g.is_empty else 1)


def _fill_holes(g):
    return unary_union([Polygon(p.exterior) for p in (g.geoms if hasattr(g, 'geoms') else [g])])


def _contour(g0, k, o):
    g = affinity.scale(g0, k, k, origin=(0, 0))
    if o['join'] > 0:
        r = o['join'] / 2.0
        g = g.buffer(r, quad_segs=QUAD).buffer(-r, quad_segs=QUAD)
    if o['fill']:
        g = _fill_holes(g)
    if o['grow']:
        g = g.buffer(o['grow'], quad_segs=QUAD)
    if o['smooth'] > 0 and not g.is_empty:
        s = o['smooth']
        a = g.buffer(s, quad_segs=QUAD).buffer(-s, quad_segs=QUAD)
        b = a.buffer(-s, quad_segs=QUAD).buffer(s, quad_segs=QUAD)
        g = b if not b.is_empty else a
    if o['simplify'] > 0 and not g.is_empty:
        g = g.simplify(o['simplify'], preserve_topology=True)
    return _polys_only(g) if not g.is_empty else None


def _dim(g, o):
    x0, y0, x1, y1 = g.bounds
    return {'width': x1 - x0, 'height': y1 - y0, 'max': max(x1 - x0, y1 - y0)}[o['size_by']]


def _hang(body, o):
    d = HANG_DIRS[o['hang']]
    n = math.hypot(*d)
    dx, dy = d[0] / n, d[1] / n
    r = o['hole_d'] / 2.0
    big_r = r + o['wall']
    x0, y0, x1, y1 = body.bounds
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    span = max(x1 - x0, y1 - y0) * 2.0 + 10.0
    hit = LineString([(cx, cy), (cx + dx * span, cy + dy * span)]).intersection(body)
    pts = []
    for gg in (hit.geoms if hasattr(hit, 'geoms') else [hit]):
        pts.extend(list(gg.coords))
    if not pts:
        for p in (body.geoms if hasattr(body, 'geoms') else [body]):
            pts.extend(list(p.exterior.coords))
    px, py = max(pts, key=lambda q: (q[0] - cx) * dx + (q[1] - cy) * dy)
    base_n = _count(body)
    off = big_r - min(o['wall'] * 0.7, big_r * 0.6)
    ctr = (px + dx * off, py + dy * off)
    u = body
    for step in range(60):
        s = off - step * 0.4
        ctr = (px + dx * s, py + dy * s)
        u = unary_union([body, Point(ctr).buffer(big_r, quad_segs=QUAD)])
        if _count(u) <= base_n:
            break
    ctr = (ctr[0] + o['hole_dx'], ctr[1] + o['hole_dy'])
    u = unary_union([body, Point(ctr).buffer(big_r, quad_segs=QUAD)])
    hole = Point(ctr).buffer(r, quad_segs=QUAD)
    return _polys_only(u.difference(hole)), hole


def _merge_pieces(regs, area):
    pieces = {}
    for hx, r in regs:
        r = r if r.is_valid else make_valid(r)
        r = r.intersection(area)
        r = _polys_only(r) if not r.is_empty else None
        if r is not None and not r.is_empty and r.area > 0.02:
            pieces[hx.upper()] = r
    while len(pieces) > 1:
        keys = sorted(pieces, key=lambda h: pieces[h].area, reverse=True)
        best = None
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                dd = math.dist(_rgb(a), _rgb(b))
                if (dd < MERGE_DIST or len(pieces) > MAX_MEDAL_COLORS) and (best is None or dd < best[0]):
                    best = (dd, a, b)
        if best is None:
            break
        _d, a, b = best
        pieces[a] = pieces[a].union(pieces.pop(b))
    out = []
    for hx in sorted(pieces, key=lambda h: pieces[h].area, reverse=True):
        g = _polys_only(pieces[hx])
        if g is not None and not g.is_empty:
            out.append((hx, g))
    return out


def build_shapes(geom, regions, o):
    g0 = _polys_only(unary_union([x if x.is_valid else make_valid(x) for x in (geom.geoms if hasattr(geom, 'geoms') else [geom])]))
    if g0 is None or g0.is_empty:
        raise SvgError('Aucune forme exploitable')
    bx = g0.bounds
    raw = max(bx[2] - bx[0], bx[3] - bx[1])
    k = o['size_mm'] / raw
    body = None
    for _ in range(3):
        body = _contour(g0, k, o)
        if body is None or body.is_empty:
            raise SvgError('Le contour est vide avec ces réglages')
        cur = _dim(body, o)
        if cur <= 0:
            break
        nk = k * o['size_mm'] / cur
        if abs(nk - k) / k < 0.002:
            break
        k = nk
    body = unary_union([p for p in (body.geoms if hasattr(body, 'geoms') else [body]) if p.area >= 0.5] or [body])
    body = _polys_only(body)
    size = [float(body.bounds[2] - body.bounds[0]), float(body.bounds[3] - body.bounds[1])]
    hole = None
    if o['hang'] != 'none':
        body, hole = _hang(body, o)
    rim = None
    inner = body
    if o['rim']:
        inner = body.buffer(-o['rim_w'], quad_segs=QUAD)
        rim = _polys_only(body.difference(inner)) if not inner.is_empty else body
        inner = _polys_only(inner) if not inner.is_empty else None
    reg = []
    if o['details'] and regions and inner is not None:
        tr = [(h, affinity.scale(r, k, k, origin=(0, 0))) for h, r in regions]
        reg = _merge_pieces(tr, inner)
    x0, y0 = body.bounds[0], body.bounds[1]
    sh = lambda s: None if s is None or s.is_empty else affinity.translate(s, -x0, -y0)
    return {'body': sh(body), 'rim': sh(rim), 'regions': [(h, sh(r)) for h, r in reg], 'hole': sh(hole), 'size': size,
            'pieces': _count(body)}


def build_parts(S, o):
    th = o['thick']
    parts = []

    def solids(geom, z0, z1):
        vs, fs, off = [], [], 0
        for p in (geom.geoms if hasattr(geom, 'geoms') else [geom]):
            if p.is_empty or p.area < 1e-6:
                continue
            v, f = _tri_poly(p, z0, z1)
            vs.append(v)
            fs.append(f + off)
            off += len(v)
        return (np.vstack(vs), np.vstack(fs)) if vs else None

    def put(name, hx, geom, z0, z1):
        r = solids(geom, z0, z1)
        if r is None:
            return
        for pr in parts:
            if pr[1] == hx and pr[0] == name:
                pr[2].append(r)
                return
        parts.append([name, hx, [r]])
    put('Médaille', o['c1'], S['body'], 0.0, th)
    if S['rim'] is not None and not S['rim'].is_empty:
        if o['c2'] == o['c1']:
            put('Médaille', o['c1'], S['rim'], th, th + o['rim_h'])
        else:
            put('Bordure', o['c2'], S['rim'], th, th + o['rim_h'])
    for i, (hx, r) in enumerate(S['regions']):
        put('Relief %d' % (i + 1), hx, r, th, th + o['relief'])
    out = []
    for name, hx, lst in parts:
        vs, fs, off = [], [], 0
        for v, f in lst:
            vs.append(v)
            fs.append(f + off)
            off += len(v)
        out.append((name, hx, np.vstack(vs), np.vstack(fs)))
    if not out:
        raise SvgError('Rien à imprimer avec ces réglages')
    return out


def _shapes_from(data):
    svg = data.get('svg')
    if not isinstance(svg, str) or not svg.strip():
        raise ValueError("Choisis d'abord une image ou un SVG")
    o = _options(data)
    opts = {'strokes': data.get('strokes', True) is not False, 'skip_white': False}
    geom, warns = load_svg(svg, opts)
    regions = []
    det = data.get('detail')
    if o['details'] and isinstance(det, str) and det.strip():
        dopts = {'strokes': False, 'skip_white': False, 'keep_colors': True}
        load_svg(det, dopts)
        regions = dopts.get('_regions') or []
    if o['mirror']:
        geom = affinity.scale(geom, -1.0, 1.0, origin=(0, 0))
        regions = [(h, affinity.scale(r, -1.0, 1.0, origin=(0, 0))) for h, r in regions]
    S = build_shapes(geom, regions, o)
    if S['pieces'] > 1:
        warns = warns + ['pieces']
    return o, S, warns


def api_medal_preview():
    try:
        o, S, warns = _shapes_from(request.get_json(silent=True) or {})
        body = S['body']
        minx, miny, maxx, maxy = body.bounds
        flip = lambda g: None if g is None else affinity.scale(g, 1.0, -1.0, origin=(0, maxy / 2.0))
        layers = [{"hex": o['c1'], "path": geom_to_path(flip(body))}]
        if S['rim'] is not None:
            layers.append({"hex": o['c2'], "path": geom_to_path(flip(S['rim']))})
        for hx, r in S['regions']:
            layers.append({"hex": hx, "path": geom_to_path(flip(r))})
        vol = body.area * o['thick'] + (S['rim'].area * o['rim_h'] if S['rim'] is not None else 0) + sum(r.area * o['relief'] for _h, r in S['regions'])
        return jsonify({
            "width": round(maxx - minx, 2), "depth": round(maxy - miny, 2), "view": [round(minx, 2), 0, round(maxx - minx, 2), round(maxy - miny, 2)],
            "size": [round(S['size'][0], 1), round(S['size'][1], 1)], "layers": layers, "grams": round(vol * 1.24 / 1000.0, 1),
            "height": round(o['thick'] + max([o['rim_h'] if S['rim'] is not None else 0] + [o['relief'] if S['regions'] else 0]), 2), "warnings": warns,
        })
    except (ValueError, SvgError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Médaille] aperçu impossible : {e}")
        return jsonify({"error": f"Aperçu impossible : {e}"}), 500


MAX_VIEW_FACES = 150000


def _stack(ms):
    v = np.vstack([m[2] for m in ms])
    f = np.vstack([m[3] + sum(len(x[2]) for x in ms[:i]) for i, m in enumerate(ms)])
    return v, f


def api_medal_mesh():
    try:
        o, S, warns = _shapes_from(request.get_json(silent=True) or {})
        ms = build_parts(S, o)
        v, f = _stack(ms)
        if len(f) > MAX_VIEW_FACES:
            raise SvgError(f"Pièce trop détaillée pour la vue 3D ({len(f)} triangles) : augmente la simplification")
        ranges, start = [], 0
        for _n, hx, _v, ff in ms:
            ranges.append([hx, start, int(len(ff))])
            start += int(len(ff))
        return jsonify({"vertices": [round(float(x), 2) for x in np.asarray(v).reshape(-1)], "faces": [int(x) for x in np.asarray(f).reshape(-1)], "parts": ranges, "warnings": warns})
    except (ValueError, SvgError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Médaille] vue 3D impossible : {e}")
        return jsonify({"error": f"Vue 3D impossible : {e}"}), 500


def api_medal_convert():
    data = request.get_json(silent=True) or {}
    try:
        o, S, warns = _shapes_from(data)
        fmt = str(data.get('format') or '3mf').lower()
        if fmt not in ('stl', '3mf'):
            raise ValueError("Format inconnu")
        folder = _dest_dir(str(data.get('source_id') or '').strip() or None, data.get('target_subfolder'))
        name = _clean_name(data.get('filename') or data.get('source_name') or 'medaille', '.' + fmt)
        ms = build_parts(S, o)
        v, f = _stack(ms)
        blob = to_stl(v, f) if fmt == 'stl' else to_3mf_parts(ms, name)
        size, faces = (v.max(axis=0) - v.min(axis=0)).tolist(), int(len(f))
        out_path = _out_path(folder, name, '.' + fmt)
        _write_bytes(out_path, blob)
    except (ValueError, SvgError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Médaille] échec : {e}")
        return jsonify({"error": f"Échec de la création du fichier : {e}"}), 500
    try:
        invalidate_cache()
    except Exception:
        pass
    return jsonify({"output_path": out_path, "output_filename": os.path.basename(_unc(out_path)), "size": [round(x, 2) for x in size], "faces": faces, "warnings": warns})


_ROUTES = (
    ('/api/x/medal/folders', ['GET'], 'api_medal_folders', ('login_required', )),
    ('/api/x/medal/browse', ['POST'], 'api_medal_browse', ('login_required', '_owner_post')),
    ('/api/x/medal/mkdir', ['POST'], 'api_medal_mkdir', ('login_required', '_owner_post')),
    ('/api/x/medal/preview', ['POST'], 'api_medal_preview', ('login_required', '_owner_post')),
    ('/api/x/medal/trace', ['POST'], 'api_medal_trace', ('login_required', '_owner_post')),
    ('/api/x/medal/mesh', ['POST'], 'api_medal_mesh', ('login_required', '_owner_post')),
    ('/api/x/medal/convert', ['POST'], 'api_medal_convert', ('login_required', '_owner_post', '_asyncable')),
)


def init(ns, routes=True):
    """Reçoit les services de main.py (dict des globals) et enregistre les routes Flask."""
    g = globals()
    g['_MAIN'] = ns
    missing = [n for n in _REQUIRED if n not in ns]
    if missing:
        raise RuntimeError(f"medal.init : services manquants : {missing}")
    for n in _REQUIRED + _OPTIONAL + _OVERRIDABLE:
        if n in ns:
            g[n] = ns[n]
    if routes:
        for rule, methods, fname, decos in _ROUTES:
            view = g[fname]
            for d in reversed(decos):
                view = g[d](view)
            g['app'].add_url_rule(rule, endpoint='medal_' + fname, view_func=view, methods=methods)
    return {}
