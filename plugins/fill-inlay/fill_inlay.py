"""Stellio — plugin signé « Remplir les creux » (catalogue stellio-plugins)

Prend un modèle 3MF ou STL qui a des creux (trous traversants, comme un cadre ou un pochoir), les bouche avec une seconde pièce de la forme exacte
du creux, et enregistre un NOUVEAU 3MF à deux couleurs (cadre + remplissage). Le fichier d'origine n'est jamais modifié.
Plugin à code hôte : installé signé par une clé de confiance (voir docs/plugins.md). Routes : /api/x/fill-inlay/… ; page : fill.html.
"""
import base64
import json
import os
import re
import threading
import time
import uuid
import zipfile
from xml.sax.saxutils import quoteattr

_REQUIRED = (
    'DATA_DIR',
    '_is_path_within_sources',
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
_OPTIONAL = ('CACHE_FILE', '_read_cache_json_safe', '_wv_dialog', 'run_view_async')
_OVERRIDABLE = ("os", )

_MAIN = {}
DATA_DIR = None
_is_path_within_sources = None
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
CACHE_FILE = None
_read_cache_json_safe = None

import numpy as np
from shapely.geometry import Polygon
from shapely.ops import unary_union

MAX_UPLOAD = 60 * 1024 * 1024
MAX_FACES = 600000
MAX_VIEW_FACES = 150000
CACHE_MAX = 6
_HEX = re.compile(r'^#[0-9a-fA-F]{6}$')


class FillError(ValueError):
    pass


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


def api_fill_inlay_folders():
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
        app_logger.warning(f"[Remplir les creux] dossiers illisibles : {e}")
        return jsonify({"error": "Dossier illisible"}), 400


def api_fill_inlay_mkdir():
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
        app_logger.warning(f"[Remplir les creux] création de dossier impossible : {e}")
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


def api_fill_inlay_browse():
    """Ouvre l'explorateur de fichiers de Stellio (application de bureau) pour choisir le dossier d'enregistrement.
    Le dossier doit se trouver dans une source de la bibliothèque : on renvoie la source et le sous-dossier correspondants."""
    try:
        import webview
        dlg = _wv_dialog(webview, 'FOLDER') if _wv_dialog else webview.FOLDER_DIALOG
        result = webview.windows[0].create_file_dialog(dlg)
    except (ImportError, IndexError, AttributeError):
        return jsonify({"error": "L'explorateur n'est disponible que dans l'application de bureau", "code": "no_picker"}), 501
    except Exception as e:
        app_logger.warning(f"[Remplir les creux] explorateur : {e}")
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
    return (name or 'piece')[:120]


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



_CACHE = {}
_CACHE_LOCK = threading.Lock()


def _cache_put(entry):
    token = uuid.uuid4().hex
    with _CACHE_LOCK:
        entry['t'] = time.time()
        entry['uid'] = session.get('user_id')
        _CACHE[token] = entry
        while len(_CACHE) > CACHE_MAX:
            oldest = min(_CACHE, key=lambda k: _CACHE[k]['t'])
            _CACHE.pop(oldest, None)
    return token


def _cache_get(token):
    with _CACHE_LOCK:
        e = _CACHE.get(str(token or ''))
        if e is None or e.get('uid') != session.get('user_id'):
            raise FillError("Fichier expiré : choisissez-le de nouveau")
        e['t'] = time.time()
        return e


def _library_files():
    try:
        if not (CACHE_FILE and _read_cache_json_safe and os.path.exists(CACHE_FILE)):
            return []
        return (_read_cache_json_safe() or {}).get('files') or []
    except Exception:
        return []


def api_fill_inlay_files():
    q = (request.args.get('q') or '').strip().lower()
    out = []
    for f in _library_files():
        p = str(f.get('path') or '')
        name = str(f.get('name') or os.path.basename(p))
        if p.lower().endswith(('.3mf', '.stl')) and q in name.lower() and _is_path_within_sources(p, session['user_id']):
            out.append({"path": p, "name": name})
            if len(out) >= 60:
                break
    return jsonify({"files": out})


def _read_source(path):
    if not _is_path_within_sources(path, session['user_id']):
        raise FillError("Fichier hors des sources de la bibliothèque")
    if _is_unc(path):
        kw = _smb_kwargs_for_path(session['user_id'], path)
        if kw is None:
            raise FillError("Source réseau introuvable pour ce fichier")
        with smbclient.open_file(_unc(path), mode='rb', share_access='r', **kw) as fh:
            data = fh.read(MAX_UPLOAD + 1)
    else:
        if not os.path.isfile(path):
            raise FillError("Fichier introuvable")
        if os.path.getsize(path) > MAX_UPLOAD:
            raise FillError("Fichier trop volumineux")
        with open(path, 'rb') as fh:
            data = fh.read()
    if len(data) > MAX_UPLOAD:
        raise FillError("Fichier trop volumineux")
    return data


def _load_parts(data, ext):
    import io
    import trimesh
    scene = trimesh.load(io.BytesIO(data), file_type=ext.lstrip('.'), force='scene')
    geoms = getattr(scene, 'geometry', None)
    if not geoms:
        raise FillError("Aucun maillage lisible dans ce fichier")
    counts = {}
    try:
        for node in scene.graph.nodes_geometry:
            counts[scene.graph[node][1]] = counts.get(scene.graph[node][1], 0) + 1
    except Exception:
        counts = {}
    parts = []
    for name, g in geoms.items():
        if not hasattr(g, 'faces') or len(g.faces) < 4:
            continue
        if len(g.faces) > MAX_FACES:
            raise FillError("Modèle trop détaillé pour cet outil")
        parts.append({'name': str(name), 'v': np.asarray(g.vertices, dtype=float), 'f': np.asarray(g.faces, dtype=np.int64), 'copies': counts.get(name, 1)})
    if not parts:
        raise FillError("Aucun maillage lisible dans ce fichier")
    parts.sort(key=lambda p: -len(p['f']))
    return parts


def api_fill_inlay_load():
    data = request.get_json(silent=True) or {}
    try:
        path = data.get('path')
        if path:
            raw = _read_source(str(path))
            name = os.path.basename(_unc(str(path)))
        else:
            b64 = data.get('data_b64')
            if not isinstance(b64, str) or not b64:
                raise FillError("Choisissez un fichier 3MF ou STL")
            if len(b64) > MAX_UPLOAD * 4 // 3 + 16:
                raise FillError("Fichier trop volumineux")
            raw = base64.b64decode(b64)
            name = str(data.get('name') or 'modele')
        ext = os.path.splitext(name)[1].lower()
        if ext not in ('.3mf', '.stl'):
            raise FillError("Seuls les fichiers 3MF et STL sont pris en charge")
        parts = _load_parts(raw, ext)
    except FillError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Remplir les creux] lecture impossible : {e}")
        return jsonify({"error": f"Lecture du fichier impossible : {e}"}), 400
    token = _cache_put({'parts': parts, 'name': name})
    out = []
    for i, p in enumerate(parts):
        mn, mx = p['v'].min(axis=0), p['v'].max(axis=0)
        out.append({"index": i, "name": p['name'], "faces": int(len(p['f'])), "copies": int(p['copies']), "size": [round(float(x), 2) for x in (mx - mn)]})
    return jsonify({"token": token, "name": name, "parts": out})


def _cross_section(v, f, z):
    import trimesh
    m = trimesh.Trimesh(v, f, process=False)
    path = m.section(plane_origin=[0.0, 0.0, float(z)], plane_normal=[0.0, 0.0, 1.0])
    if path is None:
        raise FillError("La coupe ne rencontre pas le modèle")
    region = None
    for d in path.discrete:
        pg = Polygon(np.asarray(d)[:, :2]).buffer(0)
        if pg.is_empty:
            continue
        region = pg if region is None else region.symmetric_difference(pg)
    if region is None or region.is_empty:
        raise FillError("Coupe vide : ajustez la hauteur de coupe")
    return region


def _holes_of(region, min_area):
    polys = list(region.geoms) if hasattr(region, 'geoms') else [region]
    holes = []
    for p in polys:
        for r in p.interiors:
            h = Polygon(r)
            if h.area >= min_area:
                holes.append(h)
    holes.sort(key=lambda h: -h.area)
    return holes


def _opts(data, part):
    z0, z1 = float(part['v'][:, 2].min()), float(part['v'][:, 2].max())
    height = z1 - z0
    cut_pct = _num(data, 'cut_pct', 50, 1, 99)
    min_area = _num(data, 'min_area', 0.5, 0, 100000)
    gap = _num(data, 'gap_mm', 0, 0, 5)
    fh = _num(data, 'frame_height_mm', height, 0.2, 500)
    bottom = _num(data, 'bottom_mm', 0, 0, max(fh - 0.1, 0.0))
    thick = _num(data, 'thickness_mm', fh - bottom, 0.1, 500)
    thick = min(thick, 500.0)
    skip = set()
    for x in data.get('skip') or []:
        try:
            skip.add(int(x))
        except (TypeError, ValueError):
            pass
    return {'z0': z0, 'z1': z0 + fh, 'fh': fh, 'height': height, 'zc': z0 + height * cut_pct / 100.0, 'min_area': min_area, 'gap': gap, 'bottom': bottom, 'thick': thick, 'skip': skip}


def _analyze(data):
    e = _cache_get(data.get('token'))
    try:
        part = e['parts'][int(data.get('part') or 0)]
    except (IndexError, TypeError, ValueError):
        raise FillError("Pièce inconnue")
    o = _opts(data, part)
    region = _cross_section(part['v'], part['f'], o['zc'])
    holes = _holes_of(region, o['min_area'])
    if not holes:
        raise FillError("Aucun creux fermé trouvé à cette hauteur de coupe. Essayez une autre hauteur (en % de l'épaisseur).")
    return part, o, region, holes


def _fill_shapes(holes, o):
    out = []
    for i, h in enumerate(holes):
        if i in o['skip']:
            continue
        g = h.buffer(-o['gap'], join_style=2) if o['gap'] > 0 else h
        if g.is_empty:
            continue
        for p in (g.geoms if hasattr(g, 'geoms') else [g]):
            if p.geom_type == 'Polygon' and p.area > 1e-6:
                out.append(p)
    return out


def _footprint(region):
    polys = list(region.geoms) if hasattr(region, 'geoms') else [region]
    return unary_union([Polygon(q.exterior) for q in polys])


def _ring(region, data):
    if not data.get('ring'):
        return None
    from shapely.geometry import Point
    from shapely.ops import nearest_points
    od = _num(data, 'ring_od', 10, 3, 80)
    idm = _num(data, 'ring_id', 4, 1, 70)
    if data.get('ring_mode') != 'inside' and idm >= od - 1.0:
        raise FillError("Le trou de l'anneau doit être plus petit que son diamètre extérieur (au moins 1 mm de paroi)")
    foot = _footprint(region)
    minx, miny, maxx, maxy = foot.bounds
    cx = minx + _num(data, 'ring_x', 0, -3000, 3000)
    cy = maxy - _num(data, 'ring_y', 0, -3000, 3000)
    if data.get('ring_mode') == 'inside':
        if not foot.contains(Point(cx, cy)):
            from shapely.ops import nearest_points
            near = nearest_points(foot, Point(cx, cy))[0]
            cx, cy = near.x, near.y
        hole = Point(cx, cy).buffer(idm / 2.0, quad_segs=24)
        return {'polys': [], 'hole': hole, 'center': (cx, cy), 'pos': [round(cx - minx, 2), round(maxy - cy, 2)], 'base': [round(maxx - minx, 2), round(maxy - miny, 2)], 'ref': [round(minx, 3), round(maxy, 3)], 'od': od, 'idm': idm}
    want = idm / 2.0 + (od - idm) / 3.0
    pt = Point(cx, cy)
    inside = foot.contains(pt)
    near = nearest_points(foot.boundary if inside else foot, pt)[0]
    dx, dy = cx - near.x, cy - near.y
    dist = (dx * dx + dy * dy) ** 0.5
    if inside:
        dx, dy = -dx, -dy
    if dist < 1e-9:
        dx, dy, dist = 0.0, 1.0, 1.0
    if inside or dist < idm / 2.0 + 0.4 or dist > od / 2.0 - 0.4:
        cx, cy = near.x + dx / dist * want, near.y + dy / dist * want
    wall = Point(cx, cy).buffer(od / 2.0, quad_segs=32).difference(Point(cx, cy).buffer(idm / 2.0, quad_segs=24))
    body = wall.difference(foot.buffer(-0.2, join_style=2))
    if body.is_empty or body.area < 0.5:
        raise FillError("L'anneau ne touche pas la pièce : rapprochez-le du modèle")
    polys = [q for q in (body.geoms if hasattr(body, 'geoms') else [body]) if q.geom_type == 'Polygon' and q.area > 1e-3]
    return {'polys': polys, 'center': (cx, cy), 'pos': [round(cx - minx, 2), round(maxy - cy, 2)], 'base': [round(maxx - minx, 2), round(maxy - miny, 2)], 'ref': [round(minx, 3), round(maxy, 3)], 'od': od, 'idm': idm}


def _path(geom):
    out = []
    for p in (geom.geoms if hasattr(geom, 'geoms') else [geom]):
        for ring in [p.exterior] + list(p.interiors):
            out.append('M' + 'L'.join('%.2f %.2f' % (x, -y) for x, y in ring.coords) + 'Z')
    return ''.join(out)


def api_fill_inlay_analyze():
    try:
        part, o, region, holes = _analyze(request.get_json(silent=True) or {})
        rg = _ring(region, request.get_json(silent=True) or {})
        minx, miny, maxx, maxy = region.bounds
        extra = None
        if rg:
            from shapely.geometry import MultiPolygon
            extra = rg['hole'] if rg.get('hole') is not None else MultiPolygon(rg['polys'])
            ex = extra.bounds
            minx, miny, maxx, maxy = min(minx, ex[0]), min(miny, ex[1]), max(maxx, ex[2]), max(maxy, ex[3])
        return jsonify({
            "view": [round(minx, 2), round(-maxy, 2), round(maxx - minx, 2), round(maxy - miny, 2)],
            "ring": ({"inside": rg.get('hole') is not None, "path": _path(extra), "pos": rg['pos'], "base": rg['base'], "ref": rg['ref']} if rg else None),
            "frame": _path(region), "height": round(o['height'], 3), "frame_h": round(o['fh'], 3), "cut_z": round(o['zc'] - o['z0'], 3),
            "holes": [{"index": i, "area": round(h.area, 1), "path": _path(h), "skipped": i in o['skip']} for i, h in enumerate(holes)],
            "fill_area": round(sum(p.area for p in _fill_shapes(holes, o)), 1),
        })
    except (FillError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Remplir les creux] analyse impossible : {e}")
        return jsonify({"error": f"Analyse impossible : {e}"}), 500


def _extrude(polys, z0, z1):
    from trimesh.creation import extrude_polygon
    vs, fs, off = [], [], 0
    for p in polys:
        m = extrude_polygon(p, z1 - z0)
        v = np.asarray(m.vertices, dtype=float).copy()
        v[:, 2] += z0
        vs.append(v)
        fs.append(np.asarray(m.faces, dtype=np.int64) + off)
        off += len(v)
    if not vs:
        raise FillError("Rien à remplir : tous les creux sont désélectionnés")
    return np.vstack(vs), np.vstack(fs)


def _clean_solid(v, f):
    import trimesh
    m = trimesh.Trimesh(np.asarray(v, dtype=float), np.asarray(f, dtype=np.int64), process=False)
    m.merge_vertices(merge_tex=True, merge_norm=True)
    m.update_faces(m.nondegenerate_faces())
    m.update_faces(m.unique_faces())
    m.remove_unreferenced_vertices()
    try:
        trimesh.repair.fix_inversion(m)
        trimesh.repair.fix_normals(m, multibody=True)
        trimesh.repair.fill_holes(m)
    except Exception:
        pass
    return m


def _drill(v, f, hole, z0, z1):
    import trimesh
    from trimesh.boolean import difference
    cyl_v, cyl_f = _extrude([hole], z0 - 1.0, z1 + 1.0)
    cyl = _clean_solid(cyl_v, cyl_f)
    err = None
    r = None
    try:
        a = _clean_solid(v, f)
        bodies = a.split(only_watertight=False) if not a.is_volume else [a]
        out = []
        cb = cyl.bounds
        for body in bodies:
            ab = body.bounds
            touches = not (ab[1][0] < cb[0][0] or ab[0][0] > cb[1][0] or ab[1][1] < cb[0][1] or ab[0][1] > cb[1][1])
            if not touches:
                out.append(body)
                continue
            try:
                out.append(difference([body, cyl], engine='manifold'))
            except Exception as e:
                err = e
                try:
                    out.append(difference([body, cyl], engine='manifold', check_volume=False))
                    err = None
                except Exception as e2:
                    err = e2
                    raise
        r = trimesh.util.concatenate([x for x in out if x is not None and len(x.faces)]) if out else None
    except Exception as e:
        raise FillError(f"Impossible de percer le trou dans cette pièce : {err or e}")
    if r is None or not len(r.faces):
        raise FillError("Impossible de percer le trou dans cette pièce")
    return np.asarray(r.vertices, dtype=float), np.asarray(r.faces, dtype=np.int64)


def _build_parts(data):
    part, o, region, holes = _analyze(data)
    polys = _fill_shapes(holes, o)
    if abs(o['fh'] - o['height']) > 1e-9 and o['height'] > 0:
        part = dict(part)
        v = np.asarray(part['v'], dtype=float).copy()
        v[:, 2] = o['z0'] + (v[:, 2] - o['z0']) * (o['fh'] / o['height'])
        part['v'] = v
    rg = _ring(region, data)
    if rg and rg.get('hole') is not None:
        cut = []
        for q in polys:
            d = q.difference(rg['hole'])
            cut.extend(x for x in (d.geoms if hasattr(d, 'geoms') else [d]) if x.geom_type == 'Polygon' and x.area > 1e-6)
        polys = cut
    fv, ff = _extrude(polys, o['z0'] + o['bottom'], o['z0'] + o['bottom'] + o['thick'])
    if rg and rg.get('hole') is not None:
        part = dict(part)
        part['v'], part['f'] = _drill(part['v'], part['f'], rg['hole'], o['z0'], o['z1'])
    elif rg and rg['polys']:
        rv, rf = _extrude(rg['polys'], o['z0'], o['z1'])
        part = dict(part)
        part['f'] = np.vstack([part['f'], rf + len(part['v'])])
        part['v'] = np.vstack([part['v'], rv])
    return part, o, fv, ff, len(polys)


def api_fill_inlay_mesh():
    try:
        part, o, fv, ff, _n = _build_parts(request.get_json(silent=True) or {})
        if len(part['f']) + len(ff) > MAX_VIEW_FACES:
            raise FillError("Pièce trop détaillée pour la vue 3D")
        c = (part['v'].min(axis=0) + part['v'].max(axis=0)) / 2.0
        c[2] = o['z0']
        return jsonify({
            "frame": {"v": [round(float(x), 3) for x in (part['v'] - c).ravel()], "f": part['f'].ravel().tolist()},
            "fill": {"v": [round(float(x), 3) for x in (fv - c).ravel()], "f": ff.ravel().tolist()},
        })
    except (FillError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Remplir les creux] vue 3D impossible : {e}")
        return jsonify({"error": f"Vue 3D impossible : {e}"}), 500


def _hex_rgb(h, default):
    h = str(h or '')
    if not _HEX.match(h):
        return default
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def build_3mf(frame, fill, colors, names, bed=256.0, assembly_name='Pièce'):
    objects, build, cfg_objects, materials = [], [], [], []
    filaments = []
    for rgb in colors:
        if rgb not in filaments:
            filaments.append(rgb)
    insts = []
    parts_cfg, comps, total_faces = [], [], 0
    fv0 = np.asarray(frame[0], dtype=float)
    fmn, fmx = fv0.min(axis=0), fv0.max(axis=0)
    origin = np.array([(fmn[0] + fmx[0]) / 2.0, (fmn[1] + fmx[1]) / 2.0, fmn[2]])
    for k, ((v, f), rgb, name) in enumerate(zip((frame, fill), colors, names), start=1):
        v = np.asarray(v, dtype=float)
        v = v - origin
        verts = ''.join(f'<vertex x="{x:.5f}" y="{y:.5f}" z="{z:.5f}"/>' for x, y, z in v.tolist())
        tris = ''.join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in np.asarray(f, dtype=np.int64).tolist())
        mat_id = 100000 + k
        r, g_, b_ = rgb
        materials.append(f'<basematerials id="{mat_id}"><base name="{r:02X}{g_:02X}{b_:02X}" displaycolor="#{r:02X}{g_:02X}{b_:02X}FF"/></basematerials>')
        objects.append(f'<object id="{k}" name={quoteattr(name)} pid="{mat_id}" pindex="0" type="model"><mesh><vertices>{verts}</vertices><triangles>{tris}</triangles></mesh></object>')
        n_f = len(np.asarray(f))
        parts_cfg.append(f'<part id="{k}" subtype="normal_part"><metadata key="name" value={quoteattr(name)}/><metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>'
                         f'<metadata key="extruder" value="{filaments.index(rgb) + 1}"/><mesh_stat face_count="{n_f}" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/></part>')
        comps.append(f'<component objectid="{k}"/>')
        total_faces += n_f
    asm = len(colors) + 1
    objects.append(f'<object id="{asm}" name={quoteattr(assembly_name)} type="model"><components>{"".join(comps)}</components></object>')
    build.append(f'<item objectid="{asm}" transform="1 0 0 0 1 0 0 0 1 {bed / 2:.4f} {bed / 2:.4f} 0" printable="1"/>')
    cfg_objects.append(f'<object id="{asm}"><metadata key="name" value={quoteattr(assembly_name)}/><metadata key="extruder" value="1"/><metadata face_count="{total_faces}"/>{"".join(parts_cfg)}</object>')
    insts.append(f'<model_instance><metadata key="object_id" value="{asm}"/><metadata key="instance_id" value="0"/><metadata key="identify_id" value="{asm}"/></model_instance>')
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n'
             '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
             'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" requiredextensions="">\n'
             '<metadata name="Application">Stellio</metadata>\n<metadata name="BambuStudio:3mfVersion">1</metadata>\n'
             '<resources>' + ''.join(materials) + ''.join(objects) + '</resources>\n<build>' + ''.join(build) + '</build>\n</model>')
    config = ('<?xml version="1.0" encoding="UTF-8"?>\n<config>' + ''.join(cfg_objects)
              + '<plate><metadata key="plater_id" value="1"/><metadata key="plater_name" value=""/><metadata key="locked" value="false"/>' + ''.join(insts) + '</plate></config>')
    content_types = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
                     '<Default Extension="config" ContentType="text/xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    w = int(round(bed))
    project = json.dumps({'from': 'project', 'filament_colour': ['#%02X%02X%02X' % c for c in filaments], 'filament_type': ['PLA'] * len(filaments),
                          'printable_area': ['0x0', f'{w}x0', f'{w}x{w}', f'0x{w}']}, indent=2)
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', content_types)
        zf.writestr('_rels/.rels', rels)
        zf.writestr('3D/3dmodel.model', model)
        zf.writestr('Metadata/model_settings.config', config)
        zf.writestr('Metadata/project_settings.config', project)
    return buf.getvalue()


def api_fill_inlay_convert():
    data = request.get_json(silent=True) or {}
    try:
        part, o, fv, ff, nfill = _build_parts(data)
        rgb_frame = _hex_rgb(data.get('frame_color'), (255, 255, 255))
        rgb_fill = _hex_rgb(data.get('fill_color'), (158, 158, 158))
        folder = _dest_dir(str(data.get('source_id') or '').strip() or None, data.get('target_subfolder'))
        name = _clean_name(data.get('filename') or data.get('source_name') or 'piece', '.3mf')
        blob = build_3mf((part['v'], part['f']), (fv, ff), (rgb_frame, rgb_fill), ('Cadre', 'Remplissage'), assembly_name=os.path.splitext(name)[0])
        out_path = _out_path(folder, name, '.3mf')
        _write_bytes(out_path, blob)
    except (FillError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Remplir les creux] échec : {e}")
        return jsonify({"error": f"Échec de la création du fichier : {e}"}), 500
    try:
        invalidate_cache()
    except Exception:
        pass
    return jsonify({"output_path": out_path, "output_filename": os.path.basename(_unc(out_path)), "faces": int(len(part['f']) + len(ff)), "filled": nfill})


_ROUTES = (
    ('/api/x/fill-inlay/files', ['GET'], 'api_fill_inlay_files', ('login_required', '_owner_post')),
    ('/api/x/fill-inlay/folders', ['GET'], 'api_fill_inlay_folders', ('login_required', )),
    ('/api/x/fill-inlay/browse', ['POST'], 'api_fill_inlay_browse', ('login_required', '_owner_post')),
    ('/api/x/fill-inlay/mkdir', ['POST'], 'api_fill_inlay_mkdir', ('login_required', '_owner_post')),
    ('/api/x/fill-inlay/load', ['POST'], 'api_fill_inlay_load', ('login_required', '_owner_post')),
    ('/api/x/fill-inlay/analyze', ['POST'], 'api_fill_inlay_analyze', ('login_required', '_owner_post')),
    ('/api/x/fill-inlay/mesh', ['POST'], 'api_fill_inlay_mesh', ('login_required', '_owner_post')),
    ('/api/x/fill-inlay/convert', ['POST'], 'api_fill_inlay_convert', ('login_required', '_owner_post', '_asyncable')),
)


def init(ns, routes=True):
    g = globals()
    g['_MAIN'] = ns
    missing = [n for n in _REQUIRED if n not in ns]
    if missing:
        raise RuntimeError(f"fill_inlay.init : services manquants : {missing}")
    for n in _REQUIRED + _OPTIONAL + _OVERRIDABLE:
        if n in ns:
            g[n] = ns[n]
    if routes:
        for rule, methods, fname, decos in _ROUTES:
            view = g[fname]
            for d in reversed(decos):
                view = g[d](view)
            g['app'].add_url_rule(rule, endpoint='fill_inlay_' + fname, view_func=view, methods=methods)
    return {}
