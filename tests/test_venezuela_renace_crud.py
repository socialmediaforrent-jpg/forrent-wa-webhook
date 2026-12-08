"""Venezuela Renace: agregar, editar y archivar/restaurar; datos en la base; solo admin e Inventario."""
import hashlib
import io
import os
import sys

import pytest
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from test_bandeja import appmod, cliente, csrf  # noqa: E402
import vr_store  # noqa: E402

URL = '/inventario/venezuela-renace'


@pytest.fixture
def inv_pw(monkeypatch):
    monkeypatch.setenv('INVENTARIO_PASSWORD_SHA256', hashlib.sha256(b'clave-inv').hexdigest())
    monkeypatch.delenv('INVENTARIO_PASSWORD', raising=False)
    yield


def _img():
    b = io.BytesIO()
    Image.new('RGB', (640, 480), (120, 160, 200)).save(b, 'JPEG')
    return b.getvalue()


def test_migracion_13_en_base_con_distribucion_y_piso():
    rows = vr_store.listar(appmod.q)
    assert len([r for r in rows if r['codigo'] != 'TEST-CRUD']) >= 13
    r = {x['codigo']: x for x in rows}
    assert r['2998172728']['piso'] == 'Piso 5 de 9' and r['2998172728']['m2'] == '50,44'
    assert r['4905191455']['reserva'] == '5% o 10%'


def test_solo_admin_e_inventario_pueden_modificar(inv_pw):
    for u in ('herlinda', 'ana', 'mercadeo'):
        c = cliente(u)
        assert c.get(URL + '/nuevo').status_code == 403, u
        assert c.get(URL + '/1/editar').status_code == 403, u
        assert c.get(URL + '/1/archivar').status_code == 403, u
        assert c.post(URL + '/1/restaurar', data={'csrf': csrf(u)}).status_code == 403, u
        h = c.get(URL).get_data(as_text=True)
        assert '+ Agregar inmueble' not in h and '>Editar<' not in h and '>Eliminar<' not in h, u
    for u in ('jose', 'inventario'):
        c = cliente(u)
        assert c.get(URL + '/nuevo').status_code == 200, u
        h = c.get(URL).get_data(as_text=True)
        assert '+ Agregar inmueble' in h and '>Editar<' in h and '>Eliminar<' in h, u


def test_agregar_editar_archivar_restaurar_y_ficha_publica():
    q = appmod.q
    adm = cliente('jose')
    assert adm.post(URL + '/nuevo', data={'codigo': 'TEST-CRUD'}).status_code == 400     # sin csrf
    r = adm.post(URL + '/nuevo', data={
        'csrf': csrf('jose'), 'codigo': 'TEST-CRUD', 'fuente': 'otra', 'tipo': 'Apartamento', 'zona': 'Los Palos Grandes',
        'precio_usd': 'US$ 120.000', 'm2': '90', 'hab': '3', 'banos': '2', 'puestos': '1', 'piso': '7', 'reserva': '10%',
        'captador': 'Captador Prueba · Agencia Y', 'nota': 'nota interna', 'ficha_publica': '1',
        'fotos': (io.BytesIO(_img()), 'f.jpg')}, content_type='multipart/form-data')
    assert r.status_code == 302 and 'Ficha%20p%C3%BAblica%20creada' in r.headers['Location']
    it = vr_store.por_codigo(q, 'TEST-CRUD')[0]
    assert it['precio_usd'] == '120000' and it['piso'] == '7' and it['reserva'] == '10%'
    slug = it['ficha_slug']
    assert slug.startswith('apartamento-venta-los-palos-grandes-') and 'test' not in slug
    pub = appmod.app.test_client().get('/inmueble/' + slug)
    h = pub.get_data(as_text=True)
    assert pub.status_code == 200 and 'US$ 120.000' in h and 'Piso 7' in h
    assert 'Captador Prueba' not in h and 'TEST-CRUD' not in h and 'nota interna' not in h
    fid = vr_store.fotos(q, it['id'])[0]['id']
    assert appmod.app.test_client().get(f'/inmueble-foto/{fid}').status_code == 200
    h = adm.get(URL).get_data(as_text=True)
    assert f'/inmueble-foto/{fid}?t=mini' in h                    # miniatura de la foto en la base
    assert f'https://online.grupoinmobiliarioforrent.com/inmueble/{slug}' in h

    # duplicado
    r = adm.post(URL + '/nuevo', data={'csrf': csrf('jose'), 'codigo': 'test-crud'})
    assert r.status_code == 400 and 'Ya existe' in r.get_data(as_text=True)

    # editar: piso y % reserva
    f = {k: it.get(k) or '' for k in vr_store.CAMPOS}
    f.update(csrf=csrf('jose'), piso='Piso 7 de 12', reserva='10% o 20%', ficha_publica='1')
    r = adm.post(f"{URL}/{it['id']}/editar", data=f)
    assert r.status_code == 302
    it = vr_store.uno(q, it['id'])
    assert it['piso'] == 'Piso 7 de 12' and it['reserva'] == '10% o 20%'
    h = appmod.app.test_client().get('/inmueble/' + slug).get_data(as_text=True)
    assert 'Piso 7 de 12' in h and '>Piso 7<' not in h
    h = adm.get(URL).get_data(as_text=True)
    assert '10% o 20%' in h and 'Piso 7 de 12' in h

    # archivar (confirmación) y restaurar
    assert 'Sí, eliminar' in adm.get(f"{URL}/{it['id']}/archivar").get_data(as_text=True)
    r = adm.post(f"{URL}/{it['id']}/archivar", data={'csrf': csrf('jose')})
    assert r.status_code == 302
    assert vr_store.uno(q, it['id'])['archivado'] == 1
    h = adm.get(URL).get_data(as_text=True)
    assert 'Archivados (1)' in h
    r = adm.post(f"{URL}/{it['id']}/restaurar", data={'csrf': csrf('jose')})
    assert vr_store.uno(q, it['id'])['archivado'] == 0


def test_urls_de_fotos_no_permiten_redes_internas():
    for u in ('http://127.0.0.1/x.jpg', 'http://localhost/x', 'http://10.0.0.1/a.jpg', 'http://169.254.169.254/latest',
              'file:///etc/passwd'):
        d, err = vr_store.descargar_url(u)
        assert d is None and err, u
