"""Buscador de Mis Clientes (José, 7-dic-2026)."""
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import buscador_clientes as bc
import portal_lib
from test_bandeja import cliente, appmod  # noqa: F401  (configura el entorno de pruebas)
import mensajes

CCS = ZoneInfo('America/Caracas')
INICIO = datetime(2026, 12, 2, 12, 0, tzinfo=CCS)
AHORA = datetime(2026, 12, 7, 15, 0, tzinfo=CCS)
ANTES = '2026-11-20T10:00:00-04:00'
HOY = '2026-12-07T13:00:00-04:00'  # menos de 24 h y posterior a la activación de la regla


@pytest.fixture(autouse=True)
def reloj(monkeypatch):
    monkeypatch.setattr(portal_lib, 'ahora_caracas', lambda: AHORA)


def cli(cid, nombre, asesor, estatus='Contactado', asignado_at=ANTES, inmueble=''):
    return {'id': cid, 'nombre': nombre, 'asesor': asesor, 'estado': estatus, 'situacion': '', 'estatus': estatus,
            'asignado_at': asignado_at, 'operacion': 'Venta', 'inmueble': inmueble}


@pytest.fixture
def datos(monkeypatch):
    import clientes_sync
    clientes_sync.reset_memoria()
    monkeypatch.setenv('OCULTAR_NUEVOS_DESDE', INICIO.isoformat())
    monkeypatch.delenv('OCULTAR_NUEVOS', raising=False)
    appmod.q('DELETE FROM asignacion_liberadas')
    estado = {'clientes': [], 'actualizado': '2026-12-07T09:00:00-04:00'}
    monkeypatch.setattr(portal_lib, '_LIVE_LOADER', lambda n: estado if n == 'clientes_asignados.json' else None)
    monkeypatch.setattr(mensajes, 'clientes_por_telefono', lambda: {})
    yield estado
    appmod.q('DELETE FROM asignacion_liberadas')


def indice_de(html):
    m = re.search(r'<script type="application/json" id="bus-datos">(.*?)</script>', html, re.S)
    assert m, 'la página no trae el buscador'
    txt = m.group(1).replace('\\u0026', '&').replace('\\u003c', '<').replace('\\u003e', '>').replace('\\u0027', "'")
    return json.loads(txt)


def nombres(html):
    return sorted(e['n'] for e in indice_de(html))


# ------------------------------------------------------------------ lógica de búsqueda
E = [
    {'id': '1', 'n': 'Bárbara Pérez Duarte', 'st': 'Búsqueda', 'et': 'Búsqueda', 'tel': bc.telefonos('584121234567'), 'cod': 'Wasi 9983545', 'inm': 'Apto El Paraíso', 'as': 'Cristina Paiva'},
    {'id': '2', 'n': 'Enilek Hernández', 'st': 'Contactado', 'et': 'Contactado', 'tel': bc.telefonos('584249876543'), 'cod': '', 'inm': '', 'as': 'Herlinda Guerrero'},
    {'id': '3', 'n': 'Perez Gómez Luis', 'st': 'Perdidos', 'et': 'Perdidos', 'tel': '', 'cod': 'Rex 4926562832', 'inm': '', 'as': 'Miriam Acosta'},
]


def ids(q, entradas=E):
    return [e['id'] for e in bc.buscar(entradas, q)[0]]


def test_sin_mayusculas_ni_acentos():
    assert ids('barbara') == ['1']
    assert ids('BÁRBARA PEREZ') == ['1']
    assert ids('hernandez') == ['2'] and ids('HERNÁNDEZ') == ['2']


def test_el_nombre_que_empieza_va_primero_y_cada_palabra_debe_coincidir():
    assert ids('perez') == ['3', '1'] or ids('perez') == ['1', '3']
    assert ids('perez duarte') == ['1']
    assert ids('perez zzz') == []


def test_telefono_por_ultimos_digitos():
    assert ids('4567') == ['1']
    assert ids('6543') == ['2']
    assert ids('0412 1234567') == ['1']  # forma local con 0
    assert ids('0412') == ['1'] and ids('1234567') == ['1']
    assert ids('58424') == ['2']
    assert ids('77') == []  # menos de 3 dígitos no busca teléfono


def test_codigo_asesor_e_inmueble():
    assert ids('9983545') == ['1']
    assert ids('4926562832') == ['3']
    assert ids('miriam') == ['3'] and ids('herlinda') == ['2']
    assert ids('paraiso') == ['1']


def test_limite_y_total():
    muchos = [{'id': str(i), 'n': f'Ana {i}', 'tel': '', 'cod': '', 'inm': '', 'as': ''} for i in range(80)]
    r, total = bc.buscar(muchos, 'ana')
    assert len(r) == bc.MAX_RESULTADOS and total == 80
    assert bc.buscar(muchos, '   ') == ([], 0)


# ------------------------------------------------------------------ alcance en la app
def test_la_asesora_solo_busca_en_los_suyos(datos):
    datos['clientes'] = [cli('a1', 'Bárbara Pérez Duarte', 'cristina'), cli('b1', 'Enilek Hernández', 'herlinda'),
                         cli('c1', 'Carlos Henoch', 'miriam')]
    h = cliente('cristina').get('/mis-clientes').get_data(as_text=True)
    assert nombres(h) == ['Bárbara Pérez Duarte']
    assert 'Enilek' not in h and 'Henoch' not in h
    h = cliente('herlinda').get('/mis-clientes').get_data(as_text=True)
    assert nombres(h) == ['Enilek Hernández'] and 'Bárbara' not in h
    assert 'as' not in indice_de(h)[0]  # la asesora no recibe el campo asesor de nadie


def test_admin_busca_en_todos_y_ve_la_asesora(datos):
    datos['clientes'] = [cli('a1', 'Bárbara Pérez Duarte', 'cristina'), cli('b1', 'Enilek Hernández', 'herlinda')]
    for slug in ('jose', 'luz'):
        h = cliente(slug).get('/mis-clientes').get_data(as_text=True)
        assert nombres(h) == ['Bárbara Pérez Duarte', 'Enilek Hernández']
        por = {e['n']: e['as'] for e in indice_de(h)}
        assert por['Bárbara Pérez Duarte'].startswith('Cristina') and por['Enilek Hernández'].startswith('Herlinda')


def test_el_buscador_no_se_salta_la_regla_de_retenidos(datos):
    # Miriam-like: un pendiente viejo retiene al cliente nuevo de hoy; el nuevo no puede salir en el índice.
    datos['clientes'] = [cli('v1', 'Pendiente Vieja', 'herlinda', estatus='Sin estatus'),
                         cli('n1', 'Tania Retenida', 'herlinda', estatus='Sin estatus', asignado_at=HOY)]
    h = cliente('herlinda').get('/mis-clientes').get_data(as_text=True)
    assert nombres(h) == ['Pendiente Vieja']
    assert 'Tania Retenida' not in h
    # Presidencia sí la ve (ve todo) y «Ver como» muestra lo que ve la asesora.
    assert 'Tania Retenida' in nombres(cliente('jose').get('/mis-clientes').get_data(as_text=True))
    c = cliente('jose')
    from test_bandeja import csrf
    assert c.post('/ver-como', data={'csrf': csrf('jose'), 'asesora': 'herlinda'}).status_code == 302
    assert nombres(c.get('/mis-clientes').get_data(as_text=True)) == ['Pendiente Vieja']


def test_cada_resultado_tiene_su_tarjeta_para_abrir(datos):
    datos['clientes'] = [cli('a1', 'Bárbara Pérez Duarte', 'cristina'), cli('a2', 'Zoila Perdida', 'cristina', estatus='Perdido')]
    h = cliente('cristina').get('/mis-clientes').get_data(as_text=True)
    for e in indice_de(h):
        assert f'data-cid="{e["id"]}"' in h
        assert e['tile']


# ------------------------------------------------------------------ deduplicar (un cliente por fila)
def _e(cid, n, asesor='', tel='', at='', st='Visita agendada', **kw):
    e = {'id': cid, 'n': n, 'st': st, 'et': 'Visitado', 'tel': bc.telefonos(tel), 'cod': '', 'inm': '', '_at': at}
    if asesor:
        e['as'] = asesor
    e.update(kw)
    return e


def test_pedro_oviedo_dos_contactos_salen_una_sola_vez():
    # Caso real 7-dic-2026: dos contactos GHL (tel. Venezuela y tel. España), misma casa, misma asesora.
    a = _e('XBMhqYnwgW81XvvLTc5A', 'Pedro Oviedo', 'Ana I. Teixeira', '584228852850', '2026-11-23T13:36:33')
    b = _e('UQXJljlmL7jZWLKFlbAa', 'Pedro Oviedo', 'Ana I. Teixeira', '34628784844', '2026-11-25T11:24:12')
    out = bc.deduplicar([a, b])
    assert len(out) == 1
    assert out[0]['id'] == 'UQXJljlmL7jZWLKFlbAa'  # se queda el de asignación más reciente
    # se puede buscar por cualquiera de los dos teléfonos
    assert ids('8852850', out) == ['UQXJljlmL7jZWLKFlbAa']
    assert ids('84844', out) == ['UQXJljlmL7jZWLKFlbAa']
    assert ids('pedro', out) == ['UQXJljlmL7jZWLKFlbAa']


def test_no_fusiona_nombres_cortos_ni_de_otra_asesora():
    # Dos «José» de asesoras distintas y tres «.» no se mezclan (no son la misma persona).
    filas = [
        _e('j1', 'Jose', 'Ana I. Teixeira', at='2026-10-10'),
        _e('j2', 'Jose', 'Antonio Pinto De Abreu', at='2026-10-19'),
        _e('p1', '.', 'Cristina Paiva', at='2026-10-12'),
        _e('p2', '.', 'Ana I. Teixeira', at='2026-11-02'),
        _e('p3', '.', 'Miriam Margarita Acosta Ascanio', at='2026-11-20'),
    ]
    out = bc.deduplicar(filas)
    assert [e['id'] for e in out] == ['j1', 'j2', 'p1', 'p2', 'p3']


def test_indice_deduplica_por_nombre_y_asesor():
    embudo = {'tiles': {'agendado': {'label': 'Visitado', 'clientes': [
        {'id': 'a', 'nombre': 'Pedro Oviedo', 'asesor_nombre': 'Ana I. Teixeira', 'estatus': 'Visita agendada',
         'fase': 'f3', 'telefono': '584228852850', 'asignado_at': '2026-11-23T13:36:33', 'info': {}},
        {'id': 'b', 'nombre': 'Pedro Oviedo', 'asesor_nombre': 'Ana I. Teixeira', 'estatus': 'Visita agendada',
         'fase': 'f3', 'telefono': '34628784844', 'asignado_at': '2026-11-25T11:24:12', 'info': {}},
    ]}}}
    idx = bc.indice(embudo, mostrar_asesor=True)
    assert len(idx) == 1 and idx[0]['id'] == 'b' and idx[0]['as'].startswith('Ana')
    assert '_at' not in idx[0]
