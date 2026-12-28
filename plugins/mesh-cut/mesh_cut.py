"""Stellio — plugin signé « Découpe 3D » (catalogue stellio-plugins)

Découpe un modèle 3MF / STL en pièces qui tiennent sur le plateau : plans de coupe X / Y / Z (manuels ou automatiques), connecteurs d'emboîtement
(tenon rond, carré ou en croix, tige libre, logement d'aimant) avec jeu réglable, pièces posées à plat sur leur face de coupe, nouveau 3MF + guide d'assemblage PDF.
Le fichier d'origine n'est jamais modifié. Plugin à code hôte : installé signé par une clé de confiance (voir docs/plugins.md).
Routes : /api/x/mesh-cut/… ; page : cut.html.
"""
import base64
import heapq
import io
import json
import math
import os
import re
import time
import uuid
import zipfile
from collections import OrderedDict
from xml.sax.saxutils import quoteattr

_REQUIRED = (
    'DATA_DIR',
    '_is_path_within_sources',
    '_smb_kwargs_for_path',
    '_resolve_3mf_plate_mesh',
    '_thumb_base_rgb',
    'app',
    'app_logger',
    'get_db',
    'invalidate_cache',
    'jsonify',
    'login_required',
    'np',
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
_resolve_3mf_plate_mesh = None
_thumb_base_rgb = None
app = None
app_logger = None
get_db = None
invalidate_cache = None
jsonify = None
login_required = None
run_view_async = None
np = None
request = None
session = None
smbclient = None
CACHE_FILE = None
_read_cache_json_safe = None
_wv_dialog = None

PLATE_GAP = 0.2   # écart logique entre plateaux dans l'espace Bambu (20 % de la taille du plateau)
MAX_COLORS = 24



_JC = None


def _jc():
    """Point d'annulation : lève l'annulation demandée par la page (bouton Annuler) ; sans effet hors tâche ou sur un Stellio sans job_check."""
    global _JC
    if _JC is None:
        try:
            from modules import job_manager as _jm
            _JC = getattr(_jm, 'job_check', None) or (lambda: None)
        except Exception:
            _JC = lambda: None
    _JC()


_LIB = {'key': None, 'files': []}


def _library_files():
    """Liste des fichiers du cache de la bibliothèque, relue seulement quand ce cache change (il peut peser plusieurs Mo : la relire à chaque ouverture de page ralentissait l'affichage)."""
    try:
        if not (CACHE_FILE and _read_cache_json_safe and os.path.exists(CACHE_FILE)):
            return []
        st = os.stat(CACHE_FILE)
        key = (CACHE_FILE, st.st_mtime_ns, st.st_size)
        if _LIB['key'] != key:
            data = _read_cache_json_safe()
            _LIB['files'] = (data or {}).get('files') or []
            _LIB['key'] = key
        return _LIB['files']
    except Exception:
        return []

def _plate_columns(count):
    """Nombre de colonnes de la grille de plateaux (même règle que Bambu Studio)."""
    value = math.sqrt(count)
    rounded = round(value)
    return rounded + 1 if value > rounded else max(1, rounded)


def _plate_origin(index, count, bed_w, bed_d):
    cols = _plate_columns(count)
    row, col = divmod(index, cols)
    return col * bed_w * (1 + PLATE_GAP), -row * bed_d * (1 + PLATE_GAP)


def _safe_name(path):
    base = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r'[\x00-\x1f<>]', '', base).strip() or 'piece'


def _directed_edges(f):
    """Arêtes orientées (a→b, b→c, c→a) de chaque face, dans l'ordre des faces : deux tableaux (début, fin)."""
    return np.column_stack([f[:, 0], f[:, 1], f[:, 2]]).ravel(), np.column_stack([f[:, 1], f[:, 2], f[:, 0]]).ravel()


def _edge_counts(f):
    """(arêtes ouvertes, arêtes partagées par plus de 2 faces) d'un maillage, sans boucle Python."""
    f = np.asarray(f, dtype=np.int64).reshape(-1, 3)
    if len(f) == 0:
        return 0, 0
    a, b = _directed_edges(f)
    nv = int(f.max()) + 1
    _u, cnt = np.unique(np.minimum(a, b) * nv + np.maximum(a, b), return_counts=True)
    return int((cnt == 1).sum()), int((cnt > 2).sum())


def _open_edges_in_order(f):
    """Arêtes orientées sans arête inverse (bords ouverts), dans l'ordre de leur première apparition : tableaux (a, b)."""
    a, b = _directed_edges(f)
    nv = int(f.max()) + 1
    key = a * nv + b
    uk, first = np.unique(key, return_index=True)
    ua, ub = uk // nv, uk % nv
    rev = ub * nv + ua
    pos = np.minimum(np.searchsorted(uk, rev), len(uk) - 1)
    open_ = uk[pos] != rev
    order = np.argsort(first[open_], kind='stable')
    return ua[open_][order], ub[open_][order]


def _repair_core(vertices, faces, max_loops=4000):
    """Répare un maillage avant livraison : soude les sommets, retire les faces dégénérées ou en double, referme les trous
    (chaque bord ouvert est comblé par un éventail depuis son centre, dans le bon sens), oriente le volume vers l'extérieur.
    Renvoie (sommets, faces, {'filled': trous refermés, 'open': arêtes encore ouvertes, 'nonmanifold': arêtes partagées par > 2 faces})."""
    v = np.asarray(vertices, dtype=float)
    f = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    if len(f) == 0:
        return v, f, {'filled': 0, 'open': 0, 'nonmanifold': 0}
    uniq, inv = np.unique(np.round(v, 4), axis=0, return_inverse=True)
    f = np.asarray(inv).reshape(-1)[f]
    v = uniq
    f = f[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])]
    if len(f):
        _, first = np.unique(np.sort(f, axis=1), axis=0, return_index=True)
        f = f[np.sort(first)]
        area = np.linalg.norm(np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]]), axis=1)
        f = f[area > 1e-12]
    nxt = {}
    if len(f):
        oa, ob = _open_edges_in_order(f)
        for a, b in zip(oa.tolist(), ob.tolist()):
            nxt.setdefault(b, []).append(a)       # bord ouvert a→b : le comblement le parcourt dans le sens b→a
    new_v, new_f, filled = [], [], 0
    base = len(v)
    while nxt and filled < max_loops:
        start = next(iter(nxt))
        loop, cur = [start], start
        while True:
            outs = nxt.get(cur)
            if not outs:
                loop = None
                break
            nx = outs.pop()
            if not outs:
                del nxt[cur]
            if nx == start:
                break
            loop.append(nx)
            cur = nx
            if len(loop) > 200000:
                loop = None
                break
        if loop is None or len(loop) < 3:
            nxt.pop(start, None)
            continue
        if len(loop) == 3:
            new_f.append(loop)
        else:
            c = v[loop].mean(axis=0)
            ci = base + len(new_v)
            new_v.append(c)
            for i in range(len(loop)):
                new_f.append([ci, loop[i], loop[(i + 1) % len(loop)]])
        filled += 1
    if new_v:
        v = np.vstack([v, np.asarray(new_v)])
    if new_f:
        f = np.vstack([f, np.asarray(new_f, dtype=np.int64)])
    if len(f):
        tri = v[f]
        vol = float(np.einsum('ij,ij->', tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) / 6.0)
        if vol < 0:
            f = f[:, ::-1].copy()
    n_open, n_nonmanifold = _edge_counts(f)
    return v, f, {'filled': filled, 'open': n_open, 'nonmanifold': n_nonmanifold}


def _edge_stats(v, f):
    n_open, n_nonmanifold = _edge_counts(f)
    return {'open': n_open, 'nonmanifold': n_nonmanifold}


def _repair_mesh(vertices, faces, max_loops=4000):
    """Répare un maillage (voir _repair_core) puis, s'il reste des arêtes ouvertes ou partagées par plus de 2 faces (contours pincés
    de surfaces peintes), termine avec pymeshfix (livré avec Stellio) : le résultat est un volume fermé, orienté vers l'extérieur."""
    v, f, st = _repair_core(vertices, faces, max_loops)
    if (st['open'] or st['nonmanifold']) and len(f) >= 4:
        try:
            import pymeshfix
            mf = pymeshfix.MeshFix(np.ascontiguousarray(v, dtype=float), np.ascontiguousarray(f, dtype=np.int32))
            mf.repair(joincomp=False, remove_smallest_components=False)
            v2, f2 = np.asarray(mf.points, dtype=float), np.asarray(mf.faces, dtype=np.int64).reshape(-1, 3)
            if len(f2) >= 4:
                tri = v2[f2]
                if float(np.einsum('ij,ij->', tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) / 6.0) < 0:
                    f2 = f2[:, ::-1].copy()
                es = _edge_stats(v2, f2)
                if es['open'] + es['nonmanifold'] < st['open'] + st['nonmanifold']:
                    v, f = v2, f2
                    st = {'filled': st['filled'], 'open': es['open'], 'nonmanifold': es['nonmanifold']}
        except Exception as e:
            try:
                app_logger.info(f"[Découpe 3D] pymeshfix indisponible : {e}")
            except Exception:
                pass
    return v, f, st


def _components(faces):
    """Composantes connexes d'un maillage (faces reliées par un sommet commun) : liste de tableaux d'indices de faces."""
    f = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    n = int(f.max()) + 1 if len(f) else 0
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b, c in f.tolist():
        ra, rb, rc = find(a), find(b), find(c)
        if ra != rb:
            parent[rb] = ra
        if find(rc) != find(ra):
            parent[find(rc)] = find(ra)
    roots = np.array([find(int(x)) for x in f[:, 0]], dtype=np.int64) if len(f) else np.zeros(0, dtype=np.int64)
    out = []
    for r in np.unique(roots):
        out.append(np.nonzero(roots == r)[0])
    return out


def _pack(sizes, bed_w, gap=6.0):
    """Range des rectangles (largeur, profondeur) en rangées, sans chevauchement. Renvoie ([(x, y) coin bas-gauche], largeur, profondeur) ;
    l'ensemble est ensuite centré sur le plateau par l'appelant."""
    order = sorted(range(len(sizes)), key=lambda i: -sizes[i][1])
    limit = max(bed_w * 0.9, max((s[0] for s in sizes), default=0))
    pos = [None] * len(sizes)
    x = y = row_h = total_w = 0.0
    for i in order:
        w, d = sizes[i]
        if x > 0 and x + w > limit:
            x, y, row_h = 0.0, y + row_h + gap, 0.0
        pos[i] = (x, y)
        x += w + gap
        row_h = max(row_h, d)
        total_w = max(total_w, x - gap)
    return pos, total_w, y + row_h


def _rot_to_down(d):
    """Rotation envoyant le vecteur unitaire d vers -z."""
    d = np.asarray(d, dtype=float)
    d = d / (np.linalg.norm(d) or 1.0)
    t = np.array([0.0, 0.0, -1.0])
    c = float(np.dot(d, t))
    if c > 0.999999:
        return np.eye(3)
    if c < -0.999999:
        return np.diag([1.0, -1.0, -1.0])
    ax = np.cross(d, t)
    k = np.array([[0, -ax[2], ax[1]], [ax[2], 0, -ax[0]], [-ax[1], ax[0], 0]])
    return np.eye(3) + k + k @ k / (1.0 + c)


def _overhang_area(v, f, R):
    """Aire (mm²) des faces en surplomb (> 45°) une fois la pièce tournée par R et posée à z = 0 ; la face posée sur le plateau n'en fait pas partie."""
    w = v @ R.T
    z0 = w[:, 2].min()
    tri = w[f]
    nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ar = np.linalg.norm(nrm, axis=1) / 2.0
    nz = nrm[:, 2] / (2.0 * ar + 1e-12)
    low = tri[:, :, 2].max(axis=1) - z0 < 0.2
    return float(ar[(nz < -0.7071) & ~low].sum())


def _orient_for_print(v, f):
    """Pose la pièce sur sa meilleure face (plus grande face plane de l'enveloppe convexe) si cela réduit nettement les surplombs
    (donc les supports) ; sinon elle garde son orientation d'origine. Renvoie les sommets tournés."""
    _jc()
    try:
        from scipy.spatial import ConvexHull
        pts = v[np.unique(f)]
        hull = ConvexHull(pts[::max(1, len(pts) // 60000)])
        eq = hull.equations
        simp = hull.simplices
        tri = pts[::max(1, len(pts) // 60000)][simp]
        area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1) / 2.0
        cand, seen = [], []
        for i in np.argsort(-area):
            _jc()
            n = eq[i, :3]
            if any(np.dot(n, q) > 0.985 for q in seen):
                continue
            seen.append(n)
            cand.append(n)
            if len(cand) >= 8:
                break
        base = _overhang_area(v, f, np.eye(3))
        best, best_s = np.eye(3), base
        for n in cand:
            _jc()
            R = _rot_to_down(-n)
            sc = _overhang_area(v, f, R)
            if sc < best_s:
                best, best_s = R, sc
        if best_s < 0.7 * base:
            return v @ best.T
    except Exception:
        pass
    return v


def _solid(v, f, ids=None):
    """Manifold (manifold3d, livré avec Stellio) d'un maillage fermé ; None s'il n'est pas utilisable. `ids` : numéro d'origine de chaque face, conservé par les coupes."""
    from manifold3d import Manifold, Mesh
    try:
        kw = {} if ids is None else {'face_id': np.ascontiguousarray(ids, dtype=np.uint32)}
        m = Manifold(Mesh(vert_properties=np.ascontiguousarray(v, dtype=np.float32), tri_verts=np.ascontiguousarray(f, dtype=np.uint32), **kw))
    except Exception:
        return None
    return None if m.is_empty() else m


def _trim_pinched(v, f, rounds=3):
    """Retire seulement les faces qui touchent une arête partagée par plus de deux faces (contours pincés), puis referme les trous restants :
    bien moins destructif qu'une réparation globale, les griffes et pointes fines sont conservées."""
    f = np.asarray(f, dtype=np.int64).reshape(-1, 3)
    for _ in range(rounds):
        e = np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
        u, inv, cnt = np.unique(e, axis=0, return_inverse=True, return_counts=True)
        inv = np.asarray(inv).reshape(-1)
        bad = cnt[inv] > 2
        if not bad.any():
            break
        drop = np.zeros(len(f), dtype=bool)
        drop[np.nonzero(bad)[0] % len(f)] = True
        f = f[~drop]
    return _repair_core(v, f)


def _solid_by_parts(v, f):
    """Volume d'un modèle fait de plusieurs coques qui se recoupent (pièces de couleur d'un 3MF multicolore) : chaque coque est réparée et
    fermée seule, puis toutes sont réunies ; les coques irréparables sont ignorées. None si aucune n'est exploitable."""
    from manifold3d import Manifold
    f = np.asarray(f, dtype=np.int64).reshape(-1, 3)
    comps = _components(f)
    if len(comps) < 2:
        return None
    parts = []
    for idx in comps:
        _jc()
        sub = f[idx]
        used = np.unique(sub)
        remap = np.zeros(int(used.max()) + 1, dtype=np.int64)
        remap[used] = np.arange(len(used))
        vv, ff = v[used], remap[sub]
        vv, ff, _st = _repair_core(vv, ff)
        ids = idx if len(ff) == len(sub) else None
        m = _solid(vv, ff, ids)
        if m is None and (_st['open'] or _st['nonmanifold']):
            tv, tf, _t = _trim_pinched(vv, ff)
            m = _solid(tv, tf)
            if m is None:
                vv, ff, _st = _repair_mesh(vv, ff)
                m = _solid(vv, ff)
        if m is not None and m.volume() > 1e-6:
            parts.append(m)
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    try:
        from manifold3d import OpType
        return Manifold.batch_boolean(parts, OpType.Add)
    except Exception:
        out = parts[0]
        for p in parts[1:]:
            out = out + p
        return out


def _unsolid(m):
    mesh = m.to_mesh()
    return np.array(mesh.vert_properties[:, :3], dtype=float), np.array(mesh.tri_verts, dtype=np.int64)


def _unsolid_ids(m):
    mesh = m.to_mesh()
    fid = getattr(mesh, 'face_id', None)
    return (np.array(mesh.vert_properties[:, :3], dtype=float), np.array(mesh.tri_verts, dtype=np.int64),
            None if fid is None or len(fid) != len(mesh.tri_verts) else np.asarray(fid, dtype=np.int64))


def _piece_rgb(src, piece, v, f):
    """Couleur de chaque face d'une pièce : celle de sa face d'origine (suivie par la coupe) quand elle est certaine, sinon celle de la face voisine la plus proche."""
    from scipy.spatial import cKDTree
    pv, pf, fid = _unsolid_ids(piece)
    if fid is None:
        return _transfer_rgb(src, pv, pf)
    base = _transfer_rgb(src, v, f)
    ok = fid < len(f)
    if not ok.any():
        return _transfer_rgb(src, pv, pf)
    oc = pv[pf].mean(axis=1)
    st = v[f[np.where(ok, fid, 0)]]
    sc = st.mean(axis=1)
    nrm = np.cross(st[:, 1] - st[:, 0], st[:, 2] - st[:, 0])
    nrm /= np.linalg.norm(nrm, axis=1, keepdims=True) + 1e-12
    edge = np.maximum(np.linalg.norm(st[:, 1] - st[:, 0], axis=1), np.maximum(np.linalg.norm(st[:, 2] - st[:, 1], axis=1), np.linalg.norm(st[:, 0] - st[:, 2], axis=1)))
    good = ok & (np.linalg.norm(oc - sc, axis=1) <= edge * 1.05 + 1e-3) & (np.abs(np.einsum('ij,ij->i', oc - sc, nrm)) <= 0.02)
    rgb = base[np.where(good, fid, 0)].copy()
    if not good.any():
        return _transfer_rgb(src, pv, pf)
    if (~good).any():
        done = _spread_rgb(pf, good, rgb)
        if not done.all():
            _d, near = cKDTree(oc[done]).query(oc[~done])
            rgb[~done] = rgb[np.nonzero(done)[0][near]]
    return rgb


def _spread_rgb(pf, known, rgb, max_rounds=20000):
    """Étend les couleurs connues aux faces voisines (par arêtes communes) : les faces de coupe prennent la couleur de la surface qui les borde.
    Modifie `rgb` sur place et renvoie le masque des faces coloriées."""
    n = len(pf)
    e = np.sort(np.concatenate([pf[:, [0, 1]], pf[:, [1, 2]], pf[:, [2, 0]]]), axis=1)
    fid = np.tile(np.arange(n), 3)
    order = np.lexsort((e[:, 1], e[:, 0]))
    e, fid = e[order], fid[order]
    same = (e[1:] == e[:-1]).all(axis=1)
    a, b = fid[:-1][same], fid[1:][same]
    src_f = np.concatenate([a, b])
    dst_f = np.concatenate([b, a])
    done = known.copy()
    for _ in range(max_rounds):
        sel = done[src_f] & ~done[dst_f]
        if not sel.any():
            break
        d, s_ = dst_f[sel], src_f[sel]
        rgb[d] = rgb[s_]
        done[d] = True
    return done


def _frame(e1, e2, n):
    """Repère droit (colonnes e1', e2', n) dont l'axe z est n et dont x suit au mieux e1 : le tenon carré s'aligne sur le contact."""
    n = n / (np.linalg.norm(n) or 1.0)
    x = e1 - n * float(np.dot(e1, n))
    if np.linalg.norm(x) < 1e-9:
        x = e2 - n * float(np.dot(e2, n))
    x = x / (np.linalg.norm(x) or 1.0)
    y = np.cross(n, x)
    return np.column_stack([x, y, n])


def _place(m, r, c):
    mat = np.zeros((3, 4))
    mat[:, :3] = r
    mat[:, 3] = c
    return m.transform(mat)


def _rot_down(d):
    """Matrice de rotation qui amène le vecteur d sur -Z (la face de coupe vers le plateau)."""
    a = np.asarray(d, dtype=float); a = a / (np.linalg.norm(a) or 1.0)
    b = np.array([0.0, 0.0, -1.0])
    c = float(a @ b)
    if c > 1 - 1e-9:
        return np.eye(3)
    if c < -1 + 1e-9:
        return np.diag([1.0, -1.0, -1.0])
    v = np.cross(a, b)
    k = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + k + k @ k / (1 + c)


def _paint_code(state):
    if state < 3:
        return '%X' % (state << 2)
    return '%XC' % (state - 3)


def _face_palette(plates, max_colors=16):
    """Palette de filaments commune à tous les objets peints : les couleurs les plus étendues, les autres ramenées à la plus proche."""
    cols, counts = [], []
    for pieces in plates:
        for piece in pieces:
            fr = piece.get('frgb')
            if fr is None or piece.get('rgb') is not None:
                continue
            u, c = np.unique(np.asarray(fr, dtype=np.int64), axis=0, return_counts=True)
            cols.append(u)
            counts.append(c)
    if not cols:
        return None
    allc = np.vstack(cols)
    allw = np.concatenate(counts)
    u, inv = np.unique(allc, axis=0, return_inverse=True)
    w = np.bincount(inv.reshape(-1), weights=allw)
    order = np.argsort(-w)
    pal = u[order[:max_colors]]
    return [tuple(int(x) for x in c) for c in pal]


def _face_states(frgb, palette):
    pal = np.asarray(palette, dtype=np.int64)
    fr = np.asarray(frgb, dtype=np.int64)
    d = ((fr[:, None, :] - pal[None, :, :]) ** 2).sum(axis=2)
    return d.argmin(axis=1) + 1


def _heights(v, f):
    """Hauteur minimale (mm) de chaque triangle : double de la surface divisé par le plus grand côté."""
    tri = v[f]
    e0, e1, e2 = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 1], tri[:, 0] - tri[:, 2]
    area2 = np.linalg.norm(np.cross(e0, -e2), axis=1)
    le = np.maximum.reduce([np.linalg.norm(e0, axis=1), np.linalg.norm(e1, axis=1), np.linalg.norm(e2, axis=1)])
    return area2 / np.maximum(le, 1e-12)


def _fix_slivers(v, f, fr=None, tol=1e-5, short=1e-4, rounds=8):
    """Supprime les triangles quasi plats d'un volume fermé sans ouvrir de trou : les aiguilles (un côté minuscule) sont résorbées en fusionnant
    ce côté, les triangles aplatis (un sommet posé sur le côté opposé) par bascule de l'arête commune avec le voisin. Le maillage reste fermé
    (contrôlé à chaque tour) et les couleurs de face suivent. Renvoie (sommets, faces, couleurs)."""
    v = np.asarray(v, dtype=float)
    f = np.asarray(f, dtype=np.int64).reshape(-1, 3).copy()
    fr = None if fr is None else np.asarray(fr).copy()
    for _ in range(rounds):
        bad = np.nonzero(_heights(v, f) < tol)[0]
        if not len(bad):
            break
        base = sum(_edge_counts(f))
        snap = (f.copy(), None if fr is None else fr.copy())
        emap = {}
        for t, (a, b, c) in enumerate(f.tolist()):
            emap[(a, b)] = t
            emap[(b, c)] = t
            emap[(c, a)] = t
        touched, merged, remap = set(), set(), {}
        for t in bad.tolist():
            if t in touched:
                continue
            tri = f[t].tolist()
            P = v[tri]
            L = [float(np.linalg.norm(P[1] - P[0])), float(np.linalg.norm(P[2] - P[1])), float(np.linalg.norm(P[0] - P[2]))]
            k = int(np.argmin(L))
            if L[k] < short:
                u, w = tri[k], tri[(k + 1) % 3]
                if u not in merged and w not in merged:
                    remap[w] = u
                    merged.update((u, w))
                continue
            j = int(np.argmax(L))
            p, q, r = tri[j], tri[(j + 1) % 3], tri[(j + 2) % 3]
            n = emap.get((q, p))
            if n is None or n in touched:
                continue
            rest = [x for x in f[n].tolist() if x != p and x != q]
            if len(rest) != 1:
                continue
            s = rest[0]
            if (r, s) in emap or (s, r) in emap:
                continue
            f[t] = (r, p, s)
            f[n] = (s, q, r)
            if fr is not None:
                fr[t] = fr[n]
            touched.update((t, n))
        if touched and sum(_edge_counts(f)) > base:
            f, fr = snap
            break
        if remap:
            rm = np.arange(len(v))
            for w, u in remap.items():
                rm[w] = u
            g = rm[f]
            ok = (g[:, 0] != g[:, 1]) & (g[:, 1] != g[:, 2]) & (g[:, 0] != g[:, 2])
            g = g[ok]
            if sum(_edge_counts(g)) <= base:
                f = g
                if fr is not None:
                    fr = fr[ok]
        if not touched and not remap:
            break
    return v, f, fr


def _clean_mesh(v, f, fr=None):
    """Prépare un maillage à l'écriture : résorbe les triangles quasi plats sans ouvrir de trou (un slicer plante ou signale « non-manifold » si
    on les supprime ou s'ils sont dégénérés), puis retire les sommets inutilisés. Renvoie (sommets, faces, couleurs de face)."""
    v, f, fr = _fix_slivers(v, f, fr)
    used = np.unique(f)
    remap = np.zeros(len(v), dtype=np.int64)
    remap[used] = np.arange(len(used))
    return v[used], remap[f], fr


def build_3mf(plates, bed_w, bed_d, out_path, plate_names=None, printer=None):
    """Écrit le 3MF. `plates` = liste de plateaux ; chaque plateau = liste de dict
    {name, vertices (Nx3, centrés en XY, z ≥ 0), faces (Mx3), cx, cy (centre dans le plateau, mm)}."""
    _jc()
    count = len(plates)
    objects_xml, build_xml, config_objects, config_plates, materials_xml = [], [], [], [], []
    obj_id = 0
    filaments = []   # couleurs distinctes, dans l'ordre : le n° de filament d'un objet = sa position ici (1, 2, 3…)
    for pieces in plates:
        _jc()
        for piece in pieces:
            _jc()
            if piece.get('rgb') is not None and tuple(int(x) for x in piece['rgb']) not in filaments:
                filaments.append(tuple(int(x) for x in piece['rgb']))
    palette = _face_palette(plates)
    if palette and not filaments:
        filaments = list(palette)
    else:
        palette = None
    for p_idx, pieces in enumerate(plates):
        _jc()
        ox, oy = _plate_origin(p_idx, count, bed_w, bed_d)
        instances = []
        for piece in pieces:
            _jc()
            obj_id += 1
            v = piece['vertices']
            f = piece['faces']
            if piece.get('frgb') is not None and len(piece['frgb']) == len(f):
                v, f, piece_fr = _clean_mesh(v, f, piece['frgb'])
                piece = dict(piece, frgb=piece_fr)
            else:
                v, f, _x = _clean_mesh(v, f)
            verts = ''.join(f'<vertex x="{x:.6f}" y="{y:.6f}" z="{z:.6f}"/>' for x, y, z in np.asarray(v, dtype=float).tolist())      # .tolist() : formater des float/int Python est bien plus rapide que des scalaires numpy
            if palette and piece.get('frgb') is not None and piece.get('rgb') is None and len(piece['frgb']) == len(f):
                states = _face_states(piece['frgb'], palette).tolist()
                tris = '\n'.join((f'<triangle v1="{a}" v2="{b}" v3="{c}" paint_color="{_paint_code(s)}"/>' if s >= 2 else f'<triangle v1="{a}" v2="{b}" v3="{c}"/>')
                                  for (a, b, c), s in zip(np.asarray(f, dtype=np.int64).tolist(), states))
            else:
                tris = '\n'.join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in np.asarray(f, dtype=np.int64).tolist())
            name = quoteattr(piece['name'])
            pid = ''
            if piece.get('rgb') is not None:     # couleur de la pièce (séparation par couleur) : matière de base 3MF, lue aussi par Stellio
                mat_id = 100000 + obj_id
                r, g_, b_ = (int(x) for x in piece['rgb'])
                materials_xml.append(f'<basematerials id="{mat_id}"><base name="{r:02X}{g_:02X}{b_:02X}" displaycolor="#{r:02X}{g_:02X}{b_:02X}FF"/></basematerials>')
                pid = f' pid="{mat_id}" pindex="0"'
            objects_xml.append(f'<object id="{obj_id}" name={name}{pid} type="model"><mesh><vertices>{verts}</vertices>'
                               f'<triangles>{tris}</triangles></mesh></object>')
            tx, ty = ox + piece['cx'], oy + piece['cy']
            build_xml.append(f'<item objectid="{obj_id}" transform="1 0 0 0 1 0 0 0 1 {tx:.4f} {ty:.4f} 0" printable="1"/>')
            ext = '<metadata key="extruder" value="1"/>' if palette else ''
            if piece.get('rgb') is not None:
                ext = f'<metadata key="extruder" value="{filaments.index(tuple(int(x) for x in piece["rgb"])) + 1}"/>'
            config_objects.append(f'<object id="{obj_id}"><metadata key="name" value={name}/>{ext}</object>')
            instances.append(f'<model_instance><metadata key="object_id" value="{obj_id}"/>'
                             f'<metadata key="instance_id" value="0"/><metadata key="identify_id" value="{obj_id}"/></model_instance>')
        config_plates.append(f'<plate><metadata key="plater_id" value="{p_idx + 1}"/>'
                             f'<metadata key="plater_name" value={quoteattr((plate_names[p_idx] if plate_names and p_idx < len(plate_names) else "") or "")}/><metadata key="locked" value="false"/>'
                             + ''.join(instances) + '</plate>')
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n'
             '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
             'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" requiredextensions="">\n'
             '<metadata name="Application">Stellio</metadata>\n<metadata name="BambuStudio:3mfVersion">1</metadata>\n'
             '<resources>' + ''.join(materials_xml) + ''.join(objects_xml) + '</resources>\n<build>' + ''.join(build_xml) + '</build>\n</model>')
    config = '<?xml version="1.0" encoding="UTF-8"?>\n<config>' + ''.join(config_objects) + ''.join(config_plates) + '</config>'
    content_types = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
                     '<Default Extension="config" ContentType="text/xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    project = None
    if filaments or printer:
        import json
        w, d = int(round(bed_w)), int(round(bed_d))
        proj = {'from': 'project'}
        proj.update(printer or {})
        if filaments:
            old_types = proj.get('filament_type') if isinstance(proj.get('filament_type'), list) else []
            _fit_filament_arrays(proj, len(filaments))
            proj['filament_colour'] = ['#%02X%02X%02X' % c for c in filaments]
            proj['filament_type'] = [(old_types[k] if k < len(old_types) else (old_types[-1] if old_types else 'PLA')) for k in range(len(filaments))]
        proj['printable_area'] = ['0x0', f'{w}x0', f'{w}x{d}', f'0x{d}']
        project = json.dumps(proj, indent=2)
    with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', content_types)
        zf.writestr('_rels/.rels', rels)
        zf.writestr('3D/3dmodel.model', model)
        zf.writestr('Metadata/model_settings.config', config)
        if project:
            zf.writestr('Metadata/project_settings.config', project)
    return obj_id


def _is_unc(path):
    return path.startswith('//') or path.startswith('\\\\')


def _unc(path):
    return path.replace('\\', '/')


def _clean_filename(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', (name or '').strip()).strip('. ')
    if name.lower().endswith('.3mf'):
        name = name[:-4].rstrip('. ')
    return name[:120]


def _dest_dir(paths, source_id, sub_rel):
    """Dossier de sortie : source + sous-dossier choisis dans la fenêtre ; sinon dossier du premier fichier
    (si on peut y écrire) ; sinon dossier de données de Stellio. Les dossiers réseau (SMB) sont acceptés.
    Lève ValueError si le choix est invalide."""
    folder = None
    if source_id:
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
    if not folder:
        first = paths[0]
        if _is_unc(first):
            folder = _unc(first).rsplit('/', 1)[0]
        else:
            folder = os.path.dirname(first)
            if not (folder and os.path.isdir(folder) and os.access(folder, os.W_OK)):
                folder = os.path.join(DATA_DIR, 'nesting_output')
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


def api_mesh_cut_folders():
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
        app_logger.warning(f"[Découpe 3D] dossiers illisibles : {e}")
        return jsonify({"error": "Dossier illisible"}), 400


def api_mesh_cut_mkdir():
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
        app_logger.warning(f"[Découpe 3D] création de dossier impossible : {e}")
        return jsonify({"error": "Création du dossier impossible"}), 400


def _out_path(folder, name, count):
    base = _clean_filename(name) or f'fusion_{count}_pieces'
    unc = _is_unc(folder)
    kw = (_smb_kwargs_for_path(session['user_id'], folder) or {}) if unc else {}
    join = (lambda n: _unc(folder).rstrip('/') + '/' + n) if unc else (lambda n: os.path.join(folder, n))
    exists = (lambda p: smbclient.path.exists(p, **kw)) if unc else os.path.exists
    candidate = join(base + '.3mf')
    n = 2
    while exists(candidate):
        candidate = join(f'{base}_{n}.3mf')
        n += 1
    return candidate


_FILAMENT_KEY_PREFIXES = ('filament_', 'nozzle_temperature', 'hot_plate_temp', 'cool_plate_temp', 'eng_plate_temp', 'textured_plate_temp', 'fan_', 'overhang_fan', 'close_fan', 'full_fan', 'slow_down', 'reduce_fan', 'additional_cooling', 'enable_pressure', 'pressure_advance', 'temperature_vitrification', 'required_nozzle', 'supertack', 'volumetric_speed', 'idle_temperature', 'chamber_temp', 'dont_slow', 'during_print', 'complete_print', 'activate_air', 'default_filament')


def _read_project_settings(path, user_id):
    try:
        if os.path.splitext(path)[1].lower() != '.3mf':
            return {}
        source = path
        if _is_unc(path):
            kw = _smb_kwargs_for_path(user_id, path)
            if kw is None:
                return {}
            with smbclient.open_file(_unc(path), mode='rb', share_access='r', **kw) as fh:
                source = io.BytesIO(fh.read())
        with zipfile.ZipFile(source) as zf:
            name = next((n for n in zf.namelist() if n.lower().endswith('project_settings.config')), None)
            if not name:
                return {}
            data = json.loads(zf.read(name).decode('utf-8', 'ignore'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _source_printer(path, template=None):
    """Configuration complète (imprimante, procédé, filament) à reporter dans le fichier découpé : celle du 3MF modèle choisi,
    sinon celle du 3MF d'origine ; {} si aucune n'existe."""
    user_id = session['user_id']
    if isinstance(template, str) and template.strip():
        template = template.strip()
        if not template.lower().endswith('.3mf') or not _is_path_within_sources(template, user_id):
            raise ValueError("Le 3MF modèle n'appartient à aucune source configurée")
        cfg = _read_project_settings(template, user_id)
        if not cfg:
            raise ValueError("Le 3MF modèle ne contient aucun réglage lisible")
        return cfg
    return _read_project_settings(path, user_id)


def _fit_filament_arrays(proj, count):
    old = proj.get('filament_colour')
    old_n = len(old) if isinstance(old, list) else 0
    if old_n < 1 or old_n == count:
        return
    for key, val in list(proj.items()):
        if isinstance(val, list) and len(val) == old_n and key.startswith(_FILAMENT_KEY_PREFIXES):
            proj[key] = (val + [val[-1]] * count)[:count]


def _write_output(plates, bed_w, bed_d, out_path, plate_names=None, printer=None):
    if not _is_unc(out_path):
        build_3mf(plates, bed_w, bed_d, out_path, plate_names, printer)
        return
    kw = _smb_kwargs_for_path(session['user_id'], out_path)
    if kw is None:
        raise ValueError("Source réseau introuvable pour ce dossier")
    buf = io.BytesIO()
    build_3mf(plates, bed_w, bed_d, buf, plate_names, printer)
    with smbclient.open_file(out_path, mode='wb', **kw) as fh:
        fh.write(buf.getvalue())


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


def api_mesh_cut_browse():
    """Ouvre l'explorateur de fichiers de Stellio (application de bureau) pour choisir le dossier d'enregistrement.
    Le dossier doit se trouver dans une source de la bibliothèque : on renvoie la source et le sous-dossier correspondants."""
    try:
        import webview
        dlg = _wv_dialog(webview, 'FOLDER') if _wv_dialog else webview.FOLDER_DIALOG
        result = webview.windows[0].create_file_dialog(dlg)
    except (ImportError, IndexError, AttributeError):
        return jsonify({"error": "L'explorateur n'est disponible que dans l'application de bureau", "code": "no_picker"}), 501
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] explorateur : {e}")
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


# ── Découpe 3D : plans de coupe, connecteurs, pièces à plat, guide d'assemblage ──

AXES = {'x': 0, 'y': 1, 'z': 2}
MAX_CUTS = 12
MAX_PIECES = 80
_JOINTS = ('peg', 'dowel', 'magnet')       # tenon solidaire (mâle/femelle) · tige libre (femelle/femelle) · logement d'aimant
_SHAPES = ('round', 'square', 'cross')
_TXT = {
    'fr': {'guide': "Guide d'assemblage", 'pieces': 'pièces', 'cuts': 'Coupes', 'conns': 'Connecteurs', 'steps': "Ordre de montage", 'piece': 'Pièce',
           'dowel': 'Tige', 'join': 'Assembler la pièce {a} avec la pièce {b}', 'start': 'Départ : pièce {a}', 'size': 'Dimensions', 'with': 'Se joint à',
           'peg': 'tenon', 'hole': 'logement', 'magnet': 'aimant', 'dowels': 'tiges libres à imprimer : {n}', 'model': 'Modèle', 'view': 'Vue éclatée'},
    'en': {'guide': 'Assembly guide', 'pieces': 'pieces', 'cuts': 'Cuts', 'conns': 'Connectors', 'steps': 'Assembly order', 'piece': 'Piece',
           'dowel': 'Dowel', 'join': 'Join piece {a} to piece {b}', 'start': 'Start with piece {a}', 'size': 'Size', 'with': 'Joins',
           'peg': 'peg', 'hole': 'socket', 'magnet': 'magnet', 'dowels': 'loose dowels to print: {n}', 'model': 'Model', 'view': 'Exploded view'},
}


_BUDGET_CACHE = {}
_REDUCED = {}
_INFO = {}


def _jp(done, total, key, *args):
    """Progression de la tâche en cours : étape `done` sur `total`, message `clé|valeur|…` traduit par la page. Sans effet hors tâche ; relaie l'annulation."""
    try:
        from modules import job_manager as _jm
        ctx = getattr(getattr(_jm, '_TL', None), 'ctx', None)
        if ctx is not None:
            ctx.progress(done, total, '|'.join([key] + [str(a) for a in args]))
    except Exception as e:
        if e.__class__.__name__ == 'Cancelled':
            raise


def _available_ram():
    try:
        import psutil
        return int(psutil.virtual_memory().available)
    except Exception:
        pass
    try:
        with open('/proc/meminfo', encoding='ascii') as fh:
            for line in fh:
                if line.startswith('MemAvailable:'):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return None


def _face_budget():
    """Nombre maximal de faces traité en pleine résolution sur CETTE machine : environ 400 000 faces par Go de mémoire libre, plafonné à
    1 000 000 (4 cœurs physiques ou moins, comme un Raspberry Pi) ou 2 000 000 ; imposable avec STELLIO_PLUGIN_MAX_FACES."""
    raw = str(os.environ.get('STELLIO_PLUGIN_MAX_FACES') or '').strip()
    if raw.isdigit() and int(raw) >= 50000:
        return int(raw)
    hit = _BUDGET_CACHE.get('v')
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    cores = None
    try:
        import psutil
        cores = psutil.cpu_count(logical=False)
    except Exception:
        pass
    cores = cores or os.cpu_count() or 2
    cap = 1000000 if cores <= 4 else 2000000
    ram = _available_ram()
    n = cap // 2 if ram is None else int(ram / 1e9 * 400000)
    n = int(max(150000, min(cap, n)) // 10000 * 10000)
    _BUDGET_CACHE['v'] = (time.time(), n)
    return n


def _reduce_to_budget(path, v, f):
    """(sommets, faces) ramenés au budget de la machine ; l'information (maximum, faces d'origine, faces gardées) reste dans `_INFO[chemin]`."""
    limit = _face_budget()
    orig = int(len(f))
    if len(_INFO) > 40:
        _INFO.clear()
    _INFO[path] = {'max': limit, 'original': orig, 'kept': orig}
    if orig <= limit:
        return v, f
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size, limit)
    except OSError:
        key = (path, 0, 0, limit)
    hit = _REDUCED.get('k')
    if hit and hit[0] == key:
        _INFO[path] = dict(hit[3])
        return hit[1], hit[2]
    _jp(2, 4, 'reduce', orig, limit)
    try:
        import fast_simplification
        nv, nf = fast_simplification.simplify(np.ascontiguousarray(v, dtype=np.float32), np.ascontiguousarray(f, dtype=np.int32), target_count=limit)
        nv, nf = np.asarray(nv, dtype=float), np.asarray(nf, dtype=np.int64)
        if len(nf) < 200:
            raise ValueError('vide')
    except Exception:
        raise ValueError(f"Modèle trop détaillé pour cette machine ({orig} faces, maximum {limit}) et la simplification est indisponible : réduisez-le d'abord")
    info = {'max': limit, 'original': orig, 'kept': int(len(nf))}
    _INFO[path] = dict(info)
    _REDUCED['k'] = (key, nv, nf, info)
    return nv, nf


def _budget_info(path):
    return dict(_INFO.get(path) or {})


def _load_mesh(path):
    _jp(1, 4, 'read')
    v, f = _load_mesh_raw(path)
    v, f = _reduce_to_budget(path, v, f)
    return v, f


def _load_mesh_raw(path):
    """Maillage (sommets, faces) d'un 3MF (tous les plateaux) ou d'un STL, de la bibliothèque. Lève ValueError si illisible."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in ('.3mf', '.stl'):
        raise ValueError("Seuls les fichiers 3MF et STL sont pris en charge")
    source = path
    if _is_unc(path):
        kw = _smb_kwargs_for_path(session['user_id'], path)
        if kw is None:
            raise ValueError("Source réseau introuvable pour ce fichier")
        with smbclient.open_file(_unc(path), mode='rb', share_access='r', **kw) as fh:
            source = fh.read()
    if ext == '.3mf':
        if _resolve_3mf_plate_mesh is None:
            raise ValueError("Lecture 3MF indisponible")
        mesh = _resolve_3mf_plate_mesh(source, None, True, None)
    else:
        import trimesh
        mesh = trimesh.load(io.BytesIO(source) if isinstance(source, bytes) else source, file_type='stl', force='mesh')
    if mesh is None or len(getattr(mesh, 'faces', [])) == 0:
        raise ValueError("Maillage vide ou illisible")
    return np.array(mesh.vertices, dtype=float), np.array(mesh.faces, dtype=np.int64)


_RGB_CACHE = OrderedDict()


def _source_rgb(path):
    """Couleurs du 3MF d'origine : (centres des faces dans le repère du modèle recalé, couleur RVB de chaque face) ou None s'il n'y a pas au moins deux couleurs."""
    if os.path.splitext(path)[1].lower() != '.3mf' or _resolve_3mf_plate_mesh is None:
        return None
    try:
        key = (path, os.path.getmtime(path) if not _is_unc(path) else 0)
    except OSError:
        key = (path, 0)
    if key in _RGB_CACHE:
        return _RGB_CACHE[key]
    res = None
    try:
        source = path
        if _is_unc(path):
            kw = _smb_kwargs_for_path(session['user_id'], path)
            if kw is None:
                return None
            with smbclient.open_file(_unc(path), mode='rb', share_access='r', **kw) as fh:
                source = fh.read()
        mesh = _resolve_3mf_plate_mesh(source, None, True, None)
        rgb = mesh.metadata.get('stellio_face_rgb') if hasattr(mesh, 'metadata') else None
        if rgb is not None and len(rgb) == len(mesh.faces) and len(mesh.faces):
            rgb = np.asarray(rgb, dtype=np.uint8).reshape(-1, 3)
            if len(np.unique(rgb, axis=0)) >= 2:
                v = np.asarray(mesh.vertices, dtype=float)
                f = np.asarray(mesh.faces, dtype=np.int64)
                lo = v[np.unique(f)].min(axis=0)
                res = ((v[f].mean(axis=1) - lo), rgb)
                tri0 = v[f]
                fn0 = np.cross(tri0[:, 1] - tri0[:, 0], tri0[:, 2] - tri0[:, 0])
                fn0 /= np.maximum(np.linalg.norm(fn0, axis=1, keepdims=True), 1e-12)
                _RGB_NORMALS.clear()
                _RGB_NORMALS[id(res[0])] = (res[0], fn0.astype(np.float32))
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] couleurs du 3MF illisibles : {e}")
        res = None
    _RGB_CACHE[key] = res
    while len(_RGB_CACHE) > 4:
        _RGB_CACHE.popitem(last=False)
    return res


def _transfer_rgb(src, v, f):
    """Couleur de chaque face d'une pièce : celle de la face d'origine la plus proche (les faces de coupe prennent la couleur voisine)."""
    from scipy.spatial import cKDTree
    cen, rgb = src
    pc = np.asarray(v, dtype=float)[np.asarray(f, dtype=np.int64)].mean(axis=1)
    _d, idx = cKDTree(cen).query(pc)
    return rgb[idx]


_RGB_SCALE = {}
_RGB_NORMALS = {}


def _rgb_despeckle(f, best):
    """Efface les faces isolées : une face dont au moins trois voisines ont une autre couleur prend la couleur majoritaire de ses voisines."""
    if len(f) <= 8:
        return best
    pa, pb, _va, _vb = _zone_edge_pairs(f)
    for _ in range(2):
        vote = np.zeros(len(f), dtype=np.int64)
        diff = best[pa] != best[pb]
        np.add.at(vote, pa[diff], 1)
        np.add.at(vote, pb[diff], 1)
        nb = np.zeros(len(f), dtype=np.int64)
        np.add.at(nb, pa, 1)
        np.add.at(nb, pb, 1)
        iso = (nb >= 3) & (vote >= 3)
        if not iso.any():
            break
        ref = best.copy()
        nbr = {}
        sel = iso[pa] | iso[pb]
        for x, y in zip(pa[sel].tolist(), pb[sel].tolist()):
            if iso[x]:
                nbr.setdefault(x, []).append(int(best[y]))
            if iso[y]:
                nbr.setdefault(y, []).append(int(best[x]))
        for t, lst in nbr.items():
            vals, cnt = np.unique(lst, return_counts=True)
            ref[t] = int(vals[int(np.argmax(cnt))])
        best = ref
    return best


def _rgb_open_near_cut(f, best, cutf, cen, width=2.0, reach_mm=3.0):
    """Efface les liserés de couleur étroits qui longent une coupe : une bande de moins de `width` mm de large, à moins de `reach_mm` d'une face de coupe, prend la couleur de ses voisines."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra
    n = len(f)
    if n <= 8 or not cutf.any():
        return best
    pa, pb, _va, _vb = _zone_edge_pairs(f)
    w = np.linalg.norm(cen[pa] - cen[pb], axis=1) + 1e-9
    a2 = np.concatenate([pa, pb])
    b2 = np.concatenate([pb, pa])
    w2 = np.concatenate([w, w])
    diff = best[a2] != best[b2]
    border = np.bincount(a2, weights=diff.astype(np.float64), minlength=n) > 0
    if not border.any():
        return best
    half = width / 2.0
    keep = ~diff
    gs = coo_matrix((w2[keep], (a2[keep], b2[keep])), shape=(n, n)).tocsr()
    depth = dijkstra(gs, directed=False, indices=np.nonzero(border)[0], min_only=True, limit=half * 1.02)
    core = ~(depth <= half * 1.02)
    if not core.any():
        return best
    near = dijkstra(gs, directed=False, indices=np.nonzero(core)[0], min_only=True, limit=half * 1.3)
    rec = near <= half * 1.3
    ga = coo_matrix((w2, (a2, b2)), shape=(n, n)).tocsr()
    zdist = dijkstra(ga, directed=False, indices=np.nonzero(cutf)[0], min_only=True, limit=reach_mm)
    thin = ~rec & (zdist <= reach_mm)
    if not thin.any():
        return best
    out = best.copy()
    ok = rec.copy()
    for _ in range(80):
        sel = thin & ~ok
        if not sel.any():
            break
        m = sel[a2] & ok[b2]
        if not m.any():
            break
        out[a2[m]] = out[b2[m]]
        ok[a2[m]] = True
    return out


def _transfer_rgb_piece(src, v, f):
    """Couleur des faces d'une pièce : la surface d'origine garde sa couleur (vote des faces d'origine voisines de même orientation, taches isolées effacées), les faces de coupe prennent la couleur dominante de la pièce."""
    from scipy.spatial import cKDTree
    cen, rgb = src
    key = id(cen)
    hit = _RGB_SCALE.get(key)
    if hit is None or hit[0] is not cen:
        tree = cKDTree(cen)
        probe = cen if len(cen) <= 60000 else cen[np.random.default_rng(0).choice(len(cen), 60000, replace=False)]
        _RGB_SCALE.clear()
        hit = (cen, tree, float(np.median(tree.query(probe, k=2)[0][:, 1])))
        _RGB_SCALE[key] = hit
    _c, tree, spacing = hit
    nn = _RGB_NORMALS.get(key)
    v = np.asarray(v, dtype=float)
    f = np.asarray(f, dtype=np.int64)
    tri = v[f]
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(cr, axis=1)
    pc = tri.mean(axis=1)
    kq = 6 if nn is not None and nn[0] is cen else 1
    d, idx = tree.query(pc, k=kq)
    if kq == 1:
        d, idx = d[:, None], idx[:, None]
    pn = cr / np.maximum(area, 1e-12)[:, None]
    w = 1.0 / (d + 0.25 * spacing)
    if kq > 1:
        agree = np.clip(np.einsum('nkj,nj->nk', nn[1][idx], pn), 0.0, 1.0) ** 3
        w = w * agree
        dead = w.sum(axis=1) <= 1e-12
        w[dead, 0] = 1.0
    code_all = rgb[idx].astype(np.int64)
    code_all = code_all[..., 0] * 65536 + code_all[..., 1] * 256 + code_all[..., 2]
    best = code_all[:, 0].copy()
    if kq > 1:
        score = np.zeros(len(f))
        for c in range(kq):
            same = (code_all == code_all[:, [c]])
            sc = (w * same).sum(axis=1)
            take = sc > score
            best[take] = code_all[take, c]
            score[take] = sc[take]
    surf = d[:, 0] <= 1.6 * spacing + 1e-3
    best = _rgb_despeckle(f, best)
    if surf.any() and not surf.all():
        u, inv = np.unique(best[surf], return_inverse=True)
        dom = int(u[int(np.argmax(np.bincount(inv, weights=area[surf])))])
        best = best.copy()
        best[~surf] = dom
        best = _rgb_open_near_cut(f, best, ~surf, pc)
    return np.stack([best // 65536, (best // 256) % 256, best % 256], axis=1).astype(np.uint8)


def _bb(m):
    return np.asarray(m.bounding_box(), dtype=float)


def auto_cuts(size, bed):
    """Coupes régulières pour que chaque pièce tienne dans `bed` = (x, y, z) : un nombre minimal de plans par axe."""
    cuts = []
    for ax, name in enumerate('xyz'):
        lim = max(float(bed[ax]) - 2.0, 10.0)
        n = int(math.ceil(float(size[ax]) / lim - 1e-9)) - 1
        for i in range(1, n + 1):
            cuts.append((name, float(size[ax]) * i / (n + 1)))
    return cuts


def _parse_cuts(raw, size):
    cuts = []
    for c in raw or []:
        ax = str(c.get('axis', '')).lower()
        if ax not in AXES:
            raise ValueError("Axe de coupe invalide")
        pos = float(c.get('pos'))
        lim = float(size[AXES[ax]])
        if not (0.5 < pos < lim - 0.5):
            raise ValueError(f"Plan de coupe {ax.upper()} = {pos:g} mm hors du modèle (0 à {lim:.1f} mm)")
        cuts.append((ax, pos))
    return sorted(cuts, key=lambda c: (AXES[c[0]], c[1]))


def _parse_lines(raw, size):
    out = []
    for c in raw or []:
        try:
            n = np.array([float(x) for x in c.get('n')], dtype=float)
            off = float(c.get('off'))
        except (TypeError, ValueError):
            raise ValueError("Ligne de coupe invalide")
        if n.shape != (3,) or not np.all(np.isfinite(n)) or not np.isfinite(off):
            raise ValueError("Ligne de coupe invalide")
        ln = float(np.linalg.norm(n))
        if ln < 1e-6:
            raise ValueError("Ligne de coupe invalide")
        n = n / ln
        off = off / ln
        sz = np.asarray(size, dtype=float)
        c0 = float(n @ (sz / 2.0))
        half = float(np.abs(n) @ (sz / 2.0))
        if not (c0 - half + 0.5 < off < c0 + half - 0.5):
            raise ValueError("La ligne de coupe ne traverse pas le modèle")
        out.append((n, off))
    return out


def _rot_to_z(n):
    n = np.asarray(n, dtype=float)
    z = np.array([0.0, 0.0, 1.0])
    c = float(n @ z)
    if c > 1 - 1e-12:
        return np.eye(3)
    if c < -1 + 1e-12:
        return np.diag([1.0, -1.0, -1.0])
    v = np.cross(n, z)
    s2 = float(v @ v)
    K = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + K + K @ K * ((1 - c) / s2)


def _add_line_connectors(pieces, lines, spec, joints, dowels, faces):
    """Connecteurs sur les coupes par ligne : les deux pièces voisines sont tournées pour que le plan devienne horizontal, puis traitées comme une coupe Z."""
    _jc()
    for n, off in lines:
        _jc()
        R = _rot_to_z(n)
        fwd = np.hstack([R, np.zeros((3, 1))])
        back = np.hstack([R.T, np.zeros((3, 1))])
        lo, hi = [], []
        for i, p in enumerate(pieces):
            _jc()
            v, _f = _unsolid(p)
            d = v @ n
            if abs(float(d.max()) - off) < 2e-3:
                lo.append(i)
            elif abs(float(d.min()) - off) < 2e-3:
                hi.append(i)
        for i in lo:
            for j in hi:
                _jc()
                try:
                    a, b = pieces[i].transform(fwd.tolist()), pieces[j].transform(fwd.tolist())
                    sub, jn, dw, fc = _add_connectors([a, b], [('z', float(off))], spec)
                except Exception as e:
                    app_logger.warning(f"[Découpe 3D] connecteurs de ligne ignorés : {e}")
                    continue
                if not jn:
                    continue
                pieces[i] = sub[0].transform(back.tolist())
                pieces[j] = sub[1].transform(back.tolist())
                for q in jn:
                    joints.append({'ax': 'L', 'pos': off, 'lo': i, 'hi': j, 'area': q['area'], 'n': q['n']})
                dowels.extend(dw)
                for k, idx in ((0, i), (1, j)):
                    for nr, ar, tn in fc.get(k, []):
                        faces[idx].append((R.T @ nr, ar, tn))
    return pieces, joints, dowels, faces


def _line_faces(pieces, lines, faces, tol=0.02):
    for n, off in lines:
        _jc()
        for i, p in enumerate(pieces):
            _jc()
            v, f = _unsolid(p)
            if not len(f):
                continue
            tri = v[f]
            on = np.all(np.abs(tri @ n - off) < tol, axis=1)
            if not on.any():
                continue
            t = tri[on]
            cr = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
            area = float(np.linalg.norm(cr, axis=1).sum() / 2.0)
            sgn = 1.0 if float((cr @ n).sum()) > 0 else -1.0
            if area > 1.0:
                faces[i].append((n * sgn, area, False))


def _halves(h, split):
    comps = [c for c in h.decompose() if c.volume() >= 0.5]
    if split or len(comps) < 2:
        return comps
    return [_compose(comps)]


def _cut_pieces(solid, cuts, lines=(), split=False):
    """Tranche le solide par tous les plans ; avec split, une pièce coupée en îlots séparés donne autant de pièces, sinon les îlots restent ensemble."""
    _jc()
    pieces = [solid]
    for ax, pos in cuts:
        _jc()
        a = AXES[ax]
        nrm = [0.0, 0.0, 0.0]
        nrm[a] = 1.0
        nxt = []
        for p in pieces:
            _jc()
            bb = _bb(p)
            if bb[a] < pos - 1e-6 and bb[3 + a] > pos + 1e-6:
                up, low = p.split_by_plane(nrm, pos)
                for h in (low, up):
                    _jc()
                    if not h.is_empty():
                        nxt.extend(_halves(h, split))
            else:
                nxt.append(p)
        pieces = nxt
        if len(pieces) > MAX_PIECES:
            raise ValueError(f"Trop de pièces (plus de {MAX_PIECES}) : réduisez le nombre de coupes")
    for n, off in lines:
        _jc()
        nxt = []
        for p in pieces:
            _jc()
            bb = _bb(p)
            corners = np.array([[bb[0 if i & 1 == 0 else 3], bb[1 if i & 2 == 0 else 4], bb[2 if i & 4 == 0 else 5]] for i in range(8)])
            dist = corners @ n - off
            if dist.min() < -1e-6 and dist.max() > 1e-6:
                up, low = p.split_by_plane([float(x) for x in n], float(off))
                for h in (low, up):
                    _jc()
                    if not h.is_empty():
                        nxt.extend(_halves(h, split))
            else:
                nxt.append(p)
        pieces = nxt
        if len(pieces) > MAX_PIECES:
            raise ValueError(f"Trop de pièces (plus de {MAX_PIECES}) : réduisez le nombre de coupes")
    return pieces


def _to_z(m, ax):
    """Manifold tourné pour que l'axe `ax` devienne z (puis projection 2D) ; correspondance 2D→3D dans _from_2d."""
    if ax == 'x':
        return m.rotate([0, -90, 0])
    if ax == 'y':
        return m.rotate([90, 0, 0])
    return m


def _from_2d(ax, u, v, pos):
    return {'x': (pos, v, -u), 'y': (u, pos, -v), 'z': (u, v, pos)}[ax]


def _section(a, b, ax, pos, thick=0.3):
    """Section commune (2D) de deux pièces qui se touchent sur le plan `pos` de l'axe `ax`, ou None."""
    from manifold3d import Manifold
    k = AXES[ax]
    lo = np.minimum(_bb(a)[:3], _bb(b)[:3]) - 1.0
    hi = np.maximum(_bb(a)[3:], _bb(b)[3:]) + 1.0
    ext = hi - lo
    ea, eb = ext.copy(), ext.copy()
    ea[k] = thick
    eb[k] = thick
    oa, ob = lo.copy(), lo.copy()
    oa[k], ob[k] = pos - thick, pos
    sa = (a ^ Manifold.cube(ea.tolist()).translate(oa.tolist()))
    sb = (b ^ Manifold.cube(eb.tolist()).translate(ob.tolist()))
    if sa.is_empty() or sb.is_empty():
        return None
    cs = _to_z(sa, ax).project() ^ _to_z(sb, ax).project()
    return None if cs.area() < 4.0 else cs


def _inside(polys, pts):
    """Règle pair-impair : points intérieurs à un ensemble de contours (trous compris)."""
    pts = np.asarray(pts, dtype=float)
    inside = np.zeros(len(pts), dtype=bool)
    for poly in polys:
        p = np.asarray(poly, dtype=float)
        q = np.roll(p, -1, axis=0)
        for (x1, y1), (x2, y2) in zip(p, q):
            if y1 == y2:
                continue
            hit = ((pts[:, 1] > min(y1, y2)) & (pts[:, 1] <= max(y1, y2))
                   & (pts[:, 0] < (x2 - x1) * (pts[:, 1] - y1) / (y2 - y1) + x1))
            inside ^= hit
    return inside


def _pick_points(cs, side, clearance):
    """Positions (2D) des connecteurs dans la section `cs` : à l'intérieur d'une marge de sécurité ; un seul, deux si la section est longue."""
    from manifold3d import JoinType
    er = cs.offset(-(side / 2.0 + clearance + 1.2), JoinType.Miter)
    if er.is_empty() or er.area() < 0.5:
        return []
    polys = er.to_polygons()
    x0, y0, x1, y1 = er.bounds()
    gx, gy = np.meshgrid(np.linspace(x0, x1, 29), np.linspace(y0, y1, 29))
    g = np.column_stack([gx.ravel(), gy.ravel()])
    g = g[_inside(polys, g)]
    if len(g) == 0:
        c = np.array([(x0 + x1) / 2.0, (y0 + y1) / 2.0])
        return [c] if _inside(polys, [c])[0] else []
    ctr = g.mean(axis=0)
    first = g[np.argmin(np.linalg.norm(g - ctr, axis=1))]
    if len(g) < 6:
        return [first]
    _u, _s, vt = np.linalg.svd(g - ctr, full_matrices=False)
    t = (g - ctr) @ vt[0]
    span = float(t.max() - t.min())
    if span < 45.0 or span < 4 * side:
        return [first]
    pts = []
    for target in (t.min() + 0.22 * span, t.min() + 0.78 * span):
        pts.append(g[np.argmin(np.abs(t - target) + 3.0 * np.abs((g - ctr) @ vt[1]))])
    return pts


def _profile(shape, size, grow=0.0):
    from manifold3d import CrossSection
    s = size + 2.0 * grow
    if shape == 'round':
        return CrossSection.circle(s / 2.0, 32)
    if shape == 'square':
        return CrossSection.square([s, s], True)
    t = max(size / 3.0, 1.2) + 2.0 * grow                     # croix : deux barres
    bar = CrossSection.square([s, t], True)
    return bar + bar.rotate(90.0)


def _peg(shape, size, length, embed):
    """Tenon le long de +z : enfoncé de `embed` dans la pièce porteuse, dépasse de `length`, extrémité biseautée."""
    from manifold3d import Manifold
    bevel = min(0.6, size / 4.0)
    sc = max(size - 2 * bevel, 0.4) / size
    body = Manifold.extrude(_profile(shape, size), embed + length - bevel + 0.05).translate([0, 0, -embed])
    tip = Manifold.extrude(_profile(shape, size), bevel, 0, 0.0, (sc, sc)).translate([0, 0, length - bevel])
    return body + tip


def _hole(shape, size, depth, clearance):
    """Logement le long de +z depuis le plan de coupe (dépasse de 0,3 mm côté vide pour une coupe nette)."""
    from manifold3d import Manifold
    return Manifold.extrude(_profile(shape, size, clearance), depth + 0.3).translate([0, 0, -0.3])


def _dowel(shape, size, length, clearance):
    """Tige libre (le jeu est dans les logements) : chanfreinée aux deux bouts, couchée le long de x."""
    from manifold3d import Manifold
    total = 2.0 * length - 0.6
    bevel = min(0.6, size / 4.0)
    sc = max(size - 2 * bevel, 0.4) / size
    body = Manifold.extrude(_profile(shape, size), total - 2 * bevel + 0.1).translate([0, 0, bevel - 0.05])
    t1 = Manifold.extrude(_profile(shape, size), bevel, 0, 0.0, (sc, sc)).translate([0, 0, total - bevel])
    t0 = Manifold.extrude(_profile(shape, size), bevel, 0, 0.0, (sc, sc)).mirror([0, 0, 1]).translate([0, 0, bevel])
    return (body + t1 + t0).rotate([0, 90, 0])


def _orient_conn(m, ax, origin, sign=1):
    """Place un solide construit le long de +z : sa base à `origin`, tourné vers +axe (sign = 1) ou -axe (sign = -1)."""
    if sign < 0:
        m = m.rotate([180, 0, 0])
    if ax == 'x':
        m = m.rotate([0, 90, 0])
    elif ax == 'y':
        m = m.rotate([-90, 0, 0])
    return m.translate([float(origin[0]), float(origin[1]), float(origin[2])])


def _add_connectors(pieces, cuts, spec):
    """Connecteurs sur chaque interface. Renvoie (pièces modifiées, liste de jonctions, tiges libres, faces d'appui par pièce)."""
    _jc()
    from manifold3d import Manifold
    mode, shape = spec['mode'], spec['shape']
    size, length, clear = spec['size'], spec['length'], spec['clearance']
    embed = 1.5
    joints, dowels = [], []
    faces = {i: [] for i in range(len(pieces))}
    orig = list(pieces)                                      # sections et boîtes mesurées sur les pièces d'origine (les tenons agrandissent les boîtes)
    bbs = [_bb(p) for p in orig]
    for ax, pos in cuts:
        _jc()
        k = AXES[ax]
        for i in range(len(orig)):
            _jc()
            if abs(bbs[i][3 + k] - pos) > 1e-3:
                continue
            for j in range(len(orig)):
                _jc()
                if i == j or abs(bbs[j][k] - pos) > 1e-3:
                    continue
                if (np.minimum(bbs[i][3:], bbs[j][3:]) - np.maximum(bbs[i][:3], bbs[j][:3]))[[x for x in range(3) if x != k]].min() < 1.0:
                    continue
                try:
                    cs = _section(orig[i], orig[j], ax, pos)
                except Exception:
                    cs = None
                if cs is None:
                    continue
                a, b = pieces[i], pieces[j]
                area = float(cs.area())
                made = 0
                if mode != 'none':
                    for (u, v) in _pick_points(cs, size, clear):
                        _jc()
                        o = _from_2d(ax, float(u), float(v), pos)
                        try:
                            if mode == 'peg':
                                peg = _orient_conn(_peg(shape, size, length, embed), ax, o)
                                probe = _orient_conn(Manifold.extrude(_profile(shape, size * 0.9), embed).translate([0, 0, -embed]), ax, o)
                                out = _orient_conn(Manifold.extrude(_profile(shape, size * 0.9), length * 0.8), ax, o)
                                if (a ^ probe).volume() < 0.7 * probe.volume() or (b ^ out).volume() < 0.7 * out.volume():
                                    continue
                                pieces[i] = a + peg
                                pieces[j] = b - _orient_conn(_hole(shape, size, length + 0.5, clear), ax, o)
                            else:                                   # tige libre ou aimant : un logement dans chaque pièce
                                depth = length if mode == 'dowel' else spec['magnet_depth']
                                size_h = size
                                pa = _orient_conn(_hole(shape if mode == 'dowel' else 'round', size_h, depth, clear), ax, o, -1)
                                pb = _orient_conn(_hole(shape if mode == 'dowel' else 'round', size_h, depth, clear), ax, o, 1)
                                if (a ^ pa).volume() < 0.5 * pa.volume() or (b ^ pb).volume() < 0.5 * pb.volume():
                                    continue
                                pieces[i] = a - pa
                                pieces[j] = b - pb
                                if mode == 'dowel':
                                    dowels.append(_dowel(shape, size, length, clear))
                            a, b = pieces[i], pieces[j]
                            made += 1
                        except Exception as e:
                            app_logger.warning(f"[Découpe 3D] connecteur ignoré : {e}")
                joints.append({'ax': ax, 'pos': pos, 'lo': i, 'hi': j, 'area': area, 'n': made})
                nrm = np.zeros(3)
                nrm[k] = 1.0
                faces[i].append((nrm.copy(), area, made > 0 and mode == 'peg'))
                faces[j].append((-nrm, area, False))
    return pieces, joints, dowels, faces


def _flat_pieces(pieces, faces):
    """Chaque pièce posée sur sa plus grande face de coupe sans tenon (sinon sa meilleure face) : [(sommets, faces, rotation)]."""
    _jc()
    out = []
    for i, p in enumerate(pieces):
        _jc()
        v, f = _unsolid(p)
        cand = sorted(faces.get(i, []), key=lambda c: (c[2], -c[1]))      # sans tenon d'abord, puis la plus grande
        if cand:
            R = _rot_down(cand[0][0])
            w = v @ R.T
        else:
            w = _orient_for_print(v, f)
            R = None
        out.append((w, f, R))
    return out


def _plates(items, bed_w, bed_d):
    """Range les pièces sur des plateaux (autant que nécessaire). items = [(nom, sommets, faces)] → (plateaux, tient)."""
    _jc()
    prepared = []
    for name, v, f, *extra in items:
        _jc()
        lo, hi = v.min(axis=0), v.max(axis=0)
        prepared.append((name, v - np.array([(lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, lo[2]]), f, float(hi[0] - lo[0]), float(hi[1] - lo[1]), extra[0] if extra else None))
    prepared.sort(key=lambda it: -(it[3] * it[4]))
    groups, cur, fits = [], [], True
    for it in prepared:
        _jc()
        trial = cur + [it]
        _pos, tw, td = _pack([(x[3], x[4]) for x in trial], bed_w)
        if tw <= bed_w and td <= bed_d:
            cur = trial
        else:
            if cur:
                groups.append(cur)
            cur = [it]
            fits = fits and it[3] <= bed_w and it[4] <= bed_d
    if cur:
        groups.append(cur)
    plates = []
    for grp in groups:
        _jc()
        pos, tw, td = _pack([(x[3], x[4]) for x in grp], bed_w)
        plate = []
        for (name, v, f, w, d, fr), (px, py) in zip(grp, pos):
            _jc()
            item = {'name': name, 'vertices': v, 'faces': f, 'cx': bed_w / 2.0 + px + w / 2.0 - tw / 2.0, 'cy': bed_d / 2.0 + py + d / 2.0 - td / 2.0}
            if fr is not None:
                item['frgb'] = fr
            plate.append(item)
        plates.append(plate)
    return plates, fits


def _hue(i, n):
    import colorsys
    r, g, b = colorsys.hsv_to_rgb((i / max(n, 1)) % 1.0, 0.55, 0.92)
    return '#%02x%02x%02x' % (int(r * 255), int(g * 255), int(b * 255))


def _decimate(v, f, cell, origin):
    """Réduction par regroupement de sommets sur une grille de côté `cell` : la surface reste continue (contrairement à un échantillon de triangles)."""
    key = np.floor((v - origin) / cell).astype(np.int64)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    inv = np.asarray(inv).reshape(-1)
    sums = np.zeros((len(uniq), 3))
    np.add.at(sums, inv, v)
    nv = sums / np.bincount(inv)[:, None]
    nf = inv[f]
    nf = nf[(nf[:, 0] != nf[:, 1]) & (nf[:, 1] != nf[:, 2]) & (nf[:, 0] != nf[:, 2])]
    return nv, nf


def _reduce_sets(sets, max_tris):
    """Réduit tous les ensembles [(v, f, hex)] avec la même grille (les pièces voisines gardent des bords concordants)."""
    total = sum(len(s[1]) for s in sets)
    if total <= max_tris:
        return sets
    try:
        import fast_simplification
        red = []
        for sv, sf, hx in sets:
            _jc()
            target = max(200, int(max_tris * len(sf) / total))
            if len(sf) <= target:
                red.append((sv, sf, hx))
                continue
            nv, nf = fast_simplification.simplify(np.ascontiguousarray(sv, dtype=np.float32), np.ascontiguousarray(sf, dtype=np.int32),
                                                  target_count=target, agg=4)
            if len(nf) < 4:
                raise ValueError("simplification vide")
            red.append((np.asarray(nv, dtype=float), np.asarray(nf, dtype=np.int64), hx))
        return red
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] simplification de repli : {e}")
    allv = np.vstack([s[0][np.unique(s[1])] for s in sets])
    lo, hi = allv.min(axis=0), allv.max(axis=0)
    n = 160.0
    best = sets
    for _ in range(8):
        cell = float(np.max(hi - lo)) / n
        red = [(*_decimate(sv, sf, cell, lo), hx) for sv, sf, hx in sets]
        count = sum(len(r[1]) for r in red)
        best = red
        if count <= max_tris:
            break
        n *= 0.8
    return best


def _rgb_to_reduced(ov, of_, orgb, rv, rf):
    """Couleurs d'un maillage allégé : vote des faces du maillage complet les plus proches et de même orientation."""
    from scipy.spatial import cKDTree
    ov = np.asarray(ov, dtype=float)
    of_ = np.asarray(of_, dtype=np.int64)
    rv = np.asarray(rv, dtype=float)
    rf = np.asarray(rf, dtype=np.int64)
    ot, rt = ov[of_], rv[rf]
    on = np.cross(ot[:, 1] - ot[:, 0], ot[:, 2] - ot[:, 0])
    on /= np.maximum(np.linalg.norm(on, axis=1, keepdims=True), 1e-12)
    rn = np.cross(rt[:, 1] - rt[:, 0], rt[:, 2] - rt[:, 0])
    rn /= np.maximum(np.linalg.norm(rn, axis=1, keepdims=True), 1e-12)
    d, idx = cKDTree(ot.mean(axis=1)).query(rt.mean(axis=1), k=8)
    agree = np.clip(np.einsum('nkj,nj->nk', on[idx], rn), 0.0, 1.0) ** 3
    w = agree / (d + 1e-3 + 0.2 * np.median(d))
    w[w.sum(axis=1) <= 1e-12, 0] = 1.0
    code = orgb[idx].astype(np.int64)
    code = code[..., 0] * 65536 + code[..., 1] * 256 + code[..., 2]
    best = code[:, 0].copy()
    score = np.zeros(len(rf))
    for c in range(code.shape[1]):
        sc = (w * (code == code[:, [c]])).sum(axis=1)
        take = sc > score
        best[take] = code[take, c]
        score[take] = sc[take]
    best = _rgb_despeckle(rf, best)
    return np.stack([best // 65536, (best // 256) % 256, best % 256], axis=1).astype(np.uint8)


def _preview_model(v, f, extra=None, max_tris=30000, src=None):
    """Aperçu léger (triangles recentrés, entiers 16 bits en base64) d'un ou plusieurs ensembles [(v, f, hex)]."""
    orig = extra or [(v, f, '#9aa7b8')]
    sets = _reduce_sets(orig, max_tris)
    allv = np.vstack([s[0][np.unique(s[1])] for s in sets])
    lo, hi = allv.min(axis=0), allv.max(axis=0)
    center = (lo + hi) / 2.0
    q = 12000.0 / max(float(np.max(hi - lo)) / 2.0, 1e-6)
    out = []
    for si, (sv, sf, hx) in enumerate(sets):
        tri = np.clip(np.round((sv[sf] - center) * q), -32000, 32000).astype('<i2')
        item = {'hex': hx, 'tris': base64.b64encode(tri.tobytes()).decode('ascii')}
        if src is not None and len(sf):
            try:
                ov, of_ = orig[si][0], orig[si][1]
                if len(of_) == len(sf):
                    fr = _transfer_rgb_piece(src, sv, sf)
                else:
                    fr = _rgb_to_reduced(ov, of_, _transfer_rgb_piece(src, ov, of_), sv, sf)
                item['rgb'] = base64.b64encode(np.ascontiguousarray(fr, dtype=np.uint8).tobytes()).decode('ascii')
            except Exception as e:
                app_logger.warning(f"[Découpe 3D] couleurs de l'aperçu indisponibles : {e}")
        out.append(item)
    return {'q': q, 'extent': [float(x) for x in (hi - lo)], 'center': [float(x) for x in center], 'pieces': out}


def _project(v, yaw, el):
    cy, sy, ce, se = math.cos(yaw), math.sin(yaw), math.cos(el), math.sin(el)
    x1 = v[:, 0] * cy - v[:, 1] * sy
    y1 = v[:, 0] * sy + v[:, 1] * cy
    return np.column_stack([x1, v[:, 2] * ce + y1 * se, y1 * ce - v[:, 2] * se])


def _draw_pieces(ax, geoms, labels, yaw=-0.6, el=0.62, max_tris=60000):
    """Dessine des pièces [(v, f, hex)] en perspective simple (tri en profondeur) ; labels = [(point 3D, texte)]."""
    _jc()
    from matplotlib.collections import PolyCollection
    from matplotlib.colors import to_rgb
    polys, cols, depth = [], [], []
    total = sum(len(g[1]) for g in geoms) or 1
    for v, f, hx in geoms:
        _jc()
        if len(f) > max_tris * len(f) / total:
            (v, f, _h), = _reduce_sets([(v, f, hx)], int(max_tris * len(f) / total))
        P = _project(v, yaw, el)
        tri = P[f]
        nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        nrm /= (np.linalg.norm(nrm, axis=1)[:, None] + 1e-12)
        vn = np.zeros((len(P), 3))
        for c in range(3):
            np.add.at(vn, f[:, c], nrm)
        vn /= (np.linalg.norm(vn, axis=1)[:, None] + 1e-12)
        sm = vn[f].mean(axis=1)
        sm /= (np.linalg.norm(sm, axis=1)[:, None] + 1e-12)
        nrm = np.where((np.einsum('ij,ij->i', sm, nrm) > 0.85)[:, None], sm, nrm)
        k = 0.38 + 0.62 * np.abs(-0.3 * nrm[:, 0] + 0.45 * nrm[:, 1] + 0.55 * nrm[:, 2])
        base = np.array(to_rgb(hx))
        polys.append(tri[:, :, :2])
        cols.append(np.clip(base[None, :] * k[:, None], 0, 1))
        depth.append(tri[:, :, 2].mean(axis=1))
    if not polys:
        return
    polys, cols, depth = np.concatenate(polys), np.concatenate(cols), np.concatenate(depth)
    order = np.argsort(-depth)
    ax.add_collection(PolyCollection(polys[order], facecolors=cols[order], edgecolors=cols[order], linewidths=0.25, antialiaseds=True, rasterized=True))
    allp = polys.reshape(-1, 2)
    pad = 0.05 * max(np.ptp(allp[:, 0]), np.ptp(allp[:, 1]), 1.0)
    ax.set_xlim(allp[:, 0].min() - pad, allp[:, 0].max() + pad)
    ax.set_ylim(allp[:, 1].min() - pad, allp[:, 1].max() + pad)
    ax.set_aspect('equal')
    ax.axis('off')
    for pt, txt in labels:
        _jc()
        q = _project(np.array([pt], dtype=float), yaw, el)[0]
        ax.text(q[0], q[1], txt, ha='center', va='center', fontsize=9, fontweight='bold', color='#111',
                bbox=dict(boxstyle='circle,pad=0.25', fc='white', ec='#333', lw=0.8))


def _guide_pdf(name, geoms, centers, sizes, joints, dowel_count, cuts, spec, lang):
    """Guide d'assemblage PDF : vue éclatée numérotée, une fiche par pièce (deux vues) et l'ordre de montage."""
    _jc()
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages
    tx = _TXT.get(lang) or _TXT['fr']
    n = len(geoms)
    buf = io.BytesIO()
    allc = np.array(centers)
    mid = allc.mean(axis=0)
    with PdfPages(buf) as pdf:
        fig = plt.figure(figsize=(11.69, 8.27))
        fig.text(0.05, 0.94, f"{tx['guide']} — {name}", fontsize=18, fontweight='bold')
        fig.text(0.05, 0.905, f"{n} {tx['pieces']}" + (f" · {tx['dowels'].format(n=dowel_count)}" if dowel_count else ''), fontsize=11, color='#444')
        cut_txt = ' · '.join(f"{a.upper()} = {p:.1f} mm" if a in AXES else a.upper() for a, p in cuts) or '—'
        jn = sum(j['n'] for j in joints)
        fig.text(0.05, 0.875, f"{tx['cuts']} : {cut_txt}   |   {tx['conns']} : {jn} ({spec['mode']}, {spec['shape']}, {spec['size']:g} mm)", fontsize=9, color='#444')
        ax = fig.add_axes([0.05, 0.05, 0.62, 0.8])
        ex = 0.35
        egeo = []
        for i, (v, f, hx) in enumerate(geoms):
            _jc()
            d = (centers[i] - mid) * ex
            egeo.append((v + d, f, hx))
        _draw_pieces(ax, egeo, [(centers[i] + (centers[i] - mid) * ex, str(i + 1)) for i in range(n)])
        ax.set_title(tx['view'], fontsize=10)
        steps = _order_steps(n, joints, sizes)
        y = 0.82
        fig.text(0.70, y, tx['steps'], fontsize=12, fontweight='bold')
        for s in steps[:26]:
            _jc()
            y -= 0.028
            fig.text(0.70, y, (tx['start'].format(a=s[0] + 1) if s[1] is None else tx['join'].format(a=s[1] + 1, b=s[0] + 1)), fontsize=9)
        pdf.savefig(fig, dpi=220)
        plt.close(fig)
        for start in range(0, n, 4):
            _jc()
            fig = plt.figure(figsize=(11.69, 8.27))
            for slot, i in enumerate(range(start, min(start + 4, n))):
                _jc()
                col, row = slot % 2, slot // 2
                x0, y0 = 0.04 + col * 0.48, 0.52 - row * 0.48
                v, f, hx = geoms[i]
                for k, yaw in enumerate((-0.6, 2.5)):
                    _jc()
                    a = fig.add_axes([x0 + k * 0.2, y0 + 0.04, 0.2, 0.34])
                    _draw_pieces(a, [(v, f, hx)], [], yaw=yaw)
                near = sorted({(j['hi'] if j['lo'] == i else j['lo']) + 1 for j in joints if i in (j['lo'], j['hi'])})
                fig.text(x0 + 0.01, y0 + 0.40, f"{tx['piece']} {i + 1}", fontsize=14, fontweight='bold')
                fig.text(x0 + 0.01, y0 + 0.015, f"{tx['size']} : {sizes[i][0]:.1f} × {sizes[i][1]:.1f} × {sizes[i][2]:.1f} mm   {tx['with']} : {', '.join(map(str, near)) or '—'}", fontsize=8.5, color='#333')
            pdf.savefig(fig, dpi=220)
            plt.close(fig)
    return buf.getvalue()


def _order_steps(n, joints, sizes):
    """Ordre de montage : on part de la plus grosse pièce, puis on ajoute les voisines. [(pièce, pièce de rattachement ou None)]."""
    start = int(np.argmax([s[0] * s[1] * s[2] for s in sizes])) if n else 0
    seen, steps, queue = {start}, [(start, None)], [start]
    while queue:
        cur = queue.pop(0)
        for j in joints:
            if cur not in (j['lo'], j['hi']):
                continue
            o = j['hi'] if j['lo'] == cur else j['lo']
            if o not in seen:
                seen.add(o)
                steps.append((o, cur))
                queue.append(o)
    for i in range(n):
        if i not in seen:
            steps.append((i, None))
    return steps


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


def _solid_status(v, f):
    from manifold3d import Manifold, Mesh
    try:
        m = Manifold(Mesh(vert_properties=np.ascontiguousarray(v, dtype=np.float32), tri_verts=np.ascontiguousarray(f, dtype=np.uint32)))
        return 'vide' if m.is_empty() else str(m.status()).split('.')[-1]
    except Exception as e:
        return type(e).__name__


def _voxel_solid(v, f, max_cells=9000000):
    """Dernier recours pour un maillage inexploitable : le volume est reconstruit par voxels (surface, fermeture, remplissage) puis re-maillé ; le pas dépend de la taille du modèle."""
    import trimesh
    from scipy import ndimage
    from skimage.measure import marching_cubes
    ext = v[np.unique(f)].max(axis=0) - v[np.unique(f)].min(axis=0)
    pitch = max(float(np.max(ext)) / 320.0, 0.1)
    while float(np.prod(ext / pitch + 8.0)) > max_cells:
        pitch *= 1.15
    vox = trimesh.Trimesh(v, f, process=False).voxelized(pitch)
    mat = np.pad(np.asarray(vox.matrix, dtype=bool), 3)
    mat = ndimage.binary_closing(mat, iterations=2)
    mat = ndimage.binary_fill_holes(mat)
    field = ndimage.gaussian_filter(mat.astype(np.float32), 0.7)
    vv, ff, _n, _val = marching_cubes(field, 0.5)
    origin = np.asarray(vox.transform)[:3, 3]
    vv = (vv - 3) * pitch + origin
    ff = np.asarray(ff, dtype=np.int64)
    return vv, ff[:, ::-1] if _signed_volume(vv, ff) < 0 else ff, pitch


def _signed_volume(v, f):
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    return float(np.einsum('ij,ij->i', a, np.cross(b, c)).sum() / 6.0)


def _model_for(path, rebuild=False):
    """(sommets recalés à l'origine, faces, dimensions, solide) du modèle. Réparation légère d'abord (soudure, trous) ; pymeshfix seulement si le volume reste inutilisable."""
    v, f = _load_mesh(path)
    v, f, _st = _repair_core(v, f)
    solid = _solid(v, f, np.arange(len(f)))
    if solid is not None and not rebuild:
        try:
            merged = _solid_by_parts(v, f)
            if merged is not None and merged.volume() < solid.volume() * 0.998:
                solid = merged
        except Exception:
            pass
    if solid is None:
        solid = _solid_by_parts(v, f)
    if solid is None:
        v, f, _st = _repair_mesh(v, f)
        solid = _solid(v, f, np.arange(len(f)))
    if solid is None and rebuild:
        status = _solid_status(v, f)
        v, f, pitch = _voxel_solid(v, f)
        solid = _solid(v, f)
        _MODEL_NOTE[0] = f"Maillage inexploitable (état : {status}) : volume reconstruit par voxels de {pitch:.2f} mm"
        if solid is None:
            _MODEL_NOTE[0] += f", puis échec ({_solid_status(v, f)}) [build c3]"
    lo = v[np.unique(f)].min(axis=0)
    v = v - lo
    if solid is not None:
        solid = solid.translate((-lo).tolist())
    return v, f, v[np.unique(f)].max(axis=0), solid


def api_mesh_cut_model():
    """Aperçu du modèle et ses dimensions (pour placer les plans de coupe)."""
    data = request.json or {}
    path = data.get('path')
    if not isinstance(path, str) or not path or not _is_path_within_sources(path, session['user_id']):
        return jsonify({"error": "Fichier hors des sources de la bibliothèque"}), 400
    try:
        v, f = _load_mesh(path)
        v, f, _st = _repair_core(v, f)            # mêmes dimensions que celles utilisées pour la coupe
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] lecture impossible : {e}")
        return jsonify({"error": f"Lecture du fichier impossible : {e}"}), 500
    _jp(3, 4, 'prepare')
    used = v[np.unique(f)]
    v = v - used.min(axis=0)
    return jsonify({"size": [float(x) for x in used.max(axis=0) - used.min(axis=0)], "faces": int(len(f)), "budget": _budget_info(path), "preview": _preview_model(v, f, src=_source_rgb(path))})


def api_mesh_cut_run():
    data = request.json or {}
    path = data.get('path')
    if not isinstance(path, str) or not path:
        return jsonify({"error": "Sélectionnez un fichier 3MF ou STL"}), 400
    if not _is_path_within_sources(path, session['user_id']):
        return jsonify({"error": "Fichier hors des sources de la bibliothèque"}), 400
    if not _is_unc(path) and not os.path.exists(path):
        return jsonify({"error": "Fichier introuvable"}), 404
    try:
        bed = (_num(data, 'bed_width', 220, 20, 2000), _num(data, 'bed_depth', 220, 20, 2000), _num(data, 'bed_height', 250, 20, 2000))
        spec = {'mode': data.get('joint') if data.get('joint') in _JOINTS + ('none',) else 'none',
                'shape': data.get('shape') if data.get('shape') in _SHAPES else 'round',
                'size': _num(data, 'conn_size', 8, 3, 40), 'length': _num(data, 'conn_length', 8, 2, 40),
                'clearance': _num(data, 'conn_clearance', 0.2, 0, 1.0), 'magnet_depth': _num(data, 'magnet_depth', 3, 1, 20)}
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    lang = str(data.get('lang') or 'fr')[:2]
    try:
        v, f, size, solid = _model_for(path)
        _jp(3, 4, 'cut', len(f))
        cuts = auto_cuts(size, bed) if data.get('auto') else _parse_cuts(data.get('cuts'), size)
        lines = [] if data.get('auto') else _parse_lines(data.get('lines'), size)
        if len(cuts) + len(lines) > MAX_CUTS:
            return jsonify({"error": f"Trop de coupes (maximum {MAX_CUTS})"}), 400
        if not cuts and not lines:
            return jsonify({"error": "Ajoutez au moins un plan de coupe", "size": [float(x) for x in size]}), 400
        if solid is None:
            return jsonify({"error": "Le modèle n'est pas un volume fermé exploitable (même après réparation)"}), 400
        pieces = _cut_pieces(solid, cuts, lines, bool(data.get('split_islands')))
        if len(pieces) < 2:
            return jsonify({"error": "Les plans de coupe ne séparent rien"}), 400
        geo0 = [(_unsolid(p), _hue(i, len(pieces))) for i, p in enumerate(pieces)]
        pre = _preview_model(None, None, [(g[0][0], g[0][1], g[1]) for g in geo0], max_tris=100000, src=_source_rgb(path))
        bbs = [_bb(p) for p in pieces]                      # boîtes englobantes calculées une fois par pièce
        info = [{"n": i + 1, "size": [round(float(x), 1) for x in (bbs[i][3:] - bbs[i][:3])], "hex": geo0[i][1]} for i in range(len(pieces))]
        if data.get('dry_run'):
            return jsonify({"pieces": info, "cuts": [{"axis": a, "pos": round(p, 2)} for a, p in cuts], "preview": pre})
        sizes = [tuple(b[3:] - b[:3]) for b in bbs]
        centers = [(b[:3] + b[3:]) / 2.0 for b in bbs]
        pieces, joints, dowels, faces = _add_connectors(pieces, cuts, spec)
        if lines:
            pieces, joints, dowels, faces = _add_line_connectors(pieces, lines, spec, joints, dowels, faces)
            _line_faces(pieces, lines, faces)
        flat = _flat_pieces(pieces, faces)
        base = _safe_name(path)
        src_rgb = _source_rgb(path)
        items = []
        for i, (w, fc, _r) in enumerate(flat):
            fr = None
            if src_rgb is not None:
                pv, pf = _unsolid(pieces[i])
                fr = _piece_rgb(src_rgb, pieces[i], v, f) if len(pf) == len(fc) else None
            items.append((f"{base} {i + 1:02d}", w, fc, fr) if fr is not None else (f"{base} {i + 1:02d}", w, fc))
        for k, d in enumerate(dowels, 1):
            dv, df = _unsolid(d)
            items.append((f"{base} tige {k}", dv, df))
        plates, fits = _plates(items, bed[0], bed[1])
        folder = _dest_dir([path], str(data.get('source_id') or '').strip() or None, data.get('target_subfolder'))
        out_path = _out_path(folder, data.get('filename') or f'{base}_decoupe', len(plates))
        _write_output(plates, bed[0], bed[1], out_path, [f"Plateau {i + 1}" for i in range(len(plates))], _source_printer(path, data.get('template_path')))
        guide = None
        if data.get('guide', False):
            try:
                geoms = [(*_unsolid(p), geo0[i][1]) for i, p in enumerate(pieces)]      # une seule conversion Manifold→maillage par pièce (avant : deux)
                pdf = _guide_pdf(base, geoms, centers, sizes, joints, len(dowels), cuts + [(f"ligne {k}", float(off)) for k, (_n, off) in enumerate(lines, 1)], spec, lang)
                guide = out_path[:-4] + '_guide.pdf'
                _write_bytes(guide, pdf)
            except Exception as e:
                app_logger.warning(f"[Découpe 3D] guide PDF indisponible : {e}")
                guide = None
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except ImportError:
        return jsonify({"error": "manifold3d est requis pour découper (livré avec Stellio)"}), 500
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] échec : {e}")
        return jsonify({"error": f"Échec de la découpe : {e}"}), 500
    try:
        invalidate_cache()
    except Exception:
        pass
    return jsonify({"output_path": out_path, "output_filename": os.path.basename(_unc(out_path)), "guide": os.path.basename(_unc(guide)) if guide else None,
                    "piece_count": len(pieces), "plate_count": len(plates), "connectors": sum(j['n'] for j in joints), "dowels": len(dowels),
                    "too_big": not fits, "pieces": info, "preview": pre})


def api_mesh_cut_files():
    """Fichiers 3MF / STL de la bibliothèque (cache de Stellio), filtrés par nom."""
    if session.get('role') == 'viewer':
        return jsonify({"error": "Réservé au compte propriétaire"}), 403
    q = (request.args.get('q') or '').strip().lower()
    only_3mf = request.args.get('ext') == '3mf'
    exts = ('.3mf',) if only_3mf else ('.3mf', '.stl')
    limit = 300 if only_3mf else 60
    files = _library_files()
    out = []
    for f in files:
        p = str(f.get('path') or '')
        name = str(f.get('name') or os.path.basename(p))
        if p.lower().endswith(exts) and q in name.lower() and _is_path_within_sources(p, session['user_id']):
            out.append({"path": p, "name": name})
            if len(out) >= limit:
                break
    return jsonify({"files": out})


_ZONES = {}
_MODEL_NOTE = [None]
_ZONE_KEEP = 3
_ZONE_TTL = 4 * 3600
_ZONE_MAX_FACES = 90000
_ZONE_QUALITY = {'standard': 90000, 'high': 180000, 'max': 400000}
_ZONE_MAX_CELLS = 14000000
_ZONE_HISTORY = 12
_ZONE_BODY_HEX = '#9aa7b8'


class _ZoneFragment(ValueError):
    pass


class _ZoneGridEdge(ValueError):
    pass


def _zone_clean():
    now = time.time()
    for key in [k for k, s in _ZONES.items() if now - s['t'] > _ZONE_TTL]:
        _ZONES.pop(key, None)
    while len(_ZONES) > _ZONE_KEEP:
        _ZONES.pop(min(_ZONES, key=lambda k: _ZONES[k]['t']), None)


def _zone_state(token):
    st = _ZONES.get(str(token or ''))
    if not st or st['user'] != session.get('user_id'):
        raise ValueError("Session de découpe par zones expirée : rouvrez le modèle")
    st['t'] = time.time()
    return st


def _vol(m):
    return float(m.volume())


def _zone_work_mesh(v, f, maxf=None):
    maxf = int(maxf or _ZONE_MAX_FACES)
    if len(f) <= maxf:
        return v, f
    try:
        import fast_simplification
        nv, nf = fast_simplification.simplify(np.ascontiguousarray(v, dtype=np.float32), np.ascontiguousarray(f, dtype=np.int32), target_count=maxf)
        nv, nf = np.asarray(nv, dtype=float), np.asarray(nf, dtype=np.int64)
        if len(nf) >= 200:
            return nv, nf
    except Exception:
        pass
    sv, sf, _hx = _reduce_sets([(v, f, '')], maxf)[0]
    return sv, sf


def _zone_edge_pairs(f):
    """Paires de faces voisines par une arête partagée par exactement deux faces : (face a, face b, sommet 1, sommet 2)."""
    nf = len(f)
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]).astype(np.int64)
    fid = np.tile(np.arange(nf, dtype=np.int64), 3)
    base = int(f.max()) + 1
    key = np.minimum(e[:, 0], e[:, 1]) * base + np.maximum(e[:, 0], e[:, 1])
    order = np.argsort(key, kind='stable')
    ks = key[order]
    start = np.flatnonzero(np.concatenate([[True], ks[1:] != ks[:-1]]))
    count = np.diff(np.concatenate([start, [len(ks)]]))
    two = start[count == 2]
    a, b = order[two], order[two + 1]
    return fid[a], fid[b], np.minimum(e[a, 0], e[a, 1]), np.maximum(e[a, 0], e[a, 1])


def _zone_geometry(v, f):
    tri = v[f]
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    twice = np.linalg.norm(cr, axis=1)
    nrm = cr / np.maximum(twice, 1e-12)[:, None]
    return nrm, tri.mean(axis=1), twice / 2.0


def _find(par, i):
    while par[i] != i:
        par[i] = par[par[i]]
        i = par[i]
    return i


def _zone_smooth_normals(v, f, nrm, area, rounds):
    """Normales de faces lissées sur le voisinage (sommets puis faces, `rounds` fois) : le bruit fin d'une sculpture ne crée plus de frontières."""
    n = nrm * area[:, None]
    for _ in range(rounds):
        acc = np.zeros((len(v), 3))
        for k in range(3):
            np.add.at(acc, f[:, k], n)
        n = (acc[f[:, 0]] + acc[f[:, 1]] + acc[f[:, 2]])
        n = n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12) * area[:, None]
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)


def _zone_segment(v, f, detail, target):
    """Régions du modèle : faces regroupées par continuité d'angle (les arêtes concaves comptent moins), petites régions absorbées, puis fusion des frontières les plus faibles jusqu'au nombre visé."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    nt = len(f)
    nrm, ctr, area = _zone_geometry(v, f)
    pa, pb, _va, _vb = _zone_edge_pairs(f)
    if not len(pa):
        raise ValueError("Maillage sans adjacence exploitable")
    snrm = _zone_smooth_normals(v, f, nrm, area, 2)
    ang = np.arccos(np.clip(np.einsum('ij,ij->i', snrm[pa], snrm[pb]), -1.0, 1.0))
    conv = np.einsum('ij,ij->i', ctr[pb] - ctr[pa], nrm[pb] - nrm[pa]) < 0
    score = ang * np.where(conv, 1.0, 0.27)
    cut = math.radians(12.0 - 10.0 * detail / 100.0)
    keep = score < cut
    g = coo_matrix((np.ones(int(keep.sum()), dtype=np.uint8), (pa[keep], pb[keep])), shape=(nt, nt)).tocsr()
    n, lab = connected_components(g, directed=False)
    mass = np.bincount(lab, weights=area, minlength=n)
    floor = float(area.sum()) * (0.0005 + 0.003 * (1.0 - detail / 100.0))
    la, lb = lab[pa], lab[pb]
    cross = la != lb
    ca, cb, cs = la[cross], lb[cross], score[cross]
    par = list(range(n))
    mass = mass.tolist()
    for e in np.argsort(cs, kind='stable').tolist():
        _jc()
        x, y = _find(par, int(ca[e])), _find(par, int(cb[e]))
        if x == y or min(mass[x], mass[y]) >= floor:
            continue
        big, small = (x, y) if mass[x] >= mass[y] else (y, x)
        par[small] = big
        mass[big] += mass[small]
    roots = np.fromiter((_find(par, i) for i in range(n)), dtype=np.int64, count=n)
    lab = roots[lab]
    _u, lab = np.unique(lab, return_inverse=True)
    lab = np.asarray(lab).reshape(-1)
    if not target:
        auto = int(8 + 0.32 * detail)
        if int(lab.max()) + 1 > auto:
            lab = _zone_coarsen(lab, pa, pb, score, area, auto)
    if target and int(lab.max()) + 1 > target:
        lab = _zone_coarsen(lab, pa, pb, score, area, int(target))
    elif target and int(lab.max()) + 1 < target:
        lab = _zone_split_patches(lab, ctr, area, int(target))
    elif not target and int(lab.max()) + 1 < 4:
        lab = _zone_split_patches(lab, ctr, area, 6)
    if not target:
        share = np.bincount(lab, weights=area) / float(area.sum())
        extra = int(sum(math.ceil(x / 0.12) - 1 for x in share if x > 0.22))
        if extra:
            lab = _zone_split_patches(lab, ctr, area, int(lab.max()) + 1 + extra)
    return lab.astype(np.int32)


def _np_roots(par, ids):
    return np.fromiter((_find(par, int(i)) for i in ids), dtype=np.int64, count=len(ids))


def _zone_segment_edges(v, f, detail, target):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    nt = len(f)
    nrm, ctr, area = _zone_geometry(v, f)
    pa, pb, _va, _vb = _zone_edge_pairs(f)
    if not len(pa):
        raise ValueError("Maillage sans adjacence exploitable")
    ang = np.arccos(np.clip(np.einsum('ij,ij->i', nrm[pa], nrm[pb]), -1.0, 1.0))
    conv = np.einsum('ij,ij->i', ctr[pb] - ctr[pa], nrm[pb] - nrm[pa]) < 0
    score = ang * np.where(conv, 1.0, 0.6)
    keep = ang < math.radians(6.0)
    g = coo_matrix((np.ones(int(keep.sum()), dtype=np.uint8), (pa[keep], pb[keep])), shape=(nt, nt)).tocsr()
    n, lab = connected_components(g, directed=False)
    la, lb = lab[pa], lab[pb]
    linked = np.zeros(n, dtype=bool)
    linked[la[la != lb]] = True
    linked[lb[la != lb]] = True
    tiny = ~linked[lab] & (np.bincount(lab, weights=area, minlength=n)[lab] < 0.02 * float(area.sum()))
    if tiny.any() and not tiny.all():
        from scipy.spatial import cKDTree
        lab = lab.copy()
        lab[tiny] = lab[~tiny][cKDTree(ctr[~tiny]).query(ctr[tiny])[1]]
        _u0, lab = np.unique(lab, return_inverse=True)
        lab = np.asarray(lab).reshape(-1)
        n = int(lab.max()) + 1
    mass = np.bincount(lab, weights=area, minlength=n).tolist()
    la, lb = lab[pa], lab[pb]
    cr = la != lb
    x, y = np.minimum(la[cr], lb[cr]), np.maximum(la[cr], lb[cr])
    uk, inv = np.unique(x * n + y, return_inverse=True)
    inv = np.asarray(inv).reshape(-1)
    ssum = np.bincount(inv, weights=score[cr], minlength=len(uk))
    cnt = np.bincount(inv, minlength=len(uk))
    nb = [dict() for _ in range(n)]
    for k, sv, c in zip(uk.tolist(), ssum.tolist(), cnt.tolist()):
        a, b = divmod(k, n)
        cell = [sv, c]
        nb[a][b] = cell
        nb[b][a] = cell
    limit = math.radians(28.0 - 0.22 * float(detail))
    floor = 0.0008 * float(sum(mass))
    alive = [True] * n
    ver = [0] * n
    par = list(range(n))
    left = [n]

    def merge(a, b):
        big, small = (a, b) if mass[a] >= mass[b] else (b, a)
        alive[small] = False
        par[small] = big
        mass[big] += mass[small]
        ver[big] += 1
        left[0] -= 1
        for z, cell in list(nb[small].items()):
            if z == big or z == small:
                continue
            nb[z].pop(small, None)
            old = nb[big].get(z)
            if old is not None:
                old[0] += cell[0]
                old[1] += cell[1]
                nb[z][big] = old
            else:
                nb[big][z] = cell
                nb[z][big] = cell
        nb[big].pop(small, None)
        nb[small] = {}
        return big

    heap = [(c[0] / c[1], a, b, 0, 0) for a in range(n) for b, c in nb[a].items() if a < b]
    heapq.heapify(heap)
    while heap:
        _jc()
        cost, a, b, va, vb = heapq.heappop(heap)
        if not (alive[a] and alive[b]) or ver[a] != va or ver[b] != vb or b not in nb[a]:
            continue
        if cost >= limit and min(mass[a], mass[b]) >= floor:
            continue
        big = merge(a, b)
        for z, cell in nb[big].items():
            lo, hi = (big, z) if big < z else (z, big)
            heapq.heappush(heap, (cell[0] / cell[1], lo, hi, ver[lo], ver[hi]))
    total = float(sum(mass[j] for j in range(n) if alive[j]))
    islands = [i for i in range(n) if alive[i] and not nb[i] and mass[i] < 0.02 * total]
    if islands:
        from scipy.spatial import cKDTree
        rootf = np.fromiter((_find(par, i) for i in range(n)), dtype=np.int64, count=n)[lab]
        isl = np.isin(rootf, np.asarray(islands, dtype=np.int64))
        if isl.any() and not isl.all():
            donors = lab[~isl][cKDTree(ctr[~isl]).query(ctr[isl])[1]]
            lab = lab.copy()
            lab[isl] = donors
            gain = np.bincount(_np_roots(par, donors), weights=area[isl], minlength=n)
            for i in islands:
                alive[i] = False
                mass[i] = 0.0
            for i in np.flatnonzero(gain).tolist():
                mass[i] += float(gain[i])
            left[0] -= len(islands)
    if target and left[0] > target:
        small_first = [(mass[i], i) for i in range(n) if alive[i]]
        heapq.heapify(small_first)
        while left[0] > target and small_first:
            _jc()
            m0, i = heapq.heappop(small_first)
            if not alive[i] or m0 != mass[i] or not nb[i]:
                continue
            z = min(nb[i], key=lambda q: nb[i][q][0] / nb[i][q][1])
            big = merge(i, z)
            heapq.heappush(small_first, (mass[big], big))
    roots = np.fromiter((_find(par, i) for i in range(n)), dtype=np.int64, count=n)
    _u, out = np.unique(roots[lab], return_inverse=True)
    out = np.asarray(out).reshape(-1)
    if target and int(out.max()) + 1 < target:
        out = _zone_split_patches(out, ctr, area, int(target))
    return out.astype(np.int32)


def _zone_split_patches(lab, ctr, area, target):
    """Surface trop lisse pour être découpée par les plis : la plus grande région est coupée en deux (2-moyennes sur les centres des faces) jusqu'au nombre visé."""
    lab = lab.copy()
    n = int(lab.max()) + 1
    while n < target:
        _jc()
        mass = np.bincount(lab, weights=area, minlength=n)
        big = int(np.argmax(mass))
        idx = np.flatnonzero(lab == big)
        if len(idx) < 8:
            break
        pts = ctr[idx]
        w = area[idx]
        c0 = pts[int(np.argmax(np.linalg.norm(pts - np.average(pts, axis=0, weights=w), axis=1)))]
        c1 = pts[int(np.argmax(np.linalg.norm(pts - c0, axis=1)))]
        cen = np.stack([c0, c1])
        for _ in range(12):
            side = np.linalg.norm(pts - cen[0], axis=1) > np.linalg.norm(pts - cen[1], axis=1)
            if side.all() or (~side).all():
                break
            cen = np.stack([np.average(pts[~side], axis=0, weights=w[~side]), np.average(pts[side], axis=0, weights=w[side])])
        if side.all() or (~side).all():
            break
        lab[idx[side]] = n
        n += 1
    return lab


def _zone_coarsen(lab, pa, pb, score, area, target):
    n = int(lab.max()) + 1
    ra = np.bincount(lab, weights=area, minlength=n).tolist()
    la, lb = lab[pa], lab[pb]
    cross = la != lb
    x, y = np.minimum(la[cross], lb[cross]), np.maximum(la[cross], lb[cross])
    key = x * n + y
    uk, inv = np.unique(key, return_inverse=True)
    inv = np.asarray(inv).reshape(-1)
    ssum = np.bincount(inv, weights=score[cross], minlength=len(uk))
    scnt = np.bincount(inv, minlength=len(uk))
    nb = [dict() for _ in range(n)]
    for k, s, c in zip(uk.tolist(), ssum.tolist(), scnt.tolist()):
        a, b = divmod(k, n)
        cell = [s, c]
        nb[a][b] = cell
        nb[b][a] = cell
    par = list(range(n))
    ver = [0] * n
    heap = [(nb[a][b][0] / nb[a][b][1] * (ra[a] + ra[b]) ** 0.85, a, b, 0, 0) for a in range(n) for b in nb[a] if a < b]
    heapq.heapify(heap)
    left = n
    while left > target and heap:
        _jc()
        _p, a, b, va, vb = heapq.heappop(heap)
        if par[a] != a or par[b] != b or ver[a] != va or ver[b] != vb or b not in nb[a]:
            continue
        big, small = (a, b) if ra[a] >= ra[b] else (b, a)
        par[small] = big
        ra[big] += ra[small]
        ver[big] += 1
        left -= 1
        for z, cell in list(nb[small].items()):
            if z == big or z == small:
                continue
            nb[z].pop(small, None)
            old = nb[big].get(z)
            if old is not None:
                old[0] += cell[0]
                old[1] += cell[1]
                nb[z][big] = old
            else:
                nb[big][z] = cell
                nb[z][big] = cell
        nb[big].pop(small, None)
        nb[small] = {}
        for z, cell in nb[big].items():
            lo, hi = (big, z) if big < z else (z, big)
            heapq.heappush(heap, (cell[0] / cell[1] * (ra[lo] + ra[hi]) ** 0.85, lo, hi, ver[lo], ver[hi]))
    roots = np.fromiter((_find(par, i) for i in range(n)), dtype=np.int64, count=n)
    _u, out = np.unique(roots[lab], return_inverse=True)
    return np.asarray(out).reshape(-1)


def _smooth_corner_normals(wv, wf, rv, rf):
    from scipy.spatial import cKDTree
    import trimesh
    ref = np.asarray(trimesh.Trimesh(rv, rf, process=False).vertex_normals, dtype=float)
    near = cKDTree(rv).query(wv)[1]
    vn = ref[near]
    tri = wv[wf]
    fn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    fl = np.linalg.norm(fn, axis=1)
    fn = fn / np.where(fl > 1e-12, fl, 1.0)[:, None]
    cn = vn[wf]
    ok = (cn * fn[:, None, :]).sum(axis=2) > 0.8
    out = np.where(ok[:, :, None], cn, fn[:, None, :])
    ln = np.linalg.norm(out, axis=2, keepdims=True)
    out = out / np.where(ln > 1e-12, ln, 1.0)
    return np.clip(np.round(out * 127.0), -127, 127).astype(np.int8)


def _zone_preview(v, f, hex_='#9aa7b8', ref=None):
    """Aperçu qui garde l'ordre des faces (une face de l'aperçu = une face du modèle de travail)."""
    used = v[np.unique(f)]
    lo, hi = used.min(axis=0), used.max(axis=0)
    center = (lo + hi) / 2.0
    q = 12000.0 / max(float(np.max(hi - lo)) / 2.0, 1e-6)
    tri = np.clip(np.round((v[f] - center) * q), -32000, 32000).astype('<i2')
    piece = {'hex': hex_, 'tris': base64.b64encode(tri.tobytes()).decode('ascii')}
    if ref is not None:
        try:
            piece['vn'] = base64.b64encode(np.ascontiguousarray(_smooth_corner_normals(v, f, ref[0], ref[1])).tobytes()).decode('ascii')
        except Exception as e:
            app_logger.warning(f"[Découpe 3D] normales lisses indisponibles : {e}")
    return {'q': q, 'extent': [float(x) for x in (hi - lo)], 'center': [float(x) for x in center],
            'pieces': [piece]}, center


def _zone_seed_points(v, f, mask, pitch, owners=False):
    """Points répartis sur les faces choisies (au plus un par voxel) : les grandes faces sont échantillonnées pour qu'aucun trou ne subsiste dans la grille. Avec owners=True, renvoie aussi la face d'origine de chaque point."""
    tri = v[f[mask]]
    ids = np.flatnonzero(mask)
    if not len(tri):
        return (np.zeros((0, 3)), np.zeros(0, dtype=np.int64)) if owners else np.zeros((0, 3))
    edge = np.maximum.reduce([np.linalg.norm(tri[:, 1] - tri[:, 0], axis=1), np.linalg.norm(tri[:, 2] - tri[:, 1], axis=1), np.linalg.norm(tri[:, 0] - tri[:, 2], axis=1)])
    div = np.clip(np.ceil(edge / (pitch * 0.9)), 1, 24).astype(int)
    out = []
    own = []
    for d in np.unique(div):
        sel = tri[div == d]
        sid = ids[div == d]
        i, j = np.meshgrid(np.arange(d + 1), np.arange(d + 1), indexing='ij')
        ok = (i + j) <= d
        s, t = (i[ok] / d).astype(float), (j[ok] / d).astype(float)
        w = np.stack([1.0 - s - t, s, t], axis=1)
        step = max(1, 400000 // len(w))
        for k in range(0, len(sel), step):
            out.append(np.einsum('pk,tkc->tpc', w, sel[k:k + step]).reshape(-1, 3))
            own.append(np.repeat(sid[k:k + step], len(w)))
    if owners:
        return np.vstack(out), np.concatenate(own)
    return np.vstack(out)


def _zone_twin_filter(sp, sn, rp, rn, reach):
    """Écarte du « reste » les points de la paroi opposée à la sélection (face intérieure d'une pièce creuse, dos d'une partie mince) : la découpe traverse alors toute l'épaisseur de paroi au lieu de s'arrêter à mi-chemin. Renvoie le masque des points conservés et l'épaisseur de paroi estimée (None si le modèle n'est pas creux ici)."""
    from scipy.spatial import cKDTree
    keep = np.ones(len(rp), dtype=bool)
    if not len(sp) or not len(rp):
        return keep, None
    dist, j = cKDTree(sp).query(rp, distance_upper_bound=reach)
    near = np.isfinite(dist) & (dist > 1e-9)
    jc = np.where(near, j, 0)
    along = np.einsum('ij,ij->i', rp - sp[jc], sn[jc])
    opposite = np.einsum('ij,ij->i', rn, sn[jc])
    behind = near & (along < -0.3 * np.where(near, dist, 1.0)) & (opposite < -0.25)
    if int(behind.sum()) < max(20, int(0.05 * len(sp))):
        return keep, None
    keep[behind] = False
    return keep, float(np.percentile(-along[behind], 90))


def _zone_grid(points, pitch, depth, clearance, finish, extra_pad, budget):
    pad = depth + clearance + 5 * pitch + 3 * finish + extra_pad
    origin = points.min(axis=0) - pad
    upper = points.max(axis=0) + pad
    shape = np.ceil((upper - origin) / pitch).astype(np.int64) + 1
    cells = int(np.prod(shape, dtype=np.float64))
    return origin, upper, shape, cells


def _zone_cutter_once(v, f, mask, pitch, depth, clearance, finish, auto, extra_pad, skip=None):
    from scipy.ndimage import distance_transform_edt, gaussian_filter
    from skimage.measure import marching_cubes
    import trimesh
    pts = v[np.unique(f[mask])]
    budget = _ZONE_MAX_CELLS
    while True:
        origin, upper, shape, cells = _zone_grid(pts, pitch, depth, clearance, finish, extra_pad, budget)
        if cells <= budget:
            break
        if not auto and pitch >= 2.0:
            raise ValueError(f"Grille locale trop grande ({cells:,} voxels) : agrandissez le pas voxel ou réduisez la zone")
        if pitch >= 2.5:
            raise ValueError(f"Grille locale trop grande ({cells:,} voxels) : vérifiez la sélection")
        pitch = min(2.5, max(pitch + 0.01, math.ceil(pitch * (cells / budget) ** (1.0 / 3.0) * 100) / 100))
    _jc()
    inside = ~mask if skip is None else (~mask & ~skip)
    near = np.all(v[f].max(axis=1) >= origin - pitch, axis=1) & np.all(v[f].min(axis=1) <= upper + pitch, axis=1)
    nrm = _zone_geometry(v, f)[0]
    sp_sel, own_sel = _zone_seed_points(v, f, mask, pitch, True)
    sp_rest, own_rest = _zone_seed_points(v, f, inside & near, pitch, True)
    keep, wall = _zone_twin_filter(sp_sel, nrm[own_sel], sp_rest, nrm[own_rest], depth + 3 * pitch)
    sp_rest = sp_rest[keep]
    if wall is not None:
        depth = min(depth, 2.0 * wall + 2 * pitch)
    dist = []
    for k, sp in enumerate((sp_sel, sp_rest)):
        _jc()
        seeds = np.zeros(tuple(shape), dtype=bool)
        idx = np.rint((sp - origin) / pitch).astype(np.int64) if len(sp) else np.zeros((0, 3), dtype=np.int64)
        ok = np.all((idx >= 0) & (idx < shape), axis=1)
        seeds[tuple(idx[ok].T)] = True
        if not seeds.any():
            if k == 1 and skip is not None:
                dist.append(np.full(tuple(shape), 1e4, dtype=np.float32))
                continue
            raise ValueError("Pas de frontière de sélection dans la grille locale")
        dist.append(distance_transform_edt(~seeds, sampling=pitch).astype(np.float32))
        del seeds
    ds, dr = dist
    del dist
    side = (dr - ds) * 0.5
    raw = np.minimum(side, depth + 0.5 * pitch - ds)
    del side
    field = gaussian_filter(raw, 0.65)
    if finish > 0:
        _jc()
        smooth = gaussian_filter(raw, max(0.65, finish / pitch))
        weight = np.clip(np.minimum(ds, dr) / max(2 * pitch, finish), 0, 1)
        field = field + (smooth - field) * weight
        del smooth, weight
    del raw, ds, dr
    region = field > 0
    del field
    if not region.any():
        raise ValueError("Volume de découpe vide : augmentez la profondeur ou sélectionnez une zone plus grande")
    _jc()
    signed = (distance_transform_edt(region, sampling=pitch) - distance_transform_edt(~region, sampling=pitch)).astype(np.float32)
    signed -= np.sign(signed) * pitch * 0.5
    signed = gaussian_filter(signed, max(0.5, finish / pitch * 0.55))
    del region
    tools = []
    for offset in ((0.0,) if clearance == 0 else (0.0, clearance)):
        _jc()
        a = signed + offset
        if any(np.take(a, [0, -1], axis=ax).max() > 0 for ax in range(3)):
            raise _ZoneGridEdge("Volume de découpe touche la limite de grille")
        vv, ff, _n, _val = marching_cubes(a, level=0.0, spacing=(pitch, pitch, pitch), allow_degenerate=False)
        vv = vv.astype(np.float64) + origin
        m = trimesh.Trimesh(vv, ff, process=True)
        m.fix_normals()
        if not m.is_volume:
            raise ValueError("Outil de découpe local non étanche")
        if len(m.split(only_watertight=False)) != 1:
            raise _ZoneFragment("Outil de découpe fragmenté : réduisez le lissage ou corrigez la sélection")
        tools.append(m)
    del signed
    if clearance == 0:
        tools.append(tools[0])
    return tools, pitch


def _zone_cutters(v, f, mask, pitch, depth, clearance, finish, auto, skip=None):
    """Outils de découpe locaux : avec reprise automatique (grille agrandie si l'outil touche sa limite, lissage plus fort s'il est fragmenté)."""
    extra, fin, last = 0.0, float(finish), None
    for attempt in range(4):
        _jc()
        try:
            tools, real = _zone_cutter_once(v, f, mask, pitch, depth, clearance, fin, auto, extra, skip)
            return tools, real, fin
        except _ZoneGridEdge as e:
            last = e
            extra += max(depth, 2.0) * (2 ** attempt)
        except _ZoneFragment as e:
            last = e
            fin = min(2.0, fin + 0.5)
    raise ValueError(str(last))


def _zone_adopt(body, c1, piece, comps, clearance, vb):
    """Petits fragments détachés du corps par la découpe (nervures ou bords de paroi coupés de leur support) : s'ils touchent la pièce ou son jeu, ils lui sont rattachés au lieu de flotter à côté du corps. Renvoie la pièce complétée et les composantes restantes."""
    from manifold3d import Manifold
    main = max(comps, key=_vol)
    floor = max(1.0, 1e-4 * vb)
    limit = min(0.02 * vb, 0.1 * _vol(piece))
    gap = (body ^ c1) - piece
    left, joined = [], piece
    for c in comps:
        v = _vol(c)
        if c is main or v < floor or v >= limit:
            left.append(c)
            continue
        try:
            b = c.bounding_box()
            pad = clearance + 0.6
            box = Manifold.cube((b[3] - b[0] + 2 * pad, b[4] - b[1] + 2 * pad, b[5] - b[2] + 2 * pad)).translate((b[0] - pad, b[1] - pad, b[2] - pad))
            trial = joined + c + (gap ^ box)
            ok = len(trial.decompose()) == 1
        except Exception:
            ok = False
        if ok:
            joined = trial
        else:
            left.append(c)
    return joined, left


def _zone_manifold(m):
    return _solid(np.asarray(m.vertices, dtype=float), np.asarray(m.faces, dtype=np.int64))


def _compose(parts):
    """Réunit des solides disjoints, quelle que soit la version de manifold3d (Manifold.compose n'existe pas partout)."""
    from manifold3d import Manifold
    if hasattr(Manifold, 'compose'):
        return Manifold.compose(list(parts))
    out = parts[0]
    for c in parts[1:]:
        out = out + c
    return out


def _zone_lock(body, piece, rest, depth, clearance, count, planar=False):
    """Verrouillage par ergots : des bossettes sphériques du corps entrent dans des alvéoles de la pièce, posées sur la face de jonction ; l'un des ergots est plus gros (détrompeur) pour n'assembler la pièce que dans un sens."""
    from manifold3d import Manifold
    from scipy.spatial import cKDTree
    if count < 1 or depth < 3.0:
        return piece, rest, 0
    bv, bf = _unsolid(body)
    surf = np.vstack([bv, bv[bf].mean(axis=1)])
    pv, pf = _unsolid(piece)
    tri = pv[pf]
    ctr = tri.mean(axis=1)
    nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(nrm, axis=1)
    dist = cKDTree(surf).query(ctr)[0]
    r = float(np.clip(0.2 * depth, 0.6, 1.6))
    ok = np.zeros(len(ctr), dtype=bool)
    if planar:
        base = (dist >= 0.8) & (area > 1e-9)
        if base.sum() < count:
            return piece, rest, 0
        r = float(np.clip(min(0.2 * depth, 0.6 * float(np.percentile(dist[base], 90))), 0.5, 1.6))
        ok = base & (dist >= max(r + clearance + 0.3, 0.6 * float(np.percentile(dist[base], 95))))
    else:
        for k in (0.8, 0.65, 0.5):
            ok = (dist >= k * depth) & (area > 1e-9)
            if ok.sum() >= 3 * count:
                break
    if ok.sum() < count:
        return piece, rest, 0
    cand = ctr[ok]
    w = area[ok]
    first = int(np.argmax(np.linalg.norm(cand - np.average(cand, axis=0, weights=w), axis=1)))
    chosen = [first]
    dmin = np.linalg.norm(cand - cand[first], axis=1)
    for _ in range(count - 1):
        nxt = int(np.argmax(dmin))
        if dmin[nxt] < 4 * r:
            break
        chosen.append(nxt)
        dmin = np.minimum(dmin, np.linalg.norm(cand - cand[nxt], axis=1))
    bumps, pits = rest, piece
    n = 0
    for i, ci in enumerate(chosen):
        rr = r * (1.5 if (i == len(chosen) - 1 and len(chosen) > 1) else 1.0)
        c = cand[ci].tolist()
        bumps = bumps + Manifold.sphere(rr, 24).translate(c)
        pits = pits - Manifold.sphere(rr + clearance + 0.05, 24).translate(c)
        n += 1
    if bumps.is_empty() or pits.is_empty() or len(pits.decompose()) != 1 or len(bumps.decompose()) != len(rest.decompose()):
        return piece, rest, 0
    return pits, bumps, n


def _zone_cut_plane(st, mask, plane, depth, clearance, lock=0):
    """Coupe plane : la pièce est ce que le plan sépare du corps, du côté de la zone choisie (seule la partie reliée à la zone) ; le jeu est pris sur la face plane de la pièce."""
    from manifold3d import Manifold
    from scipy.spatial import cKDTree
    if np.any(mask & st['consumed']):
        raise ValueError("Sélection déjà découpée : choisissez une autre région")
    axis, coord = int(plane['axis']), float(plane['coord'])
    body = st['body']
    f, v = st['f'], st['v']
    cen = v[f[mask]].mean(axis=1)
    sign = -1.0 if float(cen[:, axis].mean()) < coord else 1.0
    bv, _bf = _unsolid(body)
    lo, hi = bv.min(axis=0) - 2.0, bv.max(axis=0) + 2.0

    def half(c):
        a, b = (lo.copy(), hi.copy())
        if sign < 0:
            b[axis] = c
        else:
            a[axis] = c
        return Manifold.cube((b - a).tolist()).translate(a.tolist())

    full = body ^ half(coord)
    comps = [c for c in full.decompose() if _vol(c) >= 0.05]
    if not comps:
        raise ValueError("Le plan ne détache aucune pièce ici : déplacez l'anneau")
    sample = cen if len(cen) <= 4000 else cen[np.linspace(0, len(cen) - 1, 4000).astype(int)]
    best, score = None, -1
    for c in comps:
        cv, _cf = _unsolid(c)
        near = int((cKDTree(cv).query(sample)[0] <= 0.8).sum())
        if near > score:
            best, score = c, near
    if best is None or score == 0:
        raise ValueError("Le plan ne détache pas la zone choisie : déplacez l'anneau")
    rest = body - best
    piece = best if clearance <= 0 else best ^ half(coord + sign * clearance)
    if piece.is_empty() or _vol(piece) < 0.05:
        raise ValueError("Pièce vide : déplacez l'anneau ou réduisez le jeu")
    parts = sorted(piece.decompose(), key=_vol, reverse=True)
    if len(parts) > 1:
        if any(_vol(c) > 0.01 * _vol(parts[0]) for c in parts[1:]):
            raise _ZoneFragment("Pièce fragmentée par le jeu : le plan passe par une partie trop fine (liaison de moins de 0,3 mm) ; déplacez l'anneau de quelques millimètres ou réduisez le jeu")
        piece = parts[0]
    vb = _vol(body)
    comps_r = rest.decompose() if not rest.is_empty() else []
    kept = [c for c in comps_r if _vol(c) >= max(1.0, 1e-4 * vb)]
    if not kept:
        raise ValueError("La découpe emporterait tout le corps restant")
    dust = sum(_vol(c) for c in comps_r) - sum(_vol(c) for c in kept)
    if len(kept) != len(comps_r):
        rest = _compose(kept)
    nlock = 0
    if lock:
        try:
            piece, rest, nlock = _zone_lock(body, piece, rest, depth, clearance, lock, True)
        except Exception as e:
            app_logger.warning(f"[Découpe 3D] verrouillage ignoré : {e}")
    gap = max(vb - _vol(piece) - _vol(rest) - dust, 0.0)
    return piece, rest, {'pitch': 0.0, 'finish': 0.0, 'removed_gap_mm3': round(gap, 2), 'dust_mm3': round(dust, 3), 'lock': nlock, 'flat': True}


def _umbrella_tool(umb, st, mask):
    """Solide « au-dessus du parapluie » : nervures du centre aux points du contour, avec un coude réglable sur chaque nervure ; la surface est prolongée vers l'extérieur pour couvrir tout le côté détaché."""
    from manifold3d import Manifold, Mesh
    P = np.asarray(umb['points'], dtype=float).reshape(-1, 3) + st['center']
    n = len(P)
    if n < 3 or n > 240:
        raise ValueError("Parapluie : le contour doit avoir entre 3 et 240 points")
    C = np.asarray(umb['center'], dtype=float).reshape(3) + st['center']
    N = np.asarray(umb['normal'], dtype=float).reshape(3)
    nl = float(np.linalg.norm(N))
    if nl < 1e-9:
        raise ValueError("Parapluie : axe invalide")
    N = N / nl
    el = umb.get('ribs') or []
    if len(el) != n:
        raise ValueError("Parapluie : réglages des nervures incomplets")
    t = np.array([min(max(float(r.get('t', 0.5)), 0.05), 0.95) for r in el])
    e = np.array([float(r.get('e', 0.0)) for r in el])
    cen = st['v'][st['f'][mask]].mean(axis=1).mean(axis=0)
    d = N if float(np.dot(cen - C, N)) >= 0 else -N
    M = C + t[:, None] * (P - C) + e[:, None] * N
    size = float(np.linalg.norm(st['v'].max(axis=0) - st['v'].min(axis=0)))
    out = P + (P - M) * 6.0
    big = size * 2.0
    top_out = out + d * big
    top_c = C + d * big
    verts = np.vstack([P, M, [C], out, top_out, [top_c]])
    iP, iM, iC, iO, iT, iTC = 0, n, 2 * n, 2 * n + 1, 3 * n + 1, 4 * n + 1
    tris = []
    for i in range(n):
        j = (i + 1) % n
        tris += [(iC, iM + i, iM + j), (iM + i, iP + i, iP + j), (iM + i, iP + j, iM + j),
                 (iP + i, iO + i, iO + j), (iP + i, iO + j, iP + j),
                 (iO + i, iT + i, iT + j), (iO + i, iT + j, iO + j),
                 (iTC, iT + j, iT + i)]
    f = np.asarray(tris, dtype=np.int64)
    tri = verts[f]
    vol = float(np.einsum('ij,ij->i', tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum()) / 6.0
    if vol < 0:
        f = f[:, ::-1]
    tool = Manifold(Mesh(vert_properties=np.ascontiguousarray(verts, dtype=np.float32), tri_verts=np.ascontiguousarray(f, dtype=np.uint32)))
    if tool.is_empty():
        raise ValueError("Parapluie invalide : le contour se croise vu depuis l'axe ; déplacez un point ou un coude")
    return tool, d


def _umbrella_sleeve(umb, st, mask, clearance):
    """Fourreau : l'empreinte des faces choisies vue le long de l'axe du parapluie, prolongée de part et d'autre ; la pièce ne contient que ce qui se trouve dans cette empreinte, les autres zones restent intactes."""
    import shapely
    from shapely.geometry import MultiPolygon
    from shapely.geometry.polygon import orient
    from manifold3d import Manifold, CrossSection, JoinType
    C = np.asarray(umb['center'], dtype=float).reshape(3) + st['center']
    N = np.asarray(umb['normal'], dtype=float).reshape(3)
    N = N / float(np.linalg.norm(N))
    h = np.array([0.0, 0.0, 1.0]) if abs(N[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    u = np.cross(N, h)
    u /= np.linalg.norm(u)
    w = np.cross(N, u)
    tri = st['v'][st['f'][mask]]
    xy = np.stack([(tri - C) @ u, (tri - C) @ w], axis=2)
    xy = np.concatenate([xy, xy[:, :1, :]], axis=1)
    polys = shapely.polygons(xy)
    polys = polys[shapely.area(polys) > 1e-9]
    if len(polys) == 0:
        raise ValueError("Empreinte de la sélection vide")
    foot = shapely.union_all(polys).buffer(1.0, join_style=2)
    geoms = list(foot.geoms) if isinstance(foot, MultiPolygon) else [foot]
    rings = []
    for g in geoms:
        g = orient(g, 1.0)
        rings.append(list(g.exterior.coords)[:-1])
        for r in g.interiors:
            rings.append(list(r.coords)[:-1])
    cs = CrossSection(rings)
    if cs.is_empty():
        raise ValueError("Empreinte de la sélection invalide")
    big = float(np.linalg.norm(st['v'].max(axis=0) - st['v'].min(axis=0))) * 3.0
    mat = np.column_stack([u, w, N, C]).tolist()

    def solid(c):
        return Manifold.extrude(c, 2 * big).translate([0, 0, -big]).transform(mat)
    c0 = solid(cs)
    c1 = c0 if clearance <= 0 else solid(cs.offset(clearance, JoinType.Miter))
    return c0, c1


def _zone_cut_umbrella(st, mask, umb, depth, clearance, lock=0, restrict=False, pitch=0.6, finish=0.5):
    """Coupe nette suivant le contour : la surface de coupe est le parapluie (facettes planes), la pièce est ce qui est au-dessus, du côté de la zone choisie."""
    from scipy.spatial import cKDTree
    if np.any(mask & st['consumed']):
        raise ValueError("Sélection déjà découpée : choisissez une autre région")
    body = st['body']
    f, v = st['f'], st['v']
    cen = v[f[mask]].mean(axis=1)
    tool, d = _umbrella_tool(umb, st, mask)
    tool = tool.as_original()
    c1 = None
    if restrict:
        c0, c1 = _umbrella_sleeve(umb, st, mask, clearance)
        full = (body ^ tool) ^ c0
    else:
        full = body ^ tool
    comps = [c for c in full.decompose() if _vol(c) >= 0.05]
    if not comps:
        raise ValueError("Le parapluie ne détache aucune pièce ici : réglez les coudes ou le contour")
    e0 = v[f[mask][:, 0]] - v[f[mask][:, 1]]
    tol = max(0.8, 1.2 * float(np.median(np.linalg.norm(e0, axis=1))))
    sample = cen if len(cen) <= 4000 else cen[np.linspace(0, len(cen) - 1, 4000).astype(int)]
    best, score = None, -1
    for c in comps:
        cv, _cf = _unsolid(c)
        near = int((cKDTree(cv).query(sample)[0] <= tol).sum())
        if near > score:
            best, score = c, near
    if best is None or score == 0:
        raise ValueError("Le parapluie ne détache pas la zone choisie : réglez les coudes ou le contour")
    if restrict:
        rest = body - (tool ^ c1)
        crumbs = [c for c in comps if c is not best]
        if crumbs:
            rest = rest + (_compose(crumbs) if len(crumbs) > 1 else crumbs[0])
    else:
        rest = body - best
    piece = best if clearance <= 0 else best ^ tool.translate((d * clearance).tolist())
    if piece.is_empty() or _vol(piece) < 0.05:
        raise ValueError("Pièce vide : réglez les coudes ou réduisez le jeu")
    parts = sorted(piece.decompose(), key=_vol, reverse=True)
    if len(parts) > 1:
        if any(_vol(c) > 0.01 * _vol(parts[0]) for c in parts[1:]):
            raise _ZoneFragment("Pièce fragmentée par le jeu : la coupe passe par une partie trop fine ; réglez les coudes ou réduisez le jeu")
        piece = parts[0]
    vb = _vol(body)
    comps_r = rest.decompose() if not rest.is_empty() else []
    kept = [c for c in comps_r if _vol(c) >= max(1.0, 1e-4 * vb)]
    if not kept:
        raise ValueError("La découpe emporterait tout le corps restant")
    dust = sum(_vol(c) for c in comps_r) - sum(_vol(c) for c in kept)
    if len(kept) != len(comps_r):
        rest = _compose(kept)
    nlock = 0
    if lock:
        try:
            piece, rest, nlock = _zone_lock(body, piece, rest, depth, clearance, lock, True)
        except Exception as e:
            app_logger.warning(f"[Découpe 3D] verrouillage ignoré : {e}")
    gap = max(vb - _vol(piece) - _vol(rest) - dust, 0.0)
    return piece, rest, {'pitch': 0.0, 'finish': 0.0, 'removed_gap_mm3': round(gap, 2), 'dust_mm3': round(dust, 3), 'lock': nlock, 'flat': True, 'cut_id': tool.original_id()}


def _orient_dir(m, n, origin, sign=1):
    if sign < 0:
        m = m.rotate([180, 0, 0])
    R = _rot_to_z(n).T
    return m.transform(np.hstack([R, np.asarray(origin, dtype=float).reshape(3, 1)]).tolist())


def _zone_joints(piece, rest, cut_id, spec, clearance):
    """Connecteurs sur la surface de coupe d'une zone : points choisis loin des bords de la face de coupe, axe = normale locale de la coupe."""
    from manifold3d import Manifold
    from scipy.spatial import cKDTree
    mode, shape = spec['mode'], spec['shape']
    size, length, clear = spec['size'], spec['length'], spec['clearance']
    embed = 1.5
    mesh = piece.to_mesh()
    V = np.asarray(mesh.vert_properties, dtype=float)[:, :3]
    T = np.asarray(mesh.tri_verts, dtype=np.int64)
    cut = np.zeros(len(T), dtype=bool)
    ids = list(mesh.run_original_id)
    idx = list(mesh.run_index)
    for r, rid in enumerate(ids):
        if rid == cut_id:
            cut[idx[r] // 3:idx[r + 1] // 3] = True
    if not cut.any() or cut.all():
        return piece, rest, [], 0
    tri = V[T]
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(cr, axis=1) / 2.0
    nrm = cr / np.maximum(2 * area, 1e-12)[:, None]
    ctr = tri.mean(axis=1)
    bverts = np.intersect1d(np.unique(T[cut]), np.unique(T[~cut]))
    if len(bverts) == 0:
        return piece, rest, [], 0
    bt = cKDTree(V[bverts])
    cand = np.flatnonzero(cut & (area > 1e-6))
    if len(cand) > 600:
        cand = cand[np.argsort(-area[cand])[:600]]
    margin = bt.query(ctr[cand])[0]
    need = size / 2.0 + clear + 1.0
    ok = margin >= need
    if not ok.any():
        return piece, rest, [], 0
    cand, margin = cand[ok], margin[ok]
    total = float(area[cut].sum())
    want = 1 if total < 150 else 2 if total < 500 else 3
    order = np.argsort(-margin)
    chosen = []
    for k in order:
        p = ctr[cand[k]]
        if all(np.linalg.norm(p - q) >= 2.5 * size for q, _n in chosen):
            chosen.append((p, nrm[cand[k]]))
        if len(chosen) >= want:
            break
    made, dowels = 0, []
    for p, n in chosen:
        _jc()
        try:
            if mode == 'peg':
                peg = _orient_dir(_peg(shape, size, length, embed), n, p)
                probe = _orient_dir(Manifold.extrude(_profile(shape, size * 0.9), embed).translate([0, 0, -embed]), n, p)
                out = _orient_dir(Manifold.extrude(_profile(shape, size * 0.9), length * 0.8), n, p)
                if (piece ^ probe).volume() < 0.7 * probe.volume() or (rest ^ out).volume() < 0.7 * out.volume():
                    continue
                piece = piece + peg
                rest = rest - _orient_dir(_hole(shape, size, length + 0.5, clear), n, p)
            else:
                depth = length if mode == 'dowel' else spec['magnet_depth']
                sh = shape if mode == 'dowel' else 'round'
                pa = _orient_dir(_hole(sh, size, depth, clear), n, p, -1)
                pb = _orient_dir(_hole(sh, size, depth, clear), n, p, 1)
                if (piece ^ pa).volume() < 0.5 * pa.volume() or (rest ^ pb).volume() < 0.5 * pb.volume():
                    continue
                piece = piece - pa
                rest = rest - pb
                if mode == 'dowel':
                    dowels.append(_dowel(shape, size, length, clear))
            made += 1
        except Exception as e:
            app_logger.warning(f"[Découpe 3D] connecteur de zone ignoré : {e}")
    return piece, rest, dowels, made


def _closest_on_tris(P, A, B, C):
    ab, ac, ap = B - A, C - A, P - A
    d1, d2 = np.einsum('ij,ij->i', ab, ap), np.einsum('ij,ij->i', ac, ap)
    bp = P - B
    d3, d4 = np.einsum('ij,ij->i', ab, bp), np.einsum('ij,ij->i', ac, bp)
    cp = P - C
    d5, d6 = np.einsum('ij,ij->i', ab, cp), np.einsum('ij,ij->i', ac, cp)
    vc = d1 * d4 - d3 * d2
    vb = d5 * d2 - d1 * d6
    va = d3 * d6 - d5 * d4
    den = va + vb + vc
    den = np.where(np.abs(den) < 1e-18, 1e-18, den)
    v_, w_ = vb / den, vc / den
    q = A + ab * v_[:, None] + ac * w_[:, None]
    c1 = (d1 <= 0) & (d2 <= 0)
    q = np.where(c1[:, None], A, q)
    c2 = (d3 >= 0) & (d4 <= d3)
    q = np.where(c2[:, None], B, q)
    c3 = (d6 >= 0) & (d5 <= d6)
    q = np.where(c3[:, None], C, q)
    e1 = (vc <= 0) & (d1 >= 0) & (d3 <= 0)
    t1 = d1 / np.where(np.abs(d1 - d3) < 1e-18, 1e-18, d1 - d3)
    q = np.where(e1[:, None], A + ab * t1[:, None], q)
    e2 = (vb <= 0) & (d2 >= 0) & (d6 <= 0)
    t2 = d2 / np.where(np.abs(d2 - d6) < 1e-18, 1e-18, d2 - d6)
    q = np.where(e2[:, None], A + ac * t2[:, None], q)
    e3 = (va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0)
    t3 = (d4 - d3) / np.where(np.abs((d4 - d3) + (d5 - d6)) < 1e-18, 1e-18, (d4 - d3) + (d5 - d6))
    q = np.where(e3[:, None], B + (C - B) * t3[:, None], q)
    return q


def _zone_full_surface(st):
    if '_full' not in st:
        from scipy.spatial import cKDTree
        mesh = st['solid'].to_mesh()
        V = np.array(mesh.vert_properties[:, :3], dtype=float)
        F = np.array(mesh.tri_verts, dtype=np.int64)
        st['_full'] = (V, F, cKDTree(V[F].mean(axis=1)))
    return st['_full']


def _refine_contour(st, R):
    """Contour (points relatifs au centre) densifié puis posé exactement sur la surface du modèle d'origine (maillage complet, pas l'allégé)."""
    V, F, tree = _zone_full_surface(st)
    W = R + st['center']
    k = len(W)
    seg = np.linalg.norm(np.roll(W, -1, axis=0) - W, axis=1)
    total = float(seg.sum())
    h = max(0.1, 0.002 * float(max(st['size'])), total / max(1, 700 - k))
    pts = []
    for i in range(k):
        n = max(1, int(math.ceil(seg[i] / h)))
        a, b = W[i], W[(i + 1) % k]
        for j in range(n):
            pts.append(a + (b - a) * (j / n))
    Q = np.asarray(pts)
    _d, cand = tree.query(Q, k=min(8, len(F)))
    cand = np.asarray(cand).reshape(len(Q), -1)
    best = None
    bd = np.full(len(Q), 1e18)
    for c in range(cand.shape[1]):
        t = F[cand[:, c]]
        q = _closest_on_tris(Q, V[t[:, 0]], V[t[:, 1]], V[t[:, 2]])
        d = np.linalg.norm(q - Q, axis=1)
        if best is None:
            best = q.copy()
        m = d < bd
        best[m] = q[m]
        bd[m] = d[m]
    return best - st['center']


def _zone_loops(f, v, mask):
    """Contours fermés de la sélection, du plus long au plus court : chaque arête de bord est suivie par la suivante le long du même coin de surface (rotation autour du sommet), si bien qu'un sommet de jonction ne morcelle pas le contour extérieur en fragments."""
    fm = np.asarray(f)[mask]
    if not len(fm):
        return []
    nv = int(np.asarray(f).max()) + 1
    fl = fm.astype(np.int64)
    ka = np.concatenate([fl[:, 0] * nv + fl[:, 1], fl[:, 1] * nv + fl[:, 2], fl[:, 2] * nv + fl[:, 0]])
    third = dict(zip(ka.tolist(), np.concatenate([fl[:, 2], fl[:, 0], fl[:, 1]]).tolist()))
    bnd = [k for k in third if (k % nv) * nv + (k // nv) not in third]
    cap = len(fm) + 4

    def succ(k):
        u, w = divmod(k, nv)
        c = third[k]
        for _ in range(cap):
            r = c * nv + w
            if r not in third:
                return w * nv + c
            c = third[r]
        return None

    nxt = {}
    for k in bnd:
        nxt[k] = succ(k)
    seen = set()
    res = []
    for k0 in bnd:
        if k0 in seen:
            continue
        loop = []
        k = k0
        closed = False
        while k is not None and k not in seen:
            seen.add(k)
            loop.append(k // nv)
            k = nxt.get(k)
            if k == k0:
                closed = True
                break
        if closed and len(loop) >= 3:
            pts = v[np.asarray(loop)]
            res.append((float(np.linalg.norm(np.roll(pts, -1, axis=0) - pts, axis=1).sum()), np.asarray(loop, dtype=np.int64)))
    res.sort(key=lambda x: -x[0])
    return res


def _zone_longest_loop(f, v, mask):
    r = _zone_loops(f, v, mask)
    return r[0][1] if r else []


def _loop_frame(P):
    C = P.mean(axis=0)
    N = np.zeros(3)
    for i in range(len(P)):
        N += np.cross(P[i] - C, P[(i + 1) % len(P)] - C)
    nl = float(np.linalg.norm(N))
    return C, (N / nl if nl > 1e-12 else N)


def _zone_ring(st, mask):
    """Zone qui enveloppe un axe (bande autour d'un membre, manchette, jambe entière) : les normales de la surface sont réparties autour d'un axe.
    Renvoie (axe, bas, haut) le long de cet axe, ou None pour une zone qui s'extrude droit (surface presque plane vue de l'axe)."""
    v, f = st['v'], st['f']
    tri = v[f[mask]]
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ar = np.linalg.norm(cr, axis=1)
    keep = ar > 1e-12
    if int(keep.sum()) < 8:
        return None
    nrm = cr[keep] / ar[keep][:, None]
    w = ar[keep] / float(ar[keep].sum())
    M = (nrm * w[:, None]).T @ nrm
    ev, evec = np.linalg.eigh(M)
    if not (ev[0] < 0.08 and ev[1] > 0.22):
        return None
    axis = evec[:, 0]
    pr = tri[keep].reshape(-1, 3) @ axis
    lo, hi = float(np.percentile(pr, 1.0)), float(np.percentile(pr, 99.0))
    if hi - lo < 0.5:
        return None
    return axis, lo, hi


def _smooth_loop(R, maxpts=600):
    """Remplace un contour en escalier (arêtes du maillage) par une courbe régulière : rééchantillonnage régulier puis lissage de Taubin (sans rétrécissement) qui ne garde que les ondulations de plus de 3 mm environ."""
    R = np.asarray(R, dtype=float)
    seg = np.linalg.norm(np.roll(R, -1, axis=0) - R, axis=1)
    total = float(seg.sum())
    if total < 1.0 or len(R) < 8:
        return R
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    mm = int(np.clip(total / 0.35, 64, max(64, maxpts)))
    t = np.linspace(0.0, total, mm, endpoint=False)
    U = np.column_stack([np.interp(t, cum, np.append(R[:, c], R[0, c])) for c in range(3)])
    h = total / mm
    for _ in range(int(np.clip(14 * (0.35 / h) ** 2, 4, 150))):
        U = U + 0.5 * ((np.roll(U, 1, axis=0) + np.roll(U, -1, axis=0)) / 2.0 - U)
        U = U - 0.53 * ((np.roll(U, 1, axis=0) + np.roll(U, -1, axis=0)) / 2.0 - U)
    return U


def _umbrella_from_mask(st, mask, maxpts=40, exact=False):
    """Contour fermé de la sélection (le plus long) rééchantillonné et lissé, avec un parapluie plan : coupe nette de part en part le long de la limite de la zone."""
    f, v = st['f'], st['v']
    best = _zone_longest_loop(f, v, mask)
    if len(best) < 3:
        raise ValueError("Le contour de la sélection n'est pas fermé : décochez « Coupe nette » ou ajustez la sélection")
    P = v[np.asarray(best)] - st['center']
    k = len(P)
    seg = np.linalg.norm(np.roll(P, -1, axis=0) - P, axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    if exact and k <= maxpts:
        R = _refine_contour(st, P) if 'solid' in st else P
        m = len(R)
    else:
        m = int(maxpts if exact else min(maxpts, max(12, k // 4)))
        t = np.linspace(0, total, m, endpoint=False)
        R = np.column_stack([np.interp(t, cum, np.append(P[:, c], P[0, c])) for c in range(3)])
    if exact:
        R = _smooth_loop(R, maxpts)
        R = _stick_to_surface(st, R + st['center']) - st['center']
        m = len(R)
    if not exact:
        w = max(1, int(m * 0.06))
        for _ in range(3):
            R = (np.roll(R, w, axis=0) + R + np.roll(R, -w, axis=0)) / 3.0
    C = R.mean(axis=0)
    N = np.zeros(3)
    for i in range(m):
        N += np.cross(R[i] - C, R[(i + 1) % m] - C)
    nl = float(np.linalg.norm(N))
    if nl < 1e-9:
        raise ValueError("Contour dégénéré")
    N /= nl
    return {'points': R.tolist(), 'center': C.tolist(), 'normal': N.tolist(), 'ribs': [{'t': 0.5, 'e': 0.0} for _ in range(m)]}


def _zone_pin(st, gm, umb, piece, rest, spec):
    from manifold3d import Manifold
    if umb:
        C = np.asarray(umb['center'], dtype=float).reshape(3) + st['center']
        N = np.asarray(umb['normal'], dtype=float).reshape(3)
    else:
        base = _umbrella_from_mask(st, gm)
        C = np.asarray(base['center'], dtype=float).reshape(3) + st['center']
        N = np.asarray(base['normal'], dtype=float).reshape(3)
    N = N / (float(np.linalg.norm(N)) or 1.0)
    cen = st['v'][st['f'][gm]].mean(axis=1).mean(axis=0)
    if float(np.dot(cen - C, N)) < 0:
        N = -N
    R = _frame(np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), N)
    M = np.hstack([R, C.reshape(3, 1)])

    def cyl(radius, height):
        return Manifold.cylinder(float(height), float(radius), float(radius), 64, True).transform(np.ascontiguousarray(M, dtype=float))

    r, h, cl = spec['diameter'] / 2.0, spec['height'], spec['clearance']
    body = st['body']
    inner = cyl(r, h) ^ body
    if inner.is_empty() or _vol(inner) < 0.05:
        raise ValueError("Cylindre : l'axe central de la coupe est en dehors du modèle, déplacez le centre du contour")
    hole = cyl(r + cl, h + 2.0 * cl)
    if spec['owner'] == 'rest':
        rest, piece = rest + inner, piece - hole
        other = piece
    else:
        piece, rest = piece + inner, rest - hole
        other = rest
    parts = sorted(other.decompose(), key=_vol, reverse=True)
    if not parts:
        raise ValueError("Cylindre : le creusement ne laisse rien de l'autre pièce, réduisez le diamètre ou la hauteur")
    if len(parts) > 1 and any(_vol(c) > 0.01 * _vol(parts[0]) for c in parts[1:]):
        raise ValueError("Cylindre : le creusement sépare l'autre pièce en plusieurs morceaux, réduisez le diamètre ou la hauteur")
    if len(parts) > 1:
        if spec['owner'] == 'rest':
            piece = parts[0]
        else:
            rest = parts[0]
    return piece, rest


def _extrude_frame(normal):
    n = np.asarray(normal, dtype=float).reshape(3)
    n = n / (float(np.linalg.norm(n)) or 1.0)
    return _frame(np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), n)


def _shrink_section(cs, pct):
    from manifold3d import JoinType
    if float(pct) > 100.001:
        return cs.offset(float(pct) - 100.0, JoinType.Round, 2.0, 32)
    p = max(0.0, min(100.0, float(pct))) / 100.0
    if p >= 0.999:
        return cs
    box = cs.bounds()
    hi = 0.5 * max(box[2] - box[0], box[3] - box[1])
    lo = 0.0
    for _ in range(14):
        mid = 0.5 * (lo + hi)
        if cs.offset(-mid, JoinType.Round, 2.0, 16).is_empty():
            hi = mid
        else:
            lo = mid
    out = cs.offset(-(1.0 - p) * lo, JoinType.Round, 2.0, 32)
    if out.is_empty():
        raise ValueError("Extrusion : largeur trop faible, le contour disparaît")
    return out


_SHAPES = ('contour', 'circle', 'square', 'hexagon')


def _shape_section(cs, shape, pct):
    from manifold3d import CrossSection, JoinType
    if shape not in ('circle', 'square', 'hexagon'):
        return _shrink_section(cs, pct)
    p = max(0.0, min(100.0, float(pct))) / 100.0
    box = cs.bounds()
    hi = 0.5 * max(box[2] - box[0], box[3] - box[1])
    lo = 0.0
    for _ in range(14):
        mid = 0.5 * (lo + hi)
        if cs.offset(-mid, JoinType.Round, 2.0, 16).is_empty():
            hi = mid
        else:
            lo = mid
    core = cs.offset(-0.98 * lo, JoinType.Round, 2.0, 16).to_polygons()
    if not core:
        raise ValueError("Extrusion : contour trop fin pour cette forme")
    q = max(core, key=len)
    x, y = q[:, 0], q[:, 1]
    x2, y2 = np.roll(x, -1), np.roll(y, -1)
    cr = x * y2 - x2 * y
    a6 = 3.0 * float(cr.sum())
    if abs(a6) > 1e-9:
        cx = float(((x + x2) * cr).sum()) / a6
        cy = float(((y + y2) * cr).sum()) / a6
    else:
        cx, cy = float(x.mean()), float(y.mean())
    allp = np.vstack(cs.to_polygons())
    ctr = allp - allp.mean(axis=0)
    w, vec = np.linalg.eigh(ctr.T @ ctr)
    ang = float(np.degrees(np.arctan2(vec[1, 1], vec[0, 1])))
    r = max(lo * p, 0.3)
    if shape == 'circle':
        sh = CrossSection.circle(r, 64)
    elif shape == 'square':
        h = 1.3 * r
        sh = CrossSection.square((2 * h, 2 * h), True).rotate(ang)
    else:
        sh = CrossSection.circle(1.1 * r, 6).rotate(ang)
    sh = sh.translate((cx, cy)) ^ cs
    if sh.is_empty():
        raise ValueError("Extrusion : forme vide dans ce contour")
    return sh


def _extrude_tools(st, pts, normal, depth, clearance, width=100.0, top_limit=None, shape='contour'):
    from manifold3d import CrossSection, Manifold, JoinType
    R = _extrude_frame(normal)
    P = np.asarray(pts, dtype=float).reshape(-1, 3) + st['center']
    if len(P) < 3 or len(P) > 700:
        raise ValueError("Extrusion : le contour doit avoir entre 3 et 700 points")
    local = P @ R
    poly = local[:, :2]
    area2 = float(np.sum(poly[:, 0] * np.roll(poly[:, 1], -1) - np.roll(poly[:, 0], -1) * poly[:, 1]))
    if abs(area2) < 1e-6:
        raise ValueError("Extrusion : contour dégénéré vu le long de l'axe")
    if area2 < 0:
        poly = poly[::-1]
    allz = st['v'] @ R[:, 2]
    floor = float(local[:, 2].mean()) - float(depth)
    top = float(allz.max()) + 2.0
    if top_limit is not None:
        top = min(top, float(top_limit))
    if top_limit is not None:
        top = max(top, floor + 0.5)
    if top - floor < 0.5:
        raise ValueError("Extrusion : profondeur trop grande, le plancher dépasse le modèle")

    def build(section, z0):
        m = Manifold.extrude(section, top - z0)
        M = np.hstack([R, (R[:, 2] * z0).reshape(3, 1)])
        return m.transform(np.ascontiguousarray(M, dtype=float))

    cs = CrossSection([np.ascontiguousarray(poly, dtype=float)])
    if cs.is_empty():
        raise ValueError("Extrusion : contour invalide, il se croise vu le long de l'axe")
    cs = _shape_section(cs, shape, width)
    plug = build(cs, floor).as_original()
    if clearance > 0:
        hole = build(cs.offset(float(clearance), JoinType.Round, 2.0, 24), floor - float(clearance))
    else:
        hole = plug
    return plug, hole, R[:, 2]


def _trim_below(m, nu, plane):
    nrm = (-np.asarray(nu, dtype=float)).tolist()
    if hasattr(m, 'trim_by_plane'):
        return m.trim_by_plane(nrm, -float(plane))
    return m.trim_by(nrm, -float(plane))


def _height_solid(L, reach_pad, c):
    from scipy.interpolate import RBFInterpolator
    from manifold3d import Manifold, Mesh
    poly = L[:, :2]
    h = L[:, 2]
    idx = np.linspace(0, len(L) - 1, min(len(L), 200)).astype(int)
    rbf = RBFInterpolator(poly[idx], h[idx], kernel='thin_plate_spline', smoothing=1.0)
    lo = poly.min(axis=0) - reach_pad
    hi = poly.max(axis=0) + reach_pad
    step = max(0.8, float(max(hi - lo)) / 140.0)
    xs = np.arange(lo[0], hi[0] + step, step)
    ys = np.arange(lo[1], hi[1] + step, step)
    X, Y = np.meshgrid(xs, ys, indexing='ij')
    H = np.clip(rbf(np.column_stack([X.ravel(), Y.ravel()])), h.min() - 1.5, h.max() + 1.5).reshape(X.shape)
    nx, ny = X.shape
    z0 = float(h.min()) - 250.0
    top = np.column_stack([X.ravel(), Y.ravel(), H.ravel()])
    bot = np.column_stack([X.ravel(), Y.ravel(), np.full(nx * ny, z0)])
    V = np.vstack([top, bot]).astype(np.float32)
    off = nx * ny
    ii, jj = np.meshgrid(np.arange(nx - 1), np.arange(ny - 1), indexing='ij')
    a = (ii * ny + jj).ravel()
    b = ((ii + 1) * ny + jj).ravel()
    cc = ((ii + 1) * ny + jj + 1).ravel()
    d = (ii * ny + jj + 1).ravel()
    tris = [np.column_stack([a, b, cc]), np.column_stack([a, cc, d]), np.column_stack([a + off, cc + off, b + off]), np.column_stack([a + off, d + off, cc + off])]
    per = [(i_, 0) for i_ in range(nx)] + [(nx - 1, j_) for j_ in range(1, ny)] + [(i_, ny - 1) for i_ in range(nx - 2, -1, -1)] + [(0, j_) for j_ in range(ny - 2, 0, -1)]
    pid = np.array([p_[0] * ny + p_[1] for p_ in per])
    q = np.roll(pid, -1)
    tris.append(np.column_stack([pid, pid + off, q + off]))
    tris.append(np.column_stack([pid, q + off, q]))
    T = np.vstack(tris).astype(np.uint32)
    S = Manifold(Mesh(vert_properties=V, tri_verts=T))
    if S.is_empty():
        raise ValueError("Surface de coupe invalide")
    return S


def _cap_cut(st, mask, pts, n, nu, plane, depth, wpct, clearance, reach, shape='contour', prior=None, flip=False):
    from scipy.spatial import cKDTree
    from manifold3d import CrossSection, Manifold, JoinType
    body = st['body']
    f, v = st['f'], st['v']
    R = _extrude_frame(n)
    P = np.asarray(pts, dtype=float).reshape(-1, 3) + st['center']
    L = P @ R
    hmin, hmax = float(L[:, 2].min()), float(L[:, 2].max())
    follow = (hmax - hmin) > 0.6
    cen = v[f[mask]].mean(axis=1)
    pegged = depth > 0.0 or wpct < 99.9 or shape != 'contour'
    slab = None
    slab0 = None
    comps = []
    S = None
    M = np.ascontiguousarray(np.hstack([R, np.zeros((3, 1))]), dtype=float)
    c = max(float(clearance), 0.2)
    if follow:
        S = _height_solid(L, 8.0 + c + 3.0, c)
        poly = L[:, :2]
        if float(np.sum(poly[:, 0] * np.roll(poly[:, 1], -1) - np.roll(poly[:, 0], -1) * poly[:, 1])) < 0:
            poly = poly[::-1]
        base_cs = CrossSection([np.ascontiguousarray(poly, dtype=float)])
        band = S - S.translate((0.0, 0.0, -c))
        zb = hmin - 6.0
    for grow in (0.0, 0.75, 1.5, 2.5, 3.5, 4.5, 6.0, 8.0):
        if follow:
            prism = Manifold.extrude(base_cs.offset(grow + c, JoinType.Round, 2.0, 32), hmax - zb + 6.0).translate((0.0, 0.0, zb))
            slab = (prism ^ band).transform(M)
        else:
            slab = _trim_below(_extrude_tools(st, pts, n, 0.0, clearance, 100.0 + grow, plane + 1.0)[1], nu, plane)
        if slab0 is None and grow >= 0.75:
            slab0 = slab
        comps = [x for x in (body - slab).decompose() if _vol(x) >= 0.05]
        if len(comps) >= 2:
            break
    sep = len(comps) >= 2
    if slab0 is None:
        slab0 = slab
    peg = None
    hole_c = None
    if pegged and flip:
        lo = (hmin if follow else plane)
        plug1, hole1, _d = _extrude_tools(st, pts, -np.asarray(n, dtype=float), max(depth, 0.5), clearance, wpct if (wpct < 99.9 or shape != 'contour') else 100.0, -lo + c + 1.0, shape)
        peg = _trim_below(plug1, -nu, -(lo - c - 0.25))
        hole_c = _trim_below(hole1, -nu, -lo)
    elif pegged:
        top_lim = (hmax + 1.0) if follow else (plane + 1.0)
        plug1, hole1, _d = _extrude_tools(st, pts, n, max(depth, 0.5), clearance, wpct if (wpct < 99.9 or shape != 'contour') else 100.0, top_lim, shape)
        if follow:
            S_w = S.transform(M)
            peg = plug1 ^ S_w.translate(tuple((R[:, 2] * 0.25).tolist()))
            hole_c = hole1 ^ S_w
        else:
            peg = _trim_below(plug1, nu, plane + 0.25)
            hole_c = _trim_below(hole1, nu, plane)
    vb = _vol(body)
    e0 = v[f[mask][:, 0]] - v[f[mask][:, 1]]
    tol = max(0.8, 1.2 * float(np.median(np.linalg.norm(e0, axis=1))))
    sample = cen if len(cen) <= 4000 else cen[np.linspace(0, len(cen) - 1, 4000).astype(int)]
    rtree = cKDTree(v[np.unique(f[mask])])

    def attempt(base_cut, cid):
        cutter = base_cut if hole_c is None else base_cut + hole_c
        comps = [x for x in (body - cutter).decompose() if _vol(x) >= 0.05]
        if len(comps) < 2:
            return None
        best, score = None, -1
        for x in comps:
            cv, _cf = _unsolid(x)
            near = int((cKDTree(cv).query(sample)[0] <= tol).sum())
            if near > score:
                best, score = x, near
        if best is None or score < 0.5 * len(sample) or _vol(best) > 0.9 * vb:
            return None
        bv, _bf = _unsolid(best)
        if float((rtree.query(bv)[0] <= 1.0 * tol).mean()) < 0.45:
            return None
        others = [x for x in comps if x is not best]
        piece = best
        pgf = None
        if peg is not None and flip:
            pgf = body ^ peg
            if pgf.is_empty():
                pgf = None
        elif peg is not None:
            pg = body ^ peg
            if not pg.is_empty():
                piece = piece + pg
                pcs = piece.decompose()
                if len(pcs) > 1:
                    big = max(_vol(x) for x in pcs)
                    keep = [x for x in pcs if _vol(x) >= max(3.0, 0.02 * big)]
                    if len(keep) < len(pcs):
                        piece = _compose(keep)
        rest = _compose(others)
        if pgf is not None:
            rest = rest + pgf
        kept = [x for x in rest.decompose() if _vol(x) >= max(1.0, 1e-4 * vb)]
        if not kept:
            return None
        dust = _vol(rest) - sum(_vol(x) for x in kept)
        rest = _compose(kept)
        gap = max(vb - _vol(piece) - _vol(rest) - dust, 0.0)
        return piece, rest, {'pitch': 0.0, 'finish': 0.0, 'removed_gap_mm3': round(gap, 2), 'dust_mm3': round(dust, 3), 'lock': 0, 'flat': True, 'cut_id': cid, 'cap': True}

    res = attempt(slab, slab.as_original().original_id()) if sep else None
    if res is None:
        shell = _blob_shell(st, mask, R, M, (hmin if follow else plane) - 0.5 * c, c, prior)
        if shell is not None:
            res = attempt(slab0 + shell, None)
            if res is not None:
                res[2]['blob'] = True
    return res


def _blob_shell(st, mask, R, M, floor, c, prior):
    from manifold3d import Manifold
    try:
        P = st['v'][np.unique(st['f'][mask])]
        depth = float(np.clip(0.5 * float((P.max(axis=0) - P.min(axis=0)).max()) + 2.0, 3.0, 30.0))
        tools, _r, _fin = _zone_cutters(st['v'], st['f'], mask, 0.6, depth, c, 0.5, True, prior)
        t0 = _zone_manifold(tools[0])
        t1 = _zone_manifold(tools[1])
        above = Manifold.cube((2000.0, 2000.0, 1000.0)).translate((-1000.0, -1000.0, float(floor))).transform(M)
        return (t1 - t0) ^ above
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] enveloppe de zone ignorée : {e}")
        return None


def _zone_cut_extrude(st, mask, ext, clearance):
    from scipy.spatial import cKDTree
    if np.any(mask & st['consumed']):
        raise ValueError("Sélection déjà découpée : choisissez une autre région")
    body = st['body']
    f, v = st['f'], st['v']
    pts, normal = ext.get('points'), ext.get('normal')
    cen = v[f[mask]].mean(axis=1)
    if not pts or normal is None:
        base = _umbrella_from_mask(st, mask, 600, True)
        pts, normal = base['points'], base['normal']
    n = np.asarray(normal, dtype=float).reshape(3)
    P = np.asarray(pts, dtype=float).reshape(-1, 3) + st['center']
    if float(np.dot(cen.mean(axis=0) - P.mean(axis=0), n)) < 0:
        n = -n
    nu = n / (float(np.linalg.norm(n)) or 1.0)
    reach = float((v[f[mask]].reshape(-1, 3) @ nu).max()) + 0.6
    depth = float(ext.get('depth') or 0.0)
    if ext.get('depth_pct') is not None:
        plane = float((P @ nu).mean())
        depth = float(ext['depth_pct']) / 100.0 * max(reach - 0.6 - plane, 0.5)
    wpct = float(ext.get('width', 100.0))
    shape = ext.get('shape') if ext.get('shape') in _SHAPES else 'contour'
    pegged = wpct < 99.9 or shape != 'contour'
    plane = float((P @ nu).mean())
    far = reach - 0.6
    flip = False
    if depth > 0.0 or pegged:
        flat, _h0, _d0 = _extrude_tools(st, pts, n, 0.0, 0.0, 100.0, reach)
        rest0 = [c for c in (body - flat).decompose() if _vol(c) >= 0.05]
        if rest0:
            main = max(rest0, key=_vol)
            mv, _mf = _unsolid(main)
            flip = float((mv.mean(axis=0) @ nu) - plane) > 0.5 * (far - plane)
    zone_len = far - plane
    if zone_len > 6.0:
        reach = plane + min(2.0, max(1.0, 0.1 * zone_len)) + 0.6
    capr = _cap_cut(st, mask, pts, n, nu, plane, depth, wpct, clearance, reach, shape, ext.get('prior'), flip)
    if capr is not None:
        return capr
    if flip:
        nf_ = -nu
        span = max(reach - 0.6 - plane, 0.0)
        lim = -plane
        if not pegged:
            plug, hole, _d = _extrude_tools(st, pts, nf_, span + depth, clearance, 100.0, lim)
        else:
            plug0, hole0, _d = _extrude_tools(st, pts, nf_, span, clearance, 100.0, lim)
            plug1, hole1, _d = _extrude_tools(st, pts, nf_, span + max(depth, 0.5), clearance, wpct, lim, shape)
            plug = (plug0 + plug1).as_original()
            hole = hole0 + hole1
    elif not pegged:
        plug, hole, _d = _extrude_tools(st, pts, n, depth, clearance, 100.0, reach)
    else:
        plug0, hole0, _d = _extrude_tools(st, pts, n, 0.0, clearance, 100.0, reach)
        plug1, hole1, _d = _extrude_tools(st, pts, n, max(depth, 0.5), clearance, wpct, reach, shape)
        plug = (plug0 + plug1).as_original()
        hole = hole0 + hole1
    comps = [c for c in (body ^ plug).decompose() if _vol(c) >= 0.05]
    if not comps:
        raise ValueError("L'extrusion ne détache rien ici : réduisez la profondeur ou vérifiez le contour")
    e0 = v[f[mask][:, 0]] - v[f[mask][:, 1]]
    tol = max(0.8, 1.2 * float(np.median(np.linalg.norm(e0, axis=1))))
    sample = cen if len(cen) <= 4000 else cen[np.linspace(0, len(cen) - 1, 4000).astype(int)]
    best, score = None, -1
    for c in comps:
        cv, _cf = _unsolid(c)
        near = int((cKDTree(cv).query(sample)[0] <= tol).sum())
        if near > score:
            best, score = c, near
    if best is None or score == 0:
        raise ValueError("L'extrusion ne détache pas la zone choisie : réduisez la profondeur ou vérifiez le contour")
    rest = body - hole
    crumbs = [c for c in comps if c is not best]
    if crumbs:
        rest = rest + (_compose(crumbs) if len(crumbs) > 1 else crumbs[0])
    piece = best
    if piece.is_empty() or _vol(piece) < 0.05:
        raise ValueError("Pièce vide : réduisez le jeu ou augmentez la profondeur")
    vb = _vol(body)
    comps_r = rest.decompose() if not rest.is_empty() else []
    kept = [c for c in comps_r if _vol(c) >= max(1.0, 1e-4 * vb)]
    if not kept:
        raise ValueError("La découpe emporterait tout le corps restant")
    dust = sum(_vol(c) for c in comps_r) - sum(_vol(c) for c in kept)
    if len(kept) != len(comps_r):
        rest = _compose(kept)
    gap = max(vb - _vol(piece) - _vol(rest) - dust, 0.0)
    return piece, rest, {'pitch': 0.0, 'finish': 0.0, 'removed_gap_mm3': round(gap, 2), 'dust_mm3': round(dust, 3), 'lock': 0, 'flat': True, 'cut_id': plug.original_id()}


def _zone_run_op(st, gm, op):
    umb = op.get('umbrella')
    ext = op.get('extrude')
    if ext:
        umb = None
    if op.get('clean') and not umb and not ext:
        umb = _umbrella_from_mask(st, gm)
        cone = float(op.get('cone') or 0.0)
        if cone > 0:
            C = np.asarray(umb['center'], dtype=float)
            N = np.asarray(umb['normal'], dtype=float)
            cen = st['v'][st['f'][gm]].mean(axis=1).mean(axis=0) - st['center']
            if float(np.dot(cen - C, N)) < 0:
                N = -N
            umb['center'] = (C - N * cone).tolist()
    wr = _zone_ring(st, gm) if ext and not ext.get('points') else None
    if wr:
        pv0 = st['v'][st['f'][gm]].reshape(-1, 3)
        ax0 = np.asarray(wr[0], dtype=float)
        ax0 = ax0 / (float(np.linalg.norm(ax0)) or 1.0)
        q0 = pv0 - np.outer(pv0 @ ax0, ax0)
        diam = float(np.linalg.norm(q0.max(axis=0) - q0.min(axis=0))) / 1.414
        if float(wr[2] - wr[1]) < 0.5 * diam:
            wr = None
    if wr:
        wall = float(ext.get('depth') or 0.0) or op['depth']
        if ext.get('depth_pct') is not None:
            pv = st['v'][st['f'][gm]].reshape(-1, 3)
            ax = np.asarray(wr[0], dtype=float)
            ax = ax / (float(np.linalg.norm(ax)) or 1.0)
            q = pv - np.outer(pv @ ax, ax)
            rad = 0.5 * float(np.linalg.norm(q.max(axis=0) - q.min(axis=0))) / 1.414
            wall = float(ext['depth_pct']) / 100.0 * max(rad, 0.8)
        piece, rest, meta = _zone_cut(st, gm, max(0.8, wall), op['clearance'], op['finish'], op['pitch'], op['lock'], op.get('prior'))
        meta['wrap'] = True
    elif ext:
        piece, rest, meta = _zone_cut_extrude(st, gm, dict(ext, prior=op.get('prior')), op['clearance'])
    elif umb:
        try:
            piece, rest, meta = _zone_cut_umbrella(st, gm, umb, op['depth'], op['clearance'], op['lock'], bool(op.get('clean')), op['pitch'], op['finish'])
        except ValueError:
            fb = umb.get('fallback')
            if not isinstance(fb, dict):
                raise
            umb = dict(umb, points=fb.get('points'), ribs=fb.get('ribs'))
            umb.pop('fallback', None)
            piece, rest, meta = _zone_cut_umbrella(st, gm, umb, op['depth'], op['clearance'], op['lock'], bool(op.get('clean')), op['pitch'], op['finish'])
            meta['fallback'] = True
    elif op.get('flat'):
        piece, rest, meta = _zone_cut_plane(st, gm, op['plane'], op['depth'], op['clearance'], op['lock'])
    else:
        piece, rest, meta = _zone_cut(st, gm, op['depth'], op['clearance'], op['finish'], op['pitch'], op['lock'], op.get('prior'))
    meta['dowels'] = []
    meta['joints'] = 0
    if op.get('pin'):
        piece, rest = _zone_pin(st, gm, umb, piece, rest, op['pin'])
    spec = op.get('joint')
    if spec and spec.get('mode') in _JOINTS and meta.get('cut_id') is not None:
        try:
            piece, rest, dw, nj = _zone_joints(piece, rest, meta['cut_id'], spec, op['clearance'])
            meta['dowels'], meta['joints'] = dw, nj
        except Exception as e:
            app_logger.warning(f"[Découpe 3D] connecteurs de zone ignorés : {e}")
    piece, n1 = _drop_dust(piece)
    rest, n2 = _drop_dust(rest)
    meta['dust_dropped'] = n1 + n2
    return piece, rest, meta


def _drop_dust(m, min_vol=1.0):
    """Retire d'une pièce les petits fragments détachés (copeaux, éclats de moins de 1 mm³) laissés par la découpe."""
    try:
        comps = m.decompose()
        if len(comps) < 2:
            return m, 0
        big = [c for c in comps if _vol(c) >= min_vol]
        if not big or len(big) == len(comps):
            return m, 0
        from manifold3d import Manifold
        return Manifold.compose(big), len(comps) - len(big)
    except Exception:
        return m, 0


def _zone_cut(st, mask, depth, clearance, finish, pitch, lock=0, skip=None):
    if np.any(mask & st['consumed']):
        raise ValueError("Sélection déjà découpée : choisissez une autre région")
    if not mask.any() or mask.all():
        raise ValueError("Sélectionnez une partie du modèle (pas tout, pas rien)")
    tools, real, fin = _zone_cutters(st['v'], st['f'], mask, pitch, depth, clearance, finish, True, skip)
    c0 = _zone_manifold(tools[0]).as_original()
    c1 = c0 if clearance == 0 else _zone_manifold(tools[1])
    if c0 is None or c1 is None:
        raise ValueError("Outil de découpe local non étanche")
    body = st['body']
    piece = body ^ c0
    rest = body - c1
    if piece.is_empty() or _vol(piece) < 0.05:
        raise ValueError("Pièce vide : augmentez la profondeur ou sélectionnez une zone plus grande")
    pcs = piece.decompose()
    if len(pcs) != 1:
        vols = [_vol(c) for c in pcs]
        top = int(np.argmax(vols))
        tot = float(sum(vols))
        if tot <= 0 or vols[top] < 0.97 * tot:
            raise _ZoneFragment(f"Pièce fragmentée en {len(pcs)} morceaux (le plus gros ne fait que {round(100.0 * vols[top] / max(tot, 1e-9), 1)} % du volume) : réduisez la profondeur, augmentez le lissage de la jonction, ou corrigez le contour")
        crumbs = [c for k, c in enumerate(pcs) if k != top]
        piece = pcs[top]
        rest = rest + _compose(crumbs) if len(crumbs) > 1 else rest + crumbs[0]
    vb = _vol(body)
    comps = rest.decompose() if not rest.is_empty() else []
    if len(comps) > 1:
        adopted, left = _zone_adopt(body, c1, piece, comps, clearance, vb)
        if len(left) != len(comps):
            piece = adopted
            comps = left
            rest = _compose(comps)
    kept = [c for c in comps if _vol(c) >= max(1.0, 1e-4 * vb)]
    if not kept:
        raise ValueError("La découpe emporterait tout le corps restant")
    dust = sum(_vol(c) for c in comps) - sum(_vol(c) for c in kept)
    if len(kept) != len(comps):
        rest = _compose(kept)
    vp, vr = _vol(piece), _vol(rest)
    tol = max(1e-5 * vb, 1e-3)
    if clearance == 0 and abs(vb - vp - vr - dust) > max(tol, 2e-4 * vb):
        raise ValueError("Volumes incohérents : partition sans jeu non conservée, découpe annulée")
    if vp + vr > vb + tol:
        raise ValueError("Volumes incohérents : découpe annulée")
    gap_removed = round(max(vb - vp - vr - dust, 0.0), 2)
    nlock = 0
    if lock:
        try:
            piece, rest, nlock = _zone_lock(body, piece, rest, depth, clearance, lock)
        except Exception as e:
            app_logger.warning(f"[Découpe 3D] verrouillage ignoré : {e}")
    return piece, rest, {'pitch': round(real, 3), 'finish': fin, 'removed_gap_mm3': gap_removed, 'dust_mm3': round(dust, 3), 'lock': nlock, 'cut_id': c0.original_id()}


def _zone_snapshot(st):
    return {'body': st['body'], 'pieces': list(st['pieces']), 'consumed': st['consumed'].copy(), 'tags': st['tags'].copy(), 'own': st['own'].copy()}


def _zone_restore(st, snap):
    st['body'], st['pieces'], st['consumed'], st['tags'], st['own'] = snap['body'], list(snap['pieces']), snap['consumed'].copy(), snap['tags'].copy(), snap['own'].copy()


def _zone_summary(st):
    """État renvoyé à la page : pièces (aperçu, tailles, volumes), faces déjà découpées, contrôle rapide."""
    parts = []
    comps = [c for c in st['body'].decompose() if _vol(c) >= 0.05]
    for i, c in enumerate(comps):
        parts.append(('Corps' if len(comps) == 1 else f'Corps {i + 1}', c, _ZONE_BODY_HEX))
    for p in st['pieces']:
        parts.append((p['name'], p['m'], p['hex']))
    sets, info = [], []
    for i, (name, m, hx) in enumerate(parts):
        mv, mf = _unsolid(m)
        sets.append((mv, mf, hx))
        lo, hi = mv.min(axis=0), mv.max(axis=0)
        info.append({'n': i + 1, 'name': name, 'hex': hx, 'size': [round(float(x), 1) for x in (hi - lo)], 'volume': round(_vol(m), 1)})
    total = sum(x['volume'] for x in info)
    return {'pieces': info, 'preview': _preview_model(None, None, sets, max_tris=150000, src=_source_rgb(st['path'])),
            'consumed': base64.b64encode(st['consumed'].astype(np.uint8).tobytes()).decode('ascii'),
            'tags': base64.b64encode(st['tags'].astype(np.uint8).tobytes()).decode('ascii'),
            'original_volume': round(st['volume'], 1), 'total_volume': round(total, 1),
            'delta_volume': round(total - st['volume'], 2), 'can_undo': bool(st['history']), 'can_redo': bool(st['redo']),
            'cuts': len(st['pieces']),
            'cutlist': [{'i': i, 'n': p.get('n'), 'src': p.get('src', 0), 'name': p['name'], 'hex': p['hex'], 'volume': round(_vol(p['m']), 1), 'joints': (p.get('op') or {}).get('joint', None) is not None} for i, p in enumerate(st['pieces'])]}


def _zone_two_means(pts, w):
    c0 = pts[int(np.argmax(np.linalg.norm(pts - np.average(pts, axis=0, weights=w), axis=1)))]
    c1 = pts[int(np.argmax(np.linalg.norm(pts - c0, axis=1)))]
    cen = np.stack([c0, c1])
    side = None
    for _ in range(12):
        side = np.linalg.norm(pts - cen[0], axis=1) > np.linalg.norm(pts - cen[1], axis=1)
        if side.all() or (~side).all():
            return None
        cen = np.stack([np.average(pts[~side], axis=0, weights=w[~side]), np.average(pts[side], axis=0, weights=w[side])])
    return side


def _zone_region_info(st):
    """Par région : nombre de triangles, part de la surface (%), dimensions et boîte englobante (mm)."""
    lab, v, f = st['labels'], st['v'], st['f']
    _n, _c, area = _zone_geometry(v, f)
    n = int(lab.max()) + 1
    share = np.bincount(lab, weights=area, minlength=n) / max(float(area.sum()), 1e-9) * 100.0
    tris = np.bincount(lab, minlength=n)
    order = np.argsort(lab, kind='stable')
    bounds = np.concatenate([[0], np.cumsum(tris)])
    out = []
    for r in range(n):
        idx = order[bounds[r]:bounds[r + 1]]
        if not len(idx):
            out.append({'tris': 0, 'share': 0.0, 'size': [0.0, 0.0, 0.0], 'lo': [0.0, 0.0, 0.0], 'hi': [0.0, 0.0, 0.0]})
            continue
        pts = v[f[idx]].reshape(-1, 3)
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        out.append({'tris': int(tris[r]), 'share': round(float(share[r]), 2), 'size': [round(float(x), 2) for x in hi - lo],
                    'lo': [round(float(x), 3) for x in lo], 'hi': [round(float(x), 3) for x in hi]})
    return out


def _zone_labels_payload(st):
    info = _zone_region_info(st)
    return {"labels": base64.b64encode(st['labels'].astype('<u2').tobytes()).decode('ascii'), "regions": len(info),
            "share": [x['share'] for x in info], "info": info}


def api_mesh_cut_zones_merge():
    """Fusionne des régions en une seule (les identifiants sont renumérotés)."""
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        lab = st['labels']
        n = int(lab.max()) + 1
        ids = sorted({int(x) for x in (data.get('regions') or []) if 0 <= int(x) < n})
        if len(ids) < 2:
            raise ValueError("Sélectionnez au moins deux régions à fusionner")
        lab = lab.copy()
        lab[np.isin(lab, ids)] = ids[0]
        _u, inv = np.unique(lab, return_inverse=True)
        st['labels'] = np.asarray(inv).reshape(-1).astype(np.int32)
        out = _zone_labels_payload(st)
        out['selected'] = [int(st['labels'][np.flatnonzero(lab == ids[0])[0]])]
        return jsonify(out)
    except (ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : fusion : {e}")
        return jsonify({"error": f"Échec de la fusion : {e}"}), 500


def api_mesh_cut_zones_subdivide():
    """Coupe chaque région choisie en deux parties équilibrées."""
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        lab = st['labels'].copy()
        n = int(lab.max()) + 1
        ids = sorted({int(x) for x in (data.get('regions') or []) if 0 <= int(x) < n})
        if not ids:
            raise ValueError("Sélectionnez au moins une région à subdiviser")
        _nrm, ctr, area = _zone_geometry(st['v'], st['f'])
        new = []
        for r in ids:
            _jc()
            idx = np.flatnonzero(lab == r)
            if len(idx) < 8:
                continue
            side = _zone_two_means(ctr[idx], area[idx])
            if side is None:
                continue
            lab[idx[side]] = n
            new += [r, n]
            n += 1
        if not new:
            raise ValueError("Ces régions sont trop petites pour être subdivisées")
        st['labels'] = lab.astype(np.int32)
        out = _zone_labels_payload(st)
        out['selected'] = new
        return jsonify(out)
    except (ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : subdivision : {e}")
        return jsonify({"error": f"Échec de la subdivision : {e}"}), 500


def _zone_segment_color(wv, wf, src):
    """Régions = morceaux connexes de même couleur du 3MF. Couleur de chaque face = vote des 7 faces d'origine les plus proches, puis les pointes et franges
    le long des frontières sont rabotées ; les miettes (< 0,04 % de la surface) rejoignent la région voisine la plus proche."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    cen_src, rgb_src = src
    nf = len(wf)
    pc = np.asarray(wv, dtype=float)[np.asarray(wf, dtype=np.int64)].mean(axis=1)
    k = int(min(7, len(cen_src)))
    _d, idx = cKDTree(cen_src).query(pc, k=k)
    idx = np.asarray(idx).reshape(nf, -1)
    rs = rgb_src.astype(np.int64)
    ids = (rs[:, 0] << 16) | (rs[:, 1] << 8) | rs[:, 2]
    votes = np.sort(ids[idx], axis=1)
    cid = np.empty(nf, dtype=np.int64)
    best = np.zeros(nf, dtype=np.int64)
    for j in range(votes.shape[1]):
        cnt = (votes == votes[:, j:j + 1]).sum(axis=1)
        m = cnt > best
        cid[m] = votes[m, j]
        best[m] = cnt[m]
    pa, pb, _va, _vb = _zone_edge_pairs(wf)
    src_i = np.concatenate([pa, pb])
    dst_i = np.concatenate([pb, pa])
    order = np.argsort(src_i, kind='stable')
    src_i, dst_i = src_i[order], dst_i[order]
    first = np.searchsorted(src_i, np.arange(nf))
    col = np.arange(len(src_i)) - first[src_i]
    ok = col < 3
    nb = np.full((nf, 3), -1, dtype=np.int64)
    nb[src_i[ok], col[ok]] = dst_i[ok]
    for _ in range(6):
        nc = np.where(nb >= 0, cid[np.maximum(nb, 0)], -1)
        same = (nc == cid[:, None]).sum(axis=1)
        flip = np.zeros(nf, dtype=bool)
        new = cid.copy()
        for a_ in range(3):
            for b_ in range(a_ + 1, 3):
                m = (same <= 1) & (nc[:, a_] >= 0) & (nc[:, a_] == nc[:, b_]) & (nc[:, a_] != cid)
                new[m & ~flip] = nc[m & ~flip, a_]
                flip |= m
        if not flip.any():
            break
        cid = new
    wvf = np.asarray(wv, dtype=float)
    elen = np.linalg.norm(wvf[_va] - wvf[_vb], axis=1) + 1e-9
    fa = np.concatenate([pa, pb])
    fb = np.concatenate([pb, pa])
    el2 = np.concatenate([elen, elen])
    for _ in range(10):
        lab_b = cid[fb]
        total = np.bincount(fa, weights=el2, minlength=nf)
        own = np.bincount(fa, weights=el2 * (lab_b == cid[fa]), minlength=nf)
        weak = own < 0.5 * total
        if not weak.any():
            break
        sel = weak[fa] & (lab_b != cid[fa])
        key = fa[sel].astype(np.int64) * 16777216 + lab_b[sel]
        uk, inv = np.unique(key, return_inverse=True)
        sm = np.bincount(inv, weights=el2[sel])
        face_of = np.zeros(len(uk), dtype=np.int64)
        lab_of = np.zeros(len(uk), dtype=np.int64)
        face_of[inv] = fa[sel]
        lab_of[inv] = lab_b[sel]
        o = np.lexsort((sm, face_of))
        face_s, lab_s, sm_s = face_of[o], lab_of[o], sm[o]
        last = np.r_[face_s[1:] != face_s[:-1], True]
        fsel, lsel, ssel = face_s[last], lab_s[last], sm_s[last]
        go = ssel > own[fsel]
        if not go.any():
            break
        cid = cid.copy()
        cid[fsel[go]] = lsel[go]
    keep = cid[pa] == cid[pb]
    g = coo_matrix((np.ones(int(keep.sum()), dtype=np.uint8), (pa[keep], pb[keep])), shape=(nf, nf)).tocsr()
    n, lab = connected_components(g, directed=False)
    _nrm, cen, area = _zone_geometry(wv, wf)
    size = np.bincount(lab, weights=area, minlength=n)
    small = size[lab] < 0.0004 * float(area.sum())
    if small.any() and not small.all():
        lab = lab.copy()
        lab[small] = lab[~small][cKDTree(cen[~small]).query(cen[small])[1]]
    _u, out = np.unique(lab, return_inverse=True)
    return np.asarray(out).reshape(-1).astype(np.int64)


def _zone_make_labels(mode, wv, wf, detail, target, path):
    src = _source_rgb(path) if mode in ('color', 'auto') else None
    if mode == 'color':
        if src is None:
            raise ValueError("Ce modèle n'a pas de couleurs : utilisez la détection par arêtes (il faut un 3MF multicolore)")
        return _zone_segment_color(wv, wf, src), 'color'
    if mode == 'auto' and src is not None:
        return _zone_segment_color(wv, wf, src), 'color'
    if mode == 'curv':
        return _zone_segment(wv, wf, detail, target), 'curv'
    return _zone_segment_edges(wv, wf, detail, target), 'edges'


def _zone_has_colors(path):
    try:
        return _source_rgb(path) is not None
    except Exception:
        return False


def api_mesh_cut_zones():
    """Ouvre un modèle pour la découpe par zones : maillage de travail, régions automatiques et aperçu."""
    data = request.json or {}
    path = data.get('path')
    if not isinstance(path, str) or not path or not _is_path_within_sources(path, session['user_id']):
        return jsonify({"error": "Fichier hors des sources de la bibliothèque"}), 400
    try:
        detail = _num(data, 'detail', 55, 0, 100)
        target = int(_num(data, 'target', 0, 0, 400))
        _MODEL_NOTE[0] = None
        v, f, size, solid = _model_for(path, True)
        note = _MODEL_NOTE[0]
        if solid is None:
            return jsonify({"error": "Le modèle n'est pas un volume fermé exploitable, même après reconstruction" + (f" ({note})" if note else "")}), 400
        maxf = _ZONE_QUALITY.get(data.get('quality'), _ZONE_MAX_FACES)
        if maxf < _ZONE_QUALITY['high'] and (data.get('mode') or 'auto') in ('auto', 'color') and _source_rgb(path) is not None:
            maxf = _ZONE_QUALITY['high']
        budget = _budget_info(path)
        _jp(3, 4, 'segment', len(f))
        wv, wf = _zone_work_mesh(v, f, maxf)
        labels, mode_used = _zone_make_labels(data.get('mode') or 'auto', wv, wf, detail, target, path)
        preview, center = _zone_preview(wv, wf, ref=(v, f))
        try:
            src_view = _source_rgb(path)
            if src_view is not None:
                preview['pieces'][0]['rgb'] = base64.b64encode(np.ascontiguousarray(_transfer_rgb_piece(src_view, wv, wf), dtype=np.uint8).tobytes()).decode('ascii')
        except Exception as e:
            app_logger.warning(f"[Découpe 3D] couleurs du fichier indisponibles pour l'aperçu : {e}")
        _nrm, _ctr, area = _zone_geometry(wv, wf)
        token = uuid.uuid4().hex
        st = {'user': session['user_id'], 't': time.time(), 'path': path, 'base': _safe_name(path), 'v': wv, 'f': wf, 'labels': labels,
              'center': center, 'solid': solid, 'body': solid, 'pieces': [], 'consumed': np.zeros(len(wf), dtype=bool),
              'tags': np.zeros(len(wf), dtype=np.uint8), 'own': np.zeros(len(wf), dtype=np.int32), 'history': [], 'redo': [], 'volume': _vol(solid), 'size': [float(x) for x in size],
              'loop': None, 'next': 1}
        _zone_clean()
        _ZONES[token] = st
        _jp(4, 4, 'done')
        out = _zone_labels_payload(st)
        out.update({"budget": budget, "mode_used": mode_used, "has_colors": _zone_has_colors(path), "note": note, "token": token, "size": st['size'], "faces": int(len(wf)), "source_faces": int(len(f)), "preview": preview, "volume": round(st['volume'], 1)})
        return jsonify(out)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except ImportError:
        return jsonify({"error": "manifold3d, scipy et scikit-image sont requis (livrés avec Stellio)"}), 500
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : échec : {e}")
        return jsonify({"error": f"Échec de l'analyse du modèle : {e}"}), 500


def api_mesh_cut_zones_segment():
    """Nouveau découpage en régions (sensibilité / nombre visé) sans recharger le modèle."""
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        labels, mode_used = _zone_make_labels(data.get('mode') or 'auto', st['v'], st['f'], _num(data, 'detail', 55, 0, 100), int(_num(data, 'target', 0, 0, 400)), st['path'])
        st['labels'] = labels
        out = _zone_labels_payload(st)
        out['mode_used'] = mode_used
        out['has_colors'] = _zone_has_colors(st['path'])
        return jsonify(out)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : segmentation : {e}")
        return jsonify({"error": f"Échec de la segmentation : {e}"}), 500


def _zone_creases(st, angle):
    key = round(float(angle), 1)
    c = st.get('crease')
    if c and c['key'] == key:
        return c
    from scipy.spatial import cKDTree
    f, v = st['f'], st['v']
    nrm, _c, _a = _zone_geometry(v, f)
    pa, pb, va, vb = _zone_edge_pairs(f)
    sharp = np.einsum('ij,ij->i', nrm[pa], nrm[pb]) < np.cos(np.radians(key))
    A, B = v[va[sharp]], v[vb[sharp]]
    tree = cKDTree((A + B) / 2.0) if len(A) else None
    reach = float(np.linalg.norm(B - A, axis=1).max()) if len(A) else 0.0
    st['crease'] = {'key': key, 'A': A, 'B': B, 'tree': tree, 'reach': reach}
    return st['crease']


def _zone_snap_point(st, point, radius, angle):
    c = _zone_creases(st, angle)
    if c['tree'] is None or radius <= 0:
        return None
    kk = int(min(24, len(c['A'])))
    _d, ix = c['tree'].query(point, k=kk, distance_upper_bound=radius + c['reach'])
    ix = np.atleast_1d(ix)
    ix = ix[ix < len(c['A'])]
    if not len(ix):
        return None
    A, B = c['A'][ix], c['B'][ix]
    AB = B - A
    t = np.clip(np.einsum('ij,ij->i', point - A, AB) / np.maximum(np.einsum('ij,ij->i', AB, AB), 1e-12), 0.0, 1.0)
    Q = A + AB * t[:, None]
    dist = np.linalg.norm(Q - point, axis=1)
    best = int(np.argmin(dist))
    if float(dist[best]) > radius:
        return None
    return Q[best]


def _offset_display(st, pts, normal, width, shape='contour'):
    from manifold3d import CrossSection
    R = _extrude_frame(normal)
    P = np.asarray(pts, dtype=float).reshape(-1, 3) + st['center']
    local = P @ R
    poly = local[:, :2]
    if float(np.sum(poly[:, 0] * np.roll(poly[:, 1], -1) - np.roll(poly[:, 0], -1) * poly[:, 1])) < 0:
        poly = poly[::-1]
        local = local[::-1]
    cs = _shape_section(CrossSection([np.ascontiguousarray(poly, dtype=float)]), shape, width)
    polys = cs.to_polygons()
    if not polys:
        raise ValueError("Largeur trop faible, le contour disparaît")
    q = max(polys, key=len)
    from scipy.spatial import cKDTree
    z = local[cKDTree(local[:, :2]).query(q)[1], 2]
    W = np.column_stack([q, z]) @ R.T - st['center']
    if len(W) > 700:
        W = W[np.linspace(0, len(W) - 1, 700).astype(int)]
    return W


def _shape_arg(data):
    sh = str((data or {}).get('shape') or 'contour')
    return sh if sh in _SHAPES else 'contour'


def api_mesh_cut_zones_contour():
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        width = _num(data, 'width', 100, 0, 100)
        shape = _shape_arg(data)
        ids = data.get('regions')
        if isinstance(data.get('points'), list) and isinstance(data.get('normal'), list):
            W = _offset_display(st, data['points'], data['normal'], width, shape) if (width < 99.9 or shape != 'contour') else np.asarray(data['points'], dtype=float)
            return jsonify({"points": np.round(W, 3).tolist()})
        if not isinstance(ids, list) or not ids:
            raise ValueError("Sélectionnez au moins une région")
        mask = np.isin(st['labels'], np.asarray([int(x) for x in ids], dtype=np.int64))
        groups = _zone_mask_components(st['f'], mask)
        if len(groups) > 1:
            tot = sum(int(g.sum()) for g in groups)
            fresh = [g for g in groups if not bool(np.all(st['consumed'][g]))]
            groups = [g for g in (fresh or groups) if int(g.sum()) >= max(8, 0.03 * tot)] or (fresh or groups)[:1]
        if not groups:
            groups = [mask]
        items = []
        failure = None
        for gm in groups[:12]:
            try:
                is_wrap = bool(_zone_ring(st, gm))
            except Exception:
                is_wrap = False
            if is_wrap:
                lps = _zone_loops(st['f'], st['v'], gm)
                if lps:
                    p1 = st['v'][lps[0][1]] - st['center']
                    C1, N1 = _loop_frame(p1)
                    sec = None
                    if len(lps) > 1 and lps[1][0] >= 0.25 * lps[0][0]:
                        sec = np.round(st['v'][lps[1][1]] - st['center'], 3).tolist()
                    items.append({"points": np.round(p1, 3).tolist(), "base": np.round(p1, 3).tolist(), "second": sec,
                                  "normal": N1.round(5).tolist(), "center": C1.round(3).tolist(), "ring": True})
                    continue
            try:
                base = _umbrella_from_mask(st, gm, 600, True)
            except ValueError as e:
                failure = e
                continue
            C = np.asarray(base['center'], dtype=float)
            N = np.asarray(base['normal'], dtype=float)
            cen = st['v'][st['f'][gm]].mean(axis=1).mean(axis=0) - st['center']
            if float(np.dot(cen - C, N)) < 0:
                N = -N
            raw = np.asarray(base['points'], dtype=float)
            shown = _offset_display(st, raw, N, width, shape) if (width < 99.9 or shape != 'contour') else raw
            extent = max(0.5, float(((st['v'][st['f'][gm]].reshape(-1, 3) - st['center'] - C) @ N).max()))
            items.append({"points": np.round(shown, 3).tolist(), "base": np.round(raw, 3).tolist(), "normal": N.round(5).tolist(), "center": C.round(3).tolist(), "extent": round(extent, 2)})
        if not items:
            raise failure or ValueError("Contour introuvable pour cette sélection")
        return jsonify(dict(items[0], items=items))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : contour de région : {e}")
        return jsonify({"error": f"Échec du contour : {e}"}), 500


def api_mesh_cut_zones_extcheck():
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        depth = _num(data, 'depth', 6, 0, 400)
        many = data.get('items')
        wid = _num(data, 'width', 100, 0, 100)
        shp = _shape_arg(data)
        if isinstance(many, list) and many:
            clr = _num(data, 'clearance', 0.3, 0, 1.5)
            res, holes = [], []
            for it in many[:12]:
                if it.get('ring'):
                    res.append(True)
                    holes.append(None)
                    continue
                p_, n_ = it.get('points'), it.get('normal')
                if not isinstance(p_, list) or not isinstance(n_, list):
                    raise ValueError("Contour manquant")
                try:
                    dd = min(400.0, max(0.0, float(it.get('depth', depth))))
                except (TypeError, ValueError):
                    dd = depth
                if dd < 1.0:
                    res.append(True)
                    plug, hole, _d = _extrude_tools(st, p_, n_, dd, clr, wid, None, shp)
                    holes.append(hole)
                    continue
                deep, hole, _d = _extrude_tools(st, p_, n_, dd, clr, wid, None, shp)
                shallow, _h2, _d2 = _extrude_tools(st, p_, n_, dd - 0.4, 0.0, wid, None, shp)
                slab = deep - shallow
                vs = _vol(slab)
                res.append(True if vs < 1e-6 else bool(_vol(slab ^ st['body']) / vs >= 0.97))
                holes.append(hole)
            hits = []
            for i in range(len(holes)):
                for j in range(i + 1, len(holes)):
                    if holes[i] is None or holes[j] is None:
                        continue
                    if _vol((holes[i] ^ holes[j]) ^ st['body']) > 0.5:
                        hits.append([i, j])
            return jsonify({"inside": res, "collisions": hits})
        pts, normal = data.get('points'), data.get('normal')
        if not isinstance(pts, list) or not isinstance(normal, list):
            raise ValueError("Contour manquant")
        if depth < 1.0:
            return jsonify({"inside": True, "ratio": 1.0})
        deep, _h, _d = _extrude_tools(st, pts, normal, depth, 0.0)
        shallow, _h2, _d2 = _extrude_tools(st, pts, normal, depth - 0.4, 0.0)
        slab = deep - shallow
        vs = _vol(slab)
        if vs < 1e-6:
            return jsonify({"inside": True, "ratio": 1.0})
        ratio = _vol(slab ^ st['body']) / vs
        return jsonify({"inside": bool(ratio >= 0.97), "ratio": round(float(ratio), 3)})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : contrôle de l'extrusion : {e}")
        return jsonify({"error": f"Échec du contrôle : {e}"}), 500


def api_mesh_cut_zones_snap():
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        raw = data.get('point')
        if not isinstance(raw, list) or len(raw) < 3:
            raise ValueError("Point invalide")
        p = np.array([float(x) for x in raw[:3]], dtype=float) + st['center']
        radius = _num(data, 'radius', 2.5, 0, 20) / 100.0 * float(max(st['size']))
        angle = _num(data, 'angle', 30, 5, 80)
        q = _zone_snap_point(st, p, radius, angle)
        if q is None:
            return jsonify({"found": False})
        return jsonify({"found": True, "point": (q - st['center']).round(3).tolist()})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : aimantation : {e}")
        return jsonify({"error": f"Échec de l'aimantation : {e}"}), 500


def _zone_graph(st, power):
    v, f = st['v'], st['f']
    nv = len(v)
    nrm, _ctr, _area = _zone_geometry(v, f)
    pa, pb, va, vb = _zone_edge_pairs(f)
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]).astype(np.int64)
    lo, hi = np.minimum(e[:, 0], e[:, 1]), np.maximum(e[:, 0], e[:, 1])
    key = lo * nv + hi
    uk = np.unique(key)
    ea, eb = uk // nv, uk % nv
    sharp = np.zeros(len(uk))
    pos = np.searchsorted(uk, va * nv + vb)
    sharp[pos] = np.clip(1.0 - np.einsum('ij,ij->i', nrm[pa], nrm[pb]), 0.0, 1.0) * 4.0
    sharp = np.minimum(sharp, 1.0)
    length = np.linalg.norm(v[ea] - v[eb], axis=1)
    w = length / (1.0 + power * sharp * sharp * 3.0)
    return ea, eb, w, nv


class _ZoneRoute(ValueError):
    """Deux repères consécutifs impossibles à relier : pair = leurs positions dans la liste des repères."""

    def __init__(self, text, pair):
        super().__init__(text)
        self.pair = pair


def _zone_route(st, anchors, power, straight=0.0, tolerant=False):
    """Contour fermé qui suit les arêtes du maillage (attiré par les plis), sans repasser deux fois par le même sommet."""
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra
    ea, eb, w, nv = _zone_graph(st, power)
    rows = np.concatenate([ea, eb])
    cols = np.concatenate([eb, ea])
    wt = np.concatenate([w, w])
    big = 1e7
    path = [int(anchors[0])]
    blocked = np.zeros(nv, dtype=bool)
    n = len(anchors)
    vtx = st['v']
    vnrm = None
    scale = 1.0
    if straight > 0:
        import trimesh
        vnrm = np.asarray(trimesh.Trimesh(vtx, st['f'], process=False).vertex_normals, dtype=float)
        scale = max(float(np.median(np.linalg.norm(vtx[ea] - vtx[eb], axis=1))), 1e-6)
    k = 0
    while k < n:
        _jc()
        a = int(anchors[k])
        tries = [(k + 1) % n]
        if tolerant:
            tries += [(k + t) % n for t in (2, 3) if k + t <= n]
        done_seg = False
        err = None
        for kb in tries:
            b = int(anchors[kb])
            if a == b:
                if tolerant and kb != tries[-1]:
                    continue
                raise ValueError("Deux repères tombent sur le même sommet : écartez-les")
            bad = (blocked[rows] | blocked[cols]) & ~((rows == b) | (cols == b))
            wk = wt
            if vnrm is not None:
                nn = vnrm[a] + vnrm[b]
                ax = vtx[b] - vtx[a]
                pn = np.cross(ax, nn)
                ln = float(np.linalg.norm(pn))
                if ln > 1e-12:
                    dev = np.abs((vtx - vtx[a]) @ (pn / ln)) / max(scale, 0.06 * float(np.linalg.norm(ax)))
                    de = 0.5 * (dev[rows] + dev[cols])
                    wk = wt * (1.0 + straight * np.minimum(de, 6.0) ** 2)
            mat = csr_matrix((np.where(bad, big, wk), (rows, cols)), shape=(nv, nv))
            dist, pred = dijkstra(mat, directed=False, indices=a, return_predecessors=True)
            if not np.isfinite(dist[b]) or dist[b] >= big:
                if err is None:
                    err = _ZoneRoute("Deux repères ne peuvent pas être reliés sans croiser le tracé : retirez le dernier ou déplacez-le", (k, (k + 1) % n))
                continue
            seg = [b]
            while seg[-1] != a:
                seg.append(int(pred[seg[-1]]))
            seg = seg[::-1]
            blocked[seg[:-1]] = True
            path.extend(seg[1:])
            k = kb if kb > k else n
            done_seg = True
            break
        if not done_seg:
            raise err
    if path[-1] == path[0]:
        path = path[:-1]
    return path


def _zone_tidy_split(st, path, side, iters=4):
    """Efface les dents fines que le tracé laisse d'un côté : une face dont deux voisines sont de l'autre côté change de côté ; le nouveau contour est la limite nette obtenue (inchangé si elle n'est plus une boucle simple)."""
    try:
        f, v = st['f'], st['v']
        pa, pb, _va, _vb = _zone_edge_pairs(f)
        cur = side.copy()
        moved = 0
        for _ in range(iters):
            diff = np.zeros(len(cur), dtype=np.int32)
            other = cur[pa] != cur[pb]
            np.add.at(diff, pa[other], 1)
            np.add.at(diff, pb[other], 1)
            flip = diff >= 2
            if not flip.any():
                break
            cur[flip] = 3 - cur[flip]
            moved += int(flip.sum())
        if not moved:
            return path, side
        la = _zone_loops(f, v, cur == 1)
        lb = _zone_loops(f, v, cur == 2)
        if len(la) != 1 or len(lb) != 1 or abs(la[0][0] - lb[0][0]) > 1e-6 * max(la[0][0], 1.0):
            return path, side
        new_path = [int(x) for x in la[0][1]]
        if len(set(new_path)) != len(new_path):
            return path, side
        chk = _zone_split_loop(st, new_path)
        if not (np.array_equal(chk, cur) or np.array_equal(chk, 3 - cur)):
            return path, side
        return new_path, chk
    except Exception:
        return path, side


def _zone_split_loop(st, path):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    f = st['f']
    nv = len(st['v'])
    nf = len(f)
    p = np.asarray(path, dtype=np.int64)
    q = np.roll(p, -1)
    barrier = set((np.minimum(p, q) * nv + np.maximum(p, q)).tolist())
    if len(barrier) != len(p):
        raise ValueError("Le contour se croise ou revient sur lui-même")
    pa, pb, va, vb = _zone_edge_pairs(f)
    bk = np.fromiter(barrier, dtype=np.int64)
    cut = np.isin(va * nv + vb, bk)
    if int(cut.sum()) != len(barrier):
        raise ValueError("Le contour traverse une arête ouverte ou non-manifold")
    g = coo_matrix((np.ones(int((~cut).sum()), dtype=np.uint8), (pa[~cut], pb[~cut])), shape=(nf, nf)).tocsr()
    _n, comp = connected_components(g, directed=False)
    touch = np.unique(np.concatenate([comp[pa[cut]], comp[pb[cut]]]))
    if len(touch) != 2:
        raise ValueError("Ce contour ne sépare pas exactement deux surfaces. Ajoutez des points ou modifiez le tracé")
    side = np.zeros(nf, dtype=np.uint8)
    side[comp == touch[0]] = 1
    side[comp == touch[1]] = 2
    return side


def _crease_data(st):
    cached = st.get('_crease')
    if cached and cached[0] is st['labels']:
        return cached[1]
    from scipy.spatial import cKDTree
    f, v = st['f'], st['v']
    pa, pb, va, vb = _zone_edge_pairs(f)
    tri = v[f]
    nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    lab = np.asarray(st['labels']).astype(np.int64)
    sharp = (lab[pa] != lab[pb]) | ((nrm[pa] * nrm[pb]).sum(axis=1) < np.cos(np.radians(35)))
    ea, eb = va[sharp], vb[sharp]
    la, lb = lab[pa][sharp], lab[pb][sharp]
    pk = np.minimum(la, lb) * (int(lab.max()) + 1) + np.maximum(la, lb)
    tree = cKDTree((v[ea] + v[eb]) / 2) if len(ea) else None
    ls = lab[pa] != lab[pb]
    lea, leb = va[ls], vb[ls]
    ltree = cKDTree((v[lea] + v[leb]) / 2) if len(lea) else None
    data = {'ea': ea, 'eb': eb, 'pk': pk, 'tree': tree, 'cache': {}, 'lea': lea, 'leb': leb, 'lla': lab[pa][ls], 'llb': lab[pb][ls], 'ltree': ltree, 'lcache': {}}
    st['_crease'] = (st['labels'], data)
    return data


def _crease_cycle(v, ea, eb, a, b):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra
    keep = ~(((ea == a) & (eb == b)) | ((ea == b) & (eb == a)))
    x, y = ea[keep], eb[keep]
    if not len(x):
        return None
    w = np.linalg.norm(v[x] - v[y], axis=1) + 1e-9
    n = int(max(x.max(), y.max(), a, b)) + 1
    g = coo_matrix((np.concatenate([w, w]), (np.concatenate([x, y]), np.concatenate([y, x]))), shape=(n, n)).tocsr()
    dist, pred = dijkstra(g, directed=False, indices=b, return_predecessors=True)
    if not np.isfinite(dist[a]):
        return None
    path = [a]
    while path[-1] != b:
        path.append(int(pred[path[-1]]))
        if len(path) > 200000:
            return None
    path.reverse()
    return path if len(path) >= 4 else None


def _crease_graph(st, cd):
    g = cd.get('graph')
    if g is not None:
        return g
    f, v = st['f'], st['v']
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]).astype(np.int64)
    nv = int(f.max()) + 1
    key = np.unique(np.minimum(e[:, 0], e[:, 1]) * nv + np.maximum(e[:, 0], e[:, 1]))
    x, y = key // nv, key % nv
    ln = np.linalg.norm(v[x] - v[y], axis=1) + 1e-9
    sk = np.minimum(cd['ea'], cd['eb']).astype(np.int64) * nv + np.maximum(cd['ea'], cd['eb'])
    sharp = np.isin(key, sk)
    w = ln * np.where(sharp, 1.0, 8.0)
    g = (x, y, w, nv)
    cd['graph'] = g
    return g


def _crease_bridge(st, cd, mask, a, b, q=1.0):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra
    v = st['v']
    x, y, w, nv = _crease_graph(st, cd)
    ea, eb = cd['ea'][mask], cd['eb'][mask]
    keep = ~(((ea == a) & (eb == b)) | ((ea == b) & (eb == a)))
    ea, eb = ea[keep], eb[keep]
    if len(ea) < 3:
        return None
    ws = np.linalg.norm(v[ea] - v[eb], axis=1) + 1e-9
    gs = coo_matrix((np.concatenate([ws, ws]), (np.concatenate([ea, eb]), np.concatenate([eb, ea]))), shape=(nv, nv)).tocsr()
    ds, ps = dijkstra(gs, directed=False, indices=a, return_predecessors=True)
    fin = np.isfinite(ds)
    fin[a] = False
    if not fin.any():
        return None
    far = int(np.argmin(np.where(fin, np.abs(ds - q * float(ds[fin].max())), 1e18)))
    if ds[far] < 6 * float(np.median(ws)):
        return None
    p1 = [far]
    while p1[-1] != a:
        p1.append(int(ps[p1[-1]]))
    p1.reverse()
    ok = ~((x == a) & (y == b)) & ~((x == b) & (y == a))
    alive = np.ones(nv, dtype=bool)
    alive[np.asarray(p1[:-1])] = False
    ok &= alive[x] & alive[y]
    gg = coo_matrix((np.concatenate([w[ok], w[ok]]), (np.concatenate([x[ok], y[ok]]), np.concatenate([y[ok], x[ok]]))), shape=(nv, nv)).tocsr()
    d2, p2 = dijkstra(gg, directed=False, indices=far, return_predecessors=True)
    if not np.isfinite(d2[b]):
        return None
    q = [b]
    while q[-1] != far:
        q.append(int(p2[q[-1]]))
    q.reverse()
    path = p1 + q[1:]
    return path if len(path) >= 4 and len(set(path)) == len(path) else None


def _fold_graph(st):
    g = st.get('_foldg')
    if g is not None:
        return g
    f, v = st['f'], st['v']
    pa, pb, va, vb = _zone_edge_pairs(f)
    tri = v[f]
    nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    ang = np.degrees(np.arccos(np.clip((nrm[pa] * nrm[pb]).sum(axis=1), -1.0, 1.0)))
    ln = np.linalg.norm(v[va] - v[vb], axis=1) + 1e-9
    cost = ln * (1.0 + 25.0 * np.exp(-ang / 9.0))
    vs = np.zeros(len(v))
    np.maximum.at(vs, va, ang)
    np.maximum.at(vs, vb, ang)
    g = (va.astype(np.int64), vb.astype(np.int64), cost, vs)
    st['_foldg'] = g
    return g


def _ridge_refine(st, path, reach=3.0, hop=5):
    """Recale un contour d'arête sur le pli réel : itinéraire local de coût minimal (coût faible là où le maillage plie) entre des jalons du tracé, dans un couloir étroit."""
    try:
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import dijkstra
        from scipy.spatial import cKDTree
        v = st['v']
        va, vb, cost, vs = _fold_graph(st)
        path = [int(x) for x in path]
        n = len(path)
        if n < 8:
            return path
        pv = v[np.asarray(path)]
        d, _i = cKDTree(pv).query(v)
        inside = d <= reach
        em = inside[va] & inside[vb]
        ids = np.flatnonzero(inside)
        remap = -np.ones(len(v), dtype=np.int64)
        remap[ids] = np.arange(len(ids))
        x, y, w = remap[va[em]], remap[vb[em]], cost[em]
        g = coo_matrix((np.concatenate([w, w]), (np.concatenate([x, y]), np.concatenate([y, x]))), shape=(len(ids), len(ids))).tocsr()
        way = list(range(0, n, hop))
        tree_all = cKDTree(v[ids])
        pick = {}
        for a in way:
            near = ids[tree_all.query_ball_point(v[path[a]], 1.2)]
            pick[a] = int(near[np.argmax(vs[near])]) if len(near) else path[a]
        wp = {a: pick[a] for a in way}
        if len(set(wp.values())) < len(wp):
            wp = {a: path[a] for a in way}
        out = [wp[way[0]]]
        used = {wp[way[0]]}
        for i, a in enumerate(way):
            b = way[(i + 1) % len(way)]
            pa_, pb_ = wp[a], wp[b]
            if pa_ == pb_:
                continue
            dist, pred = dijkstra(g, directed=False, indices=int(remap[pa_]), return_predecessors=True)
            t = int(remap[pb_])
            if not np.isfinite(dist[t]):
                return path
            seg = [t]
            while seg[-1] != int(remap[pa_]):
                seg.append(int(pred[seg[-1]]))
                if len(seg) > 5000:
                    return path
            seg = [int(ids[k]) for k in seg[::-1]][1:]
            for q in seg:
                if q in used and not (i == len(way) - 1 and q == out[0]):
                    return path
                used.add(q)
                out.append(q)
        if out[-1] == out[0]:
            out.pop()
        return out if len(out) >= 4 else path
    except Exception:
        return path


def _crease_label_loops(st, cd, k):
    if cd.get('ltree') is None:
        return []
    v = st['v']
    mid = (v[int(cd['ea'][k])] + v[int(cd['eb'][k])]) / 2
    dist, j = cd['ltree'].query(mid)
    if dist > 0.5:
        return []
    j = int(j)
    if j in cd['lcache']:
        return cd['lcache'][j]
    a, b = int(cd['lea'][j]), int(cd['leb'][j])
    lab = np.asarray(st['labels']).astype(np.int64)
    out, seen = [], set()
    for l in {int(cd['lla'][j]), int(cd['llb'][j])}:
        for _len, loop in _zone_loops(st['f'], v, lab == l):
            ls = loop.tolist()
            if a not in ls or b not in ls:
                continue
            ia, ib = ls.index(a), ls.index(b)
            if (ia - ib) % len(ls) not in (1, len(ls) - 1):
                continue
            key = frozenset(ls)
            if key in seen:
                break
            seen.add(key)
            try:
                side = _zone_split_loop(st, ls)
            except ValueError:
                break
            out.append((3, float(min((side == 1).mean(), (side == 2).mean())), ls, side, float(_len)))
            break
    cd['lcache'][j] = out
    if len(cd['lcache']) > 300:
        cd['lcache'].clear()
    return out


def _crease_try(st, cd, k):
    if k in cd['cache']:
        return cd['cache'][k]
    a, b = int(cd['ea'][k]), int(cd['eb'][k])
    same = cd['pk'] == cd['pk'][k]
    v = st['v']
    sharp = cd.get('sharp_keys')
    if sharp is None:
        nv = int(st['f'].max()) + 1
        sharp = set((np.minimum(cd['ea'], cd['eb']).astype(np.int64) * nv + np.maximum(cd['ea'], cd['eb'])).tolist())
        cd['sharp_keys'] = sharp
        cd['nv'] = nv
    nv = cd['nv']
    small = 0.04 * float(max(st['size']))
    cands, seen = [], set()
    cands.extend(_crease_label_loops(st, cd, k))
    for m in (same, np.ones(len(same), dtype=bool)):
        for how in (0, 1, 2, 3):
            if how == 0:
                path = _crease_cycle(v, cd['ea'][m], cd['eb'][m], a, b)
            else:
                path = _crease_bridge(st, cd, m, a, b, (1.0, 1.0, 0.7, 0.45)[how])
            if path is None:
                continue
            try:
                side = _zone_split_loop(st, path)
            except ValueError:
                continue
            rp = _ridge_refine(st, path)
            if rp != path:
                try:
                    side2 = _zone_split_loop(st, rp)
                    if abs(float((side2 == 1).mean()) - float((side == 1).mean())) < 0.05:
                        path, side = rp, side2
                except ValueError:
                    pass
            share = float(min((side == 1).mean(), (side == 2).mean()))
            sig = (len(path), round(share, 3))
            if sig in seen:
                continue
            seen.add(sig)
            P = np.asarray(path + [path[0]])
            length = float(np.linalg.norm(v[P[1:]] - v[P[:-1]], axis=1).sum())
            fol = float(np.mean([(min(x, y) * nv + max(x, y)) in sharp for x, y in zip(P[:-1].tolist(), P[1:].tolist())]))
            tier = (1 if (length >= small and share >= 0.0012) else 0) + (1 if fol >= 0.85 else 0)
            cands.append((tier, share, path, side, length))
        if cands and max(c[0] for c in cands) >= 2:
            break
    cands.sort(key=lambda c: (-c[0], c[4]))
    found = [(c[2], c[3]) for c in cands] or None
    if len(cd['cache']) > 600:
        cd['cache'].clear()
    cd['cache'][k] = found
    if found:
        ekey = cd.get('ekey')
        if ekey is None:
            ekey = {int(min(x, y)) * nv + int(max(x, y)): i for i, (x, y) in enumerate(zip(cd['ea'].tolist(), cd['eb'].tolist()))}
            cd['ekey'] = ekey
        ring = found[0][0] + [found[0][0][0]]
        for x, y in zip(ring[:-1], ring[1:]):
            j = ekey.get(min(x, y) * nv + max(x, y))
            if j is not None and j not in cd['cache']:
                cd['cache'][j] = found
    return found


def _crease_loop(st, click, alt=0):
    cd = _crease_data(st)
    if cd['tree'] is None:
        raise ValueError("Aucune arête ni aucun pli détecté sur ce modèle")
    reach = max(2.5, 0.03 * float(max(st['size'])))
    dist, ks = cd['tree'].query(click, k=min(10, len(cd['ea'])), distance_upper_bound=reach)
    dist, ks = np.atleast_1d(dist), np.atleast_1d(ks)
    cand = [int(k) for d, k in zip(dist, ks) if np.isfinite(d)]
    if not cand:
        return None
    for k in cand:
        found = _crease_try(st, cd, k)
        if found:
            n = len(found)
            return found[alt % n][0], found[alt % n][1], n
    raise ValueError("Cette arête ne forme pas un contour qui sépare le modèle en deux : utilisez un anneau ou des points")


def api_mesh_cut_zones_crease():
    """Arête ou pli le plus proche d'un point du modèle : boucle fermée proposée au survol, puis contour de découpe au clic."""
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        pt = data.get('point')
        if not isinstance(pt, list) or len(pt) < 3:
            raise ValueError("Point manquant")
        click = np.array([float(c) for c in pt[:3]], dtype=float) + st['center']
        found = _crease_loop(st, click, int(_num(data, 'alt', 0, 0, 50)))
        if found is None:
            return jsonify({"path": None})
        path, side, nalt = found
        pts, nrm = _loop_poly(st, _fair_loop(st['v'][np.asarray(path)]))
        out = {"path": pts, "normals": nrm, "alts": nalt}
        if data.get('commit'):
            st['loop'] = {'side': side, 'path': path}
            full = _zone_loop_payload(st, path, side)
            out.update({k: full[k] for k in ('path', 'normals', 'side', 'share', 'side_centers')})
        return jsonify(out)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : arête : {e}")
        return jsonify({"error": f"Échec de la détection de l'arête : {e}"}), 500


def api_mesh_cut_zones_loop():
    """Contour tracé par l'utilisateur (≥ 3 points sur la surface) : trajet sur les arêtes, puis les deux surfaces qu'il sépare."""
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        pts = data.get('points')
        if not isinstance(pts, list) or len(pts) < 3 or len(pts) > 240:
            raise ValueError("Placez au moins trois points distincts autour de la séparation (240 au plus)")
        arr = np.array([[float(c) for c in p[:3]] for p in pts], dtype=float) + st['center']
        from scipy.spatial import cKDTree
        used = np.unique(st['f'])
        tree = cKDTree(st['v'][used])
        _d, ix = tree.query(arr)
        snapped = used[ix]
        sv = np.zeros(0, dtype=np.int64)
        try:
            cd = _crease_data(st)
            sv = np.unique(np.concatenate([cd['ea'], cd['eb']])) if len(cd['ea']) else np.zeros(0, dtype=np.int64)
            if len(sv):
                rad = 0.6
                dd, jj = cKDTree(st['v'][sv]).query(st['v'][snapped])
                snapped = np.where(dd <= rad, sv[jj], snapped)
        except Exception:
            pass
        sharp_v = sv if len(sv) else None
        ix = np.searchsorted(used, snapped)
        first = {}
        for k, vi in enumerate(used[ix].tolist()):
            first.setdefault(vi, k)
        anchors = np.asarray(list(first), dtype=np.int64)
        owner = list(first.values())
        if len(anchors) < 3:
            raise ValueError("Deux repères tombent sur le même sommet : écartez-les")
        power = _num(data, 'power', 2.0, 0, 8)
        route_anchors = anchors
        spl = _spline_anchors(st, st['v'][anchors], used, sharp=sharp_v)
        curve = None
        if spl is not None and len(spl[0]) >= len(anchors):
            route_anchors, curve = spl
        try:
            try:
                path = _zone_route(st, route_anchors, power, _num(data, 'straight', 1.5, 0, 12))
            except (_ZoneRoute, ValueError):
                if route_anchors is anchors:
                    raise
                path = _zone_route(st, anchors, power, _num(data, 'straight', 1.5, 0, 12))
        except _ZoneRoute as e:
            path = None
            if len(anchors) >= 8:
                for ra in (route_anchors, anchors):
                    try:
                        path = _zone_route(st, ra, power, _num(data, 'straight', 1.5, 0, 12), True)
                        break
                    except (_ZoneRoute, ValueError):
                        path = None
            if path is None:
                a, b = owner[e.pair[0]], owner[e.pair[1]]
                return jsonify({"error": f"Les repères {a + 1} et {b + 1} ne peuvent pas être reliés sans croiser le tracé : déplacez-en un ou retirez-le ⟦{a + 1},{b + 1}⟧", "bad": [a, b]}), 400
        side = _zone_split_loop(st, path)
        path, side = _zone_tidy_split(st, path, side)
        st['loop'] = {'side': side, 'path': path}
        U = _stick_to_surface(st, _fair_loop(st['v'][np.asarray(path)]))
        out = _zone_loop_payload(st, path, side, U)
        A, An = _dense_anchors(st, U, np.asarray([st['v'][a] for a in anchors]))
        out["anchors"] = A
        out["anchor_normals"] = An
        return jsonify(out)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : contour : {e}")
        return jsonify({"error": f"Échec du tracé du contour : {e}"}), 500


def _zone_ring_anchor_list(st, axis, coord, click):
    import trimesh
    from scipy.spatial import cKDTree
    tm = trimesh.Trimesh(st['v'], st['f'], process=False)
    normal = [0.0, 0.0, 0.0]
    normal[axis] = 1.0
    origin = [0.0, 0.0, 0.0]
    origin[axis] = coord
    sec = tm.section(plane_origin=origin, plane_normal=normal)
    loops = []
    if sec is not None:
        for poly in sec.discrete:
            poly = np.asarray(poly, dtype=float)
            if len(poly) >= 4 and np.linalg.norm(poly[0] - poly[-1]) < 1e-6:
                loops.append(poly[:-1])
    if not loops:
        raise ValueError("Aucune section fermée à cette position : déplacez l'anneau ou cliquez ailleurs")
    ref = click.copy()
    ref[axis] = coord
    loop = min(loops, key=lambda a: float(np.min(np.linalg.norm(a - ref, axis=1))))
    seg = np.linalg.norm(np.roll(loop, -1, axis=0) - loop, axis=1)
    total = float(seg.sum())
    n = int(np.clip(total / 1.0, 12, 90))
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    ts = np.linspace(0.0, total, n, endpoint=False)
    closed = np.vstack([loop, loop[:1]])
    res = np.column_stack([np.interp(ts, cum, closed[:, k]) for k in range(3)])
    res[:, axis] = coord
    used = np.unique(st['f'])
    _d, ix = cKDTree(st['v'][used]).query(res)
    anchors = []
    for a in used[ix].tolist():
        if not anchors or anchors[-1] != a:
            anchors.append(a)
    anchors = list(dict.fromkeys(anchors))
    if len(anchors) < 3:
        raise ValueError("Anneau trop petit pour être tracé : cliquez sur une partie plus large")
    return anchors, loop


def _zone_ring_try(st, axis, coord, click, power):
    anchors, loop = _zone_ring_anchor_list(st, axis, coord, click)
    path = _zone_route(st, np.asarray(anchors, dtype=np.int64), power)
    try:
        side = _zone_split_loop(st, path)
    except ValueError:
        raise ValueError("Cet anneau ne sépare pas le modèle en deux surfaces à cette position (la coupe touche plusieurs parties) : déplacez-le de quelques millimètres")
    return path, side, loop


def api_mesh_cut_zones_ring():
    """Anneau horizontal (axe Z) ou vertical (axe X ou Y) : la coupe du modèle par un plan passant par le point cliqué devient le contour qui sépare deux surfaces ; la position se règle ensuite au pas voulu."""
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        pt = data.get('point')
        if not isinstance(pt, list) or len(pt) < 3:
            raise ValueError("Cliquez sur le modèle pour placer l'anneau")
        axis = int(_num(data, 'axis', 2, 0, 2))
        click = np.array([float(c) for c in pt[:3]], dtype=float) + st['center']
        centre = float(st['center'][axis])
        coord = float(click[axis]) if data.get('pos') is None else float(_num(data, 'pos', 0.0, -1e6, 1e6)) + centre
        lo_c, hi_c = float(st['v'][:, axis].min()), float(st['v'][:, axis].max())
        if not lo_c < coord < hi_c:
            raise ValueError("L'anneau sort du modèle : revenez dans ses dimensions")
        power = _num(data, 'power', 0.0, 0, 8)
        if data.get('anchors_only'):
            import trimesh
            anchors = _zone_ring_anchor_list(st, axis, coord, click)[0]
            vn = trimesh.Trimesh(st['v'], st['f'], process=False).vertex_normals
            lift = 0.0
            idx = np.asarray(anchors, dtype=np.int64)
            return jsonify({"anchors": (st['v'][idx] + vn[idx] * lift - st['center']).round(3).tolist(), "anchor_normals": vn[idx].round(3).tolist(),
                            "axis": axis, "pos": round(coord - centre, 3)})
        err = None
        for jit in (0.0, 0.031, -0.031, 0.077):
            try:
                path, side, loop = _zone_ring_try(st, axis, coord + jit, click, power)
                err = None
                break
            except ValueError as e:
                err = e
        if err is not None:
            raise err
        import trimesh
        st['loop'] = {'side': side, 'path': path, 'plane': {'axis': axis, 'coord': coord + jit}}
        share = [float((side == k).sum()) / len(side) * 100 for k in (1, 2)]
        from scipy.spatial import cKDTree
        vn = trimesh.Trimesh(st['v'], st['f'], process=False).vertex_normals
        lift = 0.0
        flat = np.vstack([loop, loop[:1]])
        flat[:, axis] = coord + jit
        used = np.unique(st['f'])
        nn = vn[used[cKDTree(st['v'][used]).query(flat)[1]]]
        poly = (flat + nn * lift - st['center']).round(3).tolist()
        return jsonify({"path": poly, "normals": nn.round(3).tolist(), "side": base64.b64encode(side.tobytes()).decode('ascii'),
                        "share": [round(x, 1) for x in share], "anchors": [], "anchor_normals": [], "flat": True,
                        "axis": axis, "pos": round(coord - centre, 3), "lo": round(lo_c - centre, 3), "hi": round(hi_c - centre, 3)})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : anneau : {e}")
        return jsonify({"error": f"Échec du tracé de l'anneau : {e}"}), 500


def _zone_mask_components(f, mask):
    """Zones séparées d'une sélection : composantes connexes (par arête partagée) des faces choisies, de la plus grande à la plus petite."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    pa, pb, _va, _vb = _zone_edge_pairs(f)
    keep = mask[pa] & mask[pb]
    nt = len(f)
    g = coo_matrix((np.ones(int(keep.sum()), dtype=np.uint8), (pa[keep], pb[keep])), shape=(nt, nt)).tocsr()
    _n, lab = connected_components(g, directed=False)
    ids, cnt = np.unique(lab[mask], return_counts=True)
    return [mask & (lab == i) for i in ids[np.argsort(-cnt, kind='stable')]]


def api_mesh_cut_zones_cut():
    """Détache une zone (régions choisies ou contour tracé) en pièce, avec jeu d'assemblage ; plusieurs découpes successives."""
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        depth = _num(data, 'depth', 6, 0.8, 60)
        clearance = _num(data, 'clearance', 0.3, 0, 1.5)
        finish = _num(data, 'finish', 0.5, 0, 2)
        pitch = _num(data, 'pitch', 0.6, 0.2, 2)
        cone = _num(data, 'cone', 0, 0, 200)
        lock = int(_num(data, 'lock', 0, 0, 6))
        flat = bool(data.get('flat')) and data.get('source') == 'loop' and bool(st['loop'] and st['loop'].get('plane'))
        umbrella = data.get('umbrella') if data.get('source') == 'loop' and isinstance(data.get('umbrella'), dict) else None
        clean = bool(data.get('clean')) and data.get('source') != 'loop'
        eraw = data.get('extrude') if isinstance(data.get('extrude'), dict) else None
        extrude = None
        if eraw and _num(eraw, 'width', 100, 0, 100) > 0:
            extrude = {'depth': _num(eraw, 'depth', 6, 0, 400), 'width': _num(eraw, 'width', 100, 0, 100), 'shape': _shape_arg(eraw)}
            if 'depth_pct' in eraw:
                extrude['depth_pct'] = _num(eraw, 'depth_pct', 30, 0, 100)
            if isinstance(eraw.get('points'), list) and isinstance(eraw.get('normal'), list) and data.get('source') == 'loop':
                extrude.update({'points': eraw['points'], 'normal': eraw['normal']})
        praw = data.get('pin') if isinstance(data.get('pin'), dict) else None
        pin = None
        if praw:
            pin = {'diameter': _num(praw, 'diameter', 10, 1, 200), 'height': _num(praw, 'height', 16, 1, 300),
                   'clearance': _num(praw, 'clearance', 0.2, 0, 2), 'owner': 'rest' if praw.get('owner') == 'rest' else 'piece'}
        jraw = data.get('joint') if isinstance(data.get('joint'), dict) else None
        jspec = None
        if jraw and jraw.get('mode') in _JOINTS:
            jspec = {'mode': jraw['mode'], 'shape': jraw.get('shape') if jraw.get('shape') in _SHAPES else 'round',
                     'size': _num(jraw, 'size', 8, 3, 40), 'length': _num(jraw, 'length', 8, 2, 40),
                     'clearance': _num(jraw, 'clearance', 0.2, 0, 1.0), 'magnet_depth': _num(jraw, 'magnet_depth', 3, 1, 20)}
        if data.get('source') == 'loop':
            if not st['loop']:
                raise ValueError("Tracez d'abord le contour")
            mask = st['loop']['side'] == (2 if int(data.get('side') or 0) else 1)
        else:
            ids = data.get('regions')
            if not isinstance(ids, list) or not ids:
                raise ValueError("Sélectionnez au moins une région")
            mask = np.isin(st['labels'], np.asarray([int(x) for x in ids], dtype=np.int64))
        owners, ocount = np.unique(st['own'][mask], return_counts=True)
        if len(owners) > 1:
            keep = int(owners[int(np.argmax(ocount))])
            mask = mask & (st['own'] == keep)
            owners = np.asarray([keep])
        src = int(owners[0]) if len(owners) else 0
        sidx = None
        if src:
            sidx = next((i for i, q in enumerate(st['pieces']) if q.get('n') == src), None)
            if sidx is None:
                raise ValueError("Pièce d'origine introuvable")
        groups = _zone_mask_components(st['f'], mask)
        if len(groups) > 1:
            if extrude:
                tot = sum(int(g.sum()) for g in groups)
                groups = [g for g in groups if int(g.sum()) >= max(8, 0.03 * tot)] or groups[:1]
            else:
                tot = sum(int(g.sum()) for g in groups)
                big = [g for g in groups if g.sum() >= 0.03 * tot]
                groups = big or groups[:1]
        before = _zone_snapshot(st)
        st2 = dict(st)
        st2['consumed'] = np.zeros_like(st['consumed'])
        cur_body = st['body'] if sidx is None else st['pieces'][sidx]['m']
        done = []
        meta = {'pieces': len(groups), 'removed_gap_mm3': 0.0, 'dust_mm3': 0.0, 'lock': 0}
        try:
            for gi, gm in enumerate(groups):
                _jc()
                op = {'umbrella': umbrella, 'clean': clean, 'flat': flat, 'plane': st['loop']['plane'] if flat else None, 'depth': depth,
                      'clearance': clearance, 'finish': finish, 'pitch': pitch, 'lock': lock, 'gm': gm, 'joint': jspec, 'src': src, 'pin': pin, 'cone': cone, 'extrude': extrude, 'prior': st['consumed'].copy()}
                try:
                    st2['body'] = cur_body
                    piece, rest, m = _zone_run_op(st2, gm, op)
                except ValueError as e:
                    if len(groups) > 1:
                        raise ValueError(f"Zone {gi + 1} sur {len(groups)} : {e}")
                    raise
                cur_body = rest
                done.append((piece, gm, op, m.get('dowels') or []))
                meta.update({'pitch': m['pitch'], 'finish': m['finish']})
                meta['joints'] = meta.get('joints', 0) + m.get('joints', 0)
                meta['lock'] += m['lock']
                meta['removed_gap_mm3'] = round(meta['removed_gap_mm3'] + m['removed_gap_mm3'], 2)
                meta['dust_mm3'] = round(meta['dust_mm3'] + m['dust_mm3'], 3)
        except Exception:
            _zone_restore(st, before)
            raise
        st['history'].append(before)
        del st['history'][:-_ZONE_HISTORY]
        st['redo'] = []
        if sidx is None:
            st['body'] = cur_body
        else:
            st['pieces'][sidx] = dict(st['pieces'][sidx], m=cur_body)
        for piece, gm, op, dw in done:
            n = st['next']
            st['next'] += 1
            st['pieces'].append({'name': f'Pièce {n}', 'm': piece, 'hex': _hue(n - 1, 8), 'n': n, 'op': op, 'src': src, 'dowels': dw})
            st['consumed'] = st['consumed'] | gm
            st['own'][gm] = n
            st['tags'][gm] = n % 250 + 1
        st['loop'] = None
        out = _zone_summary(st)
        out['cut'] = meta
        return jsonify(out)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except ImportError:
        return jsonify({"error": "manifold3d, scipy et scikit-image sont requis (livrés avec Stellio)"}), 500
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : découpe : {e}")
        return jsonify({"error": f"Échec de la découpe : {e}"}), 500


def _zone_delete_piece(st, k):
    """Retire une découpe et celles qui en dépendent, puis rejoue les autres depuis le modèle d'origine ; renvoie le nombre de découpes retirées."""
    before = _zone_snapshot(st)
    gone = {st['pieces'][k]['n']}
    grew = True
    while grew:
        grew = False
        for q in st['pieces']:
            if q.get('src') in gone and q['n'] not in gone:
                gone.add(q['n'])
                grew = True
    keep = [q for q in st['pieces'] if q['n'] not in gone]
    bodies = {0: st['solid']}
    pieces = []
    consumed = np.zeros_like(st['consumed'])
    tags = np.zeros_like(st['tags'])
    own = np.zeros_like(st['own'])
    st2 = dict(st)
    st2['consumed'] = np.zeros_like(st['consumed'])
    try:
        for q in keep:
            _jc()
            op = dict(q['op'], prior=consumed.copy())
            st2['body'] = bodies[q.get('src', 0)]
            piece, rest, mt = _zone_run_op(st2, op['gm'], op)
            bodies[q.get('src', 0)] = rest
            bodies[q['n']] = piece
            consumed |= op['gm']
            own[op['gm']] = q['n']
            tags[op['gm']] = q['n'] % 250 + 1
            pieces.append(dict(q, op=op, dowels=mt.get('dowels') or []))
    except Exception:
        _zone_restore(st, before)
        raise
    for q in pieces:
        q['m'] = bodies[q['n']]
    st['history'].append(before)
    del st['history'][:-_ZONE_HISTORY]
    st['redo'] = []
    st['body'], st['pieces'], st['consumed'], st['tags'], st['own'] = bodies[0], pieces, consumed, tags, own
    st['loop'] = None
    return len(gone)


def api_mesh_cut_zones_delete():
    """Supprime une découpe de la liste (par numéro de pièce) : les autres découpes sont rejouées depuis le modèle d'origine."""
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        k = int(data.get('index'))
        if not 0 <= k < len(st['pieces']):
            raise ValueError("Découpe introuvable")
        _zone_delete_piece(st, k)
        return jsonify(_zone_summary(st))
    except (ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : suppression : {e}")
        return jsonify({"error": f"Échec : {e}"}), 500


def _fair_loop(P, step=0.5, iters=8, tol=0.07):
    """Boucle fermée rééchantillonnée régulièrement puis adoucie (Taubin) : efface les dents de scie du maillage sans rétrécir le tracé."""
    P = np.asarray(P, dtype=float)
    if len(P) < 6:
        return P
    seg = np.linalg.norm(np.roll(P, -1, axis=0) - P, axis=1)
    total = float(seg.sum())
    if total < 2 * step:
        return P
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    m = int(np.clip(total / step, 24, 1500))
    t = np.linspace(0.0, total, m, endpoint=False)
    U = np.column_stack([np.interp(t, cum, np.append(P[:, c], P[0, c])) for c in range(3)])
    U0 = U.copy()
    for _ in range(iters):
        U = U + 0.5 * ((np.roll(U, 1, axis=0) + np.roll(U, -1, axis=0)) / 2.0 - U)
        U = U - 0.53 * ((np.roll(U, 1, axis=0) + np.roll(U, -1, axis=0)) / 2.0 - U)
        if tol:
            D = U - U0
            n = np.linalg.norm(D, axis=1)
            over = n > tol
            if over.any():
                U[over] = U0[over] + D[over] * (tol / n[over])[:, None]
    return U


def _vertex_normals(st):
    vn = st.get('_vn')
    if vn is None:
        import trimesh
        vn = trimesh.Trimesh(st['v'], st['f'], process=False).vertex_normals
        st['_vn'] = vn
    return vn


def _loop_poly(st, P):
    """Contour (points du monde) → points locaux posés sur la surface, avec leurs normales."""
    from scipy.spatial import cKDTree
    tree = st.get('_vtree')
    if tree is None:
        tree = cKDTree(st['v'])
        st['_vtree'] = tree
    P = _stick_to_surface(st, np.asarray(P, dtype=float))
    _d, k = tree.query(P)
    nr = _vertex_normals(st)[k]
    lift = 0.0
    closed = np.vstack([P, P[:1]])
    nclosed = np.vstack([nr, nr[:1]])
    return (closed + nclosed * lift - st['center']).round(3).tolist(), nclosed.round(3).tolist()


def _spline_anchors(st, P, used, step=0.8, cap=260, sharp=None):
    """Courbe lisse passant par les repères de l'utilisateur, posée sur la surface et échantillonnée finement : sommets de passage du tracé."""
    try:
        from scipy.interpolate import splprep, splev
        from scipy.spatial import cKDTree
        P = np.asarray(P, dtype=float)
        keep = [0]
        for i in range(1, len(P)):
            if np.linalg.norm(P[i] - P[keep[-1]]) > 1e-6:
                keep.append(i)
        P = P[keep]
        if len(P) < 4:
            return None
        Q = np.vstack([P, P[:1]])
        gaps = np.sqrt(np.linalg.norm(np.diff(Q, axis=0), axis=1))
        param = np.concatenate([[0.0], np.cumsum(gaps)])
        param = param / param[-1]
        tck, _u = splprep(Q.T, u=param, s=0, per=True, k=3)
        length = float(np.linalg.norm(np.diff(Q, axis=0), axis=1).sum())
        n = int(np.clip(length / step, len(P) * 2, cap))
        S = np.column_stack(splev(np.linspace(0, 1, n, endpoint=False), tck))
        S = _stick_to_surface(st, S)
        _d, ix = cKDTree(st['v'][used]).query(S)
        ids = used[ix]
        if sharp is not None and len(sharp):
            dd, jj = cKDTree(st['v'][sharp]).query(st['v'][ids])
            ids = np.where(dd <= 0.5, sharp[jj], ids)
        out = [int(ids[0])]
        for q in ids[1:]:
            if int(q) != out[-1]:
                out.append(int(q))
        if len(out) > 1 and out[-1] == out[0]:
            out.pop()
        return (np.asarray(out, dtype=np.int64), S) if len(out) >= 4 else None
    except Exception:
        return None


def _stick_to_surface(st, U):
    """Ramène chaque point d'un contour lissé sur la surface du maillage de travail (le lissage coupe sinon les angles vifs)."""
    try:
        import trimesh
        tm = st.get('_tmesh')
        if tm is None:
            tm = trimesh.Trimesh(st['v'], st['f'], process=False)
            st['_tmesh'] = tm
        P, _d, _t = trimesh.proximity.closest_point(tm, np.asarray(U, dtype=float))
        return P
    except Exception:
        return U


def _dense_anchors(st, U, user, spacing=0.6, cap=220):
    """Repères du contour : ceux de l'utilisateur plus des repères intermédiaires régulièrement espacés le long de la courbe lissée."""
    U = np.asarray(U, dtype=float)
    m = len(U)
    seg = np.linalg.norm(np.roll(U, -1, axis=0) - U, axis=1)
    total = float(seg.sum())
    n = int(np.clip(total / max(spacing, 1e-6), 8, cap))
    step = max(1, int(round(m / n)))
    from scipy.spatial import cKDTree
    _d, ui = cKDTree(U).query(np.asarray(user, dtype=float))
    ui = sorted(set(int(x) for x in ui))
    keep = set(ui)
    for k in range(0, m, step):
        if all(min((k - u) % m, (u - k) % m) > step // 2 for u in ui):
            keep.add(k)
    idx = sorted(keep)
    P = U[idx]
    from scipy.spatial import cKDTree as _T
    tree = st.get('_vtree')
    if tree is None:
        tree = _T(st['v'])
        st['_vtree'] = tree
    _d, k = tree.query(P)
    nr = _vertex_normals(st)[k]
    return (P - st['center']).round(3).tolist(), nr.round(3).tolist()


def _zone_loop_payload(st, path, side, poly=None):
    if poly is None:
        poly = _fair_loop(st['v'][np.asarray(path)])
    pts, nrm = _loop_poly(st, poly)
    share = [float((side == k).sum()) / len(side) * 100 for k in (1, 2)]
    return {"path": pts, "normals": nrm,
            "side": base64.b64encode(side.tobytes()).decode('ascii'), "share": [round(x, 1) for x in share],
            "side_centers": [(st['v'][st['f'][side == k]].mean(axis=1).mean(axis=0) - st['center']).round(3).tolist() if bool((side == k).any()) else [0.0, 0.0, 0.0] for k in (1, 2)]}


def _zone_vgraph(st):
    g = st.get('_vgraph')
    if g is None:
        from scipy.sparse import coo_matrix
        f, v = st['f'], st['v']
        n = len(v)
        e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]).astype(np.int64)
        e = np.unique(np.minimum(e[:, 0], e[:, 1]) * n + np.maximum(e[:, 0], e[:, 1]))
        a, b = e // n, e % n
        A = coo_matrix((np.ones(2 * len(a)), (np.concatenate([a, b]), np.concatenate([b, a]))), shape=(n, n)).tocsr()
        A.data[:] = 1.0
        pa, pb, va, vb = _zone_edge_pairs(f)
        a2 = (f[pa].sum(axis=1) - va - vb).astype(np.int64)
        b2 = (f[pb].sum(axis=1) - va - vb).astype(np.int64)
        ok = a2 != b2
        a2, b2 = a2[ok], b2[ok]
        aa = np.concatenate([a, a2])
        bb = np.concatenate([b, b2])
        w = np.linalg.norm(v[aa] - v[bb], axis=1) + 1e-9
        G = coo_matrix((np.concatenate([w, w]), (np.concatenate([aa, bb]), np.concatenate([bb, aa]))), shape=(n, n)).tocsr()
        g = (G, A)
        st['_vgraph'] = g
    return g


def _iso_loop(st, t, level):
    f, v = st['f'], st['v']
    s = t[f] - level
    pos = s > 0
    mix = pos.any(axis=1) & ~pos.all(axis=1)
    tris = np.nonzero(mix)[0]
    link, pts = {}, {}
    for ti in tris.tolist():
        a = f[ti]
        sv = s[ti]
        crossing = []
        for x in range(3):
            i0, i1 = int(a[x]), int(a[(x + 1) % 3])
            s0, s1 = float(sv[x]), float(sv[(x + 1) % 3])
            if (s0 > 0) != (s1 > 0):
                key = (min(i0, i1), max(i0, i1))
                if key not in pts:
                    q = s0 / (s0 - s1)
                    pts[key] = v[i0] + (v[i1] - v[i0]) * q
                crossing.append(key)
        if len(crossing) == 2:
            link.setdefault(crossing[0], []).append(crossing[1])
            link.setdefault(crossing[1], []).append(crossing[0])
    seen, loops = set(), []
    for k0 in link:
        if k0 in seen:
            continue
        chain = [k0]
        seen.add(k0)
        prev, cur = None, k0
        while True:
            nxt = [n for n in link[cur] if n != prev and n not in seen]
            if not nxt:
                break
            prev, cur = cur, nxt[0]
            seen.add(cur)
            chain.append(cur)
        if len(chain) >= 6:
            P = np.asarray([pts[k] for k in chain])
            loops.append((float(np.linalg.norm(np.roll(P, -1, axis=0) - P, axis=1).sum()), P))
    if not loops:
        return None
    loops.sort(key=lambda x: -x[0])
    return loops[0][1]


def _zone_face_graph(st):
    g = st.get('_fgraph')
    if g is None:
        from scipy.sparse import coo_matrix
        pa, pb, _va, _vb = _zone_edge_pairs(st['f'])
        cen = st['v'][st['f']].mean(axis=1)
        w = np.linalg.norm(cen[pa] - cen[pb], axis=1) + 1e-9
        n = len(st['f'])
        g = coo_matrix((np.concatenate([w, w]), (np.concatenate([pa, pb]), np.concatenate([pb, pa]))), shape=(n, n)).tocsr()
        st['_fgraph'] = g
    return g


def api_mesh_cut_zones_offset():
    """Agrandit ou rétrécit la zone choisie (contour par pli, anneau ou points) d'une distance mesurée sur la surface, à partir du contour d'origine."""
    data = request.json or {}
    try:
        from scipy.sparse.csgraph import dijkstra
        st = _zone_state(data.get('token'))
        loop = st['loop']
        if not loop:
            raise ValueError("Tracez d'abord le contour")
        code = 2 if int(data.get('side') or 0) else 1
        base = loop.get('base')
        if base is None:
            base = loop['side'].copy()
        if loop.get('code') not in (None, code):
            loop['off'] = 0.0
        off = 0.0 if data.get('reset') else float(loop.get('off', 0.0)) + _num(data, 'delta', 0.0, -200, 200)
        off = max(-200.0, min(200.0, off))
        mask0 = base == code
        poly = None
        if abs(off) < 1e-6:
            mask = mask0
            ls0 = _zone_loops(st['f'], st['v'], mask)
            if not ls0:
                raise ValueError("Contour introuvable")
            path = [int(x) for x in ls0[0][1]]
        else:
            G, A = _zone_vgraph(st)
            f = st['f']
            nv = len(st['v'])
            tot = np.bincount(f.ravel(), minlength=nv)
            cin = np.bincount(f[mask0].ravel(), minlength=nv)
            inside = cin == tot
            outside = cin == 0
            border = np.nonzero(~inside & ~outside)[0]
            if not len(border):
                raise ValueError("Contour introuvable")
            lim = abs(off) * 1.3 + 3.0
            D = dijkstra(G, directed=False, indices=border, min_only=True, limit=lim)
            D = np.where(np.isfinite(D), D, 1e3)
            t = np.where(inside, -D, np.where(outside, D, 0.0))
            deg = np.maximum(np.asarray(A.sum(axis=1)).ravel(), 1.0)
            for _ in range(2):
                t = 0.5 * t + 0.5 * (A @ t) / deg
            mask = (t[f].mean(axis=1) <= off) & (~st['consumed'] | mask0)
            if not mask.any():
                raise ValueError("La zone disparaît à cette taille : réduisez le décalage")
            if mask.all():
                raise ValueError("La zone couvre tout le modèle : réduisez le décalage")
            P = _iso_loop(st, t, off)
            if P is None:
                raise ValueError("Contour introuvable à cette taille")
            poly = _fair_loop(P)
            path = []
        side = np.where(mask, code, 3 - code).astype(np.uint8)
        st['loop'] = {'side': side, 'path': path, 'base': base, 'off': off, 'code': code}
        out = _zone_loop_payload(st, path, side, poly)
        out['off'] = round(off, 2)
        return jsonify(out)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : décalage : {e}")
        return jsonify({"error": f"Échec du réglage du contour : {e}"}), 500


def api_mesh_cut_zones_edit():
    """Rouvre une découpe : elle est retirée (avec celles qui en dépendent) et sa zone redevient le contour actif, réglages repris."""
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        k = int(data.get('index'))
        if not 0 <= k < len(st['pieces']):
            raise ValueError("Découpe introuvable")
        op = st['pieces'][k]['op']
        gm = np.asarray(op['gm'], dtype=bool).copy()
        params = {key: op.get(key) for key in ('depth', 'clearance', 'finish', 'pitch', 'lock', 'cone', 'extrude', 'pin', 'joint')}
        loops = _zone_loops(st['f'], st['v'], gm)
        if not loops:
            raise ValueError("Le contour de cette découpe est introuvable")
        removed = _zone_delete_piece(st, k)
        path = [int(x) for x in loops[0][1]]
        side = np.where(gm, 1, 2).astype(np.uint8)
        st['loop'] = {'side': side, 'path': path}
        out = _zone_summary(st)
        out['loop'] = _zone_loop_payload(st, path, side)
        out['params'] = params
        out['removed'] = removed
        return jsonify(out)
    except (ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : modification : {e}")
        return jsonify({"error": f"Échec : {e}"}), 500


def api_mesh_cut_zones_undo():
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        redo = bool(data.get('redo'))
        src, dst = (st['redo'], st['history']) if redo else (st['history'], st['redo'])
        if not src:
            raise ValueError("Rien à rétablir" if redo else "Rien à annuler")
        dst.append(_zone_snapshot(st))
        _zone_restore(st, src.pop())
        st['loop'] = None
        return jsonify(_zone_summary(st))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : annulation : {e}")
        return jsonify({"error": f"Échec : {e}"}), 500


def _zone_audit(st, deep):
    """Contrôle en lecture seule : pièces fermées, volume conservé et (contrôle approfondi) aucun chevauchement entre pièces."""
    parts = [(p['name'], p['m']) for p in st['pieces']] + [(f'Corps {i + 1}' if len(st['body'].decompose()) > 1 else 'Corps', c) for i, c in enumerate(st['body'].decompose())]
    rows = []
    total = 0.0
    for name, m in parts:
        mv, mf = _unsolid(m)
        e = _edge_stats(mv, mf)
        vol = _vol(m)
        total += vol
        rows.append({'name': name, 'volume': round(vol, 2), 'faces': int(len(mf)), 'closed': bool(e['open'] == 0 and e['nonmanifold'] == 0 and vol > 0)})
    overlaps = []
    if deep:
        for i in range(len(parts)):
            for j in range(i + 1, len(parts)):
                _jc()
                a, b = parts[i][1], parts[j][1]
                ba, bb = _bb(a), _bb(b)
                if np.any(ba[:3] > bb[3:] + 1e-6) or np.any(bb[:3] > ba[3:] + 1e-6):
                    continue
                inter = _vol(a ^ b)
                if inter > 1e-4:
                    overlaps.append({'a': parts[i][0], 'b': parts[j][0], 'volume': round(inter, 3)})
    delta = total - st['volume']
    return {'parts': rows, 'original_volume': round(st['volume'], 2), 'total_volume': round(total, 2), 'delta_volume': round(delta, 3),
            'ok': all(r['closed'] for r in rows) and not overlaps, 'overlaps': overlaps, 'deep': bool(deep)}


def api_mesh_cut_zones_audit():
    data = request.json or {}
    try:
        st = _zone_state(data.get('token'))
        if not st['pieces']:
            raise ValueError("Découpez une région avant le contrôle")
        return jsonify(_zone_audit(st, bool(data.get('deep', True))))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : contrôle : {e}")
        return jsonify({"error": f"Échec du contrôle : {e}"}), 500


def _hex_rgb(h):
    h = str(h).lstrip('#')
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def api_mesh_cut_zones_export():
    """Écrit le 3MF des pièces : posées à plat sur des plateaux, ou assemblées à leur position d'origine ; couleurs en option."""
    data = request.json or {}
    path = None
    try:
        st = _zone_state(data.get('token'))
        if not st['pieces']:
            raise ValueError("Découpez une région avant l'export")
        path = st['path']
        if not _is_path_within_sources(path, session['user_id']):
            raise ValueError("Fichier hors des sources de la bibliothèque")
        bed = (_num(data, 'bed_width', 220, 20, 2000), _num(data, 'bed_depth', 220, 20, 2000))
        colors = bool(data.get('colors'))
        assembled = data.get('layout') == 'assembled'
        comps = [c for c in st['body'].decompose() if _vol(c) >= 0.05]
        parts = [(f"{st['base']} corps" + (f' {i + 1}' if len(comps) > 1 else ''), c, _ZONE_BODY_HEX) for i, c in enumerate(comps)]
        parts += [(f"{st['base']} {p['name'].lower()}", p['m'], p['hex']) for p in st['pieces']]
        for p in st['pieces']:
            for k, dw in enumerate(p.get('dowels') or [], 1):
                parts.append((f"{st['base']} {p['name'].lower()} tige {k}", dw, p['hex']))
        folder = _dest_dir([path], str(data.get('source_id') or '').strip() or None, data.get('target_subfolder'))
        out_path = _out_path(folder, data.get('filename') or f"{st['base']}_zones", 1)
        geos = []
        src_rgb = _source_rgb(path)
        if src_rgb is not None and not data.get('force_piece_colors'):
            colors = False
        elif colors:
            src_rgb = None
        frs = {}
        for name, m, hx in parts:
            _jc()
            mv, mf = _unsolid(m)
            geos.append((name, mv, mf, hx))
            if src_rgb is not None and ' tige ' not in name:
                frs[name] = _transfer_rgb_piece(src_rgb, mv, mf)
        if assembled:
            allv = np.vstack([g[1] for g in geos])
            lo, hi = allv.min(axis=0), allv.max(axis=0)
            shift = np.array([(lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, lo[2]])
            plate = [{'name': n, 'vertices': mv - shift, 'faces': mf, 'cx': bed[0] / 2.0, 'cy': bed[1] / 2.0,
                      **({'rgb': _hex_rgb(hx)} if colors else {}), **({'frgb': frs[n]} if n in frs else {})} for n, mv, mf, hx in geos]
            plates, fits = [plate], bool(hi[0] - lo[0] <= bed[0] and hi[1] - lo[1] <= bed[1])
        else:
            items = []
            for n, mv, mf, hx in geos:
                items.append((n, _orient_for_print(mv, mf), mf, frs[n]) if n in frs else (n, _orient_for_print(mv, mf), mf))
            plates, fits = _plates(items, bed[0], bed[1])
            if colors:
                hexof = {n: hx for n, _v, _f, hx in geos}
                for pl in plates:
                    for it in pl:
                        it['rgb'] = _hex_rgb(hexof[it['name']])
        _write_output(plates, bed[0], bed[1], out_path, [f"Plateau {i + 1}" for i in range(len(plates))], _source_printer(path, data.get('template_path')))
        try:
            invalidate_cache()
        except Exception:
            pass
        return jsonify({"output_path": out_path, "output_filename": os.path.basename(_unc(out_path)), "piece_count": len(geos),
                        "plate_count": len(plates), "too_big": not fits, "assembled": assembled})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Découpe 3D] zones : export : {e}")
        return jsonify({"error": f"Échec de l'export : {e}"}), 500



_ROUTES = (
    ('/api/x/mesh-cut/files', ['GET'], 'api_mesh_cut_files', ('login_required', )),
    ('/api/x/mesh-cut/folders', ['GET'], 'api_mesh_cut_folders', ('login_required', )),
    ('/api/x/mesh-cut/browse', ['POST'], 'api_mesh_cut_browse', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/mkdir', ['POST'], 'api_mesh_cut_mkdir', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/model', ['POST'], 'api_mesh_cut_model', ('login_required', '_owner_post', '_asyncable')),
    ('/api/x/mesh-cut/cut', ['POST'], 'api_mesh_cut_run', ('login_required', '_owner_post', '_asyncable')),
    ('/api/x/mesh-cut/zones', ['POST'], 'api_mesh_cut_zones', ('login_required', '_owner_post', '_asyncable')),
    ('/api/x/mesh-cut/zones/segment', ['POST'], 'api_mesh_cut_zones_segment', ('login_required', '_owner_post', '_asyncable')),
    ('/api/x/mesh-cut/zones/merge', ['POST'], 'api_mesh_cut_zones_merge', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/subdivide', ['POST'], 'api_mesh_cut_zones_subdivide', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/loop', ['POST'], 'api_mesh_cut_zones_loop', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/contour', ['POST'], 'api_mesh_cut_zones_contour', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/extcheck', ['POST'], 'api_mesh_cut_zones_extcheck', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/snap', ['POST'], 'api_mesh_cut_zones_snap', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/ring', ['POST'], 'api_mesh_cut_zones_ring', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/crease', ['POST'], 'api_mesh_cut_zones_crease', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/offset', ['POST'], 'api_mesh_cut_zones_offset', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/edit', ['POST'], 'api_mesh_cut_zones_edit', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/cut', ['POST'], 'api_mesh_cut_zones_cut', ('login_required', '_owner_post', '_asyncable')),
    ('/api/x/mesh-cut/zones/undo', ['POST'], 'api_mesh_cut_zones_undo', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/delete', ['POST'], 'api_mesh_cut_zones_delete', ('login_required', '_owner_post')),
    ('/api/x/mesh-cut/zones/audit', ['POST'], 'api_mesh_cut_zones_audit', ('login_required', '_owner_post', '_asyncable')),
    ('/api/x/mesh-cut/zones/export', ['POST'], 'api_mesh_cut_zones_export', ('login_required', '_owner_post', '_asyncable')),
)


def init(ns, routes=True):
    """Reçoit les services de main.py (dict des globals) et enregistre les routes Flask."""
    g = globals()
    g['_MAIN'] = ns
    missing = [n for n in _REQUIRED if n not in ns]
    if missing:
        raise RuntimeError(f"mesh_cut.init : services manquants : {missing}")
    for n in _REQUIRED + _OPTIONAL + _OVERRIDABLE:
        if n in ns:
            g[n] = ns[n]
    if routes:
        for rule, methods, fname, decos in _ROUTES:
            view = g[fname]
            for d in reversed(decos):
                view = g[d](view)
            g['app'].add_url_rule(rule, endpoint='mesh_cut_' + fname, view_func=view, methods=methods)
    return {}
