"""Feed XML en formato Trovit para Bienes Online, construido con propiedades de la API de Wasi (solo propias).

Función pura (sin red). La caja baja las propiedades de Wasi, filtra los códigos permitidos, genera el XML con
`construir_xml` y lo empuja a /admin/feeds/trovit; el servidor lo guarda y lo sirve en /feeds/bienesonline-trovit.xml.
Las credenciales de Wasi nunca viajan al servidor. Estructura calcada de la que publica Wasi en /xml-trovit.htm.
Privacidad: NO se incluyen dirección, calle, número, coordenadas, código postal, propietario, captador ni el campo
«comment» (interno). Contacto fijo de la empresa en cada anuncio (nunca los teléfonos/correos de las captadoras).
Sin enlaces ni códigos de Mercado Libre (MLV) en ningún campo.
"""
from __future__ import annotations

import re
from datetime import datetime
from xml.etree import ElementTree as ET

from agentiz_feed import (TZ_VE, _descripcion, _num, _zona_geo, _RE_CTRL, es_vigente, fotos, texto_plano)

CONTACTO = {
    'nombre': 'For Rent Grupo Inmobiliario C.A.',
    'email': 'socialmediaforrent@gmail.com',   # correo de la cuenta (confirmar con José si debe ser otro)
    'telefono': '584242294196',                # WhatsApp de la empresa (+58 4242294196, Mónica)
}
MAX_FOTOS = 20

TIPO_WASI = {1: 'Casa', 2: 'Apartamento', 3: 'Local', 4: 'Oficina', 5: 'Lote', 21: 'Penthouse', 23: 'Galpón'}
TIPO_TXT = {1: 'Casa', 2: 'Apartamento', 3: 'Local comercial', 4: 'Oficina', 5: 'Terreno', 21: 'Penthouse', 23: 'Galpón'}
TIPOS_ANUNCIO = {'For Sale', 'For Rent'}
RESIDENCIAL = {1, 2, 21}
ETIQUETAS_PROHIBIDAS = ('address', 'latitude', 'longitude')
_RE_ML = re.compile(r'(?i)\bMLV[-\s]?\d+\b|mercado\s?libre|mercadolibre')
_RE_TEL_VE = re.compile(r'(?<!\d)(?:\+?58)?0?4(?:12|14|16|24|26)\d{7}(?!\d)')


def _limpio(s):
    """Texto sin referencias a Mercado Libre/MLV (ya viene sin URLs, correos ni teléfonos de texto_plano)."""
    s = _RE_ML.sub('', str(s or ''))
    return re.sub(r'[ \t]{2,}', ' ', s).strip()


def _cd(v):
    """CDATA seguro (un ']]>' dentro del valor se parte)."""
    s = _RE_CTRL.sub('', str(v if v is not None else '')).replace(']]>', ']]]]><![CDATA[>')
    return f'<![CDATA[{s}]]>'


def _t(tag, v, attrs=''):
    return f'<{tag}{attrs}>{_cd(v)}</{tag}>'


def anuncio(p, c, ahora):
    """Líneas XML de un <ad>; None si no se puede publicar (sin precio USD o sin enlace)."""
    venta = p.get('for_sale') in (True, 'true', 1, '1')
    precio = int(_num(p.get('sale_price') if venta else p.get('rent_price')))
    if precio <= 0 or str(p.get('iso_currency') or 'USD').upper() != 'USD':
        return None
    url = str(p.get('link') or '')
    if not url.startswith('https://') or _RE_ML.search(url):
        return None
    tid = int(p.get('id_property_type') or 0)
    tipo = TIPO_WASI.get(tid, 'Inmueble')
    if tid == 5 and 'industrial' in str(p.get('title') or '').lower():
        tipo = 'Lote'
    _area1, mun, ciudad, zona = _zona_geo(p)
    region = 'Distrito Capital' if _area1 == 'Distrito Capital' else 'Miranda'
    titulo = _limpio(texto_plano(p.get('title'), 100)) or f"{TIPO_TXT.get(tid, 'Inmueble')} en {'venta' if venta else 'alquiler'}"
    contenido = _limpio(_descripcion(p, TIPO_TXT.get(tid, 'Inmueble')))[:5000]
    if len(contenido) < 30:
        contenido = f"{titulo}. Más información y visitas con {c['nombre']}."
    pid = int(p['id_property'])
    fecha = ahora
    try:
        fecha = datetime.strptime(str(p.get('updated_at') or '')[:10], '%Y-%m-%d').strftime('%d/%m/%Y')
    except ValueError:
        pass
    out = ['<ad>', _t('id', pid), _t('premium', 'no'), _t('url', url), _t('title', titulo[:100]),
           _t('type', 'For Sale' if venta else 'For Rent'), _t('content', contenido),
           _t('price', precio, ' currency="USD"'), _t('property_type', tipo)]
    if zona:
        out += [_t('neighborhood', zona), _t('city_area', zona)]
    out += [_t('city', ciudad), _t('region', region), _t('agency', c['nombre']), _t('mls_database', pid)]
    m2 = _num(p.get('built_area')) or _num(p.get('private_area')) or _num(p.get('area'))
    if m2 > 0:
        out.append(_t('floor_area', f'{m2:g}', " unit='meters'"))
    lote = _num(p.get('area'))
    if lote > 0:
        out.append(_t('plot_area', f'{lote:g}', " unit='meters'"))
    hab, ban, est = int(_num(p.get('bedrooms'))), int(_num(p.get('bathrooms'))), int(_num(p.get('garages')))
    if tid in RESIDENCIAL and hab > 0:
        out.append(_t('rooms', min(hab, 25)))
    if ban > 0:
        out.append(_t('bathrooms', min(ban, 25)))
    if est > 0:
        out.append(_t('parking', min(est, 25)))
    out += [_t('condition', 'Usado'), '<pictures>']
    out += [f'<picture>{_t("picture_url", u)}</picture>' for u in fotos(p)[:MAX_FOTOS]]
    out += ['</pictures>', _t('date', fecha), _t('contact_name', c['nombre']), _t('contact_email', c['email']),
            _t('contact_telephone', c['telefono']), '</ad>']
    return out


def construir_xml(props, contacto=None, ahora=None):
    """XML completo. `props` = propiedades de la API de Wasi ya filtradas a los códigos permitidos.
    Devuelve (xml, resumen) con resumen = {'incluidos': [ids], 'omitidos': [(id, motivo)]}."""
    c = {**CONTACTO, **(contacto or {})}
    ahora = ahora or datetime.now(TZ_VE).strftime('%d/%m/%Y')
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<trovit>']
    inc, omit = [], []
    for p in sorted(props, key=lambda p: int(p['id_property'])):
        pid = int(p['id_property'])
        if not es_vigente(p):
            omit.append((pid, f"no vigente ({p.get('availability_label')}/{p.get('status_on_page_label')})"))
            continue
        a = anuncio(p, c, ahora)
        if not a:
            omit.append((pid, 'sin precio USD o sin enlace'))
            continue
        out += a
        inc.append(pid)
    out.append('</trovit>')
    return '\n'.join(out) + '\n', {'incluidos': inc, 'omitidos': omit}


def validar_xml(xml, contacto=None):
    """Chequeos locales: XML bien formado, obligatorios de Trovit y reglas de privacidad. Devuelve lista de errores."""
    c = {**CONTACTO, **(contacto or {})}
    errs = []
    try:
        root = ET.fromstring(xml.encode('utf-8'))
    except ET.ParseError as e:
        return [f'XML mal formado: {e}']
    if root.tag != 'trovit':
        return [f'raíz «{root.tag}», se esperaba «trovit»']
    vistos = set()
    for ad in root.findall('ad'):
        i = (ad.findtext('id') or '').strip()
        n = f'ad {i or "?"}'
        if not i.isdigit() or i in vistos:
            errs.append(f'{n}: id vacío, no numérico o repetido')
        vistos.add(i)
        for tag in ('url', 'title', 'type', 'content', 'price', 'property_type', 'city', 'region'):
            if not (ad.findtext(tag) or '').strip():
                errs.append(f'{n}: falta {tag}')
        if not (ad.findtext('url') or '').startswith('https://'):
            errs.append(f'{n}: url no https')
        if (ad.findtext('type') or '') not in TIPOS_ANUNCIO:
            errs.append(f'{n}: type «{ad.findtext("type")}» fuera de {sorted(TIPOS_ANUNCIO)}')
        if len((ad.findtext('content') or '').strip()) < 30:
            errs.append(f'{n}: content < 30 caracteres')
        pr = ad.find('price')
        if pr is None or not (pr.text or '').strip().isdigit() or int(pr.text) <= 0:
            errs.append(f'{n}: precio inválido')
        if not ad.findall('pictures/picture/picture_url'):
            errs.append(f'{n}: sin fotos')
        if (ad.findtext('contact_telephone') or '') != c['telefono']:
            errs.append(f'{n}: teléfono de contacto distinto al de la empresa')
        if (ad.findtext('contact_email') or '') != c['email']:
            errs.append(f'{n}: correo de contacto distinto al de la cuenta')
        for tag in ETIQUETAS_PROHIBIDAS:
            if ad.find(tag) is not None:
                errs.append(f'{n}: lleva «{tag}» (privacidad)')
        pc = ad.find('postcode')
        if pc is not None and (pc.text or '').strip():
            errs.append(f'{n}: lleva postcode')
        # Teléfonos personales / ML en los textos libres (el contacto de la empresa solo va en contact_telephone).
        libres = ' '.join((ad.findtext(t) or '') for t in ('title', 'content', 'neighborhood', 'city_area'))
        if _RE_ML.search(libres) or _RE_ML.search(' '.join(u.text or '' for u in ad.iter('picture_url'))):
            errs.append(f'{n}: referencia a Mercado Libre/MLV')
        if _RE_TEL_VE.search(libres):
            errs.append(f'{n}: teléfono en el texto')
        if re.search(r'[\w.+-]+@[\w-]+\.', libres):
            errs.append(f'{n}: correo en el texto')
    if not vistos:
        errs.append('sin anuncios')
    return errs
