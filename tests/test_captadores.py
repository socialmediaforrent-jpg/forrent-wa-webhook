import asignacion_info, captadores


def _info(txt):
    return asignacion_info.parse_asignacion({'inmueble': txt, 'operacion': 'alquiler'})


def test_captador_por_codigo_wasi_10524405():
    info = _info('Consultó el apartamento en El Bosque, Wasi 10524405, US$840/mes, 3 hab, 105 m².')
    cap = info['inmuebles'][0]['captador']
    assert cap['nombre'] == 'Gustavo Karam'
    assert cap['oficina'] == 'RE/MAX Escala'
    assert cap['telefono'] == '+58 414-2742080'
    assert cap['email'] == 'gkaram@escala.remax.com.ve'
    assert cap['solo_asesor'] is True


def test_sin_dato_si_no_hay_registro():
    info = _info('Casa en Altamira: Rex 999999999 (3 hab, 100 m², US$800).')
    assert info['inmuebles'][0]['captador']['sin_dato'] is True


def test_la_nota_manda_sobre_el_registro():
    cap = {'inmuebles': [{'codigos': [{'fuente': 'wasi', 'codigo': '10524405'}],
                          'captador': {'nombre': 'Otro', 'telefono': '+58 412-0000000'}}]}
    r = captadores.completar(cap)['inmuebles'][0]['captador']
    assert r['nombre'] == 'Otro' and r['telefono'] == '+58 412-0000000' and r['email']
