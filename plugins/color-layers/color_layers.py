"""Stellio — plugin signé « Couches de couleur » (catalogue stellio-plugins)

Vectorise une image (PNG, JPG…) en la séparant en couches de couleur, façon HueForge : quantification des couleurs, contours vectoriels par couche,
puis export SVG (un calque par couleur), 3MF (un objet coloré par couche) ou STL, enregistré dans une source de la bibliothèque.
Plugin à code hôte : installé signé par une clé de confiance (voir docs/plugins.md). Routes : /api/x/color-layers/… ; page : layers.html.
"""
import base64
import io
import os
import re
import struct
import zipfile

import numpy as np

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

MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
MAX_WORK_SIDE = 1500
MIN_WORK_SIDE = 1200
WORK_SIDES = (1500, 2000, 2400)
QUICK_SIDE = 720
MAX_COLORS = 16
MAX_SIZE_MM = 2000.0
MAX_FACES = 3_000_000


class LayerError(ValueError):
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


def api_color_layers_folders():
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
        app_logger.warning(f"[Couches de couleur] dossiers illisibles : {e}")
        return jsonify({"error": "Dossier illisible"}), 400


def api_color_layers_mkdir():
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
        app_logger.warning(f"[Couches de couleur] création de dossier impossible : {e}")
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


def api_color_layers_browse():
    """Ouvre l'explorateur de fichiers de Stellio (application de bureau) pour choisir le dossier d'enregistrement.
    Le dossier doit se trouver dans une source de la bibliothèque : on renvoie la source et le sous-dossier correspondants."""
    try:
        import webview
        dlg = _wv_dialog(webview, 'FOLDER') if _wv_dialog else webview.FOLDER_DIALOG
        result = webview.windows[0].create_file_dialog(dlg)
    except (ImportError, IndexError, AttributeError):
        return jsonify({"error": "L'explorateur n'est disponible que dans l'application de bureau", "code": "no_picker"}), 501
    except Exception as e:
        app_logger.warning(f"[Couches de couleur] explorateur : {e}")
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
        raise LayerError(f"Paramètre invalide : {key}")
    return min(max(x, lo), hi)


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


def _decode_image(data):
    from PIL import Image
    raw = data.get('image')
    if not isinstance(raw, str) or not raw:
        raise LayerError("Choisissez une image")
    if raw.startswith('data:'):
        raw = raw.split(',', 1)[-1]
    try:
        blob = base64.b64decode(raw, validate=False)
    except Exception:
        raise LayerError("Image illisible")
    if not blob or len(blob) > MAX_IMAGE_BYTES:
        raise LayerError("Image trop volumineuse (12 Mo maximum)")
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        img = Image.open(io.BytesIO(blob))
        img.load()
    except Exception:
        raise LayerError("Ce fichier n'est pas une image lisible (PNG, JPG, WebP, BMP, GIF)")
    return img


def _hex(rgb):
    return '#%02x%02x%02x' % tuple(int(max(0, min(255, round(c)))) for c in rgb)


def _kmeans(lab, k, iters=14):
    """k-means++ déterministe sur des couleurs Lab (n, 3) ; renvoie les k centres."""
    rng = np.random.default_rng(7)
    n = len(lab)
    centers = [lab[rng.integers(n)]]
    d2 = ((lab - centers[0]) ** 2).sum(axis=1)
    for _ in range(1, k):
        tot = float(d2.sum())
        if tot <= 1e-9:
            break
        centers.append(lab[rng.choice(n, p=d2 / tot)])
        d2 = np.minimum(d2, ((lab - centers[-1]) ** 2).sum(axis=1))
    c = np.asarray(centers, dtype=np.float64)
    for _ in range(iters):
        idx = ((lab[:, None, :] - c[None, :, :]) ** 2).sum(axis=2).argmin(axis=1)
        moved = 0.0
        for j in range(len(c)):
            sel = lab[idx == j]
            if len(sel):
                nc = sel.mean(axis=0)
                moved = max(moved, float(np.abs(nc - c[j]).max()))
                c[j] = nc
        if moved < 0.05:
            break
    return c


def _assign(lab_img, centers):
    h, w, _ = lab_img.shape
    flat = lab_img.reshape(-1, 3)
    out = np.empty(len(flat), dtype=np.int32)
    step = 200000
    for s in range(0, len(flat), step):
        blk = flat[s:s + step]
        out[s:s + step] = ((blk[:, None, :] - centers[None, :, :]) ** 2).sum(axis=2).argmin(axis=1)
    return out.reshape(h, w)


def _poster_prefilter(rgb, up=1.0):
    import cv2
    if up > 1.15:
        rgb = cv2.GaussianBlur(rgb, (0, 0), min(2.5, 0.8 * up))
    lab8 = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(6, 6))
    lab8[:, :, 0] = clahe.apply(lab8[:, :, 0])
    out = cv2.cvtColor(lab8, cv2.COLOR_LAB2RGB)
    s = max(1.0, max(out.shape[:2]) / 900.0)
    out = cv2.pyrMeanShiftFiltering(out, int(round(7 * s)), 24)
    for _ in range(2):
        out = cv2.bilateralFilter(out, 9, 36, 7 * s)
    return out


def quantize(img, colors=6, smooth=1.0, min_speck=20, drop_bg=True, order='dark_first', merge_pct=0.3, dark_boost=1.6, actions=None, max_layers=None, work_side=None, poster=False):
    """Sépare l'image en `colors` couleurs : renvoie (étiquettes ordonnées (h, w) ; -1 = ignoré, palette [(hex, part %)], taille)."""
    from PIL import Image, ImageFilter
    from scipy import ndimage
    from skimage import color as skcolor
    rgba = img.convert('RGBA')
    w0, h0 = rgba.size
    top = int(work_side or MAX_WORK_SIDE)
    low = min(MIN_WORK_SIDE, top)
    if max(w0, h0) > top or max(w0, h0) < low:
        k = (top if max(w0, h0) > top else low) / float(max(w0, h0))
        rgba = rgba.resize((max(1, int(round(w0 * k))), max(1, int(round(h0 * k)))), Image.LANCZOS)
    arr = np.asarray(rgba, dtype=np.uint8)
    h, w = arr.shape[:2]
    transparent = arr[:, :, 3] < 128
    flat_rgb = np.ascontiguousarray(arr[:, :, :3])
    try:
        import cv2
        if poster:
            flat_rgb = _poster_prefilter(flat_rgb, max(w, h) / float(max(w0, h0)))
        else:
            flat_rgb = cv2.pyrMeanShiftFiltering(flat_rgb, 4, 14)
    except Exception:
        flat_rgb = np.asarray(Image.fromarray(flat_rgb).filter(ImageFilter.MedianFilter(5)))
    rgb = flat_rgb.astype(np.float64) / 255.0
    lab = skcolor.rgb2lab(rgb)
    if drop_bg:
        edge = np.concatenate([lab[0, :], lab[-1, :], lab[:, 0], lab[:, -1]])
        edge = edge[~np.concatenate([transparent[0, :], transparent[-1, :], transparent[:, 0], transparent[:, -1]])]
        if len(edge):
            ref = np.median(edge, axis=0)
            near = (((lab - ref) ** 2).sum(axis=2) < 14.0 ** 2) & ~transparent
            comp, cnt = ndimage.label(near)
            if cnt:
                touch = np.unique(np.concatenate([comp[0, :], comp[-1, :], comp[:, 0], comp[:, -1]]))
                bgm = np.isin(comp, touch[touch > 0])
                if bgm.sum() < (~transparent).sum():
                    transparent = transparent | bgm
    pix = lab[~transparent]
    if len(pix) < 4:
        raise LayerError("L'image est entièrement transparente")
    sample = pix if len(pix) <= 40000 else pix[np.random.default_rng(3).choice(len(pix), 40000, replace=False)]
    k = int(max(2, min(MAX_COLORS, colors)))
    centers = _kmeans(sample, k)
    labels = _assign(lab, centers)
    counts = np.bincount(labels[~transparent], minlength=len(centers)).astype(np.float64)
    keep = [i for i in range(len(centers)) if counts[i] / max(1.0, counts.sum()) * 100.0 >= merge_pct]
    if len(keep) < len(centers):
        centers = centers[keep]
        labels = _assign(lab, centers)
    n = len(centers)
    if smooth > 0 and n > 1:
        best = np.full((h, w), -1.0)
        arg = np.zeros((h, w), dtype=np.int32)
        dark_j = int(np.argmin(centers[:, 0]))
        for j in range(n):
            g = ndimage.gaussian_filter((labels == j).astype(np.float32), float(smooth))
            if j == dark_j:
                g = g * dark_boost
            sel = g > best
            best[sel] = g[sel]
            arg[sel] = j
        labels = arg
    if min_speck > 0 and n > 1:
        bad = np.zeros((h, w), dtype=bool)
        for j in range(n):
            lab_j, cnt = ndimage.label(labels == j)
            if cnt:
                sizes = ndimage.sum(np.ones_like(lab_j), lab_j, index=np.arange(1, cnt + 1))
                small = np.nonzero(sizes < min_speck)[0] + 1
                if len(small):
                    bad |= np.isin(lab_j, small)
        if bad.any() and not bad.all():
            idx = ndimage.distance_transform_edt(bad, return_distances=False, return_indices=True)
            labels = labels[idx[0], idx[1]]
    labels = labels.astype(np.int32)
    labels[transparent] = -1
    rgb_c = skcolor.lab2rgb(centers[None, :, :])[0] * 255.0
    hexes = [_hex(rgb_c[j]) for j in range(n)]
    total0 = float((labels >= 0).sum()) or 1.0
    dropped = []
    acts = {str(k).lower(): v for k, v in (actions or {}).items()}
    merge_ids = [j for j in range(n) if acts.get(hexes[j]) == 'merge' and (labels == j).any()]
    ignore_ids = [j for j in range(n) if acts.get(hexes[j]) == 'ignore' and (labels == j).any()]
    for j in merge_ids + ignore_ids:
        dropped.append({'hex': hexes[j], 'pct': round(float((labels == j).sum()) / total0 * 100.0, 1), 'action': acts[hexes[j]]})
    fill = np.isin(labels, merge_ids) if merge_ids else np.zeros(labels.shape, dtype=bool)
    if ignore_ids:
        ign = np.isin(labels, ignore_ids)
        core = ndimage.binary_opening(ign, iterations=3)
        fill |= ign & ~core
        labels[core] = -1
    if fill.any() and not fill.all():
        idx = ndimage.distance_transform_edt(fill, return_distances=False, return_indices=True)
        labels = labels[idx[0], idx[1]]
        labels[transparent] = -1
    ys, xs = np.nonzero(labels >= 0)
    if len(ys):
        labels = labels[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        h, w = labels.shape
    while max_layers:
        present = [j for j in range(n) if (labels == j).any()]
        if len(present) <= max_layers:
            break
        counts = {j: int((labels == j).sum()) for j in present}
        small = min(present, key=counts.get)
        target = min((j for j in present if j != small), key=lambda j: float(((centers[j] - centers[small]) ** 2).sum()))
        labels[labels == small] = target
    present = [j for j in range(n) if (labels == j).any()]
    if not present:
        raise LayerError("Aucune couleur utile : décochez « Ignorer la couleur du fond » ou gardez au moins une couleur")
    lum = {j: float(centers[j][0]) for j in present}
    present.sort(key=lambda j: lum[j], reverse=(order != 'dark_first'))
    remap = np.full(n, -1, dtype=np.int32)
    for r, j in enumerate(present):
        remap[j] = r
    out = np.full((h, w), -1, dtype=np.int32)
    valid = labels >= 0
    out[valid] = remap[labels[valid]]
    total = float(valid.sum()) or 1.0
    palette = [(hexes[j], round(float((labels == j).sum()) / total * 100.0, 1)) for j in present]
    return out, palette, (w, h), dropped


def _lin(c):
    c = np.asarray(c, dtype=np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _srgb(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def _hex2rgb(h):
    h = h.lstrip('#')
    return np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.float64) / 255.0


def _td_auto(rgb):
    from skimage import color as skcolor
    lab = skcolor.rgb2lab(np.asarray(rgb, dtype=np.float64)[None, None, :])[0, 0]
    return float(np.clip(0.6 + lab[0] / 100.0 * 2.6 + float(np.hypot(lab[1], lab[2])) / 100.0 * 2.2, 0.5, 6.0))


def _salient_palette(lab, k, power=0.55):
    """Palette fidèle : les couleurs rares mais marquantes (rouge d'une lune sur fond noir) sont conservées."""
    q = np.round(lab / np.array([4.0, 6.0, 6.0])).astype(np.int32)
    u, inv, cnt = np.unique(q, axis=0, return_inverse=True, return_counts=True)
    inv = inv.ravel()
    cen = np.zeros((len(u), 3))
    np.add.at(cen, inv, lab)
    cen /= cnt[:, None]
    wgt = cnt.astype(np.float64) ** power * (1.0 + np.hypot(cen[:, 1], cen[:, 2]) / 30.0)
    c = [cen[int(np.argmax(cnt))]]
    d = ((cen - c[0]) ** 2).sum(1)
    for _ in range(1, k):
        j = int(np.argmax(d * wgt))
        c.append(cen[j])
        d = np.minimum(d, ((cen - cen[j]) ** 2).sum(1))
    c = np.array(c)
    for _ in range(15):
        a = ((cen[:, None, :] - c[None]) ** 2).sum(2).argmin(1)
        for j in range(len(c)):
            m = a == j
            if m.any():
                c[j] = (cen[m] * wgt[m, None]).sum(0) / wgt[m].sum()
    a = ((cen[:, None, :] - c[None]) ** 2).sum(2).argmin(1)
    for j in range(len(c)):
        m = np.nonzero(a == j)[0]
        if len(m):
            top = m[np.argsort(-cnt[m])[:3]]
            c[j] = (cen[top] * cnt[top, None]).sum(0) / cnt[top].sum()
    return c


def _level_colors(fil_lin, tds, sched, thick):
    from skimage import color as skcolor
    cur = fil_lin[sched[0]].copy()
    out = [cur.copy()]
    for j in range(1, len(sched)):
        f = sched[j]
        a = 1.0 - np.exp(-thick[j] * 2.302585 / tds[f])
        cur = a * fil_lin[f] + (1.0 - a) * cur
        out.append(cur.copy())
    rgb = _srgb(np.array(out))
    return skcolor.rgb2lab(rgb[None])[0], rgb


def _sched_from(sw, levels):
    sched = np.zeros(levels, dtype=np.int32)
    for i, s_ in enumerate(sw):
        sched[s_:] = i + 1
    return sched


def _best_schedule(fil_lin, tds, hl, hw, levels, thick):
    import itertools
    from math import comb
    n = len(fil_lin)
    if n == 1:
        sched = np.zeros(levels, dtype=np.int32)
        return (), sched, _level_colors(fil_lin, tds, sched, thick)

    def cost(sw):
        labs, _ = _level_colors(fil_lin, tds, _sched_from(sw, levels), thick)
        d = np.sqrt(((hl[:, None, :] - labs[None]) ** 2).sum(2)).min(1)
        return float((d * hw).sum())

    stride = 1
    while comb(len(range(1, levels, stride)), n - 1) > 2500:
        stride += 1
    best = None
    for sw in itertools.combinations(range(1, levels, stride), n - 1):
        c = cost(sw)
        if best is None or c < best[0]:
            best = (c, sw)
    if stride > 1:
        sw = list(best[1])
        improved = True
        while improved:
            improved = False
            for i in range(len(sw)):
                for dlt in range(-stride, stride + 1):
                    t = list(sw)
                    t[i] += dlt
                    if dlt == 0 or t != sorted(set(t)) or t[0] < 1 or t[-1] >= levels:
                        continue
                    c = cost(tuple(t))
                    if c < best[0]:
                        best = (c, tuple(t))
                        sw = t
                        improved = True
    sched = _sched_from(best[1], levels)
    return best[1], sched, _level_colors(fil_lin, tds, sched, thick)


def hueforge(img, k, cmap=None, tds=None, levels=27, first_h=0.16, layer_h=0.08, work_side=None, poster=False, smooth=1.0, order='dark_first'):
    """Relief façon HueForge : une hauteur par pixel, des changements de filament à des hauteurs choisies ; les teintes intermédiaires naissent de la translucidité."""
    from PIL import Image
    from scipy import ndimage
    from skimage import color as skcolor
    rgba = img.convert('RGBA')
    w0, h0 = rgba.size
    top = int(work_side or MAX_WORK_SIDE)
    low = min(MIN_WORK_SIDE, top)
    if max(w0, h0) > top or max(w0, h0) < low:
        kk = (top if max(w0, h0) > top else low) / float(max(w0, h0))
        rgba = rgba.resize((max(1, int(round(w0 * kk))), max(1, int(round(h0 * kk)))), Image.LANCZOS)
    arr = np.asarray(rgba, dtype=np.uint8)
    h, w = arr.shape[:2]
    invalid = arr[:, :, 3] < 128
    flat_rgb = np.ascontiguousarray(arr[:, :, :3])
    try:
        import cv2
        if poster:
            flat_rgb = _poster_prefilter(flat_rgb, max(w, h) / float(max(w0, h0)))
        else:
            flat_rgb = cv2.pyrMeanShiftFiltering(flat_rgb, 3, 10)
    except Exception:
        pass
    lab = skcolor.rgb2lab(flat_rgb.astype(np.float64) / 255.0)
    pix = lab[~invalid]
    if len(pix) < 4:
        raise LayerError("L'image est entièrement transparente")
    cen = _salient_palette(pix, int(max(1, min(4, k))))
    rgbc = np.clip(skcolor.lab2rgb(cen[None])[0], 0, 1)
    det_hex = [_hex(rgbc[j] * 255.0) for j in range(len(cen))]
    use_hex = [(cmap or {}).get(x, x) for x in det_hex]
    ordr = sorted(range(len(use_hex)), key=lambda j: float(skcolor.rgb2lab(_hex2rgb(use_hex[j])[None, None, :])[0, 0, 0]), reverse=(order != 'dark_first'))
    det_hex = [det_hex[j] for j in ordr]
    use_hex = [use_hex[j] for j in ordr]
    fil = np.array([_hex2rgb(x) for x in use_hex])
    tdm = tds or {}
    tdv = [float(tdm.get(det_hex[j], 0) or 0) or _td_auto(fil[j]) for j in range(len(fil))]
    fil_lin = _lin(fil)
    thick = np.full(levels, float(layer_h))
    thick[0] = float(first_h)
    q = np.round(lab.reshape(-1, 3) / np.array([2.0, 3.0, 3.0])).astype(np.int32)
    vq = q[~invalid.reshape(-1)]
    u, inv, cnt = np.unique(vq, axis=0, return_inverse=True, return_counts=True)
    inv = inv.ravel()
    sums = np.zeros((len(u), 3))
    np.add.at(sums, inv, pix)
    hl = sums / cnt[:, None]
    hw = cnt.astype(np.float64) ** 0.6 * (1.0 + np.hypot(hl[:, 1], hl[:, 2]) / 25.0)
    sel = np.argsort(-hw)[:3500]
    sw, sched, (labs, srgb) = _best_schedule(fil_lin, tdv, hl[sel], hw[sel], levels, thick)
    best_level = np.zeros(len(u), dtype=np.int32)
    for a in range(0, len(u), 4000):
        d = ((hl[a:a + 4000, None, :] - labs[None]) ** 2).sum(2)
        best_level[a:a + 4000] = d.argmin(1)
    idx = np.full((h, w), -1, dtype=np.int32)
    vals = np.full(len(vq), 0, dtype=np.int32)
    vals[:] = best_level[inv]
    idx[~invalid] = vals
    zero = idx < 0
    idx[zero] = 0
    idx = ndimage.median_filter(idx, size=5 if poster else 3)
    if smooth > 0:
        g = ndimage.gaussian_filter(idx.astype(np.float32), float(min(smooth, 2.0)) * 0.6)
        idx = np.rint(g).astype(np.int32)
    idx[zero] = -1
    ys, xs = np.nonzero(idx >= 0)
    idx = idx[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    hh, ww = idx.shape
    present = [j for j in range(levels) if j == 0 or (idx == j).any()]
    total = float((idx >= 0).sum()) or 1.0
    level_hex = [_hex(srgb[j] * 255.0) for j in range(levels)]
    pcts = [round(float((idx == j).sum()) / total * 100.0, 1) for j in range(levels)]
    use_pct = []
    for f in range(len(fil)):
        use_pct.append(round(sum(pcts[j] for j in range(levels) if sched[j] == f), 1))
    info = {
        'det_hex': det_hex, 'use_hex': use_hex, 'tds': [round(x, 2) for x in tdv], 'use_pct': use_pct,
        'swaps': [{'level': int(s_), 'layer': int(s_) + 1, 'z': round(first_h + s_ * layer_h, 3), 'filament': i + 2, 'hex': use_hex[i + 1]} for i, s_ in enumerate(sw)],
        'levels': levels, 'first_h': first_h, 'layer_h': layer_h, 'max_h': round(first_h + (levels - 1) * layer_h, 3),
    }
    out = np.full((hh, ww), -1, dtype=np.int32)
    v = idx >= 0
    cum = np.cumsum([1 if j in present else 0 for j in range(levels)]) - 1
    out[v] = cum[idx[v]]
    ranks = [(level_hex[j], pcts[j]) for j in present]
    tops = [round(first_h + j * layer_h, 4) for j in present]
    return out, ranks, (ww, hh), tops, info


def _parity_slow(polys):
    geom = None
    for poly in polys:
        geom = poly if geom is None else geom.symmetric_difference(poly)
    return geom


def _assemble(polys):
    """Assemble des anneaux disjoints par parité d'imbrication (tolérant des milliers d'anneaux)."""
    from shapely.geometry import MultiPolygon, Polygon
    from shapely.strtree import STRtree
    if not polys:
        return None
    if len(polys) == 1:
        return polys[0]
    from shapely.geometry import Point
    tree = STRtree(polys)
    parent = [-1] * len(polys)
    for i, p in enumerate(polys):
        pt = Point(p.exterior.coords[0])
        best = -1
        for j in tree.query(pt, predicate='intersects'):
            j = int(j)
            if j != i and polys[j].area > p.area and (best < 0 or polys[j].area < polys[best].area):
                best = j
        parent[i] = best
    depth = [0] * len(polys)
    order = sorted(range(len(polys)), key=lambda k: -polys[k].area)
    for i in order:
        depth[i] = 0 if parent[i] < 0 else depth[parent[i]] + 1
    holes = {}
    for i, par in enumerate(parent):
        if par >= 0 and depth[i] % 2 == 1:
            holes.setdefault(par, []).append(list(polys[i].exterior.coords))
    out = []
    for i, p in enumerate(polys):
        if depth[i] % 2 == 0:
            out.append(Polygon(list(p.exterior.coords), holes.get(i, [])))
    if not out:
        return None
    return out[0] if len(out) == 1 else MultiPolygon(out)


def _mask_geom(mask, simplify, blur=1.0):
    """Polygones (avec trous, par parité) d'un masque binaire : contours marching squares, coordonnées en pixels."""
    from scipy import ndimage
    from shapely.geometry import Polygon
    from shapely.validation import make_valid
    from skimage import measure
    if not mask.any():
        return None
    m = mask
    holes = ndimage.binary_fill_holes(m) & ~m
    if holes.any():
        hl, hn = ndimage.label(holes)
        hs = ndimage.sum(holes, hl, index=np.arange(1, hn + 1))
        m = m | np.isin(hl, np.nonzero(hs < 200)[0] + 1)
    padded = np.pad(m.astype(np.float32), 3)
    if blur > 0:
        padded = ndimage.gaussian_filter(padded, float(blur))
    polys = []
    clean = True
    for c in measure.find_contours(padded, 0.5):
        if len(c) < 4:
            continue
        pts = [(float(x) - 3.0, float(y) - 3.0) for y, x in c]
        try:
            poly = Polygon(pts)
            if not poly.is_valid:
                clean = False
                poly = make_valid(poly)
            if poly.is_empty or poly.area < 2.0:
                continue
        except Exception:
            continue
        polys.append(poly)
    geom = _assemble(polys) if clean else _parity_slow(polys)
    if geom is None or geom.is_empty:
        return None
    if simplify > 0:
        geom = geom.simplify(float(simplify), preserve_topology=True)
    return geom


def _polys(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == 'Polygon':
        return [geom]
    out = []
    for g in getattr(geom, 'geoms', []):
        out.extend(_polys(g))
    return out


def build_layers(labels, palette, size, width_mm, mode, simplify, blur=1.0):
    """Une géométrie (mm, Y vers le haut) par couche. `stacked` : la couche i couvre toutes les zones de rang >= i (aucun trou entre les couleurs) ;
    `flat` : chaque couche ne couvre que sa propre couleur."""
    from shapely import affinity
    w, h = size
    s = float(width_mm) / float(w)
    layers = []
    for i, (hx, pct) in enumerate(palette):
        mask = (labels >= i) if mode == 'stacked' else (labels == i)
        g = _mask_geom(mask, simplify, blur)
        if g is None:
            continue
        g = affinity.scale(g, s, -s, origin=(0, 0))
        g = affinity.translate(g, 0, h * s)
        layers.append({'index': i, 'hex': hx, 'pct': pct, 'geom': g})
    if not layers:
        raise LayerError("Aucune forme trouvée avec ces réglages")
    return layers, w * s, h * s


def _ring_path(coords, digits=2):
    pts = list(coords)[:-1]
    if len(pts) < 3:
        return ''
    return 'M' + ' L'.join(f'{x:.{digits}f} {y:.{digits}f}' for x, y in pts) + 'Z'


def geom_path(geom, flip_h=None, digits=2):
    parts = []
    for p in _polys(geom):
        for ring in [p.exterior] + list(p.interiors):
            coords = list(ring.coords)
            if flip_h is not None:
                coords = [(x, flip_h - y) for x, y in coords]
            d = _ring_path(coords, digits)
            if d:
                parts.append(d)
    return ' '.join(parts)


def to_svg(layers, wmm, hmm):
    rows = []
    for k, L in enumerate(layers):
        d = geom_path(L['geom'], flip_h=hmm)
        if d:
            rows.append(f'<g id="couche-{k + 1}" inkscape:groupmode="layer" inkscape:label="Couche {k + 1} {L["hex"]}">'
                        f'<path d="{d}" fill="{L["hex"]}" fill-rule="evenodd"/></g>')
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
            f'width="{wmm:.2f}mm" height="{hmm:.2f}mm" viewBox="0 0 {wmm:.3f} {hmm:.3f}">' + ''.join(rows) + '</svg>')


def _tri_poly(poly, z0, z1):
    from trimesh.creation import extrude_polygon
    m = extrude_polygon(poly, z1 - z0)
    v = np.asarray(m.vertices, dtype=float).copy()
    v[:, 2] += z0
    return v, np.asarray(m.faces, dtype=np.int64)


def build_meshes(layers, mode, layer_h, base_mm):
    """Un maillage (sommets, faces) par couche. `stacked` : plaques superposées de `layer_h` ; `flat` : toutes de la même hauteur."""
    out = []
    total = 0
    for k, L in enumerate(layers):
        if 'z1' in L:
            z0, z1 = L['z0'], L['z1']
        elif mode == 'stacked':
            z0 = base_mm + L['index'] * layer_h if L['index'] else 0.0
            z1 = base_mm + (L['index'] + 1) * layer_h
        else:
            z0, z1 = 0.0, layer_h
        vs, fs, off = [], [], 0
        for p in _polys(L['geom']):
            if p.area < 1e-6:
                continue
            v, f = _tri_poly(p, z0, z1)
            vs.append(v)
            fs.append(f + off)
            off += len(v)
        if not vs:
            continue
        v = np.vstack(vs)
        f = np.vstack(fs)
        total += len(f)
        if total > MAX_FACES:
            raise LayerError("Modèle trop détaillé : réduisez le nombre de couleurs ou augmentez la simplification")
        out.append((L, v, f))
    if not out:
        raise LayerError("Rien à imprimer avec ces réglages")
    return out


def to_stl(meshes):
    v = np.vstack([m[1] for m in meshes])
    off, fs = 0, []
    for _L, vv, ff in meshes:
        fs.append(ff + off)
        off += len(vv)
    f = np.vstack(fs)
    tri = v[f]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1)
    ln[ln == 0] = 1.0
    n = n / ln[:, None]
    rec = np.zeros(len(f), dtype=[('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')])
    rec['n'] = n
    rec['v'] = tri
    return b'Stellio Color layers'.ljust(80, b' ') + struct.pack('<I', len(f)) + rec.tobytes()


def to_3mf(meshes, name):
    from xml.sax.saxutils import quoteattr
    mats = ''.join('<base name="%s" displaycolor="%s"/>' % (L.get('label') or 'Couche %d' % (k + 1), L['hex'].upper() + 'FF') for k, (L, _v, _f) in enumerate(meshes))
    objs, items = [], []
    for k, (L, v, f) in enumerate(meshes):
        verts = ''.join('<vertex x="%.5f" y="%.5f" z="%.5f"/>' % (x, y, z) for x, y, z in v.tolist())
        tris = ''.join('<triangle v1="%d" v2="%d" v3="%d"/>' % (a, b, c) for a, b, c in f.tolist())
        objs.append('<object id="%d" type="model" name="%s%s" pid="1" pindex="%d"><mesh><vertices>%s</vertices><triangles>%s</triangles></mesh></object>'
                    % (k + 2, L.get('label') or 'Couche %d' % (k + 1), '' if L.get('label') else ' ' + L['hex'], k, verts, tris))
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


def _bambu_cfg(hexes, layer_h, first_h):
    import json
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bambu_project_settings.json'), encoding='utf-8') as fh:
        cfg = json.load(fh)
    n = len(hexes)
    for key, val in list(cfg.items()):
        if isinstance(val, list) and len(val) == 3:
            cfg[key] = [val[min(i, 2)] for i in range(n)]
    cols = [c.upper() for c in hexes]
    cfg['filament_colour'] = cols
    cfg['filament_multi_colour'] = cols
    cfg['filament_self_index'] = [str(i + 1) for i in range(n)]
    cfg['default_filament_colour'] = [''] * n
    cfg['filament_map'] = ['1'] * n
    cfg['filament_volume_map'] = ['0'] * n
    cfg['filament_nozzle_map'] = ['0'] * n
    cfg['flush_volumes_matrix'] = ['0' if a == b else '300' for a in range(n) for b in range(n)]
    cfg['flush_volumes_vector'] = ['140'] * (2 * n)
    cfg['layer_height'] = str(layer_h)
    cfg['initial_layer_print_height'] = str(first_h)
    cfg['enable_prime_tower'] = '0'
    cfg['raft_first_layer_expansion'] = '0'
    if 'G92 E0' not in str(cfg.get('layer_change_gcode', '')):
        cfg['layer_change_gcode'] = str(cfg.get('layer_change_gcode', '')) + '\nG92 E0'
    return cfg


def to_3mf_plates(meshes, name, bed=256.0):
    """3MF Bambu Studio / OrcaSlicer multi-plateaux : chaque pièce est centrée sur son propre plateau, avec son filament."""
    import json
    import math
    import uuid
    from xml.sax.saxutils import quoteattr
    n = len(meshes)
    cols = max(1, int(math.ceil(math.sqrt(n))))
    hexes = []
    for L, _v, _f in meshes:
        if L['hex'].upper() not in hexes:
            hexes.append(L['hex'].upper())
    title = quoteattr(name)[1:-1]
    head = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
            'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">\n')
    objs, items, cfgobjs, cfgplates, assemble, files, rels3 = [], [], [], [], [], {}, []
    for k, (L, v, f) in enumerate(meshes):
        v = v - np.array([(v[:, 0].max() + v[:, 0].min()) / 2.0, (v[:, 1].max() + v[:, 1].min()) / 2.0, v[:, 2].min()])
        verts = ''.join('     <vertex x="%.5f" y="%.5f" z="%.5f"/>\n' % (x, y, z) for x, y, z in v.tolist())
        tris = ''.join('     <triangle v1="%d" v2="%d" v3="%d"/>\n' % (a, b, c) for a, b, c in f.tolist())
        files['3D/Objects/object_%d.model' % (k + 1)] = (head + ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n <resources>\n  <object id="%d" p:UUID="%s" type="model">\n   <mesh>\n    <vertices>\n' % (2 * k + 1, uuid.uuid4())
                                                         + verts + '    </vertices>\n    <triangles>\n' + tris + '    </triangles>\n   </mesh>\n  </object>\n </resources>\n <build/>\n</model>\n')
        rels3.append(' <Relationship Target="/3D/Objects/object_%d.model" Id="rel-%d" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n' % (k + 1, k + 1))
        oid = 2 * k + 2
        objs.append('  <object id="%d" p:UUID="%s" type="model">\n   <components>\n    <component p:path="/3D/Objects/object_%d.model" objectid="%d" p:UUID="%s" transform="1 0 0 0 1 0 0 0 1 0 0 0" />\n   </components>\n  </object>\n'
                    % (oid, uuid.uuid4(), k + 1, 2 * k + 1, uuid.uuid4()))
        ox = (k % cols) * bed * 1.2 + bed / 2.0
        oy = -(k // cols) * bed * 1.2 + bed / 2.0
        tr = '1 0 0 0 1 0 0 0 1 %.4f %.4f 0' % (ox, oy)
        items.append('  <item objectid="%d" p:UUID="%s" transform="%s" printable="1" />\n' % (oid, uuid.uuid4(), tr))
        label = quoteattr(L.get('label') or 'Pièce %d' % (k + 1))[1:-1]
        ext = hexes.index(L['hex'].upper()) + 1
        cfgobjs.append('  <object id="%d">\n    <metadata key="name" value="%s"/>\n    <metadata key="extruder" value="%d"/>\n    <metadata face_count="%d"/>\n'
                       '    <part id="1" subtype="normal_part">\n      <metadata key="name" value="%s"/>\n      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>\n'
                       '      <metadata key="source_object_id" value="0"/>\n      <metadata key="source_volume_id" value="0"/>\n'
                       '      <mesh_stat face_count="%d" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>\n    </part>\n  </object>\n'
                       % (oid, label, ext, len(f), label, len(f)))
        cfgplates.append('  <plate>\n    <metadata key="plater_id" value="%d"/>\n    <metadata key="plater_name" value="%s"/>\n    <metadata key="locked" value="false"/>\n'
                         '    <metadata key="filament_map_mode" value="Auto For Flush"/>\n    <metadata key="filament_maps" value="%s"/>\n    <model_instance>\n'
                         '      <metadata key="object_id" value="%d"/>\n      <metadata key="instance_id" value="0"/>\n      <metadata key="identify_id" value="%d"/>\n    </model_instance>\n  </plate>\n'
                         % (k + 1, label, ' '.join('1' for _ in hexes), oid, 69 + k))
        assemble.append('   <assemble_item object_id="%d" instance_id="0" transform="%s" offset="0 0 0" />\n' % (oid, tr))
    main = (head + ' <metadata name="Application">BambuStudio-02.06.00.51</metadata>\n <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
            ' <metadata name="Title">' + title + '</metadata>\n <resources>\n' + ''.join(objs) + ' </resources>\n <build p:UUID="' + str(uuid.uuid4()) + '">\n' + ''.join(items) + ' </build>\n</model>\n')
    model_settings = ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n' + ''.join(cfgobjs) + ''.join(cfgplates) + '  <assemble>\n' + ''.join(assemble) + '  </assemble>\n</config>\n')
    cfg = _bambu_cfg(hexes, 0.2, 0.2)
    ct = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
          ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
          ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
          ' <Default Extension="png" ContentType="image/png"/>\n <Default Extension="gcode" ContentType="text/x.gcode"/>\n</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
            ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" />\n</Relationships>')
    rels3d = '<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n' + ''.join(rels3) + '</Relationships>'
    seq = json.dumps({'plate_%d' % (k + 1): {'nozzle_sequence': [], 'optimal_assignment': [], 'sequence': []} for k in range(n)})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', ct)
        z.writestr('_rels/.rels', rels)
        z.writestr('3D/3dmodel.model', main)
        z.writestr('3D/_rels/3dmodel.model.rels', rels3d)
        for pth, txt in files.items():
            z.writestr(pth, txt)
        z.writestr('Metadata/model_settings.config', model_settings)
        z.writestr('Metadata/project_settings.config', json.dumps(cfg, ensure_ascii=False, indent=4))
        z.writestr('Metadata/filament_sequence.json', seq)
        z.writestr('Metadata/slice_info.config', '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <header>\n    <header_item key="X-BBL-Client-Type" value="slicer"/>\n    <header_item key="X-BBL-Client-Version" value="02.06.00.51"/>\n  </header>\n</config>\n')
    return buf.getvalue()


def to_3mf_bambu(meshes, name, info, wmm, hmm):
    """3MF au format Bambu Studio / OrcaSlicer : un seul objet, changements de filament inscrits aux bonnes hauteurs."""
    import json
    import uuid
    from xml.sax.saxutils import quoteattr
    vs, fs, off = [], [], 0
    for _L, v, f in meshes:
        vs.append(v)
        fs.append(f + off)
        off += len(v)
    v = np.vstack(vs)
    f = np.vstack(fs)
    v = v - np.array([(v[:, 0].max() + v[:, 0].min()) / 2.0, (v[:, 1].max() + v[:, 1].min()) / 2.0, v[:, 2].min()])
    verts = ''.join('     <vertex x="%.5f" y="%.5f" z="%.5f"/>\n' % (x, y, z) for x, y, z in v.tolist())
    tris = ''.join('     <triangle v1="%d" v2="%d" v3="%d"/>\n' % (a, b, c) for a, b, c in f.tolist())
    obj_model = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
                 'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">\n'
                 ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n <resources>\n  <object id="1" p:UUID="00010000-81cb-4c03-9d28-80fed5dfa1dc" type="model">\n   <mesh>\n    <vertices>\n'
                 + verts + '    </vertices>\n    <triangles>\n' + tris + '    </triangles>\n   </mesh>\n  </object>\n </resources>\n <build/>\n</model>\n')
    swaps = info['swaps']
    desc = 'Layer height %s mm, first layer %s mm. Start with filament 1 (%s).' % (info['layer_h'], info['first_h'], info['use_hex'][0])
    desc += ''.join(' At layer #%d (%.2f mm) swap to filament %d (%s).' % (x['layer'], x['z'], x['filament'], x['hex']) for x in swaps)
    title = quoteattr(name)[1:-1]
    main = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
            'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" requiredextensions="p">\n'
            ' <metadata name="Application">BambuStudio-02.06.00.51</metadata>\n <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
            ' <metadata name="Title">' + title + '</metadata>\n <metadata name="Description">' + quoteattr(desc)[1:-1] + '</metadata>\n'
            ' <resources>\n  <object id="2" p:UUID="00000001-61cb-4c03-9d28-80fed5dfa1dc" type="model">\n   <components>\n'
            '    <component p:path="/3D/Objects/object_1.model" objectid="1" p:UUID="00010000-b206-40ff-9872-83e8017abed1" transform="1 0 0 0 1 0 0 0 1 0 0 0" />\n'
            '   </components>\n  </object>\n </resources>\n <build p:UUID="' + str(uuid.uuid4()) + '">\n'
            '  <item objectid="2" p:UUID="00000002-b1ec-4553-aec9-835e5b724bb4" transform="1 0 0 0 1 0 0 0 1 128 128 0" printable="1" />\n </build>\n</model>\n')
    gcodes = '<layer top_z="%.6f" type="2" extruder="1" color="%s" extra="" gcode="tool_change"/>\n' % (info['first_h'], info['use_hex'][0].upper())
    gcodes += ''.join('<layer top_z="%.6f" type="2" extruder="%d" color="%s" extra="" gcode="tool_change"/>\n' % (x['z'], x['filament'], x['hex'].upper()) for x in swaps)
    custom = ('<?xml version="1.0" encoding="utf-8"?>\n<custom_gcodes_per_layer>\n<plate>\n<plate_info id="1"/>\n' + gcodes + '<mode value="MultiAsSingle"/>\n</plate>\n</custom_gcodes_per_layer>')
    model_settings = ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <object id="2">\n    <metadata key="name" value="' + title + '"/>\n    <metadata key="extruder" value="1"/>\n'
                      '    <metadata face_count="%d"/>\n    <part id="1" subtype="normal_part">\n      <metadata key="name" value="' % len(f) + title + '"/>\n'
                      '      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>\n      <metadata key="source_object_id" value="0"/>\n      <metadata key="source_volume_id" value="0"/>\n'
                      '      <mesh_stat face_count="%d" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>\n    </part>\n  </object>\n'
                      '  <plate>\n    <metadata key="plater_id" value="1"/>\n    <metadata key="plater_name" value=""/>\n    <metadata key="locked" value="false"/>\n'
                      '    <metadata key="filament_map_mode" value="Auto For Flush"/>\n    <metadata key="filament_maps" value="%s"/>\n    <model_instance>\n'
                      '      <metadata key="object_id" value="2"/>\n      <metadata key="instance_id" value="0"/>\n      <metadata key="identify_id" value="69"/>\n    </model_instance>\n  </plate>\n'
                      '  <assemble>\n   <assemble_item object_id="2" instance_id="0" transform="1 0 0 0 1 0 0 0 1 128 128 0" offset="0 0 0" />\n  </assemble>\n</config>\n'
                      % (len(f), ' '.join('1' for _ in info['use_hex'])))
    cfg = _bambu_cfg(info['use_hex'], info['layer_h'], info['first_h'])
    ct = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
          ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
          ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
          ' <Default Extension="png" ContentType="image/png"/>\n <Default Extension="gcode" ContentType="text/x.gcode"/>\n</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
            ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" />\n</Relationships>')
    rels3d = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
              ' <Relationship Target="/3D/Objects/object_1.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n</Relationships>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', ct)
        z.writestr('_rels/.rels', rels)
        z.writestr('3D/3dmodel.model', main)
        z.writestr('3D/_rels/3dmodel.model.rels', rels3d)
        z.writestr('3D/Objects/object_1.model', obj_model)
        z.writestr('Metadata/model_settings.config', model_settings)
        z.writestr('Metadata/project_settings.config', json.dumps(cfg, ensure_ascii=False, indent=4))
        z.writestr('Metadata/custom_gcode_per_layer.xml', custom)
        z.writestr('Metadata/filament_sequence.json', '{"plate_1":{"nozzle_sequence":[],"optimal_assignment":[],"sequence":[]}}')
        z.writestr('Metadata/slice_info.config', '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <header>\n    <header_item key="X-BBL-Client-Type" value="slicer"/>\n    <header_item key="X-BBL-Client-Version" value="02.06.00.51"/>\n  </header>\n</config>\n')
        z.writestr('Metadata/cut_information.xml', '<?xml version="1.0" encoding="utf-8"?>\n<objects>\n <object id="1">\n  <cut_id id="0" check_sum="1" connectors_cnt="0"/>\n </object>\n</objects>')
    return buf.getvalue()


def box_levels(img, n, side, smooth, speck, poster, order):
    """Étiquettes de tons (0 = le plus sombre) pour la boîte lumineuse : n + 1 tons, donc n feuilles ; renvoie (labels, palette, size)."""
    labels, palette, size, _d = quantize(img, n + 1, smooth, speck, False, 'dark_first', max_layers=n + 1, work_side=side, poster=poster)
    m = len(palette)
    if order == 'light_first':
        valid = labels >= 0
        labels = np.where(valid, (m - 1) - labels, labels)
        palette = palette[::-1]
    return labels, palette, size


def box_masks(labels, width_mm, border_mm, bridge_mm):
    """Un masque plein par feuille : la feuille j garde les tons <= j ; une bordure pleine tient la feuille et les îlots flottants sont reliés à la bordure par des ponts."""
    from PIL import Image, ImageDraw
    from scipy import ndimage
    h, w = labels.shape
    px = float(w) / float(width_mm)
    bw = max(2, int(round(border_mm * px)))
    ring = np.ones((h, w), dtype=bool)
    ring[bw:h - bw, bw:w - bw] = False
    bar = max(2, int(round(bridge_mm * px)))
    min_area = max(12, int(round((2.0 * px) ** 2)))
    m = int(labels.max()) + 1
    out = []
    stats = {'bridged': 0, 'dropped': 0}
    for j in range(max(1, m - 1)):
        solid = ((labels >= 0) & (labels <= j)) | ring
        lab, cnt = ndimage.label(solid)
        main = lab == lab[0, 0] if lab[0, 0] else np.zeros_like(solid)
        rest = solid & ~main
        if rest.any():
            rl, rn = ndimage.label(rest)
            sizes = ndimage.sum(rest, rl, index=np.arange(1, rn + 1))
            dist, (iy, ix) = ndimage.distance_transform_edt(~main, return_indices=True)
            canvas = Image.new('L', (w, h), 0)
            draw = ImageDraw.Draw(canvas)
            keep = np.zeros_like(solid)
            for k in range(1, rn + 1):
                if sizes[k - 1] < min_area:
                    stats['dropped'] += 1
                    continue
                comp = rl == k
                ys, xs = np.nonzero(comp)
                a = int(np.argmin(dist[ys, xs]))
                y0, x0 = int(ys[a]), int(xs[a])
                y1, x1 = int(iy[y0, x0]), int(ix[y0, x0])
                keep |= comp
                draw.line([(x0, y0), (x1, y1)], fill=1, width=bar)
                stats['bridged'] += 1
            solid = main | keep | (np.asarray(canvas) > 0)
        else:
            solid = main
        out.append(solid)
    return out, stats


def box_sheet_geoms(masks, size, width_mm, simplify, blur):
    from shapely import affinity
    w, h = size
    s = float(width_mm) / float(w)
    res = []
    for j, mk in enumerate(masks):
        g = _mask_geom(mk, simplify, blur)
        if g is None:
            continue
        g = affinity.scale(g, s, -s, origin=(0, 0))
        g = affinity.translate(g, 0, h * s)
        res.append({'index': j, 'hex': '#f2f2f2', 'label': 'Feuille %d' % (j + 1), 'geom': g})
    if not res:
        raise LayerError("Aucune feuille générée avec ces réglages")
    return res, w * s, h * s


def box_simulation(labels, size, wmm, hmm):
    """Image SVG de la boîte allumée : plus un pixel est masqué par des feuilles, plus il est sombre."""
    from PIL import Image
    m = int(labels.max()) + 1
    t = np.where(labels >= 0, 0.78 ** np.clip(m - 1 - labels, 0, None), 1.0)
    t = np.clip(t, 0.12, 1.0)
    base = np.array([255.0, 205.0, 120.0])
    arr = (t[:, :, None] * base[None, None, :]).clip(0, 255).astype(np.uint8)
    im = Image.fromarray(arr)
    side = 640
    k = side / float(max(im.size))
    if k < 1:
        im = im.resize((max(1, int(im.size[0] * k)), max(1, int(im.size[1] * k))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, 'PNG')
    uri = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')
    return ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 %.3f %.3f"><rect width="100%%" height="100%%" fill="#14110d"/>'
            '<image width="%.3f" height="%.3f" xlink:href="%s" href="%s"/></svg>') % (wmm, hmm, wmm, hmm, uri, uri)


def _rect(x0, y0, x1, y1):
    from shapely.geometry import box as _box
    return _box(x0, y0, x1, y1)


def box_slots(n, t, gap):
    if gap <= 0:
        return t, 0.0, t, n * t + 0.4
    rib = max(0.8, gap - 0.4)
    pitch = t + gap
    groove = pitch - rib
    return pitch, rib, groove, n * pitch - rib


def box_housing(wmm, hmm, n, p):
    """Boîtier à rainures : feuilles glissées par le haut, fenêtre à l'avant, rebord d'appui, chambre LED fermée, passage de câble dessous ou derrière, couvercle coulissant. Coordonnées d'assemblage (z = 0 : face avant de la première feuille)."""
    t, gap, bd = float(p['box_t']), float(p['box_gap']), float(p['box_border'])
    wall, clr, fr, lg, back = 2.0, 0.3, 1.6, 1.6, 2.0
    chamber = max(6.0, float(p['box_tray_h']))
    pitch, rib, groove, slot = box_slots(n, t, gap)
    lid_on = bool(p.get('box_lid', True))
    hole = str(p.get('box_hole') or 'bottom')
    win = _rect(bd, bd, wmm - bd, hmm - bd)
    outer = _rect(-wall, -wall, wmm + wall, hmm + wall)
    cavity = _rect(-clr, -clr, wmm + clr, hmm + wall + 2.0)
    inner = _rect(0, 0, wmm, hmm)
    nw = min(16.0, wmm * 0.3)
    nh = max(1.0, min(7.0, chamber - 3.0))
    notch = _rect(wmm / 2 - nw / 2, -wall - 1.0, wmm / 2 + nw / 2, 0.5) if hole == 'bottom' else None
    ly0, ly1 = hmm + 0.4, hmm + wall - 0.4
    gd = 0.8
    lgr = _rect(-wall - 1.0, ly0 - 0.2, wmm + wall - 0.8, ly1 + 0.2)
    chan = _rect(-wall - 1.0, ly0 - 0.2, -clr, ly1 + 0.2)
    front = outer.difference(win)
    sides = outer.difference(cavity)
    ledge = outer.difference(win)
    if lid_on:
        sides = sides.difference(chan)
    items = []
    if lid_on:
        items.append((front, -fr, -gd))
        items.append((front.difference(lgr), -gd, 0.0))
    else:
        items.append((front, -fr, 0.0))
    items.append((sides, 0.0, slot))
    arms = _rect(-clr, -clr, wmm + clr, hmm).difference(_rect(bd, bd, wmm - bd, hmm + 5.0))
    for k in range(max(0, n - 1)):
        if rib > 0:
            items.append((arms, k * pitch + groove, (k + 1) * pitch))
    z = slot
    if lid_on:
        items.append((ledge.difference(lgr), z, z + gd))
        items.append((ledge, z + gd, z + lg))
    else:
        items.append((ledge, z, z + lg))
    z += lg
    walls = outer.difference(inner)
    items.append((walls.difference(notch) if notch is not None else walls, z, z + nh))
    items.append((walls, z + nh, z + chamber))
    z += chamber
    plate = outer if hole != 'back' else outer.difference(_rect(wmm / 2 - nw / 2, 4.0, wmm / 2 + nw / 2, 4.0 + nh))
    items.append((plate, z, z + back))
    lid = None
    if lid_on:
        x0, x1 = -wall, wmm + clr - 0.1
        z0, z1 = -gd + 0.2, slot + gd - 0.2
        lid = ([(_rect(x0, ly0, x1, ly1), z0, z1)], [(_rect(x0, 0.0, x1, z1 - z0), 0.0, ly1 - ly0)])
    return items, z + back, lid


def build_box_meshes(sheets, wmm, hmm, p):
    """Feuilles, entretoises et boîtier de LED, rangés en grille à plat : une pièce par objet 3MF."""
    from shapely import affinity
    t, gap, bd = float(p['box_t']), float(p['box_gap']), float(p['box_border'])
    full = _rect(0, 0, wmm, hmm)
    objs = [(L['label'], L['hex'], [(L['geom'], 0.0, t)]) for L in sheets]
    if gap > 0 and not p['box_tray']:
        ring = full.difference(_rect(bd, bd, wmm - bd, hmm - bd))
        for k in range(max(0, len(sheets) - 1)):
            objs.append(('Entretoise %d' % (k + 1), '#3c3c3c', [(ring, 0.0, gap)]))
    if p['box_tray']:
        hs, zt, lid = box_housing(wmm, hmm, len(sheets), p)
        objs.append(('Boîtier', '#242424', [(g, zt - b, zt - a) for g, a, b in hs]))
        if lid:
            objs.append(('Couvercle', '#242424', lid[1]))
    cols = max(1, int(250.0 // (wmm + 8.0)))
    out = []
    total = 0
    for slot, (label, hx, items) in enumerate(objs):
        cx, cy = (slot % cols) * (wmm + 8.0), (slot // cols) * (hmm + 8.0)
        vs, fs, off = [], [], 0
        for g, z0, z1 in items:
            for pl in _polys(affinity.translate(g, cx, cy)):
                if pl.area < 1e-6:
                    continue
                v, f = _tri_poly(pl, z0, z1)
                vs.append(v)
                fs.append(f + off)
                off += len(v)
        if not vs:
            continue
        f = np.vstack(fs)
        total += len(f)
        if total > MAX_FACES:
            raise LayerError("Modèle trop détaillé : réduisez le nombre de feuilles ou augmentez la simplification")
        out.append(({'hex': hx, 'label': label}, np.vstack(vs), f))
    return out


def build_box_preview(sheets, wmm, hmm, p):
    """Lampe assemblée (feuilles, entretoises, boîtier) en coordonnées d'assemblage, pour l'aperçu 3D coloré."""
    t, gap, bd = float(p['box_t']), float(p['box_gap']), float(p['box_border'])
    full = _rect(0, 0, wmm, hmm)
    step = t + gap
    off = 0.0
    if p['box_tray']:
        pitch, _rib, groove, _slot = box_slots(len(sheets), t, gap)
        step, off = pitch, (groove - t) / 2.0
    parts = []
    for k, L in enumerate(sheets):
        parts.append((float(k), L['label'], L['hex'], [(L['geom'], k * step + off, k * step + off + t)]))
    if gap > 0 and not p['box_tray']:
        ring = full.difference(_rect(bd, bd, wmm - bd, hmm - bd))
        for k in range(max(0, len(sheets) - 1)):
            parts.append((k + 0.5, 'Entretoise %d' % (k + 1), '#3c3c3c', [(ring, k * step + t, (k + 1) * step)]))
    if p['box_tray']:
        hs, _zt, lid = box_housing(wmm, hmm, len(sheets), p)
        parts.append((float(len(sheets)), 'Boîtier', '#242424', hs))
        if lid:
            parts.append((float(len(sheets)) + 1.0, 'Couvercle', '#242424', lid[0]))
    out = []
    total = 0
    for idx, label, hx, items in parts:
        vs, fs, off = [], [], 0
        for g, z0, z1 in items:
            for pl in _polys(g):
                if pl.area < 1e-6:
                    continue
                v, f = _tri_poly(pl, z0, z1)
                vs.append(v)
                fs.append(f + off)
                off += len(v)
        if not vs:
            continue
        f = np.vstack(fs)
        total += len(f)
        if total > MAX_FACES:
            raise LayerError("Modèle trop détaillé : réduisez le nombre de feuilles ou augmentez la simplification")
        out.append({'idx': idx, 'name': label, 'hex': hx, 'v': np.round(np.vstack(vs), 2).ravel().tolist(), 'f': f.ravel().tolist()})
    return out


_LAST = {}


def _process_cached(data):
    if data.get('quick') is True or data.get('mode') != 'box':
        return _process(data)
    key = repr(sorted(data.items()))
    if _LAST.get('key') == key:
        return _LAST['res']
    res = _process(data)
    _LAST.clear()
    _LAST.update(key=key, res=res)
    return res


def api_color_layers_box3d():
    try:
        data = request.get_json(silent=True) or {}
        data['mode'] = 'box'
        p, palette, sheets, wmm, hmm = _process_cached(data)
        return jsonify({"parts": build_box_preview(sheets, wmm, hmm, p), "size": [round(wmm, 2), round(hmm, 2)], "depth": p['box']['depth']})
    except (ValueError, LayerError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Couches de couleur] aperçu 3D impossible : {e}")
        return jsonify({"error": f"Aperçu 3D impossible : {e}"}), 500


def to_svg_box(sheets, wmm, hmm):
    rows = []
    for k, L in enumerate(sheets):
        d = geom_path(L['geom'], flip_h=hmm)
        if d:
            y = k * (hmm + 10.0)
            rows.append(f'<g id="feuille-{k + 1}" transform="translate(0 {y:.3f})"><path d="{d}" fill="none" stroke="#ff0000" stroke-width="0.1" fill-rule="evenodd"/></g>')
    total = len(sheets) * (hmm + 10.0) - 10.0
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" '
            f'width="{wmm:.2f}mm" height="{total:.2f}mm" viewBox="0 0 {wmm:.3f} {total:.3f}">' + ''.join(rows) + '</svg>')



def _clean_name(name, ext=''):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', (name or '').strip()).strip('. ')
    for e in ('.stl', '.3mf', '.svg'):
        if name.lower().endswith(e):
            name = name[:-len(e)].rstrip('. ')
    return (name or 'couches')[:120]


def _params(data):
    mode = str(data.get('mode') or 'stacked')
    if mode not in ('stacked', 'flat', 'hue', 'box'):
        raise LayerError("Mode inconnu")
    order = str(data.get('order') or 'dark_first')
    if order not in ('dark_first', 'light_first'):
        order = 'dark_first'
    return {
        'detail': int(_num(data, 'detail', 0, 0, 2)),
        'poster': data.get('style') == 'poster',
        'colors': int(_num(data, 'colors', 4, 2, 4)),
        'detect': int(_num(data, 'detect', _num(data, 'colors', 4, 2, 4), 2, MAX_COLORS)),
        'smooth': _num(data, 'smooth', 1.2, 0, 5),
        'min_speck': _num(data, 'min_speck', 40, 0, 5000),
        'simplify': _num(data, 'simplify', 0.35, 0, 5),
        'width_mm': _num(data, 'width_mm', 80, 5, MAX_SIZE_MM),
        'layer_h': _num(data, 'layer_h', 0.2, 0.04, 10),
        'base_mm': _num(data, 'base_mm', 0, 0, 20),
        'drop_bg': data.get('drop_bg', True) is not False,
        'cmap': {str(k)[:9].lower(): str(v)[:9].lower() for k, v in (data.get('cmap') or {}).items() if re.match(r'^#[0-9a-fA-F]{6}$', str(k)) and re.match(r'^#[0-9a-fA-F]{6}$', str(v))} if isinstance(data.get('cmap'), dict) else {},
        'actions': {str(k)[:9].lower(): v for k, v in (data.get('actions') or {}).items() if v in ('ignore', 'merge')} if isinstance(data.get('actions'), dict) else {},
        'mode': mode,
        'order': order,
        'max_h': _num(data, 'max_h', 2.24, 0.5, 8),
        'box_n': int(_num(data, 'box_n', 6, 2, 9)),
        'box_t': _num(data, 'box_t', 2.0, 0.4, 6),
        'box_gap': _num(data, 'box_gap', 3.0, 0, 20),
        'box_border': _num(data, 'box_border', 6.0, 2, 30),
        'box_bridge': _num(data, 'box_bridge', 1.6, 0.8, 5),
        'box_colors': data.get('box_colors', True) is not False,
        'box_tray': data.get('box_tray', True) is not False,
        'box_tray_h': _num(data, 'box_tray_h', 15.0, 6, 50),
        'box_lid': data.get('box_lid', True) is not False,
        'box_hole': 'back' if data.get('box_hole') == 'back' else 'bottom',
        'tds': {str(k)[:9].lower(): float(v) for k, v in (data.get('tds') or {}).items() if re.match(r'^#[0-9a-fA-F]{6}$', str(k)) and isinstance(v, (int, float)) and 0.1 <= float(v) <= 20} if isinstance(data.get('tds'), dict) else {},
    }


def _process_hue(data, p, img, side, smooth, simp):
    lh = p['layer_h']
    first_h = round(2 * lh, 4)
    levels = int(max(4, min(80, 1 + round((p['max_h'] - first_h) / lh))))
    if data.get('quick') is True:
        levels = min(levels, 80)
    labels, ranks, size, tops, info = hueforge(img, p['colors'], p['cmap'], p['tds'], levels, first_h, lh, side, p['poster'], smooth, p['order'])
    layers, wmm, hmm = build_layers(labels, ranks, size, p['width_mm'], 'stacked', simp, max(0.3, smooth * (0.55 if p['poster'] else 0.4)))
    for L in layers:
        L['z1'] = tops[L['index']]
        L['z0'] = tops[L['index'] - 1] if L['index'] else 0.0
    p['hue'] = info
    p['dropped'] = []
    palette = [(info['det_hex'][j], info['use_pct'][j], info['use_hex'][j]) for j in range(len(info['det_hex']))]
    return p, palette, layers, wmm, hmm


def _process_box(data, p, img, side, smooth, speck, simp):
    labels, palette, size = box_levels(img, p['box_n'], side, smooth, speck, p['poster'], p['order'])
    masks, stats = box_masks(labels, p['width_mm'], p['box_border'], p['box_bridge'])
    sheets, wmm, hmm = box_sheet_geoms(masks, size, p['width_mm'], simp, max(0.4, smooth * 0.4))
    if p['box_colors']:
        for L in sheets:
            if L['index'] < len(palette):
                L['hex'] = palette[L['index']][0]
    n = len(sheets)
    depth = box_housing(wmm, hmm, n, p)[1] + 1.6 if p['box_tray'] else n * p['box_t'] + max(0, n - 1) * p['box_gap']
    p['box'] = {'n': n, 'bridged': stats['bridged'], 'dropped': stats['dropped'], 'depth': round(depth, 1), 'sim': box_simulation(labels, size, wmm, hmm)}
    p['dropped'] = []
    return p, [(h, c, h) for h, c in palette], sheets, wmm, hmm


def _process(data):
    p = _params(data)
    img = _decode_image(data)
    side = WORK_SIDES[p['detail']]
    smooth, speck, simp = p['smooth'], p['min_speck'], p['simplify']
    if data.get('quick') is True and side > QUICK_SIDE:
        f = QUICK_SIDE / float(side)
        side, smooth, speck, simp = QUICK_SIDE, smooth * f, speck * f * f, simp * f
    if p['mode'] == 'hue':
        return _process_hue(data, p, img, side, smooth, simp)
    if p['mode'] == 'box':
        return _process_box(data, p, img, side, smooth, speck, simp)
    labels, palette, size, dropped = quantize(img, max(p['detect'], p['colors']), smooth, speck, p['drop_bg'], p['order'], actions=p['actions'], max_layers=p['colors'], work_side=side, poster=p['poster'])
    palette = [(h, c, p['cmap'].get(h, h)) for h, c in palette]
    layers, wmm, hmm = build_layers(labels, [(m, c) for h, c, m in palette], size, p['width_mm'], p['mode'], simp, max(0.5 if p['detail'] == 0 and side == WORK_SIDES[0] else 0.3, smooth * (0.55 if p['poster'] else 0.4)))
    p['dropped'] = dropped
    return p, [(h, c, m) for h, c, m in palette], layers, wmm, hmm


def api_color_layers_preview():
    try:
        p, palette, layers, wmm, hmm = _process_cached(request.get_json(silent=True) or {})
        svg = p['box']['sim'] if p['mode'] == 'box' else to_svg(layers, wmm, hmm)
        box = {k: v for k, v in p['box'].items() if k != 'sim'} if p['mode'] == 'box' else None
        return jsonify({"box": box, "svg": svg, "palette": [{"src": h, "hex": m, "pct": c} for h, c, m in palette], "dropped": p['dropped'], "size": [round(wmm, 2), round(hmm, 2)],
                        "height": p['box']['depth'] if p['mode'] == 'box' else p['hue']['max_h'] if p['mode'] == 'hue' else (round(p['base_mm'] + len(layers) * p['layer_h'], 2) if p['mode'] == 'stacked' else round(p['layer_h'], 2)),
                        "hue": p.get('hue')})
    except (ValueError, LayerError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Couches de couleur] aperçu impossible : {e}")
        return jsonify({"error": f"Aperçu impossible : {e}"}), 500


def api_color_layers_convert():
    data = request.get_json(silent=True) or {}
    try:
        fmt = str(data.get('format') or '3mf').lower()
        if fmt not in ('svg', '3mf', 'stl', 'bambu', 'plates'):
            raise LayerError("Format inconnu")
        p, palette, layers, wmm, hmm = _process(data)
        folder = _dest_dir(str(data.get('source_id') or '').strip() or None, data.get('target_subfolder'))
        name = _clean_name(data.get('filename') or 'couches')
        faces = 0
        if fmt == 'bambu' and p['mode'] != 'hue':
            raise LayerError("Le format Bambu / Orca demande le mode HueForge")
        if fmt == 'plates' and p['mode'] != 'box':
            raise LayerError("Le format multi-plateaux demande le mode Boîte lumineuse")
        if fmt == 'svg':
            blob, size = (to_svg_box(layers, wmm, hmm) if p['mode'] == 'box' else to_svg(layers, wmm, hmm)).encode('utf-8'), [wmm, hmm, 0.0]
        else:
            meshes = build_box_meshes(layers, wmm, hmm, p) if p['mode'] == 'box' else build_meshes(layers, p['mode'], p['layer_h'], p['base_mm'])
            allv = np.vstack([m[1] for m in meshes])
            size = (allv.max(axis=0) - allv.min(axis=0)).tolist()
            faces = int(sum(len(m[2]) for m in meshes))
            if fmt == 'plates':
                blob = to_3mf_plates(meshes, name)
            elif fmt == 'bambu':
                if p['mode'] != 'hue':
                    raise LayerError("Le format Bambu / Orca demande le mode HueForge")
                blob = to_3mf_bambu(meshes, name, p['hue'], wmm, hmm)
            else:
                blob = to_stl(meshes) if fmt == 'stl' else to_3mf(meshes, name)
        out_path = _out_path(folder, name, '.3mf' if fmt in ('bambu', 'plates') else '.' + fmt)
        _write_bytes(out_path, blob)
    except (ValueError, LayerError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Couches de couleur] échec : {e}")
        return jsonify({"error": f"Échec de la création du fichier : {e}"}), 500
    try:
        invalidate_cache()
    except Exception:
        pass
    return jsonify({"output_path": out_path, "output_filename": os.path.basename(_unc(out_path)), "size": [round(x, 2) for x in size], "faces": faces,
                    "layers": len(layers), "flat": fmt == 'svg'})


_ROUTES = (
    ('/api/x/color-layers/folders', ['GET'], 'api_color_layers_folders', ('login_required', )),
    ('/api/x/color-layers/browse', ['POST'], 'api_color_layers_browse', ('login_required', '_owner_post')),
    ('/api/x/color-layers/mkdir', ['POST'], 'api_color_layers_mkdir', ('login_required', '_owner_post')),
    ('/api/x/color-layers/preview', ['POST'], 'api_color_layers_preview', ('login_required', '_owner_post')),
    ('/api/x/color-layers/box3d', ['POST'], 'api_color_layers_box3d', ('login_required', '_owner_post')),
    ('/api/x/color-layers/convert', ['POST'], 'api_color_layers_convert', ('login_required', '_owner_post', '_asyncable')),
)


def init(ns, routes=True):
    """Reçoit les services de main.py (dict des globals) et enregistre les routes Flask."""
    g = globals()
    g['_MAIN'] = ns
    missing = [n for n in _REQUIRED if n not in ns]
    if missing:
        raise RuntimeError(f"color_layers.init : services manquants : {missing}")
    for n in _REQUIRED + _OPTIONAL + _OVERRIDABLE:
        if n in ns:
            g[n] = ns[n]
    if routes:
        for rule, methods, fname, decos in _ROUTES:
            view = g[fname]
            for d in reversed(decos):
                view = g[d](view)
            g['app'].add_url_rule(rule, endpoint='color_layers_' + fname, view_func=view, methods=methods)
    return {}
