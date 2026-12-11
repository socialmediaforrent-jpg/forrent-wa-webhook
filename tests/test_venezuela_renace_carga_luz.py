"""Carga por lote de Luz (9-dic-2026): 4 inmuebles nuevos + % de reserva de Rex 5300523707, una sola vez."""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tests'))

from test_bandeja import appmod, cliente  # noqa: E402
import vr_store  # noqa: E402

URL = '/inventario/venezuela-renace'
NUEVOS = {
    '10636141': ('10%', 'apartamento-venta-av-lecuna-523ewp'),
    '5299364216': ('10%', 'apartamento-venta-prado-de-maria-wjsn6g'),
    '5022175133': ('10%', 'apartamento-venta-el-paraiso-rj2qdw'),
    '5804881648': ('5%', 'apartamento-venta-la-california-norte-7w45xs'),
}


def test_carga_crea_4_y_actualiza_5300523707_una_sola_vez():
    rows = vr_store.listar(appmod.q)
    cods = [r['codigo'] for r in rows]
    for c in NUEVOS:
        assert cods.count(c) == 1
    r = {x['codigo']: x for x in rows}
    for c, (pct, slug) in NUEVOS.items():
        assert r[c]['reserva'] == pct and r[c]['ficha_slug'] == slug
    assert r['5300523707']['reserva'] == '10%'
    assert '5021111535' not in cods          # sin datos de Rex: no se carga
    antes = len(rows)
    assert vr_store.aplicar_cargas(appmod.q) == {}   # ya aplicada: no repite
    assert len(vr_store.listar(appmod.q)) == antes


def test_menu_muestra_porcentaje_y_etiqueta_interna():
    h = cliente('jose').get(URL).get_data(as_text=True)
    for c in list(NUEVOS) + ['5300523707']:
        assert c in h
    assert 'Etiqueta amarilla' in h and 'Etiqueta verde' in h


def test_fichas_publicas_nuevas_sin_datos_privados():
    c = appmod.app.test_client()
    for cod, (_, slug) in NUEVOS.items():
        r = c.get('/inmueble/' + slug)
        assert r.status_code == 200
        h = r.get_data(as_text=True)
        bajo = h.lower()
        for prohibido in ('rexup', 'wasi', 'mercadolibre', 'etiqueta', 'reserva', 'captador', cod):
            assert prohibido not in bajo, (slug, prohibido)
        digitos = re.sub(r'\D', '', h)
        for tel in ('4123134701', '4262177323', '4142045499', '4241790487', '4140140650'):
            assert tel not in digitos, (slug, tel)
    # fotos de la base no duplicadas en el contador
    h = c.get('/inmueble/apartamento-venta-av-lecuna-523ewp').get_data(as_text=True)
    assert '1 / 9' in h
