"""Feed Agentiz desde propiedades de Wasi: XML válido, sin dirección exacta, solo vigentes, y rutas con token.
SQLite local, sin red."""
import hashlib, json, os, sys, tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
if 'app' not in sys.modules:
    _tmp = tempfile.mkdtemp()
    os.environ['SQLITE_PATH'] = os.path.join(_tmp, 't.db')
    os.environ.pop('DATABASE_URL', None)
    os.environ['PANEL_PASSWORD'] = 'clave-jose'
    os.environ['PORTAL_ASESORES_SHA256'] = json.dumps({'ana': hashlib.sha256(b'clave-ana').hexdigest()})
    for k in ('META_WA_TOKEN', 'WA_PHONE_NUMBER_ID', 'META_SOCIAL_INBOX', 'META_PAGE_TOKEN'):
        os.environ.pop(k, None)
    os.chdir(_tmp)

import app as appmod  # noqa: E402
import agentiz_feed as af  # noqa: E402

FOTO = {'0': {'url': 'https://image.wasi.co/a.jpg', 'url_big': 'https://image.wasi.co/a_big.jpg'}, '1': {'url': 'https://image.wasi.co/b.jpg'}}


def prop(i, **kw):
    p = {'id_property': i, 'id_property_type': 2, 'title': 'Apartamento <b>en</b> venta & más', 'for_sale': True, 'for_rent': False,
         'sale_price': 100000, 'rent_price': 0, 'iso_currency': 'USD', 'availability_label': 'Available',
         'status_on_page_label': 'Active', 'city_label': 'Caracas', 'location_label': 'Libertador', 'zone_label': 'Los Chaguaramos',
         'built_area': 90, 'bedrooms': 3, 'bathrooms': 2, 'garages': 1, 'floor': '4',
         'observations': '<p>Hermoso apartamento. Escríbenos a ventas@x.com o al 0414-1234567 https://x.com/ficha</p>',
         'comment': 'INTERNO: calle 5 casa 3, dueño Pedro', 'address': 'Calle Secreta 123', 'latitude': '10.5', 'longitude': '-66.9',
         'owner': {'name': 'Pedro'}, 'created_at': '2026-09-19 00:05:51', 'updated_at': '0000-00-00',
         'link': 'https://grupoinmobiliarioforrent.com/ficha/1', 'galleries': [{'id': 1, **FOTO}]}
    p.update(kw)
    return p


def test_xml_valido_y_privado():
    xml, res = af.construir_xml([prop(2), prop(1), prop(3, availability_label='Sold'), prop(4, sale_price=0)])
    assert res['incluidos'] == [1, 2] and [o[0] for o in res['omitidos']] == [3, 4]
    assert af.validar_xml(xml) == []
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert '<name_company>For Rent Grupo Inmobiliario C.A.</name_company>' in xml
    for prohibido in ('Calle Secreta', 'INTERNO', 'Pedro', '<lat>', '<lng>', '<street>', 'ventas@x.com', '0414', 'https://x.com', '<b>', '&amp;amp;'):
        assert prohibido not in xml
    assert '<external_id>WASI-1</external_id>' in xml and '<updated>2026-09-19T00:05:51-04:00</updated>' in xml
    assert '<image>https://image.wasi.co/a_big.jpg</image>' in xml and '<image>https://image.wasi.co/b.jpg</image>' in xml
    assert '<sale><sum_total>100000</sum_total></sale>' in xml and '<area_1>Distrito Capital</area_1>' in xml


def test_alquiler_y_tipos():
    xml, _ = af.construir_xml([prop(5, for_sale=False, for_rent=True, sale_price=0, rent_price=300, id_property_type=3, bedrooms=0)])
    assert '<rental><per_month>300</per_month></rental>' in xml and '<property_type>business_buildings_retail</property_type>' in xml
    assert '<bedrooms>' not in xml and af.validar_xml(xml) == []


def test_validador_detecta_errores():
    assert af.validar_xml('<root>') != []
    xml, _ = af.construir_xml([prop(1)])
    assert any('dirección exacta' in e for e in af.validar_xml(xml.replace('</geo>', '<lat>1</lat></geo>')))
    assert any('sin fotos' in e for e in af.validar_xml(xml.replace('<image>', '<x>').replace('</image>', '</x>')))


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setenv('PORTAL_SYNC_KEY', 'llave-sync')
    monkeypatch.setenv('AGENTIZ_FEED_TOKEN', 'tok-secreto')
    appmod.init_db()
    appmod.q("DELETE FROM portal_datos WHERE nombre = 'feed_agentiz.json'")
    yield appmod.app.test_client()
    appmod.q("DELETE FROM portal_datos WHERE nombre = 'feed_agentiz.json'")


def test_rutas_feed(cli):
    assert cli.get('/feeds/agentiz.xml?t=tok-secreto').status_code == 404  # aún sin datos
    xml, res = af.construir_xml([prop(1), prop(2)])
    assert cli.post('/admin/feeds/agentiz', json={'xml': xml}).status_code == 403
    h = {'X-Portal-Sync-Key': 'llave-sync'}
    assert cli.post('/admin/feeds/agentiz', json={'xml': '<root>'}, headers=h).status_code == 422
    r = cli.post('/admin/feeds/agentiz', json={'xml': xml, 'incluidos': res['incluidos']}, headers=h)
    assert r.status_code == 200 and r.get_json()['anuncios'] == 2
    assert cli.get('/feeds/agentiz.xml').status_code == 404
    assert cli.get('/feeds/agentiz.xml?t=malo').status_code == 404
    ok = cli.get('/feeds/agentiz.xml?t=tok-secreto')
    assert ok.status_code == 200 and ok.mimetype == 'application/xml' and b'WASI-2' in ok.data
    assert cli.get('/feeds/agentiz/tok-secreto.xml').data == ok.data
    assert cli.get('/feeds/agentiz/malo.xml').status_code == 404
    # no aceptar una caída brusca (2 → 0 anuncios)
    vacio, _ = af.construir_xml([])
    assert cli.post('/admin/feeds/agentiz', json={'xml': vacio}, headers=h).status_code in (409, 422)
    est = cli.get('/admin/feeds/agentiz', headers=h).get_json()
    assert est['anuncios'] == 2 and est['token_configurado'] is True


def test_sin_token_configurado_apagado(cli, monkeypatch):
    xml, _ = af.construir_xml([prop(1)])
    cli.post('/admin/feeds/agentiz', json={'xml': xml}, headers={'X-Portal-Sync-Key': 'llave-sync'})
    monkeypatch.delenv('AGENTIZ_FEED_TOKEN')
    assert cli.get('/feeds/agentiz.xml?t=').status_code == 404
