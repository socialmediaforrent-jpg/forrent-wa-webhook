"""Cola de correos que envía la caja (EMAIL_TRANSPORT=queue)."""
from datetime import datetime, timedelta, timezone

import pytest

from test_bandeja import appmod
import notif

KEY = 'llave-cola-prueba'


@pytest.fixture(autouse=True)
def entorno(monkeypatch):
    monkeypatch.setenv('EMAIL_MODE', 'test')
    monkeypatch.setenv('EMAIL_TRANSPORT', 'queue')
    monkeypatch.setenv('EMAIL_TEST_TO', 'buzon-prueba@example.com')
    monkeypatch.setenv('PORTAL_SYNC_KEY', KEY)
    monkeypatch.setattr(notif, '_smtp_send', lambda *a, **k: (_ for _ in ()).throw(AssertionError('no SMTP')))
    notif.init_cola(appmod.q, appmod.SERIAL)
    appmod.q('DELETE FROM email_cola')
    appmod.q('DELETE FROM login_fails')
    yield
    appmod.q('DELETE FROM email_cola')


def H(k=KEY):
    return {'X-Portal-Sync-Key': k}


def test_reset_queda_en_cola_redirigido_y_sin_smtp():
    c = appmod.app.test_client()
    r = c.post('/olvide-contrasena', data={'usuario': 'ana'}, headers={'CF-Connecting-IP': '203.0.113.90'})
    assert r.status_code == 200
    r = c.get('/admin/correos/cola', headers=H())
    d = r.get_json()
    assert d['modo'] == 'test' and d['transporte'] == 'queue'
    it = [i for i in d['items'] if i['evento'] == 'reset_password'][-1]
    assert it['to'] == 'buzon-prueba@example.com'
    assert '/restablecer?token=' in it['body'] and '/restablecer?token=' in it['html']
    assert '/static/logo-email.png' in it['html']
    exp = datetime.fromisoformat(it['expira_at'])
    assert exp - datetime.now(timezone.utc) <= timedelta(minutes=60)
    out = appmod.q("SELECT estado, cuerpo FROM email_outbox WHERE evento='reset_password' ORDER BY id DESC LIMIT 1", fetch=True)[0]
    assert out['estado'] == 'pendiente_prueba' and '/restablecer?token=' not in out['cuerpo']
    r = c.post(f"/admin/correos/cola/{it['id']}", json={'estado': 'enviado', 'ref': 'abc'}, headers=H())
    assert r.get_json()['estado'] == 'enviado_prueba'
    assert not appmod.q('SELECT id FROM email_cola WHERE id=%s', (it['id'],), fetch=True)
    out = appmod.q("SELECT estado FROM email_outbox WHERE evento='reset_password' ORDER BY id DESC LIMIT 1", fetch=True)[0]
    assert out['estado'] == 'enviado_prueba'


def test_cola_exige_llave():
    c = appmod.app.test_client()
    assert c.get('/admin/correos/cola').status_code == 403
    assert c.get('/admin/correos/cola', headers=H('mala')).status_code == 403
    assert c.post('/admin/correos/cola/1', json={'estado': 'enviado'}, headers=H('mala')).status_code == 403


def test_vencidos_salen_de_la_cola():
    notif.queue(appmod.q, appmod.now_iso, to_slug='ana', to_addr='a@example.com', subject='s', body='b',
                evento='x', vence_min=1)
    pasado = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    appmod.q('UPDATE email_cola SET expira_at=%s', (pasado,))
    d = appmod.app.test_client().get('/admin/correos/cola', headers=H()).get_json()
    assert d['vencidos'] >= 1 and d['items'] == []


def test_modo_smtp_con_cola_guarda_destinatario_real(monkeypatch):
    monkeypatch.setenv('EMAIL_MODE', 'smtp')
    notif.queue(appmod.q, appmod.now_iso, to_slug='ana', to_addr='ana@example.com', subject='s', body='b', evento='y')
    d = appmod.app.test_client().get('/admin/correos/cola', headers=H()).get_json()
    assert d['items'][-1]['to'] == 'ana@example.com' and d['items'][-1]['modo'] == 'smtp'



def test_dos_pulls_reservan_una_sola_vez():
    notif.queue(appmod.q, appmod.now_iso, to_slug='ana', to_addr='ana@example.com',
                subject='s', body='https://x.test/restablecer?token=abc', evento='invitacion_password')
    c = appmod.app.test_client()
    d1 = c.get('/admin/correos/cola', headers=H()).get_json()
    d2 = c.get('/admin/correos/cola', headers=H()).get_json()
    assert len(d1['items']) == 1 and d1['reserva_id']
    assert d2['items'] == []
    assert d1['peek'] is False


def test_peek_no_reserva():
    notif.queue(appmod.q, appmod.now_iso, to_slug='ana', to_addr='ana@example.com',
                subject='s', body='b', evento='invitacion_password')
    c = appmod.app.test_client()
    d1 = c.get('/admin/correos/cola?peek=1', headers=H()).get_json()
    d2 = c.get('/admin/correos/cola?peek=1', headers=H()).get_json()
    assert d1['peek'] is True and len(d1['items']) == 1
    assert len(d2['items']) == 1
    d3 = c.get('/admin/correos/cola', headers=H()).get_json()
    assert len(d3['items']) == 1 and not d3['peek']
    d4 = c.get('/admin/correos/cola', headers=H()).get_json()
    assert d4['items'] == []


def test_invitar_en_cola_aviso_exito(monkeypatch):
    from test_olvide_contrasena import csrf_jose, ADM, entra
    monkeypatch.setattr(appmod, '_email_reset_de', lambda slug: 'prueba@example.com')
    c = appmod.app.test_client()
    _, r = entra(ADM, 'clave-jose', client=c)
    assert r.status_code == 302
    r = c.post('/admin/invitar', data={'csrf': csrf_jose(c), 'asesora': 'ana'})
    assert r.status_code == 302
    assert r.headers['Location'].endswith('/perfil?inv=cola')
    r = c.get('/perfil?inv=cola')
    texto = r.get_data(as_text=True)
    assert 'Invitación en cola, sale en los próximos minutos' in texto
    assert 'No se pudo enviar la invitación' not in texto
    assert 'alert ok' in texto or 'class="alert ok"' in texto
