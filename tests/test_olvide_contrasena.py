"""Pruebas de Olvidé / Restablecer / Cambiar contraseña (SQLite local, sin red)."""
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest

from test_bandeja import appmod, portal_lib
import passwords

IP = '203.0.113.80'
MSG = passwords.MSG_GENERICO
ADM = portal_lib.panel_username()  # el admin entra con PANEL_USERNAME; su slug sigue siendo jose


@pytest.fixture(autouse=True)
def limpia():
    appmod.q('DELETE FROM login_fails')
    appmod.q('DELETE FROM password_reset_tokens')
    appmod.q('DELETE FROM portal_credentials')
    appmod.q("DELETE FROM email_outbox WHERE evento IN ('reset_password','invitacion_password')")
    yield
    appmod.q('DELETE FROM login_fails')
    appmod.q('DELETE FROM password_reset_tokens')
    appmod.q('DELETE FROM portal_credentials')
    appmod.q("DELETE FROM email_outbox WHERE evento IN ('reset_password','invitacion_password')")


def entra(usuario, password, ip=IP, client=None):
    c = client or appmod.app.test_client()
    r = c.post('/login', data={'usuario': usuario, 'password': password},
               headers={'CF-Connecting-IP': ip})
    return c, r


def pide_reset(ident, ip=IP, client=None):
    c = client or appmod.app.test_client()
    r = c.post('/olvide-contrasena', data={'usuario': ident},
               headers={'CF-Connecting-IP': ip})
    return c, r


def ultimo_token(slug):
    rows = appmod.q(
        'SELECT token_hash, expires_at, used_at FROM password_reset_tokens WHERE user_slug=%s ORDER BY id DESC',
        (slug,), fetch=True,
    ) or []
    return rows[0] if rows else None


# ------------------------------------------------------------------ login viejo
def test_login_entorno_sigue_funcionando():
    assert portal_lib.identify_user(ADM, 'clave-jose')['role'] == 'admin'
    assert portal_lib.identify_user(ADM, 'mala') is None
    assert portal_lib.identify_user('ana', 'clave-ana')['role'] == 'lider'
    assert portal_lib.identify_user('mercadeo', 'clave-mercadeo')['role'] == 'mercadeo'
    _, r = entra(ADM, 'clave-jose')
    assert r.status_code == 302
    assert r.headers['Location'].endswith('/portal')
    _, r = entra('ana', 'clave-ana')
    assert r.status_code == 302


def test_login_tiene_enlace_olvide():
    r = appmod.app.test_client().get('/login')
    assert r.status_code == 200
    texto = r.get_data(as_text=True)
    assert '¿Olvidaste tu contraseña?' in texto
    assert '/olvide-contrasena' in texto


# ------------------------------------------------------------------ solicitud
def test_respuesta_generica_exista_o_no():
    _, r_si = pide_reset(ADM)
    _, r_no = pide_reset('noexiste')
    _, r_mail = pide_reset('nadie@example.com')
    for r in (r_si, r_no, r_mail):
        assert r.status_code == 200
        texto = r.get_data(as_text=True)
        assert MSG in texto
        assert 'no existe' not in texto.lower()
        assert 'no encontrado' not in texto.lower()
        assert 'no tiene correo' not in texto.lower()


def test_envia_correo_sin_guardar_el_token():
    capturado = {}

    def wrap(q, slug, ip='', tipo=passwords.TIPO_RESET):
        raw = real(q, slug, ip, tipo=tipo)
        capturado['raw'] = raw
        capturado['slug'] = slug
        return raw

    real = passwords.emitir_token
    passwords.emitir_token = wrap
    appmod.passwords.emitir_token = wrap
    try:
        _, r = pide_reset(ADM)
        assert r.status_code == 200
        assert MSG in r.get_data(as_text=True)
    finally:
        passwords.emitir_token = real
        appmod.passwords.emitir_token = real

    assert capturado.get('slug') == 'jose'
    raw = capturado['raw']
    assert raw and len(raw) > 20
    fila = ultimo_token('jose')
    assert fila
    assert fila['token_hash'] == passwords.token_hash(raw)
    assert fila['token_hash'] != raw
    assert not fila['used_at']
    out = appmod.q("SELECT to_slug, to_addr, asunto, cuerpo, evento FROM email_outbox WHERE evento='reset_password'",
                   fetch=True) or []
    assert len(out) == 1
    assert out[0]['to_slug'] == 'jose'
    assert out[0]['to_addr']
    assert raw not in (out[0]['cuerpo'] or '')
    assert 'restablecimiento' in (out[0]['cuerpo'] or '').lower()
    assert '/restablecer?token=' not in (out[0]['cuerpo'] or '')


def test_por_correo_tambien_encuentra_a_jose():
    email = appmod._email_reset_de('jose')
    assert email
    capturado = {}
    real = passwords.emitir_token

    def wrap(q, slug, ip='', tipo=passwords.TIPO_RESET):
        raw = real(q, slug, ip, tipo=tipo)
        capturado['slug'] = slug
        return raw

    passwords.emitir_token = appmod.passwords.emitir_token = wrap
    try:
        _, r = pide_reset(email)
        assert r.status_code == 200
        assert MSG in r.get_data(as_text=True)
    finally:
        passwords.emitir_token = appmod.passwords.emitir_token = real
    assert capturado.get('slug') == 'jose'


def test_usuario_sin_correo_no_envia_y_responde_igual():
    _, r = pide_reset('mercadeo')
    assert r.status_code == 200
    assert MSG in r.get_data(as_text=True)
    assert not ultimo_token('mercadeo')
    out = appmod.q("SELECT id FROM email_outbox WHERE evento='reset_password' AND to_slug='mercadeo'",
                   fetch=True) or []
    assert out == []


# ------------------------------------------------------------------ token
def _emitir(slug='jose'):
    return passwords.emitir_token(appmod.q, slug, IP)


def test_restablecer_guarda_hash_y_deja_de_valer_la_clave_vieja():
    raw = _emitir('jose')
    c = appmod.app.test_client()
    r = c.post('/restablecer', data={'token': raw, 'password': 'nueva-clave-8', 'password2': 'nueva-clave-8'})
    assert r.status_code == 302
    assert portal_lib.identify_user(ADM, 'clave-jose') is None
    assert portal_lib.identify_user(ADM, 'nueva-clave-8')['role'] == 'admin'
    # El login por entorno de Ana no se toca.
    assert portal_lib.identify_user('ana', 'clave-ana')['role'] == 'lider'
    _, r_old = entra(ADM, 'clave-jose')
    assert r_old.status_code == 200
    assert 'incorrectos' in r_old.get_data(as_text=True)
    _, r_new = entra(ADM, 'nueva-clave-8')
    assert r_new.status_code == 302
    rec = passwords.get_credential(appmod.q, 'jose')
    assert rec and rec['password_hash'].startswith('pbkdf2:sha256:')
    assert 'nueva-clave-8' not in rec['password_hash']


def test_token_usado_no_vuelve_a_servir():
    raw = _emitir('jose')
    c = appmod.app.test_client()
    r = c.post('/restablecer', data={'token': raw, 'password': 'nueva-clave-8', 'password2': 'nueva-clave-8'})
    assert r.status_code == 302
    r = c.post('/restablecer', data={'token': raw, 'password': 'otra-clave-9', 'password2': 'otra-clave-9'})
    assert r.status_code == 400
    assert passwords.MSG_ENLACE_INVALIDO in r.get_data(as_text=True)
    assert portal_lib.identify_user(ADM, 'otra-clave-9') is None
    assert portal_lib.identify_user(ADM, 'nueva-clave-8')


def test_token_vencido_no_sirve():
    raw = _emitir('jose')
    pasado = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    appmod.q('UPDATE password_reset_tokens SET expires_at=%s WHERE token_hash=%s',
             (pasado, passwords.token_hash(raw)))
    c = appmod.app.test_client()
    r = c.get('/restablecer?token=' + raw)
    assert r.status_code == 400
    assert passwords.MSG_ENLACE_INVALIDO in r.get_data(as_text=True)
    r = c.post('/restablecer', data={'token': raw, 'password': 'nueva-clave-8', 'password2': 'nueva-clave-8'})
    assert r.status_code == 400
    assert portal_lib.identify_user(ADM, 'clave-jose')


def test_token_inventado_no_sirve():
    r = appmod.app.test_client().get('/restablecer?token=esto-no-es-un-token-valido')
    assert r.status_code == 400
    assert passwords.MSG_ENLACE_INVALIDO in r.get_data(as_text=True)


def test_password_corta_o_sin_confirmacion():
    raw = _emitir('jose')
    c = appmod.app.test_client()
    r = c.post('/restablecer', data={'token': raw, 'password': 'corta', 'password2': 'corta'})
    assert r.status_code == 400
    assert 'al menos 8' in r.get_data(as_text=True)
    r = c.post('/restablecer', data={'token': raw, 'password': 'nueva-clave-8', 'password2': 'otra-cosa-8'})
    assert r.status_code == 400
    assert 'no coinciden' in r.get_data(as_text=True)
    assert portal_lib.identify_user(ADM, 'clave-jose')
    # El token sigue vigente después de un intento inválido.
    r = c.post('/restablecer', data={'token': raw, 'password': 'nueva-clave-8', 'password2': 'nueva-clave-8'})
    assert r.status_code == 302


def test_reset_invalida_otras_sesiones():
    c1, r = entra(ADM, 'clave-jose')
    assert r.status_code == 302
    assert c1.get('/portal').status_code == 200
    raw = _emitir('jose')
    c2 = appmod.app.test_client()
    r = c2.post('/restablecer', data={'token': raw, 'password': 'nueva-clave-8', 'password2': 'nueva-clave-8'})
    assert r.status_code == 302
    assert '/login?clave=1' in r.headers['Location']
    # La sesión anterior ya no entra; con la nueva clave sí.
    assert c1.get('/portal').status_code == 302
    assert c2.get('/portal').status_code == 302
    c3, r = entra(ADM, 'nueva-clave-8')
    assert r.status_code == 302
    assert c3.get('/portal').status_code == 200


# ------------------------------------------------------------------ rate limit
def test_rate_limit_de_reset():
    for i in range(passwords.RESET_MAX_ID):
        _, r = pide_reset(ADM)
        assert r.status_code == 200, i
    _, r = pide_reset(ADM)
    assert r.status_code == 429
    texto = r.get_data(as_text=True)
    assert 'Demasiados intentos' in texto
    # Otra IP no hereda el tope.
    _, r = pide_reset(ADM, ip='203.0.113.81')
    assert r.status_code == 200
    assert MSG in r.get_data(as_text=True)


# ------------------------------------------------------------------ cambiar contraseña
def csrf_jose(client):
    return portal_lib.csrf_token(portal_lib.user_by_username('jose'))


def test_cambiar_contrasena_pide_la_actual():
    c, r = entra(ADM, 'clave-jose')
    assert r.status_code == 302
    token = csrf_jose(c)
    r = c.post('/cambiar-contrasena', data={
        'csrf': token, 'actual': 'mala', 'password': 'nueva-clave-8', 'password2': 'nueva-clave-8',
    })
    assert r.status_code == 400
    assert 'actual no es correcta' in r.get_data(as_text=True)
    assert portal_lib.identify_user(ADM, 'clave-jose')
    r = c.post('/cambiar-contrasena', data={
        'csrf': csrf_jose(c), 'actual': 'clave-jose', 'password': 'nueva-clave-8', 'password2': 'nueva-clave-8',
    })
    assert r.status_code == 302
    assert portal_lib.identify_user(ADM, 'clave-jose') is None
    assert portal_lib.identify_user(ADM, 'nueva-clave-8')
    # Sigue dentro: la sesión actual se actualizó.
    assert c.get('/portal').status_code == 200
    r = c.get('/cambiar-contrasena')
    assert r.status_code == 200
    assert 'Cambiar contraseña' in r.get_data(as_text=True)


def test_tablas_nuevas_existen():
    names = {r['name'] for r in appmod.q(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('portal_credentials','password_reset_tokens')",
        fetch=True) or []}
    assert names == {'portal_credentials', 'password_reset_tokens'}


def test_mercadeo_e_inventario_pueden_cambiar_contrasena(monkeypatch):
    monkeypatch.setenv('INVENTARIO_PASSWORD', 'clave-inventario')
    for slug in ('mercadeo', 'inventario'):
        c = appmod.app.test_client()
        with c.session_transaction() as s:
            s['uid'] = slug
            s['pwd_rev'] = 0
        r = c.get('/cambiar-contrasena')
        assert r.status_code == 200, slug
        assert 'Cambiar contraseña' in r.get_data(as_text=True)


# ------------------------------------------------------------------ nuevo: 1 h, login, invitación
def test_ttl_reset_1h_e_invitacion_48h():
    raw = passwords.emitir_token(appmod.q, 'ana', IP)
    fila = passwords.buscar_token(appmod.q, raw)
    exp = datetime.fromisoformat(fila['expires_at'])
    assert timedelta(minutes=58) < exp - datetime.now(timezone.utc) <= timedelta(minutes=60)
    assert fila['tipo'] == 'reset'
    raw = passwords.emitir_token(appmod.q, 'ana', IP, tipo=passwords.TIPO_INVITE)
    fila = passwords.buscar_token(appmod.q, raw)
    exp = datetime.fromisoformat(fila['expires_at'])
    assert timedelta(hours=47, minutes=58) < exp - datetime.now(timezone.utc) <= timedelta(hours=48)
    assert fila['tipo'] == 'invitacion'


def test_slug_jose_no_sirve_como_usuario_de_entrada():
    raw = _emitir('jose')
    appmod.app.test_client().post('/restablecer', data={'token': raw, 'password': 'nueva-clave-8', 'password2': 'nueva-clave-8'})
    assert portal_lib.identify_user('jose', 'nueva-clave-8') is None
    assert portal_lib.identify_user(ADM, 'nueva-clave-8')['user'] == 'jose'


def test_restablecer_vuelve_al_login_con_aviso():
    raw = _emitir('ana')
    c = appmod.app.test_client()
    r = c.get('/restablecer?token=' + raw)
    assert r.status_code == 200 and 'Nueva contraseña' in r.get_data(as_text=True)
    r = c.post('/restablecer', data={'token': raw, 'password': 'clave-nueva-ana', 'password2': 'clave-nueva-ana'})
    assert r.status_code == 302 and r.headers['Location'].endswith('/login?clave=1')
    r = c.get('/login?clave=1')
    assert 'Tu contraseña se actualizó' in r.get_data(as_text=True)
    assert portal_lib.identify_user('ana', 'clave-nueva-ana')['user'] == 'ana'
    assert portal_lib.identify_user('ana', 'clave-ana') is None


def test_correo_html_con_logo_y_boton():
    h = passwords.html_reset('Ana Pérez', 'https://x.test/restablecer?token=abc')
    assert 'https://x.test/static/logo-email.png' in h and 'Crear contraseña nueva' in h and 'https://x.test/restablecer?token=abc' in h
    assert passwords.asunto_reset() == 'For Rent Online · Restablecer contraseña'
    assert passwords.asunto_invitacion() == 'For Rent Online · Crea tu contraseña'
    h = passwords.html_invitacion('Ana', 'ana', 'https://x.test/r?token=z')
    assert 'Crear mi contraseña' in h and '<b>ana</b>' in h


def _sesion_admin():
    c = appmod.app.test_client()
    c2, r = entra(ADM, 'clave-jose', client=c)
    assert r.status_code == 302
    return c


def test_admin_envia_invitacion(monkeypatch):
    monkeypatch.setattr(appmod, '_email_reset_de', lambda slug: 'prueba@example.com')
    capt = {}
    real = passwords.emitir_token

    def wrap(q, slug, ip='', tipo=passwords.TIPO_RESET):
        capt['raw'] = real(q, slug, ip, tipo=tipo)
        capt['tipo'] = tipo
        return capt['raw']
    monkeypatch.setattr(appmod.passwords, 'emitir_token', wrap)
    c = _sesion_admin()
    r = c.get('/perfil')
    assert 'Enviar invitación' in r.get_data(as_text=True)
    r = c.post('/admin/invitar', data={'csrf': csrf_jose(c), 'asesora': 'ana'})
    assert r.status_code == 302 and '/perfil?inv=' in r.headers['Location']
    assert capt['tipo'] == passwords.TIPO_INVITE
    out = appmod.q("SELECT to_slug, asunto, cuerpo FROM email_outbox WHERE evento='invitacion_password'", fetch=True)
    assert out[-1]['to_slug'] == 'ana' and out[-1]['asunto'] == 'For Rent Online · Crea tu contraseña'
    assert capt['raw'] not in out[-1]['cuerpo']
    # El enlace de invitación muestra «Crea tu contraseña» y vuelve al login.
    c2 = appmod.app.test_client()
    r = c2.get('/restablecer?token=' + capt['raw'])
    assert 'Crea tu contraseña' in r.get_data(as_text=True)
    r = c2.post('/restablecer', data={'token': capt['raw'], 'password': 'clave-ana-nueva', 'password2': 'clave-ana-nueva'})
    assert r.headers['Location'].endswith('/login?clave=creada')


def test_invitar_exige_admin_y_csrf():
    c, r = entra('ana', 'clave-ana')
    r = c.post('/admin/invitar', data={'csrf': 'x', 'asesora': 'antonio'})
    assert r.status_code == 403
    c = _sesion_admin()
    r = c.post('/admin/invitar', data={'csrf': 'mala', 'asesora': 'ana'})
    assert r.status_code == 400
    r = c.post('/admin/invitar', data={'csrf': csrf_jose(c), 'asesora': 'mercadeo'})
    assert r.status_code == 400


def test_enlace_usa_host_permitido_no_el_host_del_cliente():
    with appmod.app.test_request_context('/olvide-contrasena', base_url='https://evil.example.com'):
        assert 'evil' not in appmod._origen_reset()
    with appmod.app.test_request_context('/olvide-contrasena', base_url='https://online.grupoinmobiliarioforrent.com'):
        assert appmod._origen_reset() == 'https://online.grupoinmobiliarioforrent.com'


def test_restablecer_sin_token_mensaje_incompleto():
    r = appmod.app.test_client().get('/restablecer')
    texto = r.get_data(as_text=True)
    assert r.status_code == 400
    assert 'El enlace está incompleto.' in texto
    assert 'Crear mi contraseña' in texto
    assert passwords.MSG_ENLACE_INVALIDO not in texto
    assert 'El enlace no llegó completo.' in texto


def test_correo_html_enlace_respaldo_es_ancla():
    url = 'https://x.test/restablecer?token=abc'
    for h in (passwords.html_reset('Ana Pérez', url), passwords.html_invitacion('Ana', 'ana', url)):
        assert f'<a href="{url}"' in h
        assert f'copia este enlace en tu navegador:<br><a href="{url}"' in h
        assert h.count(f'href="{url}"') >= 2
