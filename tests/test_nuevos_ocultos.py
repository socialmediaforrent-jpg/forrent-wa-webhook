"""Clientes nuevos ocultos hasta que la asesora tenga 0 clientes sin estatus (José, 2-dic-2026)."""
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

import portal_lib
import visibilidad
from test_bandeja import cliente, csrf, appmod  # noqa: F401  (configura el entorno de pruebas)
import mensajes

CCS = ZoneInfo('America/Caracas')
INICIO = datetime(2026, 12, 2, 12, 0, tzinfo=CCS)
ANTES = '2026-11-20T10:00:00-04:00'  # más de 24 h antes de cualquier hoy de la prueba
DESPUES = '2026-12-02T13:00:00-04:00'
DESPUES2 = '2026-12-02T14:00:00-04:00'
AHORA = datetime(2026, 12, 2, 15, 0, tzinfo=CCS)  # reloj fijo: DESPUES y DESPUES2 llevan menos de 24 h; ANTES, más


@pytest.fixture(autouse=True)
def reloj_fijo(monkeypatch):
    monkeypatch.setattr(portal_lib, 'ahora_caracas', lambda: AHORA)


def cli(cid, nombre, asesor='herlinda', estatus='Sin estatus', asignado_at=ANTES, **kw):
    d = {'id': cid, 'nombre': nombre, 'asesor': asesor, 'estado': estatus, 'situacion': '', 'estatus': estatus,
         'asignado_at': asignado_at, 'operacion': 'Alquiler'}
    d.update(kw)
    return d


# ------------------------------------------------------------------ regla pura
def part(items, lib=(), inicio=INICIO, now=None):
    return visibilidad.particionar(items, set(lib), inicio, now=now)


def ids(lst):
    return [c['id'] for c in lst]


def test_sin_pendientes_viejos_los_nuevos_se_ven_y_se_liberan():
    r = part([cli('n1', 'Nuevo', asignado_at=DESPUES), cli('v1', 'Con estatus', estatus='Contactado')])
    assert ids(r['visibles']) == ['n1', 'v1'] and r['ocultos'] == [] and r['a_liberar'] == ['n1']


def test_con_un_pendiente_anterior_los_nuevos_se_ocultan_y_el_pendiente_viejo_sigue_visible():
    r = part([cli('v1', 'Viejo sin estatus'), cli('n1', 'Nuevo', asignado_at=DESPUES), cli('n2', 'Nuevo 2', asignado_at=DESPUES2)])
    assert ids(r['visibles']) == ['v1']
    assert ids(r['ocultos']) == ['n1', 'n2'] and r['pendientes'] == 1 and r['a_liberar'] == []


def test_los_viejos_nunca_se_ocultan_aunque_haya_muchos_pendientes():
    viejos = [cli(f'v{i}', f'Viejo {i}') for i in range(5)]
    r = part(viejos)
    assert len(r['visibles']) == 5 and r['ocultos'] == [] and r['pendientes'] == 5


def test_nuevo_con_avance_real_se_ve_siempre():
    r = part([cli('v1', 'Viejo'), cli('n1', 'Nuevo contactado', estatus='Contactado', asignado_at=DESPUES)])
    assert ids(r['visibles']) == ['v1', 'n1'] and r['ocultos'] == []


@pytest.mark.parametrize('estatus', ['Sin estatus', 'Nuevo', 'No contactado', 'ASIGNADO', ''])
def test_estos_estatus_cuentan_como_sin_estatus(estatus):
    r = part([cli('v1', 'Viejo', estatus=estatus), cli('n1', 'Nuevo', asignado_at=DESPUES)])
    assert ids(r['ocultos']) == ['n1'] and r['pendientes'] == 1


def test_perdido_no_cuenta_como_pendiente():
    r = part([cli('p1', 'Perdido', estatus='Perdido', estado='Perdido'), cli('n1', 'Nuevo', asignado_at=DESPUES)])
    assert r['ocultos'] == [] and r['a_liberar'] == ['n1']


def test_liberado_con_menos_de_24h_no_cuenta_como_pendiente_ni_bloquea_a_los_siguientes():
    items = [cli('n1', 'Liberado', asignado_at=DESPUES), cli('n2', 'Llegó después', asignado_at=DESPUES2)]
    r = part(items, lib={'n1'})
    assert ids(r['visibles']) == ['n1', 'n2'] and r['ocultos'] == [] and r['pendientes'] == 0
    assert r['a_liberar'] == ['n2']


def test_liberado_que_cumple_24h_sin_avance_es_pendiente_sigue_visible_y_bloquea_a_los_siguientes():
    manana = datetime(2026, 12, 3, 15, 0, tzinfo=CCS)  # n1 lleva 26 h; n2 (llegó a las 13:00 del 3-dic) menos de 24 h
    items = [cli('n1', 'Liberado', asignado_at=DESPUES), cli('n2', 'Llegó después', asignado_at='2026-12-03T13:00:00-04:00')]
    r = part(items, lib={'n1'}, now=manana)
    assert ids(r['visibles']) == ['n1'] and ids(r['ocultos']) == ['n2'] and r['pendientes'] == 1


def test_sin_liberacion_previa_un_pendiente_de_24h_ya_retiene_a_los_nuevos():
    # Caso Miriam/Reinelio: asignado hace más de 24 h, nunca hubo liberaciones.
    r = part([cli('r1', 'Reinelio', asignado_at=DESPUES), cli('n2', 'Nuevo', asignado_at='2026-12-03T13:00:00-04:00')],
             now=datetime(2026, 12, 3, 15, 0, tzinfo=CCS))
    assert ids(r['visibles']) == ['r1'] and ids(r['ocultos']) == ['n2'] and r['pendientes'] == 1


def test_candidato_de_24h_o_mas_sin_avance_no_se_oculta_es_el_pendiente():
    r = part([cli('r1', 'Reinelio', asignado_at=DESPUES)], now=datetime(2026, 12, 3, 15, 0, tzinfo=CCS))
    assert ids(r['visibles']) == ['r1'] and r['ocultos'] == [] and r['pendientes'] == 1 and r['a_liberar'] == []


def test_limite_exacto_de_24h_cuenta_como_pendiente_y_antes_no():
    desde = '2026-12-02T13:00:00-04:00'
    justo = datetime(2026, 12, 3, 13, 0, tzinfo=CCS)
    assert part([cli('a', 'A', asignado_at=desde)], now=justo)['pendientes'] == 1
    assert part([cli('a', 'A', asignado_at=desde)], now=datetime(2026, 12, 3, 12, 59, tzinfo=CCS))['pendientes'] == 0


def test_retenido_que_cumple_24h_pasa_a_ser_pendiente_y_se_ve():
    items = [cli('v1', 'Viejo'), cli('n1', 'Retenido', asignado_at=DESPUES)]
    assert ids(part(items)['ocultos']) == ['n1']
    r = part(items, now=datetime(2026, 12, 3, 14, 0, tzinfo=CCS))
    assert r['ocultos'] == [] and r['pendientes'] == 2


def test_al_llegar_a_cero_pendientes_se_liberan_todos_los_retenidos():
    items = [cli('v1', 'Viejo', estatus='Contactado'), cli('n1', 'Ret 1', asignado_at=DESPUES), cli('n2', 'Ret 2', asignado_at=DESPUES2)]
    r = part(items)
    assert r['ocultos'] == [] and r['a_liberar'] == ['n1', 'n2']


def test_sin_fecha_o_sin_id_nunca_se_oculta():
    r = part([cli('v1', 'Viejo'), cli('n1', 'Sin fecha', asignado_at=''), cli('', 'Sin id', asignado_at=DESPUES)])
    assert r['ocultos'] == [] and len(r['visibles']) == 3


def test_regla_apagada_no_oculta():
    r = visibilidad.particionar([cli('v1', 'Viejo'), cli('n1', 'Nuevo', asignado_at=DESPUES)], set(), None)
    assert ids(r['visibles']) == ['v1', 'n1'] and r['ocultos'] == []


def test_aviso_sin_datos_de_cliente():
    r = part([cli('v1', 'Viejo'), cli('v2', 'Viejo 2'), cli('n1', 'María Secreta', asignado_at=DESPUES),
              cli('n2', 'Pedro Secreto', asignado_at=DESPUES2)])
    a = visibilidad.aviso(r)
    assert a['texto'] == 'Tienes 2 clientes nuevos esperando. Pon el estatus a tus 2 clientes pendientes para verlos.'
    assert a['href'] == '/mis-clientes?e=sin_estatus'
    assert 'Secret' not in json.dumps(a)
    r1 = part([cli('v1', 'Viejo'), cli('n1', 'Nuevo', asignado_at=DESPUES)])
    assert visibilidad.aviso(r1)['texto'] == 'Tienes 1 cliente nuevo esperando. Pon el estatus a tu cliente pendiente para verlo.'
    assert visibilidad.aviso(part([cli('v1', 'Viejo')])) is None


# ------------------------------------------------------------------ en la app
@pytest.fixture
def datos(monkeypatch):
    import clientes_sync
    clientes_sync.reset_memoria()
    monkeypatch.setenv('OCULTAR_NUEVOS_DESDE', INICIO.isoformat())
    monkeypatch.delenv('OCULTAR_NUEVOS', raising=False)
    appmod.q('DELETE FROM asignacion_liberadas')
    estado = {'clientes': [], 'actualizado': '2026-12-02T13:30:00-04:00'}

    def loader(name):
        return estado if name == 'clientes_asignados.json' else None

    monkeypatch.setattr(portal_lib, '_LIVE_LOADER', loader)
    monkeypatch.setattr(mensajes, 'clientes_por_telefono', lambda: {})
    yield estado
    appmod.q('DELETE FROM asignacion_liberadas')


def lista(slug, ruta='/mis-clientes'):
    return cliente(slug).get(ruta).get_data(as_text=True)


def liberadas():
    return [r['cliente_id'] for r in appmod.q('SELECT cliente_id FROM asignacion_liberadas', fetch=True)]


def test_la_asesora_no_ve_al_nuevo_mientras_tenga_pendientes(datos):
    datos['clientes'] = [cli('v1', 'Pendiente Vieja'), cli('n1', 'Tania Nueva', asignado_at=DESPUES)]
    html = lista('herlinda')
    assert 'Pendiente Vieja' in html
    assert 'Tania Nueva' not in html
    assert 'Tienes 1 cliente nuevo esperando. Pon el estatus a tu cliente pendiente para verlo.' in html
    assert 'href="/mis-clientes?e=sin_estatus"' in html
    assert liberadas() == []


def test_al_llegar_a_cero_aparecen_y_quedan_liberados(datos):
    datos['clientes'] = [cli('v1', 'Pendiente Vieja'), cli('n1', 'Tania Nueva', asignado_at=DESPUES)]
    assert 'Tania Nueva' not in lista('herlinda')
    datos['clientes'][0].update(estatus='Contactado', estado='Contactado')  # puso el estatus
    html = lista('herlinda')
    assert 'Tania Nueva' in html and 'Pendiente Vieja' in html
    assert 'clientes nuevos esperando' not in html and 'cliente nuevo esperando' not in html
    assert liberadas() == ['n1']


def test_liberado_no_se_vuelve_a_ocultar_y_el_siguiente_espera(datos, monkeypatch):
    datos['clientes'] = [cli('n1', 'Tania Nueva', asignado_at=DESPUES)]
    assert 'Tania Nueva' in lista('herlinda')  # 0 pendientes: se libera
    # Con menos de 24 h sin avance, Tania liberada no cuenta como pendiente: la siguiente se ve.
    datos['clientes'].append(cli('n2', 'Carolina Siguiente', asignado_at=DESPUES2))
    assert 'Carolina Siguiente' in lista('herlinda')
    # Al día siguiente Tania cumple 24 h sin avance: es pendiente, sigue visible y la nueva espera.
    manana = datetime(2026, 12, 3, 14, 30, tzinfo=CCS)
    monkeypatch.setattr(portal_lib, 'ahora_caracas', lambda: manana)
    datos['clientes'].append(cli('n3', 'Nueva de Hoy', asignado_at='2026-12-03T13:00:00-04:00'))
    html = lista('herlinda')
    assert 'Tania Nueva' in html            # sigue sin estatus, pero ya estaba liberada
    assert 'Nueva de Hoy' not in html       # hasta que Tania (y Carolina) tengan estatus
    for c in datos['clientes'][:2]:
        c.update(estatus='Buscando', estado='Buscando')
    assert 'Nueva de Hoy' in lista('herlinda')


def test_los_anteriores_a_la_activacion_siguen_visibles(datos):
    datos['clientes'] = [cli(f'v{i}', f'Antigua {i}') for i in range(3)] + [cli('n1', 'Tania Nueva', asignado_at=DESPUES)]
    html = lista('herlinda')
    assert all(f'Antigua {i}' in html for i in range(3))
    assert 'Tienes 1 cliente nuevo esperando. Pon el estatus a tus 3 clientes pendientes para verlo.' in html


def test_ficha_y_cambio_de_estatus_del_oculto_dan_403(datos):
    datos['clientes'] = [cli('v1', 'Pendiente Vieja'), cli('n1', 'Tania Nueva', asignado_at=DESPUES)]
    c = cliente('herlinda')
    f = {'csrf': csrf('herlinda'), 'estado': 'En proceso', 'situacion': 'Contactado'}
    assert c.post('/asesor/asignados/n1/situacion', data=f).status_code == 403
    assert c.post('/asesor/asignados/n1/cierre', data={'csrf': csrf('herlinda')}).status_code == 403
    assert 'Tania Nueva' not in c.get('/mis-clientes?abrir=n1').get_data(as_text=True)


def test_admin_ve_todo_y_no_escribe(datos):
    datos['clientes'] = [cli('v1', 'Pendiente Vieja'), cli('n1', 'Tania Nueva', asignado_at=DESPUES)]
    for slug in ('jose', 'luz'):  # Luz es admin
        html = lista(slug)
        assert 'Tania Nueva' in html and 'Pendiente Vieja' in html
        assert 'cliente nuevo esperando' not in html
    assert liberadas() == []


def test_ver_como_muestra_lo_que_ve_la_asesora_y_no_libera(datos):
    datos['clientes'] = [cli('v1', 'Pendiente Vieja'), cli('n1', 'Tania Nueva', asignado_at=DESPUES)]
    c = cliente('jose')
    assert c.post('/ver-como', data={'csrf': csrf('jose'), 'asesora': 'herlinda'}).status_code == 302
    html = c.get('/mis-clientes').get_data(as_text=True)
    assert 'Pendiente Vieja' in html and 'Tania Nueva' not in html
    assert 'cliente nuevo esperando' in html
    # Con 0 pendientes, «ver como» los muestra pero no guarda la liberación (solo la asesora la guarda).
    datos['clientes'][0].update(estatus='Contactado', estado='Contactado')
    assert 'Tania Nueva' in c.get('/mis-clientes').get_data(as_text=True)
    assert liberadas() == []
    assert 'Tania Nueva' in lista('herlinda') and liberadas() == ['n1']


def test_el_lider_ve_todo_de_su_equipo_en_solo_lectura(datos):
    datos['clientes'] = [cli('v1', 'Pendiente Vieja'), cli('n1', 'Tania Nueva', asignado_at=DESPUES)]
    assert 'Tania Nueva' not in lista('herlinda')
    html = lista('ana', '/mis-clientes/equipo/herlinda')
    assert 'Tania Nueva' in html and 'Pendiente Vieja' in html
    assert 'cliente nuevo esperando' not in html


def test_la_regla_aplica_a_cada_asesora_por_separado(datos):
    datos['clientes'] = [cli('v1', 'Pendiente Herlinda'), cli('n1', 'Nuevo de Herlinda', asignado_at=DESPUES),
                         cli('n2', 'Nuevo de Cristina', asesor='cristina', asignado_at=DESPUES)]
    assert 'Nuevo de Cristina' in lista('cristina')       # Cristina no tiene pendientes
    assert 'Nuevo de Herlinda' not in lista('herlinda')


def test_visitas_y_ofertas_no_listan_al_oculto(datos):
    datos['clientes'] = [cli('v1', 'Pendiente Vieja'), cli('n1', 'Tania Nueva', asignado_at=DESPUES)]
    nombres = [c['nombre'] for c in appmod._clientes_estatus('herlinda')[0]]
    assert nombres == ['Pendiente Vieja']
    assert [c['nombre'] for c in appmod._clientes_estatus('herlinda', ocultar=False)[0]] == ['Pendiente Vieja', 'Tania Nueva']
    for ruta in ('/visitas', '/ofertas'):
        assert 'Tania Nueva' not in lista('herlinda', ruta)


def test_mensajes_no_muestra_el_chat_del_oculto(datos, monkeypatch):
    t_v, t_n = '584121111111', '584122222222'
    monkeypatch.setattr(mensajes, 'clientes_por_telefono', lambda: {
        t_v: [{'id': 'v1', 'nombre': 'Pendiente Vieja', 'asesor': 'herlinda', 'asignado_at': ANTES, 'en_ejercicio': True}],
        t_n: [{'id': 'n1', 'nombre': 'Tania Nueva', 'asesor': 'herlinda', 'asignado_at': DESPUES, 'en_ejercicio': True}],
    })
    datos['clientes'] = [cli('v1', 'Pendiente Vieja'), cli('n1', 'Tania Nueva', asignado_at=DESPUES)]
    u = portal_lib.user_by_username('herlinda')
    assert appmod._visibles_mensajes(u) == {t_v}
    datos['clientes'][0].update(estatus='Contactado', estado='Contactado')
    assert appmod._visibles_mensajes(u) == {t_v, t_n}
    assert appmod._visibles_mensajes(portal_lib.user_by_username('jose')) is None


def test_apagado_de_emergencia(datos, monkeypatch):
    datos['clientes'] = [cli('v1', 'Pendiente Vieja'), cli('n1', 'Tania Nueva', asignado_at=DESPUES)]
    monkeypatch.setenv('OCULTAR_NUEVOS', '0')
    html = lista('herlinda')
    assert 'Tania Nueva' in html and 'esperando' not in html


def test_si_falla_la_regla_no_se_oculta_nada(datos, monkeypatch):
    datos['clientes'] = [cli('v1', 'Pendiente Vieja'), cli('n1', 'Tania Nueva', asignado_at=DESPUES)]

    def boom(*a, **k):
        raise RuntimeError('base caída')

    monkeypatch.setattr(visibilidad, 'aplicar', boom)
    html = lista('herlinda')
    assert 'Tania Nueva' in html and 'Pendiente Vieja' in html


def test_fecha_de_activacion_se_fija_una_vez_en_la_base(monkeypatch):
    monkeypatch.delenv('OCULTAR_NUEVOS_DESDE', raising=False)
    primera = appmod.q("SELECT valor FROM regla_config WHERE clave='ocultar_nuevos_desde'", fetch=True)
    assert len(primera) == 1
    visibilidad.init(appmod.q)  # arrancar otra vez no la cambia
    segunda = appmod.q("SELECT valor FROM regla_config WHERE clave='ocultar_nuevos_desde'", fetch=True)
    assert segunda == primera
    d = visibilidad.desde(appmod.q)
    assert d is not None and d <= datetime.now(timezone.utc)
    # Lo asignado antes de ese instante no se oculta.
    assert part([cli('v1', 'Viejo'), cli('v2', 'Asignado antes', asignado_at='2026-11-25T09:00:00-04:00')], inicio=d)['ocultos'] == []


def test_el_aviso_push_no_lleva_datos_del_cliente(monkeypatch):
    import push
    enviados = []
    monkeypatch.setenv('VAPID_PUBLIC_KEY', 'x')
    monkeypatch.setenv('VAPID_PRIVATE_KEY', 'y')
    monkeypatch.setattr(push, '_enviar_uno', lambda info, payload: enviados.append(json.loads(payload)) or 201)
    appmod.q('DELETE FROM push_subs'); appmod.q('DELETE FROM push_asig_vistas')
    appmod.q("INSERT INTO push_subs (asesor_slug, endpoint, p256dh, auth, created_at) VALUES ('herlinda', 'https://x.example/1', 'p', 'a', 'x')")
    push.revisar_asignaciones(appmod.q, [cli('v1', 'Vieja')])
    push.revisar_asignaciones(appmod.q, [cli('v1', 'Vieja'), cli('n1', 'Tania Nueva', asignado_at=DESPUES)])
    assert len(enviados) == 1
    assert 'Tania' not in json.dumps(enviados[0]) and 'n1' not in enviados[0]['url']
    appmod.q('DELETE FROM push_subs'); appmod.q('DELETE FROM push_asig_vistas')


# ------------------------------------------------------------------ 2-dic-2026 9:10 AM: Carolina y Valeria se veían
# Causa: crm._iso_asignado cortaba la zona de «2026-12-02T09:08:46-05:00» (hora de la caja, Toronto) y la app la leía
# como hora de Caracas, una hora antes de lo real: quedaba antes de la activación (13:53 UTC) y se tomaba por «anterior».
ACTIVACION_PROD = datetime(2026, 12, 2, 8, 53, tzinfo=ZoneInfo('America/Toronto'))  # 13:53 UTC
RAW_CAROLINA = '2026-12-02T09:08:46-05:00'
RAW_VALERIA = '2026-12-02T09:08:37-05:00'


def test_iso_asignado_respeta_la_zona_del_texto():
    import crm
    assert crm._iso_asignado(RAW_CAROLINA) == '2026-12-02T10:08:46'          # Caracas = UTC-4
    assert crm._iso_asignado('2026-12-02T14:08:46Z') == '2026-12-02T10:08:46'
    assert crm._iso_asignado('2026-12-02 09:08:46.5-05:00') == '2026-12-02T10:08:46'
    # Sin zona se sigue entendiendo como Caracas; solo fecha, igual.
    assert crm._iso_asignado('2026-12-02T09:08:46') == '2026-12-02T09:08:46'
    assert crm._iso_asignado('2026-11-05') == '2026-11-05'
    assert crm._iso_asignado('', datetime(2026, 12, 2, 14, 8, 46, tzinfo=timezone.utc)) == '2026-12-02T10:08:46'


def test_asignado_a_las_9_08_toronto_es_nuevo_tras_activar_a_las_8_53():
    import crm
    items = [cli('v1', 'Pendiente Vieja'),
             cli('n1', 'con todos los santos', estatus='ASIGNADO', estado='ASIGNADO',
                 asignado_at=crm._iso_asignado(RAW_CAROLINA))]
    r = visibilidad.particionar(items, set(), ACTIVACION_PROD)
    assert ids(r['ocultos']) == ['n1'] and ids(r['visibles']) == ['v1']
    # Y uno asignado antes de activar (7:50 Toronto, Tania) sigue visible.
    tania = cli('t1', 'Tania Godoy', estatus='ASIGNADO', estado='ASIGNADO', asignado_at=crm._iso_asignado('2026-12-02T07:50:20-05:00'))
    assert visibilidad.particionar([cli('v1', 'Vieja'), tania], set(), ACTIVACION_PROD)['ocultos'] == []


def test_ver_como_ana_no_muestra_a_carolina_asignada_con_hora_de_toronto(datos, monkeypatch):
    import crm
    monkeypatch.setenv('OCULTAR_NUEVOS_DESDE', ACTIVACION_PROD.isoformat())
    datos['clientes'] = [
        cli('v1', 'Pendiente Vieja de Ana', asesor='ana'),
        cli('c1397', 'con todos los santos', asesor='ana', estatus='ASIGNADO', estado='ASIGNADO',
            asignado_at=crm._iso_asignado(RAW_CAROLINA)),
        cli('c1396', 'Valeria Graterol', asesor='ireida', estatus='ASIGNADO', estado='ASIGNADO',
            asignado_at=crm._iso_asignado(RAW_VALERIA)),
        cli('i1', 'Pendiente Vieja de Ireida', asesor='ireida'),
    ]
    c = cliente('jose')
    assert c.post('/ver-como', data={'csrf': csrf('jose'), 'asesora': 'ana'}).status_code == 302
    html = c.get('/mis-clientes').get_data(as_text=True)
    assert 'Pendiente Vieja de Ana' in html and 'con todos los santos' not in html
    assert 'cliente nuevo esperando' in html
    # La ficha abierta por enlace directo tampoco la muestra, ni se puede actualizar su situación.
    assert 'con todos los santos' not in c.get('/mis-clientes?abrir=c1397').get_data(as_text=True)
    token = portal_lib.csrf_token(portal_lib.user_by_username('ana'))
    assert c.post('/asesor/asignados/c1397/situacion', data={'csrf': token, 'estado': 'En proceso', 'situacion': 'Contactado'}).status_code == 403
    assert c.post('/volver-a-mi-cuenta', data={'csrf': csrf('jose')}).status_code == 302
    c2 = cliente('ireida')
    assert 'Valeria Graterol' not in c2.get('/mis-clientes').get_data(as_text=True)
    assert liberadas() == []


# ------------------------------------------------------------------ endpoint de solo lectura /admin/retenidos
LLAVE = 'llave-retenidos-test'


def _get(monkeypatch, url='/admin/retenidos', llave=LLAVE):
    monkeypatch.setenv('PORTAL_SYNC_KEY', LLAVE)
    h = {'X-Portal-Sync-Key': llave} if llave is not None else {}
    return appmod.app.test_client().get(url, headers=h)


def test_endpoint_exige_la_llave(datos, monkeypatch):
    assert _get(monkeypatch, llave=None).status_code == 403
    assert _get(monkeypatch, llave='otra').status_code == 403
    monkeypatch.delenv('PORTAL_SYNC_KEY', raising=False)
    assert appmod.app.test_client().get('/admin/retenidos', headers={'X-Portal-Sync-Key': 'x'}).status_code == 503


def test_endpoint_devuelve_por_asesora_pendientes_retenidos_y_liberaciones(datos, monkeypatch):
    datos['clientes'] = [
        cli('v1', 'Pendiente de Herlinda'), cli('n1', 'Nuevo de Herlinda', asignado_at=DESPUES),
        cli('n2', 'Otro Nuevo de Herlinda', asignado_at=DESPUES2),
        cli('c1', 'Nuevo de Cristina', asesor='cristina', asignado_at=DESPUES),
        cli('m1', 'Miriam con avance', asesor='miriam', estatus='Contactado'),
    ]
    appmod.q('INSERT INTO asignacion_liberadas (asesor_slug, cliente_id, liberada_at) VALUES (%s,%s,%s)',
             ('cristina', 'x9', '2026-12-02T18:00:00+00:00'))
    r = _get(monkeypatch)
    assert r.status_code == 200
    d = r.get_json()
    a = d['asesoras']
    assert d['activa'] is True
    assert (a['herlinda']['sin_estatus_24h'], a['herlinda']['retenidos'], a['herlinda']['nuevas_menos_24h']) == (1, 2, 2)
    assert (a['cristina']['sin_estatus_24h'], a['cristina']['retenidos']) == (0, 0)
    assert a['cristina']['liberaciones']['total'] == 1
    assert a['cristina']['liberaciones']['ultimas'][0]['cliente_id'] == 'x9'
    assert (a['miriam']['sin_estatus_24h'], a['miriam']['retenidos']) == (0, 0)
    assert 'pendientes_detalle' not in a['herlinda']
    appmod.q('DELETE FROM asignacion_liberadas')


def test_endpoint_no_libera_ni_escribe_y_filtra_asesoras_y_detalle(datos, monkeypatch):
    datos['clientes'] = [cli('n1', 'Tania Nueva', asignado_at=DESPUES), cli('v2', 'Vieja', asesor='cristina')]
    d = _get(monkeypatch, '/admin/retenidos?asesoras=herlinda,cristina&detalle=1').get_json()
    assert set(d['asesoras']) == {'herlinda', 'cristina'}
    assert d['asesoras']['herlinda']['retenidos'] == 0  # 0 pendientes: no hay nada retenido
    assert d['asesoras']['cristina']['pendientes_detalle'][0]['id'] == 'v2'
    assert liberadas() == []  # consultar no libera


def test_endpoint_sin_clientes_de_una_asesora_pedida_devuelve_ceros(datos, monkeypatch):
    d = _get(monkeypatch, '/admin/retenidos?asesoras=miriam').get_json()
    assert d['asesoras']['miriam']['sin_estatus_24h'] == 0 and d['asesoras']['miriam']['retenidos'] == 0


def test_endpoint_con_la_regla_apagada_no_reporta_retenidos(datos, monkeypatch):
    monkeypatch.setenv('OCULTAR_NUEVOS', '0')
    datos['clientes'] = [cli('v1', 'Vieja'), cli('n1', 'Nuevo', asignado_at=DESPUES)]
    d = _get(monkeypatch).get_json()
    assert d['activa'] is False and d['asesoras']['herlinda']['retenidos'] == 0
    assert d['asesoras']['herlinda']['sin_estatus_24h'] == 1
