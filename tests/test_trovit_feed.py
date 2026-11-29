"""Feed Trovit (Bienes Online) desde propiedades de Wasi: XML válido, contacto de la empresa, sin dirección/coordenadas/ML.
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
import trovit_feed as tf  # noqa: E402

FOTO = {'0': {'url': 'https://image.wasi.co/a.jpg', 'url_big': 'https://image.wasi.co/a_big.jpg'}, '1': {'url': 'https://image.wasi.co/b.jpg'}}


def prop(i, **kw):
    p = {'id_property': i, 'id_property_type': 2, 'title': 'Apartamento <b>en</b> venta & más', 'for_sale': True, 'for_rent': False,
         'sale_price': 100000, 'rent_price': 0, 'iso_currency': 'USD', 'availability_label': 'Available',
         'status_on_page_label': 'Active', 'city_label': 'Caracas', 'location_label': 'Libertador', 'zone_label': 'Los Chaguaramos',
         'built_area': 90, 'bedrooms': 3, 'bathrooms': 2, 'garages': 1, 'floor': '4',
         'observations': '<p>Hermoso apartamento. Escríbenos a ventas@x.com o al 0414-1234567 https://x.com/ficha. Publicado en MLV123456789 y Mercado Libre.</p>',
         'comment': 'INTERNO: calle 5 casa 3, dueño Pedro', 'address': 'Calle Secreta 123', 'latitude': '10.5', 'longitude': '-66.9',
         'owner': {'name': 'Pedro'}, 'created_at': '2026-09-19 00:05:51', 'updated_at': '2026-11-20 10:00:00',
         'link': 'https://grupoinmobiliarioforrent.com/ficha/1', 'galleries': [{'id': 1, **FOTO}]}
    p.update(kw)
    return p


def test_xml_trovit_valido_y_privado():
    xml, res = tf.construir_xml([prop(2), prop(1), prop(3, availability_label='Sold'), prop(4, sale_price=0),
                                 prop(6, link='https://articulo.mercadolibre.com.ve/MLV-1')])
    assert res['incluidos'] == [1, 2] and [o[0] for o in res['omitidos']] == [3, 4, 6]
    assert tf.validar_xml(xml) == []
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<trovit>')
    assert xml.count('<ad>') == 2
    for prohibido in ('Calle Secreta', 'INTERNO', 'Pedro', 'latitude', 'longitude', '<address', 'ventas@x.com', '0414',
                      'https://x.com', '<b>', 'MLV', 'ercado', '10.5', '-66.9'):
        assert prohibido not in xml
    assert xml.count('<contact_telephone><![CDATA[584242294196]]></contact_telephone>') == 2
    assert xml.count('<contact_email><![CDATA[socialmediaforrent@gmail.com]]></contact_email>') == 2
    assert '<id><![CDATA[1]]></id>' in xml and '<type><![CDATA[For Sale]]></type>' in xml
    assert '<price currency="USD"><![CDATA[100000]]></price>' in xml
    assert '<picture_url><![CDATA[https://image.wasi.co/a_big.jpg]]></picture_url>' in xml
    assert '<date><![CDATA[20/11/2026]]></date>' in xml and '<region><![CDATA[Distrito Capital]]></region>' in xml


def test_alquiler_y_tipos():
    xml, _ = tf.construir_xml([prop(5, for_sale=False, for_rent=True, sale_price=0, rent_price=300, id_property_type=3, bedrooms=0)])
    assert '<type><![CDATA[For Rent]]></type>' in xml and '<property_type><![CDATA[Local]]></property_type>' in xml
    assert '<rooms>' not in xml and tf.validar_xml(xml) == []


def test_validador_detecta_errores():
    assert tf.validar_xml('<trovit>') != []
    assert any('raíz' in e for e in tf.validar_xml('<root/>'))
    xml, _ = tf.construir_xml([prop(1)])
    assert any('latitude' in e for e in tf.validar_xml(xml.replace('</ad>', '<latitude>1</latitude></ad>')))
    assert any('sin fotos' in e for e in tf.validar_xml(xml.replace('picture_url', 'x')))
    assert any('teléfono de contacto' in e for e in tf.validar_xml(xml.replace('584242294196', '584141234567')))
    assert any('Mercado Libre' in e for e in tf.validar_xml(xml.replace('Hermoso', 'MLV123 Hermoso')))


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setenv('PORTAL_SYNC_KEY', 'llave-sync')
    appmod.init_db()
    appmod.q("DELETE FROM portal_datos WHERE nombre = 'feed_trovit_bienesonline.json'")
    yield appmod.app.test_client()
    appmod.q("DELETE FROM portal_datos WHERE nombre = 'feed_trovit_bienesonline.json'")


def test_rutas_feed_trovit(cli):
    assert cli.get('/feeds/bienesonline-trovit.xml').status_code == 404  # aún sin datos
    xml, res = tf.construir_xml([prop(1), prop(2)])
    assert cli.post('/admin/feeds/trovit', json={'xml': xml}).status_code == 403
    h = {'X-Portal-Sync-Key': 'llave-sync'}
    assert cli.post('/admin/feeds/trovit', json={'xml': '<trovit>'}, headers=h).status_code == 422
    r = cli.post('/admin/feeds/trovit', json={'xml': xml, 'incluidos': res['incluidos']}, headers=h)
    assert r.status_code == 200 and r.get_json()['anuncios'] == 2
    p = cli.get('/feeds/bienesonline-trovit.xml')
    assert p.status_code == 200 and p.mimetype == 'application/xml' and p.get_data(as_text=True) == xml
    assert p.headers['X-Robots-Tag'].startswith('noindex')
    est = cli.get('/admin/feeds/trovit', headers=h).get_json()
    assert est['anuncios'] == 2 and est['incluidos'] == [1, 2]
    assert cli.get('/admin/feeds/trovit').status_code == 403
    # protección contra caídas bruscas: 1 anuncio contra 2 se acepta (>=50%); 0 no
    xml1, _ = tf.construir_xml([prop(1)])
    assert cli.post('/admin/feeds/trovit', json={'xml': xml1}, headers=h).status_code == 200
    assert cli.post('/admin/feeds/trovit', json={'xml': xml1.replace('<ad>', '<zz>')}, headers=h).status_code in (409, 422)
