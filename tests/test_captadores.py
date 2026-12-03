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

def test_captador_rex_5621103112():
    info = _info('Casa en Altamira: Rex 5621103112 (3 hab, 100 m², US$800).')
    cap = info['inmuebles'][0]['captador']
    assert cap['nombre'] == 'Betty Ruth Garcia Quevedo'
    assert cap['oficina'] == 'Reino Real Estate'
    assert cap['telefono'] == '+584241846299'
    assert cap['email'] == 'bettygarcia661@gmail.com'
    assert cap['solo_asesor'] is True


def test_captador_rex_4803364057():
    info = _info('Apartamento: Rex 4803364057 (3 hab, 90 m², US$900).')
    cap = info['inmuebles'][0]['captador']
    assert cap['nombre'] == 'Genesis Castro'
    assert cap['oficina'] == 'HC LUXE HOLDINGS'
    assert cap['telefono'] == '+584127060031'
    assert cap['email'] == 'gcastroluxury@gmail.com'


def test_captador_rex_1764324426():
    info = _info('Apartamento: Rex 1764324426 (3 hab, 90 m², US$900).')
    cap = info['inmuebles'][0]['captador']
    assert cap['nombre'] == 'Yajaira Villamarin'
    assert cap['oficina'] == 'Inverinmuebles'
    assert cap['telefono'] == '+584140278090'
    assert cap['email'] == 'yvillamarin.inverinmuebles@gmail.com'


def test_rex_jm_382_sigue_sin_dato():
    info = _info('Inmueble: Rex JM-382 (3 hab, 80 m², US$700).')
    assert info['inmuebles'][0]['captador'].get('sin_dato') is True


def test_regenerar_csv_no_pisa_entradas_manuales():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
    import regenerar_captadores as reg
    data = {
        'captadores': {
            'wasi 111': {'nombre': 'Del CSV viejo', 'telefono': '1', 'manual': False},
            'wasi 222': {'nombre': 'Manual', 'telefono': '2', 'email': 'a@b.c', 'manual': True},
            'rex 333': {'nombre': 'Rex', 'telefono': '3', 'manual': True},
        }
    }
    filas = [
        {'codigo_wasi': '111', 'aliado': 'Nuevo · Oficina', 'telefono': '9',
         'celular': '', 'correo': 'n@n.com', 'oficina': 'Oficina',
         'tel_oficina': '', 'correo_oficina': ''},
        {'codigo_wasi': '222', 'aliado': 'Otro · X', 'telefono': '000',
         'celular': '', 'correo': 'x@x.com', 'oficina': 'X',
         'tel_oficina': '', 'correo_oficina': ''},
        {'codigo_wasi': '444', 'aliado': 'Agregado · Y', 'telefono': '4',
         'celular': '', 'correo': '', 'oficina': 'Y',
         'tel_oficina': '', 'correo_oficina': ''},
    ]
    out = reg.regenerar(data, filas)['captadores']
    assert out['wasi 111']['nombre'] == 'Nuevo' and out['wasi 111']['telefono'] == '9'
    assert out['wasi 222']['nombre'] == 'Manual' and out['wasi 222']['telefono'] == '2'
    assert out['rex 333']['nombre'] == 'Rex'
    assert out['wasi 444']['nombre'] == 'Agregado'
