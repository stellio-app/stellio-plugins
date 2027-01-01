"""Stellio — plugin signé « Multi-parts → Multicolore » (catalogue stellio-plugins)

Prend un modèle multi-pièces (3MF avec plusieurs objets/parties colorés, ou STL / OBJ en plusieurs morceaux), détecte les couleurs, les regroupe en
filaments et assemble le tout en UN seul fichier 3MF (Bambu Studio / OrcaSlicer : un objet, plusieurs parties, un filament par partie) pour une impression
multicolore en une fois. Fichier lu localement, enregistré dans une source de la bibliothèque.
Plugin à code hôte : installé signé par une clé de confiance (voir docs/plugins.md). Routes : /api/x/multipart-color/… ; page : multi.html.
"""
import base64
import io
import json
import os
import re
import secrets
import struct
import uuid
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
_OPTIONAL = ('run_view_async', '_wv_dialog', '_is_path_within_sources')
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
_is_path_within_sources = None

import numpy as np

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


def api_multipart_color_folders():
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
        app_logger.warning(f"[Multi-parts] dossiers illisibles : {e}")
        return jsonify({"error": "Dossier illisible"}), 400


def api_multipart_color_mkdir():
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
        app_logger.warning(f"[Multi-parts] création de dossier impossible : {e}")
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


def api_multipart_color_browse():
    """Ouvre l'explorateur de fichiers de Stellio (application de bureau) pour choisir le dossier d'enregistrement.
    Le dossier doit se trouver dans une source de la bibliothèque : on renvoie la source et le sous-dossier correspondants."""
    try:
        import webview
        dlg = _wv_dialog(webview, 'FOLDER') if _wv_dialog else webview.FOLDER_DIALOG
        result = webview.windows[0].create_file_dialog(dlg)
    except (ImportError, IndexError, AttributeError):
        return jsonify({"error": "L'explorateur n'est disponible que dans l'application de bureau", "code": "no_picker"}), 501
    except Exception as e:
        app_logger.warning(f"[Multi-parts] explorateur : {e}")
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
    for e in ('.stl', '.3mf', '.obj'):
        if name.lower().endswith(e):
            name = name[:-len(e)].rstrip('. ')
    return (name or 'multicolore')[:120]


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




_UNITS = {'micron': 0.001, 'millimeter': 1.0, 'centimeter': 10.0, 'meter': 1000.0, 'inch': 25.4, 'foot': 304.8}
_SKIP_SUBTYPES = ('modifier_part', 'negative_part', 'support_blocker', 'support_enforcer')
MAX_UPLOAD = 120 * 1024 * 1024
MAX_FILE = 400 * 1024 * 1024
MAX_PARTS = 400
MAX_FACES = 3000000
_CACHE = {}
_PALETTE = ('#E6194B', '#3CB44B', '#4363D8', '#F58231', '#911EB4', '#42D4F4', '#F032E6', '#BFEF45', '#FABED4', '#469990', '#DCBEFF', '#9A6324', '#FFE119', '#800000', '#AAFFC3', '#808000')


class MultiError(ValueError):
    pass


def _local(tag):
    return tag.rsplit('}', 1)[-1] if isinstance(tag, str) else ''


def _hex(value):
    v = str(value or '').strip().lstrip('#')
    if re.fullmatch(r'[0-9a-fA-F]{8}', v):
        v = v[:6]
    if re.fullmatch(r'[0-9a-fA-F]{6}', v):
        return '#' + v.upper()
    if re.fullmatch(r'[0-9a-fA-F]{3}', v):
        return '#' + ''.join(c * 2 for c in v).upper()
    return None


def _parse_matrix(text):
    try:
        a = [float(x) for x in str(text).split()]
    except ValueError:
        return np.eye(4)
    if len(a) != 12:
        return np.eye(4)
    m = np.eye(4)
    m[:3, :3] = np.array([[a[0], a[1], a[2]], [a[3], a[4], a[5]], [a[6], a[7], a[8]]]).T
    m[:3, 3] = [a[9], a[10], a[11]]
    return m


def _model_file(zf, path):
    key = path.lstrip('/')
    try:
        return zf.read(key)
    except KeyError:
        low = {n.lower(): n for n in zf.namelist()}
        if key.lower() in low:
            return zf.read(low[key.lower()])
        raise MultiError(f"Fichier interne introuvable dans le 3MF : {path}")


def _read_model_xml(blob):
    root = _safe_fromstring(blob)
    unit = _UNITS.get(str(root.get('unit') or 'millimeter').lower(), 1.0)
    colors = {}
    objs = {}
    for res in root:
        if _local(res.tag) != 'resources':
            continue
        for el in res:
            tag = _local(el.tag)
            rid = el.get('id')
            if tag == 'basematerials':
                colors[rid] = [_hex(b.get('displaycolor')) for b in el if _local(b.tag) == 'base']
            elif tag == 'colorgroup':
                colors[rid] = [_hex(c.get('color')) for c in el if _local(c.tag) == 'color']
            elif tag == 'object':
                ob = {'id': rid, 'name': el.get('name') or '', 'type': el.get('type') or 'model', 'pid': el.get('pid'), 'pindex': el.get('pindex'), 'mesh': None, 'components': []}
                for ch in el:
                    t = _local(ch.tag)
                    if t == 'mesh':
                        vs, ts = [], []
                        for part in ch:
                            pt = _local(part.tag)
                            if pt == 'vertices':
                                vs = [(float(v.get('x')), float(v.get('y')), float(v.get('z'))) for v in part]
                            elif pt == 'triangles':
                                ts = [(int(t_.get('v1')), int(t_.get('v2')), int(t_.get('v3')), t_.get('pid'), t_.get('p1')) for t_ in part]
                        ob['mesh'] = (vs, ts)
                    elif t == 'components':
                        for c in ch:
                            if _local(c.tag) == 'component':
                                path = None
                                for k, v in c.attrib.items():
                                    if _local(k) == 'path':
                                        path = v
                                ob['components'].append((path, c.get('objectid'), _parse_matrix(c.get('transform') or '')))
                objs[rid] = ob
    items = []
    for b in root:
        if _local(b.tag) == 'build':
            for it in b:
                if _local(it.tag) == 'item':
                    items.append((it.get('objectid'), _parse_matrix(it.get('transform') or '')))
    return {'unit': unit, 'colors': colors, 'objects': objs, 'items': items}


def _bambu_settings(zf):
    info = {'objects': {}, 'colors': [], 'plates': {}, 'assemble': {}}
    names = {n.lower(): n for n in zf.namelist()}
    if 'metadata/model_settings.config' in names:
        try:
            root = _safe_fromstring(zf.read(names['metadata/model_settings.config']))
            for pl in root:
                if _local(pl.tag) != 'plate':
                    continue
                pid = None
                for ch in pl:
                    if _local(ch.tag) == 'metadata' and ch.get('key') == 'plater_id':
                        pid = ch.get('value')
                    elif _local(ch.tag) == 'model_instance':
                        for m in ch:
                            if _local(m.tag) == 'metadata' and m.get('key') == 'object_id':
                                info['plates'][m.get('value')] = pid
            for asm in root:
                if _local(asm.tag) != 'assemble':
                    continue
                for it in asm:
                    if _local(it.tag) == 'assemble_item' and it.get('object_id') and it.get('transform'):
                        info['assemble'][it.get('object_id')] = _parse_matrix(it.get('transform'))
            for ob in root:
                if _local(ob.tag) != 'object':
                    continue
                d = {'name': '', 'extruder': None, 'parts': {}}
                for ch in ob:
                    t = _local(ch.tag)
                    if t == 'metadata':
                        if ch.get('key') == 'name':
                            d['name'] = ch.get('value') or ''
                        elif ch.get('key') == 'extruder':
                            d['extruder'] = ch.get('value')
                    elif t == 'part':
                        pd = {'name': '', 'extruder': None, 'subtype': ch.get('subtype') or 'normal_part'}
                        for m in ch:
                            if _local(m.tag) == 'metadata':
                                if m.get('key') == 'name':
                                    pd['name'] = m.get('value') or ''
                                elif m.get('key') == 'extruder':
                                    pd['extruder'] = m.get('value')
                        d['parts'][ch.get('id')] = pd
                info['objects'][ob.get('id')] = d
        except Exception:
            info['objects'] = {}
    if 'metadata/project_settings.config' in names:
        try:
            cfg = json.loads(zf.read(names['metadata/project_settings.config']).decode('utf-8', 'replace'))
            info['colors'] = [_hex(c) for c in (cfg.get('filament_colour') or [])]
        except Exception:
            info['colors'] = []
    return info


def _prusa_settings(zf):
    info = {'objects': {}, 'colors': []}
    names = {n.lower(): n for n in zf.namelist()}
    if 'metadata/slic3r_pe_model.config' in names:
        try:
            root = _safe_fromstring(zf.read(names['metadata/slic3r_pe_model.config']))
            for ob in root:
                if _local(ob.tag) != 'object':
                    continue
                vols = []
                for ch in ob:
                    if _local(ch.tag) == 'volume':
                        vd = {'first': int(ch.get('firstid')), 'last': int(ch.get('lastid')), 'name': '', 'extruder': None, 'modifier': False}
                        for m in ch:
                            if _local(m.tag) == 'metadata':
                                if m.get('key') == 'name':
                                    vd['name'] = m.get('value') or ''
                                elif m.get('key') == 'extruder':
                                    vd['extruder'] = m.get('value')
                                elif m.get('key') in ('modifier', 'volume_type'):
                                    vd['modifier'] = str(m.get('value')).lower() in ('1', 'true', 'modifierpart', 'parametermodifier')
                        vols.append(vd)
                info['objects'][ob.get('id')] = vols
        except Exception:
            info['objects'] = {}
    if 'metadata/slic3r_pe.config' in names:
        try:
            txt = zf.read(names['metadata/slic3r_pe.config']).decode('utf-8', 'replace')
            m = re.search(r'^;\s*(?:extruder_colour|filament_colour)\s*=\s*(.+)$', txt, re.M)
            if m:
                info['colors'] = [_hex(c) for c in re.findall(r'#[0-9A-Fa-f]{6,8}', m.group(1))]
        except Exception:
            pass
    return info


def _tri_color(model, ob, pid, p1):
    pid = pid if pid is not None else ob.get('pid')
    idx = p1 if p1 is not None else ob.get('pindex')
    if pid is None or idx is None:
        return None
    lst = model['colors'].get(pid)
    try:
        return lst[int(idx)] if lst else None
    except (ValueError, IndexError):
        return None


def _parse_3mf(data):
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise MultiError("Fichier 3MF illisible (archive invalide)")
    if sum(i.file_size for i in zf.infolist()) > 2 * 1024 * 1024 * 1024:
        raise MultiError("3MF trop volumineux une fois décompressé")
    rels = None
    try:
        rels = _safe_fromstring(zf.read('_rels/.rels'))
    except Exception:
        rels = None
    main_path = '3D/3dmodel.model'
    if rels is not None:
        for r in rels:
            if str(r.get('Type') or '').endswith('/3dmodel') and r.get('Target'):
                main_path = r.get('Target').lstrip('/')
                break
    models = {}

    def load(path):
        key = path.lstrip('/')
        if key not in models:
            models[key] = _read_model_xml(_model_file(zf, key))
        return models[key]

    main = load(main_path)
    bambu = _bambu_settings(zf)
    prusa = _prusa_settings(zf)
    ext_colors = bambu['colors'] or prusa['colors']
    parts = []
    cur_plate = [None]

    def ext_hex(ext):
        try:
            i = int(ext) - 1
        except (TypeError, ValueError):
            return None
        return ext_colors[i] if 0 <= i < len(ext_colors) else None

    cur_item = [None, None]

    def emit(name, vs, tris_idx, model, ob, hexcolor, source, matrix, extruder=None):
        if len(tris_idx) == 0:
            return
        parts.append({'name': name, 'hex': hexcolor, 'source': source, 'extruder': extruder, 'v': vs, 'f': tris_idx, 'matrix': matrix, 'plate': cur_plate[0],
                      'top': cur_item[0], 'item': cur_item[1]})

    def walk(path, oid, matrix, top_oid, depth, comp_of=None):
        if depth > 12:
            raise MultiError("Imbrication de composants trop profonde")
        model = load(path) if path else main
        ob = model['objects'].get(str(oid))
        if ob is None:
            return
        scale = model['unit']
        if ob['mesh'] is not None and ob['mesh'][0] and ob['mesh'][1]:
            vs = np.array(ob['mesh'][0], dtype=np.float64)
            ts = ob['mesh'][1]
            tri = np.array([(a, b, c) for a, b, c, _p, _q in ts], dtype=np.int64)
            if tri.size and (tri.max() >= len(vs) or tri.min() < 0):
                raise MultiError("Triangle invalide dans le 3MF")
            vs = vs * scale
            m = matrix.copy()
            vh = np.hstack([vs, np.ones((len(vs), 1))]) @ m.T
            vs = vh[:, :3]
            if np.linalg.det(m[:3, :3]) < 0:
                tri = tri[:, ::-1]
            tcol = [_tri_color(model, ob, p, q) for _a, _b, _c, p, q in ts]
            ob_name = ob['name'] or ''
            bs = bambu['objects'].get(str(top_oid))
            part_name = ob_name
            extruder = None
            ex_hex = None
            if bs is not None:
                pd = bs['parts'].get(str(oid))
                if pd is not None:
                    if pd['subtype'] in _SKIP_SUBTYPES:
                        return
                    part_name = pd['name'] or part_name
                    extruder = pd['extruder'] or bs['extruder']
                else:
                    part_name = part_name or bs['name']
                    extruder = bs['extruder']
                ex_hex = ext_hex(extruder)
            vols = prusa['objects'].get(str(oid))
            if vols and not bambu['objects']:
                for k, vd in enumerate(vols):
                    if vd['modifier']:
                        continue
                    sel = tri[vd['first']:vd['last'] + 1]
                    emit(vd['name'] or (ob_name + ' ' + str(k + 1)).strip(), vs, sel, model, ob, ext_hex(vd['extruder']), 'extruder' if ext_hex(vd['extruder']) else None, matrix, vd['extruder'])
                return
            distinct = [c for c in dict.fromkeys(tcol) if c]
            if ex_hex or len(distinct) <= 1:
                col = ex_hex or (distinct[0] if distinct else None)
                src = 'extruder' if ex_hex else ('material' if col else None)
                emit(part_name, vs, tri, model, ob, col, src, matrix, extruder)
            else:
                tc = np.array([c or '' for c in tcol])
                for c in distinct:
                    emit((part_name + ' · ' + c) if part_name else c, vs, tri[tc == c], model, ob, c, 'material', matrix)
                rest = tri[tc == '']
                emit((part_name + ' · ?') if part_name else 'Sans couleur', vs, rest, model, ob, None, None, matrix)
            return
        for cpath, cid, cm in ob['components']:
            walk((cpath.lstrip('/') if cpath else path), cid, matrix @ cm, top_oid, depth + 1)

    for oid, m in main['items']:
        top = main['objects'].get(str(oid))
        if top is None or top['type'] in ('support', 'solidsupport', 'surface'):
            continue
        cur_plate[0] = bambu['plates'].get(str(oid))
        cur_item[0], cur_item[1] = str(oid), m
        walk(main_path, oid, m, oid, 0)
    asm_map = bambu['assemble']
    for p in parts:
        a = asm_map.get(p.get('top'))
        p['asm'] = None
        if a is not None and p.get('item') is not None and abs(np.linalg.det(p['item'][:3, :3])) > 1e-9:
            p['asm'] = a @ np.linalg.inv(p['item'])
    return parts


def _weld(v, f, digits=4):
    key = np.round(v, digits)
    _u, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    return v[first], inv.reshape(-1)[f]


def _split_shells(v, f):
    if len(f) == 0:
        return []
    n = len(v)
    try:
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components
        rows = np.concatenate([f[:, 0], f[:, 1], f[:, 2]])
        cols = np.concatenate([f[:, 1], f[:, 2], f[:, 0]])
        g = coo_matrix((np.ones(len(rows), dtype=np.int8), (rows, cols)), shape=(n, n))
        _k, lab = connected_components(g, directed=False)
    except ImportError:
        parent = list(range(n))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for a, b, c in f.tolist():
            ra = find(a)
            parent[find(b)] = ra
            parent[find(c)] = ra
        lab = np.array([find(i) for i in range(n)])
    flab = lab[f[:, 0]]
    out = []
    for lb in np.unique(flab):
        out.append(f[flab == lb])
    return out


def _parse_stl(data):
    head = bytes(data[:80])
    tri = None
    if len(data) >= 84:
        n = struct.unpack('<I', data[80:84])[0]
        if 84 + n * 50 == len(data):
            arr = np.frombuffer(data, dtype=np.dtype([('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')]), count=n, offset=84)
            tri = arr['v'].reshape(-1, 3).astype(np.float64)
    if tri is None:
        if head.lstrip()[:5].lower() != b'solid':
            raise MultiError("STL illisible")
        txt = data.decode('utf-8', 'replace')
        nums = re.findall(r'vertex\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)', txt)
        tri = np.array(nums, dtype=np.float64).reshape(-1, 3)
    if len(tri) == 0 or len(tri) % 3:
        raise MultiError("STL vide ou invalide")
    f = np.arange(len(tri)).reshape(-1, 3)
    v, f = _weld(tri, f)
    return v, f


def _parse_obj(data):
    txt = data.decode('utf-8', 'replace')
    verts = []
    groups = {}
    order = []
    cur = 'Pièce 1'
    has_names = False
    for line in txt.splitlines():
        if line.startswith('v '):
            p = line.split()
            verts.append((float(p[1]), float(p[2]), float(p[3])))
        elif line[:2] in ('o ', 'g ') and line[2:].strip():
            cur = line[2:].strip()
            has_names = True
        elif line.startswith('usemtl ') and not has_names:
            cur = line[7:].strip() or cur
        elif line.startswith('f '):
            idx = []
            for tok in line.split()[1:]:
                i = int(tok.split('/')[0])
                idx.append(i - 1 if i > 0 else len(verts) + i)
            if cur not in groups:
                groups[cur] = []
                order.append(cur)
            for k in range(1, len(idx) - 1):
                groups[cur].append((idx[0], idx[k], idx[k + 1]))
    if not verts or not groups:
        raise MultiError("OBJ vide ou invalide")
    v = np.array(verts, dtype=np.float64)
    out = []
    for name in order:
        f = np.array(groups[name], dtype=np.int64)
        if f.size and (f.max() >= len(v) or f.min() < 0):
            raise MultiError("Face OBJ invalide")
        out.append((name, v, f))
    return out


def _finish_parts(raw):
    parts = []
    for i, p in enumerate(raw):
        f = np.asarray(p['f'], dtype=np.int64)
        used = np.unique(f)
        remap = np.full(len(p['v']), -1, dtype=np.int64)
        remap[used] = np.arange(len(used))
        v = np.asarray(p['v'], dtype=np.float64)[used]
        f = remap[f]
        ok = (f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])
        f = f[ok]
        if len(f) == 0:
            continue
        parts.append({'name': (p.get('name') or '').strip() or 'Pièce %d' % (len(parts) + 1), 'hex': p.get('hex'), 'source': p.get('source'), 'plate': p.get('plate'), 'asm': p.get('asm'), 'v': v, 'f': f})
    if not parts:
        raise MultiError("Aucune pièce exploitable dans ce fichier")
    if len(parts) > MAX_PARTS:
        raise MultiError(f"Trop de pièces ({len(parts)}) : maximum {MAX_PARTS}")
    if sum(len(p['f']) for p in parts) > MAX_FACES:
        raise MultiError("Modèle trop détaillé pour ce plugin")
    return parts


def parse_model(name, data):
    ext = os.path.splitext(name or '')[1].lower()
    if ext == '.3mf':
        raw = _parse_3mf(data)
        shells = False
    elif ext == '.stl':
        v, f = _parse_stl(data)
        raw = [{'name': 'Pièce %d' % (i + 1), 'v': v, 'f': s} for i, s in enumerate(_split_shells(v, f))]
        shells = True
    elif ext == '.obj':
        raw = []
        for nm, v, f in _parse_obj(data):
            raw.append({'name': nm, 'v': v, 'f': f})
        shells = False
        if len(raw) == 1:
            v, f = _weld(raw[0]['v'], raw[0]['f'])
            raw = [{'name': 'Pièce %d' % (i + 1), 'v': v, 'f': s} for i, s in enumerate(_split_shells(v, f))]
            shells = True
    else:
        raise MultiError("Format non pris en charge : utilisez un fichier 3MF, STL ou OBJ")
    return _finish_parts(raw), shells


def _bbox(parts):
    lo = np.min([p['v'].min(axis=0) for p in parts], axis=0)
    hi = np.max([p['v'].max(axis=0) for p in parts], axis=0)
    return lo, hi


def _decimate(v, f, target):
    if len(f) <= target:
        return v, f
    lo, hi = v.min(axis=0), v.max(axis=0)
    diag = float(np.linalg.norm(hi - lo)) or 1.0
    cell = diag / max(8.0, (target ** 0.5) * 1.2)
    for _ in range(14):
        q = np.floor((v - lo) / cell).astype(np.int64)
        key = q[:, 0] * 73856093 ^ q[:, 1] * 19349663 ^ q[:, 2] * 83492791
        uk, first, inv = np.unique(key, return_index=True, return_inverse=True)
        nv = np.zeros((len(uk), 3))
        cnt = np.bincount(inv, minlength=len(uk)).astype(np.float64)
        for k in range(3):
            nv[:, k] = np.bincount(inv, weights=v[:, k], minlength=len(uk)) / cnt
        nf = inv.reshape(-1)[f]
        ok = (nf[:, 0] != nf[:, 1]) & (nf[:, 1] != nf[:, 2]) & (nf[:, 0] != nf[:, 2])
        nf = nf[ok]
        if len(nf) <= target * 1.3:
            return nv, nf
        cell *= 1.35
    return nv, nf


def _cache_put(uid, name, parts, shells):
    token = secrets.token_hex(10)
    _CACHE[token] = {'uid': uid, 'name': name, 'parts': parts, 'shells': shells}
    while len(_CACHE) > 4:
        _CACHE.pop(next(iter(_CACHE)))
    return token


def _cache_get(token):
    c = _CACHE.get(str(token or ''))
    if c is None or c['uid'] != session.get('user_id'):
        raise MultiError("Fichier expiré : rechargez-le")
    return c


def _summary(name, parts, shells, token):
    lo, hi = _bbox(parts)
    out = []
    for i, p in enumerate(parts):
        pl, ph = p['v'].min(axis=0), p['v'].max(axis=0)
        out.append({'id': i, 'name': p['name'], 'hex': p['hex'], 'source': p['source'], 'faces': int(len(p['f'])), 'size': [round(float(x), 2) for x in (ph - pl)]})
    plates = len({p.get('plate') for p in parts if p.get('plate')})
    spread = plates > 1 or float(max(hi[0] - lo[0], hi[1] - lo[1])) > 400.0
    return {'token': token, 'name': name, 'shells': bool(shells), 'plates': plates, 'spread': bool(spread), 'parts': out, 'size': [round(float(x), 2) for x in (hi - lo)], 'faces': int(sum(len(p['f']) for p in parts))}


def _bambu_cfg(hexes, layer_h, first_h):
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
    cfg['enable_prime_tower'] = '0' if n < 2 else '1'
    cfg['raft_first_layer_expansion'] = '0'
    if 'G92 E0' not in str(cfg.get('layer_change_gcode', '')):
        cfg['layer_change_gcode'] = str(cfg.get('layer_change_gcode', '')) + '\nG92 E0'
    return cfg


def _place(groups, center, bed):
    lo = np.min([g[2].min(axis=0) for g in groups], axis=0)
    hi = np.max([g[2].max(axis=0) for g in groups], axis=0)
    if center:
        shift = np.array([-(lo[0] + hi[0]) / 2.0, -(lo[1] + hi[1]) / 2.0, -lo[2]])
        item = (bed / 2.0, bed / 2.0, 0.0)
    else:
        shift = np.zeros(3)
        item = (0.0, 0.0, 0.0)
    return shift, item, (hi - lo)


def to_bambu_3mf(name, groups, hexes, center=True, bed=256.0):
    """3MF Bambu Studio / OrcaSlicer : UN objet composé de plusieurs parties, chacune avec son filament."""
    title = quoteattr(name)[1:-1]
    shift, item, _size = _place(groups, center, bed)
    head = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
            'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">\n')
    meshes, comps, cfgparts = [], [], []
    total = 0
    for k, (label, fil, v, f) in enumerate(groups):
        v = v + shift
        verts = ''.join('     <vertex x="%.5f" y="%.5f" z="%.5f"/>\n' % (x, y, z) for x, y, z in v.tolist())
        tris = ''.join('     <triangle v1="%d" v2="%d" v3="%d"/>\n' % (a, b, c) for a, b, c in f.tolist())
        meshes.append('  <object id="%d" p:UUID="%s" type="model">\n   <mesh>\n    <vertices>\n%s    </vertices>\n    <triangles>\n%s    </triangles>\n   </mesh>\n  </object>\n' % (k + 1, uuid.uuid4(), verts, tris))
        comps.append('    <component p:path="/3D/Objects/object_1.model" objectid="%d" p:UUID="%s" transform="1 0 0 0 1 0 0 0 1 0 0 0" />\n' % (k + 1, uuid.uuid4()))
        lab = quoteattr(label)[1:-1]
        cfgparts.append('    <part id="%d" subtype="normal_part">\n      <metadata key="name" value="%s"/>\n      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>\n'
                        '      <metadata key="source_object_id" value="0"/>\n      <metadata key="source_volume_id" value="%d"/>\n      <metadata key="extruder" value="%d"/>\n'
                        '      <mesh_stat face_count="%d" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>\n    </part>\n' % (k + 1, lab, k, fil + 1, len(f)))
        total += len(f)
    oid = len(groups) + 1
    obj_model = head + ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n <resources>\n' + ''.join(meshes) + ' </resources>\n <build/>\n</model>\n'
    tr = '1 0 0 0 1 0 0 0 1 %.4f %.4f %.4f' % item
    main = (head + ' <metadata name="Application">BambuStudio-02.06.00.51</metadata>\n <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
            ' <metadata name="Title">' + title + '</metadata>\n <resources>\n  <object id="%d" p:UUID="%s" type="model">\n   <components>\n%s   </components>\n  </object>\n </resources>\n'
            ' <build p:UUID="%s">\n  <item objectid="%d" p:UUID="%s" transform="%s" printable="1" />\n </build>\n</model>\n' % (oid, uuid.uuid4(), ''.join(comps), uuid.uuid4(), oid, uuid.uuid4(), tr))
    settings = ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <object id="%d">\n    <metadata key="name" value="%s"/>\n    <metadata key="extruder" value="1"/>\n    <metadata face_count="%d"/>\n%s  </object>\n'
                '  <plate>\n    <metadata key="plater_id" value="1"/>\n    <metadata key="plater_name" value=""/>\n    <metadata key="locked" value="false"/>\n    <metadata key="filament_map_mode" value="Auto For Flush"/>\n'
                '    <metadata key="filament_maps" value="%s"/>\n    <model_instance>\n      <metadata key="object_id" value="%d"/>\n      <metadata key="instance_id" value="0"/>\n      <metadata key="identify_id" value="69"/>\n    </model_instance>\n  </plate>\n'
                '  <assemble>\n   <assemble_item object_id="%d" instance_id="0" transform="%s" offset="0 0 0" />\n  </assemble>\n</config>\n' % (oid, title, total, ''.join(cfgparts), ' '.join('1' for _ in hexes), oid, oid, tr))
    ct = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
          ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
          ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
          ' <Default Extension="png" ContentType="image/png"/>\n <Default Extension="gcode" ContentType="text/x.gcode"/>\n</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
            ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" />\n</Relationships>')
    rels3d = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
              ' <Relationship Target="/3D/Objects/object_1.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n</Relationships>')
    cfg = _bambu_cfg(hexes, 0.2, 0.2)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', ct)
        z.writestr('_rels/.rels', rels)
        z.writestr('3D/3dmodel.model', main)
        z.writestr('3D/_rels/3dmodel.model.rels', rels3d)
        z.writestr('3D/Objects/object_1.model', obj_model)
        z.writestr('Metadata/model_settings.config', settings)
        z.writestr('Metadata/project_settings.config', json.dumps(cfg, ensure_ascii=False, indent=4))
        z.writestr('Metadata/slice_info.config', '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <header>\n    <header_item key="X-BBL-Client-Type" value="slicer"/>\n    <header_item key="X-BBL-Client-Version" value="02.06.00.51"/>\n  </header>\n</config>\n')
    return buf.getvalue()


def to_color_3mf(name, groups, hexes, center=True, bed=256.0):
    """3MF standard : un seul maillage, couleur par triangle (matériaux de base)."""
    shift, item, _size = _place(groups, center, bed)
    verts, tris, off = [], [], 0
    for _label, fil, v, f in groups:
        v = v + shift
        verts.append(''.join('     <vertex x="%.5f" y="%.5f" z="%.5f"/>\n' % (x, y, z) for x, y, z in v.tolist()))
        tris.append(''.join('     <triangle v1="%d" v2="%d" v3="%d" pid="1" p1="%d"/>\n' % (a + off, b + off, c + off, fil) for a, b, c in f.tolist()))
        off += len(v)
    base = ''.join('   <base name="Filament %d" displaycolor="%s"/>\n' % (i + 1, h.upper()) for i, h in enumerate(hexes))
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
           ' <metadata name="Title">' + quoteattr(name)[1:-1] + '</metadata>\n <resources>\n  <basematerials id="1">\n' + base + '  </basematerials>\n'
           '  <object id="2" type="model" pid="1" pindex="0">\n   <mesh>\n    <vertices>\n' + ''.join(verts) + '    </vertices>\n    <triangles>\n' + ''.join(tris) + '    </triangles>\n   </mesh>\n  </object>\n </resources>\n'
           ' <build>\n  <item objectid="2" transform="1 0 0 0 1 0 0 0 1 %.4f %.4f %.4f"/>\n </build>\n</model>\n' % item)
    ct = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
          ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
          ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
            ' <Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n</Relationships>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', ct)
        z.writestr('_rels/.rels', rels)
        z.writestr('3D/3dmodel.model', xml)
    return buf.getvalue()


def _face_data(v, f):
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    n = np.cross(b - a, c - a)
    ar = np.linalg.norm(n, axis=1) / 2.0
    return n / np.maximum(2.0 * ar, 1e-18)[:, None], ar


def _planar_regions(v, f, min_area, tol_deg=2.0):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    n, ar = _face_data(v, f)
    q = np.round(n / 0.03).astype(np.int32)
    _u, inv = np.unique(q, axis=0, return_inverse=True)
    inv = inv.reshape(-1)
    area = np.bincount(inv, weights=ar)
    used = np.zeros(len(f), bool)
    ct = np.cos(np.radians(tol_deg))
    out = []
    for i in np.argsort(-area):
        if area[i] < min_area * 0.2:
            break
        sel = (inv == i) & ~used
        if not sel.any():
            continue
        n0 = (n[sel] * ar[sel, None]).sum(axis=0)
        n0 = n0 / max(np.linalg.norm(n0), 1e-12)
        near = (n @ n0 > ct) & ~used
        used |= near
        idx = np.nonzero(near)[0]
        if float(ar[idx].sum()) < min_area:
            continue
        fi_ = f[idx]
        ed = np.concatenate([fi_[:, [0, 1]], fi_[:, [1, 2]]])
        g = coo_matrix((np.ones(len(ed), np.int8), (ed[:, 0], ed[:, 1])), shape=(len(v), len(v)))
        _nc, vlab = connected_components(g, directed=False)
        lab = vlab[fi_[:, 0]]
        _lu, lab = np.unique(lab, return_inverse=True)
        lab = lab.reshape(-1)
        wa = np.bincount(lab, weights=ar[idx])
        for c in np.nonzero(wa >= min_area)[0]:
            m = np.zeros(len(f), bool)
            m[idx[lab == c]] = True
            out.append((n0, m, float(wa[c])))
    out.sort(key=lambda r: -r[2])
    return out


def _rot_between(a, b):
    a = a / np.linalg.norm(a)
    b = b / np.linalg.norm(b)
    c = float(a @ b)
    if c < -0.999999:
        k = np.cross(a, [1.0, 0.0, 0.0])
        if np.linalg.norm(k) < 1e-6:
            k = np.cross(a, [0.0, 1.0, 0.0])
        k = k / np.linalg.norm(k)
        return 2.0 * np.outer(k, k) - np.eye(3)
    vx = np.cross(a, b)
    K = np.array([[0, -vx[2], vx[1]], [vx[2], 0, -vx[0]], [-vx[1], vx[0], 0]])
    return np.eye(3) + K + K @ K / (1.0 + c)


def _basis(n):
    h = np.array([1.0, 0.0, 0.0]) if abs(n[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    u = np.cross(n, h)
    u = u / np.linalg.norm(u)
    return u, np.cross(n, u)


def _sample_pts(v, f, mask, k=1500):
    idx = np.unique(f[mask].reshape(-1))
    if len(idx) > k:
        idx = idx[np.random.default_rng(7).choice(len(idx), k, replace=False)]
    return v[idx]


def _fit_pair(cap_v, cap_n, fl_v, fl_n):
    from scipy.spatial import cKDTree
    R = _rot_between(cap_n, -fl_n)
    u, w = _basis(fl_n)
    cc = cap_v.mean(axis=0)
    cr = (cap_v - cc) @ R.T
    c2 = np.stack([cr @ u, cr @ w], axis=1)
    f2 = np.stack([fl_v @ u, fl_v @ w], axis=1)
    fc = f2.mean(axis=0)
    tree = cKDTree(f2)
    best = None
    for k in range(72):
        th = 2.0 * np.pi * k / 72.0
        co, si = np.cos(th), np.sin(th)
        rot = np.array([[co, -si], [si, co]])
        p = c2 @ rot.T + fc
        d, _ = tree.query(p)
        sc = float(d.mean())
        if best is None or sc < best[0]:
            best = (sc, th, fc.copy())
    sc, th, sh = best
    for _ in range(25):
        co, si = np.cos(th), np.sin(th)
        rot = np.array([[co, -si], [si, co]])
        p = c2 @ rot.T + sh
        d, j = tree.query(p)
        q = f2[j]
        pm, qm = p.mean(axis=0), q.mean(axis=0)
        H = (p - pm).T @ (q - qm)
        U, _S, Vt = np.linalg.svd(H)
        Rr = Vt.T @ U.T
        if np.linalg.det(Rr) < 0:
            Vt[-1] *= -1
            Rr = Vt.T @ U.T
        dth = np.arctan2(Rr[1, 0], Rr[0, 0])
        th += dth
        sh = Rr @ (sh - pm) + qm
    co, si = np.cos(th), np.sin(th)
    rot = np.array([[co, -si], [si, co]])
    p = c2 @ rot.T + sh
    d1, _ = tree.query(p)
    d2, _ = cKDTree(p).query(f2)
    err = float(d1.mean() + d2.mean()) / 2.0
    Rz = np.eye(3)
    Rz[:2, :2] = rot
    B = np.stack([u, w, fl_n], axis=1)
    Rspin = B @ Rz @ B.T
    M = Rspin @ R
    hf = float(np.median(fl_v @ fl_n))
    T = fl_n * hf + u * sh[0] + w * sh[1]
    return M, T, cc, err


def _auto_assemble(parts, max_parts=16):
    n = len(parts)
    if n < 2 or n > max_parts:
        return None
    regs = []
    vol = []
    for p in parts:
        regs.append(_planar_regions(p['v'], p['f'], 3.0))
        vol.append(float(np.prod(p['v'].max(axis=0) - p['v'].min(axis=0))))
    cand = []
    for i in range(n):
        for ci, (cn, cm, ca) in enumerate(regs[i][:3]):
            for j in range(n):
                if j == i or vol[i] >= vol[j]:
                    continue
                for fi, (fn, fm, fa) in enumerate(regs[j]):
                    r = fa / ca
                    if 0.88 <= r <= 1.3:
                        cand.append((abs(np.log(r)), i, ci, j, fi))
    cand.sort()
    taken, floors, links = set(), set(), []
    for _c, i, ci, j, fi in cand:
        if i in taken or (j, fi) in floors:
            continue
        cn, cm, ca = regs[i][ci]
        fn, fm, fa = regs[j][fi]
        cv = _sample_pts(parts[i]['v'], parts[i]['f'], cm)
        fv = _sample_pts(parts[j]['v'], parts[j]['f'], fm)
        M, T, cc, err = _fit_pair(cv, cn, fv, fn)
        if err > 0.14 * np.sqrt(ca):
            continue
        taken.add(i)
        floors.add((j, fi))
        links.append({'part': i, 'on': j, 'M': M, 'T': T, 'cc': cc, 'err': err})
    if not links:
        return None
    parent = {l['part']: l for l in links}
    roots = [i for i in range(n) if i not in parent]
    if len(roots) != 1:
        return None
    tr = {}

    def resolve(i, seen=()):
        if i in tr:
            return tr[i]
        if i in seen:
            raise MultiError("Assemblage incohérent")
        if i not in parent:
            tr[i] = (np.eye(3), np.zeros(3))
            return tr[i]
        l = parent[i]
        Mj, Tj = resolve(l['on'], seen + (i,))
        M0 = l['M']
        t0 = l['T'] - l['cc'] @ M0.T
        tr[i] = (Mj @ M0, Mj @ t0 + Tj)
        return tr[i]
    for i in range(n):
        resolve(i)
    return {'transforms': tr, 'links': [{'part': l['part'], 'on': l['on'], 'err': round(l['err'], 3)} for l in links]}


def _asm_transforms(parts):
    eye = np.eye(3)
    have = sum(1 for p in parts if p.get('asm') is not None)
    if have < max(2, int(0.6 * len(parts))):
        return None
    tr = {}
    for i, p in enumerate(parts):
        X = p.get('asm')
        if X is None:
            tr[i] = (eye.copy(), np.zeros(3))
            continue
        sv = np.linalg.svd(X[:3, :3], compute_uv=False)
        if sv.min() < 0.8 or sv.max() > 1.2:
            return None
        tr[i] = (X[:3, :3].copy(), X[:3, 3].copy())
    return tr


def _world_box(p, M, T):
    lo, hi = p['v'].min(axis=0), p['v'].max(axis=0)
    c = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    w = c @ M.T + T
    return w.min(axis=0), w.max(axis=0)


def _clusters(parts, tr, gap=3.0):
    n = len(parts)
    boxes = [_world_box(parts[i], *tr[i]) for i in range(n)]
    par = list(range(n))

    def find(a):
        while par[a] != a:
            par[a] = par[par[a]]
            a = par[a]
        return a
    for i in range(n):
        for j in range(i + 1, n):
            if np.all(boxes[i][0] <= boxes[j][1] + gap) and np.all(boxes[j][0] <= boxes[i][1] + gap):
                par[find(i)] = find(j)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    out = sorted(groups.values(), key=lambda g: -sum(len(parts[i]['f']) for i in g))
    if sum(len(g) for g in out if len(g) >= 2) < 0.75 * n:
        return None
    return out


def _world_regions(parts, tr, idxs):
    out = []
    for i in idxs:
        p = parts[i]
        M, T = tr[i]
        for n, m, a in _planar_regions(p['v'], p['f'], 60.0)[:8]:
            w = _sample_pts(p['v'], p['f'], m, 800) @ M.T + T
            nn = M @ n
            out.append({'part': i, 'n': nn / np.linalg.norm(nn), 'area': a, 'pts': w, 'c': w.mean(axis=0)})
    return out


def _match_regions(base, other, Mg, cc, Tg):
    used, hits = set(), []
    for rb in other:
        n2 = Mg @ rb['n']
        c2 = Mg @ (rb['c'] - cc) + Tg
        best = None
        for k, ra in enumerate(base):
            if k in used:
                continue
            if float(n2 @ ra['n']) > -0.9976:
                continue
            r = rb['area'] / ra['area']
            if not 0.85 <= r <= 1.18:
                continue
            d = c2 - ra['c']
            off = float(d @ ra['n'])
            lat = float(np.linalg.norm(d - off * ra['n']))
            if abs(off) > 1.5 or lat > 0.3 * np.sqrt(ra['area']):
                continue
            sc = abs(off) + lat
            if best is None or sc < best[0]:
                best = (sc, k)
        if best is not None:
            used.add(best[1])
            hits.append((rb, base[best[1]]))
    return hits


def _refine_contacts(hits, Mg, cc, Tg):
    from scipy.spatial import cKDTree
    P = [Mg @ (rb['pts'] - cc).T + Tg[:, None] for rb, _ra in hits]
    P = [x.T for x in P]
    cen = np.concatenate(P).mean(axis=0)
    R = np.eye(3)
    t = np.zeros(3)
    trees = [cKDTree(ra['pts']) for _rb, ra in hits]
    for _ in range(8):
        rows, rhs = [], []
        for (rb, ra), pts, tree in zip(hits, P, trees):
            q = R @ (pts - cen).T
            cur = q.T + cen + t
            _d, j = tree.query(cur)
            n = ra['n']
            tgt = ra['pts'][j]
            res = ((cur - tgt) @ n)
            lev = np.cross(cur - cen, n)
            rows.append(np.hstack([lev, np.tile(n, (len(cur), 1))]))
            rhs.append(-res)
        A = np.vstack(rows)
        b = np.concatenate(rhs)
        x = np.linalg.solve(A.T @ A + 1e-3 * np.eye(6) * len(b), A.T @ b)
        w, dt = x[:3], x[3:]
        K = np.array([[0, -w[2], w[1]], [w[2], 0, -w[0]], [-w[1], w[0], 0]])
        dR = np.eye(3) + K
        U, _S, Vt = np.linalg.svd(dR)
        dR = U @ Vt
        R = dR @ R
        t = dR @ t + dt
        if np.linalg.norm(w) < 1e-6 and np.linalg.norm(dt) < 1e-4:
            break
    return R, t, cen


def _register_clusters(parts, tr, clusters):
    tr = dict(tr)
    base_idx = list(clusters[0])
    base = _world_regions(parts, tr, base_idx)
    todo = [list(c) for c in clusters[1:]]
    merged = 0
    progress = True
    while todo and progress:
        progress = False
        for ci, cl in enumerate(todo):
            other = _world_regions(parts, tr, cl)
            cands = []
            for ia, ra in enumerate(base):
                for ib, rb in enumerate(other):
                    r = rb['area'] / ra['area']
                    if 0.88 <= r <= 1.14:
                        cands.append((abs(np.log(r)) - 0.0004 * min(ra['area'], 1500), ia, ib))
            cands.sort()
            best = None
            for _c, ia, ib in cands[:60]:
                ra, rb = base[ia], other[ib]
                try:
                    Mg, Tg, cc, err = _fit_pair(rb['pts'], rb['n'], ra['pts'], ra['n'])
                except Exception:
                    continue
                if err > 0.2 * np.sqrt(ra['area']):
                    continue
                hits = _match_regions(base, other, Mg, cc, Tg)
                if not hits:
                    continue
                score = sum(h[0]['area'] for h in hits)
                if best is None or score > best[0]:
                    best = (score, Mg, cc, Tg, hits)
            if best is None:
                continue
            score, Mg, cc, Tg, hits = best
            distinct = any(abs(float(a[0]['n'] @ b[0]['n'])) < 0.94 for a in hits for b in hits)
            if not distinct and score < 300:
                continue
            R2, t2, cen = _refine_contacts(hits, Mg, cc, Tg) if distinct else (np.eye(3), np.zeros(3), np.zeros(3))
            for i in cl:
                Mi, Ti = tr[i]
                M1 = Mg @ Mi
                T1 = Mg @ (Ti - cc) + Tg
                tr[i] = (R2 @ M1, R2 @ (T1 - cen) + cen + t2)
            base_idx += cl
            base = _world_regions(parts, tr, base_idx)
            todo.pop(ci)
            merged += 1
            progress = True
            break
    return tr, merged


def _contact_pairs(parts, tr):
    regs = _world_regions(parts, tr, range(len(parts)))
    got = set()
    for a in range(len(regs)):
        for b in range(a + 1, len(regs)):
            ra, rb = regs[a], regs[b]
            if ra['part'] == rb['part'] or float(ra['n'] @ rb['n']) > -0.99:
                continue
            r = ra['area'] / rb['area']
            if not 0.5 <= r <= 2.0:
                continue
            d = rb['c'] - ra['c']
            off = float(d @ ra['n'])
            if abs(off) < 1.0 and np.linalg.norm(d - off * ra['n']) < 0.5 * np.sqrt(max(ra['area'], rb['area'])):
                got.add(frozenset((ra['part'], rb['part'])))
    return got


def _assemble_parts(parts):
    n = len(parts)
    tr = _asm_transforms(parts)
    if tr is not None:
        cl = _clusters(parts, tr)
        if cl is not None and len(_contact_pairs(parts, tr)) < max(1, n // 5):
            cl = None
        if cl is not None:
            merged = 0
            if len(cl) > 1:
                tr, merged = _register_clusters(parts, tr, cl)
            return {'transforms': tr, 'links': [{'part': i, 'on': None, 'err': 0.0} for i in range(n)], 'source': 'file', 'clusters': len(cl), 'merged': merged}
    return _auto_assemble(parts)


def _layout(parts, ids, mode, bed, gap, asm=None):
    """Décalage de chaque pièce : « keep » garde les positions du fichier, « pack » les dispose côte à côte sur un plateau, chacune posée à plat."""
    off = {}
    eye = np.eye(3)
    if mode == 'assemble' and asm:
        for i in ids:
            off[i] = asm['transforms'].get(i, (eye, np.zeros(3)))
        return off
    if mode != 'pack':
        for i in ids:
            off[i] = (eye, np.zeros(3))
        return off
    boxes = sorted(((i, parts[i]['v'].min(axis=0), parts[i]['v'].max(axis=0)) for i in ids), key=lambda b: -max(b[2][0] - b[1][0], b[2][1] - b[1][1]))
    limit = max(bed - 10.0, 30.0)
    x = y = rowh = 0.0
    for i, lo, hi in boxes:
        w, h = float(hi[0] - lo[0]), float(hi[1] - lo[1])
        if x > 0 and x + w > limit:
            x, y, rowh = 0.0, y + rowh + gap, 0.0
        off[i] = (eye, np.array([x - lo[0], y - lo[1], -lo[2]]))
        x += w + gap
        rowh = max(rowh, h)
    return off


def _layout_mode(data):
    m = str(data.get('layout') or 'keep')
    return m if m in ('pack', 'assemble') else 'keep'


def api_multipart_color_assemble():
    data = request.get_json(silent=True) or {}
    try:
        c = _cache_get(data.get('token'))
        if 'asm' not in c:
            c['asm'] = _assemble_parts(c['parts'])
        a = c['asm']
        if not a:
            return jsonify({"ok": False})
        return jsonify({"ok": True, "links": a['links'], "source": a.get('source', 'faces'), "clusters": a.get('clusters', 1), "merged": a.get('merged', 0)})
    except (MultiError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Multi-parts] assemblage : {e}")
        return jsonify({"ok": False})


def api_multipart_color_layout():
    data = request.get_json(silent=True) or {}
    try:
        c = _cache_get(data.get('token'))
        parts = c['parts']
        ids = [int(i) for i in (data.get('ids') or range(len(parts))) if 0 <= int(i) < len(parts)]
        bed = _num(data, 'bed', 256, 100, 1500)
        off = _layout(parts, ids, _layout_mode(data), bed, 6.0, c.get('asm'))
        return jsonify({"transforms": {str(i): [round(float(x), 5) for x in np.concatenate([m.reshape(-1), t])] for i, (m, t) in off.items()}})
    except (MultiError, ValueError) as e:
        return jsonify({"error": str(e)}), 400


def _read_source_file(path):
    if _is_unc(path):
        kw = _smb_kwargs_for_path(session['user_id'], path)
        if kw is None:
            raise MultiError("Source réseau introuvable pour ce fichier")
        with smbclient.open_file(_unc(path), mode='rb', **kw) as fh:
            data = fh.read(MAX_FILE + 1)
    else:
        with open(path, 'rb') as fh:
            data = fh.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise MultiError("Fichier trop volumineux")
    return data


def _load_and_cache(name, data):
    parts, shells = parse_model(name, data)
    token = _cache_put(session.get('user_id'), name, parts, shells)
    return _summary(name, parts, shells, token)


def api_multipart_color_analyze():
    data = request.get_json(silent=True) or {}
    try:
        name = os.path.basename(str(data.get('name') or 'modele.3mf'))
        raw = data.get('data')
        if raw:
            if len(str(raw)) > MAX_UPLOAD * 4 // 3 + 16:
                raise MultiError("Fichier trop volumineux")
            try:
                blob = base64.b64decode(str(raw).split(',', 1)[-1], validate=False)
            except ValueError:
                raise MultiError("Données de fichier invalides")
        else:
            path = str(data.get('path') or '')
            if not path or not callable(_is_path_within_sources) or not _is_path_within_sources(path, session['user_id']):
                raise MultiError("Ce fichier n'appartient à aucune de tes sources")
            name = os.path.basename(path.replace('\\', '/'))
            blob = _read_source_file(path)
        return jsonify(_load_and_cache(name, blob))
    except (MultiError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Multi-parts] lecture impossible : {e}")
        return jsonify({"error": f"Lecture impossible : {e}"}), 400


def api_multipart_color_pick():
    try:
        import webview
        dlg = _wv_dialog(webview, 'OPEN') if _wv_dialog else webview.OPEN_DIALOG
        result = webview.windows[0].create_file_dialog(dlg, allow_multiple=False, file_types=('Modèles multi-pièces (*.3mf;*.stl;*.obj)', 'Tous les fichiers (*.*)'))
    except (ImportError, IndexError, AttributeError):
        return jsonify({"error": "L'explorateur n'est disponible que dans l'application de bureau", "code": "no_picker"}), 501
    except Exception as e:
        app_logger.warning(f"[Multi-parts] explorateur : {e}")
        return jsonify({"error": "Impossible d'ouvrir l'explorateur"}), 500
    path = (result[0] if result else None)
    if not path:
        return jsonify({"error": "Annulé", "code": "cancelled"}), 400
    try:
        blob = _read_source_file(str(path))
        out = _load_and_cache(os.path.basename(str(path).replace('\\', '/')), blob)
        out['path'] = str(path)
        return jsonify(out)
    except (MultiError, ValueError, OSError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Multi-parts] lecture impossible : {e}")
        return jsonify({"error": f"Lecture impossible : {e}"}), 400


def api_multipart_color_mesh():
    data = request.get_json(silent=True) or {}
    try:
        c = _cache_get(data.get('token'))
        parts = c['parts']
        total = sum(len(p['f']) for p in parts)
        budget = 36000
        lo, hi = _bbox(parts)
        out = []
        for i, p in enumerate(parts):
            tgt = max(24, int(budget * len(p['f']) / max(1, total)))
            v, f = _decimate(p['v'], p['f'], tgt)
            out.append({'id': i, 'v': np.round(v, 2).reshape(-1).tolist(), 'f': f.reshape(-1).tolist()})
        return jsonify({"parts": out, "size": [round(float(x), 2) for x in (hi - lo)]})
    except MultiError as e:
        return jsonify({"error": str(e)}), 400


def _convert_options(data):
    fmt = str(data.get('format') or 'bambu').lower()
    if fmt not in ('bambu', '3mf'):
        raise ValueError("Format inconnu")
    fil = data.get('filaments')
    if not isinstance(fil, list) or not fil or len(fil) > 32:
        raise ValueError("Liste de filaments invalide")
    hexes = []
    for h in fil:
        hx = _hex(h)
        if hx is None:
            raise ValueError("Couleur de filament invalide")
        hexes.append(hx)
    sel = data.get('parts')
    if not isinstance(sel, list) or not sel:
        raise ValueError("Aucune pièce sélectionnée")
    return {'format': fmt, 'filaments': hexes, 'parts': sel, 'center': data.get('center', True) is not False, 'merge': bool(data.get('merge')), 'bed': _num(data, 'bed', 256, 100, 1500)}


def api_multipart_color_convert():
    data = request.get_json(silent=True) or {}
    try:
        o = _convert_options(data)
        c = _cache_get(data.get('token'))
        parts = c['parts']
        chosen = []
        for it in o['parts']:
            if not isinstance(it, dict) or it.get('include') is False:
                continue
            pid, fi = int(it.get('id')), int(it.get('fil'))
            if not (0 <= pid < len(parts)) or not (0 <= fi < len(o['filaments'])):
                raise ValueError("Pièce ou filament inconnu")
            chosen.append((pid, fi, str(it.get('name') or parts[pid]['name'])[:120]))
        if not chosen:
            raise ValueError("Aucune pièce sélectionnée")
        used = sorted({fi for _p, fi, _n in chosen})
        remap = {old: new for new, old in enumerate(used)}
        hexes = [o['filaments'][i] for i in used]
        off = _layout(parts, [pid for pid, _f, _n in chosen], _layout_mode(data), o['bed'], 6.0, c.get('asm'))
        groups = [(n, remap[fi], parts[pid]['v'] @ off[pid][0].T + off[pid][1], parts[pid]['f']) for pid, fi, n in chosen]
        if o['merge']:
            merged = {}
            for n, fi, v, f in groups:
                merged.setdefault(fi, []).append((v, f))
            groups = []
            for fi in sorted(merged):
                vs, fs, off = [], [], 0
                for v, f in merged[fi]:
                    vs.append(v)
                    fs.append(f + off)
                    off += len(v)
                groups.append(('Filament %d' % (fi + 1), fi, np.vstack(vs), np.vstack(fs)))
        folder = _dest_dir(str(data.get('source_id') or '').strip() or None, data.get('target_subfolder'))
        base = os.path.splitext(c['name'])[0]
        name = _clean_name(data.get('filename') or (base + '_multicolore'), '.3mf')
        writer = to_bambu_3mf if o['format'] == 'bambu' else to_color_3mf
        blob = writer(name, groups, hexes, o['center'], o['bed'])
        out_path = _out_path(folder, name, '.3mf')
        _write_bytes(out_path, blob)
        lo = np.min([g[2].min(axis=0) for g in groups], axis=0)
        hi = np.max([g[2].max(axis=0) for g in groups], axis=0)
        faces = int(sum(len(g[3]) for g in groups))
    except (ValueError, MultiError) as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        app_logger.warning(f"[Multi-parts] échec : {e}")
        return jsonify({"error": f"Échec de la création du fichier : {e}"}), 500
    try:
        invalidate_cache()
    except Exception:
        pass
    return jsonify({"output_path": out_path, "output_filename": os.path.basename(_unc(out_path)), "size": [round(float(x), 2) for x in (hi - lo)], "faces": faces, "filaments": len(hexes), "parts": len(groups)})


_ROUTES = (
    ('/api/x/multipart-color/folders', ['GET'], 'api_multipart_color_folders', ('login_required', )),
    ('/api/x/multipart-color/browse', ['POST'], 'api_multipart_color_browse', ('login_required', '_owner_post')),
    ('/api/x/multipart-color/mkdir', ['POST'], 'api_multipart_color_mkdir', ('login_required', '_owner_post')),
    ('/api/x/multipart-color/analyze', ['POST'], 'api_multipart_color_analyze', ('login_required', '_owner_post')),
    ('/api/x/multipart-color/pick', ['POST'], 'api_multipart_color_pick', ('login_required', '_owner_post')),
    ('/api/x/multipart-color/mesh', ['POST'], 'api_multipart_color_mesh', ('login_required', '_owner_post')),
    ('/api/x/multipart-color/layout', ['POST'], 'api_multipart_color_layout', ('login_required', '_owner_post')),
    ('/api/x/multipart-color/assemble', ['POST'], 'api_multipart_color_assemble', ('login_required', '_owner_post')),
    ('/api/x/multipart-color/convert', ['POST'], 'api_multipart_color_convert', ('login_required', '_owner_post', '_asyncable')),
)


def init(ns, routes=True):
    """Reçoit les services de main.py (dict des globals) et enregistre les routes Flask."""
    g = globals()
    g['_MAIN'] = ns
    missing = [n for n in _REQUIRED if n not in ns]
    if missing:
        raise RuntimeError(f"multipart_color.init : services manquants : {missing}")
    for n in _REQUIRED + _OPTIONAL + _OVERRIDABLE:
        if n in ns:
            g[n] = ns[n]
    if routes:
        for rule, methods, fname, decos in _ROUTES:
            view = g[fname]
            for d in reversed(decos):
                view = g[d](view)
            g['app'].add_url_rule(rule, endpoint='multipart_color_' + fname, view_func=view, methods=methods)
    return {}
