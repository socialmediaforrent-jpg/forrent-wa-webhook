"""Usuario inactivo: sin acceso (José, 7-dic-2026)."""
import pytest

from test_bandeja import appmod, portal_lib
import usuarios_inactivos

IP = '203.0.113.40'


def entra(usuario, password):
    c = appmod.app.test_client()
    r = c.post('/login', data={'usuario': usuario, 'password': password},
               headers={'CF-Connecting-IP': IP})
    return c, r


@pytest.fixture(autouse=True)
def limpia():
    appmod.q('DELETE FROM portal_usuarios_inactivos')
    appmod.q('DELETE FROM login_fails')
    yield
    appmod.q('DELETE FROM portal_usuarios_inactivos')
    appmod.q('DELETE FROM login_fails')


def test_sin_marca_ana_entra():
    c, r = entra('ana', 'clave-ana')
    assert r.status_code == 302
    assert c.get('/portal').status_code == 200


def test_inactivo_no_entra_aunque_la_clave_sea_buena():
    usuarios_inactivos.fijar(appmod.q, 'ana', True, motivo='prueba', por='jose')
    c, r = entra('ana', 'clave-ana')
    texto = r.get_data(as_text=True)
    assert r.status_code == 200
    assert 'Usuario Inactivo' in texto
    assert 'No tienes acceso' not in texto
    assert c.get('/portal').status_code == 302


def test_clave_mala_no_revela_que_esta_inactivo():
    usuarios_inactivos.fijar(appmod.q, 'ana', True, motivo='prueba')
    _, r = entra('ana', 'mala')
    texto = r.get_data(as_text=True)
    assert 'Usuario o contraseña incorrectos.' in texto
    assert 'Usuario inactivo' not in texto


def test_sesion_abierta_se_cierra_al_inactivar():
    c, r = entra('ana', 'clave-ana')
    assert r.status_code == 302
    assert c.get('/portal').status_code == 200
    usuarios_inactivos.fijar(appmod.q, 'ana', True, motivo='prueba')
    r2 = c.get('/portal')
    assert r2.status_code == 302
    assert '/login' in r2.headers['Location']


def test_reactivar_permite_entrar_otra_vez():
    usuarios_inactivos.fijar(appmod.q, 'ana', True, motivo='prueba')
    usuarios_inactivos.fijar(appmod.q, 'ana', False, motivo='reactivar')
    c, r = entra('ana', 'clave-ana')
    assert r.status_code == 302
    assert c.get('/mis-clientes').status_code == 200


def test_no_se_inactiva_a_jose():
    ok, err = usuarios_inactivos.fijar(appmod.q, 'jose', True, motivo='no')
    assert ok is False and 'administración' in err
    c, r = entra('pintojosedaniel', 'clave-jose')
    assert r.status_code == 302


def test_endpoint_marca_y_lista_sin_borrar(monkeypatch):
    monkeypatch.setenv('PORTAL_SYNC_KEY', 'k-prueba')
    c = appmod.app.test_client()
    r = c.post('/admin/usuarios-inactivos', json={'user': 'ana', 'inactivo': True, 'motivo': 'sin estatus'},
               headers={'X-Portal-Sync-Key': 'k-prueba'})
    assert r.status_code == 200 and r.get_json()['inactivo'] is True
    r = c.get('/admin/usuarios-inactivos', headers={'X-Portal-Sync-Key': 'k-prueba'})
    users = {u['user']: u for u in r.get_json()['usuarios']}
    assert users['ana']['inactivo'] is True
    assert c.get('/admin/usuarios-inactivos').status_code == 403
    r = c.post('/admin/usuarios-inactivos', json={'user': 'jose', 'inactivo': True},
               headers={'X-Portal-Sync-Key': 'k-prueba'})
    assert r.status_code == 400


def test_olvide_no_encola_correo_para_inactivo(monkeypatch):
    usuarios_inactivos.fijar(appmod.q, 'ana', True, motivo='prueba')
    llamados = []
    monkeypatch.setattr(appmod, '_enviar_enlace', lambda *a, **k: llamados.append(a) or True)
    c = appmod.app.test_client()
    r = c.post('/olvide-contrasena', data={'usuario': 'ana'})
    assert r.status_code == 200
    assert llamados == []
