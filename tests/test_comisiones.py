"""Módulo «4. Comisiones»: historial, código único, cobros, pagos, alertas y visibilidad por rol."""
import io
import json
import os
import re
from datetime import date, timedelta

import comisiones
from test_bandeja import appmod, cliente, csrf
from test_ficha_situacion import ANA_OK, _sembrar

PDF = b'%PDF-1.4\n%prueba\n'
KEY = 'clave-sync-prueba'

FILAS = [
    {'codigo': 'AT-010', 'asesor': 'Ana Teixeira', 'lider': 'Ana Teixeira', 'tipo': 'Venta', 'inmueble': 'Mayoral Plaza',
     'precio_operacion': '175000.00', 'fecha_firma': '2026-11-25', 'comision_total': '8750.00', 'monto_forrent': '4375.00',
     'cuota': '1', 'porcentaje_cuota': '50', 'monto_cuota': '2187.50', 'fecha_pago': '2026-11-24',
     'estatus': 'Pendiente (por cobrar)', 'asesor_recibe': '1750.00', 'inmobiliaria_recibe': '437.50',
     'adelanto_descontado': '181.25', 'inmobiliaria_neto': '256.25', 'fuente': 'AT-010_ana_mayoral_plaza.pdf', 'notas': 'Pago 1'},
    {'codigo': 'AT-010', 'asesor': 'Ana Teixeira', 'lider': 'Ana Teixeira', 'tipo': 'Venta', 'inmueble': 'Mayoral Plaza',
     'precio_operacion': '175000.00', 'fecha_firma': '2026-11-25', 'comision_total': '8750.00', 'monto_forrent': '4375.00',
     'cuota': '2', 'porcentaje_cuota': '50', 'monto_cuota': '2187.50', 'fecha_pago': '2026-12-26', 'estatus': 'Pendiente',
     'fuente': 'AT-010_ana_mayoral_plaza.pdf', 'notas': 'Pago 2'},
    {'codigo': 'SIN-CODIGO-2', 'asesor': 'Ana Teixeira', 'lider': 'Ana Teixeira', 'tipo': 'Alquiler', 'inmueble': 'La Urbina',
     'monto_forrent': '1200', 'cuota': '1', 'porcentaje_cuota': '100', 'monto_cuota': '1200.00', 'estatus': 'Pagada',
     'asesor_recibe': '720.00', 'inmobiliaria_recibe': '-120.00', 'adelanto_descontado': '300.00'},
    {'codigo': 'CP-004', 'asesor': 'Cristina Paiva', 'lider': '', 'tipo': 'Venta', 'inmueble': 'Maurica', 'monto_forrent': '1450',
     'cuota': '1', 'porcentaje_cuota': '100', 'monto_cuota': '1450.00', 'estatus': 'Pagada', 'asesor_recibe': '725.00',
     'inmobiliaria_recibe': '362.50', 'lider_recibe': '362.50', 'fuente': 'CP-004_cristina_maurica_venta.pdf'},
]


def _limpia():
    for t in ('comisiones', 'comision_cuotas', 'comision_cobros', 'comision_pagos', 'comision_proximos'):
        appmod.q(f'DELETE FROM {t}')
    appmod.q("DELETE FROM operacion_adjuntos WHERE tipo IN ('comision','com_cobro','com_pago','com_transf','com_reserva')")


def _importar(monkeypatch, filas=FILAS):
    monkeypatch.setenv('PORTAL_SYNC_KEY', KEY)
    import base64
    r = appmod.app.test_client().post('/admin/comisiones/import', headers={'X-Portal-Sync-Key': KEY}, json={
        'rows': filas, 'pdfs': {'AT-010_ana_mayoral_plaza.pdf': base64.b64encode(PDF).decode(),
                                'CP-004_cristina_maurica_venta.pdf': base64.b64encode(PDF).decode()}})
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def _id(codigo):
    return appmod.q('SELECT id FROM comisiones WHERE codigo=%s', (codigo,), fetch=True)[0]['id']


def test_importa_historial_idempotente_y_con_pdf(monkeypatch):
    _limpia()
    r = _importar(monkeypatch)
    assert r['creadas'] == ['AT-010', 'SIN-CODIGO-2', 'CP-004']
    assert r['estado'] == {'comisiones': 3, 'cuotas': 4, 'planillas_pdf': 2}
    assert _importar(monkeypatch)['saltadas'] == ['AT-010', 'SIN-CODIGO-2', 'CP-004']
    assert appmod.app.test_client().post('/admin/comisiones/import', json={'rows': FILAS}).status_code == 403


def test_estado_y_alertas_at010(monkeypatch):
    _limpia()
    _importar(monkeypatch)
    c = comisiones.calcular(comisiones.cargar(appmod.q, _id('AT-010')), date(2026, 11, 28))
    assert c['estado'] == 'Pendiente'
    tipos = [a[0] for a in c['alertas']]
    assert 'vencida' in tipos and 'proxima' not in tipos
    c2 = comisiones.calcular(comisiones.cargar(appmod.q, _id('AT-010')), date(2026, 12, 23))
    assert any(a[0] == 'proxima' and 'Cuota 2' in a[1] for a in c2['alertas'])
    u = comisiones.calcular(comisiones.cargar(appmod.q, _id('SIN-CODIGO-2')), date(2026, 11, 28))
    assert u['estado'] == 'Pagada' and not any(a[0] == 'reparto' for a in u['alertas'])
    h = cliente('jose').get('/comisiones').get_data(as_text=True)
    assert 'Cuota 1 vencida' in h and 'AT-010' in h and 'Reparto que no suma' not in h and 'Alertas' not in h


def test_codigo_unico_obligatorio(monkeypatch):
    _limpia()
    _importar(monkeypatch)
    q = appmod.q
    assert 'obligatorio' in comisiones.validar_codigo(q, '', 'ana')
    assert 'ya existe' in comisiones.validar_codigo(q, 'at-010', 'ana')
    assert 'iniciales' in comisiones.validar_codigo(q, 'HG-011', 'ana')
    assert 'Formato' in comisiones.validar_codigo(q, 'AT-8', 'ana')
    assert comisiones.validar_codigo(q, 'AT-011', 'ana') == ''
    assert comisiones.siguiente_codigo(q, 'ana') == 'AT-011'
    assert comisiones.siguiente_codigo(q, 'antonio') == 'AP-001'


def test_codigo_formato_con_anio(monkeypatch):
    """José 7-dic-2026: código = iniciales + número de cierre del asesor + año (p. ej. HG-07-2026).
    Los códigos anteriores (AT-011, HG-005) siguen valiendo."""
    _limpia()
    _importar(monkeypatch)
    q = appmod.q
    for ok in ('HG-07-2026', 'hg-07-2026', 'HG-007-2026', 'HG-123-2026', 'HG-005', 'HG-0007'):
        assert comisiones.validar_codigo(q, ok, 'herlinda') == '', ok
    for mal in ('HG-7-2026', 'HG-07-26', 'HG-07-2026-1', 'HG-07-', 'HG-07-20261'):
        assert 'Formato' in comisiones.validar_codigo(q, mal, 'herlinda'), mal
    assert 'iniciales' in comisiones.validar_codigo(q, 'AT-07-2026', 'herlinda')
    # Crear una planilla con el código nuevo.
    r = _planilla('ana', asesor='herlinda', codigo='HG-07-2026')
    assert r.status_code == 302, r.get_data(as_text=True)
    cid = _id('HG-07-2026')
    assert comisiones.cargar(q, cid)['codigo'] == 'HG-07-2026'
    # Duplicado (sin distinguir mayúsculas) se bloquea.
    r2 = _planilla('ana', asesor='herlinda', codigo='hg-07-2026', planilla=(io.BytesIO(PDF), 'p.pdf'))
    assert r2.status_code == 400 and 'ya existe' in r2.get_data(as_text=True)
    # Editar: renombrar esa planilla a otro código del formato nuevo.
    data = {'csrf': csrf('ana'), 'asesor': 'herlinda', 'codigo': 'HG-08-2026', 'tipo': 'Alquiler',
            'monto_forrent': '1000', 'cuota_pct_1': '100', 'cuota_monto_1': '1000',
            'cuota_asesor_1': '500', 'cuota_lider_1': '250', 'cuota_inmob_1': '250'}
    re_ = cliente('ana').post(f'/comisiones/{cid}/planilla', data=data, content_type='multipart/form-data')
    assert re_.status_code == 302, re_.get_data(as_text=True)
    assert comisiones.cargar(q, cid)['codigo'] == 'HG-08-2026'
    # El formulario muestra el ejemplo nuevo y acepta ambos formatos en el navegador.
    h = cliente('ana').get('/comisiones/nueva').get_data(as_text=True)
    assert 'HG-07-2026' in h and 'pattern="[A-Za-z]{2,3}-([0-9]{3,}|[0-9]{2,}-[0-9]{4})"' in h


def _planilla(slug, **kw):
    data = {'csrf': csrf(slug), 'asesor': 'cristina', 'codigo': 'CP-005', 'tipo': 'Alquiler', 'inmueble': 'Apto prueba',
            'monto_forrent': '1000', 'cuota_pct_1': '100', 'cuota_monto_1': '1000', 'cuota_fecha_1': '2026-12-10',
            'cuota_asesor_1': '500', 'cuota_lider_1': '250', 'cuota_inmob_1': '250',
            'planilla': (io.BytesIO(PDF), 'planilla.pdf')}
    data.update(kw)
    return cliente(slug).post('/comisiones/nueva', data=data, content_type='multipart/form-data')


def test_lider_carga_planilla_y_bloquea_duplicado(monkeypatch):
    _limpia()
    _importar(monkeypatch)
    assert cliente('cristina').get('/comisiones/nueva').status_code == 403
    r = _planilla('ana')
    assert r.status_code == 302 and '/comisiones/' in r.headers['Location']
    r2 = _planilla('ana')
    assert r2.status_code == 400 and 'ya existe' in r2.get_data(as_text=True)
    r3 = _planilla('ana', codigo='', planilla=(io.BytesIO(PDF), 'p.pdf'))
    assert r3.status_code == 400 and 'obligatorio' in r3.get_data(as_text=True)
    r4 = cliente('ana').post('/comisiones/nueva', data={'csrf': csrf('ana'), 'asesor': 'cristina', 'codigo': 'CP-006',
                                                       'cuota_monto_1': '100'}, content_type='multipart/form-data')
    assert r4.status_code == 400 and 'PDF' in r4.get_data(as_text=True)


def test_asesor_ve_solo_su_parte(monkeypatch):
    _limpia()
    _importar(monkeypatch)
    _planilla('ana')
    cid = _id('CP-005')
    h = cliente('cristina').get(f'/comisiones/{cid}').get_data(as_text=True)
    assert 'Tu comisión' in h and 'US$ 500,00' in h
    assert 'Líder' not in h and 'US$ 250,00' not in h and 'Inmobiliaria' not in h and 'planilla.pdf' not in h
    lista = cliente('cristina').get('/comisiones?t=todas').get_data(as_text=True)
    assert 'CP-005' in lista and 'CP-004' in lista and 'AT-010' not in lista and 'For Rent US$' not in lista
    assert cliente('cristina').get(f"/comisiones/{_id('AT-010')}").status_code == 403
    aid = appmod.q("SELECT id FROM operacion_adjuntos WHERE tipo='comision' AND registro_id=%s", (cid,), fetch=True)[0]['id']
    assert cliente('cristina').get(f'/comisiones/{cid}/adjuntos/comision/{cid}/{aid}').status_code == 403
    # Líder y Presidencia ven el reparto completo.
    for slug in ('ana', 'jose'):
        hl = cliente(slug).get(f'/comisiones/{cid}').get_data(as_text=True)
        assert 'Líder' in hl and 'US$ 250,00' in hl and 'planilla.pdf' in hl
    # Otra asesora no la ve.
    assert cliente('herlinda').get(f'/comisiones/{cid}').status_code == 403


def _cobro(slug, cid, **kw):
    data = {'csrf': csrf(slug), 'canal': 'zelle_tara', 'cuota_n': '1', 'fecha': '2026-11-28', 'monto_usd': '2187,50',
            'emisor': 'Raimundo', 'referencia': 'ABC123', 'comprobante': (io.BytesIO(PDF), 'zelle.pdf')}
    data.update(kw)
    return cliente(slug).post(f'/comisiones/{cid}/cobros', data=data, content_type='multipart/form-data')


def test_cobro_pago_y_estados(monkeypatch):
    _limpia()
    _importar(monkeypatch)
    cid = _id('AT-010')
    # Canal no oficial y comprobante faltante: rechazados.
    assert 'no+oficial' in _cobro('ana', cid, canal='zelle_jose').headers['Location'] or 'oficial' in _cobro('ana', cid, canal='zelle_jose').headers['Location']
    r = _cobro('ana', cid, comprobante=(io.BytesIO(b''), ''))
    assert 'err=' in r.headers['Location']
    r = _cobro('ana', cid, emisor='')
    assert 'err=' in r.headers['Location']
    assert _cobro('cristina', cid).status_code == 403
    # Zelle de tercero a Tara, con la parte del asesor.
    r = _cobro('ana', cid, incluye_asesor='1')
    assert r.headers['Location'].endswith('ok=cobro')
    c = comisiones.calcular(comisiones.cargar(appmod.q, cid), date(2026, 11, 28))
    assert c['estado'] == 'Pagada 50 % (resto el 26/12/2026)'
    assert c['cobros'][0]['emisor'] == 'Raimundo'
    assert len(c['pagos']) == 1 and c['pagos'][0]['monto_usd'] == 1750.0 and c['pagos'][0]['estado'] == 'pendiente'
    assert any(a[0] == 'sin_pagar' for a in c['alertas'])
    pid = c['pagos'][0]['id']
    # Solo Presidencia cierra el pago, con comprobante.
    datos = {'canal': 'zelle', 'fecha': '2026-11-28', 'referencia': 'P1', 'comprobante': (io.BytesIO(PDF), 'pago.pdf')}
    assert cliente('ana').post(f'/comisiones/{cid}/pagos/{pid}/pagar', data={'csrf': csrf('ana'), **datos},
                               content_type='multipart/form-data').status_code == 403
    datos['comprobante'] = (io.BytesIO(PDF), 'pago.pdf')
    r = cliente('jose').post(f'/comisiones/{cid}/pagos/{pid}/pagar', data={'csrf': csrf('jose'), **datos},
                             content_type='multipart/form-data')
    assert r.headers['Location'].endswith('ok=pago')
    c = comisiones.calcular(comisiones.cargar(appmod.q, cid), date(2026, 11, 28), appmod._com_adj(comisiones.cargar(appmod.q, cid)))
    assert c['pagos'][0]['estado'] == 'pagado'
    assert not any(a[0] in ('sin_pagar', 'comprobante') for a in c['alertas'])


def test_bolivares_y_efectivo_en_transito(monkeypatch):
    _limpia()
    _importar(monkeypatch)
    cid = _id('AT-010')
    r = _cobro('ana', cid, canal='bancamiga_maritza', monto_usd='', monto_bs='', tasa_bcv='')
    assert 'err=' in r.headers['Location']
    # Suma estricta: 1.000.000 Bs a 400 = US$ 2.500 no cuadra con la cuota (2.187,50): no se guarda.
    r = _cobro('ana', cid, canal='bancamiga_maritza', monto_usd='', monto_bs='1.000.000,00', tasa_bcv='400', emisor='')
    assert 'no+cuadra' in r.headers['Location'] or 'no%20cuadra' in r.headers['Location']
    assert not appmod.q('SELECT id FROM comision_cobros WHERE comision_id=%s', (cid,), fetch=True)
    _cobro('ana', cid, canal='bancamiga_maritza', monto_usd='', monto_bs='875.000,00', tasa_bcv='400', emisor='')
    co = appmod.q('SELECT * FROM comision_cobros WHERE comision_id=%s', (cid,), fetch=True)[0]
    assert co['moneda'] == 'VES' and co['monto_bs'] == 875000.0 and co['tasa_bcv'] == 400.0 and co['monto_usd'] == 2187.5
    appmod.q('DELETE FROM comision_cobros')
    vieja = (date.today() - timedelta(days=9)).isoformat()
    _cobro('ana', cid, canal='efectivo_lider', fecha=vieja, emisor='', comprobante=(io.BytesIO(b''), ''))
    c = comisiones.calcular(comisiones.cargar(appmod.q, cid), date.today())
    assert c['cuotas'][0]['estado'] == 'en_transito'
    assert any(a[0] == 'transito' for a in c['alertas'])
    coid = c['cobros'][0]['id']
    r = cliente('ana').post(f'/comisiones/{cid}/cobros/{coid}/llegada', data={
        'csrf': csrf('ana'), 'canal': 'zelle_tara', 'emisor': 'Pedro Pérez', 'fecha': date.today().isoformat(),
        'comprobante': (io.BytesIO(PDF), 'llegada.pdf')}, content_type='multipart/form-data')
    assert r.headers['Location'].endswith('ok=llegada')
    c = comisiones.calcular(comisiones.cargar(appmod.q, cid), date.today())
    assert c['cuotas'][0]['estado'] == 'cobrada' and not any(a[0] == 'transito' for a in c['alertas'])


def test_cierre_desde_ficha_del_cliente(monkeypatch):
    _limpia()
    _sembrar()
    c = cliente('ana')
    r = c.post(f"/asesor/asignados/{ANA_OK['id']}/cierre", data={
        'csrf': csrf('ana'), 'volver': '/mis-clientes', 'tipo': 'Venta', 'inmueble': 'Apto X', 'precio': '50000'})
    assert r.status_code == 302 and 'ok=cierre' in r.headers['Location']
    row = appmod.q('SELECT * FROM comisiones WHERE cliente_id=%s', (ANA_OK['id'],), fetch=True)[0]
    assert row['codigo'] is None and row['asesor_slug'] == 'ana'
    h = c.get(f"/comisiones/{row['id']}").get_data(as_text=True)
    assert 'Cierre sin planilla' in h and 'Cargar planilla' in h
    # La ficha del cliente enlaza a la comisión; un segundo cierre no duplica.
    r2 = c.post(f"/asesor/asignados/{ANA_OK['id']}/cierre", data={'csrf': csrf('ana'), 'tipo': 'Venta'})
    assert r2.headers['Location'].endswith(f"/comisiones/{row['id']}")
    assert cliente('herlinda').post(f"/asesor/asignados/{ANA_OK['id']}/cierre",
                                    data={'csrf': csrf('herlinda'), 'tipo': 'Venta'}).status_code == 403


def test_modulo_comisiones_en_menu():
    """«4. Comisiones» va directo a /comisiones, sin submenú; el botón «+ Cargar planilla» se quitó de la página (José, 13-dic-2026 4:19 PM)."""
    for slug in ('cristina', 'ana', 'jose'):
        h = cliente(slug).get('/modulos').get_data(as_text=True)
        main = re.search(r'<main.*?</main>', h, re.S).group(0)
        assert 'href="/comisiones"' in main and 'href="/comisiones/nueva"' not in main, slug
        assert 'Mis Comisiones' not in main and 'Cargar planilla' not in main, slug
        nav = re.search(r'<nav class="bottomnav".*?</nav>', h, re.S).group(0)
        assert '/comisiones/nueva' not in nav and 'Cargar planilla' not in nav, slug
    # José (13-dic-2026, 4:19 PM): «mejor quita ese boton». Ya no hay botón a /comisiones/nueva en la página.
    assert 'href="/comisiones/nueva"' not in cliente('ana').get('/comisiones').get_data(as_text=True)
    assert 'href="/comisiones/nueva"' not in cliente('cristina').get('/comisiones').get_data(as_text=True)


def test_historial_sin_alerta_de_reparto(monkeypatch):
    """Historial: Presidencia lo cuadró (28-nov). Sin alerta «Reparto que no suma»; queda la observación."""
    _limpia()
    _importar(monkeypatch)
    u = comisiones.calcular(comisiones.cargar(appmod.q, _id('SIN-CODIGO-2')), date(2026, 11, 28))
    assert not any(a[0] == 'reparto' for a in u['alertas']) and u['cuadrado_presidencia']
    h = cliente('jose').get('/comisiones').get_data(as_text=True)
    assert 'Reparto que no suma' not in h and 'Cuota 1 vencida' in h and 'AT-010' in h
    hd = cliente('jose').get(f"/comisiones/{_id('SIN-CODIGO-2')}").get_data(as_text=True)
    assert 'Cuadrado por Presidencia (28-nov-2026)' in hd and 'El reparto suma' not in hd


def test_suma_estricta_planilla_y_cobro(monkeypatch):
    _limpia()
    _importar(monkeypatch)
    r = _planilla('ana', cuota_inmob_1='249.99')
    assert r.status_code == 400 and 'Debe cuadrar exacto' in r.get_data(as_text=True)
    assert not appmod.q("SELECT id FROM comisiones WHERE codigo='CP-005'", fetch=True)
    r = _planilla('ana', monto_forrent='1200', planilla=(io.BytesIO(PDF), 'p.pdf'))
    assert r.status_code == 400 and 'parte de For Rent' in r.get_data(as_text=True)
    r = _planilla('ana', cuota_asesor_1='', cuota_lider_1='', cuota_inmob_1='', planilla=(io.BytesIO(PDF), 'p.pdf'))
    assert r.status_code == 400 and 'indica el reparto' in r.get_data(as_text=True)
    assert _planilla('ana', planilla=(io.BytesIO(PDF), 'p.pdf')).status_code == 302
    cid = _id('AT-010')
    r = _cobro('ana', cid, monto_usd='2000')
    assert 'no+cuadra' in r.headers['Location'] or 'no%20cuadra' in r.headers['Location']
    r = _cobro('ana', cid, incluye_asesor='1', monto_asesor='1700')
    assert 'err=' in r.headers['Location']
    assert not appmod.q('SELECT id FROM comision_cobros WHERE comision_id=%s', (cid,), fetch=True)
    assert _cobro('ana', cid).headers['Location'].endswith('ok=cobro')
    r = _cobro('ana', cid)  # la cuota 1 ya está cubierta
    assert 'err=' in r.headers['Location']


def test_cierre_admin_sin_montos(monkeypatch):
    _limpia()
    monkeypatch.setenv('PORTAL_SYNC_KEY', KEY)
    body = {'cliente_id': 'wilmer_torres_20261118', 'cliente': 'Wilmer Torres', 'asesor_slug': 'ana', 'tipo': 'Alquiler',
            'inmueble': 'Casa en Urb. La Campiña', 'fecha_reserva': '2026-11-28'}
    c = appmod.app.test_client()
    assert c.post('/admin/comisiones/cierre', json=body).status_code == 403
    r = c.post('/admin/comisiones/cierre', headers={'X-Portal-Sync-Key': KEY}, json=body).get_json()
    assert r['creada'] is True
    assert c.post('/admin/comisiones/cierre', headers={'X-Portal-Sync-Key': KEY}, json=body).get_json()['creada'] is False
    x = comisiones.calcular(comisiones.cargar(appmod.q, r['id']), date(2026, 11, 28))
    assert x['estado'] == 'Cierre sin planilla' and any(a[0] == 'sin_planilla' for a in x['alertas'])
    assert x['precio'] is None and x['comision_total'] is None and not x['cuotas']
    h = cliente('ana').get('/comisiones?t=abiertas').get_data(as_text=True)
    assert 'Casa en Urb. La Campiña' in h and 'Cierre sin planilla' in h


def _sembrar_proximos(monkeypatch):
    monkeypatch.setenv('PORTAL_SYNC_KEY', KEY)
    body = {'proximos': [
        {'asesor_slug': 'herlinda', 'cliente_id': 'Kx4QMclCt5pawPsXqEnQ', 'cliente': 'Leidy Repillosa',
         'tipo': 'Alquiler', 'inmueble': 'Res. Jin Yang, Colinas de Bello Monte', 'fecha_prevista': '2026-12-04',
         'nota': 'Se corrió desde el 29-nov-2026. Aún no está firmado.'},
        {'asesor_slug': 'cristina', 'cliente_id': 'DfRNCt0PmB0aHdbhynDO', 'cliente': 'Maite Pineda Forgione',
         'tipo': 'Venta', 'inmueble': 'Wasi 10476142 — Apartamento en Santa Mónica', 'fecha_prevista': '2026-12-01'},
    ]}
    c = appmod.app.test_client()
    assert c.post('/admin/comisiones/proximos', json=body).status_code == 403
    r = c.post('/admin/comisiones/proximos', headers={'X-Portal-Sync-Key': KEY}, json=body).get_json()
    assert r['ok'] and len(r['creadas']) == 2
    r2 = c.post('/admin/comisiones/proximos', headers={'X-Portal-Sync-Key': KEY}, json=body).get_json()
    assert r2['creadas'] == [] and r2['actualizadas'] == r['creadas']
    return r['creadas']


def _seccion(h, titulo, siguiente):
    i = h.index(f'<h2>{titulo}</h2>')
    j = h.index(siguiente, i) if siguiente else len(h)
    return h[i:j]


def test_agenda_pendiente_y_lo_que_viene(monkeypatch):
    """José 28-nov 1:56 PM: dos secciones separadas y sin bloque de Alertas."""
    _limpia()
    _importar(monkeypatch)
    body = {'cliente_id': 'wilmer_torres_20261118', 'cliente': 'Wilmer Torres', 'asesor_slug': 'ana',
            'tipo': 'Alquiler', 'inmueble': 'Casa en Urb. La Campiña', 'fecha_reserva': '2026-11-28'}
    monkeypatch.setenv('PORTAL_SYNC_KEY', KEY)
    wr = appmod.app.test_client().post('/admin/comisiones/cierre', headers={'X-Portal-Sync-Key': KEY}, json=body).get_json()
    assert wr['creada'] is True
    _sembrar_proximos(monkeypatch)
    monkeypatch.setattr(appmod, '_hoy_caracas', lambda: date(2026, 11, 28))

    h = cliente('jose').get('/comisiones').get_data(as_text=True)
    assert 'Pendiente y lo que viene' not in h and 'Alertas' not in h and 'com-al-list' not in h
    # José (13-dic-2026, 4:08 PM): ya no hay sección «Lo que viene»; todo lo pendiente sale en «Pendiente».
    assert '<h2>Pendiente</h2>' in h and 'Lo que viene' not in h
    assert h.index('<h2>Pendiente</h2>') < h.index('class="tabs"')
    pend = _seccion(h, 'Pendiente', 'class="tabs"')
    # Pendiente: cuota 1 vencida AT-010, Wilmer sin planilla, cuota 2 26-dic y los próximos cierres abiertos
    assert 'Cuota 1 vencida' in pend and '24 nov 2026' in pend and 'Vencida' in pend and 'US$ 2.187,50' in pend
    assert 'Wilmer Torres' in pend and 'Cierre sin planilla' in pend and 'monto sin definir' in pend
    assert 'Cuota 2' in pend and '26 dic 2026' in pend
    assert 'Maite Pineda Forgione' in pend and '1 dic 2026' in pend and 'Próximo cierre' in pend
    assert 'Leidy Repillosa' in pend and 'Jin Yang' in pend and '4 dic 2026' in pend and '29-nov' in pend
    assert 'Falta comprobante' not in pend
    assert 'Registrar próximo cierre' in pend
    # Sin duplicados: cada punto una sola vez en la página de agenda
    assert h.count('Cuota 1 vencida') == 1 and h.count('Wilmer Torres.') == 1
    assert 'Reparto que no suma' not in h and 'alerta' not in h.split('class="tabs"')[1]

    # Ana (líder) ve lo de su equipo; Cristina solo lo suyo y sin montos de la cuota
    ha = cliente('ana').get('/comisiones').get_data(as_text=True)
    assert 'Mayoral' in ha and 'Wilmer Torres' in ha and 'Leidy Repillosa' in ha and 'Maite Pineda' in ha
    hc = cliente('cristina').get('/comisiones').get_data(as_text=True)
    assert 'Maite Pineda Forgione' in _seccion(hc, 'Pendiente', 'class="tabs"')
    assert 'Wilmer Torres' not in hc and 'Leidy Repillosa' not in hc and 'AT-010' not in hc
    assert 'Ya se firmó' not in hc and 'Registrar próximo cierre' not in hc
    hh = cliente('herlinda').get('/comisiones').get_data(as_text=True)
    assert 'Leidy Repillosa' in hh and 'Maite Pineda' not in hh and 'AT-010' not in hh


def test_agenda_regla_de_fechas():
    """Cierre firmado sin planilla → Pendiente; desde el 13-dic-2026 (José, 4:08 PM) las cuotas y
    próximos cierres futuros también van a Pendiente y «Lo que viene» queda vacío."""
    hoy = date(2026, 11, 28)
    c = {'id': 1, 'codigo': 'AT-010', 'asesor_slug': 'ana', 'asesor_nombre': 'Ana', 'inmueble': 'X',
         'estado_clave': 'pendiente', 'alertas': [],
         'cuotas': [{'n': 1, 'estado': 'pendiente', 'fecha_prevista': '2026-11-28', 'monto': 10, 'asesor_monto': 4},
                    {'n': 2, 'estado': 'pendiente', 'fecha_prevista': '2026-11-29', 'monto': 10, 'asesor_monto': 4},
                    {'n': 3, 'estado': 'cobrada', 'fecha_prevista': '2026-11-01', 'monto': 10}]}
    w = {'id': 2, 'codigo': None, 'asesor_slug': 'ana', 'asesor_nombre': 'Ana', 'inmueble': 'Y', 'cliente': 'W',
         'estado_clave': 'sin_planilla', 'fecha_reserva': '2026-12-15', 'cuotas': [], 'alertas': []}
    prox = [{'id': 9, 'estado': 'proximo', 'asesor_slug': 'cristina', 'asesor_nombre': 'Cristina',
             'fecha_prevista': '2026-11-28', 'cliente': 'Hoy'},
            {'id': 10, 'estado': 'proximo', 'asesor_slug': 'cristina', 'asesor_nombre': 'Cristina',
             'fecha_prevista': '2026-12-01', 'cliente': 'Futuro'}]
    pend, viene = comisiones.agenda([c, w], prox, hoy)
    flat = lambda g: [(p['kind'], p.get('cuota_n'), p.get('cliente')) for x in g for p in x['puntos']]
    fp, fv = flat(pend), flat(viene)
    assert ('cuota', 1, '') in fp and ('sin_planilla', None, 'W') in fp and ('proximo_cierre', None, 'Hoy') in fp
    assert ('cuota', 2, '') in fp and ('proximo_cierre', None, 'Futuro') in fp
    assert fv == []
    assert not any(k == 'cuota' and n == 3 for k, n, _ in fp + fv)
    txt = [p['txt'] for x in pend for p in x['puntos'] if p['kind'] == 'cuota'][0]
    assert 'vence hoy' in txt and 'US$ 10,00' in txt
    # Vista del asesor: su parte, nunca el monto de la cuota
    pend_a, _ = comisiones.agenda([c], [], hoy, asesor='ana')
    ta = pend_a[0]['puntos'][0]['txt']
    assert 'tu parte US$ 4,00' in ta and 'US$ 10,00' not in ta


def test_proximo_se_edita_y_se_convierte_en_comision(monkeypatch):
    _limpia()
    monkeypatch.setenv('PORTAL_SYNC_KEY', KEY)
    pids = _sembrar_proximos(monkeypatch)
    # pids order follows the payload: herlinda, cristina
    pid_m = None
    for r in appmod.q("SELECT id, cliente FROM comision_proximos WHERE estado='proximo'", fetch=True):
        if r['cliente'] == 'Maite Pineda Forgione':
            pid_m = r['id']
    assert pid_m
    # Editar fecha
    r = cliente('jose').post(f'/comisiones/proximos/{pid_m}', data={
        'csrf': csrf('jose'), 'asesor_slug': 'cristina', 'tipo': 'Venta',
        'cliente': 'Maite Pineda Forgione', 'cliente_id': 'DfRNCt0PmB0aHdbhynDO',
        'inmueble': 'Wasi 10476142', 'fecha_prevista': '2026-12-02', 'nota': 'Nueva fecha'})
    assert r.status_code == 302 and 'ok=proximo' in r.headers['Location']
    row = appmod.q('SELECT * FROM comision_proximos WHERE id=%s', (pid_m,), fetch=True)[0]
    assert row['fecha_prevista'] == '2026-12-02' and 'Nueva fecha' in (row['nota'] or '')
    # Convertir al firmar: comisión sin montos
    r = cliente('jose').post(f'/comisiones/proximos/{pid_m}/cierre', data={'csrf': csrf('jose')})
    assert r.status_code == 302 and '/comisiones/' in r.headers['Location']
    nid = int(r.headers['Location'].rsplit('/', 1)[-1].split('?')[0])
    x = comisiones.calcular(comisiones.cargar(appmod.q, nid), date(2026, 11, 28))
    assert x['estado'] == 'Cierre sin planilla' and x['cliente'] == 'Maite Pineda Forgione'
    assert x['precio'] is None and x['comision_total'] is None and not x['cuotas']
    assert x['inmueble'] == 'Wasi 10476142' and x['asesor_slug'] == 'cristina'
    st = appmod.q('SELECT estado, comision_id FROM comision_proximos WHERE id=%s', (pid_m,), fetch=True)[0]
    assert st['estado'] == 'convertido' and st['comision_id'] == nid
    h = cliente('jose').get('/comisiones').get_data(as_text=True)
    assert 'Maite Pineda Forgione' in h and 'Cierre sin planilla' in h
    # Ya no aparece como próximo cierre (el de Maite); Leidy sí
    assert 'Se corrió desde el 29-nov' in h
    # El ítem de Maite en la agenda ahora es cierre sin planilla, no "Próximo cierre" junto a Wasi en un próximo
    assert h.count('Próximo cierre') == 1


def test_detalle_sin_bloque_de_alertas(monkeypatch):
    _limpia()
    _importar(monkeypatch)
    cid = _id('AT-010')
    h = cliente('jose').get(f'/comisiones/{cid}').get_data(as_text=True)
    assert 'com-al-list' not in h and 'Cuota vencida' not in h and 'Pendiente' in h
    hc = cliente('ana').get(f'/comisiones/{cid}').get_data(as_text=True)
    assert 'com-al-list' not in hc


# ---- Documentos de cada operación abierta (José, 13-dic-2026): planilla, comprobante de transferencia, documento de reserva
def _subir(slug, cid, clave, nombre='doc.pdf', data=PDF, tok=True, **kw):
    f = {'csrf': csrf(slug) if tok else 'mal', 'archivo': (io.BytesIO(data), nombre)}
    f.update(kw)
    return cliente(slug).post(f'/comisiones/{cid}/documentos/{clave}', data=f, content_type='multipart/form-data')


def _n_docs(cid, tipo):
    return len(appmod.q('SELECT id FROM operacion_adjuntos WHERE tipo=%s AND registro_id=%s', (tipo, cid), fetch=True))


def test_documentos_de_operacion_abierta_tres_botones(monkeypatch):
    _limpia()
    _importar(monkeypatch)
    cid = _id('AT-010')  # abierta (cuotas pendientes)
    h = cliente('ana').get('/comisiones?t=abiertas').get_data(as_text=True)
    for txt in ('Cargar planilla', 'Cargar comprobante de transferencia', 'Cargar documento de reserva'):
        assert txt in h
    assert f'/comisiones/{cid}/documentos/transferencia' in h and f'/comisiones/{cid}/documentos/reserva' in h
    d = cliente('ana').get(f'/comisiones/{cid}').get_data(as_text=True)
    assert 'Documentos de la operación' in d and 'Falta: documento de reserva, comprobante de transferencia.' in d
    # La planilla ya traía su PDF del historial: se ve como cargada
    assert 'Cargado (1)' in d
    antes_pl = _n_docs(cid, 'comision')
    for clave, tipo, nombre in (('planilla', 'comision', 'planilla2.pdf'), ('transferencia', 'com_transf', 'transf.pdf'),
                                ('reserva', 'com_reserva', 'reserva.pdf')):
        r = _subir('ana', cid, clave, nombre)
        assert r.status_code == 302 and f'ok=doc_{clave}' in r.headers['Location'], clave
        assert _n_docs(cid, tipo) == (antes_pl + 1 if clave == 'planilla' else 1)
    # También PNG/JPEG y volver a la lista con ancla
    r = _subir('jose', cid, 'transferencia', 'foto.png', b'\x89PNG\r\n\x1a\n' + b'\x00' * 16, volver='abiertas')
    assert r.headers['Location'].startswith('/comisiones?t=abiertas&ok=doc_transferencia') and r.headers['Location'].endswith(f'#com-{cid}')
    d = cliente('ana').get(f'/comisiones/{cid}').get_data(as_text=True)
    assert 'Documentos completos' in d and 'transf.pdf' in d and 'reserva.pdf' in d and 'foto.png' in d and 'planilla2.pdf' in d
    # Ver y descargar: sobreviven en la base (BYTEA/BLOB) y se sirven con su tipo
    aid = appmod.q("SELECT id FROM operacion_adjuntos WHERE tipo='com_reserva' AND registro_id=%s", (cid,), fetch=True)[0]['id']
    v = cliente('ana').get(f'/comisiones/{cid}/adjuntos/com_reserva/{cid}/{aid}')
    assert v.status_code == 200 and v.data == PDF and v.mimetype == 'application/pdf'
    dl = cliente('jose').get(f'/comisiones/{cid}/adjuntos/com_reserva/{cid}/{aid}?dl=1')
    assert dl.status_code == 200 and 'attachment' in dl.headers.get('Content-Disposition', '')
    # El adjunto de otra operación no se sirve con este cid
    assert cliente('ana').get(f"/comisiones/{_id('CP-004')}/adjuntos/com_reserva/{_id('CP-004')}/{aid}").status_code == 404


def test_documentos_permisos_y_validaciones(monkeypatch):
    _limpia()
    _importar(monkeypatch)
    cid = _id('AT-010')
    # El asesor, otra asesora y sin sesión no cargan ni ven los documentos
    assert _subir('ana', cid, 'reserva').status_code == 302
    aid = appmod.q("SELECT id FROM operacion_adjuntos WHERE tipo='com_reserva' AND registro_id=%s", (cid,), fetch=True)[0]['id']
    for slug in ('herlinda', 'cristina'):
        assert _subir(slug, cid, 'reserva').status_code == 403
        assert cliente(slug).get(f'/comisiones/{cid}/adjuntos/com_reserva/{cid}/{aid}').status_code == 403
    assert _n_docs(cid, 'com_reserva') == 1
    assert appmod.app.test_client().post(f'/comisiones/{cid}/documentos/reserva').status_code in (302, 401, 403)
    # La asesora dueña de su comisión no ve el bloque de documentos ni los botones
    cp = _id('CP-004')
    hc = cliente('cristina').get(f'/comisiones/{cp}').get_data(as_text=True)
    assert 'Documentos de la operación' not in hc and 'Cargar documento de reserva' not in hc
    assert 'Cargar documento de reserva' not in cliente('cristina').get('/comisiones?t=todas').get_data(as_text=True)
    # Validaciones: clave inexistente, CSRF, sin archivo, tipo no permitido, pagada
    assert _subir('ana', cid, 'otra').status_code == 404
    r = _subir('ana', cid, 'transferencia', tok=False)
    assert r.status_code == 302 and 'err=' in r.headers['Location'] and _n_docs(cid, 'com_transf') == 0
    r = cliente('ana').post(f'/comisiones/{cid}/documentos/transferencia', data={'csrf': csrf('ana')}, content_type='multipart/form-data')
    assert 'err=' in r.headers['Location'] and _n_docs(cid, 'com_transf') == 0
    r = _subir('ana', cid, 'transferencia', 'virus.exe', b'MZ\x90\x00')
    assert 'err=' in r.headers['Location'] and _n_docs(cid, 'com_transf') == 0
    pagada = _id('CP-004')
    r = _subir('jose', pagada, 'transferencia')
    assert 'err=' in r.headers['Location'] and _n_docs(pagada, 'com_transf') == 0
    # Pagada: se ve el estado pero sin botones de carga
    d = cliente('jose').get(f'/comisiones/{pagada}').get_data(as_text=True)
    assert 'Documentos de la operación' in d and 'Cargar comprobante de transferencia' not in d


def test_planilla_documento_no_rompe_cobros_ni_alertas(monkeypatch):
    _limpia()
    _importar(monkeypatch)
    cid = _id('AT-010')
    antes = comisiones.calcular(comisiones.cargar(appmod.q, cid), date(2026, 11, 28))
    assert _subir('ana', cid, 'transferencia').status_code == 302
    assert _subir('ana', cid, 'reserva').status_code == 302
    despues = comisiones.calcular(comisiones.cargar(appmod.q, cid), date(2026, 11, 28), {('comision', cid): 1})
    assert [a[0] for a in antes['alertas']] == [a[0] for a in despues['alertas']]
    assert _cobro('ana', cid).headers['Location'].endswith('ok=cobro')


def test_pendiente_no_muestra_avisos_de_pagadas():
    """José (13-dic-2026, 3:58 PM): «en pendiente arriba deben aparecer solo las 2 abiertas».
    Una comisión Pagada con avisos (cobro sin comprobante) no sale en «Pendiente»."""
    hoy = date(2026, 12, 13)
    pagada = {'id': 26, 'codigo': 'AT-012', 'asesor_slug': 'ana', 'asesor_nombre': 'Ana', 'inmueble': 'Sabana Grande',
              'estado_clave': 'pagada', 'fecha_reserva': '2026-12-03',
              'alertas': [('comprobante', 'Cobro de US$ 2.250,00 del 13/12/2026 sin comprobante.')],
              'cuotas': [{'n': 1, 'estado': 'cobrada', 'monto': 2250}]}
    abierta = {'id': 1, 'codigo': 'AT-010', 'asesor_slug': 'ana', 'asesor_nombre': 'Ana', 'inmueble': 'Mayoral',
               'estado_clave': 'parcial', 'alertas': [('comprobante', 'Cobro de US$ 2.187,50 del 13/12/2026 sin comprobante.')],
               'cuotas': [{'n': 1, 'estado': 'cobrada', 'monto': 2187.5},
                          {'n': 2, 'estado': 'pendiente', 'fecha_prevista': '2026-12-26', 'monto': 2187.5}]}
    sinpl = {'id': 22, 'codigo': None, 'asesor_slug': 'ana', 'asesor_nombre': 'Ana', 'inmueble': 'La Campiña',
             'cliente': 'Wilmer Torres', 'estado_clave': 'sin_planilla', 'fecha_reserva': '2026-11-28', 'cuotas': [], 'alertas': []}
    pend, viene = comisiones.agenda([pagada, abierta, sinpl], [], hoy)
    ids_pend = {p.get('comision_id') for x in pend for p in x['puntos']}
    assert 26 not in ids_pend
    assert 22 in ids_pend and 1 in ids_pend
    # 4:08 PM: los avisos internos ya no salen arriba; la cuota 2 futura de AT-010 sí, en Pendiente.
    assert not any(p['kind'] == 'aviso' for x in pend for p in x['puntos'])
    assert any(p.get('comision_id') == 1 and p['kind'] == 'cuota' and p.get('cuota_n') == 2 for x in pend for p in x['puntos'])
    assert viene == []


def test_pendiente_solo_mayoral_cuota2_y_campina():
    """José (13-dic-2026, 4:08 PM): «Elimina eso de lo que viene, para que únicamente quede pendiente
    segunda parte de mayoral y la campiña, y ya.» Con los datos reales de producción de ese día."""
    hoy = date(2026, 12, 13)
    aviso = lambda m: [('comprobante', f'Cobro de US$ {m} del 13/12/2026 sin comprobante.')]
    def pag(cid, cod, nombre='Ana'):
        return {'id': cid, 'codigo': cod, 'asesor_slug': 'ana', 'asesor_nombre': nombre, 'inmueble': cod,
                'estado_clave': 'pagada', 'alertas': aviso('1,00'), 'cuotas': [{'n': 1, 'estado': 'cobrada', 'monto': 1}]}
    mayoral = {'id': 1, 'codigo': 'AT-010', 'asesor_slug': 'ana', 'asesor_nombre': 'Ana Teixeira',
               'inmueble': 'Apartamento Residencias Mayoral Plaza, Santa Mónica, Caracas', 'estado_clave': 'parcial',
               'fecha_firma': '2026-11-25', 'alertas': aviso('2.187,50'),
               'cuotas': [{'n': 1, 'estado': 'cobrada', 'fecha_prevista': '2026-11-24', 'monto': 2187.5},
                          {'n': 2, 'estado': 'pendiente', 'fecha_prevista': '2026-12-26', 'monto': 2187.5}]}
    campina = {'id': 22, 'codigo': None, 'asesor_slug': 'ana', 'asesor_nombre': 'Ana I. Teixeira',
               'inmueble': 'Casa en Urb. La Campiña, Caracas', 'cliente': 'Wilmer Torres',
               'estado_clave': 'sin_planilla', 'fecha_reserva': '2026-11-28', 'cuotas': [], 'alertas': []}
    prox = [{'id': 1, 'estado': 'convertido', 'comision_id': 27, 'asesor_slug': 'herlinda', 'fecha_prevista': '2026-12-04'},
            {'id': 2, 'estado': 'convertido', 'comision_id': 25, 'asesor_slug': 'cristina', 'fecha_prevista': '2026-12-01'}]
    pend, viene = comisiones.agenda([mayoral, campina, pag(24, 'AT-011'), pag(25, 'CP-005'), pag(26, 'AT-012'),
                                     pag(27, 'HG-007')], prox, hoy)
    puntos = [p for x in pend for p in x['puntos']]
    assert sorted((p['comision_id'], p['kind'], p.get('cuota_n')) for p in puntos) == [(1, 'cuota', 2), (22, 'sin_planilla', None)]
    c2 = next(p for p in puntos if p['comision_id'] == 1)
    assert '26 dic 2026' in c2['txt'] and 'US$ 2.187,50' in c2['txt']
    assert viene == []


def test_sin_boton_cargar_planilla_arriba():
    """José (13-dic-2026, 4:19 PM): «mejor quita ese boton». Se quita el botón naranja «+ Cargar planilla» de arriba
    a la derecha en /comisiones. La ruta /comisiones/nueva sigue existiendo y los botones «Cargar planilla» de cada
    operación (subir el PDF) siguen igual."""
    for slug in ('jose', 'ana'):
        h = cliente(slug).get('/comisiones').get_data(as_text=True)
        assert 'com-nueva' not in h and '+ Cargar planilla' not in h and 'href="/comisiones/nueva"' not in h, slug
    assert cliente('jose').get('/comisiones/nueva').status_code == 200


def test_orden_documentos_reserva_planilla_transferencia():
    """José (13-dic-2026, 4:23 PM): primero el documento de reserva, luego la planilla de distribución y por último
    el comprobante de transferencia, en las tarjetas de la lista (Abiertas, Pagadas, Todas) y en el detalle."""
    assert [d[0] for d in appmod.COM_DOCS] == ['reserva', 'planilla', 'transferencia']
    assert [d[1] for d in appmod.COM_DOCS] == ['com_reserva', 'comision', 'com_transf']
    orden_txt = ['Documento de reserva:', 'Planilla de distribución:', 'Comprobante de transferencia:']
    c = cliente('jose')
    for t in ('abiertas', 'pagadas', 'todas'):
        h = c.get(f'/comisiones?t={t}').get_data(as_text=True)
        bloques = h.split('<div class="com-docs">')[1:]
        assert bloques, t
        for b in bloques:
            pos = [b.find(x) for x in orden_txt]
            assert -1 not in pos and pos == sorted(pos), (t, pos)
        assert '>Planilla: <' not in h
    assert 'Cargar planilla de distribución' in c.get('/comisiones?t=abiertas').get_data(as_text=True)
    ids = [r['id'] for r in appmod.q('SELECT id FROM comisiones ORDER BY id', fetch=True)]
    for cid in ids[:3]:
        d = c.get(f'/comisiones/{cid}').get_data(as_text=True)
        pos = [d.find(f'id="doc-{k}"') for k in ('reserva', 'planilla', 'transferencia')]
        assert -1 not in pos and pos == sorted(pos), (cid, pos)
        assert '<b>Planilla de distribución</b>' in d


def test_sin_texto_bajo_titulo_comisiones():
    """José (13-dic-2026, 4:35 PM): «El texto que está debajo del título de comisiones, no quiero ver ese texto ahí.»
    Se quita «Del cierre al pago…» para gestores; el texto bajo «Pendiente» sigue igual."""
    for t in ('abiertas', 'pagadas', 'todas'):
        h = cliente('jose').get(f'/comisiones?t={t}').get_data(as_text=True)
        assert 'Del cierre al pago' not in h, t
        # José (13-dic-2026, 4:40 PM): «quita el texto debajo de pendientes».
        assert 'Cobros vencidos o de hoy y cierres firmados sin cobrar' not in h, t
        assert '<h2>Pendiente</h2>' in h, t
