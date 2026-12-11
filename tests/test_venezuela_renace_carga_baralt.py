"""Lote jose_20261209c: dúplex Av. Baralt Wasi 10637339 (José, 9-dic-2026 5:36 PM)."""
import re

from test_bandeja import appmod
import vr_store


def test_baralt_cargado_una_vez_con_14_fotos_y_ficha():
    rows = [r for r in vr_store.listar(appmod.q) if r['codigo'] == '10637339']
    assert len(rows) == 1
    r = rows[0]
    assert r['precio_usd'] == '95000' and r['m2'] == '137' and r['piso'] == 'Piso 8'
    assert (r['reserva'] or '') == ''
    assert 'Carmen (CFM), +58 414-1337877' in r['nota']
    assert len(vr_store.fotos(appmod.q, r['id'])) == 14
    assert r['ficha_slug'] == 'apartamento-duplex-venta-av-baralt-j6w9qg'
    assert vr_store.aplicar_cargas(appmod.q) == {}


def test_ficha_publica_baralt_sin_datos_internos():
    c = appmod.app.test_client()
    r = c.get('/inmueble/apartamento-duplex-venta-av-baralt-j6w9qg')
    assert r.status_code == 200
    h = r.get_data(as_text=True)
    assert '1 / 14' in h
    low = h.lower()
    for w in ('wasi', 'rex', 'etiqueta', 'reserva', 'carmen', 'cfm', 'richard', 'parra', '10637339'):
        assert w not in low, w
    assert '4141337877' not in re.sub(r'\D', '', h)
