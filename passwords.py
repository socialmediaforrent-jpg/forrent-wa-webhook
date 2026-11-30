"""Credenciales del portal en la base de datos y restablecimiento de contraseña.

La tabla portal_credentials, si tiene fila para un usuario, tiene prioridad sobre
PANEL_PASSWORD_SHA256 / PORTAL_ASESORES_SHA256 / MERCADEO_* / INVENTARIO_*.
No lee ni escribe esas variables. Los tokens de restablecimiento se guardan solo como hash.
"""
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

RESET_TTL_MIN = 60          # «Olvidé mi contraseña»: 1 hora
INVITE_TTL_MIN = 48 * 60    # Invitación de bienvenida: 48 horas
TIPO_RESET = 'reset'
TIPO_INVITE = 'invitacion'
RESET_WINDOW_S = 15 * 60
RESET_MAX_ID = 5
RESET_MAX_IP = 10
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 128
HASH_METHOD = 'pbkdf2:sha256'
JOSE_FALLBACK_EMAIL = 'josepintochacon@gmail.com'
MSG_GENERICO = (
    'Si ese usuario o correo está registrado y tiene un correo asociado, '
    'te enviamos un enlace para restablecer la contraseña. '
    'Revisa tu bandeja y el correo no deseado.'
)
MSG_ENLACE_INVALIDO = 'Este enlace ya no es válido. Solicita uno nuevo.'
MSG_ENLACE_INCOMPLETO = (
    'El enlace está incompleto. Abre el correo y pulsa el botón naranja "Crear mi contraseña".'
)


def now_utc():
    return datetime.now(timezone.utc)


def now_iso():
    return now_utc().isoformat()


def hash_password(password):
    return generate_password_hash(password, method=HASH_METHOD, salt_length=16)


def password_ok(password_hash, password):
    if not password_hash or password is None:
        return False
    try:
        return check_password_hash(password_hash, password)
    except (ValueError, TypeError):
        return False


def token_hash(raw):
    return hashlib.sha256((raw or '').encode()).hexdigest()


def validar_nueva(password, confirm):
    password = password or ''
    confirm = confirm if confirm is not None else ''
    if len(password) < MIN_PASSWORD_LEN:
        return 'La contraseña debe tener al menos 8 caracteres.'
    if len(password) > MAX_PASSWORD_LEN:
        return 'La contraseña es demasiado larga.'
    if password != confirm:
        return 'Las contraseñas no coinciden.'
    return ''


def init(q, serial):
    q(f"""CREATE TABLE IF NOT EXISTS portal_credentials (
        user_slug TEXT PRIMARY KEY,
        password_hash TEXT NOT NULL,
        pwd_rev INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL)""")
    q(f"""CREATE TABLE IF NOT EXISTS password_reset_tokens (
        id {serial},
        user_slug TEXT NOT NULL,
        token_hash TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        used_at TEXT,
        created_at TEXT NOT NULL,
        created_ip TEXT)""")
    # tipo: 'reset' (1 h) o 'invitacion' (48 h). Columna añadida después; aditiva.
    try:
        q("ALTER TABLE password_reset_tokens ADD COLUMN IF NOT EXISTS tipo TEXT")
    except Exception:
        try:
            q("ALTER TABLE password_reset_tokens ADD COLUMN tipo TEXT")
        except Exception:
            pass  # ya existe (SQLite)
    q("CREATE UNIQUE INDEX IF NOT EXISTS password_reset_tokens_hash ON password_reset_tokens (token_hash)")
    q("CREATE INDEX IF NOT EXISTS password_reset_tokens_user ON password_reset_tokens (user_slug, expires_at)")


def get_credential(q, slug):
    slug = (slug or '').strip().lower()
    if not slug:
        return None
    rows = q(
        'SELECT user_slug, password_hash, pwd_rev, updated_at FROM portal_credentials WHERE user_slug=%s',
        (slug,), fetch=True,
    ) or []
    return rows[0] if rows else None


def pwd_rev(q, slug):
    rec = get_credential(q, slug)
    return int(rec['pwd_rev']) if rec and rec.get('pwd_rev') is not None else 0


def guardar_password(q, slug, password):
    """Guarda un hash nuevo y sube pwd_rev (invalida otras sesiones). Devuelve el nuevo rev."""
    slug = (slug or '').strip().lower()
    hashed = hash_password(password)
    ts = now_iso()
    rec = get_credential(q, slug)
    if rec:
        rev = int(rec['pwd_rev'] or 0) + 1
        q('UPDATE portal_credentials SET password_hash=%s, pwd_rev=%s, updated_at=%s WHERE user_slug=%s',
          (hashed, rev, ts, slug))
        return rev
    q('INSERT INTO portal_credentials (user_slug, password_hash, pwd_rev, updated_at) VALUES (%s,%s,%s,%s)',
      (slug, hashed, 1, ts))
    return 1


def invalidar_tokens_usuario(q, slug):
    q('UPDATE password_reset_tokens SET used_at=%s WHERE user_slug=%s AND used_at IS NULL',
      (now_iso(), (slug or '').strip().lower()))


def emitir_token(q, slug, ip='', tipo=TIPO_RESET):
    """Invalida tokens previos del usuario, guarda el hash y devuelve el token en claro (solo para armar el correo)."""
    slug = (slug or '').strip().lower()
    tipo = TIPO_INVITE if tipo == TIPO_INVITE else TIPO_RESET
    ttl = INVITE_TTL_MIN if tipo == TIPO_INVITE else RESET_TTL_MIN
    invalidar_tokens_usuario(q, slug)
    raw = secrets.token_urlsafe(32)
    exp = (now_utc() + timedelta(minutes=ttl)).isoformat()
    q('INSERT INTO password_reset_tokens (user_slug, token_hash, expires_at, used_at, created_at, created_ip, tipo) '
      'VALUES (%s,%s,%s,NULL,%s,%s,%s)',
      (slug, token_hash(raw), exp, now_iso(), (ip or '')[:64], tipo))
    return raw


def buscar_token(q, raw):
    raw = (raw or '').strip()
    if not raw or len(raw) > 200:
        return None
    rows = q(
        'SELECT id, user_slug, token_hash, expires_at, used_at, created_at, tipo FROM password_reset_tokens '
        'WHERE token_hash=%s',
        (token_hash(raw),), fetch=True,
    ) or []
    return rows[0] if rows else None


def token_vigente(row):
    if not row or row.get('used_at'):
        return False
    try:
        exp = datetime.fromisoformat(row['expires_at'])
    except (TypeError, ValueError):
        return False
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    return exp > now_utc()


def consumir_token(q, row):
    """Marca el token como usado. Devuelve True solo si este llamado lo consumió (evita doble uso)."""
    ts = now_iso()
    q('UPDATE password_reset_tokens SET used_at=%s WHERE id=%s AND used_at IS NULL', (ts, row['id']))
    rows = q('SELECT used_at FROM password_reset_tokens WHERE id=%s', (row['id'],), fetch=True) or []
    return bool(rows and rows[0].get('used_at') == ts)


def _parse_ts(val):
    try:
        ts = datetime.fromisoformat(val)
    except (TypeError, ValueError):
        return now_utc()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


def _reset_keys(ip, ident):
    keys = [('rst-ip:' + (ip or '0.0.0.0'), RESET_MAX_IP)]
    ident = (ident or '').strip().lower()
    if ident:
        keys.append(('rst-id:' + ident + '|' + (ip or '0.0.0.0'), RESET_MAX_ID))
    return keys


def reset_bloqueado(q, ip, ident, window_s=RESET_WINDOW_S):
    cutoff = (now_utc() - timedelta(seconds=window_s)).isoformat()
    now = now_utc()
    wait = 0
    for key, limit in _reset_keys(ip, ident):
        rows = q(
            'SELECT failed_at FROM login_fails WHERE fail_key=%s AND failed_at >= %s ORDER BY failed_at ASC',
            (key, cutoff), fetch=True,
        ) or []
        if len(rows) < limit:
            continue
        oldest = _parse_ts(rows[0]['failed_at'])
        remaining = int((oldest + timedelta(seconds=window_s) - now).total_seconds())
        if remaining > wait:
            wait = remaining
    return wait


def registrar_intento_reset(q, ip, ident):
    now = now_iso()
    cutoff = (now_utc() - timedelta(seconds=RESET_WINDOW_S)).isoformat()
    q('DELETE FROM login_fails WHERE fail_key LIKE %s AND failed_at < %s', ('rst-%', cutoff))
    for key, _limit in _reset_keys(ip, ident):
        q('INSERT INTO login_fails (fail_key, failed_at) VALUES (%s, %s)', (key, now))


def _email_valido(email):
    email = (email or '').strip()
    return bool(email and '@' in email and ' ' not in email)


def _emails_de_config():
    """user -> email desde archivos de config, sin inventar."""
    datos = {}
    aqui = Path(__file__).resolve().parent
    raiz = aqui.parent
    rutas = [
        aqui / 'asesores_emails_iniciales.json',
        raiz / 'config' / 'asesores_whatsapp.json',
        aqui / 'config' / 'asesores_whatsapp.json',
    ]
    for path in rutas:
        if not path.is_file():
            continue
        try:
            raw = path.read_text(encoding='utf-8')
            data = __import__('json').loads(raw)
        except Exception:
            continue
        if path.name == 'asesores_emails_iniciales.json' and isinstance(data, dict):
            for slug, email in data.items():
                slug, email = (slug or '').strip().lower(), (email or '').strip()
                if slug and _email_valido(email) and slug not in datos:
                    datos[slug] = email
            continue
        items = (data.get('asesores') if isinstance(data, dict) else data) or []
        for a in items:
            if not isinstance(a, dict):
                continue
            slug = (a.get('user') or '').strip().lower()
            email = (a.get('email') or '').strip()
            if slug and _email_valido(email) and slug not in datos:
                datos[slug] = email
    return datos


def email_de(q, slug, perfil_email=''):
    """Correo registrado para restablecer. Vacío si no hay uno usable."""
    slug = (slug or '').strip().lower()
    if not slug:
        return ''
    if _email_valido(perfil_email):
        return perfil_email.strip()
    if slug == 'jose':
        env = (os.environ.get('ADMIN_NOTIFY_EMAIL') or '').strip()
        if _email_valido(env):
            return env
        cfg = _emails_de_config().get('jose') or ''
        if _email_valido(cfg):
            return cfg
        return JOSE_FALLBACK_EMAIL
    if slug == 'mercadeo':
        env = (os.environ.get('MERCADEO_EMAIL') or '').strip()
        return env if _email_valido(env) else ''
    if slug == 'inventario':
        env = (os.environ.get('INVENTARIO_EMAIL') or '').strip()
        return env if _email_valido(env) else ''
    if _email_valido(perfil_email):
        return perfil_email.strip()
    return _emails_de_config().get(slug) or ''


def usuarios_sin_correo(q, slugs, email_fn):
    """Lista de slugs conocidos sin correo de restablecimiento (para el reporte, no para el cliente)."""
    falta = []
    for slug in slugs:
        if not email_fn(slug):
            falta.append(slug)
    return falta


def origen_publico_explicito():
    """PUBLIC_BASE_URL si está configurado (p. ej. https://online.grupoinmobiliarioforrent.com)."""
    val = (os.environ.get('PUBLIC_BASE_URL') or '').strip().rstrip('/')
    return val if val.startswith('https://') else ''


def origen_publico():
    """Origen absoluto para el enlace, sin secretos."""
    for key in ('PUBLIC_BASE_URL', 'RENDER_EXTERNAL_URL'):
        val = (os.environ.get(key) or '').strip().rstrip('/')
        if val:
            return val
    return ''


def url_restablecer(raw, origin):
    origin = (origin or '').rstrip('/')
    from urllib.parse import quote
    return f'{origin}/restablecer?token={quote(raw, safe="")}'


ASUNTO_RESET = 'For Rent Online · Restablecer contraseña'
ASUNTO_INVITE = 'For Rent Online · Crea tu contraseña'


def asunto_reset():
    return ASUNTO_RESET


def asunto_invitacion():
    return ASUNTO_INVITE


def _primer_nombre(nombre):
    return (nombre or '').strip().split(' ')[0] or ''


def cuerpo_reset(nombre, url):
    primero = _primer_nombre(nombre)
    saludo = f'Hola {primero},' if primero else 'Hola,'
    return (
        f'{saludo}\n\n'
        'Recibimos una solicitud para restablecer tu contraseña de For Rent Online.\n'
        'Abre este enlace para crear una nueva (vence en 1 hora y solo se puede usar una vez):\n\n'
        f'{url}\n\n'
        'Si no fuiste tú, ignora este correo. Tu contraseña actual sigue igual.\n\n'
        'Grupo Inmobiliario For Rent\n'
    )


def cuerpo_invitacion(nombre, usuario, url):
    primero = _primer_nombre(nombre)
    saludo = f'Hola {primero},' if primero else 'Hola,'
    return (
        f'{saludo}\n\n'
        'Te damos la bienvenida a For Rent Online, la app del equipo de Grupo Inmobiliario For Rent.\n'
        f'Tu usuario es: {usuario}\n\n'
        'Abre este enlace para crear tu contraseña (vence en 48 horas y solo se puede usar una vez):\n\n'
        f'{url}\n\n'
        'Después entra con tu usuario y la contraseña que elegiste.\n\n'
        'Grupo Inmobiliario For Rent\n'
    )


def _logo_url(url):
    from urllib.parse import urlparse
    u = urlparse(url or '')
    base = f'{u.scheme}://{u.netloc}' if u.scheme == 'https' and u.netloc else 'https://online.grupoinmobiliarioforrent.com'
    return base + '/static/logo-email.png'


def _html_correo(titulo, parrafos, boton, url, nota):
    from html import escape as e
    logo = _logo_url(url)
    ps = ''.join(
        f'<p style="margin:0 0 14px;font-size:15px;line-height:1.5;color:#1f2937">{p}</p>' for p in parrafos)
    return f"""<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(titulo)}</title></head>
<body style="margin:0;padding:0;background:#f3f4f6;font-family:Arial,Helvetica,sans-serif">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f3f4f6;padding:24px 12px">
<tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px;background:#ffffff;border-radius:14px;overflow:hidden">
<tr><td align="center" style="padding:26px 24px 8px"><img src="{e(logo, quote=True)}" width="200" alt="For Rent" style="display:block;width:200px;max-width:70%;height:auto;border:0"></td></tr>
<tr><td style="padding:10px 28px 4px"><h1 style="margin:0 0 16px;font-size:21px;line-height:1.3;color:#111827">{e(titulo)}</h1>{ps}</td></tr>
<tr><td align="center" style="padding:6px 28px 18px">
<a href="{e(url, quote=True)}" style="display:inline-block;background:#e55b01;color:#ffffff;text-decoration:none;font-weight:bold;font-size:16px;padding:14px 26px;border-radius:10px">{e(boton)}</a>
</td></tr>
<tr><td style="padding:0 28px 22px"><p style="margin:0 0 10px;font-size:13px;line-height:1.5;color:#6b7280">{nota}</p>
<p style="margin:0;font-size:12px;line-height:1.5;color:#9ca3af;word-break:break-all">Si el botón no abre, copia este enlace en tu navegador:<br><a href="{e(url, quote=True)}" style="color:#6b7280;text-decoration:underline;word-break:break-all">{e(url)}</a></p></td></tr>
<tr><td style="background:#111827;padding:14px 28px;text-align:center;font-size:12px;color:#d1d5db">Grupo Inmobiliario For Rent · For Rent Online</td></tr>
</table></td></tr></table></body></html>"""


def html_reset(nombre, url):
    from html import escape as e
    primero = _primer_nombre(nombre)
    return _html_correo(
        'Restablece tu contraseña',
        [f'Hola {e(primero)},' if primero else 'Hola,',
         'Recibimos una solicitud para restablecer tu contraseña de For Rent Online. '
         'Toca el botón para crear una nueva.'],
        'Crear contraseña nueva', url,
        'El enlace vence en 1 hora y solo se puede usar una vez. '
        'Si no fuiste tú, ignora este correo: tu contraseña actual sigue igual.')


def html_invitacion(nombre, usuario, url):
    from html import escape as e
    primero = _primer_nombre(nombre)
    return _html_correo(
        'Bienvenida a For Rent Online',
        [f'Hola {e(primero)},' if primero else 'Hola,',
         'Te damos la bienvenida a For Rent Online, la app del equipo de Grupo Inmobiliario For Rent.',
         f'Tu usuario es: <b>{e(usuario)}</b>. Toca el botón para crear tu contraseña.'],
        'Crear mi contraseña', url,
        'El enlace vence en 48 horas y solo se puede usar una vez. '
        'Después entra con tu usuario y la contraseña que elegiste.')


def cuerpo_registro_reset():
    return 'Se envió un enlace de restablecimiento. El enlace no se guarda en este registro.'


def cuerpo_registro_invitacion():
    return 'Se envió una invitación para crear contraseña. El enlace no se guarda en este registro.'


def emails_iguales(a, b):
    a, b = (a or '').strip().lower(), (b or '').strip().lower()
    return bool(a and b and hmac.compare_digest(a, b))
