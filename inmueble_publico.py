# -*- coding: utf-8 -*-
"""Páginas públicas de inmuebles (/inmueble/<slug>): se comparten con clientes por WhatsApp.

Reglas de privacidad: los datos viven en data/inmuebles_publicos.json y NO incluyen captador, agencia,
teléfonos, correos, códigos Rex/Wasi, dirección exacta ni notas internas. El slug es descriptivo + un
token aleatorio; nunca contiene un código de Rex/Wasi. Las fotos están en static/inmuebles/<slug>/ (propias,
sin enlazar a Rex/Wasi).
"""
import json
import os
import re
from urllib.parse import quote

_BASE = os.path.dirname(os.path.abspath(__file__))
RUTA_DATOS = os.path.join(_BASE, 'data', 'inmuebles_publicos.json')
# Número de For Rent que atiende Mónica (GHL). Nunca el de un asesor.
WHATSAPP_NUMERO = '584242294196'
SLUG_RE = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')

_cache = {'mtime': None, 'items': {}}


def _cargar():
    try:
        mt = os.path.getmtime(RUTA_DATOS)
    except OSError:
        return {}
    if _cache['mtime'] != mt:
        try:
            with open(RUTA_DATOS, encoding='utf-8') as fh:
                lista = json.load(fh)
        except (OSError, ValueError):
            lista = []
        _cache['items'] = {i['slug']: i for i in lista if i.get('slug')}
        _cache['mtime'] = mt
    return _cache['items']


def buscar(slug):
    if not slug or len(slug) > 120 or not SLUG_RE.match(slug):
        return None
    return _cargar().get(slug)


def todos():
    return list(_cargar().values())


def precio_txt(n):
    try:
        return 'US$ ' + f'{int(n):,}'.replace(',', '.')
    except (TypeError, ValueError):
        return ''


def referencia(slug):
    return 'FR-' + slug.rsplit('-', 1)[-1].upper()


def preparar(item, base_url):
    """Todo lo que la plantilla necesita: textos, URLs absolutas, enlace de WhatsApp."""
    slug = item['slug']
    n = int(item.get('fotos') or 0)
    carpeta = f'/static/inmuebles/{slug}'
    # Fichas creadas desde Venezuela Renace guardan sus fotos en la base y anotan «fotos» = cantidad de fotos de la base,
    # sin carpeta en static/inmuebles/<slug>/: no contar esas como fotos del repo (si no, salen duplicadas).
    if n and item.get('fotos_db') and not os.path.isdir(os.path.join(_BASE, 'static', 'inmuebles', slug)):
        n = 0
    fotos = [{'grande': f'{carpeta}/{i:02d}.jpg', 'mini': f'{carpeta}/t_{i:02d}.jpg'} for i in range(1, n + 1)]
    # Fotos guardadas en la base (subidas desde Venezuela Renace): van después de las del repo; si no hay del repo, son todas.
    fotos_db = [int(x) for x in (item.get('fotos_db') or [])]
    fotos += [{'grande': f'/inmueble-foto/{fid}', 'mini': f'/inmueble-foto/{fid}?t=mini'} for fid in fotos_db]
    og_imagen = f'{base_url}{carpeta}/og.jpg'
    if n == 0 and fotos_db:
        og_imagen = f'{base_url}/inmueble-foto/{fotos_db[0]}?t=og'
    tipo = item.get('tipo') or 'Inmueble'
    op = (item.get('operacion') or 'Venta').lower()
    zona = item.get('zona') or ''
    precio = precio_txt(item.get('precio'))
    titulo = f'{tipo} en {op} en {zona}'
    datos, hechos, extras = [], [], list(item.get('extras') or [])
    if item.get('hab'):
        datos.append(f"{item['hab']} hab.")
        hechos.append((str(item['hab']), 'Habitaciones' if str(item['hab']) != '1' else 'Habitación'))
    b = str(item.get('banos') or '').strip()
    m = re.match(r'^(\d+)\s*\+\s*(.+)$', b)
    if m:
        b, extras = m.group(1), [f'Además: {m.group(2)}'] + extras
    if b.isdigit():
        datos.append(f"{b} {'baño' if b == '1' else 'baños'}")
        hechos.append((b, 'Baño' if b == '1' else 'Baños'))
    if item.get('m2'):
        datos.append(f"{item['m2']} m²")
        hechos.append((str(item['m2']), 'm²'))
    if item.get('puestos'):
        hechos.append((str(item['puestos']), 'Puesto' if int(item['puestos']) == 1 else 'Puestos'))
    og_desc = ' · '.join(([precio] if precio else []) + datos)
    ref = referencia(slug)
    msg = f'Hola, me interesa el inmueble «{titulo}» (ref. {ref}) que vi en For Rent. ¿Sigue disponible?'
    return {
        'i': item, 'hechos': hechos, 'extras': extras, 'slug': slug, 'ref': ref, 'titulo': titulo, 'precio': precio, 'fotos': fotos,
        'og_titulo': f'{titulo} · {precio}' if precio else titulo,
        'og_desc': og_desc,
        'url': f'{base_url}/inmueble/{slug}',
        'og_imagen': og_imagen,
        'parrafos': [p.strip() for p in (item.get('descripcion') or '').split('\n') if p.strip()],
        'wa': f'https://wa.me/{WHATSAPP_NUMERO}?text={quote(msg)}',
    }


def wa_general():
    return f'https://wa.me/{WHATSAPP_NUMERO}?text=' + quote('Hola, quiero información sobre inmuebles de For Rent.')
