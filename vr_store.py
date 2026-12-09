# -*- coding: utf-8 -*-
"""Venezuela Renace: datos en la base de datos de la app (Postgres en Render; SQLite en pruebas).

Tablas nuevas y aditivas (CREATE TABLE IF NOT EXISTS):
- vr_inmuebles: un registro por inmueble (activos y archivados). Archivado = borrado suave (archivado=1), restaurable.
- vr_fotos: fotos subidas o descargadas desde una URL, guardadas en la base (BYTEA), ya procesadas sin EXIF
  (grande ≤1600 px, mini ≤420 px, og 1200x630). «Quitar» = activa=0, nunca se borra físicamente.
- vr_fichas: fichas públicas creadas o modificadas desde el formulario (slug -> datos públicos). Se superponen a
  data/inmuebles_publicos.json al servir /inmueble/<slug>.
- vr_log: historial de altas, ediciones, archivados, restauraciones y fotos.

Migración: la primera vez copia los 13 inmuebles de data/venezuela_renace.json (y m², hab, baños, puestos y piso de su
ficha pública). Después manda la base: el JSON del repo ya no se lee para la lista.
"""
import hashlib
import io
import ipaddress
import json
import os
import random
import re
import socket
import unicodedata
import urllib.parse
import urllib.error
import urllib.request
from datetime import datetime, timezone


try:
    from PIL import Image, ImageFilter, ImageOps
except ImportError:   # sin Pillow no se pueden procesar fotos; el resto de Venezuela Renace sigue funcionando
    Image = ImageFilter = ImageOps = None

_BASE = os.path.dirname(os.path.abspath(__file__))
RUTA_JSON = os.path.join(_BASE, 'data', 'venezuela_renace.json')
RUTA_MAPA = os.path.join(_BASE, 'data', 'fichas_publicas_mapa.json')
RUTA_PUBLICOS = os.path.join(_BASE, 'data', 'inmuebles_publicos.json')
PROD = 'https://online.grupoinmobiliarioforrent.com/inmueble/'

CAMPOS = ('codigo', 'fuente', 'tipo', 'zona', 'precio_usd', 'm2', 'hab', 'banos', 'puestos', 'piso', 'reserva',
          'captador', 'nota')
MAX_FOTOS = 20
FOTO_MAX_BYTES = 15 * 1024 * 1024


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def init(q, is_pg):
    serial = 'BIGSERIAL PRIMARY KEY' if is_pg else 'INTEGER PRIMARY KEY AUTOINCREMENT'
    blob = 'BYTEA' if is_pg else 'BLOB'
    q(f"""CREATE TABLE IF NOT EXISTS vr_inmuebles (
        id {serial}, codigo TEXT NOT NULL, fuente TEXT NOT NULL DEFAULT '', tipo TEXT NOT NULL DEFAULT '',
        zona TEXT NOT NULL DEFAULT '', precio_usd TEXT, m2 TEXT, hab TEXT, banos TEXT, puestos TEXT, piso TEXT,
        reserva TEXT, captador TEXT, nota TEXT, alertas TEXT, en_fuente TEXT, foto_json TEXT,
        ficha_slug TEXT, orden INTEGER NOT NULL DEFAULT 0, archivado INTEGER NOT NULL DEFAULT 0,
        archivado_at TEXT, archivado_por TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, updated_por TEXT)""")
    q(f"""CREATE TABLE IF NOT EXISTS vr_fotos (
        id {serial}, inmueble_id INTEGER NOT NULL, pos INTEGER NOT NULL DEFAULT 0, mime TEXT NOT NULL DEFAULT 'image/jpeg',
        sha256 TEXT NOT NULL, grande {blob} NOT NULL, mini {blob} NOT NULL, og {blob}, ancho INTEGER, alto INTEGER,
        origen TEXT, activa INTEGER NOT NULL DEFAULT 1, subido_por TEXT, created_at TEXT NOT NULL)""")
    q('CREATE INDEX IF NOT EXISTS vr_fotos_inm ON vr_fotos (inmueble_id)')
    q("""CREATE TABLE IF NOT EXISTS vr_fichas (
        slug TEXT PRIMARY KEY, inmueble_id INTEGER, datos TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    q(f"""CREATE TABLE IF NOT EXISTS vr_log (
        id {serial}, inmueble_id INTEGER, evento TEXT NOT NULL, por TEXT, detalle TEXT, at TEXT NOT NULL)""")
    _migrar(q)
    try:
        aplicar_cargas(q)  # cargas de datos por lote (una sola vez por lote)
    except Exception:
        import logging
        logging.getLogger(__name__).exception('vr_store.aplicar_cargas')


def log(q, iid, evento, por, detalle=None):
    q('INSERT INTO vr_log (inmueble_id, evento, por, detalle, at) VALUES (%s,%s,%s,%s,%s)',
      (iid, evento, por, json.dumps(detalle, ensure_ascii=False) if detalle is not None else None, now_iso()))


def _leer_json(ruta):
    try:
        with open(ruta, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _publicos_archivo():
    lst = _leer_json(RUTA_PUBLICOS)
    return {x['slug']: x for x in (lst or []) if isinstance(x, dict) and x.get('slug')}


def _mapa_archivo():
    m = {}
    for f in ((_leer_json(RUTA_MAPA) or {}).get('fichas') or []):
        if f.get('codigo') and f.get('slug'):
            m[str(f['codigo']).strip().upper()] = f['slug']
    return m


def _piso_de_extras(extras):
    for e in extras or []:
        s = str(e).strip()
        if re.match(r'(?i)^piso\b', s):
            return s
    return ''


def _txt(v):
    if v is None:
        return ''
    return str(v).strip()


def _migrar(q):
    n = q('SELECT COUNT(*) AS n FROM vr_inmuebles', fetch=True)[0]['n']
    if int(n) > 0:
        return 0
    d = _leer_json(RUTA_JSON) or {}
    publicos, mapa = _publicos_archivo(), _mapa_archivo()
    ahora, k = now_iso(), 0
    for orden, it in enumerate(d.get('inmuebles') or [], 1):
        cod = _txt(it.get('codigo'))
        if not cod:
            continue
        slug = mapa.get(cod.upper(), '')
        p = publicos.get(slug) or {}
        en_fuente = it.get('en_fuente')
        q("""INSERT INTO vr_inmuebles (codigo, fuente, tipo, zona, precio_usd, m2, hab, banos, puestos, piso, reserva,
             captador, nota, alertas, en_fuente, foto_json, ficha_slug, orden, archivado, created_at, updated_at, updated_por)
             VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s,%s)""",
          (cod, _txt(it.get('fuente')), _txt(it.get('tipo')), _txt(it.get('zona')), _txt(it.get('precio_usd')),
           _txt(p.get('m2')), _txt(p.get('hab')), _txt(p.get('banos')), _txt(p.get('puestos')),
           _txt(it.get('piso')) or _piso_de_extras(p.get('extras')), _txt(it.get('reserva_pct')),
           _txt(it.get('captador')), _txt(it.get('nota')),
           json.dumps([str(a) for a in (it.get('alertas') or [])], ensure_ascii=False),
           '' if en_fuente is None else ('1' if en_fuente else '0'), _txt(it.get('foto')), slug, orden,
           ahora, ahora, 'migración'))
        k += 1
    log(q, None, 'migracion', 'migración', {'inmuebles': k})
    return k


# ------------------------------------------------------------------ lectura
def _row(r):
    d = dict(r)
    try:
        d['alertas'] = json.loads(d.get('alertas') or '[]')
    except ValueError:
        d['alertas'] = []
    d['reserva_pct'] = d.get('reserva') or ''
    ef = d.get('en_fuente')
    d['en_fuente'] = None if ef in (None, '') else (ef == '1')
    return d


def listar(q, archivados=False):
    rows = q('SELECT * FROM vr_inmuebles WHERE archivado=%s ORDER BY orden, id', (1 if archivados else 0,), fetch=True) or []
    return [_row(r) for r in rows]


def uno(q, iid):
    rows = q('SELECT * FROM vr_inmuebles WHERE id=%s', (iid,), fetch=True)
    return _row(rows[0]) if rows else None


def por_codigo(q, codigo):
    rows = q('SELECT * FROM vr_inmuebles WHERE UPPER(codigo)=UPPER(%s) ORDER BY archivado, id', (_txt(codigo),), fetch=True) or []
    return [_row(r) for r in rows]


# ------------------------------------------------------------------ escritura
def _precio_num(s):
    s = _txt(s).upper().replace('US$', '').replace('$', '').strip()
    if not s:
        return ''
    s = s.replace(' ', '')
    if re.fullmatch(r'\d{1,3}(\.\d{3})+(,\d+)?', s):      # 75.000 / 75.000,50
        s = s.replace('.', '').replace(',', '.')
    elif re.fullmatch(r'\d{1,3}(,\d{3})+(\.\d+)?', s):    # 75,000
        s = s.replace(',', '')
    else:
        s = s.replace(',', '.')
    try:
        v = float(s)
    except ValueError:
        return None
    return str(int(round(v))) if v == int(v) else str(v)


def limpiar_form(f):
    """Normaliza los campos del formulario. Devuelve (datos, errores)."""
    d, errs = {}, []
    for k in CAMPOS:
        d[k] = _txt(f.get(k))[:2000 if k == 'nota' else 300]
    if not d['codigo']:
        errs.append('Falta el código.')
    fu = d['fuente'].lower()
    d['fuente'] = {'rex': 'rex', 'wasi': 'wasi'}.get(fu, fu or 'otra')
    p = _precio_num(d['precio_usd'])
    if p is None:
        errs.append('El precio no es un número.')
    else:
        d['precio_usd'] = p
    return d, errs


def crear(q, d, por):
    ahora = now_iso()
    orden = int((q('SELECT COALESCE(MAX(orden),0) AS m FROM vr_inmuebles', fetch=True) or [{'m': 0}])[0]['m']) + 1
    r = q("""INSERT INTO vr_inmuebles (codigo, fuente, tipo, zona, precio_usd, m2, hab, banos, puestos, piso, reserva,
             captador, nota, alertas, en_fuente, foto_json, ficha_slug, orden, archivado, created_at, updated_at, updated_por)
             VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'[]','','',%s,%s,0,%s,%s,%s) RETURNING id""",
          tuple(d.get(k, '') for k in CAMPOS) + ('', orden, ahora, ahora, por), fetch=True)
    iid = r[0]['id']
    log(q, iid, 'creado', por, {k: d.get(k) for k in CAMPOS})
    return iid


def actualizar(q, iid, d, por):
    antes = uno(q, iid) or {}
    sets = ', '.join(f'{k}=%s' for k in CAMPOS)
    q(f'UPDATE vr_inmuebles SET {sets}, updated_at=%s, updated_por=%s WHERE id=%s',
      tuple(d.get(k, '') for k in CAMPOS) + (now_iso(), por, iid))
    cambios = {k: [antes.get(k), d.get(k, '')] for k in CAMPOS if _txt(antes.get(k)) != _txt(d.get(k))}
    log(q, iid, 'editado', por, cambios)


def archivar(q, iid, por):
    q('UPDATE vr_inmuebles SET archivado=1, archivado_at=%s, archivado_por=%s WHERE id=%s', (now_iso(), por, iid))
    log(q, iid, 'archivado', por)


def restaurar(q, iid, por):
    q('UPDATE vr_inmuebles SET archivado=0, archivado_at=NULL, archivado_por=NULL WHERE id=%s', (iid,))
    log(q, iid, 'restaurado', por)


def set_slug(q, iid, slug):
    q('UPDATE vr_inmuebles SET ficha_slug=%s WHERE id=%s', (slug, iid))


# ------------------------------------------------------------------ fotos
def _mime(data):
    if data[:3] == b'\xff\xd8\xff':
        return 'image/jpeg'
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return None


def _jpeg(im, lado, calidad):
    im = im.copy()
    im.thumbnail((lado, lado), Image.LANCZOS)
    b = io.BytesIO()
    im.save(b, 'JPEG', quality=calidad, optimize=True, progressive=True)   # sin EXIF
    return b.getvalue()


def _og(im):
    W, H = 1200, 630
    if im.width / im.height >= 1.5:
        c = ImageOps.fit(im, (W, H), Image.LANCZOS, centering=(.5, .5))
    else:
        bg = ImageOps.fit(im, (W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(28))
        fg = im.copy()
        fg.thumbnail((W, H), Image.LANCZOS)
        bg.paste(fg, ((W - fg.width) // 2, (H - fg.height) // 2))
        c = bg
    b = io.BytesIO()
    c.save(b, 'JPEG', quality=80, optimize=True, progressive=True)
    return b.getvalue()


def fotos(q, iid, con_datos=False):
    cols = '*' if con_datos else 'id, inmueble_id, pos, sha256, ancho, alto, origen, activa, created_at'
    return q(f'SELECT {cols} FROM vr_fotos WHERE inmueble_id=%s AND activa=1 ORDER BY pos, id', (iid,), fetch=True) or []


def agregar_foto(q, iid, data, por, origen='subida'):
    """(id, error). Valida tipo real, tamaño y duplicados; guarda grande, mini y og en JPEG sin EXIF."""
    if not data:
        return None, 'Archivo vacío.'
    if not _mime(data):
        return None, 'Solo fotos JPG, PNG o WEBP.'
    if len(data) > FOTO_MAX_BYTES:
        return None, 'Cada foto puede pesar hasta 15 MB.'
    if Image is None:
        return None, 'El servidor no puede procesar fotos (falta Pillow).'
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        im = ImageOps.exif_transpose(im).convert('RGB')
    except Exception:
        return None, 'No se pudo leer la foto.'
    grande = _jpeg(im, 1600, 80)
    h = hashlib.sha256(grande).hexdigest()
    act = fotos(q, iid)
    if any(f['sha256'] == h for f in act):
        return None, 'Esa foto ya estaba cargada.'
    if len(act) >= MAX_FOTOS:
        return None, f'Máximo {MAX_FOTOS} fotos.'
    pos = max([int(f['pos']) for f in act] or [0]) + 1
    r = q("""INSERT INTO vr_fotos (inmueble_id, pos, mime, sha256, grande, mini, og, ancho, alto, origen, activa, subido_por, created_at)
             VALUES (%s,%s,'image/jpeg',%s,%s,%s,%s,%s,%s,%s,1,%s,%s) RETURNING id""",
          (iid, pos, h, grande, _jpeg(im, 420, 70), _og(im), im.width, im.height, origen, por, now_iso()), fetch=True)
    fid = r[0]['id']
    log(q, iid, 'foto_agregada', por, {'foto': fid, 'origen': origen})
    return fid, None


def quitar_foto(q, iid, fid, por):
    q('UPDATE vr_fotos SET activa=0 WHERE id=%s AND inmueble_id=%s', (fid, iid))
    log(q, iid, 'foto_quitada', por, {'foto': fid})


def foto(q, fid):
    rows = q('SELECT * FROM vr_fotos WHERE id=%s AND activa=1', (fid,), fetch=True)
    return rows[0] if rows else None


# Rangos internos (no se descargan fotos de ahí). No se usa ip.is_private porque incluye 198.18.0.0/15,
# que algunos proxies de salida usan para resolver nombres públicos.
_REDES_INTERNAS = [ipaddress.ip_network(n) for n in (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '100.64.0.0/10', '0.0.0.0/8',
    'fc00::/7', '::/128')]


def _url_segura(url):
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if u.scheme not in ('http', 'https') or not u.hostname:
        return False
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == 'https' else 80))
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        interno = any(ip in red for red in _REDES_INTERNAS if red.version == ip.version)
        if interno or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            return False
    return True


class _RedirSeguro(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _url_segura(newurl):
            raise urllib.error.URLError('redirección a URL no permitida')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def descargar_url(url):
    """(datos, error). Solo http/https hacia direcciones públicas; máximo 15 MB."""
    url = _txt(url)
    if not _url_segura(url):
        return None, f'URL no permitida: {url[:80]}'
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (ForRent)'})
        with urllib.request.build_opener(_RedirSeguro).open(req, timeout=20) as r:
            data = r.read(FOTO_MAX_BYTES + 1)
    except Exception:
        return None, f'No se pudo descargar: {url[:80]}'
    if len(data) > FOTO_MAX_BYTES:
        return None, f'La foto pesa más de 15 MB: {url[:80]}'
    return data, None


def urls_de_texto(texto):
    return [u.strip() for u in re.split(r'[\s,]+', texto or '') if u.strip()]


# ------------------------------------------------------------------ fichas públicas
def _slugify(s):
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', '-', s).strip('-')


_ALF = 'abcdefghjkmnpqrstuvwxyz23456789'


def nuevo_slug(q, tipo, zona):
    base = {'Apartamento': 'apartamento', 'Penthouse (PH)': 'penthouse', 'Penthouse': 'penthouse',
            'Apartaestudio': 'apartaestudio', 'Apartamento tipo suite': 'apartamento-suite'}.get(tipo, 'apartamento' if 'apart' in (tipo or '').lower() else 'inmueble')
    z = _slugify((zona or '').replace('Av. ', '').replace(', Caracas', '')) or 'caracas'
    usados = set(_publicos_archivo()) | {r['slug'] for r in (q('SELECT slug FROM vr_fichas', fetch=True) or [])} \
        | {r['ficha_slug'] for r in (q('SELECT ficha_slug FROM vr_inmuebles', fetch=True) or []) if r.get('ficha_slug')}
    while True:
        s = f"{base}-venta-{z}-{''.join(random.SystemRandom().choice(_ALF) for _ in range(6))}"
        if s not in usados:
            return s


def ficha_db(q, slug):
    rows = q('SELECT * FROM vr_fichas WHERE slug=%s', (slug,), fetch=True)
    if not rows:
        return None
    try:
        return json.loads(rows[0]['datos'])
    except ValueError:
        return None


def fichas_db_todas(q):
    out = {}
    for r in (q('SELECT slug, datos FROM vr_fichas', fetch=True) or []):
        try:
            out[r['slug']] = json.loads(r['datos'])
        except ValueError:
            pass
    return out


def guardar_ficha_db(q, slug, iid, datos):
    ahora = now_iso()
    if q('SELECT slug FROM vr_fichas WHERE slug=%s', (slug,), fetch=True):
        q('UPDATE vr_fichas SET datos=%s, inmueble_id=%s, updated_at=%s WHERE slug=%s',
          (json.dumps(datos, ensure_ascii=False), iid, ahora, slug))
    else:
        q('INSERT INTO vr_fichas (slug, inmueble_id, datos, created_at, updated_at) VALUES (%s,%s,%s,%s,%s)',
          (slug, iid, json.dumps(datos, ensure_ascii=False), ahora, ahora))


def _num_o_txt(s):
    s = _txt(s)
    if re.fullmatch(r'\d+', s):
        return int(s)
    return s or None


def _descripcion_auto(d):
    tipo = d.get('tipo') or 'Inmueble'
    zona = d.get('zona') or ''
    partes = []
    if d.get('m2'):
        partes.append(f"de {d['m2']} m²")
    if zona:
        partes.append(f'en {zona}')
    txt = ' '.join([tipo] + partes)
    dist = []
    if d.get('hab'):
        dist.append(f"{d['hab']} {'habitación' if str(d['hab']) == '1' else 'habitaciones'}")
    b = _txt(d.get('banos'))
    if b:
        dist.append(f"{b} {'baño' if b == '1' else 'baños'}")
    pu = _txt(d.get('puestos'))
    if pu and pu != '0':
        dist.append(f"{pu} {'puesto' if pu == '1' else 'puestos'} de estacionamiento")
    if dist:
        txt += ', con ' + (', '.join(dist[:-1]) + ' y ' + dist[-1] if len(dist) > 1 else dist[0])
    txt += '.'
    piso = _txt(d.get('piso'))
    if piso:
        txt += ' ' + (piso if piso.lower().startswith('piso') else 'Piso ' + piso) + '.'
    return txt


def sincronizar_ficha(q, iid, por, antes=None):
    """Crea o actualiza la ficha pública del inmueble con los datos del formulario y sus fotos guardadas en la base.
    - Ficha existente en el repo: se superpone solo lo que cambió (precio, m², hab, baños, puestos, piso en extras);
      no se toca la descripción curada ni las fotos del repo salvo que haya fotos nuevas en la base.
    - Sin ficha: crea una nueva (slug descriptivo + token aleatorio, sin código) si hay al menos una foto en la base.
    Nunca incluye captador, código, notas internas ni contacto. Devuelve (slug, mensaje)."""
    it = uno(q, iid)
    if not it:
        return '', 'Inmueble no encontrado.'
    slug = it.get('ficha_slug') or ''
    fotos_db = fotos(q, iid)
    archivo = _publicos_archivo().get(slug) if slug else None
    db = ficha_db(q, slug) if slug else None
    if not slug:
        if not fotos_db:
            return '', 'Ficha pública no creada: sube al menos una foto para crearla.'
        slug = nuevo_slug(q, it.get('tipo'), it.get('zona'))
        set_slug(q, iid, slug)
    base = dict(db or archivo or {})
    datos = dict(base)
    datos['slug'] = slug
    datos.setdefault('operacion', 'Venta')
    if it.get('tipo'):
        datos['tipo'] = it['tipo']
    datos.setdefault('tipo', 'Apartamento')
    if it.get('zona'):
        datos['zona'] = it['zona']
    datos.setdefault('zona', '')
    for k_it, k_pub in (('precio_usd', 'precio'), ('m2', 'm2'), ('hab', 'hab'), ('banos', 'banos'), ('puestos', 'puestos')):
        v = _txt(it.get(k_it))
        if v != '':
            datos[k_pub] = _num_o_txt(v)
        else:
            datos.setdefault(k_pub, None)
    # Piso en la ficha pública: va en extras. Si se editó el piso en el formulario, reemplaza el piso que hubiera;
    # si no cambió, se deja el texto curado de la ficha tal cual.
    extras = [str(e) for e in (datos.get('extras') or [])]
    piso = _txt(it.get('piso'))
    piso_txt = (piso if piso.lower().startswith('piso') else 'Piso ' + piso) if piso else ''
    antes_piso = _txt(antes.get('piso')) if antes else piso
    cambio_piso = _txt(piso) != antes_piso
    idx_piso = [i for i, e in enumerate(extras) if re.match(r'(?i)^piso\b', e)]
    if piso_txt:
        if piso_txt in extras:
            pass
        elif idx_piso and cambio_piso:
            extras[idx_piso[0]] = piso_txt
            for i in reversed(idx_piso[1:]):
                del extras[i]
        elif not idx_piso:
            extras.insert(0, piso_txt)
    elif cambio_piso:
        for i in reversed(idx_piso):
            del extras[i]
    datos['extras'] = extras
    datos.setdefault('credito', None)
    if not _txt(datos.get('descripcion')):
        datos['descripcion'] = _descripcion_auto(it)
    if fotos_db:
        datos['fotos_db'] = [int(f['id']) for f in fotos_db]
        if not archivo:
            datos['fotos'] = len(fotos_db)
            datos['portada'] = 1
    else:
        datos.pop('fotos_db', None)
        datos.setdefault('fotos', int((archivo or {}).get('fotos') or 0))
        datos.setdefault('portada', 1)
    guardar_ficha_db(q, slug, iid, datos)
    log(q, iid, 'ficha_publica', por, {'slug': slug, 'nueva': not bool(base)})
    return slug, ('Ficha pública creada.' if not base else 'Ficha pública actualizada.')


def fotos_por_inmueble(q):
    """inmueble_id -> lista de ids de fotos activas (en orden)."""
    out = {}
    for r in (q('SELECT id, inmueble_id FROM vr_fotos WHERE activa=1 ORDER BY pos, id', fetch=True) or []):
        out.setdefault(int(r['inmueble_id']), []).append(int(r['id']))
    return out


def con_fotos(q, items):
    fp = fotos_por_inmueble(q)
    for it in items:
        ids = fp.get(int(it['id'])) or []
        if ids:
            it['foto_db_id'] = ids[0]
            it['fotos_db'] = ids
    return items


# ------------------------------------------------------------------ cargas de datos por lote (archivos del repo)
# Una carga = carpeta data/vr_cargas/<lote>/ con carga.json (+ fotos/<codigo>/NN.jpg).
# Se aplica UNA sola vez al arrancar: queda registrada en vr_log (evento 'carga_lote').
# Solo agrega inmuebles que no existan (por código) y completa el % de reserva si está vacío; no borra ni pisa nada más.
DIR_CARGAS = os.path.join(_BASE, 'data', 'vr_cargas')


def _carga_aplicada(q, lote):
    rows = q("SELECT detalle FROM vr_log WHERE evento='carga_lote'", fetch=True) or []
    for r in rows:
        try:
            if (json.loads(r['detalle'] or '{}') or {}).get('lote') == lote:
                return True
        except (ValueError, TypeError):
            pass
    return False


def aplicar_cargas(q):
    """Aplica las cargas pendientes de data/vr_cargas/. Devuelve {lote: resumen}."""
    res = {}
    if not os.path.isdir(DIR_CARGAS):
        return res
    for lote in sorted(os.listdir(DIR_CARGAS)):
        ruta = os.path.join(DIR_CARGAS, lote, 'carga.json')
        cfg = _leer_json(ruta)
        if not isinstance(cfg, dict):
            continue
        lote = _txt(cfg.get('lote')) or lote
        if _carga_aplicada(q, lote):
            continue
        res[lote] = _aplicar_carga(q, lote, cfg, os.path.dirname(ruta))
    return res


def _aplicar_carga(q, lote, cfg, carpeta):
    por = _txt(cfg.get('por')) or 'carga'
    resumen = {'creados': [], 'actualizados': [], 'omitidos': [], 'fichas': []}
    for it in cfg.get('crear') or []:
        cod = _txt(it.get('codigo'))
        if not cod:
            continue
        if por_codigo(q, cod):
            resumen['omitidos'].append(cod)
            continue
        d = {k: _txt(it.get(k)) for k in CAMPOS}
        d['fuente'] = d['fuente'].lower() or 'otra'
        iid = crear(q, d, por)
        resumen['creados'].append(cod)
        fdir = _txt(it.get('fotos_dir'))
        if fdir:
            p = os.path.join(carpeta, fdir)
            for fn in sorted(os.listdir(p)) if os.path.isdir(p) else []:
                if fn.lower().endswith(('.jpg', '.jpeg', '.png', '.webp')):
                    with open(os.path.join(p, fn), 'rb') as fh:
                        agregar_foto(q, iid, fh.read(), por, 'carga')
        slug_exist = _txt(it.get('ficha_slug_existente'))
        fp = it.get('ficha_publica') or {}
        if slug_exist:
            set_slug(q, iid, slug_exist)
        elif fp.get('slug') and fotos(q, iid):
            slug = _txt(fp['slug'])
            set_slug(q, iid, slug)
            sincronizar_ficha(q, iid, por)
            datos = ficha_db(q, slug) or {}
            if fp.get('extras'):
                datos['extras'] = [str(e) for e in fp['extras']]
            if fp.get('descripcion'):
                datos['descripcion'] = fp['descripcion']
            guardar_ficha_db(q, slug, iid, datos)
            resumen['fichas'].append(slug)
    for it in cfg.get('actualizar') or []:
        cod = _txt(it.get('codigo'))
        for r in por_codigo(q, cod):
            if int(r.get('archivado') or 0):
                continue
            cambios = {}
            nueva_res = _txt(it.get('reserva_si_vacia'))
            if nueva_res and not _txt(r.get('reserva')):
                cambios['reserva'] = nueva_res
            add = _txt(it.get('nota_agregar'))
            nota = _txt(r.get('nota'))
            if add and add not in nota:
                cambios['nota'] = (nota + ' ' + add).strip()
            if cambios:
                sets = ', '.join(f'{k}=%s' for k in cambios)
                q(f'UPDATE vr_inmuebles SET {sets}, updated_at=%s, updated_por=%s WHERE id=%s',
                  tuple(cambios.values()) + (now_iso(), por, r['id']))
                log(q, r['id'], 'carga_actualizado', por, {'lote': lote, 'cambios': cambios})
                resumen['actualizados'].append(cod)
    log(q, None, 'carga_lote', por, dict(resumen, lote=lote))
    return resumen
