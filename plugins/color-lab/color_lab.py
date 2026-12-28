"""Stellio — plugin signé « Laboratoire de couleurs » (catalogue stellio-plugins)

Crée des couleurs sur mesure à partir des bobines de TON stock (mélanges de 2 à 4 filaments), cherche la meilleure recette pour approcher une
couleur voulue, génère des couleurs aléatoires réalisables avec ton stock, garde tes recettes et les partage avec la communauté.
Le partage passe par un relais dédié (sans compte GitHub) vers un dépôt public réservé aux profils ; la liste communautaire est lue depuis ce dépôt.
Plugin à code hôte : installé signé par une clé de confiance (voir docs/plugins.md).
Routes : /api/x/color-lab/… ; page : lab.html.
"""
import hashlib
import json
import os
import re
import secrets
import threading
import time
import uuid

_REQUIRED = (
    'DATA_DIR',
    'app',
    'app_logger',
    'jsonify',
    'login_required',
    'request',
    'requests',
    'session',
)
_OPTIONAL = ()
_OVERRIDABLE = ("os", )

_MAIN = {}
DATA_DIR = None
app = None
app_logger = None
jsonify = None
login_required = None
request = None
requests = None
session = None

CLIENT_TAG = 'color-lab/1.0.6'
RELAY_URL = 'https://stellio-profiles.app-stellio.workers.dev'
INDEX_URL = 'https://stellio-app.github.io/stellio-color-profiles/index.json'
MAX_RECIPES = 500
MAX_INDEX_BYTES = 3 * 1024 * 1024
CACHE_SECONDS = 600
MIN_SHARE_INTERVAL = 20

_HEX = re.compile(r'^#[0-9A-Fa-f]{6}$')
_MATERIAL = re.compile(r'^[A-Za-z0-9+\- ]{1,16}$')
_AUTHOR = re.compile(r'^[\w .\-]{2,24}$')
_lock = threading.Lock()
_cache = {'at': 0.0, 'profiles': None}
_last_share = {'at': 0.0}


def _relay_url():
    return RELAY_URL.strip().rstrip('/')


def _index_url():
    return INDEX_URL.strip()


def _plain(value, limit):
    text = re.sub(r'[\x00-\x1f\x7f<>`]', ' ', str(value or ''))
    return re.sub(r'\s+', ' ', text).strip()[:limit]


def _num(value, lo, hi):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


GRADIENT_DIRS = ('z', 'x', 'y')


def _clean_part(part, material):
    if not isinstance(part, dict) or not _HEX.match(str(part.get('color') or '')):
        raise ValueError("Composant invalide")
    pm = _plain(part.get('material') or material, 16)
    return {'name': _plain(part.get('name'), 60) or part['color'].upper(), 'brand': _plain(part.get('brand'), 40),
            'material': pm if _MATERIAL.match(pm) else material, 'color': part['color'].upper()}


def clean_recipe(data):
    """Valide et normalise une recette (nom, matière, couleur, mélange de 1 à 4 bobines dont les parts font 100, ou dégradé de 2 à 4 bobines positionnées de 0 à 100 %). Lève ValueError sinon."""
    if not isinstance(data, dict):
        raise ValueError("Recette invalide")
    name = _plain(data.get('name'), 60)
    if len(name) < 2:
        raise ValueError("Donne un nom d'au moins 2 caractères")
    color = str(data.get('color') or '')
    if not _HEX.match(color):
        raise ValueError("Couleur invalide")
    material = _plain(data.get('material') or 'PLA', 16)
    if not _MATERIAL.match(material):
        raise ValueError("Matière invalide")
    mix = []
    gradient = None
    raw_grad = data.get('gradient')
    if raw_grad is not None:
        if not isinstance(raw_grad, dict):
            raise ValueError("Dégradé invalide")
        stops = []
        for part in (raw_grad.get('stops') or [])[:4]:
            stop = _clean_part(part, material)
            pos = _num(part.get('pos'), 0, 100)
            if pos is None:
                raise ValueError("Position invalide")
            stop['pos'] = int(round(pos))
            stops.append(stop)
        if len(stops) < 2:
            raise ValueError("Un dégradé demande au moins 2 filaments")
        stops.sort(key=lambda x: x['pos'])
        direction = raw_grad.get('dir') if raw_grad.get('dir') in GRADIENT_DIRS else 'z'
        gradient = {'dir': direction, 'stops': stops}
        share, extra = divmod(100, len(stops))
        for i, stop in enumerate(stops):
            mix.append({k: v for k, v in stop.items() if k != 'pos'} | {'pct': share + (extra if i == 0 else 0)})
    else:
        for part in (data.get('mix') or [])[:4]:
            pct = _num(part.get('pct'), 1, 100) if isinstance(part, dict) else None
            item = _clean_part(part, material)
            if pct is None:
                raise ValueError("Part invalide")
            item['pct'] = int(round(pct))
            mix.append(item)
        if not mix:
            raise ValueError("Ajoute au moins un filament")
        if sum(p['pct'] for p in mix) != 100:
            raise ValueError("Les parts doivent faire 100 %")
    out = {'v': 1, 'name': name, 'brand': _plain(data.get('brand'), 40), 'material': material, 'color': color.upper(),
           'diameter': 1.75, 'mix': mix, 'note': _plain(data.get('note'), 300)}
    if gradient is not None:
        out['gradient'] = gradient
    dia = _num(data.get('diameter'), 1.0, 3.5)
    if dia is not None:
        out['diameter'] = round(dia, 2)
    temps = data.get('temps') if isinstance(data.get('temps'), dict) else {}
    nozzle, bed = _num(temps.get('nozzle'), 150, 450), _num(temps.get('bed'), 0, 150)
    if nozzle is not None or bed is not None:
        out['temps'] = {k: int(v) for k, v in (('nozzle', nozzle), ('bed', bed)) if v is not None}
    ident = [out['name'].lower(), out['color'], [(p['color'], p['pct']) for p in mix]]
    if gradient is not None:
        ident.append([gradient['dir'], [(x['color'], x['pos']) for x in gradient['stops']]])
    key = json.dumps(ident, separators=(',', ':'))
    out['id'] = hashlib.sha1(key.encode('utf-8')).hexdigest()[:12]
    return out


def _store_path():
    folder = os.path.join(DATA_DIR, 'color_lab')
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, f"recipes_{int(session.get('user_id') or 0)}.json")


def _load():
    try:
        with open(_store_path(), 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        return [r for r in data if isinstance(r, dict) and r.get('id')] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(recipes):
    path = _store_path()
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(recipes[:MAX_RECIPES], fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _shares_path():
    folder = os.path.join(DATA_DIR, 'color_lab')
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, f"shares_{int(session.get('user_id') or 0)}.json")


def _load_shares():
    try:
        with open(_shares_path(), 'r', encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if re.match(r'^[0-9a-f]{12}$', str(k)) and isinstance(v, dict) and re.match(r'^[0-9a-f]{16,128}$', str(v.get('key') or ''))}


def _save_shares(shares):
    path = _shares_path()
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(shares, fh, indent=1)
    os.replace(tmp, path)


def _owner_post(fn):
    def wrapper(*a, **k):
        if session.get('role') == 'viewer':
            return jsonify({"error": "Réservé au compte propriétaire"}), 403
        return fn(*a, **k)
    wrapper.__name__ = fn.__name__
    return wrapper


def api_color_lab_recipes():
    with _lock:
        shares = _load_shares()
    recipes = _load()
    return jsonify({"recipes": [dict(r, shared=r['id'] in shares) for r in recipes]})


def api_color_lab_recipes_edit():
    data = request.get_json(silent=True) or {}
    action = data.get('action')
    with _lock:
        recipes = _load()
        known = {r['id'] for r in recipes}
        if action == 'delete':
            rid = str(data.get('id') or '')
            _save([r for r in recipes if r['id'] != rid])
            return jsonify({"ok": True})
        if action == 'save':
            try:
                rec = clean_recipe(data.get('recipe'))
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
            if rec['id'] in known:
                recipes = [rec if r['id'] == rec['id'] else r for r in recipes]
            elif len(recipes) >= MAX_RECIPES:
                return jsonify({"error": f"Maximum {MAX_RECIPES} recettes"}), 400
            else:
                recipes.insert(0, rec)
            _save(recipes)
            return jsonify({"ok": True, "recipe": rec})
        if action == 'import':
            added = skipped = 0
            for raw in (data.get('recipes') or [])[:MAX_RECIPES]:
                try:
                    rec = clean_recipe(raw)
                except ValueError:
                    skipped += 1
                    continue
                if rec['id'] in known or len(recipes) >= MAX_RECIPES:
                    skipped += 1
                    continue
                known.add(rec['id'])
                recipes.insert(0, rec)
                added += 1
            _save(recipes)
            return jsonify({"ok": True, "added": added, "skipped": skipped})
    return jsonify({"error": "Action inconnue"}), 400


def _fetch_index():
    url = _index_url()
    if not url.startswith('https://'):
        raise ValueError("Adresse de la liste communautaire invalide")
    resp = requests.get(url, timeout=10, stream=True, headers={'User-Agent': CLIENT_TAG})
    resp.raise_for_status()
    body = b''
    for chunk in resp.iter_content(65536):
        body += chunk
        if len(body) > MAX_INDEX_BYTES:
            raise ValueError("Liste communautaire trop volumineuse")
    raw = json.loads(body.decode('utf-8'))
    items = raw.get('profiles') if isinstance(raw, dict) else raw
    out = []
    for item in items or []:
        try:
            rec = clean_recipe(item)
        except ValueError:
            continue
        author = str(item.get('author') or '')
        rec['author'] = author if _AUTHOR.match(author) else ''
        rec['added'] = _plain(item.get('added'), 10)
        out.append(rec)
    return out


def _mark_mine(profiles):
    with _lock:
        shares = _load_shares()
    return [dict(p, mine=p['id'] in shares) for p in profiles]


def api_color_lab_community():
    force = request.args.get('refresh') == '1'
    now = time.time()
    with _lock:
        fresh = None if force or _cache['profiles'] is None or now - _cache['at'] >= CACHE_SECONDS else _cache['profiles']
    if fresh is not None:
        return jsonify({"profiles": _mark_mine(fresh), "cached": True})
    try:
        profiles = _fetch_index()
    except Exception as e:
        app_logger.info(f"[Color lab] liste communautaire indisponible : {e}")
        with _lock:
            stale = _cache['profiles']
        return jsonify({"profiles": _mark_mine(stale or []), "cached": bool(stale), "error": "Liste communautaire indisponible pour le moment"})
    with _lock:
        _cache.update(at=now, profiles=profiles)
    return jsonify({"profiles": _mark_mine(profiles), "cached": False})


def _client_id():
    folder = os.path.join(DATA_DIR, 'color_lab')
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, 'client.id')
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            value = fh.read().strip()
        if re.match(r'^[0-9a-f]{32}$', value):
            return hashlib.sha256(value.encode()).hexdigest()[:32]
    except OSError:
        pass
    value = uuid.uuid4().hex
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(value)
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def api_color_lab_share():
    data = request.get_json(silent=True) or {}
    if data.get('consent') is not True:
        return jsonify({"error": "Accepte la mise dans le domaine public (CC0) pour partager"}), 400
    author = str(data.get('author') or '').strip()
    if not _AUTHOR.match(author):
        return jsonify({"error": "Pseudo invalide (2 à 24 caractères : lettres, chiffres, espace, point, tiret)"}), 400
    try:
        rec = clean_recipe(data.get('recipe'))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    rec['author'] = author
    with _lock:
        key = (_load_shares().get(rec['id']) or {}).get('key') or secrets.token_hex(24)
    rec['owner'] = hashlib.sha256(key.encode()).hexdigest()
    with _lock:
        wait = MIN_SHARE_INTERVAL - (time.time() - _last_share['at'])
        if wait > 0:
            return jsonify({"error": f"Patiente {int(wait) + 1} s avant un nouveau partage"}), 429
        _last_share['at'] = time.time()
    try:
        resp = requests.post(_relay_url() + '/submit', json={'profile': rec, 'client': _client_id()}, timeout=15, allow_redirects=False,
                             headers={'User-Agent': CLIENT_TAG, 'X-Stellio-Client': CLIENT_TAG})
    except Exception as e:
        app_logger.info(f"[Color lab] partage impossible : {e}")
        return jsonify({"error": "Le serveur de partage est injoignable pour le moment"}), 502
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code == 200 and body.get('ok'):
        with _lock:
            shares = _load_shares()
            shares[rec['id']] = {'key': key, 'at': int(time.time())}
            _save_shares(shares)
        return jsonify({"ok": True, "status": body.get('status') or 'pending'})
    if resp.status_code == 429:
        return jsonify({"error": _plain(body.get('error'), 160) or "Trop de partages récents, réessaie plus tard"}), 429
    msg = _plain(body.get('error'), 160) or "Le partage a été refusé"
    return jsonify({"error": msg}), 400 if resp.status_code < 500 else 502


def api_color_lab_unshare():
    data = request.get_json(silent=True) or {}
    rid = str(data.get('id') or '')
    with _lock:
        share = _load_shares().get(rid)
    if not share:
        return jsonify({"error": "Cette recette n'a pas été partagée depuis ce poste"}), 404
    try:
        resp = requests.post(_relay_url() + '/delete', json={'id': rid, 'key': share['key'], 'client': _client_id()}, timeout=15,
                             allow_redirects=False, headers={'User-Agent': CLIENT_TAG, 'X-Stellio-Client': CLIENT_TAG})
    except Exception as e:
        app_logger.info(f"[Color lab] retrait impossible : {e}")
        return jsonify({"error": "Le serveur de partage est injoignable pour le moment"}), 502
    try:
        body = resp.json()
    except ValueError:
        body = {}
    status = None
    if resp.status_code == 200 and body.get('ok'):
        status = body.get('status') or 'pending'
    elif resp.status_code == 403:
        status = 'gone'
    if status is None:
        if resp.status_code == 429:
            return jsonify({"error": "Trop de demandes récentes, réessaie plus tard"}), 429
        return jsonify({"error": _plain(body.get('error'), 160) or "Le retrait a été refusé"}), 502 if resp.status_code >= 500 else 400
    with _lock:
        shares = _load_shares()
        shares.pop(rid, None)
        _save_shares(shares)
        _cache.update(at=0.0, profiles=None)
    return jsonify({"ok": True, "status": status})


_ROUTES = (
    ('/api/x/color-lab/recipes', ['GET'], 'api_color_lab_recipes', ('login_required', )),
    ('/api/x/color-lab/recipes', ['POST'], 'api_color_lab_recipes_edit', ('login_required', '_owner_post')),
    ('/api/x/color-lab/community', ['GET'], 'api_color_lab_community', ('login_required', )),
    ('/api/x/color-lab/share', ['POST'], 'api_color_lab_share', ('login_required', '_owner_post')),
    ('/api/x/color-lab/unshare', ['POST'], 'api_color_lab_unshare', ('login_required', '_owner_post')),
)


def init(ns, routes=True):
    """Reçoit les services de main.py (dict des globals) et enregistre les routes Flask."""
    g = globals()
    g['_MAIN'] = ns
    missing = [n for n in _REQUIRED if n not in ns]
    if missing:
        raise RuntimeError(f"color_lab.init : services manquants : {missing}")
    for n in _REQUIRED + _OPTIONAL + _OVERRIDABLE:
        if n in ns:
            g[n] = ns[n]
    if routes:
        for rule, methods, fname, decos in _ROUTES:
            view = g[fname]
            for d in reversed(decos):
                view = g[d](view)
            g['app'].add_url_rule(rule, endpoint='color_lab_' + fname + '_' + methods[0].lower(), view_func=view, methods=methods)
    return {}
