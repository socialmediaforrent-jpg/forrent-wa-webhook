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

def test_captador_wasi_10516004_desde_ficha_publica():
    info = _info('La Tahona, Wasi 10516004, US$900/mes, 3 hab, 78 m².')
    cap = info['inmuebles'][0]['captador']
    assert cap['nombre'] == 'ALEJANDRA VERGARA'
    assert cap['telefono'] == '+58 414-1089236'
    assert cap['solo_asesor'] is True
    assert not cap.get('oficina')
    assert not cap.get('email')
    assert cap.get('sin_correo') is True


def test_captador_wasi_10366792_desde_ficha_publica():
    info = _info('Colinas de La Tahona, Wasi 10366792, US$900/mes, 3 hab, 92 m².')
    cap = info['inmuebles'][0]['captador']
    assert cap['nombre'] == 'Marizabet Vera'
    assert cap['telefono'] == '+58 414-9008851'
    assert cap['solo_asesor'] is True
    assert not cap.get('oficina')
    assert not cap.get('email')
    assert cap.get('sin_correo') is True


def test_wasi_10502722_sigue_sin_dato():
    info = _info('El Rosal, Wasi 10502722, US$750/mes, 1 hab, 62 m².')
    assert info['inmuebles'][0]['captador'].get('sin_dato') is True
