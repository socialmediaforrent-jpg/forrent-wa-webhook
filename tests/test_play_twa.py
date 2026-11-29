"""Rutas públicas para publicar la PWA en Google Play (TWA)."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from test_bandeja import appmod  # noqa: E402


def test_assetlinks_es_publico_y_valido():
    r = appmod.app.test_client().get('/.well-known/assetlinks.json')
    assert r.status_code == 200
    assert 'application/json' in (r.headers.get('Content-Type') or '')
    data = r.get_json()
    if data is None:
        data = json.loads(r.get_data(as_text=True))
    assert data[0]['target']['namespace'] == 'android_app'
    assert data[0]['target']['package_name'] == 'com.grupoinmobiliarioforrent.online'
    fps = data[0]['target']['sha256_cert_fingerprints']
    assert len(fps) >= 1 and ':' in fps[0] and len(fps[0]) == 95
    assert 'delegate_permission/common.handle_all_urls' in data[0]['relation']


def test_privacidad_cubre_la_app_de_asesores():
    r = appmod.app.test_client().get('/privacidad')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'App For Rent Online' in html
    assert 'cookie' in html.lower()
    assert 'notificaciones' in html.lower()
    assert 'usuario y una contraseña' in html


def test_terminos_mencionan_la_app_interna():
    html = appmod.app.test_client().get('/terminos').get_data(as_text=True)
    assert 'aplicación For Rent Online' in html
    assert 'personal autorizado' in html


def test_login_registra_service_worker():
    html = appmod.app.test_client().get('/login').get_data(as_text=True)
    assert "register('/sw.js'" in html
    assert 'manifest.webmanifest' in html
