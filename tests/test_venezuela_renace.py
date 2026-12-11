import re
"""Submenú Inventario › Venezuela Renace: solo lectura, mismos permisos que Inmuebles, datos de un JSON editable."""
import hashlib
import json
import pytest
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from test_bandeja import appmod  # noqa: E402
import venezuela_renace as vr  # noqa: E402

URL = '/inventario/venezuela-renace'


@pytest.fixture
def inv_pw(monkeypatch):
    monkeypatch.setenv('INVENTARIO_PASSWORD_SHA256', hashlib.sha256(b'clave-inv').hexdigest())
    monkeypatch.delenv('INVENTARIO_PASSWORD', raising=False)
    yield


def cliente(slug=None):
    c = appmod.app.test_client()
    if slug:
        with c.session_transaction() as s:
            s['uid'] = slug
    return c


def test_sin_login_redirige_al_login():
    r = cliente().get(URL)
    assert r.status_code == 302 and '/login' in r.headers['Location']


def test_vacio_listo_para_cargar_y_pestana_en_inventario(inv_pw):
    for slug in ('jose', 'inventario', 'mercadeo', 'herlinda', 'ana'):
        r = cliente(slug).get(URL)
        assert r.status_code == 200, slug
        h = r.get_data(as_text=True)
        assert 'Venezuela Renace' in h
    h = cliente('jose').get('/inventario').get_data(as_text=True)
    assert 'href="/inventario/venezuela-renace"' in h


def test_lista_datos_ficha_publica_y_captador_solo_roles_autorizados(tmp_path, monkeypatch, inv_pw):
    datos = {'inmuebles': [
        {'codigo': '3849695823', 'fuente': 'rex', 'tipo': 'Apartamento', 'zona': 'Miravila', 'precio_usd': 80000, 'reserva_pct': 30, 'captador': 'Captador Uno'},
        {'codigo': 'XX-1', 'fuente': 'wasi', 'tipo': 'Casa', 'zona': 'Z', 'precio_usd': None, 'reserva_pct': None, 'en_fuente': False},
    ]}
    import vr_store
    monkeypatch.setattr(vr_store, 'con_fotos', lambda q, its: its)
    monkeypatch.setattr(vr_store, 'listar', lambda q, archivados=False: [] if archivados else [dict(i) for i in datos['inmuebles']])
    h = cliente('jose').get(URL).get_data(as_text=True)
    assert '3849695823' in h and 'US$ 80.000' in h and '30 %' in h
    assert 'https://online.grupoinmobiliarioforrent.com/inmueble/apartamento-venta-miravila-ma2z7t' in h
    assert 'No aparece en Wasi' in h and 'Ficha pública pendiente' in h
    assert 'Captador Uno' in h                      # admin ve captador
    h2 = cliente('herlinda').get(URL).get_data(as_text=True)
    assert 'Captador Uno' not in h2                 # asesora no lo ve, igual que en Inmuebles
    h3 = cliente('inventario').get(URL).get_data(as_text=True)
    assert 'Captador Uno' in h3


def test_filas_contraidas_numeradas_con_foto(tmp_path, monkeypatch, inv_pw):
    h = cliente('jose').get(URL).get_data(as_text=True)
    assert h.count('<details class="vr-item">') == 20       # 13 iniciales + 4 de la carga de Luz (9-dic) + 1 de José (9-dic b) + 1 dúplex Av. Baralt (9-dic c) + 1 Quinta Crespo (10-dic a)
    assert '<details class="vr-item" open' not in h          # todas contraídas
    nums = re.findall(r'<span class="vr-num">(\d+)</span>', h)
    assert nums == [str(i) for i in range(1, 21)]
    assert h.count('class="vr-thumb"') + h.count('vr-thumb vr-nofoto') == 20
    assert h.count('Sin foto') == 0                            # los 20 tienen foto (portada de su ficha pública)
    assert h.count('Ficha pública pendiente') == 0
    assert '/static/inmuebles/apartamento-venta-la-california-norte-6sc699/t_01.jpg' in h


def test_datos_inventario_8dic(inv_pw):
    d = {f['codigo']: f for f in vr.cargar()['filas']}
    esperado = {'324255': 'US$ 75.000', '5300523707': 'US$ 89.000', '4818374921': 'US$ 75.000',
                'LU030': 'US$ 98.000', '2998172728': 'US$ 65.000'}
    for cod, precio in esperado.items():
        assert d[cod]['precio'] == precio, cod
        assert d[cod]['ficha'] and d[cod]['foto'], cod
    assert not any('caída' in a.lower() for a in d['4818374921']['alertas'])
    h = cliente('jose').get(URL).get_data(as_text=True)
    assert 'Posible caída' not in h
    h2 = cliente('herlinda').get(URL).get_data(as_text=True)
    for nombre in ('Keila Quiroz', 'Edilia Gonzalez', 'Yanni Alvarez', 'Lenismar Uztariz', 'Celina Vergara'):
        assert nombre in h and nombre not in h2          # captador solo para roles autorizados
