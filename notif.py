"""Correos del portal: bandeja de salida (outbox) + remitente intercambiable.

EMAIL_MODE (env):
  log   (por defecto) -> solo registra en email_outbox con estado 'registrado'. No envía nada.
  test  -> envía solo a EMAIL_TEST_TO (dirección de prueba); el destinatario real queda en el registro.
  smtp  -> envía de verdad por SMTP (Gmail). Requiere SMTP_USER y SMTP_APP_PASSWORD. No usar sin autorización.
EMAIL_TRANSPORT (env), cómo sale un correo en modo test o smtp:
  smtp  (por defecto) -> lo envía la app por SMTP.
  queue -> la app NO usa SMTP: guarda el correo en email_cola (estado 'pendiente') y la caja lo envía con Gmail
           (GET /admin/correos/cola y POST /admin/correos/cola/<id>, llave PORTAL_SYNC_KEY). En modo test el
           destinatario guardado ya es EMAIL_TEST_TO; la caja vuelve a forzarlo.
ASSIGN_EMAIL_MODE: 'omitir' (por defecto) evita duplicar el aviso de asignación que ya envía la rutina de la caja.
Nunca registra contraseñas.
"""
import os, smtplib, ssl
from email.message import EmailMessage

FROM_ADDR = os.environ.get('EMAIL_FROM', 'socialmediaforrent@gmail.com')
ADMIN_NOTIFY = os.environ.get('ADMIN_NOTIFY_EMAIL', 'socialmediaforrent@gmail.com')


def mode():
    m = (os.environ.get('EMAIL_MODE') or 'log').strip().lower()
    return m if m in ('log', 'test', 'smtp') else 'log'


def transport():
    t = (os.environ.get('EMAIL_TRANSPORT') or 'smtp').strip().lower()
    return t if t in ('smtp', 'queue') else 'smtp'


COLA_VENCE_MIN_DEFAULT = 7 * 24 * 60


COLA_RESERVA_MIN = 10


def init_cola(q, serial):
    q(f"""CREATE TABLE IF NOT EXISTS email_cola (
        id {serial}, outbox_id INTEGER, envio_to TEXT NOT NULL, asunto TEXT, cuerpo TEXT, html TEXT,
        evento TEXT, modo TEXT, created_at TEXT NOT NULL, expira_at TEXT NOT NULL,
        reservado_at TEXT, reserva_id TEXT)""")
    for col, typ in (('reservado_at', 'TEXT'), ('reserva_id', 'TEXT')):
        try:
            q(f'ALTER TABLE email_cola ADD COLUMN IF NOT EXISTS {col} {typ}')
        except Exception:
            try:
                q(f'ALTER TABLE email_cola ADD COLUMN {col} {typ}')
            except Exception:
                pass


def reserva_corte():
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(minutes=COLA_RESERVA_MIN)).isoformat()


def reservar_lote(q):
    """Reserva atómicamente los ítems libres o con reserva vencida. Devuelve (reserva_id, filas)."""
    import secrets
    from datetime import datetime, timezone
    rid = secrets.token_hex(16)
    ahora = datetime.now(timezone.utc).isoformat()
    q('UPDATE email_cola SET reservado_at=%s, reserva_id=%s WHERE reservado_at IS NULL OR reservado_at < %s',
      (ahora, rid, reserva_corte()))
    rows = q(
        'SELECT id, outbox_id, envio_to, asunto, cuerpo, html, evento, modo, created_at, expira_at, reservado_at, reserva_id '
        'FROM email_cola WHERE reserva_id=%s ORDER BY id ASC LIMIT 50',
        (rid,), fetch=True,
    ) or []
    return rid, rows


def _insert_outbox(q, vals):
    sql = ("INSERT INTO email_outbox (to_slug, to_addr, asunto, cuerpo, evento, estado, motivo, created_at) "
           "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)")
    try:
        rows = q(sql + " RETURNING id", vals, fetch=True) or []
        return rows[0]['id'] if rows else None
    except Exception:
        q(sql, vals)
        rows = q("SELECT MAX(id) AS id FROM email_outbox", fetch=True) or []
        return rows[0]['id'] if rows else None


def _smtp_send(to_addr, subject, body, html=None):
    user, pwd = os.environ.get('SMTP_USER'), os.environ.get('SMTP_APP_PASSWORD')
    if not (user and pwd):
        raise RuntimeError('faltan SMTP_USER/SMTP_APP_PASSWORD')
    msg = EmailMessage()
    msg['From'] = f'For Rent Online <{FROM_ADDR}>'
    msg['To'] = to_addr
    msg['Subject'] = subject
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype='html')
        # Logo incrustado (cid:logo-forrent) para que se vea sin cargar imágenes externas.
        try:
            from pathlib import Path
            logo = Path(__file__).resolve().parent / 'static' / 'logo-email.png'
            if 'cid:logo-forrent' in html and logo.is_file():
                msg.get_payload()[1].add_related(logo.read_bytes(), 'image', 'png', cid='<logo-forrent>')
        except Exception:
            pass
    with smtplib.SMTP_SSL(os.environ.get('SMTP_HOST', 'smtp.gmail.com'), int(os.environ.get('SMTP_PORT', '465')),
                          context=ssl.create_default_context(), timeout=20) as s:
        s.login(user, pwd)
        s.send_message(msg)


def queue(q, now_iso, *, to_slug, to_addr, subject, body, evento, estado=None, motivo='', cuerpo_registro=None,
          html=None, vence_min=None):
    """Registra el correo y, según EMAIL_MODE, lo envía. Devuelve el estado final.

    cuerpo_registro, si se pasa, es lo que se guarda en email_outbox (para no guardar tokens).
    El envío usa siempre body (y html como alternativa, si se pasa).
    """
    stored = body if cuerpo_registro is None else cuerpo_registro
    try:
        from flask import g, has_request_context
        if has_request_context() and getattr(g, 'view_as', None):
            estado, motivo = 'omitido', 'viendo como asesora (sin correo a la asesora)'
            q("INSERT INTO email_outbox (to_slug, to_addr, asunto, cuerpo, evento, estado, motivo, created_at) "
              "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
              (to_slug, (to_addr or '').strip(), subject, stored, evento, estado, motivo, now_iso()))
            return estado
    except Exception:
        pass
    m = mode()
    to_addr = (to_addr or '').strip()
    if estado is None:
        if not to_addr:
            estado, motivo = 'sin_correo', 'el perfil no tiene correo'
        elif m == 'log':
            estado = 'registrado'
        else:
            dest = os.environ.get('EMAIL_TEST_TO', '').strip() if m == 'test' else to_addr
            if not dest:
                estado, motivo = 'error', 'EMAIL_TEST_TO no configurado'
            elif transport() == 'queue':
                from datetime import datetime, timedelta, timezone
                ahora = datetime.now(timezone.utc)
                exp = (ahora + timedelta(minutes=vence_min or COLA_VENCE_MIN_DEFAULT)).isoformat()
                estado = 'pendiente_prueba' if m == 'test' else 'pendiente'
                oid = _insert_outbox(q, (to_slug, to_addr, subject, stored, evento, estado, motivo, now_iso()))
                q("INSERT INTO email_cola (outbox_id, envio_to, asunto, cuerpo, html, evento, modo, created_at, expira_at) "
                  "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)", (oid, dest, subject, body, html, evento, m, now_iso(), exp))
                return estado
            else:
                try:
                    _smtp_send(dest, subject, body, html=html)
                    estado = 'enviado_prueba' if m == 'test' else 'enviado'
                except Exception as e:  # sin detalles sensibles
                    estado, motivo = 'error', type(e).__name__
    q("INSERT INTO email_outbox (to_slug, to_addr, asunto, cuerpo, evento, estado, motivo, created_at) "
      "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", (to_slug, to_addr, subject, stored, evento, estado, motivo, now_iso()))
    return estado
