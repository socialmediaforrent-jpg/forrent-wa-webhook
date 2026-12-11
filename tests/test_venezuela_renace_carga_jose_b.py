"""Carga por lote de José (9-dic-2026 b): Rex 5287121054 Av. Andrés Bello, una sola vez; no reaplica el lote de Luz."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tests'))

from test_bandeja import appmod, cliente  # noqa: E402
import vr_store  # noqa: E402


def test_carga_jose_b_agrega_5287121054_una_vez():
    rows = vr_store.listar(appmod.q)
    r = [x for x in rows if x['codigo'] == '5287121054']
    assert len(r) == 1
    r = r[0]
    assert r['reserva'] == '5% o 10%'
    assert r['m2'] == '78' and r['piso'] == 'Piso 4'
    assert r['captador'] == 'Yeimily Quintero'
    assert 'Etiqueta amarilla' in r['nota']
    assert r['ficha_slug'] == 'apartamento-venta-andres-bello-m2vgs8'
    lotes = [x for x in appmod.q("SELECT detalle FROM vr_log WHERE evento='carga_lote'", fetch=True)]
    assert len(lotes) == 4          # luz_20261209, jose_20261209b, jose_20261209c y jose_20261210a, cada uno una vez
    assert vr_store.aplicar_cargas(appmod.q) == {}


def test_menu_20_filas():
    h = cliente('jose').get('/inventario/venezuela-renace').get_data(as_text=True)
    assert h.count('<details class="vr-item">') == 20
    assert '5287121054' in h
