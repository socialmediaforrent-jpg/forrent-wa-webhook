import asignacion_info as A

NOTA_PC = ("Consulta Punta Cerradora por rueda propia de Consulta PC a Herlinda Guerrero. Cliente directa. "
           "Canal WhatsApp +58 412-0000000. Casa en venta en Potro Redondo, El Hatillo: Rex 5712510401 "
           "(MLV-1033062630), US$150.000, 3 habitaciones, 4 baños, 170 m². Solo cliente directo. "
           "Captadora Rex verificada: Keyla Prueba, +58 414-0000001; oficina RE/MAX PRUEBA, +58 424-0000002. "
           "Link Rex (solo asesora): https://rexup.net/X/ver_inmueble_agentes.php?cod_inmueble=5712510401. "
           "Dijo «¿Es negociable?». No pidió visita. No se le escribió a la clienta al asignar.")
NOTA_BUS = ("Búsqueda de ALQUILER por rueda Búsqueda/Visita a Cristina Paiva. Cliente directo. Canal WhatsApp. "
            "Pedro Prueba: alquiler para 4 adultos; al menos 3 habitaciones; US$750–800 máximo. "
            "Le interesaron Lomas de Prados del Este (Wasi 10315741, US$800, 3 hab, 91 m²) y Los Caobos "
            "(Rex 3927474542, US$800, 3 hab, 91 m²). NO ofrecerle La Urbina (Rex 1764853539): no disponible.")


def test_nota_pc_captador_link_y_titulo():
    i = A.parse_asignacion({'inmueble': NOTA_PC})
    [im] = i['inmuebles']
    assert im['titulo'] == 'Casa en venta en Potro Redondo, El Hatillo'
    assert im['precio'] == 'US$150.000'
    assert im['captador']['nombre'] == 'Keyla Prueba'
    assert im['captador']['oficina'] == 'RE/MAX PRUEBA'
    assert im['captador']['oficina_telefono'] == '+58 424-0000002'
    assert im['links'][0]['label'] == 'Ver en Rex'
    assert any('negociable' in b['value'] for b in i['busca'])
    assert not any('rueda' in b['value'] for b in i['busca'])
    assert 'por rueda' not in A.resumen_corto({'inmueble': NOTA_PC})


def test_nota_busqueda_varios_inmuebles_y_no_ofrecer():
    i = A.parse_asignacion({'inmueble': NOTA_BUS})
    tit = {im['titulo']: im for im in i['inmuebles']}
    assert set(tit) == {'Lomas de Prados del Este', 'Los Caobos', 'La Urbina'}
    assert tit['La Urbina']['badges'] == ['NO ofrecer']
    vals = [b['value'] for b in i['busca']]
    assert 'Alquiler para 4 adultos' in vals and 'Al menos 3 habitaciones' in vals


def test_ficha_estructurada_manda_y_sin_mercadolibre():
    ficha = {'busca': ['Pidió fotos'], 'inmuebles': [
        {'codigo': 'Wasi 10315741', 'precio': 'US$800', 'link': 'https://info.wasi.co/x/10315741',
         'captador_nombre': 'María Prueba', 'telefono': '+58 414-0000003', 'oficina_nombre': 'MIA Prueba',
         'oficina_telefono': '+58 212-0000004'},
        {'codigo': 'Rex 3927474542', 'link': 'https://articulo.mercadolibre.com.ve/x'},
        {'codigo': 'Rex verificada'}]}
    i = A.parse_asignacion({'inmueble': NOTA_BUS, 'ficha': ficha})
    assert [im['codigos'][0]['label'] for im in i['inmuebles']] == ['Wasi 10315741', 'Rex 3927474542']
    lomas = i['inmuebles'][0]
    assert lomas['titulo'] == 'Lomas de Prados del Este'
    assert lomas['captador']['nombre'] == 'María Prueba' and lomas['captador']['oficina'] == 'MIA Prueba'
    assert lomas['links'][0]['label'] == 'Ver en Wasi'
    assert i['inmuebles'][1]['links'] == []
    assert any(b['value'] == 'Pidió fotos' for b in i['busca'])


def test_crm_write_ficha_guarda_y_limpia():
    import crm_write
    guardado = {}
    def q(sql, args=(), fetch=False):
        guardado['args'] = args
    out = crm_write.apply(q, 'ficha', {'ghl_id': 'abc', 'ficha': {'busca': ['x'], 'inmuebles': [
        {'codigo': 'Rex 1', 'link': 'https://articulo.mercadolibre.com.ve/1'}]}})
    assert out['ok'] and guardado['args'][0] == 'abc'
    assert 'mercadolibre' not in guardado['args'][1]
