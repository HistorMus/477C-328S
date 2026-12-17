"""Pulso en X: arma cada 30 minutos un BORRADOR con lo que se publica en X sobre la Ley de Rescate
y lo deja en Firebase (colección redes_borrador) para que un operador lo revise y publique.

Secretos (GitHub → Settings → Secrets and variables → Actions):
  X_BEARER_TOKEN            token de la API de X (pago por uso)
  FIREBASE_SERVICE_ACCOUNT  JSON completo de la cuenta de servicio de Firebase
  ANTHROPIC_API_KEY         opcional: mejora la clasificación del tono y el resumen
Variables opcionales: PULSO_MAX_POSTS (publicaciones analizadas por corrida, 40 por defecto), PULSO_QUERY.
"""
import json, os, re, sys, time, datetime as dt
from collections import Counter

QUERY = os.environ.get('PULSO_QUERY') or ('("ley de rescate" OR #LeyDeRescate OR "reforma tributaria" OR #ReformaTributaria '
                                          'OR "PL 477") lang:es -is:retweet')
MAX_POSTS = max(10, min(100, int(os.environ.get('PULSO_MAX_POSTS') or 40)))
WINDOW_MIN = 30
X_API = 'https://api.x.com/2'
POS = ['apoyo', 'apoyamos', 'necesaria', 'necesario', 'bien hecho', 'acierto', 'responsable', 'sensata', 'salva', 'rescate necesario',
       'a favor', 'aprobada', 'buena noticia', 'urgente aprobar', 'sí a la', 'equilibrio fiscal', 'ordenar las finanzas']
NEG = ['impuestazo', 'robo', 'abuso', 'miseria', 'golpe', 'injusta', 'injusto', 'regresiva', 'en contra', 'rechazo', 'rechazamos',
       'no a la', 'hunden', 'empobrece', 'ataque', 'desastre', 'vergüenza', 'atraco', 'saqueo', 'mentira', 'clase media pagará',
       'más impuestos', 'hundir', 'se cae', 'archivar']

def log(*a): print(*a, flush=True)

def x_get(path, params, token):
    import requests
    r = requests.get(f'{X_API}{path}', params=params, headers={'Authorization': f'Bearer {token}'}, timeout=30)
    if r.status_code == 429:
        log('X: límite de solicitudes alcanzado; se omite esta corrida.'); sys.exit(0)
    if r.status_code >= 400:
        log('X respondió', r.status_code, r.text[:400]); sys.exit(1)
    return r.json()

def fetch(token, start, end):
    iso = lambda t: t.strftime('%Y-%m-%dT%H:%M:%SZ')
    total = None
    try:
        c = x_get('/tweets/counts/recent', {'query': QUERY, 'start_time': iso(start), 'end_time': iso(end), 'granularity': 'minute'}, token)
        total = int(c.get('meta', {}).get('total_tweet_count', 0))
    except SystemExit:
        raise
    except Exception as e:
        log('No se pudo contar el volumen:', e)
    posts, users, nxt = [], {}, None
    while len(posts) < MAX_POSTS:
        p = {'query': QUERY, 'start_time': iso(start), 'end_time': iso(end), 'max_results': max(10, min(100, MAX_POSTS - len(posts))),
             'sort_order': 'relevancy', 'tweet.fields': 'created_at,public_metrics,entities,lang', 'expansions': 'author_id',
             'user.fields': 'username,name,public_metrics'}
        if nxt: p['next_token'] = nxt
        d = x_get('/tweets/search/recent', p, token)
        for u in d.get('includes', {}).get('users', []): users[u['id']] = u
        posts += d.get('data', []) or []
        nxt = d.get('meta', {}).get('next_token')
        if not nxt: break
    return total, posts[:MAX_POSTS], users

def eng(p):
    m = p.get('public_metrics', {})
    return m.get('like_count', 0) + 2 * m.get('retweet_count', 0) + m.get('reply_count', 0) + m.get('quote_count', 0)

def tone_lexicon(posts):
    out = {}
    for p in posts:
        t = p.get('text', '').lower()
        s = sum(t.count(w) for w in POS) - sum(t.count(w) for w in NEG)
        out[p['id']] = 'pos' if s > 0 else 'neg' if s < 0 else 'neu'
    return out, None

def tone_claude(posts, key, desde, hasta):
    import requests
    items = [{'id': p['id'], 'texto': p.get('text', '')[:500]} for p in posts]
    prompt = ('Clasifica la postura de cada publicación frente a la Ley de Rescate Económico / reforma tributaria de Colombia '
              '(PL 477/2026 Cámara – 328/2026 Senado): "pos" si la apoya, "neg" si la rechaza o critica, "neu" si es informativa, '
              'ambigua o no trata del proyecto. Luego escribe un resumen neutral de 2 o 3 frases en español sobre de qué se habló '
              f'entre {desde} y {hasta} (hora de Bogotá), sin opinar ni atribuir intenciones. Responde solo JSON: '
              '{"tono": {"<id>": "pos|neg|neu", ...}, "resumen": "..."}\n\n' + json.dumps(items, ensure_ascii=False))
    r = requests.post('https://api.anthropic.com/v1/messages', timeout=90,
                      headers={'x-api-key': key, 'anthropic-version': '2023-06-01', 'content-type': 'application/json'},
                      json={'model': 'claude-haiku-5-5', 'max_tokens': 4000, 'messages': [{'role': 'user', 'content': prompt}]})
    r.raise_for_status()
    txt = ''.join(b.get('text', '') for b in r.json().get('content', []) if b.get('type') == 'text')
    j = json.loads(re.search(r'\{.*\}', txt, re.S).group(0))
    tono = {k: v for k, v in j.get('tono', {}).items() if v in ('pos', 'neg', 'neu')}
    return tono, (j.get('resumen') or '').strip() or None

def hh(t):
    b = t - dt.timedelta(hours=5)
    h = b.hour % 12 or 12
    return f"{h}:{b.minute:02d} {'a. m.' if b.hour < 12 else 'p. m.'}"

def build(total, posts, users, start, end):
    tags = Counter(h['tag'] for p in posts for h in (p.get('entities', {}) or {}).get('hashtags', []) or [])
    key = os.environ.get('ANTHROPIC_API_KEY')
    tono, resumen = (None, None)
    if key and posts:
        try: tono, resumen = tone_claude(posts, key, hh(start), hh(end))
        except Exception as e: log('Clasificación con Claude falló; se usa el léxico:', e)
    if not tono: tono, _ = tone_lexicon(posts)
    tc = Counter(tono.get(p['id'], 'neu') for p in posts)
    top = sorted(posts, key=eng, reverse=True)[:6]
    n = total if total is not None else len(posts)
    if not resumen:
        top2 = sorted(('neg', 'pos', 'neu'), key=lambda k: tc[k], reverse=True)
        lead = top2[0] if posts and tc[top2[0]] > tc[top2[1]] else None
        nom = {'neg': 'predominan las publicaciones críticas', 'pos': 'predominan las publicaciones de apoyo',
               'neu': 'predominan las publicaciones informativas o neutras', None: 'no hay un tono predominante'}[lead]
        resumen = (f'Entre {hh(start)} y {hh(end)} se registraron {n:,} publicaciones en X sobre la Ley de Rescate.'.replace(',', '.') +
                   (f' En la muestra analizada {nom}.' if posts else '') +
                   (f" Etiquetas más usadas: {', '.join('#' + t for t, _ in tags.most_common(3))}." if tags else ''))
    ms = lambda t: int(t.timestamp() * 1000)
    return {'ts': ms(dt.datetime.now(dt.timezone.utc)), 'desde': ms(start), 'hasta': ms(end), 'n': n, 'muestra': len(posts),
            'tono': {'pos': tc['pos'], 'neg': tc['neg'], 'neu': tc['neu']}, 'hashtags': [{'t': t, 'c': c} for t, c in tags.most_common(10)],
            'posts': [{'id': p['id'], 'user': users.get(p.get('author_id'), {}).get('username', ''), 'text': p.get('text', '')[:400], 'eng': eng(p)} for p in top],
            'resumen': resumen, 'estado': 'pendiente', 'query': QUERY, 'metodo': 'claude' if key and resumen else 'lexico'}

def fs_value(v):
    if v is None: return {'nullValue': None}
    if isinstance(v, bool): return {'booleanValue': v}
    if isinstance(v, int): return {'integerValue': str(v)}
    if isinstance(v, float): return {'doubleValue': v}
    if isinstance(v, str): return {'stringValue': v}
    if isinstance(v, (list, tuple)): return {'arrayValue': {'values': [fs_value(x) for x in v]}}
    if isinstance(v, dict): return {'mapValue': {'fields': {k: fs_value(x) for k, x in v.items()}}}
    raise TypeError(type(v))

def save(doc, sa_json):
    import requests
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request
    info = json.loads(sa_json)
    cr = service_account.Credentials.from_service_account_info(info, scopes=['https://www.googleapis.com/auth/datastore'])
    cr.refresh(Request())
    url = f"https://firestore.googleapis.com/v1/projects/{info['project_id']}/databases/(default)/documents/redes_borrador"
    r = requests.post(url, headers={'Authorization': f'Bearer {cr.token}'}, json={'fields': {k: fs_value(v) for k, v in doc.items()}}, timeout=30)
    if r.status_code >= 400: log('Firebase respondió', r.status_code, r.text[:400]); sys.exit(1)
    log('Borrador guardado:', r.json().get('name', '').split('/')[-1])

def main():
    if os.environ.get('PULSO_FIXTURE'):  # prueba local sin red
        f = json.load(open(os.environ['PULSO_FIXTURE']))
        end = dt.datetime.now(dt.timezone.utc); start = end - dt.timedelta(minutes=WINDOW_MIN)
        print(json.dumps(build(f.get('total'), f['data'], {u['id']: u for u in f.get('users', [])}, start, end), ensure_ascii=False, indent=1)); return
    token, sa = os.environ.get('X_BEARER_TOKEN'), os.environ.get('FIREBASE_SERVICE_ACCOUNT')
    if not token or not sa:
        log('Faltan los secretos X_BEARER_TOKEN y/o FIREBASE_SERVICE_ACCOUNT: no se genera borrador.'); return
    end = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=30); start = end - dt.timedelta(minutes=WINDOW_MIN)
    total, posts, users = fetch(token, start, end)
    log(f'Volumen: {total} · muestra: {len(posts)}')
    if not posts and not total: log('Sin publicaciones en la ventana; no se genera borrador.'); return
    save(build(total, posts, users, start, end), sa)

if __name__ == '__main__':
    main()
