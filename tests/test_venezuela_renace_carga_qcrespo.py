"""Lote jose_20261210a: Wasi 10608942 apartamento Quinta Crespo (aprobado por José, 10-dic-2026)."""
import re

from test_bandeja import appmod, cliente
import vr_store

SLUG = 'apartamento-venta-quinta-crespo-24cqts'


def test_quinta_crespo_cargado_una_vez_con_fotos_y_ficha():
    rows = vr_store.listar(appmod.q)
    assert len(rows) == 20
    assert len({r['codigo'] for r in rows}) == 20
    r = [x for x in rows if x['codigo'] == '10608942']
    assert len(r) == 1
    r = r[0]
    assert r['precio_usd'] == '75000' and r['m2'] == '63,33' and r['hab'] == '2' and r['banos'] == '1' and r['puestos'] == '0'
    assert (r['reserva'] or '') == '' and (r['captador'] or '') == ''
    assert 'Yelitza Palma' in r['nota'] and 'por confirmar' in r['nota']
    assert r['ficha_slug'] == SLUG
    assert len(vr_store.fotos(appmod.q, r['id'])) == 11
    assert vr_store.aplicar_cargas(appmod.q) == {}


def test_ficha_publica_quinta_crespo_sin_datos_internos():
    h = appmod.app.test_client().get('/inmueble/' + SLUG).get_data(as_text=True)
    low = h.lower()
    for w in ('yelitza', 'palma', 'remax', 're/max', 'vip.remax', 'reserva', '10608942'):
        assert w not in low, w
    d = re.sub(r'\D', '', h)
    assert '4241381241' not in d and '2129942623' not in d


def test_menu_lista_quinta_crespo_para_jose():
    h = cliente('jose').get('/inventario/venezuela-renace').get_data(as_text=True)
    assert h.count('<details class="vr-item">') == 20
    assert '10608942' in h
