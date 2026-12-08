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
    p = tmp_path / 'vr.json'
    p.write_text(json.dumps(datos), encoding='utf-8')
    monkeypatch.setattr(vr, 'RUTA_DATOS', str(p))
    h = cliente('jose').get(URL).get_data(as_text=True)
    assert '3849695823' in h and 'US$ 80.000' in h and '30 %' in h
    assert 'https://online.grupoinmobiliarioforrent.com/inmueble/apartamento-venta-miravila-ma2z7t' in h
    assert 'No aparece en Wasi' in h and 'Ficha pública pendiente' in h
    assert 'Captador Uno' in h                      # admin ve captador
    h2 = cliente('herlinda').get(URL).get_data(as_text=True)
    assert 'Captador Uno' not in h2                 # asesora no lo ve, igual que en Inmuebles
    h3 = cliente('inventario').get(URL).get_data(as_text=True)
    assert 'Captador Uno' in h3
