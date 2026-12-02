"""Una sola lista de Ofertas: un cliente aparece una vez, el registro gana sobre el estatus."""
from test_bandeja import appmod  # noqa: F401 — configura el entorno de prueba


def test_registrada_gana_y_estatus_es_badge():
    regs = [{
        'id': 3, 'cliente': 'Claudio Sogne', 'cliente_id': 'QxV',
        'inmueble': '6G Apamate', 'monto': 'USD 60.000', 'fecha': '2026-11-29',
        'tipo': 'realizada', 'n_adjuntos': 1, 'nota': 'x',
    }]
    de = [{
        'id': 'QxV', 'nombre': 'Claudio Sogne',
        'inmueble': 'Visita de COMPRA por ALIANZA…', 'estatus': 'Oferta realizada',
    }]
    filas = appmod._ofertas_unificadas(regs, de)
    assert len(filas) == 1
    f = filas[0]
    assert f['origen'] == 'registrada'
    assert f['inmueble'] == '6G Apamate'
    assert f['monto'] == 'USD 60.000'
    assert f['fecha'] == '2026-11-29'
    assert f['estatus_cli'] == 'Oferta realizada'


def test_match_por_nombre_si_no_hay_id_en_la_oferta():
    regs = [{
        'id': 1, 'cliente': 'Erick Tropiano', 'cliente_id': '',
        'inmueble': 'Rex JF-AP97', 'monto': 'USD 90.000', 'fecha': '2026-11-27',
        'tipo': 'realizada', 'n_adjuntos': 1, 'nota': '',
    }]
    de = [{
        'id': 'abc', 'nombre': 'ERICK  TROPIANO',
        'inmueble': 'Rex JF-AP97 Sabana Grande', 'estatus': 'Oferta realizada',
    }]
    filas = appmod._ofertas_unificadas(regs, de)
    assert len(filas) == 1
    assert filas[0]['estatus_cli'] == 'Oferta realizada'
    assert filas[0]['cliente_id'] == 'abc'
    assert filas[0]['inmueble'] == 'Rex JF-AP97'


def test_solo_estatus_aparece_sin_registrar_al_final():
    regs = [{
        'id': 2, 'cliente': 'Cliente de prueba A', 'cliente_id': '',
        'inmueble': 'Apto prueba', 'monto': 'USD 1', 'fecha': '2026-11-29',
        'tipo': 'realizada', 'n_adjuntos': 0, 'nota': '',
    }]
    de = [
        {'id': 'b', 'nombre': 'Cliente de prueba B', 'inmueble': 'Otro', 'estatus': 'Oferta realizada'},
        {'id': 'a', 'nombre': 'Cliente de prueba A', 'inmueble': 'Apto prueba', 'estatus': 'Oferta realizada'},
    ]
    filas = appmod._ofertas_unificadas(regs, de)
    assert [f['cliente'] for f in filas] == ['Cliente de prueba A', 'Cliente de prueba B']
    assert filas[0]['origen'] == 'registrada' and filas[0]['estatus_cli'] == 'Oferta realizada'
    assert filas[1]['origen'] == 'sin_registrar' and filas[1]['estatus_cli'] == 'Oferta realizada'
    assert not filas[1]['monto'] and not filas[1]['id']


def test_varias_ofertas_mismo_cliente_quedan_en_otras():
    regs = [
        {'id': 5, 'cliente': 'Ana Z', 'cliente_id': 'z', 'inmueble': 'Nuevo', 'monto': '2', 'fecha': '2026-11-29', 'tipo': 'realizada'},
        {'id': 4, 'cliente': 'Ana Z', 'cliente_id': 'z', 'inmueble': 'Viejo', 'monto': '1', 'fecha': '2026-11-20', 'tipo': 'recibida'},
    ]
    filas = appmod._ofertas_unificadas(regs, [])
    assert len(filas) == 1
    assert filas[0]['id'] == 5
    assert [x['id'] for x in filas[0]['otras']] == [4]
