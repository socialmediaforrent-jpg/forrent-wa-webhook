# -*- coding: utf-8 -*-
"""Submenú Inventario › Venezuela Renace: inmuebles que aceptan crédito hipotecario Venezuela Renace.

Los datos se editan a mano en data/venezuela_renace.json (fácil de actualizar, sin base de datos).
El link a la ficha pública sale de data/fichas_publicas_mapa.json (código -> url_produccion).
"""
import json
import os
import re
from urllib.parse import quote

_BASE = os.path.dirname(os.path.abspath(__file__))
RUTA_DATOS = os.path.join(_BASE, 'data', 'venezuela_renace.json')
RUTA_MAPA = os.path.join(_BASE, 'data', 'fichas_publicas_mapa.json')
RUTA_PUBLICOS = os.path.join(_BASE, 'data', 'inmuebles_publicos.json')
DIR_FOTOS_VR = os.path.join(_BASE, 'static', 'venezuela_renace')   # fotos propias por código: <codigo>.jpg

# Nombre de archivo permitido para el campo «foto» del JSON (solo dentro de static/venezuela_renace/).
_FOTO_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*\.(?:jpg|jpeg|png|webp)$', re.I)


def _slug_de_url(url):
    return url.rsplit('/', 1)[-1] if url else ''


def _foto(it, cod, ficha, publicos):
    """Miniatura: 1) campo «foto» del JSON (archivo en static/venezuela_renace/); 2) static/venezuela_renace/<codigo>.jpg;
    3) portada de la ficha pública (misma foto que la ficha). Si no hay, '' (= «Sin foto»)."""
    propia = str(it.get('foto') or '').strip()
    if propia and _FOTO_RE.match(propia) and os.path.isfile(os.path.join(DIR_FOTOS_VR, propia)):
        return '/static/venezuela_renace/' + propia
    for ext in ('jpg', 'jpeg', 'png', 'webp'):
        if cod and os.path.isfile(os.path.join(DIR_FOTOS_VR, f'{cod}.{ext}')):
            return f'/static/venezuela_renace/{cod}.{ext}'
    slug = _slug_de_url(ficha)
    if slug:
        n = 1
        try:
            n = int((publicos.get(slug) or {}).get('portada') or 1)
        except (TypeError, ValueError):
            n = 1
        for cand in (f't_{n:02d}.jpg', f'{n:02d}.jpg', 't_01.jpg', '01.jpg'):
            if os.path.isfile(os.path.join(_BASE, 'static', 'inmuebles', slug, cand)):
                return f'/static/inmuebles/{slug}/{cand}'
    return ''

_cache = {}


def _leer(ruta):
    try:
        mt = os.path.getmtime(ruta)
    except OSError:
        return {}
    hit = _cache.get(ruta)
    if not hit or hit[0] != mt:
        try:
            with open(ruta, encoding='utf-8') as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            d = {}
        _cache[ruta] = (mt, d)
    return _cache[ruta][1]


def _precio(n):
    try:
        return 'US$ ' + f'{int(round(float(n))):,}'.replace(',', '.')
    except (TypeError, ValueError):
        return ''


def _pct(n):
    if n is None or n == '':
        return ''
    if isinstance(n, str):
        return n if '%' in n else n + ' %'
    try:
        f = float(n)
    except (TypeError, ValueError):
        return ''
    return (f'{f:g}'.replace('.', ',')) + ' %'


def _fuente(f):
    f = (f or '').strip().lower()
    return {'rex': 'Rex', 'wasi': 'Wasi'}.get(f, f.capitalize())


# Solo se comparte la ficha pública de For Rent Online en producción: /inmueble/<slug>-<token>.
FICHA_RE = re.compile(r'^https://online\.grupoinmobiliarioforrent\.com/inmueble/[a-z0-9]+(?:-[a-z0-9]+)*$')


def ficha_valida(url):
    return bool(url) and bool(FICHA_RE.match(url))


def titulo_compartir(tipo, zona, precio):
    t = ' '.join(x for x in (tipo or 'Inmueble', 'en', zona) if x) if zona else (tipo or 'Inmueble')
    return f'{t} · {precio}' if precio else t


def cargar(items=None, fichas_db=None):
    """items: filas de la base (vr_store.listar). Si es None, se lee data/venezuela_renace.json (respaldo).
    fichas_db: fichas públicas creadas/modificadas desde el formulario (slug -> datos)."""
    d = _leer(RUTA_DATOS) or {}
    if items is not None:
        d = dict(d, inmuebles=items)
    publicos = {}
    for x in (_leer(RUTA_PUBLICOS) or []) if isinstance(_leer(RUTA_PUBLICOS), list) else []:
        if isinstance(x, dict) and x.get('slug'):
            publicos[x['slug']] = x
    mapa = {}
    for m in (_leer(RUTA_MAPA) or {}).get('fichas') or []:
        if m.get('codigo') and m.get('url_produccion'):
            mapa[str(m['codigo']).strip().upper()] = m['url_produccion']
    for slug, fd in (fichas_db or {}).items():
        if isinstance(fd, dict) and fd.get('slug'):
            publicos.setdefault(slug, fd)
    filas = []
    for n_fila, it in enumerate(d.get('inmuebles') or [], 1):
        cod = str(it.get('codigo') or '').strip()
        ficha = mapa.get(cod.upper(), '')
        if it.get('id') and it.get('ficha_slug'):
            ficha = 'https://online.grupoinmobiliarioforrent.com/inmueble/' + str(it['ficha_slug'])
        elif not ficha and it.get('ficha_slug'):
            ficha = 'https://online.grupoinmobiliarioforrent.com/inmueble/' + str(it['ficha_slug'])
        filas.append({
            'id': it.get('id'),
            'n': n_fila,
            'codigo': cod,
            'fuente': _fuente(it.get('fuente')),
            'tipo': it.get('tipo') or '',
            'zona': it.get('zona') or '',
            'precio': _precio(it.get('precio_usd')),
            'reserva': _pct(it.get('reserva_pct')),
            'captador': it.get('captador') or '',
            'ficha': ficha if ficha_valida(ficha) else '',
            'piso': str(it.get('piso') or '').strip(),
            'm2': str(it.get('m2') or '').strip(),
            'hab': str(it.get('hab') or '').strip(),
            'banos': str(it.get('banos') or '').strip(),
            'puestos': str(it.get('puestos') or '').strip(),
            'archivado_at': it.get('archivado_at') or '',
            'no_encontrado': it.get('en_fuente') is False,
            'nota': it.get('nota') or '',
            'alertas': [str(a) for a in (it.get('alertas') or []) if str(a).strip()],
        })
        f = filas[-1]
        f['foto'] = _foto(it, cod, f['ficha'], publicos)
        if not f['foto'] and it.get('foto_db_id'):
            f['foto'] = f"/inmueble-foto/{int(it['foto_db_id'])}?t=mini"
        f['titulo_compartir'] = titulo_compartir(f['tipo'], f['zona'], f['precio'])
        f['wa'] = ('https://wa.me/?text=' + quote(f"{f['titulo_compartir']}\n{f['ficha']}")) if f['ficha'] else ''
    return {
        'filas': filas,
        'actualizado': d.get('actualizado') or '',
        'origen': d.get('origen_listado') or '',
        'n_reserva': sum(1 for f in filas if f['reserva']),
        'n_ficha': sum(1 for f in filas if f['ficha']),
        'n_foto': sum(1 for f in filas if f.get('foto')),
    }
