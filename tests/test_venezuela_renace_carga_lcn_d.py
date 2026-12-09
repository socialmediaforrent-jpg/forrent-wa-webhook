"""Lote jose_20261209d: La California Norte US$83.000 de WhatsApp (José, 9-dic-2026 5:46 PM)."""
import hashlib
import re

from test_bandeja import appmod
import vr_store


def test_lcn_whatsapp_cargado_una_vez_sin_pisar_otros_lcn():
    rows = vr_store.listar(appmod.q)
    assert len(rows) == 20
    nuevos = [r for r in rows if r['codigo'] == 'WA-LCN-20261209']
    assert len(nuevos) == 1
    r = nuevos[0]
    assert r['precio_usd'] == '83000' and r['m2'] == '66'
    assert (r['puestos'] or '') == '' and (r['piso'] or '') == '' and (r['reserva'] or '') == ''
    assert r['ficha_slug'] == 'apartamento-venta-la-california-norte-aqwu39'
    assert len(vr_store.fotos(appmod.q, r['id'])) == 12
    otros = {x['codigo']: x['ficha_slug'] for x in rows if x['codigo'] in ('5804881648', '4292412315')}
    assert otros['5804881648'] == 'apartamento-venta-la-california-norte-7w45xs'
    assert otros['4292412315'] != r['ficha_slug']
    assert vr_store.aplicar_cargas(appmod.q) == {}


def test_ficha_publica_lcn_sin_datos_internos():
    c = appmod.app.test_client()
    r = c.get('/inmueble/apartamento-venta-la-california-norte-aqwu39')
    assert r.status_code == 200
    h = r.get_data(as_text=True)
    assert '1 / 12' in h
    low = h.lower()
    for w in ('wasi', 'rex', 'etiqueta', 'reserva', 'gustavo', 'zurita', 'lorwin', '580435858', 'wa-lcn'):
        assert w not in low, w
