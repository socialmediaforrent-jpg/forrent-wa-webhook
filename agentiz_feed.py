"""Feed XML de Agentiz Venezuela construido con propiedades de la API de Wasi (solo propias: id_company nuestro).

Función pura (sin red). La caja baja las propiedades de Wasi, genera el XML con `construir_xml` y lo empuja a
/admin/feeds/agentiz; el servidor lo guarda y lo sirve en /feeds/agentiz.xml (con token). Las credenciales de Wasi
nunca viajan al servidor.
Especificación: https://www.agentiz.com/es/partnership/aggregation/ve/xml
Privacidad: NO se incluyen dirección, calle, número, coordenadas, propietario, captador ni el campo «comment» (interno).
"""
from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

CONTACTO = {'empresa': 'For Rent Grupo Inmobiliario C.A.', 'codigo': '58', 'telefono': '4242294196'}
TZ_VE = timezone(timedelta(hours=-4))  # America/Caracas (la hora de Wasi se asume local; no verificado)
MAX_FOTOS = 30

# Tipo de Wasi (id_property_type de nuestra cuenta) → property_type de Agentiz.
TIPO_WASI = {
    1: 'life_housing_house',          # Casa
    2: 'life_housing_apartment',      # Apartamento
    3: 'business_buildings_retail',   # Local
    4: 'business_buildings_office',   # Oficina
    5: 'business_land_na',            # Terreno (industrial si el título lo dice)
    21: 'life_housing_penthouse',     # Penthouse
    23: 'business_buildings_industrial',  # Galpón
}
RESIDENCIAL = {'life_housing_house', 'life_housing_apartment', 'life_housing_penthouse'}
# Municipio de Wasi → región (area_1). El resto de las zonas fuera de Caracas se resuelven por ciudad.
DISTRITO_CAPITAL = {'libertador'}

_RE_URL = re.compile(r'(?i)\b(?:https?://|www\.)\S+')
_RE_MAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
_RE_TEL = re.compile(r'(?<!\d)(?:\+?58[\s.-]?)?\(?0?4\d{2}\)?[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2}(?!\d)')
_RE_CTRL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')


def texto_plano(h, limite=5000):
    """HTML de Wasi → texto sin etiquetas, enlaces, correos ni teléfonos."""
    s = str(h or '')
    s = re.sub(r'(?i)<\s*br\s*/?>|</\s*(p|div|li|h\d)\s*>', '\n', s)
    s = re.sub(r'(?s)<[^>]+>', ' ', s)
    s = html.unescape(s)
    s = _RE_URL.sub('', s)
    s = _RE_MAIL.sub('', s)
    s = _RE_TEL.sub('', s)
    s = _RE_CTRL.sub('', s)
    s = re.sub(r'[ \t\u00a0]+', ' ', s)
    s = re.sub(r' *\n *', '\n', s)
    s = re.sub(r'\n{3,}', '\n\n', s).strip()
    return s[:limite]


def _num(v):
    try:
        f = float(str(v).replace(',', '.'))
        return f if f == f else 0.0
    except (TypeError, ValueError):
        return 0.0


def _fecha(v, defecto=None):
    s = str(v or '').strip()
    if not s or s.startswith('0000'):
        return defecto
    try:
        d = datetime.strptime(s[:19], '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return defecto
    return d.replace(tzinfo=TZ_VE).isoformat(timespec='seconds')


def es_vigente(p):
    """Propiedad nuestra, Disponible y activa en la página (no vendida/alquilada ni inactiva)."""
    return (str(p.get('availability_label') or '') == 'Available'
            and str(p.get('status_on_page_label') or '') in ('Active', 'Outstanding'))


def fotos(p):
    out, vistos = [], set()
    for g in p.get('galleries') or []:
        if not isinstance(g, dict):
            continue
        for k in sorted((k for k in g if str(k).isdigit()), key=int):
            im = g[k]
            u = (im.get('url_big') or im.get('url') or '') if isinstance(im, dict) else ''
            if u.startswith('https://') and u not in vistos:
                vistos.add(u)
                out.append(u)
    return out[:MAX_FOTOS]


def _x(v):
    return escape(_RE_CTRL.sub('', str(v if v is not None else '')))


def _tipo(p):
    t = TIPO_WASI.get(int(p.get('id_property_type') or 0), 'business_other_na')
    if t == 'business_land_na' and 'industrial' in str(p.get('title') or '').lower():
        t = 'business_land_industrial'
    return t


def _zona_geo(p):
    mun = str(p.get('location_label') or '').strip()
    ciudad = str(p.get('city_label') or '').strip() or 'Caracas'
    zona = str(p.get('zone_label') or '').strip()
    if mun.lower() in DISTRITO_CAPITAL:
        area1 = 'Distrito Capital'
    else:
        area1 = 'Miranda'
    return area1, mun, ciudad, zona


def _descripcion(p, tipo_txt):
    d = texto_plano(p.get('observations'))
    if len(d) >= 40:
        return d
    # Sin descripción útil en Wasi: texto neutro con datos de la ficha (sin dirección).
    op = 'venta' if p.get('for_sale') in (True, 'true', 1, '1') else 'alquiler'
    zona = str(p.get('zone_label') or '').strip()
    m2 = _num(p.get('built_area')) or _num(p.get('area')) or _num(p.get('private_area'))
    partes = [f"{tipo_txt} en {op}" + (f" en {zona}" if zona else '') + '.']
    if m2:
        partes.append(f"Área: {m2:g} m².")
    if _num(p.get('bedrooms')):
        partes.append(f"{int(_num(p['bedrooms']))} habitaciones.")
    if _num(p.get('bathrooms')):
        partes.append(f"{int(_num(p['bathrooms']))} baños.")
    if _num(p.get('garages')):
        partes.append(f"{int(_num(p['garages']))} puestos de estacionamiento.")
    partes.append('Más información y visitas con For Rent Grupo Inmobiliario.')
    return ' '.join(partes)


TIPO_TXT = {'life_housing_house': 'Casa', 'life_housing_apartment': 'Apartamento', 'life_housing_penthouse': 'Penthouse',
            'business_buildings_retail': 'Local comercial', 'business_buildings_office': 'Oficina',
            'business_buildings_industrial': 'Galpón', 'business_land_industrial': 'Terreno industrial',
            'business_land_na': 'Terreno'}


def anuncio(p):
    """Devuelve (lineas_xml, aviso) para una propiedad de Wasi; None si no se puede publicar (sin precio)."""
    venta = p.get('for_sale') in (True, 'true', 1, '1')
    precio = int(_num(p.get('sale_price') if venta else p.get('rent_price')))
    if precio <= 0:
        return None
    if str(p.get('iso_currency') or 'USD').upper() != 'USD':
        return None
    t = _tipo(p)
    area1, mun, ciudad, zona = _zona_geo(p)
    ahora = datetime.now(TZ_VE).isoformat(timespec='seconds')
    creado = _fecha(p.get('created_at'), ahora)
    actualizado = _fecha(p.get('updated_at'), creado)
    out = ['<ad>', f"<deal_type>{'sale' if venta else 'rent'}</deal_type>", f'<property_type>{t}</property_type>',
           f"<external_id>WASI-{int(p['id_property'])}</external_id>"]
    if p.get('link', '').startswith('https://'):
        out.append(f"<info_link>{_x(p['link'])}</info_link>")
    out += ['<geo>', f'<area_1>{_x(area1)}</area_1>']
    if mun:
        out.append(f'<area_2>{_x(mun)}</area_2>')
    out.append(f'<locality>{_x(ciudad)}</locality>')
    if zona:
        out.append(f'<sublocality_2>{_x(zona)}</sublocality_2>')
    out += ['</geo>', '<date>', f'<creation>{creado}</creation>', f'<updated>{actualizado}</updated>', '</date>', '<desc>']
    inter = []
    if t in RESIDENCIAL:
        hab, ban = int(_num(p.get('bedrooms'))), int(_num(p.get('bathrooms')))
        if hab > 0:
            inter.append(f'<bedrooms>{min(hab, 25)}</bedrooms>')
        if ban > 0:
            inter.append(f'<bathrooms>{min(ban, 5)}</bathrooms>')
    m2 = _num(p.get('built_area')) or _num(p.get('private_area'))
    if t.startswith('business_land'):
        m2 = 0
    elif not m2:
        m2 = _num(p.get('area'))
    if m2 > 0:
        inter.append(f'<size_s_total_metric>{m2:.2f}</size_s_total_metric>')
    piso = int(_num(p.get('floor')))
    if t in RESIDENCIAL and 0 < piso <= 15:
        inter.append(f'<floor>{piso}</floor>')
    if inter:
        out += ['<interior>', *inter, '</interior>']
    lote = _num(p.get('area')) if t.startswith('business_land') else 0
    if lote > 0:
        out += ['<lot>', f'<size_s_metric>{lote:.0f}</size_s_metric>', '</lot>']
    titulo = texto_plano(p.get('title'), 100) or TIPO_TXT.get(t, 'Inmueble')
    out += ['<annex>', f'<header><es>{_x(titulo[:100])}</es></header>',
            f"<text><es>{_x(_descripcion(p, TIPO_TXT.get(t, 'Inmueble'))[:5000])}</es></text>", '</annex>', '</desc>',
            '<deal>', '<currency>USD</currency>', '<price>']
    out.append(f'<sale><sum_total>{precio}</sum_total></sale>' if venta else f'<rental><per_month>{precio}</per_month></rental>')
    out += ['</price>', '</deal>', '<media>']
    out += [f'<image>{_x(u)}</image>' for u in fotos(p)]
    out += ['</media>', '</ad>']
    return out


def construir_xml(props, contacto=None, ahora=None):
    """XML completo. `props` = lista de propiedades de la API de Wasi (property/search, solo nuestra compañía).
    Devuelve (xml, resumen) con resumen = {'incluidos': [ids], 'omitidos': [(id, motivo)]}."""
    c = {**CONTACTO, **(contacto or {})}
    ahora = ahora or datetime.now(TZ_VE).isoformat(timespec='seconds')
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<root>', f'<date-generated>{ahora}</date-generated>', '<contacts>',
           f"<name_company>{_x(c['empresa'])}</name_company>", f"<phone_code>{_x(c['codigo'])}</phone_code>",
           f"<phone_number>{_x(c['telefono'])}</phone_number>", '</contacts>']
    inc, omit = [], []
    for p in sorted(props, key=lambda p: int(p['id_property'])):
        pid = int(p['id_property'])
        if not es_vigente(p):
            omit.append((pid, f"no vigente ({p.get('availability_label')}/{p.get('status_on_page_label')})"))
            continue
        a = anuncio(p)
        if not a:
            omit.append((pid, 'sin precio USD'))
            continue
        out += a
        inc.append(pid)
    out.append('</root>')
    return '\n'.join(out) + '\n', {'incluidos': inc, 'omitidos': omit}


def validar_xml(xml):
    """Chequeos locales: XML bien formado y obligatorios del esquema de Agentiz. Devuelve lista de errores ([] = ok)."""
    errs = []
    try:
        root = ET.fromstring(xml.encode('utf-8'))
    except ET.ParseError as e:
        return [f'XML mal formado: {e}']
    if root.tag != 'root':
        errs.append('raíz distinta de <root>')
    for t in ('date-generated', 'contacts'):
        if root.find(t) is None:
            errs.append(f'falta <{t}>')
    ids = set()
    for i, ad in enumerate(root.findall('ad'), 1):
        for t in ('deal_type', 'property_type', 'external_id', 'geo', 'date', 'deal'):
            if ad.find(t) is None:
                errs.append(f'ad {i}: falta <{t}>')
        if (ad.findtext('deal_type') or '') not in ('sale', 'rent'):
            errs.append(f'ad {i}: deal_type inválido')
        ex = ad.findtext('external_id') or ''
        if ex in ids or len(ex) > 45:
            errs.append(f'ad {i}: external_id repetido o largo')
        ids.add(ex)
        if ad.find('date/creation') is None or ad.find('date/updated') is None:
            errs.append(f'ad {i}: faltan fechas')
        if not (ad.findtext('geo/area_1') or ad.findtext('geo/locality')):
            errs.append(f'ad {i}: sin ubicación')
        if (ad.findtext('deal/price/sale/sum_total') or ad.findtext('deal/price/rental/per_month')) in (None, '', '0'):
            errs.append(f'ad {i}: sin precio')
        if len(ad.findtext('desc/annex/header/es') or '') > 100:
            errs.append(f'ad {i}: título >100')
        for bad in ('lat', 'lng', 'street', 'number'):
            if ad.find(f'geo/{bad}') is not None:
                errs.append(f'ad {i}: dirección exacta presente (<{bad}>)')
        txt = ad.findtext('desc/annex/text/es') or ''
        if re.search(r'<[a-zA-Z/][^>]*>', txt):
            errs.append(f'ad {i}: HTML en descripción')
        if not ad.findall('media/image'):
            errs.append(f'ad {i}: sin fotos')
    return errs
