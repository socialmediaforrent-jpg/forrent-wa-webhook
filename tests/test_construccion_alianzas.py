"""Submenú Inventario › Construcción de alianzas: asignaciones de asesores externos, aparte de clientes."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from test_bandeja import appmod, cliente, csrf  # noqa: E402
import alianzas_asignaciones as aa  # noqa: E402

URL = '/inventario/construccion-alianzas'
API = '/api/alianza-asignaciones'


def _limpia():
    appmod.q('DELETE FROM alianza_asignaciones')


def _crear(nombre, asesora, **kw):
    d = {'nombre': nombre, 'asesora_slug': asesora, 'telefono': kw.pop('telefono', '0414 5550001')}
    d.update(kw)
    return aa.crear(appmod.q, d, 'test')


def _conteos_clientes():
    out = {}
    for t in ('asesor_clientes', 'asignaciones_notificadas', 'asignacion_fichas'):
        try:
            out[t] = appmod.q(f'SELECT COUNT(*) AS n FROM {t}', fetch=True)[0]['n']
        except Exception:
            out[t] = None
    return out


def test_tabla_existe_y_submenu_en_inventario_y_modulos():
    rows = appmod.q("SELECT name FROM sqlite_master WHERE type='table' AND name='alianza_asignaciones'", fetch=True)
    assert rows
    for u in ('jose', 'luz', 'miriam', 'cristina', 'herlinda', 'ana'):
        assert f'href="{URL}"' in cliente(u).get('/inventario').get_data(as_text=True), u
        assert f'href="{URL}"' in cliente(u).get('/modulos').get_data(as_text=True), u
        assert f'href="{URL}"' in cliente(u).get('/inventario/venezuela-renace').get_data(as_text=True), u
    assert f'href="{URL}"' not in cliente('mercadeo').get('/inventario').get_data(as_text=True)


def test_sin_sesion_redirige_a_login():
    r = appmod.app.test_client().get(URL)
    assert r.status_code in (301, 302) and '/login' in r.headers['Location']


def test_admin_crea_y_asesora_solo_ve_las_suyas():
    _limpia()
    antes = _conteos_clientes()
    adm = cliente('jose')
    assert adm.post(URL + '/nueva', data={'nombre': 'Sin csrf', 'asesora_slug': 'miriam'}).status_code == 400
    r = adm.post(URL + '/nueva', data={'csrf': csrf('jose'), 'nombre': 'Colega Miriam', 'telefono': '0412 1234567',
                                       'asesora_slug': 'miriam', 'inmobiliaria': '', 'palabreo': 'Aceptó que lo llame Miriam'})
    assert r.status_code == 302
    r = adm.post(URL + '/nueva', data={'csrf': csrf('jose'), 'nombre': 'Colega Herlinda', 'asesora_slug': 'herlinda'})
    assert r.status_code == 302
    # nombre en vez de slug
    r = adm.post(URL + '/nueva', data={'csrf': csrf('jose'), 'nombre': 'Sin nombre'})
    assert r.status_code == 400
    h = adm.get(URL).get_data(as_text=True)
    assert 'Colega Miriam' in h and 'Colega Herlinda' in h and 'Desglose por asesora' in h
    assert 'https://wa.me/584121234567' in h and 'Independiente' in h
    hm = cliente('miriam').get(URL).get_data(as_text=True)
    assert 'Colega Miriam' in hm and 'Colega Herlinda' not in hm and 'Desglose por asesora' not in hm
    assert '+ Asignar oportunidad de alianza' not in hm
    hh = cliente('herlinda').get(URL).get_data(as_text=True)
    assert 'Colega Herlinda' in hh and 'Colega Miriam' not in hh
    # filtros admin
    hf = adm.get(URL + '?asesora=herlinda').get_data(as_text=True)
    assert 'Colega Herlinda' in hf and 'Colega Miriam' not in hf
    # la asesora no puede crear
    assert cliente('miriam').get(URL + '/nueva').status_code == 403
    assert _conteos_clientes() == antes


def test_ver_como_asesora():
    _limpia()
    _crear('Colega de Ana', 'ana')
    _crear('Colega de Cristina', 'cristina')
    adm = cliente('jose')
    with adm.session_transaction() as s:
        s['view_as'] = 'ana'
    h = adm.get(URL).get_data(as_text=True)
    assert 'Colega de Ana' in h and 'Colega de Cristina' not in h
    assert 'Desglose por asesora' not in h and '+ Asignar oportunidad de alianza' not in h
    assert adm.get(URL + '/nueva').status_code == 403
    cid = [f for f in aa.listar(appmod.q) if f['nombre'] == 'Colega de Cristina'][0]['id']
    aid = [f for f in aa.listar(appmod.q) if f['nombre'] == 'Colega de Ana'][0]['id']
    assert adm.post(f'{URL}/{cid}/seguimiento', data={'csrf': csrf('ana'), 'estatus': 'contactado'}).status_code == 403
    assert adm.post(f'{URL}/{aid}/seguimiento', data={'csrf': csrf('ana'), 'estatus': 'contactado'}).status_code == 302
    assert aa.uno(appmod.q, aid)['estatus'] == 'contactado'
    j = adm.get(API).get_json()
    assert [a['nombre'] for a in j['asignaciones']] == ['Colega de Ana']


def test_seguimiento_archivar_restaurar_eliminar():
    _limpia()
    aid = _crear('Colega Seguimiento', 'cristina')
    cri = cliente('cristina')
    r = cri.post(f'{URL}/{aid}/seguimiento', data={'csrf': csrf('cristina'), 'estatus': 'en_conversacion',
                                                  'notas': 'Hablamos el lunes', 'permiso_ml': '', 'inmuebles_sumados': ''})
    assert r.status_code == 302
    it = aa.uno(appmod.q, aid)
    assert it['estatus'] == 'en_conversacion' and it['notas'] == 'Hablamos el lunes'
    assert cliente('miriam').post(f'{URL}/{aid}/seguimiento', data={'csrf': csrf('miriam'), 'estatus': 'descartado'}).status_code == 403
    r = cri.post(f'{URL}/{aid}/seguimiento', data={'csrf': csrf('cristina'), 'estatus': 'alianza_concretada',
                                                  'notas': 'Firmó', 'permiso_ml': 'si', 'inmuebles_sumados': '4'})
    it = aa.uno(appmod.q, aid)
    assert it['estatus'] == 'alianza_concretada' and it['permiso_ml'] == 'si' and it['inmuebles_sumados'] == 4
    h = cri.get(URL).get_data(as_text=True)
    assert 'Concretadas' in h
    # asesora no archiva ni edita todo
    assert cri.get(f'{URL}/{aid}/archivar').status_code == 403
    assert cri.get(f'{URL}/{aid}/editar').status_code == 403
    adm = cliente('luz')
    # reasignar
    r = adm.post(f'{URL}/{aid}/editar', data={'csrf': csrf('luz'), 'nombre': 'Colega Seguimiento', 'asesora_slug': 'herlinda',
                                             'estatus': 'alianza_concretada', 'permiso_ml': 'si', 'inmuebles_sumados': '4'})
    assert r.status_code == 302 and aa.uno(appmod.q, aid)['asesora_slug'] == 'herlinda'
    assert adm.get(f'{URL}/{aid}/archivar').status_code == 200
    assert adm.post(f'{URL}/{aid}/archivar', data={'csrf': csrf('luz')}).status_code == 302
    assert aa.uno(appmod.q, aid)['archivado'] == 1
    assert 'Colega Seguimiento' not in cliente('herlinda').get(URL).get_data(as_text=True)
    assert 'Archivadas (1)' in adm.get(URL).get_data(as_text=True)
    assert adm.post(f'{URL}/{aid}/restaurar', data={'csrf': csrf('luz')}).status_code == 302
    assert aa.uno(appmod.q, aid)['archivado'] == 0
    assert adm.post(f'{URL}/{aid}/archivar', data={'csrf': csrf('luz'), 'eliminar': '1'}).status_code == 302
    assert aa.uno(appmod.q, aid) is None
    log = appmod.q('SELECT accion FROM alianza_asignaciones_log WHERE asignacion_id=%s ORDER BY id', (aid,), fetch=True)
    assert [x['accion'] for x in log][-3:] == ['archivar', 'restaurar', 'eliminar']


def test_api_llave_y_sesion(monkeypatch):
    _limpia()
    monkeypatch.setenv('PORTAL_SYNC_KEY', 'llave-caja')
    bot = appmod.app.test_client()
    assert bot.get(API).status_code == 401
    assert bot.get(API, headers={'X-Portal-Sync-Key': 'mala'}).status_code == 401
    h = {'X-Portal-Sync-Key': 'llave-caja'}
    r = bot.post(API, headers=h, json={'nombre': 'Colega API', 'telefono': '+58 424 1112233', 'asesora': 'Miriam Acosta',
                                       'cartera': 'Chacao y Altamira', 'palabreo': 'Receptivo, acepta llamada'})
    assert r.status_code == 201, r.get_data(as_text=True)
    aid = r.get_json()['asignacion']['id']
    assert r.get_json()['asignacion']['asesora_slug'] == 'miriam'
    assert r.get_json()['asignacion']['wa'] == 'https://wa.me/584241112233'
    r = bot.post(API, headers=h, json={'nombre': 'Otra', 'asesora': 'nadie'})
    assert r.status_code == 400
    j = bot.get(API + '?asesora=miriam', headers=h).get_json()
    assert j['admin'] is True and [a['nombre'] for a in j['asignaciones']] == ['Colega API']
    r = bot.patch(f'{API}/{aid}', headers=h, json={'estatus': 'En conversación', 'notas': 'ok'})
    assert r.status_code == 200 and r.get_json()['asignacion']['estatus'] == 'en_conversacion'
    # sesión de asesora: solo las suyas y solo seguimiento
    jm = cliente('miriam').get(API).get_json()
    assert jm['admin'] is False and len(jm['asignaciones']) == 1
    assert cliente('herlinda').get(f'{API}/{aid}').status_code == 404
    assert cliente('miriam').post(API, json={'nombre': 'X', 'asesora': 'miriam', 'csrf': csrf('miriam')}).status_code == 403
    assert cliente('miriam').patch(f'{API}/{aid}', json={'asesora': 'ana', 'csrf': csrf('miriam')}).status_code == 403
    r = cliente('miriam').patch(f'{API}/{aid}', json={'estatus': 'contactado', 'csrf': csrf('miriam')})
    assert r.status_code == 200 and r.get_json()['asignacion']['estatus'] == 'contactado'
    assert cliente('miriam').patch(f'{API}/{aid}', json={'estatus': 'contactado'}).status_code == 400   # sin csrf
    assert cliente('miriam').delete(f'{API}/{aid}', headers={'X-CSRF-Token': csrf('miriam')}).status_code == 403
    r = bot.delete(f'{API}/{aid}', headers=h)
    assert r.status_code == 200 and aa.uno(appmod.q, aid)['archivado'] == 1
    r = bot.patch(f'{API}/{aid}', headers=h, json={'archivado': 0})
    assert aa.uno(appmod.q, aid)['archivado'] == 0
    r = bot.delete(f'{API}/{aid}?definitivo=1', headers=h)
    assert r.status_code == 200 and aa.uno(appmod.q, aid) is None


def test_normalizaciones():
    assert aa.wa_numero('0412-1234567') == '584121234567'
    assert aa.wa_numero('+58 412 1234567') == '584121234567'
    assert aa.normalizar_estatus('En conversación') == 'en_conversacion'
    assert aa.normalizar_permiso('Sí') == 'si'


def test_pantalla_exclusiva_sin_titulo_ni_pestanas_de_inventario():
    """José, 20-dic-2026: quitar «Captaciones For Rent» y las pestañas Inmuebles / Venezuela Renace / Construcción de alianzas."""
    _limpia()
    for u, titulo in (('ana', 'Mis alianzas por construir'), ('jose', 'Construcción de alianzas')):
        h = cliente(u).get(URL).get_data(as_text=True)
        assert '<h1 class="page">Captaciones For Rent</h1>' not in h, u
        assert 'aria-label="Secciones de Inventario"' not in h, u
        assert '<a href="/inventario">Inmuebles</a>' not in h, u
        assert '<a href="/inventario/venezuela-renace">Venezuela Renace</a>' not in h, u
        assert titulo in h, u
    # El acceso desde Inventario (Módulos y pestañas de Inmuebles) sigue existiendo.
    assert f'href="{URL}"' in cliente('ana').get('/modulos').get_data(as_text=True)
    assert f'href="{URL}"' in cliente('ana').get('/inventario').get_data(as_text=True)
