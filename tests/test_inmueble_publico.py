"""Página pública /inmueble/<slug>: sin login, sin datos del captador/códigos, con Open Graph y WhatsApp de For Rent."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from test_bandeja import appmod  # noqa: E402
import inmueble_publico as ip  # noqa: E402

DATOS = json.load(open(ip.RUTA_DATOS, encoding='utf-8'))
PROHIBIDAS = ['rex', 'wasi', 'captador', 'agencia', 'remax', 're/max', 'century', 'whatsapp.net']


def _get(slug):
    return appmod.app.test_client().get('/inmueble/' + slug)


def test_hay_inmuebles_y_slugs_limpios():
    assert len(DATOS) >= 20
    vistos = set()
    for i in DATOS:
        s = i['slug']
        assert s not in vistos
        vistos.add(s)
        assert re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', s)
        assert not re.search(r'\d{5,}', s), s        # ningún código numérico (Rex/Wasi) en la URL
        assert 'mf-' not in s and 'caj' not in s
        d = os.path.join(ROOT, 'static', 'inmuebles', s)
        assert os.path.isfile(os.path.join(d, 'og.jpg'))
        for n in range(1, i['fotos'] + 1):
            assert os.path.isfile(os.path.join(d, f'{n:02d}.jpg')) and os.path.isfile(os.path.join(d, f't_{n:02d}.jpg'))


def test_publica_sin_login_con_og_whatsapp_y_cache_publico():
    i = DATOS[0]
    r = _get(i['slug'])
    assert r.status_code == 200
    assert 'no-store' not in r.headers['Cache-Control'] and 'public' in r.headers['Cache-Control']
    assert 'noindex' in r.headers['X-Robots-Tag']
    h = r.get_data(as_text=True)
    assert 'property="og:title"' in h and 'property="og:image"' in h and 'twitter:card' in h
    assert f'/static/inmuebles/{i["slug"]}/og.jpg' in h
    assert re.search(r'og:image" content="https://[^"]+/static/inmuebles/', h) or 'localhost' in h
    assert f'https://wa.me/{ip.WHATSAPP_NUMERO}?text=' in h and ip.WHATSAPP_NUMERO == '584242294196'
    assert h.count('wa.me/') == 2 and not re.search(r'wa\.me/(?!584242294196)', h)
    assert 'US$' in h and 'logo-blanco' in h
    assert 'href="/login"' not in h


def test_no_filtra_datos_internos_en_ninguna_pagina():
    for i in DATOS:
        h = _get(i['slug']).get_data(as_text=True)
        bajo = h.lower()
        assert not re.search(r'[\w.+-]+@[\w-]+\.[\w.]+', h), i['slug']      # correos
        for mala in PROHIBIDAS:
            assert mala not in bajo, (i['slug'], mala)
        assert not re.search(r'(?<!\d)(?:\+?58|0)?4(?:12|14|16|24|26)[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2}(?!\d)', h.replace('584242294196', '')), i['slug']
        assert not re.search(r'rexup|wasi\.co|wasi\.|rex\.|rexhub|realtyexecutives|clasificados', bajo)
        assert not re.search(r'https?://(?!wa\.me|online\.grupoinmobiliarioforrent|localhost)', h.replace('http://localhost', ''))


def test_datos_json_sin_codigos_ni_contacto():
    crudo = open(ip.RUTA_DATOS, encoding='utf-8').read().lower()
    for mala in ['rex', 'wasi', 'captador', 'agencia', '@', 'http', 'tel', 'whatsapp', 'código', 'codigo', 'dirección exacta']:
        assert mala not in crudo, mala
    assert not re.search(r'\d{9,}', crudo)


def test_muestra_solo_lo_que_existe():
    sin_puestos = next(i for i in DATOS if not i.get('puestos'))
    h = _get(sin_puestos['slug']).get_data(as_text=True)
    assert 'Puesto' not in h.split('<h2>')[0]
    sin_hab = next((i for i in DATOS if not i.get('hab')), None)
    if sin_hab:
        assert 'Habitaci' not in _get(sin_hab['slug']).get_data(as_text=True).split('<h2>')[0]


def test_desconocido_o_codigo_da_404_y_no_resuelve_codigos():
    for s in ['no-existe', '3849695823', 'MF-017', 'CAJ007', '10500386', '..%2f..%2fapp.py', 'A' * 300]:
        r = _get(s)
        assert r.status_code in (404,), s
        if s in ('no-existe', '3849695823', 'MF-017', 'CAJ007', '10500386'):
            assert 'noindex' in r.headers['X-Robots-Tag']
    assert 'WhatsApp' in _get('no-existe').get_data(as_text=True)


def test_precio_formato_y_ref():
    assert ip.precio_txt(79800) == 'US$ 79.800'
    assert ip.referencia('apartamento-venta-palo-verde-k3x9q2') == 'FR-K3X9Q2'
