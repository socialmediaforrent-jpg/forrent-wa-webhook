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


def cargar():
    d = _leer(RUTA_DATOS) or {}
    mapa = {}
    for m in (_leer(RUTA_MAPA) or {}).get('fichas') or []:
        if m.get('codigo') and m.get('url_produccion'):
            mapa[str(m['codigo']).strip().upper()] = m['url_produccion']
    filas = []
    for it in d.get('inmuebles') or []:
        cod = str(it.get('codigo') or '').strip()
        filas.append({
            'codigo': cod,
            'fuente': _fuente(it.get('fuente')),
            'tipo': it.get('tipo') or '',
            'zona': it.get('zona') or '',
            'precio': _precio(it.get('precio_usd')),
            'reserva': _pct(it.get('reserva_pct')),
            'captador': it.get('captador') or '',
            'ficha': mapa.get(cod.upper(), '') if ficha_valida(mapa.get(cod.upper(), '')) else '',
            'no_encontrado': it.get('en_fuente') is False,
            'nota': it.get('nota') or '',
            'alertas': [str(a) for a in (it.get('alertas') or []) if str(a).strip()],
        })
        f = filas[-1]
        f['titulo_compartir'] = titulo_compartir(f['tipo'], f['zona'], f['precio'])
        f['wa'] = ('https://wa.me/?text=' + quote(f"{f['titulo_compartir']}\n{f['ficha']}")) if f['ficha'] else ''
    return {
        'filas': filas,
        'actualizado': d.get('actualizado') or '',
        'origen': d.get('origen_listado') or '',
        'n_reserva': sum(1 for f in filas if f['reserva']),
        'n_ficha': sum(1 for f in filas if f['ficha']),
    }
