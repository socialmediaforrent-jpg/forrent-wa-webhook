"""Inicio: la foto del equipo y el saludo para todos, cada quien con su nombre."""
import os
import re

from test_bandeja import cliente  # noqa: F401
os.environ.setdefault('INVENTARIO_PASSWORD', 'clave-inv')


def _main(html):
    m = re.search(r'<main\b.*?</main>', html, re.S)
    assert m, 'falta <main>'
    return m.group(0)


def _bottomnav(html):
    m = re.search(r'<nav class="bottomnav".*?</nav>', html, re.S)
    assert m, 'falta la barra inferior'
    return m.group(0)


def _botones(nav):
    sheet = re.sub(r'<div class="sheet".*?</div>', '', nav, flags=re.S)
    return re.findall(r'<span>([^<]+)</span>', sheet)


def test_inicio_presidencia_solo_bienvenida():
    r = cliente('jose').get('/portal')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    main = _main(html)
    assert '<em>José</em>, bienvenido a For Rent Online.' in main
    assert 'de For Rent Grupo Inmobiliario' not in main
    assert 'RIF J-50475755-1' not in main
    assert 'Bienvenido, <em>José</em>' not in main
    assert 'For Rent Online · For Rent Grupo Inmobiliario' not in main
    assert 'inicio-equipo.webp' in main
    assert 'Resumen de operación' not in main
    assert 'Mis Asignaciones' not in main
    assert 'Clientes por fase' not in main
    assert 'Accesos' not in main
    assert 'Sistema de Clientes' not in main
    # Encabezado y barra inferior se mantienen.
    assert 'Hola, José · Presidencia' in html
    assert 'class="cool-hi"' not in html
    assert 'class="logo"' in html
    assert _botones(_bottomnav(html)) == ['Inicio', 'Módulos', 'Mensajes', 'Más']
    # Sin botón atrás en Inicio.
    assert 'btn-atras' not in html


def test_luz_admin_tambien_ve_bienvenida():
    """Luz también es admin/Presidencia: mismo inicio, con su nombre."""
    html = cliente('luz').get('/').get_data(as_text=True)
    main = _main(html)
    assert '<em>Luz</em>, bienvenida a For Rent Online.' in main
    assert 'de For Rent Grupo Inmobiliario' not in main
    assert 'RIF J-50475755-1' not in main
    assert 'Bienvenido, <em>Luz</em>' not in main
    assert 'bienvenido a For Rent Online' not in main
    assert 'For Rent Online · For Rent Grupo Inmobiliario' not in main
    assert 'inicio-equipo.webp' in main
    assert 'Mis Asignaciones' not in main
    assert 'Hola, Luz · Presidencia' in html


def test_cifras_siguen_en_modulos_y_rutas():
    mods = cliente('jose').get('/modulos').get_data(as_text=True)
    assert 'Mis Asignaciones' not in mods
    assert 'Mis Clientes' in mods
    assert cliente('jose').get('/mis-clientes').status_code == 200
    assert cliente('jose').get('/mis-clientes').status_code == 200
    cli = cliente('jose').get('/mis-clientes').get_data(as_text=True)
    assert 'Clientes por fase' in cli or 'fase' in cli.lower()


def test_inicio_lider_y_asesora_tienen_solo_bienvenida():
    for slug, nombre, saludo in (('ana', 'Ana', 'bienvenida'), ('herlinda', 'Herlinda', 'bienvenida'),
                                 ('antonio', 'Antonio', 'bienvenido')):
        html = cliente(slug).get('/').get_data(as_text=True)
        main = _main(html)
        assert f'<em>{nombre}</em>, {saludo} a For Rent Online.' in main, slug
        assert 'inicio-equipo.webp' in main, slug
        assert 'cool-hero-full' in main, slug
        assert 'welcome-only' in html, slug
        assert 'Tu resumen' not in main, slug
        assert 'class="cool-kpis"' not in main, slug
        assert 'Mis Clientes' not in main, slug
        assert 'Mis Asignaciones' not in main, slug
        assert 'Clientes por fase' not in main, slug
        assert f'Hola, {nombre} · ' in html, slug
        assert _botones(_bottomnav(html)) == ['Inicio', 'Módulos', 'Mensajes', 'Más'], slug


def test_foto_equipo_se_sirve():
    """La foto del equipo sigue en estáticos (por si se reutiliza)."""
    r = cliente('jose').get('/static/inicio-equipo.webp')
    assert r.status_code == 200
    assert r.mimetype == 'image/webp'
    assert 0 < len(r.get_data()) <= 250_000


def test_foto_caracas_se_sirve():
    """La foto de Caracas del encabezado se sirve y pesa poco."""
    r = cliente('jose').get('/static/caracas-hero.webp')
    assert r.status_code == 200
    assert r.mimetype == 'image/webp'
    data = r.get_data()
    assert 0 < len(data) <= 250_000


def test_css_saludo_queda_encima_de_la_barra():
    """El saludo de Presidencia reserva la barra inferior fija y el safe-area."""
    ruta = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static', 'app.css')
    css = open(ruta, encoding='utf-8').read()
    assert 'body:has(> main.welcome-only):not(.page-inicio){padding-bottom:0}' in css
    assert '.welcome-only .cool-hero' in css or '.cool-hero-full' in css
    assert '100svh' in css
    assert 'safe-area-inset-bottom' in css
    assert 'var(--bottom)' in css
    assert 'body.theme-cool .appbar{background:#fff' in css


def test_inicio_mercadeo_e_inventario_tambien_saludan():
    html = cliente('mercadeo').get('/').get_data(as_text=True)
    main = _main(html)
    assert '<em>Mercadeo</em>, bienvenido a For Rent Online.' in main
    assert 'inicio-equipo.webp' in main
    assert 'cool-hero-full' in main
    assert 'Tu resumen' not in main
    assert _botones(_bottomnav(html)) == ['Inicio', 'Inmuebles', 'Planificador', 'Más']

    html = cliente('inventario').get('/portal').get_data(as_text=True)
    main = _main(html)
    assert '<em>Inventario</em>, bienvenido a For Rent Online.' in main
    assert 'inicio-equipo.webp' in main
    assert 'Tu resumen' not in main
    assert _botones(_bottomnav(html)) == ['Inicio', 'Inmuebles', 'Por revisar', 'Más']


def test_rotulo_de_rol_usa_el_genero_del_saludo():
    """Antonio es Asesor, no Asesora; las mujeres siguen como Asesora; Líder/Presidencia no cambian."""
    import app as appmod
    for slug in appmod._SALUDO_BIENVENIDA:
        a = appmod.portal_lib.asesor_by_user(slug) or {}
        if a.get('role') == 'asesor':
            assert appmod._rol_label('asesor', slug) == 'Asesora', slug
    assert appmod._rol_label('asesor', 'antonio') == 'Asesor'
    assert appmod._rol_label('asesor', 'jose') == 'Asesor'
    assert appmod._rol_label('lider', 'ana') == 'Líder comercial'
    assert appmod._rol_label('admin', 'luz') == 'Presidencia'
    # Todo asesor del portal: rótulo coherente con «bienvenido/bienvenida».
    for a in appmod.portal_lib.asesores_meta():
        if a.get('role') == 'asesor':
            esp = 'Asesora' if a['user'] in appmod._SALUDO_BIENVENIDA else 'Asesor'
            assert appmod._rol_label('asesor', a['user']) == esp
    html = cliente('antonio').get('/').get_data(as_text=True)
    assert 'Hola, Antonio · Asesor</span>' in html and 'Asesora</span>' not in html
    html = cliente('herlinda').get('/').get_data(as_text=True)
    assert 'Hola, Herlinda · Asesora</span>' in html
    # «Viendo como Antonio» desde la cuenta de Presidencia.
    from test_bandeja import csrf
    c = cliente('jose')
    c.post('/ver-como', data={'asesora': 'antonio', 'csrf': csrf('jose')})
    h = c.get('/portal').get_data(as_text=True)
    assert 'Viendo como Antonio' in h and 'Hola, Antonio · Asesor</span>' in h
