"""Lector de cuentas de X (oculto): cada hora guarda en Firebase (colección redes_borrador, solo operadores)
las publicaciones recientes de las cuentas de referencia que tocan temas de la Ley de Rescate.
No publica nada: los operadores las ven como insumo al escribir los análisis de «Lo aprobado».

Secretos: X_BEARER_TOKEN y FIREBASE_SERVICE_ACCOUNT (los mismos del Pulso).
Cuentas: tools/cuentas_x.json. Variables opcionales LECTOR_HORAS (ventana hacia atrás, 2 por defecto) y LECTOR_CUENTAS (lista separada por comas para leer solo esas cuentas).
"""
import json, os, sys, datetime as dt, pathlib

X_API = 'https://api.x.com/2'
TEMAS = ('(rescate OR tributaria OR reforma OR impuesto OR impuestos OR IVA OR renta OR plenaria OR Congreso OR Hacienda '
         'OR fiscal OR CONFIS OR facultades OR austeridad OR recorte OR cotización OR DIAN OR presupuesto OR activos)')
MAXQ = 500  # largo máximo de cada consulta

def log(*a): print(*a, flush=True)

def x_get(path, params, token):
    import requests
    r = requests.get(f'{X_API}{path}', params=params, headers={'Authorization': f'Bearer {token}'}, timeout=30)
    if r.status_code == 429: log('X: límite de solicitudes; se omite esta corrida.'); sys.exit(0)
    if r.status_code >= 400: log('X respondió', r.status_code, r.text[:400]); sys.exit(1)
    return r.json()

def consultas(cuentas):
    out, cur = [], []
    for c in cuentas:
        prueba = cur + [c]
        q = f"({' OR '.join('from:' + x for x in prueba)}) {TEMAS} -is:retweet"
        if len(q) > MAXQ and cur:
            out.append(cur); cur = [c]
        else:
            cur = prueba
    if cur: out.append(cur)
    return [f"({' OR '.join('from:' + x for x in g)}) {TEMAS} -is:retweet" for g in out]

def leer(token, cuentas, start, end):
    iso = lambda t: t.strftime('%Y-%m-%dT%H:%M:%SZ')
    posts, users = [], {}
    for q in consultas(cuentas):
        d = x_get('/tweets/search/recent', {'query': q, 'start_time': iso(start), 'end_time': iso(end), 'max_results': 100,
                                            'sort_order': 'recency', 'tweet.fields': 'created_at,public_metrics,note_tweet,lang',
                                            'expansions': 'author_id', 'user.fields': 'username,name'}, token)
        for u in d.get('includes', {}).get('users', []): users[u['id']] = u
        posts += d.get('data', []) or []
    out = []
    for p in posts:
        u = users.get(p.get('author_id'), {})
        m = p.get('public_metrics', {})
        txt = (p.get('note_tweet') or {}).get('text') or p.get('text', '')
        out.append({'id': p['id'], 'user': u.get('username', ''), 'name': u.get('name', ''), 'text': txt[:1200],
                    'ts': p.get('created_at', ''), 'likes': m.get('like_count', 0), 'rts': m.get('retweet_count', 0),
                    'url': f"https://x.com/{u.get('username', 'i')}/status/{p['id']}"})
    out.sort(key=lambda x: x['ts'], reverse=True)
    return out

def fs_value(v):
    if v is None: return {'nullValue': None}
    if isinstance(v, bool): return {'booleanValue': v}
    if isinstance(v, int): return {'integerValue': str(v)}
    if isinstance(v, float): return {'doubleValue': v}
    if isinstance(v, str): return {'stringValue': v}
    if isinstance(v, (list, tuple)): return {'arrayValue': {'values': [fs_value(x) for x in v]}}
    if isinstance(v, dict): return {'mapValue': {'fields': {k: fs_value(x) for k, x in v.items()}}}
    raise TypeError(type(v))

def guardar(doc_id, doc, sa_json):
    import requests
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request
    info = json.loads(sa_json)
    cr = service_account.Credentials.from_service_account_info(info, scopes=['https://www.googleapis.com/auth/datastore'])
    cr.refresh(Request())
    url = f"https://firestore.googleapis.com/v1/projects/{info['project_id']}/databases/(default)/documents/redes_borrador/{doc_id}"
    r = requests.patch(url, headers={'Authorization': f'Bearer {cr.token}'}, json={'fields': {k: fs_value(v) for k, v in doc.items()}}, timeout=30)
    if r.status_code >= 400: log('Firebase respondió', r.status_code, r.text[:400]); sys.exit(1)
    log('Guardado:', doc_id)

def main():
    cuentas = json.load(open(pathlib.Path(__file__).with_name('cuentas_x.json')))['cuentas']
    solo = [c.strip().lstrip('@').lower() for c in (os.environ.get('LECTOR_CUENTAS') or '').split(',') if c.strip()]
    if solo: cuentas = [c for c in cuentas if c.lower() in solo]
    if os.environ.get('LECTOR_SOLO_CONSULTAS'):
        for q in consultas(cuentas): print(len(q), q)
        return
    token, sa = os.environ.get('X_BEARER_TOKEN'), os.environ.get('FIREBASE_SERVICE_ACCOUNT')
    if not token or not sa: log('Faltan los secretos X_BEARER_TOKEN y/o FIREBASE_SERVICE_ACCOUNT.'); return
    horas = max(1, min(168, int(os.environ.get('LECTOR_HORAS') or 2)))
    end = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=30); start = end - dt.timedelta(hours=horas)
    posts = leer(token, cuentas, start, end)
    log(f'Publicaciones: {len(posts)} de {len(cuentas)} cuentas ({horas} h)')
    if not posts: return
    now = dt.datetime.now(dt.timezone.utc)
    guardar('xc-' + now.strftime('%Y%m%d%H%M'), {'tipo': 'cuentas', 'ts': int(now.timestamp() * 1000),
             'desde': int(start.timestamp() * 1000), 'hasta': int(end.timestamp() * 1000), 'posts': posts}, sa)

if __name__ == '__main__':
    main()
