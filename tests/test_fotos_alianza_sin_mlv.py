"""Alianza sin Wasi/Rex/MLV (Cristina Paiva, Los Palos Grandes, solo en portales): fotos desde static/inv-fotos/<código interno>."""
import os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from test_inmuebles import appmod  # noqa: E402  (mismo arranque aislado: SQLite local, sin red)

COD = 'CRIS-LPG-ALQ-20261213'


def test_codigo_interno_cumple_formato_de_fotos():
    assert appmod._CODIGO_FOTO.match(COD)


def test_alianza_sin_mlv_sale_con_9_fotos_y_portada_sala():
    it = {'titulo': 'Apartamento en Los Palos Grandes', 'operacion': 'Alquiler', 'tipo': 'Apartamento',
          'zona': 'Los Palos Grandes', 'precio': 'US$ 1.200', 'codigo': COD, 'origen': 'alianza',
          'fuente_codigo': 'interno', 'solo_cliente_directo': True}
    f = appmod._ficha_publica(it)
    assert len(f['fotos']) == 9
    assert f'/static/inv-fotos/{COD}/01.jpg' in f['fotos'][0]['full']
    assert f['codigo'] == COD and f['codigo_ml'] == '' and f['key'] == 'c:' + COD
    assert f['operacion'] == 'Alquiler' and f['precio'] == 'US$ 1.200'
    assert appmod.cod_lbl(it) == 'Código'
