"""For Rent - receptor de webhooks de WhatsApp Cloud API (Meta).

Endpoints
  GET  /health                       -> estado (sin secretos)
  GET  /webhook                      -> handshake de verificación de Meta (hub.mode / hub.verify_token / hub.challenge)
  POST /webhook                      -> eventos de Meta (mensajes y estados), valida X-Hub-Signature-256
  GET  /api/events?since_id=N        -> (Bearer WA_READ_KEY) mensajes/estados nuevos para los scripts de la caja
  POST /api/outbound                 -> (Bearer WA_READ_KEY) registra una respuesta enviada desde la caja
  GET  /api/last_inbound?wa_id=...   -> (Bearer WA_READ_KEY) último mensaje entrante de un número
  GET  /privacidad                   -> política de privacidad (pública, sin login)
  GET  /eliminar-datos               -> cómo solicitar la eliminación de datos (pública, sin login)
  GET  /terminos                     -> términos de servicio breves (pública, sin login)
  GET  /login                        -> inicio de sesión (cookie de sesión firmada)
  POST /login, GET|POST /logout      -> entrar / cerrar sesión
  GET|POST /olvide-contrasena        -> pedir enlace de restablecimiento (respuesta genérica)
  GET|POST /restablecer              -> nueva contraseña con token de un solo uso
  GET|POST /cambiar-contrasena       -> cambiar contraseña (sesión; pide la actual)
  GET  / y /portal                   -> portal For Rent (sesión; redirige a /login)
  GET  /panel                        -> bandeja de entrada (sesión; José ve todas, asesores solo las suyas, solo lectura)
  GET  /panel/data                   -> JSON de la bandeja (para auto-actualizar)
  POST /panel/responder              -> responder por WhatsApp desde la bandeja (sesión + CSRF; ventana 24 h; si
                                        está configurado GHL o Meta). Mismos permisos que /panel.
  GET  /inventario                   -> inventario propios y alianza (solo lectura; sin la red)

Variables de entorno
  DATABASE_URL                Postgres (Render). Si falta, usa SQLite local (solo pruebas).
  WA_VERIFY_TOKEN             token de verificación del webhook (o WA_VERIFY_TOKEN_SHA256 = sha256 hex del token)
  WA_READ_KEY                 llave Bearer de lectura (o WA_READ_KEY_SHA256 = sha256 hex de la llave)
  META_APP_SECRET             secreto de la app de Meta. Sin él NO se valida la firma (se registra un aviso).
  AUTO_REPLY_ENABLED=1        respuesta automática fuera de horario (apagada por defecto)
  AUTO_REPLY_TEXT, META_WA_TOKEN, WA_PHONE_NUMBER_ID, GRAPH_VERSION  (solo si AUTO_REPLY_ENABLED=1)
  PANEL_USERNAME              usuario de entrada del administrador (predeterminado: pintojosedaniel). El slug interno sigue siendo jose.
  PANEL_PASSWORD_SHA256       sha256 hex de la contraseña del portal (usuario: PANEL_USERNAME). También acepta PANEL_PASSWORD.
  PORTAL_ESTATUS_URL          enlace del panel admin del Sistema de Clientes
  PORTAL_CIERRES_URL          enlace del panel admin de Cierres (Sistema Contable)
  SECRET_KEY                  firma de la cookie de sesión del portal (no es una contraseña de usuario)
  META_WA_TOKEN, WA_PHONE_NUMBER_ID  activan el envío por Cloud API (si Meta lo permite).
  GHL_API_TOKEN, GHL_LOCATION_ID     activan el envío por WhatsApp/IG/FB a través de GHL y la
                              sincronización periódica de Conversaciones (fuente de la bandeja).
  WA_SEND_PROVIDER            ghl o meta. Si falta, se usa GHL cuando no hay credenciales de Meta.
  GHL_SYNC_INTERVAL_SEC       intervalo del hilo de sincronización (por defecto 45, mínimo 15).
  GHL_SYNC_MAX_SEC            tope de una pasada del hilo (por defecto 8).
  GHL_SYNC_HTTP_TIMEOUT_SEC   timeout de cada llamada a GHL (por defecto 8).
  GHL_SYNC_DISABLED=1         apaga el hilo de fondo (las pruebas lo hacen solas).
  META_SOCIAL_INBOX=1         muestra Instagram/Facebook en la bandeja (solo admin, solo lectura) usando
                              META_PAGE_TOKEN o META_PAGE_TOKEN_FILE (token de página). Apagado por defecto.
"""
import csv, hashlib, hmac, html, io, ipaddress, json, logging, os, re, sqlite3, threading, time, urllib.request
from pathlib import Path as _Path
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from functools import wraps
from urllib.parse import parse_qs, quote, urlparse

from flask import Flask, Response, abort, g, jsonify, make_response, redirect, render_template, request, send_file, session

import notif
import passwords
import portal_lib
import inmueble_publico as inmueble_publico_lib
import venezuela_renace
import alianzas_asignaciones
import vr_store
import mensajes
import portales
import bandeja
import redes
import marketplace
import redes_inmueble
import inmuebles
import carga
import adjuntos
import comisiones
import push
import visibilidad
import planificador as planif
import ghl_sync
import clientes_sync
import buscador_clientes
import usuarios_inactivos

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('wa')
app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY') or os.urandom(32)
app.config.update(
    SESSION_COOKIE_NAME='forrent_session',
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=bool(os.environ.get('RENDER')),
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)
CARACAS = ZoneInfo('America/Caracas')
STARTED = datetime.now(timezone.utc).isoformat()

# ---------------------------------------------------------------- base de datos
DB_URL = os.environ.get('DATABASE_URL', '')
IS_PG = DB_URL.startswith('postgres')
_lock = threading.Lock()
_query_count = 0
_tls = threading.local()
# En producción reutilizamos la conexión por hilo (cada q() abría y cerraba una, caro en Postgres).
_REUSE_DB = IS_PG and bool(os.environ.get('RENDER'))

if IS_PG:
    import psycopg
    from psycopg.types.json import Jsonb


def _conn_cerrada(c):
    """True si la conexión guardada ya no sirve (p. ej. la base la cerró por mantenimiento)."""
    try:
        return bool(getattr(c, 'closed', False)) or bool(getattr(c, 'broken', False))
    except Exception:
        return True


def _descartar_conn(attr):
    c = getattr(_tls, attr, None)
    setattr(_tls, attr, None)
    if c is not None:
        try:
            c.close()
        except Exception:
            pass


def _es_error_conexion(e):
    """Errores de conexión caída de psycopg (OperationalError / InterfaceError), sin importar psycopg en SQLite."""
    for k in type(e).__mro__:
        if k.__name__ in ('OperationalError', 'InterfaceError') and (k.__module__ or '').startswith('psycopg'):
            return True
    return False


def _conn():
    if _REUSE_DB:
        c = getattr(_tls, 'conn', None)
        if c is not None:
            if not _conn_cerrada(c):
                return c
            _descartar_conn('conn')
    if IS_PG:
        c = psycopg.connect(DB_URL, autocommit=True)
    else:
        c = sqlite3.connect(os.environ.get('SQLITE_PATH', 'wa_local.db'), check_same_thread=False)
        c.row_factory = sqlite3.Row
    if _REUSE_DB:
        _tls.conn = c
    return c


def q(sql, args=(), fetch=False):
    """Ejecuta SQL escrito con %s; adapta a SQLite cuando hace falta."""
    global _query_count
    _query_count += 1
    if not IS_PG:
        sql = sql.replace('%s', '?')
        args = tuple(json.dumps(a, ensure_ascii=False) if isinstance(a, (dict, list)) else a for a in args)
    else:
        args = tuple(Jsonb(a) if isinstance(a, (dict, list)) else a for a in args)
    with _lock:
        for intento in (1, 2):
            c = _conn()
            try:
                cur = c.execute(sql, args)
                rows = cur.fetchall() if fetch else None
                if not IS_PG: c.commit()
                if rows is None: return None
                cols = [d[0] for d in cur.description]
                return [dict(zip(cols, r)) for r in rows]
            except Exception as e:
                # Conexión reutilizada que la base cerró: se descarta y se reintenta UNA vez con una nueva.
                # Con autocommit, una sentencia que falla por conexión caída no quedó aplicada.
                if intento == 1 and _REUSE_DB and _es_error_conexion(e):
                    log.warning('db: conexión cerrada, reconectando (%s)', type(e).__name__)
                    _descartar_conn('conn')
                    continue
                raise
            finally:
                if not _REUSE_DB:
                    c.close()


def q_fondo(sql, args=(), fetch=False):
    """Consulta del hilo de sync: conexión propia, sin el lock de los requests.

    En SQLite (pruebas) reutiliza q() para no abrir otra conexión al mismo archivo.
    """
    if not IS_PG:
        return q(sql, args, fetch=fetch)
    global _query_count
    _query_count += 1
    args = tuple(Jsonb(a) if isinstance(a, (dict, list)) else a for a in args)
    for intento in (1, 2):
        c = getattr(_tls, 'sync_conn', None)
        if c is not None and _conn_cerrada(c):
            _descartar_conn('sync_conn')
            c = None
        if c is None:
            c = psycopg.connect(DB_URL, autocommit=True)
            _tls.sync_conn = c
        try:
            cur = c.execute(sql, args)
            rows = cur.fetchall() if fetch else None
        except Exception as e:
            if intento == 1 and _es_error_conexion(e):
                log.warning('db fondo: conexión cerrada, reconectando (%s)', type(e).__name__)
                _descartar_conn('sync_conn')
                continue
            raise
        if rows is None:
            return None
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in rows]


SERIAL = 'BIGSERIAL PRIMARY KEY' if IS_PG else 'INTEGER PRIMARY KEY AUTOINCREMENT'
JSONT = 'JSONB' if IS_PG else 'TEXT'


def _ensure_col(table, col, typ='TEXT'):
    """Agrega una columna si la tabla ya existía sin ella (SQLite y Postgres)."""
    if not IS_PG:
        cols = q(f'PRAGMA table_info({table})', fetch=True) or []
        if col in {r['name'] for r in cols}:
            return
        q(f'ALTER TABLE {table} ADD COLUMN {col} {typ}')
        return
    try:
        q(f'ALTER TABLE {table} ADD COLUMN {col} {typ}')
    except Exception as e:
        if 'already exists' in str(e).lower() or 'duplicate' in str(e).lower():
            return
        raise



def init_db():
    q(f"""CREATE TABLE IF NOT EXISTS raw_events (
        id {SERIAL}, received_at TEXT NOT NULL, signature_ok INTEGER, payload {JSONT})""")
    # kind: message | status | outbound
    q(f"""CREATE TABLE IF NOT EXISTS wa_events (
        id {SERIAL}, kind TEXT NOT NULL, wamid TEXT, wa_id TEXT, name TEXT, direction TEXT,
        msg_type TEXT, text TEXT, ts TEXT, status TEXT, auto INTEGER DEFAULT 0, source TEXT,
        phone_number_id TEXT, received_at TEXT NOT NULL, data {JSONT})""")
    q("CREATE UNIQUE INDEX IF NOT EXISTS wa_events_uniq ON wa_events (kind, wamid, status)")
    q("CREATE INDEX IF NOT EXISTS wa_events_waid ON wa_events (wa_id, id)")
    # Índices de la bandeja (aditivos): la lista no debe recorrer toda wa_events.
    q("""CREATE INDEX IF NOT EXISTS wa_events_lista_ts
         ON wa_events (wa_id, COALESCE(ts, received_at) DESC, id DESC)
         WHERE kind IN ('message', 'outbound') AND wa_id IS NOT NULL AND wa_id <> ''""")
    q("""CREATE INDEX IF NOT EXISTS wa_events_inbound_ts
         ON wa_events (wa_id, COALESCE(ts, received_at))
         WHERE kind IN ('message', 'outbound') AND direction='inbound'""")
    q("""CREATE INDEX IF NOT EXISTS wa_events_outbound_ts
         ON wa_events (wa_id, COALESCE(ts, received_at))
         WHERE kind IN ('message', 'outbound') AND direction='outbound'""")
    q("""CREATE INDEX IF NOT EXISTS wa_events_status_wamid
         ON wa_events (wamid)
         WHERE kind='status' AND wamid IS NOT NULL AND wamid <> ''""")
    q("""CREATE INDEX IF NOT EXISTS wa_events_nombres
         ON wa_events (wa_id, id DESC)
         WHERE name IS NOT NULL AND name <> ''""")
    q("""CREATE TABLE IF NOT EXISTS mensajes_last_seen (
        user_slug TEXT NOT NULL, wa_id TEXT NOT NULL, seen_at TEXT NOT NULL,
        PRIMARY KEY (user_slug, wa_id))""")
    q(f"""CREATE TABLE IF NOT EXISTS asesor_clientes (
        id {SERIAL}, asesor_slug TEXT NOT NULL, nombre TEXT NOT NULL, telefono TEXT NOT NULL,
        operacion TEXT, tipo TEXT, zona TEXT, presupuesto TEXT, origen_nota TEXT,
        status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    q("CREATE UNIQUE INDEX IF NOT EXISTS asesor_clientes_uniq ON asesor_clientes (asesor_slug, telefono)")
    q("CREATE INDEX IF NOT EXISTS asesor_clientes_slug ON asesor_clientes (asesor_slug, id)")
    BLOBT = 'BYTEA' if IS_PG else 'BLOB'
    q(f"""CREATE TABLE IF NOT EXISTS asesor_perfil (
        asesor_slug TEXT PRIMARY KEY, telefono TEXT, email TEXT, cedula TEXT, bio TEXT, zonas TEXT,
        foto {BLOBT}, foto_mime TEXT, updated_at TEXT)""")
    q(f"""CREATE TABLE IF NOT EXISTS captacion_solicitudes (
        id {SERIAL}, asesor_slug TEXT NOT NULL, accion TEXT NOT NULL, codigo TEXT, titulo TEXT, operacion TEXT,
        tipo TEXT, zona TEXT, precio TEXT, origen TEXT, nota TEXT, estado TEXT NOT NULL, created_at TEXT NOT NULL,
        revisado_por TEXT, revisado_at TEXT, nota_revision TEXT)""")
    _ensure_col('captacion_solicitudes', 'revisado_por')
    _ensure_col('captacion_solicitudes', 'revisado_at')
    _ensure_col('captacion_solicitudes', 'nota_revision')
    # F2 (móvil): tokens de un solo uso contra el doble envío. Tabla nueva y aditiva; no toca datos existentes.
    q("""CREATE TABLE IF NOT EXISTS form_idem (
        token TEXT PRIMARY KEY, user_slug TEXT NOT NULL, form TEXT NOT NULL, ts BIGINT NOT NULL)""")
    q(f"""CREATE TABLE IF NOT EXISTS asesor_visitas (
        id {SERIAL}, asesor_slug TEXT NOT NULL, fecha TEXT, hora TEXT, cliente TEXT NOT NULL, inmueble TEXT,
        nota TEXT, created_at TEXT NOT NULL)""")
    q(f"""CREATE TABLE IF NOT EXISTS asesor_ofertas (
        id {SERIAL}, asesor_slug TEXT NOT NULL, tipo TEXT NOT NULL, cliente TEXT NOT NULL, inmueble TEXT,
        monto TEXT, fecha TEXT, nota TEXT, created_at TEXT NOT NULL)""")
    q(f"""CREATE TABLE IF NOT EXISTS actividades (
        id {SERIAL}, titulo TEXT NOT NULL, fecha TEXT NOT NULL, hora TEXT, modalidad TEXT NOT NULL,
        enlace_lugar TEXT, destinatarios TEXT NOT NULL, creado_por TEXT, created_at TEXT NOT NULL)""")
    q(f"""CREATE TABLE IF NOT EXISTS email_outbox (
        id {SERIAL}, to_slug TEXT, to_addr TEXT, asunto TEXT, cuerpo TEXT, evento TEXT, estado TEXT,
        motivo TEXT, created_at TEXT NOT NULL)""")
    try:
        notif.init_cola(q, SERIAL)  # cola de correos que envía la caja (EMAIL_TRANSPORT=queue)
    except Exception:
        log.exception('notif.init_cola')
    q("""CREATE TABLE IF NOT EXISTS asignaciones_notificadas (
        asesor_slug TEXT NOT NULL, cliente_id TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY (asesor_slug, cliente_id))""")
    # Restore point taken once, before the GHL history import. Never overwritten.
    q("CREATE TABLE IF NOT EXISTS bak_pre_ghl_import_wa_events AS SELECT * FROM wa_events")
    q("CREATE TABLE IF NOT EXISTS bak_pre_ghl_import_raw_events AS SELECT * FROM raw_events")
    q(f"""CREATE TABLE IF NOT EXISTS portal_datos (
        nombre TEXT PRIMARY KEY, datos {JSONT}, actualizado TEXT)""")
    # Contadores de intentos fallidos del login. Tabla nueva y aditiva: no altera tablas existentes.
    q(f"""CREATE TABLE IF NOT EXISTS login_fails (
        id {SERIAL}, fail_key TEXT NOT NULL, failed_at TEXT NOT NULL)""")
    q("CREATE INDEX IF NOT EXISTS login_fails_key_at ON login_fails (fail_key, failed_at)")
    # Bitácora de «Ver como asesora»: quién (admin real) hizo qué, sin guardar secretos.
    q(f"""CREATE TABLE IF NOT EXISTS ver_como_audit (
        id {SERIAL}, ts TEXT NOT NULL, admin_slug TEXT NOT NULL,
        view_as TEXT, method TEXT NOT NULL, path TEXT NOT NULL, action TEXT NOT NULL)""")
    q("CREATE INDEX IF NOT EXISTS ver_como_audit_ts ON ver_como_audit (ts)")
    # 29-nov-2026: ficha estructurada de cada asignación (mismos datos del correo v2). Aditiva.
    q("""CREATE TABLE IF NOT EXISTS asignacion_fichas (
        cid TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    try:
        passwords.init(q, SERIAL)  # Credenciales en BD y tokens de restablecimiento (aditivas)
    except Exception:
        log.exception('passwords.init')
    try:
        portales.init(q, IS_PG)  # Mercadeo: crm_portal_links (aditiva)
    except Exception:
        log.exception('portales.init')
    try:
        marketplace.init(q, IS_PG)  # Facebook Marketplace por inmueble (aditiva)
    except Exception:
        log.exception('marketplace.init')
    try:
        redes_inmueble.init(q, IS_PG)  # Publicaciones en redes por inmueble (aditiva)
    except Exception:
        log.exception('redes_inmueble.init')
    try:
        vr_store.init(q, IS_PG)  # Venezuela Renace: inmuebles, fotos y fichas públicas en la base (aditivas)
    except Exception:
        log.exception('vr_store.init')
    try:
        alianzas_asignaciones.init(q, IS_PG)  # Construcción de alianzas: alianza_asignaciones + bitácora (aditivas, aparte de clientes)
    except Exception:
        log.exception('alianzas_asignaciones.init')
    try:
        carga.init(q, IS_PG)  # Carga única (PRUEBA): carga_inmuebles/carga_fotos/carga_log (aditivas)
    except Exception:
        log.exception('carga.init')
    try:
        planif.init(q, IS_PG)  # Planificador propio: social_accounts/social_posts/social_media/social_meta (aditivas)
    except Exception:
        log.exception('planificador.init')
    try:
        adjuntos.init(q, IS_PG)  # Adjuntos de ofertas/reservas en la base (sobreviven al redeploy si hay Postgres)
    except Exception:
        log.exception('adjuntos.init')
    try:
        comisiones.init(q, IS_PG)  # Módulo 4. Comisiones: comisiones/cuotas/cobros/pagos (aditivas)
    except Exception:
        log.exception('comisiones.init')
    try:
        push.init(q, SERIAL)  # Avisos push: suscripciones por dispositivo y asignaciones ya vistas
    except Exception:
        log.exception('push.init')
    try:
        visibilidad.init(q)  # Nuevos ocultos hasta 0 sin estatus: asignacion_liberadas y regla_config (aditivas)
    except Exception:
        log.exception('visibilidad.init')
    try:
        usuarios_inactivos.init(q)  # Usuario inactivo: sin acceso (aditiva)
        usuarios_inactivos.aplicar_reactivaciones(q)  # Reactivaciones de una sola vez (p. ej. Ana, 9-dic)
    except Exception:
        log.exception('usuarios_inactivos.init')
    try:
        ghl_sync.ensure_tables(q)
    except Exception:
        log.exception('ghl_sync.ensure_tables')
    seed_emails_perfil()



def seed_emails_perfil():
    """Correos iniciales desde TABLA_ASESORES_GHL_WASI.csv, config/asesores_whatsapp.json,
    asesores_emails_iniciales.json y PORTAL_ASESORES_EMAILS. Solo rellena perfiles sin correo."""
    datos = {}

    def poner(slug, email):
        slug, email = (slug or '').strip().lower(), (email or '').strip()
        if slug and '@' in email and ' ' not in email and portal_lib.asesor_by_user(slug) and slug not in datos:
            datos[slug] = email

    def slug_por_nombre(nombre):
        n = portal_lib.norm(nombre or '')
        if not n:
            return None
        for a in portal_lib.asesores_meta():
            cand = [a.get('user'), a.get('name'), *(a.get('aliases') or [])]
            if n in {portal_lib.norm(x) for x in cand if x}:
                return a['user']
        return None

    aqui = _Path(__file__).resolve().parent
    raiz = aqui.parent
    for path in (raiz / 'TABLA_ASESORES_GHL_WASI.csv', aqui / 'TABLA_ASESORES_GHL_WASI.csv', aqui / 'data' / 'TABLA_ASESORES_GHL_WASI.csv'):
        if not path.is_file():
            continue
        try:
            with path.open(newline='', encoding='utf-8') as f:
                for row in csv.DictReader(f):
                    poner(slug_por_nombre(row.get('nombre_ghl') or row.get('nombre_wasi')), row.get('email'))
        except Exception:
            log.warning('No pude leer correos desde %s', path)

    for path in (raiz / 'config' / 'asesores_whatsapp.json', aqui / 'config' / 'asesores_whatsapp.json'):
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            for a in (raw.get('asesores') if isinstance(raw, dict) else raw) or []:
                if isinstance(a, dict):
                    poner(a.get('user') or slug_por_nombre(a.get('nombre') or a.get('name')), a.get('email'))
        except Exception:
            log.warning('No pude leer correos desde %s', path)

    bundled = aqui / 'asesores_emails_iniciales.json'
    if bundled.is_file():
        try:
            for slug, email in (json.loads(bundled.read_text(encoding='utf-8')) or {}).items():
                poner(slug, email)
        except Exception:
            log.warning('asesores_emails_iniciales.json no es JSON válido')

    raw = os.environ.get('PORTAL_ASESORES_EMAILS', '').strip()
    if raw:
        try:
            for slug, email in json.loads(raw).items():
                poner(slug, email)
        except Exception:
            log.warning('PORTAL_ASESORES_EMAILS no es JSON válido')

    n = 0
    for slug, email in datos.items():
        rows = q('SELECT email FROM asesor_perfil WHERE asesor_slug=%s', (slug,), fetch=True) or []
        if not rows:
            q('INSERT INTO asesor_perfil (asesor_slug, email, updated_at) VALUES (%s,%s,%s)', (slug, email, None))
            n += 1
        elif not (rows[0].get('email') or '').strip():
            q('UPDATE asesor_perfil SET email=%s WHERE asesor_slug=%s', (email, slug))
            n += 1
    return n



# ---------------------------------------------------------------- utilidades
def _sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def _secret_matches(given, plain_env, sha_env):
    if not given: return False
    plain, sha = os.environ.get(plain_env), os.environ.get(sha_env)
    if plain: return hmac.compare_digest(given, plain)
    if sha: return hmac.compare_digest(_sha(given), sha.lower())
    return False


def require_read_key():
    h = request.headers.get('Authorization', '')
    if not (h.startswith('Bearer ') and _secret_matches(h[7:].strip(), 'WA_READ_KEY', 'WA_READ_KEY_SHA256')):
        abort(401)


def now_iso():
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------- F2 móvil: doble envío
# Cada formulario sensible lleva un token de un solo uso (campo oculto «idem»). El primer POST lo reclama;
# un segundo POST con el mismo token (doble toque, reintento del navegador) no repite la acción.
# Sin token (página vieja en caché) se comporta exactamente como antes.
IDEM_TTL_S = 24 * 3600
_idem_purga = {'t': 0.0}


def idem_token():
    import secrets
    return secrets.token_urlsafe(16)


def _idem_claim(user_slug, form_name):
    """True si este envío debe procesarse; False si es un duplicado del mismo formulario."""
    tok = (request.form.get('idem') or '').strip()
    if not tok or len(tok) > 64:
        return True
    ahora = time.time()
    try:
        if ahora - _idem_purga['t'] > 3600:
            _idem_purga['t'] = ahora
            q('DELETE FROM form_idem WHERE ts < %s', (int(ahora - IDEM_TTL_S),))
    except Exception:
        log.warning('form_idem: no se pudo purgar')
    try:
        q('INSERT INTO form_idem (token, user_slug, form, ts) VALUES (%s,%s,%s,%s)', (tok, user_slug, form_name, int(ahora)))
        return True
    except Exception as e:
        m = str(e).lower()
        if 'unique' in m or 'duplicate' in m or 'primary key' in m:
            log.info('form_idem: envío duplicado ignorado (%s)', form_name)
            return False
        log.warning('form_idem: %s', type(e).__name__)
        return True  # si la tabla falla, no bloquear un guardado legítimo


def _idem_release():
    tok = (request.form.get('idem') or '').strip()
    if tok:
        try:
            q('DELETE FROM form_idem WHERE token=%s', (tok,))
        except Exception:
            pass


app.jinja_env.globals['idem_token'] = idem_token

# ---------------------------------------------------------------- F4 móvil: caché de estáticos versionados
# Solo CSS y logos/favicons enlazados con ?v=<hash del archivo>. Al cambiar el archivo cambia el hash y la URL.
# El HTML con datos de clientes sigue con su Cache-Control actual (private, no-store).
STATIC_VERSIONADOS = {'app.css', 'inmuebles.css', 'logo.webp', 'logo-1200.webp', 'logo.png', 'logo-blanco.webp', 'logo-blanco.png', 'caracas-hero.webp', 'mod-inventario.webp', 'mod-clientes.webp', 'mod-operaciones.webp', 'mod-comisiones.webp', 'mod-rendimiento.webp', 'favicon.ico', 'favicon-32.png', 'inicio-equipo.webp'}
_static_hash = {}


def _hash_static(name):
    h = _static_hash.get(name)
    if h is None:
        try:
            with open(os.path.join(app.static_folder, name), 'rb') as fh:
                h = hashlib.sha256(fh.read()).hexdigest()[:12]
        except OSError:
            h = ''
        _static_hash[name] = h
    return h


def static_v(name):
    h = _hash_static(name) if name in STATIC_VERSIONADOS else ''
    return f'/static/{name}?v={h}' if h else f'/static/{name}'


app.jinja_env.globals['static_v'] = static_v
app.jinja_env.globals['copia_prueba'] = os.environ.get('PORTAL_COPIA_PRUEBA', '').strip()

# Versión publicada: el teléfono (PWA) compara al volver a la app y recarga si cambió.
# No hay service worker; el HTML ya va con no-store. Esto cubre la app restaurada desde memoria.
def _build_local():
    # Igual en todos los workers: hash de app.py y plantillas (sin hora, para no recargar en bucle).
    h = hashlib.sha256()
    base = os.path.dirname(os.path.abspath(__file__))
    for root in (base, os.path.join(base, 'templates')):
        try:
            for n in sorted(os.listdir(root)):
                if n.endswith(('.py', '.html')):
                    with open(os.path.join(root, n), 'rb') as fh:
                        h.update(fh.read())
        except OSError:
            pass
    return h.hexdigest()[:12]


APP_BUILD = (os.environ.get('RENDER_GIT_COMMIT') or '').strip()[:12] or _build_local()
app.jinja_env.globals['app_build'] = APP_BUILD
app.jinja_env.filters['por_asesor'] = portal_lib.agrupar_por_asesor
app.jinja_env.globals['por_asesor_tiles'] = portal_lib.BALDOSAS_POR_ASESOR


@app.get('/app-build')
def app_build():
    r = make_response(jsonify({'build': APP_BUILD}))
    r.headers['Cache-Control'] = 'no-store'
    return r


def _base_publica():
    b = (os.environ.get('PUBLIC_BASE_URL') or '').strip().rstrip('/')
    if b:
        return b
    u = request.host_url.rstrip('/')
    return u if ('localhost' in u or '127.0.0.1' in u) else u.replace('http://', 'https://', 1)


def _inmueble_publico_resp(html, status=200, cache='public, max-age=300'):
    r = make_response(html, status)
    r.headers['Cache-Control'] = cache
    r.headers['X-Robots-Tag'] = 'noindex, nofollow'
    r.headers['Referrer-Policy'] = 'same-origin'
    r.headers['X-Content-Type-Options'] = 'nosniff'
    return r


@app.get('/inmueble/<slug>')
def inmueble_publico(slug):
    """Página pública (sin login) de un inmueble para clientes: fotos y datos, sin datos del captador."""
    item = inmueble_publico_lib.buscar(slug)
    db = _vr_ficha_db(slug)
    if db:
        item = dict(item or {}, **{k: v for k, v in db.items() if k != 'piso_auto'})
    if not item:
        return _inmueble_publico_resp(
            render_template('inmueble_publico_404.html', wa=inmueble_publico_lib.wa_general()), 404, 'no-store')
    d = inmueble_publico_lib.preparar(item, _base_publica())
    return _inmueble_publico_resp(render_template('inmueble_publico.html', d=d))


@app.after_request
def _cache_estaticos(resp):
    if request.path.startswith('/static/') and resp.status_code in (200, 304):
        name = request.path[len('/static/'):]
        v = request.args.get('v') or ''
        if name in STATIC_VERSIONADOS and v and v == _hash_static(name):
            resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    # Acciones (no GET) en modo «ver como»: quedan a nombre del admin real.
    if (getattr(g, 'view_as', None)
            and request.method not in ('GET', 'HEAD', 'OPTIONS')
            and request.path not in ('/ver-como', '/volver-a-mi-cuenta', '/logout')
            and resp.status_code < 500):
        _ver_como_audit('escribir', view_as=g.view_as.get('user') or '')
    return resp


def ts_iso(unix):
    try: return datetime.fromtimestamp(int(unix), timezone.utc).isoformat()
    except Exception: return now_iso()


def message_text(m):
    t = m.get('type')
    if t == 'text': return (m.get('text') or {}).get('body', '')
    if t in ('image', 'video', 'document', 'sticker'): return (m.get(t) or {}).get('caption', '') or ''
    if t == 'button': return (m.get('button') or {}).get('text', '')
    if t == 'interactive':
        i = m.get('interactive') or {}
        r = i.get('button_reply') or i.get('list_reply') or {}
        return r.get('title', '')
    if t == 'reaction': return (m.get('reaction') or {}).get('emoji', '')
    if t == 'location':
        l = m.get('location') or {}
        return f"[ubicación] {l.get('name') or ''} {l.get('address') or ''} {l.get('latitude')},{l.get('longitude')}".strip()
    return ''


def insert_event(**kw):
    cols = ['kind', 'wamid', 'wa_id', 'name', 'direction', 'msg_type', 'text', 'ts', 'status', 'auto',
            'source', 'phone_number_id', 'received_at', 'data']
    vals = [kw.get(c) for c in cols]
    vals[cols.index('received_at')] = vals[cols.index('received_at')] or now_iso()
    conflict = 'ON CONFLICT DO NOTHING' if IS_PG else ''
    verb = 'INSERT' if IS_PG else 'INSERT OR IGNORE'
    q(f"{verb} INTO wa_events ({','.join(cols)}) VALUES ({','.join(['%s'] * len(cols))}) {conflict}", vals)


# ---------------------------------------------------------------- rutas
@app.get('/health')
def health():
    try:
        q('SELECT 1', fetch=True); db = 'ok'
    except Exception as e:
        db = f'error: {type(e).__name__}'
    return jsonify(ok=db == 'ok', db=db, storage='postgres' if IS_PG else 'sqlite', started=STARTED,
                   signature_validation=bool(os.environ.get('META_APP_SECRET')),
                   verify_token_set=bool(os.environ.get('WA_VERIFY_TOKEN') or os.environ.get('WA_VERIFY_TOKEN_SHA256')),
                   read_key_set=bool(os.environ.get('WA_READ_KEY') or os.environ.get('WA_READ_KEY_SHA256')),
                   auto_reply=os.environ.get('AUTO_REPLY_ENABLED') == '1')


@app.get('/healthz')
def healthz():
    return 'ok'


@app.get('/webhook')
def verify():
    mode = request.args.get('hub.mode'); tok = request.args.get('hub.verify_token'); ch = request.args.get('hub.challenge', '')
    if mode == 'subscribe' and _secret_matches(tok, 'WA_VERIFY_TOKEN', 'WA_VERIFY_TOKEN_SHA256'):
        log.info('Webhook verificado por Meta')
        return ch, 200, {'Content-Type': 'text/plain'}
    log.warning('Verificación de webhook rechazada (mode=%s)', mode)
    return 'forbidden', 403


@app.post('/webhook')
def receive():
    raw = request.get_data()
    secret = os.environ.get('META_APP_SECRET')
    sig_ok = None
    if secret:
        given = request.headers.get('X-Hub-Signature-256', '')
        exp = 'sha256=' + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(given, exp):
            log.warning('Firma X-Hub-Signature-256 inválida: evento descartado')
            return 'invalid signature', 403
        sig_ok = 1
    else:
        log.warning('META_APP_SECRET no configurado: evento aceptado SIN validar firma')
    try:
        body = json.loads(raw or b'{}')
    except Exception:
        return 'bad json', 400
    q('INSERT INTO raw_events (received_at, signature_ok, payload) VALUES (%s,%s,%s)', (now_iso(), sig_ok, body))
    n_msg = n_st = 0
    for entry in body.get('entry') or []:
        for ch in entry.get('changes') or []:
            v = ch.get('value') or {}
            pnid = (v.get('metadata') or {}).get('phone_number_id')
            names = {c.get('wa_id'): (c.get('profile') or {}).get('name') for c in v.get('contacts') or []}
            for m in v.get('messages') or []:
                mid = m.get('id')
                if mid and ghl_sync.existe_meta_ya(q, mid, is_pg=IS_PG):
                    n_msg += 1
                    continue
                insert_event(kind='message', wamid=mid, wa_id=m.get('from'), name=names.get(m.get('from')),
                             direction='inbound', msg_type=m.get('type'), text=message_text(m),
                             ts=ts_iso(m.get('timestamp')), status='', source='meta', phone_number_id=pnid, data=m)
                n_msg += 1
                maybe_auto_reply(m.get('from'), pnid)
            for s in v.get('statuses') or []:
                insert_event(kind='status', wamid=s.get('id'), wa_id=s.get('recipient_id'), direction='outbound',
                             ts=ts_iso(s.get('timestamp')), status=s.get('status') or '', source='meta',
                             phone_number_id=pnid, data=s)
                n_st += 1
    log.info('Evento guardado: %d mensajes, %d estados', n_msg, n_st)
    return 'EVENT_RECEIVED', 200


@app.get('/api/events')
def api_events():
    require_read_key()
    since = int(request.args.get('since_id', 0)); limit = min(int(request.args.get('limit', 500)), 2000)
    rows = q('SELECT * FROM wa_events WHERE id > %s ORDER BY id LIMIT %s', (since, limit), fetch=True)
    for r in rows:
        if isinstance(r.get('data'), str):
            try: r['data'] = json.loads(r['data'])
            except Exception: pass
    return jsonify(events=rows, last_id=rows[-1]['id'] if rows else since)


@app.post('/api/outbound')
def api_outbound():
    require_read_key()
    b = request.get_json(force=True) or {}
    if not b.get('wa_id'): abort(400)
    insert_event(kind='outbound', wamid=b.get('wamid') or f"local-{time.time_ns()}", wa_id=b['wa_id'],
                 direction='outbound', msg_type='text', text=b.get('text', ''), ts=b.get('ts') or now_iso(),
                 status='', auto=1 if b.get('auto') else 0, source=b.get('source') or 'box', data=b)
    return jsonify(ok=True)


@app.get('/api/last_inbound')
def api_last_inbound():
    require_read_key()
    wa = request.args.get('wa_id', '')
    rows = q("SELECT id, wamid, ts, name, text FROM wa_events WHERE kind='message' AND wa_id=%s ORDER BY ts DESC LIMIT 1",
             (wa,), fetch=True)
    return jsonify(last_inbound=rows[0] if rows else None)


# ---------------------------------------------------------------- panel de entrada (solo lectura)
PANEL_USER = portal_lib.ADMIN_SLUG  # slug interno; el login usa portal_lib.panel_username()
MESES = ('enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio',
         'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre')
MESES_CORTOS = ('ene', 'feb', 'mar', 'abr', 'may', 'jun',
                'jul', 'ago', 'sep', 'oct', 'nov', 'dic')
TIPO_ETIQUETA = {
    'text': '', 'image': 'Imagen', 'audio': 'Audio', 'video': 'Video',
    'document': 'Documento', 'sticker': 'Sticker', 'location': 'Ubicación',
    'reaction': 'Reacción', 'button': 'Botón', 'interactive': 'Interactivo',
    'contacts': 'Contacto', 'unsupported': 'No soportado',
}
STATUS_ETIQUETA = {
    'sent': 'Enviado', 'delivered': 'Entregado', 'read': 'Leído',
    'failed': 'Falló', 'deleted': 'Eliminado',
}


LOGIN_FAIL_WINDOW = 15 * 60
LOGIN_FAIL_MAX_USER_IP = 5   # fallos por usuario+IP en la ventana
LOGIN_FAIL_MAX_IP = 20       # fallos de la misma IP (cualquier usuario) en la ventana


def _valid_ip(value):
    """Devuelve una IP canónica o '' si el valor no es una IPv4/IPv6 válida."""
    value = (value or '').strip()
    if not value:
        return ''
    if value.startswith('[') and ']' in value:
        value = value[1:value.index(']')]
    # Algunos proxies envían IPv4:puerto
    if value.count(':') == 1 and '.' in value:
        value = value.rsplit(':', 1)[0]
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return ''


def _client_ip():
    """IP real del visitante detrás de Cloudflare + Render, sin fiarse de un XFF crudo."""
    cf = _valid_ip(request.headers.get('CF-Connecting-IP', ''))
    if cf:
        return cf
    xf = request.headers.get('X-Forwarded-For', '')
    if xf:
        first = _valid_ip(xf.split(',')[0])
        if first:
            return first
    return _valid_ip(request.remote_addr) or '0.0.0.0'


def _login_fail_keys(username=''):
    """Claves y topes: por IP (amplio) y por usuario+IP (estricto). Sin clave global de usuario."""
    ip = _client_ip()
    keys = [('ip:' + ip, LOGIN_FAIL_MAX_IP)]
    user = (username or '').strip().lower()
    if user:
        keys.append(('uip:' + user + '|' + ip, LOGIN_FAIL_MAX_USER_IP))
    return keys


def _login_fail_cutoff():
    return (datetime.now(timezone.utc) - timedelta(seconds=LOGIN_FAIL_WINDOW)).isoformat()


def _purge_old_login_fails():
    q('DELETE FROM login_fails WHERE failed_at < %s', (_login_fail_cutoff(),))


def _parse_failed_at(val):
    try:
        ts = datetime.fromisoformat(val)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


def _login_block_seconds(username=''):
    """Segundos que faltan para levantar el bloqueo más largo, o 0 si no está bloqueado."""
    cutoff = _login_fail_cutoff()
    now = datetime.now(timezone.utc)
    wait = 0
    for key, limit in _login_fail_keys(username):
        rows = q(
            'SELECT failed_at FROM login_fails WHERE fail_key=%s AND failed_at >= %s ORDER BY failed_at ASC',
            (key, cutoff), fetch=True,
        ) or []
        if len(rows) < limit:
            continue
        oldest = _parse_failed_at(rows[0]['failed_at'])
        remaining = int((oldest + timedelta(seconds=LOGIN_FAIL_WINDOW) - now).total_seconds())
        if remaining > wait:
            wait = remaining
    return wait


def _login_block_minutes(username=''):
    secs = _login_block_seconds(username)
    if secs <= 0:
        return 0
    return max(1, (secs + 59) // 60)


def _too_many_login_fails(username=''):
    return _login_block_seconds(username) > 0


def _record_login_fail(username=''):
    _purge_old_login_fails()
    now = datetime.now(timezone.utc).isoformat()
    for key, _limit in _login_fail_keys(username):
        q('INSERT INTO login_fails (fail_key, failed_at) VALUES (%s, %s)', (key, now))


def _clear_login_fails(username=''):
    """Un login correcto borra el contador de ese usuario+IP, no el de la IP entera."""
    user = (username or '').strip().lower()
    if not user:
        return
    q('DELETE FROM login_fails WHERE fail_key=%s', ('uip:' + user + '|' + _client_ip(),))


def _safe_next(val):
    val = (val or '').strip()
    if not val.startswith('/') or val.startswith('//') or '\\' in val:
        return '/portal'
    path = val.split('?', 1)[0]
    if path.startswith(('/login', '/logout', '/webhook', '/api/', '/static/', '/health',
                        '/olvide-contrasena', '/restablecer')):
        return '/portal'
    return val


def _real_user():
    """Usuario autenticado de verdad (el admin), sin aplicar «ver como»."""
    uid = session.get('uid')
    user = portal_lib.user_by_username(uid)
    if not user:
        return None
    # Si restableció o cambió la contraseña, las demás sesiones dejan de valer.
    if session.get('pwd_rev', 0) != portal_lib.pwd_rev(uid):
        session.clear()
        return None
    # Usuario inactivo: la sesión abierta deja de valer.
    if usuarios_inactivos.esta_inactivo(q, uid):
        session.clear()
        return None
    return user


def _view_as_slug():
    return (session.get('view_as') or '').strip().lower()


def _asesoras_para_ver():
    """Asesoras, líderes y Luz (admin con cartera de clientes).

    No entran José, Mercadeo ni Inventario. El rol guardado de Luz no cambia:
    sigue siendo administradora en su propia sesión.
    """
    filas = []
    for a in portal_lib.asesores_meta():
        role = a.get('role') or 'asesor'
        if role in ('asesor', 'lider') or a.get('user') == 'luz':
            filas.append(a)
    return filas


def _perfil_ver_como(slug):
    slug = (slug or '').strip().lower()
    if not slug or not any(a.get('user') == slug for a in _asesoras_para_ver()):
        return None
    target = portal_lib.user_by_username(slug)
    if not target:
        return None
    # Luz es admin en su cuenta; en «ver como» se ve su cartera de asesora, no el universo de admin.
    if target.get('user') == 'luz' and target.get('role') == 'admin':
        target = dict(target)
        target['role'] = 'asesor'
    return target


def _ver_como_audit(action, view_as='', method=None, path=None):
    real = getattr(g, 'real_user', None) or _real_user()
    if not real:
        return
    slug = view_as or ''
    metodo = method or (request.method if request else '')
    ruta = path if path is not None else (request.path if request else '')
    q("INSERT INTO ver_como_audit (ts, admin_slug, view_as, method, path, action) VALUES (%s,%s,%s,%s,%s,%s)",
      (now_iso(), real['user'], slug, metodo, ruta, action))
    log.info('ver-como action=%s admin=%s view_as=%s method=%s path=%s',
             action, real['user'], slug, metodo, ruta)


def _current_user():
    """Perfil con el que se ve la app. Si un admin eligió «ver como», es esa asesora.

    session['uid'] no cambia: sigue siendo el administrador real.
    """
    real = _real_user()
    g.real_user = real
    g.view_as = None
    if not real:
        return None
    slug = _view_as_slug()
    if not slug:
        return real
    if real.get('role') != 'admin':
        session.pop('view_as', None)
        return real
    target = _perfil_ver_como(slug)
    if not target:
        session.pop('view_as', None)
        return real
    g.view_as = target
    return target


def _login_redirect(next_url=None):
    nxt = _safe_next(next_url or (request.full_path if request.query_string else request.path))
    if nxt in ('/', '/portal'):
        return redirect('/login')
    return redirect('/login?next=' + quote(nxt, safe='/'))


def require_login(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = _current_user()
        if not user:
            if request.path == '/panel/data' or request.accept_mimetypes.best == 'application/json':
                return _panel_headers(make_response(jsonify({'error': 'auth'}), 401))
            return _login_redirect()
        g.user = user
        if user.get('role') == 'mercadeo' and request.endpoint not in MERCADEO_ENDPOINTS:
            # Mercadeo: su Inicio (/portal) y su sección. El resto responde 403.
            return _panel_headers(Response('No tienes acceso a esta sección.\n', 403))
        if user.get('role') == 'inventario' and request.endpoint not in INVENTARIO_ENDPOINTS:
            # Inventario: su Inicio (/portal) e Inmuebles en lectura. El resto responde 403.
            return _panel_headers(Response('No tienes acceso a esta sección.\n', 403))
        return fn(*args, **kwargs)
    return wrapper


# Inventario solo abre Inmuebles (lista y ficha), ambas GET de solo lectura.
INVENTARIO_ENDPOINTS = {'portal', 'inventario', 'inventario_ver', 'inventario_venezuela_renace', 'vr_nuevo', 'vr_editar', 'vr_archivar', 'vr_restaurar', 'carga_cola', 'carga_revisar', 'carga_decidir', 'carga_foto',
                        'carga_kit', 'carga_agentiz', 'cambiar_contrasena'}
# Quién ve el encargado (captador) y los portales en Inmuebles.
ROLES_VER_ENCARGADO = ('admin', 'mercadeo', 'inventario')

# Rutas con sesión que el usuario de Mercadeo puede abrir. Todo lo demás le responde 403 (en el servidor).
MERCADEO_ENDPOINTS = {'portal', 'mercadeo', 'mercadeo_forrent', 'mercadeo_link', 'mercadeo_verificar',
                      'mercadeo_marketplace', 'mercadeo_redes', 'mercadeo_planificador',
                      'inventario', 'inventario_ver', 'inventario_venezuela_renace',
                      'planif_nuevo', 'planif_editar', 'planif_guardar', 'planif_duplicar', 'planif_borrar',
                      'planif_media', 'cambiar_contrasena'}
ROLES_MERCADEO = ('admin', 'mercadeo')


def require_roles(*roles):
    """Como require_admin, pero con una lista de roles permitidos (se valida en el servidor)."""
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if g.user.get('role') not in roles:
                return _panel_headers(Response('No tienes acceso a esta sección.\n', 403))
            return fn(*args, **kwargs)
        return require_login(wrapper)
    return deco


def require_admin(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if g.user.get('role') != 'admin':
            return _panel_headers(Response('No tienes acceso a esta sección.\n', 403))
        return fn(*args, **kwargs)
    return require_login(wrapper)


ROLE_LABEL = {'admin': 'Presidencia', 'lider': 'Líder comercial', 'asesor': 'Asesor', 'mercadeo': 'Mercadeo', 'inventario': 'Inventario'}
_SALUDO_BIENVENIDA = frozenset({
    'luz', 'herlinda', 'ana', 'cristina', 'erika', 'ireida', 'maria', 'miriam',
})


def _es_mujer(slug):
    """Misma fuente del saludo «bienvenido/bienvenida»: _SALUDO_BIENVENIDA son las mujeres del portal."""
    return (slug or '') in _SALUDO_BIENVENIDA


def _rol_label(role, slug):
    """Rótulo de rol con el género del usuario (Asesor/Asesora). Líder comercial y Presidencia no cambian."""
    if role == 'asesor':
        return 'Asesora' if _es_mujer(slug) else 'Asesor'
    return ROLE_LABEL.get(role, role)


@app.context_processor
def _saludo_ctx():
    u = getattr(g, 'user', None)
    slug = (u.get('user') if u else '') or ''
    return {'saludo': 'bienvenida' if slug in _SALUDO_BIENVENIDA else 'bienvenido'}


@app.context_processor
def _portal_nav():
    u = getattr(g, 'user', None)
    if not u:
        return {'nav_main': [], 'nav_more': [], 'nav_more_keys': [], 'viewer': None, 'role_label': '',
                'viendo_como': False, 'viendo_como_nombre': '', 'csrf_real': ''}
    role = u['role']
    if role == 'mercadeo':
        main = [{'href': '/portal', 'label': 'Inicio', 'key': 'portal', 'icon': 'home'},
                {'href': '/inventario', 'label': 'Inmuebles', 'key': 'inventario', 'icon': 'building'},
                {'href': '/mercadeo/planificador', 'label': 'Planificador de anuncios', 'short': 'Planificador',
                 'key': 'planificador', 'icon': 'calendar'}]
        return {'nav_main': main, 'nav_more': [], 'nav_more_keys': [], 'viewer': u, 'role_label': ROLE_LABEL['mercadeo'], **_ver_como_ctx()}
    if role == 'inventario':
        main = [{'href': '/portal', 'label': 'Inicio', 'key': 'portal', 'icon': 'home'},
                {'href': '/inventario', 'label': 'Inmuebles', 'key': 'inventario', 'icon': 'building'},
                {'href': '/inventario/cola', 'label': 'Por revisar', 'key': 'carga_cola', 'icon': 'clipboard'}]
        return {'nav_main': main, 'nav_more': [], 'nav_more_keys': [], 'viewer': u, 'role_label': ROLE_LABEL['inventario'], **_ver_como_ctx()}
    links = _portal_links()
    # Etapa 1 (Prompt Maestro, José 17-nov): la barra de abajo queda con 4 botones: Inicio, Módulos, Mensajes y Más.
    # Los 5 módulos viven en /modulos. «Más» solo trae lo que no está ya en Módulos (José, 22-nov).
    main = [{'href': '/portal', 'label': 'Inicio', 'key': 'portal', 'icon': 'home'},
            {'href': '/modulos', 'label': 'Módulos', 'key': 'modulos', 'icon': 'chart'},
            {'href': '/panel', 'label': 'Mensajes', 'key': 'mensajes', 'icon': 'chat'}]
    more = [{'href': '/mis-clientes', 'label': 'Mis Clientes', 'key': 'clientes', 'icon': 'users'}]
    if role == 'admin':
        more.append({'href': '/inventario', 'label': 'Inmuebles', 'key': 'inventario', 'icon': 'building'})
    # Visitas ya no está en Operaciones (José, 27-nov 11:08 PM); vive en Clientes / embudo En Proceso.
    # La ruta /visitas sigue; no la listamos en Más para que no reaparezca al ocultarla del módulo.
    more.append({'href': '/mis-captaciones/agregar', 'label': 'Agregar captación', 'key': 'carga', 'icon': 'key'})
    if role == 'admin':
        more.append({'href': '/inventario/cola', 'label': 'Por revisar (carga)', 'key': 'carga_cola', 'icon': 'clipboard'})
    if role != 'admin':
        more.append({'href': '/mis-captaciones', 'label': 'Mis Captaciones', 'key': 'captaciones', 'icon': 'key'})
        more.append({'href': '/perfil', 'label': 'Mi Perfil', 'key': 'perfil', 'icon': 'user'})
    if role in ('admin', 'lider'):
        more.append({'href': '/mi-equipo', 'label': 'Mi Equipo' if role == 'lider' else 'Equipos', 'key': 'equipo', 'icon': 'users'})
        more.append({'href': '/aprobaciones', 'label': 'Aprobaciones', 'key': 'aprobaciones', 'icon': 'clipboard'})
    if role == 'admin':
        more.append({'href': '/mis-captaciones', 'label': 'Mis Captaciones', 'key': 'captaciones', 'icon': 'key'})
    else:
        more.append({'href': '/inventario', 'label': 'Inmuebles', 'key': 'inventario', 'icon': 'building'})
    if role == 'admin':
        more.append({'href': '/mercadeo/planificador', 'label': 'Planificador de anuncios', 'key': 'planificador', 'icon': 'calendar'})
    more.append({'href': '/ofertas', 'label': 'Ofertas', 'key': 'ofertas', 'icon': 'tag'})
    more.append({'href': '/cierres', 'label': 'Cierres', 'key': 'cierres', 'icon': 'cash'})
    if role == 'admin':
        more.append({'href': '/admin/actividades', 'label': 'Actividades', 'key': 'actividades', 'icon': 'calendar'})
        more.append({'href': '/admin/correos', 'label': 'Correos', 'key': 'correos', 'icon': 'mail'})
        if links['cierres_url']:
            more.append({'href': links['cierres_url'], 'label': 'Sistema Contable', 'key': 'contable', 'icon': 'cash', 'external': True})
        if links['estatus_url']:
            more.append({'href': links['estatus_url'], 'label': 'Sistema de Clientes', 'key': 'estatus', 'icon': 'clipboard', 'external': True})
    else:
        more.append({'href': '/actividades', 'label': 'Actividades', 'key': 'actividades', 'icon': 'calendar'})
    if role in ('admin', 'lider'):
        more.append({'href': '/clientes-propios' if role == 'admin' else '/mis-clientes/equipo',
                     'label': 'Clientes propios' if role == 'admin' else 'Clientes de Mi Equipo',
                     'key': 'propios_more', 'icon': 'users'})
    # Solo el administrador real lo ve; en modo «ver como» el rol aparente ya no es admin.
    if role == 'admin' and not getattr(g, 'view_as', None):
        more.append({'href': '/ver-como', 'label': 'Ver como asesora', 'key': 'ver-como', 'icon': 'user'})
    more = _mas_sin_redundancia(more, u)
    ctx = _ver_como_ctx()
    return {'nav_main': main, 'nav_more': more, 'nav_more_keys': [m['key'] for m in more],
            'viewer': u, 'role_label': _rol_label(role, u.get('user')), **ctx}


# Botón «← Atrás» en el encabezado (José, 17-nov). No aparece en Inicio ni en Mensajes
# (raíces de la barra). Sí aparece en /modulos, porque al entrar ahí no había forma de
# volver. Las tarjetas «En preparación» no son una ruta: viven en /modulos.
# Si no hay historial del mismo origen, el enlace cae al padre (/modulos o /portal).
# No se tocan permisos, rutas ni datos.
_ATRAS_RAICES = {
    'admin': frozenset({'/', '/portal', '/panel'}),
    'lider': frozenset({'/', '/portal', '/panel'}),
    'asesor': frozenset({'/', '/portal', '/panel'}),
    'mercadeo': frozenset({'/', '/portal', '/inventario', '/mercadeo/planificador'}),
    'inventario': frozenset({'/', '/portal', '/inventario', '/inventario/cola'}),
}


def _atras_ya_tiene(path):
    """Pantallas que ya traen su propio atrás: no se duplica en el encabezado."""
    if path.startswith('/inventario/ver/'):
        return True  # la ficha PDF no lleva encabezado de la app
    if path.startswith('/mercadeo/planificador'):
        return True
    if path.startswith('/mis-inmuebles/') and '/paso/' in path:
        return True
    if path.startswith('/inventario/cola/') and path != '/inventario/cola':
        return True
    return False


def _atras_fallback(path, role):
    if path == '/modulos':
        return '/portal'
    if path == '/mis-captaciones/agregar':
        return '/mis-captaciones'
    if path.startswith('/mis-captaciones/equipo/'):
        return '/mis-captaciones/equipo'
    if path.startswith('/mis-clientes/equipo/'):
        return '/mis-clientes/equipo'
    if path == '/mis-clientes/equipo':
        return '/modulos'
    if path == '/mis-captaciones/equipo':
        return '/modulos'
    if path.startswith('/mi-equipo/'):
        return '/mi-equipo'
    if path.startswith('/mis-inmuebles/'):
        return '/mis-inmuebles'
    if path.startswith('/inventario/cola/'):
        return '/inventario/cola'
    if path.startswith('/inventario/ver'):
        return '/inventario'
    if path.startswith('/mercadeo/planificador/') or path == '/mercadeo/planificador/nuevo':
        return '/mercadeo/planificador'
    if path == '/mercadeo/planificador':
        return '/inventario' if role == 'mercadeo' else '/modulos'
    if path == '/panel' or path.startswith('/panel/'):
        return '/panel'
    if role in ('admin', 'lider', 'asesor'):
        return '/modulos'
    if role == 'mercadeo':
        return '/inventario'
    if role == 'inventario':
        return '/inventario'
    return '/portal'


@app.context_processor
def _portal_atras():
    u = getattr(g, 'user', None)
    if not u:
        return {'show_back': False, 'back_fallback': '/portal'}
    path = (request.path or '/').rstrip('/') or '/'
    role = u.get('role')
    if path in _ATRAS_RAICES.get(role, frozenset()) or _atras_ya_tiene(path):
        return {'show_back': False, 'back_fallback': _atras_fallback(path, role)}
    return {'show_back': True, 'back_fallback': _atras_fallback(path, role)}



# Rutas de «Más» que no aparecen como href en Módulos, pero se abren desde una sección
# que sí está ahí (misma función). «Agregar captación» vive en Mis Captaciones.
_MAS_CUBIERTO_POR = {
    '/mis-inmuebles': '/mis-captaciones',
    '/mis-captaciones/agregar': '/mis-captaciones',
    '/cierres': '/comisiones',  # La copia vieja de Cierres queda cubierta por «4. Comisiones» (28-nov).
}

# El perfil no se quita de «Más», aunque algún día tuviera eco en Módulos.
_MAS_SIEMPRE = frozenset({'perfil', 'ver-como'})


def _ver_como_ctx():
    real = getattr(g, 'real_user', None)
    visto = getattr(g, 'view_as', None)
    if not visto or not real or real.get('role') != 'admin':
        return {'viendo_como': False, 'viendo_como_nombre': '', 'csrf_real': ''}
    return {
        'viendo_como': True,
        'viendo_como_nombre': visto.get('name') or visto.get('user'),
        'csrf_real': portal_lib.csrf_token(real),
    }


def _como_usuario(user_or_role):
    """Acepta el usuario o, en llamadas viejas, solo el rol (sin equipo)."""
    if isinstance(user_or_role, dict):
        return user_or_role
    return {'user': '', 'role': user_or_role or '', 'equipo': [], 'name': ''}


def _hrefs_en_modulos(user_or_role):
    hrefs = set()

    def walk(items):
        for it in items or []:
            href = (it.get('href') or '').strip()
            if href:
                hrefs.add(href)
                hrefs.add(href.split('?', 1)[0])  # /ofertas?t=enviadas cubre también /ofertas en Más
            walk(it.get('hijos'))

    for mod in _modulos_para(user_or_role):
        if mod.get('href'):
            hrefs.add(mod['href'])  # módulo de enlace directo (4. Comisiones)
        walk(mod.get('secciones'))
    return hrefs


def _mas_sin_redundancia(more, user_or_role):
    """Quita de Más lo que ya se abre desde Módulos para ese rol. No toca rutas ni pantallas."""
    hrefs = _hrefs_en_modulos(user_or_role)
    out = []
    for it in more:
        if it.get('key') in _MAS_SIEMPRE:
            out.append(it)
            continue
        href = (it.get('href') or '').strip()
        if href in hrefs:
            continue
        cubre = _MAS_CUBIERTO_POR.get(href)
        if cubre and cubre in hrefs:
            continue
        out.append(it)
    return out


def _modulos_para(user_or_role):
    """Los 5 módulos del Prompt Maestro con sus secciones. Cada sección enlaza a la pantalla que ya existe;
    si todavía no existe, queda como «En preparación» sin enlace y sin números (no se inventan datos).
    Solo navegación: los permisos siguen en cada ruta (servidor)."""
    user = _como_usuario(user_or_role)
    role = user.get('role') or ''
    admin = role == 'admin'
    lider = role == 'lider'

    def s(label, href=None, nota='', hijos=None):
        item = {'label': label, 'href': href, 'nota': nota}
        if hijos:
            item['hijos'] = hijos
        return item

    # Mis Captaciones abre directo Inmuebles (/mis-captaciones: Propios, Alianza y Todos).
    # Sin submenú ni «Estadísticas» (José, 27-nov). Captaciones For Rent no cambia.
    # Solo el título, sin texto explicativo (José, 27-nov 10:48 PM).
    inv = [s('Mis Captaciones', '/mis-captaciones')]
    # Líder (y admin): nombres del equipo que puede supervisar. La asesora no ve este menú.
    miembros = _filas_captaciones_equipo(user)
    if miembros:
        inv.append(s('Captaciones de mi Equipo', hijos=[
            s(a['name'], f"/mis-captaciones/equipo/{a['user']}",
              f"Propios ({a['n_prop']}), Alianza ({a['n_ali']}).")
            for a in miembros
        ]))
    # «Estadísticas» se oculta del menú en Captaciones For Rent (José, 27-nov 11:41 PM).
    # Era un ítem «En preparación», sin ruta: no se borra pantalla ni código.
    # Captaciones For Rent abre directo la lista de Inmuebles (/inventario), sin desplegable ni submenú
    # «Inmuebles» (José, 28-nov). La ruta /inventario y sus enlaces no cambian.
    inv.append(s('Captaciones For Rent', '/inventario'))
    # «Cargar inmueble» / «Agregar captación» viven en Mis Captaciones (/mis-captaciones), no como entrada suelta.
    # El Planificador sale de Módulos y vive solo en Más, para rol admin (José y Luz).
    if admin:
        inv.append(s('Por revisar (carga)', '/inventario/cola'))
    # Venezuela Renace (José, 8-dic 6:26 PM): entrada en la lista de submenús de Inventario en Módulos, debajo de
    # «Por revisar (carga)», para todos los roles que entran a Inventario, incluidas las asesoras.
    inv.append(s('Venezuela Renace', '/inventario/venezuela-renace'))
    # Construcción de alianzas (José, 20-dic-2026): asignaciones de asesores externos a nuestras asesoras, para
    # construir alianzas. Cuenta aparte de clientes. Admin, líderes y asesoras (no Mercadeo ni Inventario).
    if role in ('admin', 'lider', 'asesor'):
        inv.append(s('Construcción de alianzas', '/inventario/construccion-alianzas'))

    # Solo el título, del mismo alto que «Clientes de Mi Equipo» (José, 27-nov 11:42 PM).
    cli = [s('Mis Clientes', '/mis-clientes')]
    if admin or lider:
        cli.append(s('Clientes propios', '/clientes-propios') if admin else s('Clientes de Mi Equipo', '/mis-clientes/equipo'))
    # Seguimiento y Estadísticas de Clientes se ocultan del menú para todos los roles:
    # el seguimiento ya vive en cada cliente de Mis Clientes (José, 27-nov 11:41 PM).
    # Eran ítems «En preparación», sin ruta: no se borra pantalla ni código.

    # «3. Ofertas» (José, 28-nov 2:43 PM): sin submenú, la tarjeta va directo a /ofertas (pestaña Todas).
    # Enviadas, Recibidas y Todas viven en la página. Reservas y cierres siguen en sus rutas y en el detalle.
    ops = []

    # «Estadísticas de Comisiones» se oculta del menú (José, 27-nov 11:41 PM).
    # Era un ítem «En preparación», sin ruta: no se borra pantalla ni código.
    # «4. Comisiones» (José, 28-nov): registro de cierres y comisiones con cuotas, cobros y pagos.
    # El asesor ve solo su comisión; el líder carga la planilla; Presidencia ve todo.
    # Sin submenú (José, 28-nov 1:57 PM): la tarjeta va directo a /comisiones; «+ Cargar planilla» vive en esa página.
    com = []

    ren = [s('Estatus Activo / Inactivo', None, 'Llega en la etapa 7.'),
           s('Puntaje por Captaciones', None, 'Llega en la etapa 7.'),
           s('Puntaje por Cliente', None, 'Llega en la etapa 7.'),
           s('Puntaje General', None, 'Llega en la etapa 7.')]
    if admin or lider:
        ren.insert(0, s('Mi Equipo' if lider else 'Equipos', '/mi-equipo'))

    return [
        {'n': 1, 'key': 'inventario', 'titulo': 'Inventario', 'icon': 'building',
         'descripcion': 'Administra tus captaciones, el inventario de For Rent y su mercadeo.',
         'secciones': inv},
        {'n': 2, 'key': 'clientes', 'titulo': 'Clientes', 'icon': 'users',
         'descripcion': 'Tu embudo comercial y el seguimiento de cada cliente.',
         'secciones': cli},
        {'n': 3, 'key': 'operaciones', 'titulo': 'Ofertas', 'icon': 'calendar',
         'descripcion': 'Consulta tus ofertas enviadas y las que recibiste.',
         'href': '/ofertas', 'secciones': ops},
        {'n': 4, 'key': 'comisiones', 'titulo': 'Comisiones', 'icon': 'cash',
         'descripcion': 'Consulta tus comisiones y el estado de tus cierres.',
         'href': '/comisiones', 'secciones': com},
        {'n': 5, 'key': 'rendimiento', 'titulo': 'Rendimiento', 'icon': 'chart',
         'descripcion': 'El desempeño de tu equipo y tus puntajes, en un vistazo.',
         'secciones': ren},
    ]


@app.get('/modulos')
@require_login
def modulos():
    """Índice de los 5 módulos (solo navegación). Mercadeo e Inventario siguen en 403 por require_login."""
    return _panel_headers(render_template('modulos.html', modulos=_modulos_para(g.user)))


def _parse_caracas(iso):
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(CARACAS)
    except Exception:
        return None


def _fmt_time(iso):
    dt = _parse_caracas(iso)
    if not dt:
        return ''
    h = dt.hour % 12 or 12
    ap = 'a. m.' if dt.hour < 12 else 'p. m.'
    clock = f'{h}:{dt.strftime("%M")} {ap}'
    now = datetime.now(CARACAS)
    if dt.date() == now.date():
        return clock
    if dt.year == now.year:
        return f'{dt.day} {MESES_CORTOS[dt.month - 1]}, {clock}'
    return f'{dt.day} {MESES_CORTOS[dt.month - 1]} {dt.year}, {clock}'


def _fmt_day(iso):
    dt = _parse_caracas(iso)
    if not dt:
        return ''
    now = datetime.now(CARACAS)
    if dt.date() == now.date():
        return 'Hoy'
    if dt.date() == now.date() - timedelta(days=1):
        return 'Ayer'
    if dt.year == now.year:
        return f'{dt.day} de {MESES[dt.month - 1]}'
    return f'{dt.day} de {MESES[dt.month - 1]} de {dt.year}'


def _fmt_phone(wa_id):
    wa = wa_id or ''
    if wa.startswith('ig:'):
        return 'Instagram'
    if wa.startswith('fb:'):
        return 'Facebook'
    if wa.startswith('email:'):
        return wa[6:] or 'Email'
    if wa.startswith('sms:'):
        rest = ''.join(c for c in wa[4:] if c.isdigit())
        if rest.startswith('58') and len(rest) >= 12:
            return f'+58 {rest[2:5]}-{rest[5:]}'
        return ('+' + rest) if rest else 'SMS'
    d = ''.join(c for c in wa if c.isdigit())
    if d.startswith('58') and len(d) >= 12:
        return f'+58 {d[2:5]}-{d[5:]}'
    if d:
        return '+' + d
    return wa


def _event_ts(row):
    ts = row.get('ts') or ''
    rec = row.get('received_at') or ''
    # Algunos eventos de prueba llegan con un ts centinela (epoch / 2026-01-01 00:00Z).
    if ts.startswith(('1970-01-01', '2026-01-01T00:00:00')):
        return rec or ts
    return ts or rec


def _display_name(wa_id, fallback=None):
    return (fallback or '').strip() or _fmt_phone(wa_id) or wa_id or 'Desconocido'


def _preview(row):
    tipo = TIPO_ETIQUETA.get(row.get('msg_type') or '', '')
    text = (row.get('text') or '').strip() or (tipo and f'[{tipo}]') or 'Mensaje'
    if row.get('direction') == 'outbound':
        return 'Tú: ' + text
    return text


def _chunked(items, n=800):
    items = list(items)
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _in_clause(ids):
    """Placeholder IN (…) con %s. El caller pasa tuple(ids). Vacío no es válido."""
    return ','.join(['%s'] * len(ids))


def _meta_wamid_sql(alias='o'):
    if IS_PG:
        return f"({alias}.data->>'meta_wamid')"
    return f"json_extract({alias}.data, '$.meta_wamid')"


def _names_by_wa(wa_ids=None):
    """Último nombre conocido por wa_id. Si se pasa wa_ids, no recorre toda la tabla."""
    if wa_ids is not None:
        ids = [w for w in wa_ids if w]
        if not ids:
            return {}
        out = {}
        for chunk in _chunked(ids):
            rows = q(
                f"""SELECT wa_id, name FROM (
                       SELECT wa_id, name,
                              ROW_NUMBER() OVER (
                                  PARTITION BY wa_id
                                  ORDER BY CASE WHEN direction='inbound' THEN 0 ELSE 1 END, id DESC
                              ) AS rn
                       FROM wa_events
                       WHERE name IS NOT NULL AND name <> ''
                         AND wa_id IN ({_in_clause(chunk)})
                   ) t WHERE rn = 1""",
                tuple(chunk),
                fetch=True,
            ) or []
            out.update({r['wa_id']: r['name'] for r in rows})
        return out
    rows = q(
        """SELECT wa_id, name FROM (
               SELECT wa_id, name,
                      ROW_NUMBER() OVER (PARTITION BY wa_id ORDER BY id DESC) AS rn
               FROM wa_events
               WHERE name IS NOT NULL AND name <> ''
           ) t WHERE rn = 1""",
        fetch=True,
    ) or []
    return {r['wa_id']: r['name'] for r in rows}


def _last_seen_map(user):
    rows = q('SELECT wa_id, seen_at FROM mensajes_last_seen WHERE user_slug=%s', (user.get('user') or '',), fetch=True) or []
    return {r['wa_id']: r['seen_at'] or '' for r in rows}


def _marcar_visto(user, wa_id):
    slug, wa, now = user.get('user') or '', wa_id, now_iso()
    if IS_PG:
        q("""INSERT INTO mensajes_last_seen (user_slug, wa_id, seen_at) VALUES (%s,%s,%s)
             ON CONFLICT (user_slug, wa_id) DO UPDATE SET seen_at=EXCLUDED.seen_at""", (slug, wa, now))
    else:
        q("INSERT OR REPLACE INTO mensajes_last_seen (user_slug, wa_id, seen_at) VALUES (%s,%s,%s)", (slug, wa, now))
    if LISTA_CACHE_SEG:
        with _lista_cache_lock:
            for k in [k for k in _lista_cache if k[0] == slug]:
                _lista_cache.pop(k, None)


def _utc_key(iso):
    """Clave comparable (segundos UTC) para horas guardadas con 'Z', '+00:00' u otro desfase."""
    dt = _parse_caracas(iso or '')
    return dt.timestamp() if dt else 0.0


def _ultimo_huerfano_por_wa(huerfanos):
    """Último saliente de GHL (solo estado) por conversación: {wa_id: iso}."""
    out = {}
    for h in huerfanos or []:
        wa, t = h.get('wa_id') or '', h.get('ts') or ''
        dt = _parse_caracas(t)
        if not wa or not dt:
            continue
        prev = _parse_caracas(out.get(wa) or '')
        if prev is None or dt > prev:
            out[wa] = t
    return out


def _conteo_no_leidos(user, wa_ids, huerfanos=None):
    """Inbound después del último outbound (incluye lo enviado desde GHL) o del last_seen del usuario."""
    if not wa_ids:
        return {}
    ids = list(dict.fromkeys(wa_ids))
    seen = _last_seen_map(user)
    last_out = {}
    ins = []
    for chunk in _chunked(ids):
        ph = _in_clause(chunk)
        outs = q(
            f"""SELECT wa_id, MAX(COALESCE(ts, received_at)) AS t
                FROM wa_events
                WHERE kind IN ('message','outbound') AND direction='outbound'
                  AND wa_id IN ({ph})
                GROUP BY wa_id""",
            tuple(chunk),
            fetch=True,
        ) or []
        last_out.update({r['wa_id']: r['t'] or '' for r in outs})
        ins.extend(q(
            f"""SELECT wa_id, COALESCE(ts, received_at) AS t
                FROM wa_events
                WHERE kind IN ('message','outbound') AND direction='inbound'
                  AND wa_id IN ({ph})""",
            tuple(chunk),
            fetch=True,
        ) or [])
    for wa, t in _ultimo_huerfano_por_wa(huerfanos).items():
        a, b = _parse_caracas(last_out.get(wa) or ''), _parse_caracas(t)
        if b and (a is None or b > a):
            last_out[wa] = t
    counts = {w: 0 for w in ids}
    for r in ins:
        wa = r['wa_id']
        if wa not in counts:
            continue
        corte = max(_utc_key(last_out.get(wa)), _utc_key(seen.get(wa)))
        if _utc_key(r['t']) > corte:
            counts[wa] += 1
    return counts


# Caché corta de la lista (solo en Render). Se apaga en pruebas para no cruzar casos.
_lista_cache = {}
_lista_cache_lock = threading.Lock()
LISTA_CACHE_SEG = 15 if os.environ.get('RENDER') else 0
LISTA_HTML_MAX = 80


def _invalidar_lista():
    with _lista_cache_lock:
        _lista_cache.clear()


def _huerfanos_para_lista():
    """Estados de Meta aún no emparejados con un saliente, para la vista previa y los no leídos.

    No recorre cada estado contra toda la tabla (un NOT EXISTS así es muy lento).
    Carga columnas livianas y empareja en memoria, igual que el hilo, pero sin el JSON completo.
    """
    st_rows = q("""SELECT wamid, wa_id, ts, received_at, status FROM wa_events
                   WHERE kind='status' AND wamid IS NOT NULL AND wamid <> ''""", fetch=True) or []
    if not st_rows:
        return []
    meta = _meta_wamid_sql('o')
    out_rows = q(
        f"""SELECT o.id, o.wamid, o.wa_id, o.ts, o.received_at, {meta} AS meta_wamid
            FROM wa_events o
            WHERE o.kind IN ('message','outbound') AND o.direction='outbound'""",
        fetch=True,
    ) or []
    grupos = {}
    for r in st_rows:
        g = grupos.setdefault(r['wamid'], {'wamid': r['wamid'], 'wa_id': r.get('wa_id') or '', 'ts': '', 'status': ''})
        t = _event_ts(r)
        if t and (not g['ts'] or (_parse_caracas(t) or datetime.max.replace(tzinfo=timezone.utc))
                  < (_parse_caracas(g['ts']) or datetime.max.replace(tzinfo=timezone.utc))):
            g['ts'] = t
        g['status'] = _mejor_estado(g['status'], r.get('status') or '')
        if not g['wa_id'] and r.get('wa_id'):
            g['wa_id'] = r['wa_id']
    por_wamid = {}
    sueltas = {}
    for r in out_rows:
        for w in (r.get('wamid') or '', r.get('meta_wamid') or ''):
            if w:
                por_wamid[w] = r['id']
        if not (r.get('meta_wamid') or '') and not (r.get('wamid') or '').startswith('wamid.'):
            dt = _parse_caracas(_event_ts(r))
            if dt:
                sueltas.setdefault(r.get('wa_id') or '', []).append((dt, r['id']))
    huerfanos, usadas = [], set()
    for g in sorted(grupos.values(), key=lambda x: x['ts'] or ''):
        rid = por_wamid.get(g['wamid'])
        if rid is None:
            t = _parse_caracas(g['ts'])
            mejor = None
            for dt, cand in sueltas.get(g['wa_id'], []):
                if cand in usadas or t is None:
                    continue
                delta = (t - dt).total_seconds()
                if -10 <= delta <= 120 and (mejor is None or abs(delta) < mejor[0]):
                    mejor = (abs(delta), cand)
            if mejor:
                rid = mejor[1]
                usadas.add(rid)
        if rid is None:
            huerfanos.append(g)
    return huerfanos


def _ids_nuevos_ocultos(user):
    """Ids de los clientes asignados que esta asesora todavía no puede ver (nuevos con pendientes). Admin: ninguno."""
    if not user or user.get('role') in ('admin', 'mercadeo', 'inventario') or not user.get('user'):
        return set()
    items, _, _ = portal_lib.load_asignados(slug=user['user'])
    vis = {str(c.get('id') or '') for c in _asignados_visibles(user['user'], items)}
    return {str(c.get('id') or '') for c in items if c.get('id')} - vis


def _visibles_mensajes(user):
    """Teléfonos visibles en Mensajes: sin los de clientes nuevos aún ocultos."""
    return mensajes.telefonos_visibles_de(user, db_propios=_db_propios, excluir_ids=_ids_nuevos_ocultos(user))


def panel_conversations(user):
    if LISTA_CACHE_SEG:
        key = (user.get('user') or '', user.get('role') or '')
        with _lista_cache_lock:
            hit = _lista_cache.get(key)
            if hit and (time.time() - hit[0]) < LISTA_CACHE_SEG:
                return [dict(c) for c in hit[1]]
    out = _panel_conversations_fresh(user)
    if LISTA_CACHE_SEG:
        key = (user.get('user') or '', user.get('role') or '')
        with _lista_cache_lock:
            _lista_cache[key] = (time.time(), [dict(c) for c in out])
    return out


def _panel_conversations_fresh(user):
    latest = q(
        """SELECT wa_id, name, text, ts, received_at, direction, msg_type, source, data FROM (
               SELECT wa_id, name, text, ts, received_at, direction, msg_type, source, data,
                      ROW_NUMBER() OVER (
                          PARTITION BY wa_id
                          ORDER BY COALESCE(ts, received_at) DESC, id DESC
                      ) AS rn
               FROM wa_events
               WHERE wa_id IS NOT NULL AND wa_id <> ''
                 AND kind IN ('message', 'outbound')
           ) t WHERE rn = 1""",
        fetch=True,
    ) or []
    visibles = _visibles_mensajes(user)
    ocultos = mensajes.telefonos_ocultos()
    visible_rows = []
    for r in latest:
        wa = r['wa_id']
        if not mensajes.puede_ver(user, wa, visibles=visibles, ocultos=ocultos):
            continue
        visible_rows.append(r)
    names = _names_by_wa([r['wa_id'] for r in visible_rows])
    huerfanos = _huerfanos_para_lista()
    ult_ghl = _ultimo_huerfano_por_wa(huerfanos)
    out = []
    for r in visible_rows:
        wa = r['wa_id']
        nombre = _display_name(wa, names.get(wa) or r.get('name'))
        canal = mensajes.canal_de(r)
        iso, preview = _event_ts(r), _preview(r)
        t_ghl = ult_ghl.get(wa)
        if t_ghl and _utc_key(t_ghl) > _utc_key(iso):
            iso, preview = t_ghl, 'Tú: Mensaje enviado desde GHL'
        out.append({
            'wa_id': wa,
            'href': '/panel?c=' + quote(wa, safe=''),
            'name': nombre,
            'phone': _fmt_phone(wa),
            'preview': preview,
            'time': mensajes.hora_lista(iso, _parse_caracas),
            'time_full': _fmt_time(iso),
            'sort': iso,
            'canal': canal,
            'canal_label': mensajes.canal_etiqueta(canal),
            'iniciales': mensajes.iniciales(nombre, wa),
            'color': mensajes.color_avatar(nombre or wa),
            'unread': 0,
        })
    counts = _conteo_no_leidos(user, [c['wa_id'] for c in out], huerfanos)
    for c in out:
        c['unread'] = counts.get(c['wa_id'] or '', 0)
    out.sort(key=lambda x: _utc_key(x['sort']), reverse=True)
    for c in out:
        c['_sort'] = c.pop('sort', None)
    return out


_ST_RANGO = {'sent': 1, 'delivered': 2, 'read': 3, 'failed': 4, 'deleted': 4}
GHL_PENDIENTE_TXT = 'Mensaje enviado desde GHL (el texto se carga con la sincronización)'


def _data_dict(v):
    if isinstance(v, dict):
        return v
    if isinstance(v, str) and v:
        try:
            d = json.loads(v)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}
    return {}


def _mejor_estado(actual, nuevo):
    return nuevo if _ST_RANGO.get(nuevo or '', 0) >= _ST_RANGO.get(actual or '', 0) else actual


def _salientes_por_estado(wa_id=None):
    """Une los estados de Meta (sent/delivered/read) con los salientes guardados.

    Lo que Mónica o una asesora envían desde GHL sale por el mismo número de WhatsApp, pero Meta solo le
    avisa a este servidor con eventos de estado (sin texto). Aquí se emparejan esos estados con su saliente:
    1) por wamid (envíos del portal), 2) por data.meta_wamid (filas sincronizadas desde GHL, altId),
    3) por hora (saliente del histórico GHL sin wamid de Meta, 120 s antes / 10 s después del primer estado).
    Devuelve (estado_por_fila_id, huerfanos). Los huérfanos son salientes de los que solo hay estado: la
    pantalla los pinta como burbuja enviada hasta que la sincronización traiga el texto. Solo lectura.
    """
    filtro, args = ('AND wa_id=%s', (wa_id,)) if wa_id else ('', ())
    st_rows = q(f"""SELECT id, wamid, wa_id, ts, received_at, status FROM wa_events
                    WHERE kind='status' AND wamid IS NOT NULL AND wamid <> '' {filtro}
                    ORDER BY id ASC""", args, fetch=True) or []
    if not st_rows:
        return {}, []
    grupos = {}
    for r in st_rows:
        g = grupos.setdefault(r['wamid'], {'wamid': r['wamid'], 'wa_id': r.get('wa_id') or '', 'ts': '', 'status': ''})
        t = _event_ts(r)
        if t and (not g['ts'] or (_parse_caracas(t) or datetime.max.replace(tzinfo=timezone.utc))
                  < (_parse_caracas(g['ts']) or datetime.max.replace(tzinfo=timezone.utc))):
            g['ts'] = t
        g['status'] = _mejor_estado(g['status'], r.get('status') or '')
        if not g['wa_id'] and r.get('wa_id'):
            g['wa_id'] = r['wa_id']
    out_rows = q(f"""SELECT id, wamid, wa_id, ts, received_at, data FROM wa_events
                     WHERE kind IN ('message','outbound') AND direction='outbound' {filtro}""", args, fetch=True) or []
    por_wamid = {}
    sueltas = {}
    for r in out_rows:
        meta = _data_dict(r.get('data')).get('meta_wamid') or ''
        for w in (r.get('wamid') or '', meta):
            if w:
                por_wamid[w] = r['id']
        if not meta and not (r.get('wamid') or '').startswith('wamid.'):
            dt = _parse_caracas(_event_ts(r))
            if dt:
                sueltas.setdefault(r.get('wa_id') or '', []).append((dt, r['id']))
    estado_fila, huerfanos, usadas = {}, [], set()
    for g in sorted(grupos.values(), key=lambda x: x['ts'] or ''):
        rid = por_wamid.get(g['wamid'])
        if rid is None:
            t = _parse_caracas(g['ts'])
            mejor = None
            for dt, cand in sueltas.get(g['wa_id'], []):
                if cand in usadas or t is None:
                    continue
                delta = (t - dt).total_seconds()  # el saliente se guarda antes que el primer estado
                if -10 <= delta <= 120 and (mejor is None or abs(delta) < mejor[0]):
                    mejor = (abs(delta), cand)
            if mejor:
                rid = mejor[1]
                usadas.add(rid)
        if rid is not None:
            estado_fila[rid] = _mejor_estado(estado_fila.get(rid, ''), g['status'])
        else:
            huerfanos.append(g)
    return estado_fila, huerfanos


def _estado_clase(st_raw):
    if st_raw == 'read':
        return 'leido'
    if st_raw in ('failed', 'deleted'):
        return 'fallo'
    return ''



_URL_EN_TEXTO = re.compile(r'(?i)\b(?:https?://|www\.)[^\s<>\'")]+')
_PUNTOS_URL = '.,;:!?…'
_PREFIJO_IMAGEN = re.compile(r'^\s*\[(?:imagen|image)\]\s*', re.I)
_IMG_EXT = re.compile(r'\.(?:jpe?g|png|webp|gif|bmp|avif)(?:\?|#|$)', re.I)
_CLAVES_IMG = {
    'url', 'image_url', 'img_url', 'src', 'href', 'link', 'media_url', 'file_url',
    'publicurl', 'public_url', 'imageurl', 'photo_url', 'attachment_url',
}


def href_seguro(crudo):
    """Devuelve una URL http(s) usable o None. No acepta javascript: ni otros esquemas."""
    if not isinstance(crudo, str):
        return None
    raw = crudo.strip()
    if not raw:
        return None
    bajo = raw.lower()
    if bajo.startswith(('javascript:', 'data:', 'vbscript:', 'file:')):
        return None
    if bajo.startswith('www.'):
        raw = 'https://' + raw
    try:
        partes = urlparse(raw)
    except Exception:
        return None
    if partes.scheme.lower() not in ('http', 'https') or not partes.netloc:
        return None
    if not (partes.hostname or '').lower():
        return None
    return raw


def _recortar_url(crudo):
    cola = ''
    while crudo and crudo[-1] in _PUNTOS_URL:
        cola = crudo[-1] + cola
        crudo = crudo[:-1]
    return crudo, cola


def texto_con_enlaces(texto):
    """Escapa el HTML y convierte http/https/www. en enlaces a pestaña nueva."""
    s = texto or ''
    partes, ultimo = [], 0
    for m in _URL_EN_TEXTO.finditer(s):
        partes.append(html.escape(s[ultimo:m.start()]))
        crudo, cola = _recortar_url(m.group(0))
        href = href_seguro(crudo)
        if href:
            partes.append(
                f'<a href="{html.escape(href, quote=True)}" target="_blank" rel="noopener noreferrer">{html.escape(crudo)}</a>'
            )
            partes.append(html.escape(cola))
        else:
            partes.append(html.escape(m.group(0)))
        ultimo = m.end()
    partes.append(html.escape(s[ultimo:]))
    return ''.join(partes)


def _como_dict(data):
    if isinstance(data, dict):
        return data
    if isinstance(data, str) and data.strip():
        try:
            val = json.loads(data)
        except Exception:
            return {}
        return val if isinstance(val, dict) else {}
    return {}


def url_de_imagen(texto, data=None):
    """Primera URL https/http segura de una imagen (texto o datos del evento)."""
    candidatos = []

    def agregar(s):
        href = href_seguro(s)
        if not href:
            return
        h = href.lower()
        peso = 0
        if _IMG_EXT.search(href):
            peso += 3
        if 'static-assets' in h:
            peso += 2
        if h.startswith('https://'):
            peso += 1
        if 'graph.facebook.com' in h:
            peso -= 2
        candidatos.append((peso, href))

    def recorrer(obj, clave=None):
        if isinstance(obj, dict):
            for k, v in obj.items():
                recorrer(v, str(k))
        elif isinstance(obj, list):
            for v in obj:
                recorrer(v, clave)
        elif isinstance(obj, str) and clave:
            ck = clave.lower()
            if ck in _CLAVES_IMG or _IMG_EXT.search(obj) or 'static-assets' in obj.lower():
                agregar(obj)

    recorrer(_como_dict(data))
    for m in _URL_EN_TEXTO.finditer(texto or ''):
        crudo, _cola = _recortar_url(m.group(0))
        agregar(crudo)
    if not candidatos:
        return ''
    candidatos.sort(key=lambda x: -x[0])
    return candidatos[0][1]


def texto_visible_imagen(texto, image_url):
    """Quita el prefijo [imagen] y la URL de la foto, deja solo el pie de foto."""
    s = _PREFIJO_IMAGEN.sub('', texto or '')
    if image_url:
        def quitar(m):
            crudo, cola = _recortar_url(m.group(0))
            href = href_seguro(crudo)
            if href == image_url or crudo == image_url:
                return cola
            return m.group(0)
        s = _URL_EN_TEXTO.sub(quitar, s)
    return ' '.join(s.split()).strip()


def panel_thread(wa_id):
    rows = q(
        """SELECT id, kind, wamid, wa_id, name, direction, msg_type, text, ts, status, auto, source, received_at, data
           FROM wa_events
           WHERE wa_id=%s AND kind IN ('message', 'outbound')
           ORDER BY COALESCE(ts, received_at) ASC, id ASC""",
        (wa_id,),
        fetch=True,
    ) or []
    estado_fila, huerfanos = _salientes_por_estado(wa_id)
    items = []
    for r in rows:
        iso = _event_ts(r)
        typ = r.get('msg_type') or ''
        typ_label = TIPO_ETIQUETA.get(typ, typ if typ and typ != 'text' else '')
        body = (r.get('text') or '').strip() or (typ_label and f'[{typ_label}]') or 'Mensaje'
        image_url = url_de_imagen(body, r.get('data')) if typ == 'image' else ''
        if image_url:
            visible = texto_visible_imagen(body, image_url)
            text_html = texto_con_enlaces(visible) if visible else ''
            body_visible = visible
        else:
            text_html = texto_con_enlaces(body)
            body_visible = body
        st_raw = (r.get('status') or '') or estado_fila.get(r['id'], '')
        items.append((iso, r['id'], {
            'direction': 'out' if r.get('direction') == 'outbound' else 'in',
            'text': body_visible,
            'text_html': text_html,
            'image_url': image_url,
            'type_label': typ_label if typ != 'text' and not image_url else '',
            'status': STATUS_ETIQUETA.get(st_raw, st_raw),
            'status_class': _estado_clase(st_raw),
        }))
    for g in huerfanos:
        items.append((g['ts'], 0, {
            'direction': 'out', 'text': GHL_PENDIENTE_TXT, 'text_html': texto_con_enlaces(GHL_PENDIENTE_TXT),
            'image_url': '', 'type_label': 'Enviado desde GHL',
            'status': STATUS_ETIQUETA.get(g['status'], g['status']), 'status_class': _estado_clase(g['status']),
            'pendiente': True,
        }))

    def orden(it):
        dt = _parse_caracas(it[0])
        return (dt.timestamp() if dt else 0, it[1])

    msgs, last_day = [], None
    for iso, _rid, m in sorted(items, key=orden):
        day = _fmt_day(iso)
        m['time'] = _fmt_time(iso)
        m['day'] = day if day != last_day else ''
        last_day = day
        msgs.append(m)
    fallback = next((r.get('name') for r in rows if r.get('name')), None)
    names = _names_by_wa([wa_id]) if not fallback else {}
    thread_name = _display_name(wa_id, names.get(wa_id) or fallback)
    return msgs, thread_name, _fmt_phone(wa_id)


def _ultimo_entrante(wa_id):
    rows = q("""SELECT ts, received_at FROM wa_events
                WHERE kind='message' AND direction='inbound' AND wa_id=%s
                ORDER BY COALESCE(ts, received_at) DESC, id DESC LIMIT 1""", (wa_id,), fetch=True) or []
    return _event_ts(rows[0]) if rows else ''


def _telefonos_asesores():
    """Teléfonos de asesores (perfil) para el filtro: nunca se comparten con clientes."""
    try:
        rows = q("SELECT telefono FROM asesor_perfil WHERE telefono IS NOT NULL AND telefono <> ''", fetch=True) or []
    except Exception:
        rows = []
    return [r['telefono'] for r in rows]


def _social_convos(user, *, solo_cache=False):
    """IG/FB: solo admin y solo con META_SOCIAL_INBOX=1 (lectura por Graph API).

    En el HTML de /panel no llamamos a Meta: si no hay caché, la lista de WhatsApp
    se pinta igual y /panel/data completa IG/FB después.
    """
    if user.get('role') != 'admin' or not bandeja.social_activo():
        return []
    out = []
    for c in bandeja.social_conversaciones(solo_cache=solo_cache):
        nombre = c['nombre']
        out.append({
            'wa_id': c['id'], 'href': '/panel?c=' + quote(c['id'], safe=''), 'name': nombre, 'phone': '',
            'preview': ('Tú: ' if c['saliente'] else '') + (c['texto'] or 'Mensaje'),
            'time': mensajes.hora_lista(c['ts'], _parse_caracas), 'time_full': _fmt_time(c['ts']),
            'canal': c['canal'], 'canal_label': mensajes.canal_etiqueta(c['canal']),
            'iniciales': mensajes.iniciales(nombre), 'color': mensajes.color_avatar(nombre), 'unread': 0,
            '_sort': c['ts'],
        })
    return out


def _es_social(conv_id):
    return (conv_id or '').startswith(('ig:', 'fb:'))


def _hilo_en_db(wa_id):
    if not wa_id:
        return False
    return bool(q("SELECT 1 AS x FROM wa_events WHERE wa_id=%s AND kind IN ('message','outbound') LIMIT 1",
                  (wa_id,), fetch=True))


def _canal_hilo(wa_id):
    wa = wa_id or ''
    if wa.startswith('ig:'):
        return 'instagram'
    if wa.startswith('fb:'):
        return 'facebook'
    if wa.startswith('email:'):
        return 'email'
    if wa.startswith('sms:'):
        return 'sms'
    rows = q("""SELECT wa_id, source, data FROM wa_events
                WHERE wa_id=%s AND kind IN ('message','outbound')
                ORDER BY COALESCE(ts, received_at) DESC, id DESC LIMIT 1""", (wa,), fetch=True) or []
    return mensajes.canal_de(rows[0]) if rows else 'whatsapp'


def _contacto_ghl_de(wa_id):
    rows = q("""SELECT data FROM wa_events
                WHERE wa_id=%s AND kind IN ('message','outbound')
                ORDER BY id DESC LIMIT 30""", (wa_id,), fetch=True) or []
    for r in rows:
        d = _data_dict(r.get('data'))
        if d.get('ghl_contact_id'):
            return d['ghl_contact_id']
    return ''


def _puede_escribir_mensajes(user):
    """Solo presidencia/admin puede responder en Mensajes. Asesor y líder ven el hilo en solo lectura."""
    return bool(user) and user.get('role') == 'admin'


def _panel_payload(user, wa_id, *, marcar=False, social_cache=False):
    current = wa_id or ''
    social = _es_social(current)
    en_db = bool(current) and _hilo_en_db(current)
    if current and social and not en_db and (user.get('role') != 'admin' or not bandeja.social_activo()):
        return None
    if current and (not social or en_db) and not mensajes.puede_ver(user, current, visibles=_visibles_mensajes(user)):
        return None
    if current and marcar and (not social or en_db):
        _marcar_visto(user, current)
    convos = panel_conversations(user)
    convos = _mezclar(convos, _social_convos(user, solo_cache=social_cache))
    if social and current and not en_db:
        hilo = bandeja.social_hilo(current) or {'canal': 'instagram' if current.startswith('ig:') else 'facebook', 'mensajes': []}
        msgs, last_day = [], None
        for m in hilo['mensajes']:
            day = _fmt_day(m['ts'])
            body = m['texto'] or 'Mensaje'
            msgs.append({'direction': 'out' if m['saliente'] else 'in', 'text': body,
                         'text_html': texto_con_enlaces(body), 'image_url': '',
                         'type_label': '', 'status': '', 'status_class': '', 'time': _fmt_time(m['ts']),
                         'day': day if day != last_day else ''})
            last_day = day
        cur = next((c for c in convos if c['wa_id'] == current), {})
        name, phone = cur.get('name') or 'Cliente', cur.get('canal_label') or ''
        reply = bandeja.estado_respuesta(hilo['canal'], '')
    else:
        msgs, name, phone = panel_thread(current) if current else ([], '', '')
        canal = _canal_hilo(current) if current else 'whatsapp'
        reply = bandeja.estado_respuesta(canal, _ultimo_entrante(current)) if current else None
    if reply and reply.get('vence'):
        reply['vence_txt'] = _fmt_time(reply['vence'])
    puede_escribir = _puede_escribir_mensajes(user)
    if reply and not puede_escribir:
        reply = dict(reply)
        reply['puede_enviar'] = False
        reply['motivo'] = 'Solo lectura'
        reply['solo_lectura_rol'] = True
    return {
        'conversations': convos,
        'current': current,
        'messages': msgs,
        'thread_name': name,
        'thread_phone': phone,
        'solo_lectura': (not puede_escribir) or not (reply and reply.get('puede_enviar')),
        'puede_escribir': puede_escribir,
        'reply': reply,
        'es_admin': user.get('role') == 'admin',
        'csrf': portal_lib.csrf_token(user),
    }


def _mezclar(wa, social):
    """Une WhatsApp con IG/FB por fecha del último mensaje (más reciente primero)."""
    def k(c):
        dt = _parse_caracas(c.get('_sort') or '')
        return dt.timestamp() if dt else 0
    todos = sorted(list(wa) + list(social), key=k, reverse=True)
    for c in todos:
        c.pop('_sort', None)
    return todos


def _panel_headers(resp):
    resp = make_response(resp)
    resp.headers['Cache-Control'] = 'private, no-store'
    resp.headers['X-Frame-Options'] = 'DENY'
    return resp


def _convos_para_html(convos, current):
    """Primeras N filas en el HTML (el JSON inbox-boot lleva la lista completa)."""
    vis = list(convos[:LISTA_HTML_MAX])
    if current and not any(c.get('wa_id') == current for c in vis):
        cur = next((c for c in convos if c.get('wa_id') == current), None)
        if cur:
            vis.append(cur)
    return vis


@app.get('/panel')
@require_login
def panel():
    t0 = time.perf_counter()
    q0 = _query_count
    ghl_sync.avisar()
    wa = request.args.get('c') or ''
    data = _panel_payload(g.user, wa, marcar=bool(wa), social_cache=True)
    if data is None:
        return _panel_headers(Response('No tienes acceso a esta conversación.\n', 403))
    inbox_boot = {'conversations': data['conversations'], 'current': data['current']}
    html = render_template(
        'panel.html',
        **{**data, 'conversations': _convos_para_html(data['conversations'], data['current']),
           'inbox_boot': inbox_boot},
    )
    ms = (time.perf_counter() - t0) * 1000
    log.info('panel lista user=%s convos=%d msgs=%d queries=%d ms=%.0f',
             (g.user or {}).get('user'), len(data['conversations']), len(data.get('messages') or []),
             _query_count - q0, ms)
    return _panel_headers(html)


@app.get('/panel/data')
@require_login
def panel_data():
    t0 = time.perf_counter()
    q0 = _query_count
    ghl_sync.avisar()
    wa = request.args.get('c') or ''
    data = _panel_payload(g.user, wa, marcar=bool(wa), social_cache=False)
    if data is None:
        return _panel_headers(Response('No tienes acceso a esta conversación.\n', 403))
    ms = (time.perf_counter() - t0) * 1000
    log.info('panel data user=%s convos=%d msgs=%d queries=%d ms=%.0f',
             (g.user or {}).get('user'), len(data['conversations']), len(data.get('messages') or []),
             _query_count - q0, ms)
    return _panel_headers(jsonify(data))


@app.post('/panel/responder')
@require_login
def panel_responder():
    """Responder por WhatsApp desde la bandeja. Todo se valida aquí (no en la pantalla):
    sesión, CSRF, que el usuario pueda ver la conversación, ventana de 24 h, filtro de texto y límite por minuto."""
    b = request.get_json(silent=True) if request.is_json else None
    f = b if isinstance(b, dict) else request.form
    quiere_json = request.is_json or request.accept_mimetypes.best == 'application/json'
    wa = (f.get('c') or '').strip()

    def resp(ok, msg, status):
        if quiere_json:
            return _panel_headers(make_response(jsonify({'ok': ok, 'mensaje': msg}), status))
        destino = '/panel?c=' + quote(wa, safe='') + ('&env=1' if ok else '&err=' + quote(msg, safe=''))
        return redirect(destino if wa else '/panel')

    if not _puede_escribir_mensajes(g.user):
        return resp(False, 'Solo lectura.', 403)
    if not portal_lib.csrf_ok(g.user, f.get('csrf') or request.headers.get('X-CSRF-Token')):
        return resp(False, 'La sesión expiró. Recarga la página.', 400)
    if not wa:
        return resp(False, 'Falta la conversación.', 400)
    if _es_social(wa) and not _hilo_en_db(wa) and not bandeja.ghl_envio_configurado():
        return resp(False, bandeja.estado_respuesta('instagram', '')['motivo'], 403)
    if not mensajes.puede_ver(g.user, wa, visibles=_visibles_mensajes(g.user)):
        return resp(False, 'No tienes acceso a esta conversación.', 403)
    canal = _canal_hilo(wa)
    est = bandeja.estado_respuesta(canal, _ultimo_entrante(wa))
    if not est['puede_enviar']:
        return resp(False, est['motivo'], 409)
    try:
        texto = bandeja.revisar_texto(f.get('texto'), _telefonos_asesores())
    except ValueError as e:
        return resp(False, str(e), 400)
    if not bandeja.limite_ok(g.user['user']):
        return resp(False, 'Demasiados envíos seguidos. Espera un minuto.', 429)
    try:
        if canal == 'whatsapp':
            wamid = bandeja.enviar_wa(wa, texto)
        else:
            wamid = bandeja.enviar_ghl(wa, texto, tipo=ghl_sync.tipo_envio(canal),
                                       contact_id=_contacto_ghl_de(wa))
    except bandeja.EnvioError as e:
        log.warning('Respuesta desde el portal rechazada (%s, código %s)', g.user['user'], e.codigo)
        return resp(False, str(e), 502)
    data = {'por': g.user['user'], 'canal': canal}
    cid = _contacto_ghl_de(wa)
    if cid:
        data['ghl_contact_id'] = cid
    if (wamid or '').startswith('ghl:'):
        data['ghl_message_id'] = wamid[4:]
        data['proveedor'] = 'ghl'
    insert_event(kind='outbound', wamid=wamid, wa_id=wa, direction='outbound', msg_type='text', text=texto,
                 ts=now_iso(), status='', auto=0, source='portal', phone_number_id=os.environ.get('WA_PHONE_NUMBER_ID'),
                 data=data)
    _marcar_visto(g.user, wa)
    log.info('Respuesta enviada desde el portal por %s', g.user['user'])
    return resp(True, 'Mensaje enviado.', 200)


@app.post('/panel/sincronizar')
@require_login
def panel_sincronizar():
    """Pide una pasada al hilo de fondo y devuelve la lista actual. No corre el sync aquí."""
    if not portal_lib.csrf_ok(g.user, request.headers.get('X-CSRF-Token') or (request.get_json(silent=True) or {}).get('csrf') or request.form.get('csrf')):
        return _panel_headers(make_response(jsonify({'ok': False, 'mensaje': 'La sesión expiró. Recarga la página.'}), 400))
    wa = (request.args.get('c') or request.form.get('c') or '').strip()
    ghl_sync.avisar()
    _invalidar_lista()
    data = _panel_payload(g.user, wa, marcar=False, social_cache=False)
    if data is None:
        return _panel_headers(Response('No tienes acceso a esta conversación.\n', 403))
    data['ok'] = True
    return _panel_headers(jsonify(data))


def _table_count(table, where='', args=()):
    try:
        sql = 'SELECT COUNT(*) AS n FROM ' + table
        if where:
            sql += ' WHERE ' + where
        rows = q(sql, args, fetch=True) or []
        return int(rows[0]['n']) if rows else 0
    except Exception:
        return None


def _ghl_message_id(wamid, data=None):
    """Id de mensaje de GHL (sin el prefijo ghl:), o cadena vacía."""
    w = str(wamid or '')
    if w.startswith('ghl:'):
        return w[4:]
    d = data if isinstance(data, dict) else {}
    return str(d.get('ghl_message_id') or '')


def _already_live_event(wa_id, kind, text, ts, msg_type, wamid=None, data=None):
    """True if a live (non-import) event already represents this message. Does not mutate it.

    Dedup: mismo wamid o mismo messageId de GHL (evita que el import de GHL duplique un saliente
    del portal), o mismo texto en el mismo minuto.
    """
    mid = _ghl_message_id(wamid, data)
    rows = q(
        """SELECT text, ts, msg_type, wamid, data FROM wa_events
           WHERE wa_id=%s AND kind=%s AND kind IN ('message','outbound')
             AND (source IS NULL OR source <> %s)""",
        (wa_id, kind, 'ghl_import'),
        fetch=True,
    ) or []
    minute = (ts or '')[:16].replace('Z', '')
    text = (text or '').strip()
    wamid = str(wamid or '')
    for x in rows:
        xw = str(x.get('wamid') or '')
        xd = _data_dict(x.get('data'))
        if wamid and xw == wamid:
            return True
        xmid = _ghl_message_id(xw, xd)
        if mid and xmid == mid:
            return True
        same_text = (x.get('text') or '').strip() == text
        same_min = (x.get('ts') or '')[:16].replace('Z', '') == minute
        if text and same_text and same_min:
            return True
        if (not text) and same_min and (x.get('msg_type') or '') == (msg_type or ''):
            return True
    return False


# Importación HISTÓRICA de conversaciones GHL (source='ghl_import', wamid 'ghl:…'). Es un dato ya guardado,
# no una conexión: no llama a GHL. Tras el corte a Meta y el borrado de GHL queda como consulta/recarga del histórico.
@app.get('/panel/import-ghl')
@require_admin
def panel_import_ghl_status():
    st = {
        'backup_wa_events': _table_count('bak_pre_ghl_import_wa_events'),
        'backup_raw_events': _table_count('bak_pre_ghl_import_raw_events'),
        'wa_events': _table_count('wa_events'),
        'ghl_import': _table_count('wa_events', 'source=%s', ('ghl_import',)),
        'ghl_conversations': _table_count(
            'wa_events', "source=%s AND kind IN ('message','outbound')", ('ghl_import',)
        ),
    }
    # distinct conversations
    try:
        rows = q(
            "SELECT COUNT(DISTINCT wa_id) AS n FROM wa_events WHERE source=%s",
            ('ghl_import',),
            fetch=True,
        ) or []
        st['ghl_conversations'] = int(rows[0]['n']) if rows else 0
    except Exception:
        pass
    return _panel_headers(jsonify(ok=True, **st))


@app.post('/panel/import-ghl')
@require_admin
def panel_import_ghl():
    """Load GHL history rows (source=ghl_import, wamid ghl:...). Re-runnable. Admin only."""
    q("CREATE TABLE IF NOT EXISTS bak_pre_ghl_import_wa_events AS SELECT * FROM wa_events")
    q("CREATE TABLE IF NOT EXISTS bak_pre_ghl_import_raw_events AS SELECT * FROM raw_events")
    body = request.get_json(silent=True, force=True) or {}
    rows = body.get('rows') or []
    inserted = skipped_conflict = skipped_live = rejected = 0
    for r in rows:
        if not isinstance(r, dict):
            rejected += 1
            continue
        wamid = str(r.get('wamid') or '')
        if not wamid.startswith('ghl:'):
            rejected += 1
            continue
        r = dict(r)
        r['source'] = 'ghl_import'
        if _already_live_event(r.get('wa_id') or '', r.get('kind') or '', r.get('text') or '', r.get('ts') or '',
                               r.get('msg_type') or '', wamid=wamid, data=r.get('data') or {}):
            skipped_live += 1
            continue
        before = q("SELECT 1 FROM wa_events WHERE kind=%s AND wamid=%s AND coalesce(status,'')=coalesce(%s,'') LIMIT 1",
                   (r.get('kind'), wamid, r.get('status') or ''), fetch=True)
        insert_event(
            kind=r.get('kind'), wamid=wamid, wa_id=r.get('wa_id'), name=r.get('name'),
            direction=r.get('direction'), msg_type=r.get('msg_type'), text=r.get('text') or '',
            ts=r.get('ts'), status=r.get('status') or '', auto=int(r.get('auto') or 0),
            source='ghl_import', phone_number_id=r.get('phone_number_id') or '',
            received_at=r.get('received_at'), data=r.get('data') or {},
        )
        after = q("SELECT 1 FROM wa_events WHERE kind=%s AND wamid=%s AND coalesce(status,'')=coalesce(%s,'') LIMIT 1",
                  (r.get('kind'), wamid, r.get('status') or ''), fetch=True)
        if before:
            skipped_conflict += 1
        elif after:
            inserted += 1
        else:
            rejected += 1
    st = {
        'ok': True,
        'received': len(rows),
        'inserted': inserted,
        'skipped_conflict': skipped_conflict,
        'skipped_live': skipped_live,
        'rejected': rejected,
        'backup_wa_events': _table_count('bak_pre_ghl_import_wa_events'),
        'ghl_import': _table_count('wa_events', 'source=%s', ('ghl_import',)),
    }
    try:
        rows_n = q("SELECT COUNT(DISTINCT wa_id) AS n FROM wa_events WHERE source=%s", ('ghl_import',), fetch=True) or []
        st['ghl_conversations'] = int(rows_n[0]['n']) if rows_n else 0
    except Exception:
        st['ghl_conversations'] = None
    return _panel_headers(jsonify(st))


INV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'inventario.json')


# La app solo muestra inventario propio y en alianza. La red Wasi/Rex sigue en el
# empuje y en inventario_para_monica.csv (Mónica la ofrece a clientes), pero no entra a las pantallas.
_INV_ORIGENES = ('propio', 'alianza')


def _inventario_vacio():
    return {'actualizado': '', 'grupos': {'propio': [], 'alianza': []}, 'conteos': {'propio': 0, 'alianza': 0}}


def _inventario_raw():
    """Datos empujados, incluyendo la red. Uso interno (p. ej. cruce de duplicados en la carga)."""
    live = portal_lib._load('inventario.json', None) if portal_lib._LIVE_LOADER else None
    if isinstance(live, dict) and isinstance(live.get('grupos'), dict):
        return live
    try:
        with open(INV_PATH, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return _inventario_vacio()


def _fuentes_codigo():
    """{codigo: 'wasi'|'rex'} según el inventario empujado (id_wasi → Wasi; solo id_rex → Rex)."""
    out = {}
    for filas in ((_inventario_raw() or {}).get('grupos') or {}).values():
        for it in filas or []:
            c, fu = str(it.get('codigo') or '').strip(), it.get('fuente_codigo') or ''
            if c and fu in ('wasi', 'rex'):
                out[c] = fu
    return out


def cod_lbl(x):
    """«Código Wasi», «Código Rex» o «Código» si no se sabe de dónde viene."""
    fu = (x or {}).get('fuente_codigo') if hasattr(x, 'get') else ''
    if fu not in ('wasi', 'rex'):
        c = str((x or {}).get('codigo') or '').strip() if hasattr(x, 'get') else ''
        fu = _fuentes_codigo().get(c, '') if c else ''
    return {'wasi': 'Código Wasi', 'rex': 'Código Rex'}.get(fu, 'Código')


app.jinja_env.globals['cod_lbl'] = cod_lbl


def _inventario_sin_red(data):
    """Copia con solo propios y alianza, filtrados por origen. Recalcula conteos."""
    if not isinstance(data, dict):
        return _inventario_vacio()
    src = data.get('grupos') or {}
    grupos = {}
    for k in _INV_ORIGENES:
        grupos[k] = [it for it in (src.get(k) or []) if (it.get('origen') or k) != 'red']
    # Si un propio/alianza viniera mal archivado en otro grupo, no lo perdemos; la red sí se descarta.
    for k, filas in src.items():
        if k in grupos:
            continue
        for it in filas or []:
            o = it.get('origen') or ''
            if o in grupos:
                grupos[o].append(it)
    # Auditoría 28-nov: el mismo inmueble propio con código de Wasi y de Rex sale una sola vez.
    alias = {}
    if grupos.get('propio'):
        grupos['propio'], alias = inmuebles.fusionar_duplicados(grupos['propio'])
    conteos = {k: len(v) for k, v in grupos.items()}
    return {**data, 'grupos': grupos, 'conteos': conteos, 'alias_codigos': alias}


def _codigos_fusionados():
    """Códigos alternos (Rex) que ya se muestran bajo el código de Wasi del mismo inmueble."""
    try:
        return set((_inventario().get('alias_codigos') or {}).keys())
    except Exception:
        return set()


portal_lib.set_codigos_fusionados(_codigos_fusionados)


def _links_portales(inv=None):
    """Enlaces de portales por inmueble, con los del código alterno unidos al inmueble que se conserva."""
    inv = inv if inv is not None else _inventario()
    return portales.fusionar_links(portales.links_por_key(q), (inv or {}).get('alias_codigos') or {})


def _portales_derivados(x):
    """Portales que se saben publicados por el código propio del inmueble (sin inventar enlaces)."""
    return tuple(k for k, f in (('wasi', inmuebles.en_wasi), ('rex', inmuebles.en_rex),
                                ('mercadolibre', inmuebles.en_ml)) if f(x))


def _inventario():
    return _inventario_sin_red(_inventario_raw())


_FOTO_HOSTS = (
    'image.wasi.co', 'images.wasi.co',
    'http2.mlstatic.com', 'mlstatic.com',
)
# Fotos oficiales de inmuebles Rex (u otra fuente) que no traen URL de Wasi/ML.
# Se sirven desde este portal; el HTML no apunta a rexup.net.
_INV_FOTOS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'inv-fotos')
_CODIGO_FOTO = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$')


def _fotos_estaticas(codigo):
    """Galería local por código, para captaciones/inventario que llegaron sin URL de foto."""
    code = str(codigo or '').strip()
    if not _CODIGO_FOTO.match(code):
        return []
    root = os.path.join(_INV_FOTOS_DIR, code)
    if not os.path.isdir(root):
        return []
    out = []
    for name in sorted(os.listdir(root)):
        low = name.lower()
        if name.startswith('.') or not low.endswith(('.jpg', '.jpeg', '.png', '.webp')):
            continue
        url = static_v(f'inv-fotos/{code}/{name}')
        out.append({'full': url, 'thumb': url})
    return out


def _foto_ok(url):
    if not isinstance(url, str) or not url.startswith('https://'):
        return False
    host = url.split('/')[2].lower()
    return any(host == h or host.endswith('.' + h) for h in _FOTO_HOSTS)


def _fotos_limpias(fotos):
    out, seen = [], set()
    for f in fotos or []:
        if isinstance(f, str):
            full, thumb = f, f
        elif isinstance(f, dict):
            full = f.get('full') or f.get('url') or ''
            thumb = f.get('thumb') or full
        else:
            continue
        if not _foto_ok(full):
            continue
        if not _foto_ok(thumb):
            thumb = full
        if full in seen:
            continue
        seen.add(full)
        out.append({'full': full, 'thumb': thumb})
    return out


def _fotos_indice(data=None):
    """codigo / título+zona+precio -> fotos. Solo Propias y Aliados."""
    data = data or _inventario()
    by_code, by_key = {}, {}
    for g in ('propio', 'alianza'):
        for it in (data.get('grupos') or {}).get(g) or []:
            fotos = _fotos_limpias(it.get('fotos'))
            code = str(it.get('codigo') or '').strip()
            if not fotos:
                fotos = _fotos_estaticas(code)
            if not fotos:
                continue
            if code and code != '—':
                by_code[code] = fotos
            key = (
                (it.get('titulo') or '').strip().lower(),
                (it.get('zona') or '').strip().lower(),
                (it.get('precio') or '').strip().lower(),
            )
            by_key[key] = fotos
    return by_code, by_key


def _ficha_publica(it, *, fotos_code=None, fotos_key=None):
    """Campos públicos de un inmueble. Sin captador ni enlaces de Rex/Wasi."""
    fotos = _fotos_limpias(it.get('fotos'))
    code = str(it.get('codigo') or '').strip()
    if not fotos and fotos_code is not None:
        if code and code != '—':
            fotos = list(fotos_code.get(code) or [])
        if not fotos and fotos_key is not None:
            key = (
                (it.get('titulo') or '').strip().lower(),
                (it.get('zona') or '').strip().lower(),
                (it.get('precio') or '').strip().lower(),
            )
            fotos = list(fotos_key.get(key) or [])
    if not fotos and code and code != '—':
        fotos = _fotos_estaticas(code)
    return {
        'titulo': it.get('titulo') or '',
        'operacion': it.get('operacion') or '',
        'tipo': it.get('tipo') or '',
        'zona': it.get('zona') or '',
        'precio': it.get('precio') or '',
        'codigo': '' if (not code or code == '—') else code,
        # Alianzas solo de Mercado Libre: su número MLV hace de código (decisión de José, 28-nov).
        'codigo_ml': '' if (code and code != '—') else str(it.get('codigo_ml') or '').strip(),
        'origen': it.get('origen') or '',
        'key': portales.key_de(it),
        'solo_cliente_directo': bool(it.get('solo_cliente_directo')),
        'fotos': fotos,
    }


def _fichas_publicas(items, data=None):
    code, key = _fotos_indice(data)
    return [_ficha_publica(it, fotos_code=code, fotos_key=key) for it in items or []]


def _fmt_actualizado(iso):
    dt = _parse_caracas(iso)
    if not dt:
        return iso or 'fecha no disponible'
    h = dt.hour % 12 or 12
    ap = 'a. m.' if dt.hour < 12 else 'p. m.'
    return f'{dt.day} de {MESES[dt.month - 1]} de {dt.year}, {h}:{dt.strftime("%M")} {ap} (Caracas)'


def _portal_links():
    return {
        'estatus_url': os.environ.get('PORTAL_ESTATUS_URL', '').strip(),
        'cierres_url': os.environ.get('PORTAL_CIERRES_URL', '').strip(),
    }


def _busca(c):
    parts = [x for x in (c.get('operacion'), c.get('tipo'), c.get('zona'), c.get('presupuesto')) if x]
    return ' · '.join(parts)


def _db_propios(slugs, *, todos=False):
    from corte_clientes import en_ejercicio
    rows = []
    for s in slugs:
        rows.extend(q('SELECT * FROM asesor_clientes WHERE asesor_slug=%s ORDER BY id DESC', (s,), fetch=True) or [])
    if todos:
        return rows
    return [r for r in rows if en_ejercicio(created_at=r.get('created_at'), propio=True)]


def _nombre_asesor(slug):
    m = portal_lib.asesor_by_user(slug)
    return (m or {}).get('name') or slug


def _es_sesion_propia(slug):
    """True si quien está en sesión es esa misma persona (no un admin con «Ver como»)."""
    try:
        real = getattr(g, 'real_user', None)
        return bool(real) and not getattr(g, 'view_as', None) and real.get('user') == slug
    except RuntimeError:  # fuera de un pedido
        return False


def _asignados_visibles(slug, items, *, ocultar=True):
    """Asignados de una asesora sin los clientes nuevos que aún no puede ver (visibilidad.py).

    Solo la propia asesora en su sesión guarda la liberación; «Ver como» muestra lo mismo pero no escribe.
    Con ocultar=False (supervisión del líder) devuelve todo. Guarda en g el aviso para la pantalla.
    """
    if not ocultar or not slug:
        return list(items)
    try:
        r = visibilidad.aplicar(q, slug, items, persistir=_es_sesion_propia(slug))
    except Exception:
        log.exception('visibilidad')  # ante un fallo, no se oculta nada (nunca bloquear a la asesora)
        return list(items)
    try:
        g.nuevos_ocultos = visibilidad.aviso(r)
    except RuntimeError:
        pass
    return r['visibles']


def _clientes_ejercicio(user, ocultar=True):
    """Mismo universo para Mis Clientes y Mis Asignaciones (corte 31-oct-2026).

    Admin (José, Luz): todos los asignados del ejercicio vigente, con el asesor
    de cada cliente. Líder y asesora: sus asignados y sus clientes propios.
    Asesora y líder (en lo suyo): los clientes nuevos se ocultan mientras tengan clientes sin estatus.
    """
    es_admin = user.get('role') == 'admin'
    if es_admin:
        asignados, actualizado, _fuente = portal_lib.load_asignados()
        propios = []
    else:
        mine = user['user']
        asignados, actualizado, _fuente = portal_lib.load_asignados(slug=mine)
        asignados = _asignados_visibles(mine, asignados, ocultar=ocultar)
        propios = _db_propios([mine])
    out = []
    for r in propios:
        out.append({
            'id': r['id'], 'nombre': r['nombre'], 'telefono': r['telefono'],
            'estatus': r['status'], 'estado': '', 'situacion': '',
            'origen': 'Propio del asesor',
            'origen_nota': r.get('origen_nota') or '',
            'busca': _busca(r), 'inmueble': '', 'editable': True,
            'asignado_at': r.get('created_at') or '',
            'asesor_slug': mine,
        })
    for r in asignados:
        rec = {
            'id': r.get('id'), 'nombre': r.get('nombre') or 'Cliente', 'telefono': '',
            'estatus': r.get('estatus') or 'Sin estatus',
            'estado': r.get('estado') or '', 'situacion': r.get('situacion') or '',
            'origen': 'Asignado por For Rent',
            'origen_nota': '', 'busca': r.get('operacion') or '',
            'inmueble': r.get('inmueble') or '', 'editable': False,
            'asignado_at': r.get('asignado_at') or '',
            'tipo_lead': r.get('tipo_lead') or '', 'operacion': r.get('operacion') or '',
            'asesor_slug': (r.get('asesor') or '').strip(),
        }
        if es_admin:
            slug = (r.get('asesor') or '').strip()
            rec['asesor'] = slug
            rec['asesor_nombre'] = _nombre_asesor(slug) if slug else ''
        out.append(rec)
    sello = clientes_sync.sello_actualizado(q)
    if sello:
        actualizado = sello
    return out, actualizado


def _asesor_clientes(user, ocultar=True):
    """Lista unificada de Mis Clientes: misma fuente que Mis Asignaciones."""
    return _clientes_ejercicio(user, ocultar=ocultar)


def _clientes_asignaciones(user):
    """Embudo de Mis Asignaciones: misma fuente que Mis Clientes."""
    return _clientes_ejercicio(user)


# ---------------------------------------------------------------- Tarjeta del cliente (27-nov-2026)
# Al tocar un cliente asignado se abre su tarjeta: datos, «Información del cliente» ordenada,
# actualizar Situación (modelo del Sistema de Clientes) e historial. Fuente única: Sistema de Clientes.
import asignacion_info
import estatus_modelo

_MESES_CORTOS_ES = ('ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic')


def _fmt_asignado(raw):
    dt = portal_lib.parse_asignado_at(raw)
    if not dt:
        return ''
    h = dt.hour % 12 or 12
    ap = 'a. m.' if dt.hour < 12 else 'p. m.'
    return f'{dt.day} {_MESES_CORTOS_ES[dt.month - 1]} {dt.year}, {h}:{dt.strftime("%M")} {ap}'


def _fmt_at(raw):
    """Hora de una entrada del historial, en Caracas como el resto del portal."""
    dt = portal_lib.parse_caracas(raw) if raw else None
    if not dt:
        return ''
    h = dt.hour % 12 or 12
    ap = 'a. m.' if dt.hour < 12 else 'p. m.'
    return f'{dt.day} {_MESES_CORTOS_ES[dt.month - 1]} {dt.year}, {h}:{dt.strftime("%M")} {ap}'


def _wa_link(tel):
    dig = ''.join(ch for ch in (tel or '') if ch.isdigit())
    if dig.startswith('0') and len(dig) == 11:
        dig = '58' + dig[1:]
    return f'https://wa.me/{dig}' if len(dig) >= 10 else ''


def _historial_vista(entradas):
    out = []
    for h in reversed(entradas or []):
        partes = [h.get('estado') or h.get('estatus') or '']
        if h.get('situacion'):
            partes.append(h['situacion'])
        out.append({
            'titulo': ' · '.join(p for p in partes if p),
            'fecha': portal_lib.fmt_fecha(h['fecha']) if h.get('fecha') else '',
            'motivo': h.get('motivo') or '',
            'comentario': h.get('comentario') or '',
            'cuando': _fmt_at(h.get('at')),
            'por': h.get('asesor') or '',
        })
    return out


def _fichas_clientes(clientes):
    """Completa cada cliente asignado con lo que pide la tarjeta. No toca los clientes propios."""
    asig = [c for c in clientes if c.get('origen') != 'Propio del asesor']
    if not asig:
        return clientes
    tels = {}
    try:
        for x in (portal_lib._load('clientes_telefonos.json', {}) or {}).get('clientes') or []:
            k = x.get('id') or x.get('contact_id')
            if k and x.get('telefono'):
                tels[k] = x['telefono']
    except Exception:
        pass
    hist = clientes_sync.leer_historial(q)
    try:
        com_de = {r['cliente_id']: r['id'] for r in (q('SELECT id, cliente_id FROM comisiones WHERE cliente_id IS NOT NULL', fetch=True) or [])}
    except Exception:
        com_de = {}
    of_de = {}
    try:
        for r in q('SELECT id, asesor_slug, tipo, cliente, inmueble, monto, fecha FROM asesor_ofertas ORDER BY fecha DESC, id DESC', fetch=True) or []:
            of_de.setdefault((r.get('asesor_slug') or '', _nombre_clave(r.get('cliente'))), []).append(r)
    except Exception:
        log.exception('ofertas en ficha')
    fichas = {}
    try:  # 29-nov-2026: ficha estructurada guardada al asignar (crm-write op=ficha)
        for r in q("SELECT cid AS key, data AS value FROM asignacion_fichas", fetch=True) or []:
            v = r.get('value')
            if isinstance(v, (bytes, memoryview)):
                v = bytes(v).decode()
            if isinstance(v, str):
                v = json.loads(v)
            if isinstance(v, str):
                v = json.loads(v)
            if isinstance(v, dict):
                fichas[r['key']] = v
    except Exception:
        log.exception('fichas de asignación')
    for c in asig:
        cid = c.get('id') or ''
        info = asignacion_info.parse_asignacion({
            'inmueble': c.get('inmueble') or '', 'operacion': c.get('operacion') or c.get('busca') or '',
            'tipo_lead': c.get('tipo_lead') or '', 'ficha': fichas.get(cid) or fichas.get(c.get('ghl_id') or ''),
        })
        c['info'] = info
        c['resumen_corto'] = asignacion_info.resumen_corto({'inmueble': c.get('inmueble') or ''})
        tel = tels.get(cid) or info.get('whatsapp_texto') or ''
        c['telefono'] = tel
        c['wa_link'] = _wa_link(tel)
        c['asignado_fmt'] = _fmt_asignado(c.get('asignado_at'))
        c['historial'] = _historial_vista(hist.get(cid))
        c['puede_situacion'] = bool(cid)
        c['comision_id'] = com_de.get(cid)
        c['ofertas'] = of_de.get((c.get('asesor') or c.get('asesor_slug') or '', _nombre_clave(c.get('nombre'))), [])
        c['estado_actual'] = c.get('estado') if c.get('estado') in estatus_modelo.ESTADOS else ''
        c['situacion_actual'] = c.get('situacion') or ''
        tl = (c.get('tipo_lead') or '').replace('Busqueda', 'Búsqueda')
        c['tipo_lead_txt'] = tl
    return clientes


def _cliente_visible(user, cid):
    """El cliente asignado, si este usuario lo ve en su lista (mismo criterio que Mis Asignaciones)."""
    for c in _clientes_ejercicio(user)[0]:
        if c.get('origen') != 'Propio del asesor' and (c.get('id') or '') == cid:
            return c
    return None


def _tile_de_cliente(user, cid):
    clientes, _ = _clientes_asignaciones(user)
    emb = portal_lib.resumen_asignaciones(clientes)
    for tid, tile in (emb.get('tiles') or {}).items():
        if any((x.get('id') or '') == cid for x in tile.get('clientes') or []):
            return tid
    return ''


def _volver_ficha(raw, cid, tile=''):
    """Vuelve a la lista donde quedó el cliente y reabre su tarjeta."""
    url = '/mis-clientes' + (f'?e={quote(tile)}' if tile else '')
    sep = '&' if tile else '?'
    return f'{url}{sep}abrir={quote(cid)}'


def _cierres_vista(user, *, full):
    items = portal_lib.load_cierres(slug=user['user'], full=full)
    for c in items:
        c['fecha_fmt'] = portal_lib.fmt_fecha(c.get('fecha') or '')
        calc = c.get('calc') or {}
        c['asesor_fmt'] = portal_lib.money(calc.get('asesor'))
        c['forrent_fmt'] = portal_lib.money(calc.get('forrent'))
        c['inmobiliaria_fmt'] = portal_lib.money(calc.get('inmobiliaria')) if 'inmobiliaria' in calc else '—'
    return items


def _render_asesor(user, flash_ok='', flash_err='', form=None):
    full = user['role'] in ('admin', 'lider')
    cierres = _cierres_vista(user, full=full)
    clientes, _ = _asesor_clientes(user)
    return _panel_headers(render_template(
        'asesor.html', cierres=cierres, n_cierres=len(cierres), dash=_dashboard(user),
        embudo=portal_lib.resumen_asignaciones(clientes),
        nuevos_ocultos=getattr(g, 'nuevos_ocultos', None),
    ))


def _render_clientes(user, flash_ok='', flash_err='', form=None, status=200, *, de=None):
    """Mis Clientes: embudo con baldosas arriba y listas por fase. Reemplaza a Mis Asignaciones.
    Con ``de`` (asesor del equipo) se muestra en solo lectura: mismo embudo y estatus, sin editar ni agregar."""
    clientes_sync.maybe_refresh(q, is_pg=IS_PG, invalidate=lambda: _live_cache.__setitem__('t', 0.0))
    g.nuevos_ocultos = None
    clientes, cli_fecha = _asesor_clientes(de or user, ocultar=not de)  # el líder ve todo lo de su equipo
    _fichas_clientes(clientes)
    if de:
        for c in clientes:
            c['editable'] = False
            c['puede_situacion'] = False
    base = f"/mis-clientes/equipo/{de['user']}" if de else '/mis-clientes'
    embudo = portal_lib.resumen_asignaciones(clientes)
    fases = dict(_fases_de(clientes))
    fases['grupos'] = portal_lib.grupos_lista_clientes(clientes)
    tile_id = (request.args.get('e') or '').strip()
    tile = embudo['tiles'].get(tile_id) if tile_id else None
    resp = _panel_headers(render_template(
        'clientes.html',
        clientes=clientes, n_clientes=len(clientes), fases=fases, embudo=embudo, tile=tile,
        cli_fecha=portal_lib.fmt_fecha_hora(cli_fecha) if cli_fecha else 'fecha no disponible',
        estatus_opciones=portal_lib.ESTATUS_OPCIONES,
        csrf='' if de else portal_lib.csrf_token(user), puede_agregar=(not de) and user['role'] != 'admin',
        cli_base=base, cli_titulo=('Clientes de ' + de['name']) if de else 'Mis Clientes', solo_lectura=bool(de),
        **({'back_fallback': '/mis-clientes/equipo'} if de else {}),
        mostrar_asesor=user.get('role') == 'admin',
        flash_ok=flash_ok, flash_err=flash_err, form=form or {},
        sit_modelo=estatus_modelo.opciones_js(), motivos=estatus_modelo.MOTIVOS,
        volver_ficha=base + (f'?e={quote(tile_id)}' if tile else ''),
        abrir=(request.args.get('abrir') or '').strip(),
        modo_prueba=not clientes_sync.escritura_habilitada(),
        nuevos_ocultos=None if de else getattr(g, 'nuevos_ocultos', None),
        busqueda=buscador_clientes.indice(embudo, mostrar_asesor=user.get('role') == 'admin'),
    ))
    resp.status_code = status
    return resp



def _hoy_caracas():
    return datetime.now(CARACAS).date()


def _fecha_corta(iso):
    dt = _parse_caracas(iso)
    if not dt:
        return 'fecha no disponible'
    return f'{dt.day} {MESES_CORTOS[dt.month - 1]} {dt.year}'


def _fecha_hora(iso):
    dt = _parse_caracas(iso)
    if not dt:
        return 'fecha no disponible'
    h = dt.hour % 12 or 12
    return f"{dt.day} {MESES_CORTOS[dt.month - 1]}, {h}:{dt.minute:02d} {'a. m.' if dt.hour < 12 else 'p. m.'}"


def _kpi(label, value=None, meta='', href=''):
    return {'label': label, 'value': value, 'meta': meta, 'href': href}


def _fases_de(clientes):
    return portal_lib.resumen_fases(clientes)


def _clientes_dashboard(user):
    """Mismo alcance que el dashboard: José ve a todos; líder y asesora, los suyos."""
    if user['role'] != 'admin':
        return _asesor_clientes(user)[0]
    asignados, _, _ = portal_lib.load_asignados()
    propios = _db_propios(portal_lib.visible_slugs(user))
    out = []
    for r in propios:
        out.append({'estatus': r.get('status') or 'Sin estatus', 'estado': '', 'situacion': '',
                    'asignado_at': r.get('created_at') or ''})
    for r in asignados:
        out.append({
            'estatus': r.get('estatus') or 'Sin estatus',
            'estado': r.get('estado') or '', 'situacion': r.get('situacion') or '',
            'asignado_at': r.get('asignado_at') or '',
        })
    return out


def _dashboard(user):
    """Indicadores reales, filtrados en servidor según rol. None = sin dato (estado vacío)."""
    role = user['role']
    slugs = None if role == 'admin' else [user['user']]
    asig, asig_act, _ = portal_lib.load_asignados(slugs=slugs) if slugs else portal_lib.load_asignados()
    if slugs:
        asig = _asignados_visibles(user['user'], asig)  # los nuevos ocultos tampoco cuentan en los indicadores
    propios = _db_propios(slugs or portal_lib.visible_slugs(user))
    inv = _inventario()
    cap_data = portal_lib._load('captaciones.json', {})
    cap = portal_lib.load_captaciones(slugs=slugs) if slugs else (cap_data.get('items') or [])
    cierres = portal_lib.load_cierres(slugs=slugs, full=(role != 'asesor')) if slugs else portal_lib.load_cierres(full=True)
    ci_act = portal_lib._load('cierres.json', {}).get('actualizado') or ''
    hoy = _hoy_caracas()
    f_asig, f_inv, f_ci = _fecha_hora(asig_act), _fecha_corta(inv.get('actualizado') or ''), _fecha_hora(ci_act)

    def es_hoy(iso):
        dt = _parse_caracas(iso) if iso and ('+' in iso[10:] or iso.endswith('Z')) else None
        if dt:
            return dt.date() == hoy
        return (iso or '')[:10] == hoy.isoformat()

    nuevos = sum(1 for c in asig if es_hoy(c.get('asignado_at') or '')) + sum(1 for r in propios if es_hoy(r.get('created_at') or ''))
    est = [c.get('estatus') for c in asig] + [r.get('status') for r in propios]
    visitas = sum(1 for s in est if s == 'Visita agendada')  # sigue calculado; el KPI se ocultó de Operaciones
    reservas = sum(1 for s in est if s in ('Reserva agendada', 'Reserva firmada'))
    mes = hoy.strftime('%Y-%m')
    cierres_mes = sum(1 for c in cierres if (c.get('fecha') or '').startswith(mes))
    vacio = f'Sin dato todavía · actualizado {f_asig}'
    prod = portal_lib._load('productividad.json', {}) or {}
    pa = prod.get('por_asesor') if isinstance(prod.get('por_asesor'), dict) else None
    p_act = p_cont = p_seg = None
    p_act_meta = p_cont_meta = p_seg_meta = 'Sin dato'
    if pa is not None:
        f_p = _fecha_hora(prod.get('actualizado') or '')
        vis = {k: v for k, v in pa.items() if slugs is None or k in slugs}
        p_cont = sum(v.get('contactados', 0) for v in vis.values())
        p_seg = sum(v.get('seguimientos_7d', 0) for v in vis.values())
        tot = sum(v.get('clientes', 0) for v in vis.values())
        p_cont_meta = f'De {tot} en ejercicio · Sistema de Clientes · {f_p}'
        p_seg_meta = f'Actualizaciones de estatus, últimos 7 días · {f_p}'
        if role == 'asesor':
            p_act = p_seg
            p_act_meta = f'Tus actualizaciones, últimos 7 días · {f_p}'
        else:
            act = sum(1 for v in vis.values() if v.get('seguimientos_7d', 0) > 0)
            p_act = f'{act}/{len(vis)}' if vis else None
            p_act_meta = f'Asesoras con actualizaciones en 7 días · {f_p}' if vis else 'Sin dato'
    mis = 'tuyos' if role != 'admin' else 'del equipo'
    grupos = inv.get('grupos') or {}
    n_prop_inv, n_ali_inv = len(grupos.get('propio') or []), len(grupos.get('alianza') or [])
    n_cap_prop = sum(1 for x in cap if x.get('origen') == 'propio')
    n_cap_ali = sum(1 for x in cap if x.get('origen') == 'alianza')

    secciones = [
        ('Clientes', 'users', [
            _kpi('Nuevos del día', nuevos, f'Asignados hoy (actualizado {f_asig}) + propios registrados hoy'),
            _kpi('Asignados', len(asig), f'{"Tus asignados" if role != "admin" else "Todos"} · actualizado {f_asig}',
                 '/mis-clientes'),
            _kpi('Contactos pendientes', None, vacio),
            _kpi('Seguimientos vencidos', None, vacio),
        ]),
        ('Inventario', 'building', [
            _kpi('Disponibles', n_prop_inv + n_ali_inv, f'Propias + aliados (sin red) · {f_inv}', '/inventario'),
            _kpi('Captaciones propias', n_cap_prop if role != 'admin' else n_prop_inv,
                 (f'Tuyas · {f_inv}' if role != 'admin' else f'De For Rent · {f_inv}'),
                 '/mis-captaciones' if role != 'admin' else '/inventario?f=propias'),
            _kpi('En alianza', n_cap_ali if role != 'admin' else n_ali_inv,
                 (f'Tuyas · {f_inv}' if role != 'admin' else f'Aliados · {f_inv}'),
                 '/mis-captaciones' if role != 'admin' else '/inventario?f=aliados'),
            _kpi('Nuevas incorporadas', None, f'Sin dato todavía · inventario del {f_inv}'),
        ]),
        ('Operaciones', 'calendar', [
            # Visitas programadas se oculta: Operaciones es de oferta en adelante (José, 27-nov 11:08 PM).
            _kpi('Negociaciones activas', None, vacio),
            _kpi('Reservas', reservas, f'Reserva agendada o firmada · actualizado {f_asig}'),
            _kpi('Cierres del mes', cierres_mes, f'{MESES[hoy.month - 1].capitalize()} · cierres actualizados {f_ci}',
                 '/cierres'),
        ]),
        ('Productividad', 'chart', [
            _kpi('Actividad de las asesoras' if role != 'asesor' else 'Tu actividad', p_act, p_act_meta),
            _kpi('Clientes contactados', p_cont, p_cont_meta, '/mis-clientes'),
            _kpi('Seguimientos realizados', p_seg, p_seg_meta),
            _kpi('Resultados comerciales', None, f'Sin dato todavía · cierres actualizados {f_ci}'),
        ]),
    ]
    return secciones


# ---------------------------------------------------------------- datos vivos del portal
# Clientes, teléfonos, productividad y cierres salen del CRM propio (tablas crm_*, ver crm.portal_payload).
# Inventario y captaciones los empuja la caja (Wasi/Rex, sin GHL) con una llave propia; sin llave, el endpoint
# queda cerrado. El push de clientes queda solo como respaldo si el CRM no responde.
PORTAL_SYNC_NOMBRES = ('clientes_asignados.json', 'cierres.json', 'clientes_telefonos.json',
                       'inventario.json', 'captaciones.json', 'productividad.json', 'planificador.json')
_SYNC_LISTA = {'clientes_asignados.json': 'clientes', 'clientes_telefonos.json': 'clientes', 'cierres.json': 'cierres',
               'inventario.json': 'grupos', 'captaciones.json': 'items', 'productividad.json': 'por_asesor',
               'planificador.json': 'posts'}
_live_cache = {'t': 0.0, 'd': {}}


def _portal_live(nombre):
    if nombre not in PORTAL_SYNC_NOMBRES:
        return None
    # Rama CRM: clientes, teléfonos, productividad y cierres salen de las tablas crm_*.
    # Inventario y captaciones siguen en portal_datos. Si el CRM aún no está cargado, se usa el push.
    if nombre in ('clientes_asignados.json', 'clientes_telefonos.json', 'productividad.json', 'cierres.json'):
        try:
            import crm as _crm
            d = _crm.portal_payload(nombre, q)
            if d is not None:
                return d
        except Exception:
            pass
    import time as _t
    now = _t.time()
    if now - _live_cache['t'] > 30:
        try:
            rows = q('SELECT nombre, datos FROM portal_datos', fetch=True) or []
            d = {}
            for r in rows:
                v = r['datos']
                if isinstance(v, str):
                    v = json.loads(v)
                d[r['nombre']] = v
            _live_cache['d'] = d
        except Exception:
            pass
        _live_cache['t'] = now
    return _live_cache['d'].get(nombre)


portal_lib.set_live_loader(_portal_live)


def _sync_key_ok():
    k = os.environ.get('PORTAL_SYNC_KEY', '')
    g = request.headers.get('X-Portal-Sync-Key', '')
    return bool(k) and hmac.compare_digest(g.encode(), k.encode())


def _sync_resumen():
    out = {}
    for n in PORTAL_SYNC_NOMBRES:
        d = _portal_live(n) or {}
        lista = d.get(_SYNC_LISTA[n])
        if isinstance(lista, dict) and n == 'inventario.json':
            lista = [x for g in lista.values() for x in g]
        out[n] = {'actualizado': d.get('actualizado') or d.get('generado_at') or '', 'n': len(lista or [])}
    return out


@app.post('/admin/portal-sync')
def portal_sync():
    if not os.environ.get('PORTAL_SYNC_KEY'):
        return jsonify({'error': 'sync no configurado'}), 503
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    body = request.get_json(silent=True) or {}
    guardados = {}
    for n in PORTAL_SYNC_NOMBRES:
        d = body.get(n)
        if d is None:
            continue
        key = _SYNC_LISTA[n]
        tipo = dict if key in ('grupos', 'por_asesor') else list
        if not isinstance(d, dict) or not isinstance(d.get(key), tipo):
            return jsonify({'error': f'formato inválido: {n}'}), 400
        prev = _portal_live(n) or portal_lib._load(n, {}) or {}

        def _cuenta(x):
            v = (x or {}).get(key) or ([] if tipo is list else {})
            return sum(len(g) for g in v.values()) if key == 'grupos' else len(v)
        n_new, n_prev = _cuenta(d), _cuenta(prev)
        # Defensa: no aceptar listas vacías o que caigan a menos de la mitad de golpe.
        if key in ('clientes', 'grupos', 'items') and (not n_new or (n_prev and n_new < n_prev // 2)):
            return jsonify({'error': f'{n}: {n_new} filas contra {n_prev}; rechazado'}), 409
        act = d.get('actualizado') or d.get('generado_at') or datetime.now(timezone.utc).isoformat()
        if IS_PG:
            q("""INSERT INTO portal_datos (nombre, datos, actualizado) VALUES (%s, %s, %s)
                 ON CONFLICT (nombre) DO UPDATE SET datos = EXCLUDED.datos, actualizado = EXCLUDED.actualizado""", (n, d, act))
        else:
            q('INSERT OR REPLACE INTO portal_datos (nombre, datos, actualizado) VALUES (%s, %s, %s)', (n, d, act))
        guardados[n] = n_new
    _live_cache['t'] = 0.0
    res_push = _push_revisar() if 'clientes_asignados.json' in guardados else None
    return jsonify({'ok': True, 'guardados': guardados, 'estado': _sync_resumen(), 'push': res_push})



@app.get('/admin/usuarios-inactivos')
def usuarios_inactivos_listar():
    """Lista quién está marcado como Usuario inactivo. Solo lectura. Llave de sincronización."""
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    return jsonify({'usuarios': usuarios_inactivos.listar(q)})


@app.post('/admin/usuarios-inactivos')
def usuarios_inactivos_fijar():
    """Marca o reactiva un usuario. No borra usuarios ni clientes y no envía avisos."""
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    body = request.get_json(silent=True) or {}
    slug = (body.get('user') or body.get('slug') or '').strip().lower()
    if 'inactivo' not in body:
        return jsonify({'error': 'falta inactivo'}), 400
    if not portal_lib.perfil_conocido(slug):
        return jsonify({'error': 'usuario desconocido'}), 404
    ok, err = usuarios_inactivos.fijar(
        q, slug, bool(body.get('inactivo')),
        motivo=(body.get('motivo') or '')[:300],
        por=(body.get('por') or 'admin')[:80],
    )
    if not ok:
        return jsonify({'error': err}), 400
    return jsonify({'ok': True, 'user': slug, 'inactivo': bool(body.get('inactivo')),
                    'usuarios': usuarios_inactivos.listar(q)})


@app.get('/admin/portal-sync')
def portal_sync_estado():
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    _live_cache['t'] = 0.0
    return jsonify(_sync_resumen())


@app.post('/admin/crm-write')
def crm_write_api():
    """Escrituras al CRM propio. Misma llave que el portal-sync. No imprime cargas."""
    if not os.environ.get('PORTAL_SYNC_KEY'):
        return jsonify({'error': 'sync no configurado'}), 503
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    body = request.get_json(silent=True) or {}
    op = body.get('op') or ''
    data = body.get('data') if isinstance(body.get('data'), dict) else {k: v for k, v in body.items() if k != 'op'}
    try:
        import crm_write
        out = crm_write.apply(q, op, data)
        _live_cache['t'] = 0.0
        if (op or '').strip().lower() == 'assignment' and isinstance(out, dict):
            out['push'] = _push_revisar()
        return jsonify(out), (200 if out.get('ok') else 400)
    except Exception:
        log.exception('crm-write op=%s', op)
        return jsonify({'ok': False, 'error': 'crm-write falló'}), 500


# ---------------------------------------------------------------- lecturas del CRM propio (reemplazo de GET a GHL)
# Misma llave que /admin/portal-sync y /admin/crm-write (PORTAL_SYNC_KEY). Solo lectura.
def _crm_read_guard():
    if not os.environ.get('PORTAL_SYNC_KEY'):
        return jsonify({'error': 'sync no configurado'}), 503
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    if not IS_PG:
        return jsonify({'error': 'solo Postgres'}), 503
    return None


def _arg_fecha(nombre):
    v = (request.args.get(nombre) or '').strip()
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.replace('Z', '+00:00')).isoformat()
    except ValueError:
        abort(400)


@app.get('/admin/retenidos')
def admin_retenidos():
    """Estado de solo lectura de los clientes retenidos (visibilidad.py), por asesora. Misma llave que crm-read.

    ?asesoras=miriam,cristina (opcional) y ?detalle=1 (nombres de pendientes y retenidos). No libera ni escribe nada.
    """
    if not os.environ.get('PORTAL_SYNC_KEY'):
        return jsonify({'error': 'sync no configurado'}), 503
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    quiero = {x.strip().lower() for x in (request.args.get('asesoras') or '').split(',') if x.strip()}
    por_slug = {}
    items, _, _ = portal_lib.load_asignados(slugs=quiero) if quiero else portal_lib.load_asignados()
    for c in items:
        slug = (c.get('asesor') or '').strip()
        if slug:
            por_slug.setdefault(slug, []).append(c)
    for slug in quiero:
        por_slug.setdefault(slug, [])
    try:
        res = visibilidad.estado_por_asesora(q, por_slug, detalle=request.args.get('detalle') == '1')
    except Exception:
        log.exception('admin-retenidos')
        return jsonify({'error': 'no se pudo calcular'}), 500
    return jsonify(res)


@app.get('/admin/crm-read/contactos')
def crm_read_contactos():
    err = _crm_read_guard()
    if err:
        return err
    import crm_read
    try:
        lim = int(request.args.get('limite') or crm_read.LIMITE)
    except ValueError:
        abort(400)
    rows = crm_read.contactos(q, _arg_fecha('desde'), _arg_fecha('hasta'), _arg_fecha('actualizados_desde'), lim)
    return jsonify({'contacts': rows, 'n': len(rows), 'fuente': 'crm'})


@app.get('/admin/crm-read/contacto/<cid>')
def crm_read_contacto(cid):
    err = _crm_read_guard()
    if err:
        return err
    import crm_read
    c = crm_read.contacto(q, cid)
    return (jsonify({'contact': c}), 200) if c else (jsonify({'error': 'no encontrado'}), 404)


@app.get('/admin/crm-read/asignaciones')
def crm_read_asignaciones():
    err = _crm_read_guard()
    if err:
        return err
    import crm_read
    desde = _arg_fecha('desde')
    if not desde:
        abort(400)
    rows = crm_read.asignaciones(q, desde, _arg_fecha('hasta'))
    return jsonify({'asignaciones': rows, 'n': len(rows)})


@app.get('/admin/crm-read/wa-nuevos')
def crm_read_wa_nuevos():
    err = _crm_read_guard()
    if err:
        return err
    import crm_read
    desde, hasta = _arg_fecha('desde'), _arg_fecha('hasta')
    if not (desde and hasta):
        abort(400)
    rows = crm_read.wa_nuevos(q, desde, hasta)
    return jsonify({'nuevos': rows, 'n': len(rows)})


# ---------------------------------------------------------------- enlaces de portales desde Inventario
# Llave propia de Inventario (INVENTARIO_LINKS_KEY_SHA256; en Render solo el SHA-256). Solo sirve para
# estas dos rutas: no da acceso al portal, al CRM ni a Mensajes. Sin la variable, las rutas quedan cerradas.
def _links_key_ok():
    given = request.headers.get('X-Inventario-Links-Key', '')
    if _secret_matches(given, 'INVENTARIO_LINKS_KEY', 'INVENTARIO_LINKS_KEY_SHA256'):
        return True
    return bool(os.environ.get('PORTAL_SYNC_KEY')) and _sync_key_ok()  # llave de la caja (superconjunto)


def _links_guard():
    if not (os.environ.get('INVENTARIO_LINKS_KEY') or os.environ.get('INVENTARIO_LINKS_KEY_SHA256')
            or os.environ.get('PORTAL_SYNC_KEY')):
        return jsonify({'error': 'importación de enlaces no configurada'}), 503
    if not _links_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    return None


@app.post('/admin/portal-links/import')
def portal_links_import_api():
    """Cuerpo JSON: {"texto": "código | portal | url ...", "dry_run": true, "verificar": true}.
    Por defecto es simulacro (dry_run=true). Nunca borra; reemplazos quedan en crm_portal_links_log."""
    err = _links_guard()
    if err:
        return err
    body = request.get_json(silent=True) or {}
    texto = body.get('texto')
    if not isinstance(texto, str) or not texto.strip() or len(texto) > 200_000:
        return jsonify({'error': 'texto vacío o demasiado grande'}), 400
    import links_inventario
    _, items, _ = _mercadeo_items({'role': 'admin', 'user': 'inventario'}, alcance='forrent')
    if not items:
        return jsonify({'error': 'inventario vacío; no se importa'}), 409
    fuente = str(body.get('fuente') or 'inventario: lista de Inventario')[:120]
    res = links_inventario.importar(q, items, texto, dry_run=body.get('dry_run', True) is not False,
                                    verificar=body.get('verificar', True) is not False, fuente=fuente)
    return jsonify(res)


@app.get('/admin/portal-links/export')
def portal_links_export_api():
    err = _links_guard()
    if err:
        return err
    import links_inventario
    return jsonify(links_inventario.exportar(q))


def _legal_page(page, title):
    return _panel_headers(render_template('legal.html', page=page, title=title))


@app.get('/privacidad')
def privacidad():
    return _legal_page('privacidad', 'Política de privacidad')


@app.get('/eliminar-datos')
def eliminar_datos():
    return _legal_page('eliminar', 'Eliminar datos')


@app.get('/terminos')
def terminos():
    return _legal_page('terminos', 'Términos de servicio')


@app.get('/instalar')
def instalar():
    """Página pública para que el asesor instale la app en el teléfono (PWA)."""
    return _panel_headers(render_template('instalar.html'))


@app.route('/login', methods=['GET', 'POST'])
def login():
    user = _current_user()
    next_url = _safe_next(request.values.get('next'))
    if user and request.method == 'GET':
        return redirect(next_url)
    error = ''
    usuario = (request.form.get('usuario') or '').strip()
    status = 200
    if request.method == 'POST':
        mins = _login_block_minutes(usuario)
        if mins:
            unidad = 'minuto' if mins == 1 else 'minutos'
            error = f'Demasiados intentos. Intenta de nuevo en {mins} {unidad}.'
            status = 429
            log.info('login rate-limited ip=%s user=%s mins=%s', _client_ip(), usuario.lower(), mins)
        else:
            found = portal_lib.identify_user(usuario, request.form.get('password') or '')
            if not found:
                _record_login_fail(usuario)
                error = 'Usuario o contraseña incorrectos.'
                log.info('login failed ip=%s user=%s', _client_ip(), usuario.lower())
            elif usuarios_inactivos.esta_inactivo(q, found['user']):
                error = usuarios_inactivos.MSG_INACTIVO
                log.info('login blocked inactive user=%s', found['user'])
            else:
                _clear_login_fails(usuario)
                session.clear()
                session.permanent = True
                session['uid'] = found['user']
                session['pwd_rev'] = portal_lib.pwd_rev(found['user'])
                log.info('login ok user=%s', found['user'])
                return redirect(next_url)
    aviso = ''
    if request.method == 'GET':
        aviso = {'1': 'Tu contraseña se actualizó. Ya puedes iniciar sesión.',
                 'creada': 'Tu contraseña quedó creada. Ya puedes iniciar sesión.'}.get(request.args.get('clave') or '', '')
    return _panel_headers(make_response(render_template(
        'login.html', error=error, aviso=aviso, usuario=usuario, next_url=next_url if next_url != '/portal' else ''), status))


@app.route('/logout', methods=['GET', 'POST'])
def logout():
    session.clear()
    resp = _panel_headers(redirect('/login'))
    resp.set_cookie(
        app.config['SESSION_COOKIE_NAME'], '', expires=0, max_age=0,
        httponly=True, secure=bool(app.config.get('SESSION_COOKIE_SECURE')),
        samesite='Lax', path='/',
    )
    return resp


def _exige_admin_real():
    """Solo el administrador autenticado (no la asesora aparente)."""
    real = getattr(g, 'real_user', None) or _real_user()
    if not real:
        return _login_redirect()
    if real.get('role') != 'admin':
        return _forbidden()
    return None


@app.route('/ver-como', methods=['GET', 'POST'])
@require_login
def ver_como():
    denied = _exige_admin_real()
    if denied:
        return denied
    real = g.real_user
    err = ''
    if request.method == 'POST':
        if not portal_lib.csrf_ok(real, request.form.get('csrf')):
            err = 'La sesión expiró. Vuelve a intentar.'
        else:
            target = _perfil_ver_como(request.form.get('asesora') or '')
            if not target:
                err = 'Elige una asesora de la lista.'
            else:
                session['view_as'] = target['user']
                g.view_as = target
                _ver_como_audit('entrar', view_as=target['user'])
                return redirect('/portal')
    return _hdr(render_template(
        'ver_como.html', asesoras=_asesoras_para_ver(), err=err,
        csrf=portal_lib.csrf_token(real)), 400 if err else 200)


@app.route('/volver-a-mi-cuenta', methods=['POST'])
@require_login
def volver_a_mi_cuenta():
    denied = _exige_admin_real()
    if denied:
        session.pop('view_as', None)
        return denied
    real = g.real_user
    if not portal_lib.csrf_ok(real, request.form.get('csrf')):
        return _hdr(Response('La sesión expiró. Vuelve a intentar.\n', 400))
    visto = _view_as_slug()
    session.pop('view_as', None)
    if visto:
        _ver_como_audit('volver', view_as=visto)
    g.view_as = None
    return redirect('/portal')


def _email_reset_de(slug):
    """Correo para restablecer: perfil vivo, luego config / variables ya existentes."""
    slug = (slug or '').strip().lower()
    return passwords.email_de(q, slug, _email_de(slug) if slug else '')


def _buscar_usuario_reset(ident):
    """Localiza un usuario por usuario o correo. None si no existe. No revela el resultado al cliente."""
    ident = (ident or '').strip().lower()
    if not ident or len(ident) > 120:
        return None
    if '@' in ident:
        candidatos = ['jose', 'mercadeo', 'inventario'] + [a['user'] for a in portal_lib.asesores_meta()]
        for slug in candidatos:
            email = _email_reset_de(slug)
            if email and passwords.emails_iguales(email, ident):
                return portal_lib.perfil_conocido(slug)
        return None
    slug = portal_lib.slug_de_login(ident)
    return portal_lib.perfil_conocido(slug) if slug else None


def _usuario_de_entrada(slug):
    """Lo que la persona escribe en «Usuario» (el admin entra con PANEL_USERNAME)."""
    return portal_lib.panel_username() if slug == portal_lib.ADMIN_SLUG else slug


# Hosts que pueden aparecer en un enlace de restablecer (nunca el Host que mande el cliente sin validar).
_HOSTS_ENLACE = {'online.grupoinmobiliarioforrent.com', 'estatus.grupoinmobiliarioforrent.com'}


def _origen_reset():
    origin = passwords.origen_publico_explicito()
    if origin:
        return origin
    host = (request.host or '').split(':')[0].lower()
    render_host = (os.environ.get('RENDER_EXTERNAL_HOSTNAME') or '').strip().lower()
    if host and (host in _HOSTS_ENLACE or (render_host and host == render_host)):
        return 'https://' + host
    render_url = (os.environ.get('RENDER_EXTERNAL_URL') or '').strip().rstrip('/')
    return render_url or 'https://online.grupoinmobiliarioforrent.com'


def _enviar_enlace(perfil, email, tipo):
    """Emite el token y manda el correo (reset o invitación). El enlace no queda en email_outbox."""
    slug = perfil['user']
    raw = passwords.emitir_token(q, slug, _client_ip(), tipo=tipo)
    url = passwords.url_restablecer(raw, _origen_reset())
    nombre = perfil.get('name') or slug
    if tipo == passwords.TIPO_INVITE:
        usuario = _usuario_de_entrada(slug)
        return notif.queue(
            q, now_iso, to_slug=slug, to_addr=email, subject=passwords.asunto_invitacion(),
            body=passwords.cuerpo_invitacion(nombre, usuario, url), html=passwords.html_invitacion(nombre, usuario, url),
            evento='invitacion_password', cuerpo_registro=passwords.cuerpo_registro_invitacion(),
            vence_min=passwords.INVITE_TTL_MIN)
    return notif.queue(
        q, now_iso, to_slug=slug, to_addr=email, subject=passwords.asunto_reset(),
        body=passwords.cuerpo_reset(nombre, url), html=passwords.html_reset(nombre, url),
        evento='reset_password', cuerpo_registro=passwords.cuerpo_registro_reset(),
        vence_min=passwords.RESET_TTL_MIN)


@app.route('/olvide-contrasena', methods=['GET', 'POST'])
def olvide_contrasena():
    if _current_user() and request.method == 'GET':
        return redirect('/cambiar-contrasena')
    ident = (request.form.get('usuario') or '').strip()
    aviso, error, status = '', '', 200
    if request.method == 'POST':
        mins = 0
        wait = passwords.reset_bloqueado(q, _client_ip(), ident)
        if wait > 0:
            mins = max(1, (wait + 59) // 60)
            unidad = 'minuto' if mins == 1 else 'minutos'
            error = f'Demasiados intentos. Intenta de nuevo en {mins} {unidad}.'
            status = 429
            log.info('reset rate-limited ip=%s', _client_ip())
        else:
            passwords.registrar_intento_reset(q, _client_ip(), ident)
            encontrado = _buscar_usuario_reset(ident)
            if encontrado and usuarios_inactivos.esta_inactivo(q, encontrado['user']):
                log.info('reset skipped inactive user=%s', encontrado['user'])
                encontrado = None
            email = _email_reset_de(encontrado['user']) if encontrado else ''
            if encontrado and email:
                _enviar_enlace(encontrado, email, passwords.TIPO_RESET)
                log.info('reset email queued user=%s', encontrado['user'])
            elif encontrado and not email:
                log.info('reset skipped no-email user=%s', encontrado['user'])
            else:
                log.info('reset requested for unknown identifier')
            aviso = passwords.MSG_GENERICO
            ident = ''
    return _panel_headers(make_response(render_template(
        'olvide.html', aviso=aviso, error=error, usuario=ident), status))


@app.route('/restablecer', methods=['GET', 'POST'])
def restablecer():
    raw = (request.values.get('token') or '').strip()
    row = passwords.buscar_token(q, raw)
    perfil = portal_lib.perfil_conocido(row['user_slug']) if row else None
    if perfil and usuarios_inactivos.esta_inactivo(q, perfil['user']):
        perfil = None
    if not passwords.token_vigente(row) or not perfil:
        return _panel_headers(make_response(render_template(
            'restablecer.html', invalido=True, invitacion=False, nombre='',
            error=passwords.MSG_ENLACE_INVALIDO, token=''), 400))
    invitacion = (row.get('tipo') or '') == passwords.TIPO_INVITE
    error, status = '', 200
    if request.method == 'POST':
        error = passwords.validar_nueva(request.form.get('password') or '', request.form.get('password2') or '')
        if error:
            status = 400
        elif not passwords.consumir_token(q, row):
            return _panel_headers(make_response(render_template(
                'restablecer.html', invalido=True, invitacion=False, nombre='',
                error=passwords.MSG_ENLACE_INVALIDO, token=''), 400))
        else:
            passwords.guardar_password(q, row['user_slug'], request.form.get('password') or '')
            passwords.invalidar_tokens_usuario(q, row['user_slug'])
            session.clear()
            log.info('password %s ok user=%s', 'invite' if invitacion else 'reset', row['user_slug'])
            return redirect('/login?clave=' + ('creada' if invitacion else '1'))
    nombre = (perfil.get('name') or '').split(' ')[0]
    return _panel_headers(make_response(render_template(
        'restablecer.html', invalido=False, invitacion=invitacion, nombre=nombre, error=error, token=raw), status))


@app.route('/cambiar-contrasena', methods=['GET', 'POST'])
@require_login
def cambiar_contrasena():
    if getattr(g, 'view_as', None):
        return _forbidden()  # «Ver como»: nunca se cambia la contraseña de la asesora
    u = g.user
    ok, err = '', ''
    if request.args.get('ok') == '1':
        ok = 'Tu contraseña se actualizó.'
    if request.method == 'POST':
        if not _csrf_ok():
            err = 'La sesión expiró. Vuelve a intentar.'
        else:
            actual = request.form.get('actual') or ''
            if not portal_lib.identify_user(_usuario_de_entrada(u['user']), actual):
                err = 'La contraseña actual no es correcta.'
            else:
                err = passwords.validar_nueva(request.form.get('password') or '', request.form.get('password2') or '')
            if not err:
                rev = passwords.guardar_password(q, u['user'], request.form.get('password') or '')
                session['pwd_rev'] = rev
                log.info('password changed user=%s', u['user'])
                return redirect('/cambiar-contrasena?ok=1')
    return _hdr(render_template(
        'cambiar_contrasena.html', ok=ok, err=err, csrf=portal_lib.csrf_token(u)), 400 if err else 200)


@app.get('/')
@app.get('/portal')
@require_login
def portal():
    # Todos ven la foto completa del equipo y el saludo con su nombre.
    # El resumen, los KPI y las tarjetas siguen en Mis Clientes y Módulos.
    return _panel_headers(render_template('portal.html'))


@app.get('/clientes-propios')
@require_login
def clientes_propios():
    if g.user['role'] not in ('admin', 'lider'):
        return _panel_headers(Response('No tienes acceso a esta sección.\n', 403))
    slugs = portal_lib.visible_slugs(g.user)
    filas = []
    for r in _db_propios(slugs):
        filas.append({
            'asesor_nombre': _nombre_asesor(r['asesor_slug']),
            'nombre': r['nombre'], 'telefono': r['telefono'],
            'busca': _busca(r), 'origen_nota': r.get('origen_nota') or '',
            'status': r['status'],
        })
    return _panel_headers(render_template('propios.html', filas=filas))



@app.get('/mis-asignaciones')
@require_login
def mis_asignaciones():
    """Mis Asignaciones se unió a Mis Clientes (27-nov-2026). Los enlaces viejos siguen sirviendo."""
    qs = request.query_string.decode('utf-8', 'ignore')
    return redirect('/mis-clientes' + (f'?{qs}' if qs else ''))


@app.get('/mis-clientes')
@require_login
def mis_clientes():
    ok = request.args.get('ok')
    flash_ok = 'Cliente guardado.' if ok == '1' else ('Estatus actualizado.' if ok == 'estatus' else _FICHA_OK.get(ok or '', ''))
    return _render_clientes(g.user, flash_ok=flash_ok, flash_err=(request.args.get('err') or '')[:200])


@app.get('/mis-clientes/equipo')
@require_login
def clientes_de_mi_equipo():
    """Clientes de Mi Equipo: nombres de los asesores del equipo real del usuario (líder: su equipo)."""
    equipo = _equipo_de(g.user)
    if not equipo:
        return _forbidden()
    asig_all, _, _ = portal_lib.load_asignados(slugs=[x['user'] for x in equipo])
    filas = []
    for x in equipo:
        s = x['user']
        filas.append({'user': s, 'name': x.get('name') or s,
                      'n_cli': sum(1 for c in asig_all if c.get('asesor') == s) + len(_db_propios([s]))})
    return _panel_headers(render_template('clientes_equipo.html', filas=filas))


@app.get('/mis-clientes/equipo/<slug>')
@require_login
def clientes_de_asesor_equipo(slug):
    """Clientes de un asesor del equipo, en solo lectura (mismo embudo y estatus del Sistema de Clientes)."""
    slug = (slug or '').strip().lower()
    equipo = _equipo_de(g.user) or []
    m = next((x for x in equipo if x['user'] == slug), None)
    if not m:
        return _forbidden()
    return _render_clientes(g.user, de={'user': slug, 'name': m.get('name') or slug})


def _equipo_de(user):
    """Asesoras que este usuario puede supervisar (servidor). Admin: todas; líder: su equipo."""
    if not user or not user.get('role'):
        return None
    if user['role'] == 'admin':
        return [a for a in portal_lib.asesores_meta()]
    if user['role'] == 'lider':
        permitidos = set(portal_lib.visible_slugs(user)) - {user['user']}
        return [a for a in portal_lib.asesores_meta() if a['user'] in permitidos]
    return None


def _filas_captaciones_equipo(user):
    """Miembros del equipo con conteo de captaciones (Propios / Alianza). Vacío si no puede supervisar."""
    equipo = _equipo_de(user) or []
    if not equipo:
        return []
    cap_all = portal_lib.load_captaciones(slugs=[a['user'] for a in equipo])
    filas = []
    for a in equipo:
        s = a['user']
        filas.append({
            'user': s,
            'name': a.get('name') or s,
            'n_prop': sum(1 for x in cap_all if x.get('asesor') == s and x.get('origen') == 'propio'),
            'n_ali': sum(1 for x in cap_all if x.get('asesor') == s and x.get('origen') == 'alianza'),
        })
    return filas


def _puede_ver_captaciones_de(user, slug):
    """Solo el líder (su equipo) o el admin. Nadie ve captaciones de otro equipo."""
    slug = (slug or '').strip().lower()
    if not user or not slug:
        return False
    equipo = _equipo_de(user)
    return bool(equipo and slug in {a['user'] for a in equipo})


@app.get('/mi-equipo')
@require_login
def mi_equipo():
    equipo = _equipo_de(g.user)
    if equipo is None:
        return _panel_headers(Response('No tienes acceso a esta sección.\n', 403))
    asig_all, _, _ = portal_lib.load_asignados(slugs=[a['user'] for a in equipo]) if equipo else ([], '', '')
    cap_all = portal_lib.load_captaciones(slugs=[a['user'] for a in equipo]) if equipo else []
    filas = []
    for a in equipo:
        s = a['user']
        filas.append({
            'user': s, 'name': a.get('name') or s, 'role': a.get('role'),
            'lider': _nombre_asesor(a.get('lider')) if a.get('lider') and a.get('lider') != s else '',
            'n_prop': sum(1 for x in cap_all if x.get('asesor') == s and x.get('origen') == 'propio'),
            'n_ali': sum(1 for x in cap_all if x.get('asesor') == s and x.get('origen') == 'alianza'),
            'n_cli': sum(1 for x in asig_all if x.get('asesor') == s) + len(_db_propios([s])),
        })
    return _panel_headers(render_template('equipo.html', filas=filas))


@app.get('/mi-equipo/<slug>')
@require_login
def mi_equipo_asesora(slug):
    equipo = _equipo_de(g.user)
    slug = (slug or '').strip().lower()
    if equipo is None or slug not in {a['user'] for a in equipo}:
        return _panel_headers(Response('No tienes acceso a esta sección.\n', 403))
    meta = portal_lib.asesor_by_user(slug) or {}
    cap = portal_lib.load_captaciones(slug=slug)
    clientes, cli_fecha = _asesor_clientes({'user': slug}, ocultar=False)  # supervisión: el líder ve todo
    _fichas_clientes(clientes)
    for c in clientes:
        c['editable'] = False
        c['puede_situacion'] = False
    inv = _inventario()
    visitas_r = q('SELECT * FROM asesor_visitas WHERE asesor_slug=%s ORDER BY fecha DESC, id DESC', (slug,), fetch=True) or []
    ofertas_r = q('SELECT * FROM asesor_ofertas WHERE asesor_slug=%s ORDER BY fecha DESC, id DESC', (slug,), fetch=True) or []
    cli_est, _ = _clientes_estatus(slug, ocultar=False)
    return _panel_headers(render_template(
        'equipo_asesora.html', a_name=meta.get('name') or slug, a_slug=slug, pf=_perfil(slug),
        visitas=visitas_r, visitas_estatus=[c for c in cli_est if c['estatus'] == 'Visita agendada'], ofertas=ofertas_r,
        propias=_fichas_publicas([x for x in cap if x.get('origen') == 'propio']),
        alianzas=_fichas_publicas([x for x in cap if x.get('origen') == 'alianza']),
        clientes=clientes, fases=_fases_de(clientes),
        cli_fecha=portal_lib.fmt_fecha_hora(cli_fecha) if cli_fecha else 'fecha no disponible',
        inv_fecha=_fmt_actualizado(inv.get('actualizado') or ''),
    ))


@app.post('/asesor/clientes')
@require_login
def asesor_nuevo_cliente():
    if g.user['role'] == 'admin':
        return _panel_headers(Response('Los clientes propios los registra cada asesor en su portal.\n', 403))
    if not portal_lib.csrf_ok(g.user, request.form.get('csrf')):
        return _render_clientes(g.user, flash_err='La sesión expiró. Vuelve a intentar.')
    datos, errores = portal_lib.validar_cliente(request.form)
    if errores:
        return _render_clientes(g.user, flash_err=' '.join(errores), form=datos)
    now = now_iso()
    try:
        q(
            "INSERT INTO asesor_clientes "
            "(asesor_slug, nombre, telefono, operacion, tipo, zona, presupuesto, origen_nota, status, created_at, updated_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (g.user['user'], datos['nombre'], datos['telefono'], datos['operacion'], datos['tipo'],
             datos['zona'], datos['presupuesto'], datos['origen_nota'], datos['status'], now, now),
        )
    except Exception as e:
        msg = str(e).lower()
        if 'unique' in msg or 'duplicate' in msg:
            return _render_clientes(g.user, flash_err='Ya tienes un cliente con ese teléfono.', form=datos)
        log.error('No se pudo guardar cliente propio: %s', type(e).__name__)
        return _render_clientes(g.user, flash_err='No se pudo guardar. Inténtalo de nuevo.', form=datos)
    try:
        rows = q('SELECT id FROM asesor_clientes WHERE asesor_slug=%s AND telefono=%s ORDER BY id DESC LIMIT 1',
                 (g.user['user'], datos['telefono']), fetch=True) or []
        import crm_write
        crm_write.upsert_propio(q, {
            'propio_id': rows[0]['id'] if rows else None,
            'name': datos['nombre'], 'phone': datos['telefono'], 'asesor_slug': g.user['user'],
            'operacion': datos['operacion'], 'estatus': datos['status'], 'estado': datos['status'],
            'origen': 'Propio', 'source_kind': 'asesor',
        })
        _live_cache['t'] = 0.0
    except Exception:
        log.exception('crm propio')
    return redirect('/mis-clientes?ok=1')


@app.post('/asesor/clientes/<int:cid>/estatus')
@require_login
def asesor_estatus_cliente(cid):
    if not portal_lib.csrf_ok(g.user, request.form.get('csrf')):
        return _render_clientes(g.user, flash_err='La sesión expiró. Vuelve a intentar.')
    status = (request.form.get('status') or '').strip()
    if status not in portal_lib.ESTATUS_OPCIONES:
        return _render_clientes(g.user, flash_err='El estatus no es válido.')
    rows = q('SELECT id, asesor_slug FROM asesor_clientes WHERE id=%s', (cid,), fetch=True) or []
    if not rows:
        return _render_clientes(g.user, flash_err='No encontramos ese cliente.')
    if not portal_lib.can_edit_propio(g.user, rows[0]['asesor_slug']):
        return _panel_headers(Response('No puedes editar este cliente.\n', 403))
    if not _idem_claim(g.user['user'], f'estatus:{cid}'):
        return redirect('/mis-clientes?ok=estatus')
    try:
        q('UPDATE asesor_clientes SET status=%s, updated_at=%s WHERE id=%s', (status, now_iso(), cid))
    except Exception:
        _idem_release()
        raise
    try:
        import crm_write
        crm_write.update_propio_status(q, cid, status)
        _live_cache['t'] = 0.0
    except Exception:
        log.exception('crm propio status')
    return redirect('/mis-clientes?ok=estatus')


_FICHA_OK = {
    'situacion': 'Situación actualizada. Quedó como una entrada nueva en el historial.',
    'situacion_prueba': 'Situación actualizada en la copia de prueba (no se envió al Sistema de Clientes).',
}


def _ficha_redirect(volver, cid, *, err=''):
    url = _volver_ficha(volver, cid)
    if err:
        url += '&err=' + quote(err, safe='')
    return redirect(url)


@app.post('/asesor/asignados/<cid>/situacion')
@require_login
def asesor_situacion_asignado(cid):
    """Actualiza la Situación de un cliente asignado con el modelo del Sistema de Clientes.

    Producción: la entrada va al Sistema de Clientes (misma fuente del seguimiento) y se refleja aquí.
    Prueba (sin CLIENTES_ESTATUS_WRITE=1): solo en la base de prueba; la próxima sincronización
    vuelve al valor real del Sistema.
    En «ver como», la entrada queda a nombre del admin real.
    """
    cid = (cid or '').strip()[:80]
    f = request.form
    volver = (f.get('volver') or '').strip()
    if not portal_lib.csrf_ok(g.user, f.get('csrf')):
        return _ficha_redirect(volver, cid, err='La sesión expiró. Vuelve a intentar.')
    c = _cliente_visible(g.user, cid)
    if not c:
        return _panel_headers(Response('No puedes actualizar este cliente.\n', 403))
    d = {k: (f.get(k) or '').strip() for k in ('estado', 'situacion', 'fecha', 'motivo', 'comentario')}
    if d['situacion'] in estatus_modelo.SOLO_EN_SISTEMA:
        return _ficha_redirect(volver, cid, err='«Reserva firmada» se registra en el Sistema de Clientes, porque pide el documento.')
    err = estatus_modelo.validar(d)
    if err:
        return _ficha_redirect(volver, cid, err=err)
    if not _idem_claim(g.user['user'], f'situacion:{cid}'):
        return redirect(_volver_ficha(volver, cid, _tile_de_cliente(g.user, cid)) + '&ok=situacion')
    real = getattr(g, 'real_user', None) or g.user
    viendo = getattr(g, 'view_as', None)
    autor = real if viendo else g.user
    at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    rec = estatus_modelo.registro(d, asesor=_nombre_asesor(autor['user']) or autor['user'], at=at)
    rec['via'] = 'For Rent Online' + (f' (viendo como {_nombre_asesor(viendo["user"])})' if viendo else '')
    if viendo:
        rec['por'] = real['user']
    enviado = False
    if clientes_sync.escritura_habilitada():
        try:
            enviado = clientes_sync.enviar_respuesta(q, cid, rec)
        except Exception as e:
            _idem_release()
            log.warning('situacion: no se pudo enviar al Sistema de Clientes (%s)', type(e).__name__)
            return _ficha_redirect(volver, cid, err='No se pudo guardar en el Sistema de Clientes. Inténtalo de nuevo.')
    try:
        clientes_sync.aplicar_local(q, IS_PG, cid, rec)
    except Exception:
        log.exception('situacion: aplicar local')
    try:
        import crm_write
        crm_write.upsert_phase(q, {'ghl_id': cid, 'payload': rec, 'source': 'online'})
    except Exception:
        pass
    _live_cache['t'] = 0.0
    log.info('situacion actualizada cliente=%s por=%s enviado=%s', cid, autor['user'], enviado)
    tile = _tile_de_cliente(g.user, cid)
    return redirect(_volver_ficha(volver, cid, tile) + ('&ok=situacion' if enviado else '&ok=situacion_prueba'))



@app.get('/inventario')
@require_login
def inventario():
    """Inmuebles (estilo Wasi): solo lectura para todos los roles (autorizado por José). Sin la red, como antes."""
    data, fichas = _inmuebles_fichas(g.user)
    filas, lista, orden = inmuebles.filtrar(fichas, request.args, mias=_inmuebles_mias(g.user))
    grupos = data.get('grupos') or {}
    return _panel_headers(render_template(
        'inventario.html',
        actualizado=_fmt_actualizado(data.get('actualizado') or ''),
        filas=filas, total=len(fichas), lista=lista, orden=orden, args=request.args,
        listas=inmuebles.LISTAS, ordenes=inmuebles.ORDENES, opts=inmuebles.opciones(fichas),
        n_propio=len(grupos.get('propio') or []), n_alianza=len(grupos.get('alianza') or []),
        n_activos=_inmuebles_n_filtros(request.args),
        con_coord=sum(1 for f in fichas if f.get('lat')),
        ver_encargado=g.user['role'] in ROLES_VER_ENCARGADO,
        compartir_textos=[inmuebles.compartir_texto(f) for f in filas],
    ))


def _vr_ficha_db(slug):
    """Ficha pública guardada en la base (creada o editada desde Venezuela Renace), o None."""
    if not slug or len(slug) > 120 or not inmueble_publico_lib.SLUG_RE.match(slug):
        return None
    try:
        return vr_store.ficha_db(q, slug)
    except Exception:
        return None


def _vr_puede_editar():
    """Agregar, editar y archivar en Venezuela Renace: solo admin (Presidencia) e Inventario."""
    return g.user.get('role') in ('admin', 'inventario')


def _vr_items(archivados=False):
    try:
        return vr_store.con_fotos(q, vr_store.listar(q, archivados=archivados)), vr_store.fichas_db_todas(q)
    except Exception:
        log.exception('venezuela renace: base no disponible, se usa el JSON del repo')
        return (None if not archivados else []), {}


@app.get('/inventario/venezuela-renace')
@require_login
def inventario_venezuela_renace():
    """Submenú Inventario › Venezuela Renace. Datos en la base de la app. Edición solo admin e Inventario."""
    items, fichas = _vr_items()
    archivados = _vr_items(archivados=True)[0] if _vr_puede_editar() else []
    return _panel_headers(render_template(
        'venezuela_renace.html', d=venezuela_renace.cargar(items, fichas),
        archivados=venezuela_renace.cargar(archivados, fichas)['filas'] if archivados else [],
        ver_captador=g.user['role'] in ROLES_VER_ENCARGADO, puede_editar=_vr_puede_editar(),
        csrf=portal_lib.csrf_token(g.user) if _vr_puede_editar() else '',
        ok=request.args.get('ok') or '', err=request.args.get('err') or ''))


def _vr_guard():
    if not _vr_puede_editar():
        return _panel_headers(Response('Solo Presidencia e Inventario pueden modificar Venezuela Renace.\n', 403))
    return None


def _vr_csrf_ok():
    return portal_lib.csrf_ok(g.user, request.form.get('csrf') or request.headers.get('X-CSRF-Token'))


def _vr_volver(ok='', err=''):
    qs = ('?ok=' + quote(ok)) if ok else (('?err=' + quote(err)) if err else '')
    return redirect('/inventario/venezuela-renace' + qs)


def _vr_fotos_del_form(iid):
    """Sube archivos y descarga URLs pegadas. Devuelve lista de avisos."""
    avisos = []
    for fs in request.files.getlist('fotos'):
        if not fs or not fs.filename:
            continue
        _, err = vr_store.agregar_foto(q, iid, fs.read(vr_store.FOTO_MAX_BYTES + 1), g.user['user'], 'subida')
        if err:
            avisos.append(f'{fs.filename}: {err}')
    for u in vr_store.urls_de_texto(request.form.get('fotos_urls')):
        data, err = vr_store.descargar_url(u)
        if not err:
            _, err = vr_store.agregar_foto(q, iid, data, g.user['user'], 'url')
        if err:
            avisos.append(err)
    return avisos


def _vr_form_render(item=None, f=None, err='', status=200):
    fotos = vr_store.fotos(q, item['id']) if item else []
    return _panel_headers(render_template(
        'venezuela_renace_form.html', it=item, f=f or (item or {}), fotos=fotos, err=err,
        csrf=portal_lib.csrf_token(g.user), ver_captador=True)), status


@app.route('/inventario/venezuela-renace/nuevo', methods=['GET', 'POST'], endpoint='vr_nuevo')
@require_login
def vr_nuevo():
    r = _vr_guard()
    if r:
        return r
    if request.method == 'GET':
        return _vr_form_render()
    if not _vr_csrf_ok():
        return _vr_form_render(f=request.form, err='La sesión expiró. Recarga la página.', status=400)
    d, errs = vr_store.limpiar_form(request.form)
    if not errs and vr_store.por_codigo(q, d['codigo']):
        errs.append(f"Ya existe un inmueble con el código {d['codigo']} (puede estar archivado: revísalo en Archivados).")
    if errs:
        return _vr_form_render(f=request.form, err=' '.join(errs), status=400)
    iid = vr_store.crear(q, d, g.user['user'])
    avisos = _vr_fotos_del_form(iid)
    msg = 'Inmueble agregado.'
    if request.form.get('ficha_publica'):
        _, m = vr_store.sincronizar_ficha(q, iid, g.user['user'])
        msg += ' ' + m
    if avisos:
        return _vr_volver(err=msg + ' Fotos: ' + ' · '.join(avisos))
    return _vr_volver(ok=msg)


@app.route('/inventario/venezuela-renace/<int:iid>/editar', methods=['GET', 'POST'], endpoint='vr_editar')
@require_login
def vr_editar(iid):
    r = _vr_guard()
    if r:
        return r
    it = vr_store.uno(q, iid)
    if not it:
        abort(404)
    if request.method == 'GET':
        return _vr_form_render(it)
    if not _vr_csrf_ok():
        return _vr_form_render(it, f=request.form, err='La sesión expiró. Recarga la página.', status=400)
    d, errs = vr_store.limpiar_form(request.form)
    if not errs and any(int(x['id']) != iid for x in vr_store.por_codigo(q, d['codigo'])):
        errs.append(f"Ya existe otro inmueble con el código {d['codigo']}.")
    if errs:
        return _vr_form_render(it, f=request.form, err=' '.join(errs), status=400)
    antes = dict(it)
    vr_store.actualizar(q, iid, d, g.user['user'])
    avisos = _vr_fotos_del_form(iid)
    for fid in request.form.getlist('quitar_foto'):
        if fid.isdigit():
            vr_store.quitar_foto(q, iid, int(fid), g.user['user'])
    msg = 'Cambios guardados.'
    if request.form.get('ficha_publica'):
        _, m = vr_store.sincronizar_ficha(q, iid, g.user['user'], antes=antes)
        msg += ' ' + m
    if avisos:
        return _vr_volver(err=msg + ' Fotos: ' + ' · '.join(avisos))
    return _vr_volver(ok=msg)


@app.route('/inventario/venezuela-renace/<int:iid>/archivar', methods=['GET', 'POST'], endpoint='vr_archivar')
@require_login
def vr_archivar(iid):
    r = _vr_guard()
    if r:
        return r
    it = vr_store.uno(q, iid)
    if not it:
        abort(404)
    if request.method == 'GET':
        return _panel_headers(render_template('venezuela_renace_archivar.html', it=it, csrf=portal_lib.csrf_token(g.user)))
    if not _vr_csrf_ok():
        return _vr_volver(err='La sesión expiró. Recarga la página.')
    vr_store.archivar(q, iid, g.user['user'])
    return _vr_volver(ok=f"Inmueble {it['codigo']} archivado. Puedes restaurarlo desde «Archivados».")


@app.post('/inventario/venezuela-renace/<int:iid>/restaurar', endpoint='vr_restaurar')
@require_login
def vr_restaurar(iid):
    r = _vr_guard()
    if r:
        return r
    it = vr_store.uno(q, iid)
    if not it:
        abort(404)
    if not _vr_csrf_ok():
        return _vr_volver(err='La sesión expiró. Recarga la página.')
    vr_store.restaurar(q, iid, g.user['user'])
    return _vr_volver(ok=f"Inmueble {it['codigo']} restaurado.")




# ---------------------------------------------------------------- Inventario › Construcción de alianzas
# Asignaciones de ASESORES EXTERNOS (colegas individuales) a nuestras asesoras. Cuenta aparte de clientes:
# tabla propia alianza_asignaciones (alianzas_asignaciones.py). José, 20-dic-2026.
CA_URL = '/inventario/construccion-alianzas'
CA_ROLES_VER = ('admin', 'lider', 'asesor')


def _ca_admin():
    """Admin = Presidencia (José y Luz) en su propia sesión. En «Ver como asesora» g.user es la asesora."""
    return g.user.get('role') == 'admin'


def _ca_guard_ver():
    if g.user.get('role') not in CA_ROLES_VER:
        return _panel_headers(Response('No tienes acceso a esta sección.\n', 403))
    return None


def _ca_asesoras():
    """Asesoras de For Rent que pueden recibir oportunidades de alianza: activas, rol asesor/líder y Luz."""
    out = []
    for a in portal_lib.asesores_meta():
        role = a.get('role') or 'asesor'
        if not (role in ('asesor', 'lider') or a.get('user') == 'luz'):
            continue
        if usuarios_inactivos.esta_inactivo(q, a.get('user')):
            continue
        out.append({'user': a['user'], 'name': alianzas_asignaciones.NOMBRES_CORTOS.get(a['user']) or a.get('name') or a['user']})
    orden = alianzas_asignaciones.ORDEN_ASESORAS
    out.sort(key=lambda a: (orden.index(a['user']) if a['user'] in orden else len(orden), _norm_nombre(a['name'])))
    return out


def _norm_nombre(s):
    import unicodedata as _u
    return _u.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode().lower()


def _ca_nombre_asesora(slug, asesoras=None):
    for a in (asesoras if asesoras is not None else _ca_asesoras()):
        if a['user'] == slug:
            return a['name']
    meta = portal_lib.asesor_by_user(slug) or {}
    return alianzas_asignaciones.NOMBRES_CORTOS.get(slug) or meta.get('name') or slug


def _ca_fecha(iso):
    dt = _parse_caracas(iso)
    if not dt:
        return ''
    return f'{dt.day} {MESES_CORTOS[dt.month - 1]} {dt.year}'


def _ca_fila(f, asesoras):
    f = dict(f)
    f['estatus_label'] = alianzas_asignaciones.ESTATUS_LABEL.get(f.get('estatus'), f.get('estatus'))
    f['asesora_nombre'] = _ca_nombre_asesora(f.get('asesora_slug'), asesoras)
    f['fecha'] = _ca_fecha(f.get('asignado_at'))
    wa = alianzas_asignaciones.wa_numero(f.get('telefono'))
    f['wa'] = ('https://wa.me/' + wa) if wa else ''
    f['pendiente'] = f.get('estatus') in alianzas_asignaciones.PENDIENTES
    f['permiso_label'] = {'si': 'Sí', 'no': 'No'}.get(f.get('permiso_ml') or '', 'Sin definir')
    return f


def _ca_quien():
    """Quién hace el cambio para la bitácora: el admin real si está en «ver como», si no el usuario."""
    real = getattr(g, 'real_user', None)
    if getattr(g, 'view_as', None) and real:
        return f"{real['user']} (como {g.user['user']})"
    return g.user['user']


def _ca_volver(ok='', err='', extra=''):
    qs = ('?ok=' + quote(ok)) if ok else (('?err=' + quote(err)) if err else '')
    if extra:
        qs += ('&' if qs else '?') + extra
    return redirect(CA_URL + qs)


def _ca_csrf_ok():
    return portal_lib.csrf_ok(g.user, request.form.get('csrf') or request.headers.get('X-CSRF-Token'))


def _ca_puede_tocar(it):
    return bool(it) and (_ca_admin() or it.get('asesora_slug') == g.user['user'])


@app.get(CA_URL, endpoint='inventario_construccion_alianzas')
@require_login
def inventario_construccion_alianzas():
    """Submenú Inventario › Construcción de alianzas. Admin: todas. Asesora (o «ver como»): solo las suyas."""
    r = _ca_guard_ver()
    if r:
        return r
    admin = _ca_admin()
    asesoras = _ca_asesoras()
    f_asesora = (request.args.get('asesora') or '').strip().lower() if admin else ''
    f_estatus = alianzas_asignaciones.normalizar_estatus(request.args.get('estatus') or '')
    base = alianzas_asignaciones.listar(q, asesora=None if admin else g.user['user'])
    cont = alianzas_asignaciones.contadores(base)
    por_asesora = []
    if admin:
        grupos = {}
        for f in base:
            grupos.setdefault(f['asesora_slug'], []).append(f)
        claves = [a['user'] for a in asesoras] + [k for k in grupos if k not in {a['user'] for a in asesoras}]
        for k in claves:
            c = alianzas_asignaciones.contadores(grupos.get(k, []))
            por_asesora.append({'user': k, 'name': _ca_nombre_asesora(k, asesoras), **c})
    filas = [f for f in base if (not f_asesora or f['asesora_slug'] == f_asesora) and (not f_estatus or f['estatus'] == f_estatus)]
    # Pendientes por construir primero, luego concretadas y descartadas.
    orden_e = {'pendiente_contacto': 0, 'contactado': 1, 'en_conversacion': 2, 'alianza_concretada': 3, 'descartado': 4}
    filas.sort(key=lambda f: orden_e.get(f.get('estatus'), 9))
    archivadas = alianzas_asignaciones.listar(q, archivados=True) if admin else []
    return _panel_headers(render_template(
        'construccion_alianzas.html', admin=admin, asesoras=asesoras,
        filas=[_ca_fila(f, asesoras) for f in filas], cont=cont, por_asesora=por_asesora,
        archivadas=[_ca_fila(f, asesoras) for f in archivadas],
        estatus=alianzas_asignaciones.ESTATUS, f_asesora=f_asesora, f_estatus=f_estatus,
        csrf=portal_lib.csrf_token(g.user), ok=request.args.get('ok') or '', err=request.args.get('err') or '',
        ver_como=bool(getattr(g, 'view_as', None))))


def _ca_form_render(it=None, f=None, err='', status=200):
    asesoras = _ca_asesoras()
    return _panel_headers(render_template(
        'construccion_alianzas_form.html', it=it, f=f if f is not None else (it or {}), asesoras=asesoras,
        estatus=alianzas_asignaciones.ESTATUS, csrf=portal_lib.csrf_token(g.user), err=err)), status


@app.route(CA_URL + '/nueva', methods=['GET', 'POST'], endpoint='ca_nueva')
@require_login
def ca_nueva():
    r = _ca_guard_ver()
    if r:
        return r
    if not _ca_admin():
        return _panel_headers(Response('Solo Presidencia puede asignar oportunidades de alianza.\n', 403))
    if request.method == 'GET':
        return _ca_form_render(f={'estatus': 'pendiente_contacto', 'asesora_slug': request.args.get('asesora') or ''})
    if not _ca_csrf_ok():
        return _ca_form_render(f=request.form, err='La sesión expiró. Recarga la página.', status=400)
    d, errs = alianzas_asignaciones.limpiar(request.form, alianzas_asignaciones.CAMPOS_ADMIN, _ca_asesoras(), parcial=False)
    if errs:
        return _ca_form_render(f=request.form, err=' '.join(errs), status=400)
    aid = alianzas_asignaciones.crear(q, d, _ca_quien(), origen='portal')
    return _ca_volver(ok=f"Oportunidad de alianza «{d['nombre']}» asignada a {_ca_nombre_asesora(d['asesora_slug'])}.")


@app.route(CA_URL + '/<int:aid>/editar', methods=['GET', 'POST'], endpoint='ca_editar')
@require_login
def ca_editar(aid):
    r = _ca_guard_ver()
    if r:
        return r
    if not _ca_admin():
        return _panel_headers(Response('Solo Presidencia puede editar todos los datos.\n', 403))
    it = alianzas_asignaciones.uno(q, aid)
    if not it:
        abort(404)
    if request.method == 'GET':
        return _ca_form_render(it=it)
    if not _ca_csrf_ok():
        return _ca_form_render(it=it, f=request.form, err='La sesión expiró. Recarga la página.', status=400)
    d, errs = alianzas_asignaciones.limpiar(request.form, alianzas_asignaciones.CAMPOS_ADMIN, _ca_asesoras(), parcial=False)
    if errs:
        return _ca_form_render(it=it, f=request.form, err=' '.join(errs), status=400)
    alianzas_asignaciones.actualizar(q, aid, d, _ca_quien())
    return _ca_volver(ok='Cambios guardados.')


@app.post(CA_URL + '/<int:aid>/seguimiento', endpoint='ca_seguimiento')
@require_login
def ca_seguimiento(aid):
    """La asesora (o admin) actualiza estatus, notas, permiso ML e inmuebles sumados."""
    r = _ca_guard_ver()
    if r:
        return r
    it = alianzas_asignaciones.uno(q, aid)
    if not it or int(it.get('archivado') or 0):
        abort(404)
    if not _ca_puede_tocar(it):
        return _panel_headers(Response('Esta asignación es de otra asesora.\n', 403))
    if not _ca_csrf_ok():
        return _ca_volver(err='La sesión expiró. Recarga la página.')
    d, errs = alianzas_asignaciones.limpiar(request.form, alianzas_asignaciones.CAMPOS_ASESORA)
    if errs:
        return _ca_volver(err=' '.join(errs))
    alianzas_asignaciones.actualizar(q, aid, d, _ca_quien())
    return _ca_volver(ok=f"Seguimiento de «{it['nombre']}» guardado.")


@app.route(CA_URL + '/<int:aid>/archivar', methods=['GET', 'POST'], endpoint='ca_archivar')
@require_login
def ca_archivar(aid):
    r = _ca_guard_ver()
    if r:
        return r
    if not _ca_admin():
        return _panel_headers(Response('Solo Presidencia puede archivar.\n', 403))
    it = alianzas_asignaciones.uno(q, aid)
    if not it:
        abort(404)
    if request.method == 'GET':
        return _panel_headers(render_template('construccion_alianzas_archivar.html', it=_ca_fila(it, _ca_asesoras()),
                                              csrf=portal_lib.csrf_token(g.user)))
    if not _ca_csrf_ok():
        return _ca_volver(err='La sesión expiró. Recarga la página.')
    if request.form.get('eliminar') == '1':
        alianzas_asignaciones.eliminar(q, aid, _ca_quien())
        return _ca_volver(ok=f"Asignación «{it['nombre']}» eliminada.")
    alianzas_asignaciones.archivar(q, aid, _ca_quien())
    return _ca_volver(ok=f"Asignación «{it['nombre']}» archivada. Puedes restaurarla desde «Archivadas».")


@app.post(CA_URL + '/<int:aid>/restaurar', endpoint='ca_restaurar')
@require_login
def ca_restaurar(aid):
    r = _ca_guard_ver()
    if r:
        return r
    if not _ca_admin():
        return _panel_headers(Response('Solo Presidencia puede restaurar.\n', 403))
    it = alianzas_asignaciones.uno(q, aid)
    if not it:
        abort(404)
    if not _ca_csrf_ok():
        return _ca_volver(err='La sesión expiró. Recarga la página.')
    alianzas_asignaciones.restaurar(q, aid, _ca_quien())
    return _ca_volver(ok=f"Asignación «{it['nombre']}» restaurada.")


# ---- API (Mónica / bots): llave X-Portal-Sync-Key (PORTAL_SYNC_KEY, la de la caja) o sesión de Presidencia.
def _ca_api_auth():
    """Devuelve (quien, es_admin, respuesta_error)."""
    if request.headers.get('X-Portal-Sync-Key'):
        if not os.environ.get('PORTAL_SYNC_KEY'):
            return None, False, (jsonify({'error': 'sync deshabilitado'}), 503)
        if not _sync_key_ok():
            return None, False, (jsonify({'error': 'no autorizado'}), 401)
        return 'bot', True, None
    user = _current_user()
    if not user:
        return None, False, (jsonify({'error': 'auth'}), 401)
    g.user = user
    if user.get('role') not in CA_ROLES_VER:
        return None, False, (jsonify({'error': 'sin acceso'}), 403)
    return _ca_quien(), _ca_admin(), None


def _ca_api_json(it, asesoras):
    f = _ca_fila(it, asesoras)
    keys = ('id', 'nombre', 'telefono', 'correo', 'inmobiliaria', 'cartera', 'palabreo', 'asesora_slug', 'asesora_nombre',
            'asignado_at', 'fecha', 'estatus', 'estatus_label', 'notas', 'permiso_ml', 'inmuebles_sumados', 'archivado',
            'origen', 'wa', 'updated_at', 'updated_por')
    return {k: f.get(k) for k in keys}


def _ca_api_datos():
    if request.is_json:
        d = request.get_json(silent=True)
        return d if isinstance(d, dict) else {}
    return request.form.to_dict()


def _ca_api_csrf_sesion_ok():
    """Con sesión, las escrituras piden CSRF; con la llave de la caja no hace falta."""
    if request.headers.get('X-Portal-Sync-Key'):
        return True
    d = _ca_api_datos()
    return portal_lib.csrf_ok(g.user, d.get('csrf') or request.headers.get('X-CSRF-Token'))


@app.route('/api/alianza-asignaciones', methods=['GET', 'POST'], endpoint='api_alianza_asignaciones')
def api_alianza_asignaciones():
    quien, admin, err = _ca_api_auth()
    if err:
        return err
    asesoras = _ca_asesoras()
    if request.method == 'GET':
        est = alianzas_asignaciones.normalizar_estatus(request.args.get('estatus') or '')
        archiv = (request.args.get('archivadas') or '') in ('1', 'si', 'true') and admin
        if admin:
            ase = (request.args.get('asesora') or '').strip()
            ase = alianzas_asignaciones.resolver_asesora(ase, asesoras) or ase.lower() if ase else None
        else:
            ase = g.user['user']
        filas = alianzas_asignaciones.listar(q, asesora=ase, estatus=est or None, archivados=archiv)
        base = alianzas_asignaciones.listar(q, asesora=ase, archivados=archiv)
        return _panel_headers(jsonify({'ok': True, 'admin': admin, 'asignaciones': [_ca_api_json(f, asesoras) for f in filas],
                                       'contadores': alianzas_asignaciones.contadores(base),
                                       'estatus': [{'clave': k, 'etiqueta': v} for k, v in alianzas_asignaciones.ESTATUS]}))
    if not admin:
        return jsonify({'error': 'solo Presidencia o la llave de la caja pueden asignar'}), 403
    if not _ca_api_csrf_sesion_ok():
        return jsonify({'error': 'csrf'}), 400
    datos = dict(_ca_api_datos())
    if 'asesora' in datos and 'asesora_slug' not in datos:
        datos['asesora_slug'] = datos['asesora']
    d, errs = alianzas_asignaciones.limpiar(datos, alianzas_asignaciones.CAMPOS_ADMIN, asesoras, parcial=False)
    if errs:
        return jsonify({'error': ' '.join(errs)}), 400
    aid = alianzas_asignaciones.crear(q, d, quien, origen='api' if quien == 'bot' else 'portal')
    return jsonify({'ok': True, 'asignacion': _ca_api_json(alianzas_asignaciones.uno(q, aid), asesoras)}), 201


@app.route('/api/alianza-asignaciones/<int:aid>', methods=['GET', 'POST', 'PATCH', 'DELETE'], endpoint='api_alianza_asignacion')
def api_alianza_asignacion(aid):
    quien, admin, err = _ca_api_auth()
    if err:
        return err
    asesoras = _ca_asesoras()
    it = alianzas_asignaciones.uno(q, aid)
    if not it or (not admin and it.get('asesora_slug') != g.user['user']):
        return jsonify({'error': 'no encontrada'}), 404
    if request.method == 'GET':
        return jsonify({'ok': True, 'asignacion': _ca_api_json(it, asesoras)})
    if not _ca_api_csrf_sesion_ok():
        return jsonify({'error': 'csrf'}), 400
    if request.method == 'DELETE':
        if not admin:
            return jsonify({'error': 'solo Presidencia'}), 403
        if (request.args.get('definitivo') or '') == '1':
            alianzas_asignaciones.eliminar(q, aid, quien)
            return jsonify({'ok': True, 'eliminada': aid})
        alianzas_asignaciones.archivar(q, aid, quien)
        return jsonify({'ok': True, 'asignacion': _ca_api_json(alianzas_asignaciones.uno(q, aid), asesoras)})
    datos = dict(_ca_api_datos())
    if 'asesora' in datos and 'asesora_slug' not in datos:
        datos['asesora_slug'] = datos['asesora']
    if admin and str(datos.get('archivado', '')) in ('0', 'false', 'False') and int(it.get('archivado') or 0):
        alianzas_asignaciones.restaurar(q, aid, quien)
    if admin and str(datos.get('archivado', '')) in ('1', 'true', 'True'):
        alianzas_asignaciones.archivar(q, aid, quien)
    campos = alianzas_asignaciones.CAMPOS_ADMIN if admin else alianzas_asignaciones.CAMPOS_ASESORA
    if not admin and any(k in datos for k in ('asesora', 'asesora_slug', 'nombre', 'telefono', 'archivado')):
        return jsonify({'error': 'la asesora solo puede actualizar estatus, notas, permiso ML e inmuebles sumados'}), 403
    d, errs = alianzas_asignaciones.limpiar(datos, campos, asesoras)
    if errs:
        return jsonify({'error': ' '.join(errs)}), 400
    it = alianzas_asignaciones.actualizar(q, aid, d, quien)
    return jsonify({'ok': True, 'asignacion': _ca_api_json(alianzas_asignaciones.uno(q, aid), asesoras)})
@app.get('/inmueble-foto/<int:fid>', endpoint='vr_foto_publica')
def vr_foto_publica(fid):
    """Fotos de Venezuela Renace guardadas en la base (las mismas que muestra su ficha pública)."""
    f = vr_store.foto(q, fid)
    if not f:
        abort(404)
    t = request.args.get('t') or ''
    data = f['mini'] if t == 'mini' else (f['og'] if t == 'og' and f.get('og') else f['grande'])
    r = make_response(bytes(data))
    r.headers['Content-Type'] = 'image/jpeg'
    r.headers['Cache-Control'] = 'public, max-age=86400'
    r.headers['X-Content-Type-Options'] = 'nosniff'
    r.headers['X-Robots-Tag'] = 'noindex'
    return r


@app.get('/inventario/ver')
@require_login
def inventario_ver():
    _, fichas = _inmuebles_fichas(g.user)
    k = request.args.get('k') or ''
    f = next((x for x in fichas if x['key'] == k), None)
    if not f and k.startswith('c:'):
        nuevo = ((_inventario().get('alias_codigos') or {}).get(k[2:]))
        if nuevo:  # enlace viejo al código de Rex de un inmueble que ahora se muestra con su código de Wasi
            return redirect('/inventario/ver?k=' + quote('c:' + nuevo, safe=''))
    if not f:
        return _hdr(render_template('inmueble.html', f=None), 404)
    ctx = _portales_ficha_ctx(g.user, k, f)
    ok_code = request.args.get('ok') or ''
    ok = _MERCADEO_OK.get(ok_code, '')
    portales_err = (request.args.get('portales_err') or '').strip()
    redes_err = (request.args.get('redes_err') or '').strip()
    if portales_err and len(portales_err) > 280:
        portales_err = portales_err[:280]
    if redes_err and len(redes_err) > 280:
        redes_err = redes_err[:280]
    es_red = ok_code in ('red', 'red_quitado', 'red_igual')
    puede_retirar = bool(g.user['role'] != 'admin' and f.get('codigo') and f['codigo'] in
                         {x.get('codigo') for x in portal_lib.load_captaciones(slug=g.user['user'])})
    return _hdr(render_template('inmueble.html', f=f, compartir=inmuebles.compartir_texto(f),
                                ver_encargado=g.user['role'] in ROLES_VER_ENCARGADO,
                                volver=_volver_inv(request.args.get('volver')),
                                back_fallback=_volver_inv(request.args.get('volver')), puede_retirar=puede_retirar,
                                retiro_csrf=portal_lib.csrf_token(g.user) if puede_retirar else '',
                                portales_ok='' if es_red else ok, portales_err=portales_err,
                                redes_ok=ok if es_red else '', redes_err=redes_err, **ctx))


@app.get('/inventario/ver/pdf')
@require_login
def inventario_pdf():
    """Ficha imprimible (A4) con marca For Rent; «Generar PDF» la abre y lanza Imprimir / Guardar como PDF."""
    _, fichas = _inmuebles_fichas(g.user)
    k = request.args.get('k') or ''
    f = next((x for x in fichas if x['key'] == k), None)
    if not f:
        return _hdr(render_template('inmueble.html', f=None), 404)
    return _hdr(render_template('inmueble_pdf.html', f=f, auto=request.args.get('auto') == '1'))


def _volver_inv(v):
    v = v or ''
    if '//' in v or '\\' in v or not v.startswith('/'):
        return '/inventario'
    path = v.split('?', 1)[0]
    if path.startswith('/inventario') or path in ('/mis-captaciones',) or path.startswith('/mis-captaciones/equipo') or path.startswith('/mi-equipo/'):
        return v
    return '/inventario'


def _inmuebles_fichas(user):
    data = _inventario()
    grupos = data.get('grupos') or {}
    items = list(grupos.get('propio') or []) + list(grupos.get('alianza') or [])
    encargado_de = {}
    if user['role'] in ROLES_VER_ENCARGADO:
        for c in portal_lib.load_captaciones():
            encargado_de.setdefault(portales.key_de(c), c.get('asesor') or '')
    out = []
    for it, fp in zip(items, _fichas_publicas(items, data)):
        slug = encargado_de.get(portales.key_de(it)) or ''
        f = inmuebles.ficha(it, fp, encargado=_nombre_asesor(slug) if slug else '')
        f['encargado_rol'] = ('Asesora captadora' if _es_mujer(slug) else 'Asesor captador') if slug else 'Captador(a)'
        out.append(f)
    return data, out


def _inmuebles_mias(user):
    slugs = set(portal_lib.visible_slugs(user))
    return {portales.key_de(c) for c in portal_lib.load_captaciones() if c.get('asesor') in slugs}


def _inmuebles_n_filtros(args):
    n = sum(len(args.getlist(k)) for k in ('tipo', 'op', 'zona', 'estado'))
    return n + sum(1 for k in ('pmin', 'pmax', 'amin', 'amax', 'hab', 'fotos') if args.get(k))



# ---------------------------------------------------------------- Mercadeo: 10 portales por inmueble
_MERCADEO_VUELTAS = frozenset({'/mercadeo', '/mercadeo/forrent'})


def _portales_ficha_ctx(user, key, ficha=None):
    """Datos de portales y Marketplace para la barra de la ficha (misma lógica que la tarjeta de Mercadeo)."""
    es_admin = user['role'] in ROLES_MERCADEO
    puede_mp = user['role'] == 'admin'
    deriv = _portales_derivados(ficha) if ficha else ()
    try:
        cas = portales.casillas(_links_portales().get(key), deriv)
    except Exception:
        log.exception('inmueble portales')
        cas = portales.casillas(None, deriv)
    mp = None
    mp_hist = []
    try:
        mp = (marketplace.links_por_key(q) or {}).get(key)
        if puede_mp and mp:
            mp_hist = marketplace.historial(q, key)
    except Exception:
        log.exception('inmueble marketplace')
    puede_redes = es_admin  # Presidencia y Mercadeo editan publicaciones en redes
    red_cas, red_hist = redes_inmueble.casillas(None), []
    try:
        red_cas = redes_inmueble.casillas((redes_inmueble.links_por_key(q) or {}).get(key))
        if puede_redes:
            red_hist = redes_inmueble.historial(q, key)
    except Exception:
        log.exception('inmueble redes')
    return {
        'portales_casillas': cas,
        'portales_mp': mp,
        'portales_mp_hist': mp_hist,
        'mp_logo': marketplace.LOGO,
        'es_admin': es_admin,
        'puede_mp': puede_mp,
        'puede_redes': puede_redes,
        'redes_casillas': red_cas,
        'redes_hist': red_hist,
        'portales_lista': portales.PORTALES,
        'portales_vuelta': '/inventario/ver?k=' + quote(key or '', safe=''),
        'csrf': portal_lib.csrf_token(user) if (es_admin or puede_mp) else '',
        'fmt': _fmt_actualizado,
    }


def _destino_portales(default='/inventario'):
    """Tras editar un enlace, volver a la ficha si el formulario lo pidió; si no, a la lista de inmuebles."""
    v = (request.form.get('vuelta') or request.args.get('vuelta') or default or '').strip()
    if '//' in v or '\\' in v or not v.startswith('/'):
        return default
    parts = urlparse(v)
    if parts.scheme or parts.netloc:
        return default
    if parts.path == '/inventario/ver':
        k = (parse_qs(parts.query).get('k') or [''])[0].strip()
        if k and len(k) <= 120:
            return '/inventario/ver?k=' + quote(k, safe='')
        return default
    if v in _MERCADEO_VUELTAS or parts.path == '/inventario':
        return '/inventario'
    return default


def _redir_portales(dest, ok='', err='', err_key='portales_err'):
    sep = '&' if '?' in dest else '?'
    if err:
        return redirect(dest + sep + err_key + '=' + quote(err, safe=''))
    if ok:
        return redirect(dest + sep + 'ok=' + ok)
    return redirect(dest)


def _mercadeo_alcance_defecto(user):
    """El rol mercadeo trabaja el inventario de For Rent; el resto entra a las suyas."""
    return 'forrent' if user['role'] == 'mercadeo' else 'mias'


def _mercadeo_vuelta(default='/mercadeo'):
    v = (request.form.get('vuelta') or request.args.get('vuelta') or default or '').strip()
    return v if v in _MERCADEO_VUELTAS else (default if default in _MERCADEO_VUELTAS else '/mercadeo')


def _mercadeo_ctx(user):
    """Página de origen del formulario y alcance para re-renderizar errores."""
    vuelta = _mercadeo_vuelta()
    alcance = 'forrent' if vuelta == '/mercadeo/forrent' else _mercadeo_alcance_defecto(user)
    return vuelta, alcance


def _mercadeo_items(user, alcance=None):
    """Inmuebles de Mercadeo, filtrados en servidor.

    alcance='mias': solo las captaciones del usuario conectado (él es el captador).
    alcance='forrent': inventario propio y en alianza de la inmobiliaria (Captaciones For Rent).
    Si no se indica, el rol mercadeo ve For Rent y los demás ven las suyas.
    """
    inv = _inventario()
    grupos = inv.get('grupos') or {}
    cap_all = portal_lib.load_captaciones()
    asesor_de = {}
    for c in cap_all:
        asesor_de.setdefault(portales.key_de(c), c.get('asesor') or '')
    if alcance not in ('mias', 'forrent'):
        alcance = _mercadeo_alcance_defecto(user)
    if alcance == 'forrent':
        items = list(grupos.get('propio') or []) + list(grupos.get('alianza') or [])
    else:
        items = [c for c in cap_all if c.get('asesor') == user['user']]
    return inv, items, asesor_de


def _mercadeo_render(user, *, alcance=None, ok='', err='', status=200):
    if alcance not in ('mias', 'forrent'):
        alcance = _mercadeo_alcance_defecto(user)
    inv, items, asesor_de = _mercadeo_items(user, alcance=alcance)
    es_admin = user['role'] in ROLES_MERCADEO   # Presidencia y Mercadeo administran enlaces y verificación
    f = request.args.get('f') or 'todos'
    if f not in ('propias', 'aliados', 'todos'):
        f = 'todos'
    try:
        links = _links_portales(inv)
    except Exception:
        log.exception('mercadeo links')
        links = {}
    try:
        mp_links = marketplace.links_por_key(q)
    except Exception:
        log.exception('marketplace links')
        mp_links = {}
    puede_mp = user['role'] == 'admin'   # José y Luz (rol admin) editan Marketplace
    fichas = _fichas_publicas(items, inv)
    filas, n_prop, n_ali = [], 0, 0
    conteo = {p['key']: 0 for p in portales.PORTALES}
    for it, ficha in zip(items, fichas):
        origen = it.get('origen') or ''
        n_prop += origen == 'propio'
        n_ali += origen == 'alianza'
        if f == 'propias' and origen != 'propio' or f == 'aliados' and origen != 'alianza':
            continue
        key = portales.key_de(it)
        cas = portales.casillas(links.get(key), _portales_derivados(it))
        for c in cas:
            conteo[c['key']] += c['visible']
        slug = it.get('asesor') or asesor_de.get(key) or ''
        filas.append({
            **ficha, 'key': key, 'origen': origen, 'casillas': cas,
            'n_pub': sum(1 for c in cas if c['visible']),
            'asesor': _nombre_asesor(slug) if slug else '',
            'mp': mp_links.get(key),
            'mp_hist': marketplace.historial(q, key) if puede_mp and mp_links.get(key) else [],
        })
    resumen = [{**p, 'n': conteo[p['key']]} for p in portales.PORTALES]
    return _hdr(render_template(
        'mercadeo.html', filas=filas, f=f, n_prop=n_prop, n_ali=n_ali, n_todos=n_prop + n_ali,
        resumen=resumen, portales_lista=portales.PORTALES, es_admin=es_admin,
        ver_asesor=user['role'] in ('admin', 'lider', 'mercadeo'),
        redes=redes.redes(), mp_logo=marketplace.LOGO, puede_mp=puede_mp,
        n_mp=sum(1 for k in mp_links if k in {portales.key_de(x) for x in items}),
        job=portales.estado_job() if es_admin else None,
        inv_fecha=_fmt_actualizado(inv.get('actualizado') or ''),
        csrf=portal_lib.csrf_token(user) if (es_admin or puede_mp) else '', ok=ok, err=err,
        fmt=_fmt_actualizado,
        alcance=alcance,
        base='/mercadeo/forrent' if alcance == 'forrent' else '/mercadeo',
    ), status)


_MERCADEO_OK = {
    '1': 'Enlace guardado y verificado.', 'quitado': 'Enlace quitado.',
    'verificando': 'Verificando todos los enlaces en segundo plano. Recarga en un minuto.',
    'mp': 'Enlace de Marketplace guardado.', 'mp_quitado': 'Enlace de Marketplace quitado.',
    'mp_igual': 'Ese enlace de Marketplace ya estaba guardado.',
    'red': 'Enlace de red social guardado.', 'red_quitado': 'Enlace de red social quitado.',
    'red_igual': 'Ese enlace de red social ya estaba guardado.',
}


@app.get('/mercadeo')
@require_login
def mercadeo():
    """El submenú Mercadeo se eliminó; los portales viven en cada ficha. La ruta queda como redirección."""
    return redirect('/inventario')


@app.get('/mercadeo/forrent')
@require_login
def mercadeo_forrent():
    return redirect('/inventario')


@app.post('/mercadeo/link')
@require_roles(*ROLES_MERCADEO)
def mercadeo_link():
    """Solo Presidencia y Mercadeo agregan, cambian o quitan enlaces. Se verifica antes de guardar."""
    dest = _destino_portales()
    if not _csrf_ok():
        return _redir_portales(dest, err='La sesión expiró. Vuelve a intentar.')
    f = request.form
    key, portal, accion = (f.get('key') or '').strip(), (f.get('portal') or '').strip(), f.get('accion') or 'guardar'
    if portal not in portales.PORTAL_KEYS:
        return _redir_portales(dest, err='Portal no válido.')
    _, items, _ = _mercadeo_items(g.user, alcance='forrent')
    it = next((x for x in items if portales.key_de(x) == key), None)
    if not it:
        return _redir_portales(dest, err='No encontramos ese inmueble en el inventario.')
    nombre = portales.POR_KEY[portal]['nombre']
    if accion == 'quitar':
        portales.quitar(q, key=key, portal=portal, por=g.user['user'])
        return _redir_portales(dest, ok='quitado')
    url, e = portales.url_valida(portal, f.get('url'))
    if e:
        return _redir_portales(dest, err=e)
    estado, http_status, detalle = portales.verificar(portal, url, timeout=8)
    if estado == 'caido':
        return _redir_portales(dest, err=f'No se guardó: el enlace de {nombre} no responde ({detalle or "sin respuesta"}). '
                             'Revisa que sea la ficha publicada del inmueble.')
    portales.guardar(q, it=it, portal=portal, url=url, estado=estado, http_status=http_status,
                     fuente='manual (Mercadeo)' if g.user['role'] == 'mercadeo' else 'manual (Presidencia)',
                     nota=detalle or None, por=g.user['user'])
    return _redir_portales(dest, ok='1')


@app.post('/mercadeo/verificar')
@require_roles(*ROLES_MERCADEO)
def mercadeo_verificar():
    dest = _destino_portales()
    if not _csrf_ok():
        return _redir_portales(dest, err='La sesión expiró. Vuelve a intentar.')
    portales.reverificar_todo(q)
    return _redir_portales(dest, ok='verificando')


@app.post('/mercadeo/marketplace')
@require_admin
def mercadeo_marketplace():
    """Facebook Marketplace por inmueble: solo rol admin (José y Luz). Valida URL y deja bitácora (quién/cuándo)."""
    dest = _destino_portales()
    if not _csrf_ok():
        return _redir_portales(dest, err='La sesión expiró. Vuelve a intentar.')
    f = request.form
    key, accion = (f.get('key') or '').strip(), f.get('accion') or 'guardar'
    _, items, _ = _mercadeo_items(g.user, alcance='forrent')
    it = next((x for x in items if portales.key_de(x) == key), None)
    if not it:
        return _redir_portales(dest, err='No encontramos ese inmueble en el inventario.')
    if accion == 'quitar':
        marketplace.quitar(q, key=key, por=g.user['user'])
        return _redir_portales(dest, ok='mp_quitado')
    url, e = marketplace.url_valida(f.get('url'))
    if e:
        return _redir_portales(dest, err=e)
    res = marketplace.guardar(q, key=key, codigo=portales.codigo_de(it), url=url, por=g.user['user'], is_pg=IS_PG)
    return _redir_portales(dest, ok=('mp_igual' if res == 'sin_cambio' else 'mp'))


@app.post('/mercadeo/redes')
@require_roles(*ROLES_MERCADEO)
def mercadeo_redes():
    """Presidencia y Mercadeo agregan, cambian o quitan el enlace de una publicación en redes, por inmueble."""
    dest = _destino_portales()
    def redir(ok='', err=''):
        return _redir_portales(dest, ok=ok, err=err, err_key='redes_err')
    if not _csrf_ok():
        return redir(err='La sesión expiró. Vuelve a intentar.')
    f = request.form
    key, red, accion = (f.get('key') or '').strip(), (f.get('red') or '').strip(), f.get('accion') or 'guardar'
    if red not in redes_inmueble.REDES_KEYS:
        return redir(err='Red no válida.')
    _, items, _ = _mercadeo_items(g.user, alcance='forrent')
    it = next((x for x in items if portales.key_de(x) == key), None)
    if not it:
        return redir(err='No encontramos ese inmueble en el inventario.')
    if accion == 'quitar':
        redes_inmueble.quitar(q, key=key, red=red, por=g.user['user'])
        return redir(ok='red_quitado')
    url, e = redes_inmueble.url_valida(red, f.get('url'))
    if e:
        return redir(err=e)
    fuente = 'manual (Mercadeo)' if g.user['role'] == 'mercadeo' else 'manual (Presidencia)'
    res = redes_inmueble.guardar(q, key=key, codigo=portales.codigo_de(it), red=red, url=url,
                                 por=g.user['user'], fuente=fuente)
    return redir(ok=('red_igual' if res == 'sin_cambio' else 'red'))


@app.get('/mercadeo/planificador')
@require_roles(*ROLES_MERCADEO)
def mercadeo_planificador():
    """Planificador de redes sociales propio (Mercadeo y Presidencia), sin depender de GHL.
    Lee social_posts/social_accounts. La primera vez copia el export GHL (planificador.json) a esas tablas;
    el JSON queda intacto como respaldo. No publica nada en redes."""
    try:
        n = planif.importar_ghl_una_vez(q, _portal_live('planificador.json') or {}, por=g.user['user'])
        if n:
            log.info('planificador: importadas %s publicaciones del export GHL', n)
    except Exception:
        log.exception('planificador: importación GHL')
    posts = planif.listar(q)
    cuentas = planif.cuentas(q)
    hoy = datetime.now(planif.TZ).strftime('%Y-%m-%d')
    return _hdr(render_template('planificador.html', posts=posts, cuentas=cuentas, hoy=hoy,
                                estados=list(planif.ESTADOS), tipos=list(planif.TIPOS), aprobaciones=list(planif.APROBACIONES),
                                autores=sorted({x['creado_por'] for x in posts if x['creado_por']}),
                                aprobadores=sorted({x['aprobador'] for x in posts if x['aprobador']}),
                                puede_aprobar=g.user['role'] == 'admin', csrf=portal_lib.csrf_token(g.user),
                                ok={'creado': 'Publicación guardada.', 'editado': 'Cambios guardados.',
                                    'duplicado': 'Copia creada como borrador.', 'borrado': 'Publicación borrada.',
                                    'aprobado': 'Aprobación registrada.'}.get(request.args.get('ok') or '', ''),
                                sel_dia=(request.args.get('dia') or '')[:10]))


def _planif_form_ctx(post=None, err='', vals=None):
    cuentas = planif.cuentas(q)
    sel = (vals or {}).get('cuentas') if vals else (post['cuentas'] if post else
                                                    [c for c in request.args.getlist('cuenta') if c])
    return dict(post=post, cuentas=cuentas, sel=set(sel or []), err=err, vals=vals or {},
                csrf=portal_lib.csrf_token(g.user), hoy=datetime.now(planif.TZ).strftime('%Y-%m-%d'),
                texto_max=planif.TEXTO_MAX)


@app.get('/mercadeo/planificador/nuevo', endpoint='planif_nuevo')
@require_roles(*ROLES_MERCADEO)
def planif_nuevo():
    return _hdr(render_template('planificador_form.html', **_planif_form_ctx()))


@app.get('/mercadeo/planificador/<int:pid>', endpoint='planif_editar')
@require_roles(*ROLES_MERCADEO)
def planif_editar(pid):
    post = planif.uno(q, pid)
    if not post:
        return _hdr(Response('No existe o fue borrada.\n'), 404)
    return _hdr(render_template('planificador_form.html', ver=request.args.get('ver') == '1', **_planif_form_ctx(post)))


def _planif_media_del_form(post):
    """Media final: la existente que no se quitó + enlaces https + archivos subidos (JPG/PNG/WebP ≤8 MB, MP4 ≤25 MB)."""
    f, out = request.form, []
    quitar = set(f.getlist('quitar_media'))
    for m in (post or {}).get('media_raw') or []:
        if m not in quitar:
            out.append(m)
    for ln in (f.get('enlaces') or '').splitlines():
        ln = ln.strip()
        if not ln:
            continue
        if not ln.startswith('https://') or len(ln) > 800 or ' ' in ln:
            return None, 'Los enlaces de archivos deben empezar con https://'
        out.append(ln)
    for fs in request.files.getlist('archivos'):
        if not fs or not fs.filename:
            continue
        data = fs.read(planif.VID_MAX + 1)
        mime = planif.media_mime(data)
        if not mime:
            return None, 'Los archivos deben ser JPG, PNG, WebP o MP4.'
        lim = planif.VID_MAX if mime == 'video/mp4' else planif.IMG_MAX
        if len(data) > lim:
            return None, 'El video supera 25 MB.' if mime == 'video/mp4' else 'La imagen supera 8 MB.'
        out.append(f'media:{planif.guardar_media(q, data, mime, fs.filename, g.user)}')
    if len(out) > 10:
        return None, 'Máximo 10 archivos por publicación.'
    return out, None


@app.post('/mercadeo/planificador/guardar', endpoint='planif_guardar')
@require_roles(*ROLES_MERCADEO)
def planif_guardar():
    f = request.form
    pid = int(f.get('id') or 0) if (f.get('id') or '').isdigit() else 0
    post = planif.uno(q, pid) if pid else None
    vals = {'texto': f.get('texto') or '', 'fecha': f.get('fecha') or '', 'hora': f.get('hora') or '',
            'cuentas': f.getlist('cuentas'), 'accion': f.get('accion')}

    def volver(err, st=400):
        return _hdr(render_template('planificador_form.html', **_planif_form_ctx(post, err, vals)), st)

    if pid and not post:
        return _hdr(Response('No existe o fue borrada.\n'), 404)
    if not _csrf_ok():
        return volver('La sesión expiró. Vuelve a intentar.')
    if (request.content_length or 0) > planif.VID_MAX * 3 + 256 * 1024:
        return volver('Los archivos pesan demasiado (máximo 25 MB por video).')
    if not _idem_claim(g.user['user'], f'planif:{pid or "nuevo"}'):
        return redirect('/mercadeo/planificador?ok=' + ('editado' if pid else 'creado'))
    media, err = _planif_media_del_form(post)
    if not err:
        vals['media'] = media
        d, err = planif.validar(vals, {c['id'] for c in planif.cuentas(q)} | set((post or {}).get('cuentas') or []))
    if err:
        _idem_release()
        return volver(err)
    if post:
        planif.editar(q, pid, d, g.user)
    else:
        pid = planif.crear(q, d, g.user)
    return redirect('/mercadeo/planificador?ok=' + ('editado' if post else 'creado') + '&dia=' + (d['local'][:10] or ''))


def _planif_accion(pid, nombre):
    if not _csrf_ok():
        return None, _hdr(Response('La sesión expiró. Vuelve a intentar.\n'), 400)
    if not planif.uno(q, pid):
        return None, _hdr(Response('No existe o fue borrada.\n'), 404)
    if not _idem_claim(g.user['user'], f'planif_{nombre}:{pid}'):
        return None, redirect('/mercadeo/planificador')
    return True, None


@app.post('/mercadeo/planificador/<int:pid>/duplicar', endpoint='planif_duplicar')
@require_roles(*ROLES_MERCADEO)
def planif_duplicar(pid):
    ok, r = _planif_accion(pid, 'duplicar')
    if not ok:
        return r
    nid = planif.duplicar(q, pid, g.user)
    return redirect(f'/mercadeo/planificador/{nid}')


@app.post('/mercadeo/planificador/<int:pid>/borrar', endpoint='planif_borrar')
@require_roles(*ROLES_MERCADEO)
def planif_borrar(pid):
    ok, r = _planif_accion(pid, 'borrar')
    if not ok:
        return r
    planif.borrar(q, pid, g.user)
    return redirect('/mercadeo/planificador?ok=borrado')


@app.post('/mercadeo/planificador/<int:pid>/aprobacion')
@require_admin
def planif_aprobacion(pid):
    """Solo Presidencia aprueba o rechaza (queda quién y cuándo)."""
    v = request.form.get('valor')
    if v not in planif.APROBACIONES:
        return _hdr(Response('Valor no válido.\n'), 400)
    ok, r = _planif_accion(pid, 'aprob_' + v)
    if not ok:
        return r
    planif.aprobar(q, pid, v, g.user)
    return redirect('/mercadeo/planificador?ok=aprobado')


@app.get('/mercadeo/planificador/media/<int:mid>', endpoint='planif_media')
@require_roles(*ROLES_MERCADEO)
def planif_media(mid):
    m = planif.leer_media(q, mid)
    if not m:
        abort(404)
    data = bytes(m['datos'])
    r = Response(data, mimetype=m['mime'])
    r.headers['Cache-Control'] = 'private, max-age=86400'
    r = r.make_conditional(request, accept_ranges=True, complete_length=len(data))  # videos en el teléfono (Range)
    r.headers['X-Content-Type-Options'] = 'nosniff'
    return r


# ---------------------------------------------------------------- portal de asesoras (fase 2)
FOTO_MAX = 2 * 1024 * 1024
FOTO_TIPOS = {b'\xff\xd8\xff': 'image/jpeg', b'\x89PNG\r\n\x1a\n': 'image/png'}


def _foto_mime(data):
    for sig, mime in FOTO_TIPOS.items():
        if data.startswith(sig):
            return mime
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return None


def _txt(form, k, n):
    import re as _re
    return _re.sub(r'\s+', ' ', (form.get(k) or '').strip())[:n]


def _perfil(slug):
    rows = q('SELECT asesor_slug, telefono, email, cedula, bio, zonas, foto_mime, updated_at FROM asesor_perfil WHERE asesor_slug=%s',
             (slug,), fetch=True) or []
    return rows[0] if rows else {}


def _email_de(slug):
    return (_perfil(slug).get('email') or '').strip()


def _correo(slug, asunto, cuerpo, evento, **kw):
    return notif.queue(q, now_iso, to_slug=slug, to_addr=_email_de(slug), subject=asunto, body=cuerpo, evento=evento, **kw)


def _supervisa(user, slug):
    """Admin: todas; líder: su equipo (sin sí misma); asesora: nadie."""
    if user['role'] == 'admin':
        return bool(portal_lib.asesor_by_user(slug))
    if user['role'] == 'lider':
        return slug != user['user'] and slug in portal_lib.visible_slugs(user)
    return False


def _aprobador_de(slug):
    meta = portal_lib.asesor_by_user(slug) or {}
    lider = meta.get('lider') or ''
    return lider if lider and lider != slug else 'jose'


def _csrf_ok():
    return portal_lib.csrf_ok(g.user, request.form.get('csrf'))


def _hdr(html, status=200):
    r = _panel_headers(html)
    r.status_code = status
    return r


def _forbidden():
    return _panel_headers(Response('No tienes acceso a esta sección.\n', 403))


def _ultima_invitacion(slug):
    rows = q("SELECT created_at, estado FROM email_outbox WHERE to_slug=%s AND evento='invitacion_password' "
             "ORDER BY id DESC LIMIT 1", (slug,), fetch=True) or []
    if not rows:
        return ''
    return _fecha_corta(rows[0].get('created_at') or '') + ' · ' + (rows[0].get('estado') or '')


@app.route('/admin/invitar', methods=['POST'])
@require_admin
def admin_invitar():
    """«Enviar invitación»: correo de bienvenida con enlace para crear contraseña (48 h, un solo uso)."""
    denied = _exige_admin_real()
    if denied:
        return denied
    if not _csrf_ok():
        abort(400)
    slug = (request.form.get('asesora') or '').strip().lower()
    perfil = portal_lib.perfil_conocido(slug) if portal_lib.asesor_by_user(slug) else None
    if not perfil:
        abort(400)
    email = _email_reset_de(slug)
    if not email:
        return redirect('/perfil?inv=sin_correo')
    estado = _enviar_enlace(perfil, email, passwords.TIPO_INVITE)
    log.info('invite user=%s estado=%s by=%s', slug, estado, g.real_user['user'])
    clave = {'enviado': 'ok', 'enviado_prueba': 'prueba', 'registrado': 'log'}.get(estado, 'error')
    return redirect('/perfil?inv=' + clave)


# --- Mi Perfil
@app.route('/perfil', methods=['GET', 'POST'])
@require_login
def perfil():
    u = g.user
    if u['role'] == 'admin':
        filas = []
        for a in portal_lib.asesores_meta():
            pf = _perfil(a['user'])
            cred = passwords.get_credential(q, a['user'])
            filas.append({'user': a['user'], 'name': a.get('name'), 'email': pf.get('email') or '', 'telefono': pf.get('telefono') or '',
                          'zonas': pf.get('zonas') or '', 'foto': bool(pf.get('foto_mime')), 'updated': _fecha_corta(pf.get('updated_at') or '') if pf else '',
                          'correo_enlace': _email_reset_de(a['user']), 'clave_propia': bool(cred),
                          'invitada': _ultima_invitacion(a['user'])})
        aviso = {'ok': 'Invitación enviada.', 'prueba': 'Invitación enviada a la dirección de prueba (modo test).',
                 'log': 'Invitación registrada (modo log: no se envió ningún correo).',
                 'sin_correo': 'Esa asesora no tiene correo registrado.', 'error': 'No se pudo enviar la invitación.'
                 }.get(request.args.get('inv') or '', '')
        return _hdr(render_template('perfiles_admin.html', filas=filas, aviso=aviso, modo=notif.mode(),
                                    csrf=portal_lib.csrf_token(g.user)))
    ok, err = '', ''
    if request.method == 'POST':
        if not _csrf_ok():
            err = 'La sesión expiró. Vuelve a intentar.'
        elif (request.content_length or 0) > FOTO_MAX + 64 * 1024:
            err = 'La foto supera 2 MB.'
        else:
            f = request.form
            email = _txt(f, 'email', 120)
            if email and ('@' not in email or ' ' in email):
                err = 'El correo no es válido.'
            tel_raw = _txt(f, 'telefono', 40)
            tel, tel_err = portal_lib.normalizar_telefono(tel_raw) if tel_raw else ('', None)
            if tel_err:
                err = tel_err
            foto = request.files.get('foto')
            data = mime = None
            if foto and foto.filename:
                data = foto.read(FOTO_MAX + 1)
                if len(data) > FOTO_MAX:
                    err = 'La foto supera 2 MB.'
                else:
                    mime = _foto_mime(data)
                    if not mime:
                        err = 'La foto debe ser JPG, PNG o WebP.'
            if not err:
                prev = _perfil(u['user'])
                vals = (tel or '', email, _txt(f, 'cedula', 20), (f.get('bio') or '').strip()[:600], _txt(f, 'zonas', 200), now_iso())
                if prev:
                    q('UPDATE asesor_perfil SET telefono=%s, email=%s, cedula=%s, bio=%s, zonas=%s, updated_at=%s WHERE asesor_slug=%s',
                      vals + (u['user'],))
                else:
                    q('INSERT INTO asesor_perfil (telefono, email, cedula, bio, zonas, updated_at, asesor_slug) VALUES (%s,%s,%s,%s,%s,%s,%s)',
                      vals + (u['user'],))
                if data:
                    q('UPDATE asesor_perfil SET foto=%s, foto_mime=%s WHERE asesor_slug=%s', (data, mime, u['user']))
                _correo(u['user'], 'Tu perfil fue actualizado',
                        f"Hola {u['name'].split(' ')[0]},\n\nTu perfil en For Rent Online fue actualizado el {_fmt_actualizado(now_iso())}.\n"
                        "Si no fuiste tú, avísale a José.\n\nFor Rent Online", 'perfil_actualizado')
                return redirect('/perfil?ok=1')
    if request.args.get('ok') == '1':
        ok = 'Perfil guardado. Te enviamos un aviso por correo.'
    return _hdr(render_template('perfil.html', pf=_perfil(u['user']), ok=ok, err=err, csrf=portal_lib.csrf_token(u)), 400 if err else 200)


@app.get('/perfil/foto/<slug>')
@require_login
def perfil_foto(slug):
    slug = (slug or '').lower()
    if not (g.user['user'] == slug or _supervisa(g.user, slug)):
        return _forbidden()
    rows = q('SELECT foto, foto_mime FROM asesor_perfil WHERE asesor_slug=%s', (slug,), fetch=True) or []
    if not rows or not rows[0].get('foto'):
        abort(404)
    r = make_response(bytes(rows[0]['foto']))
    r.headers['Content-Type'] = rows[0]['foto_mime'] or 'application/octet-stream'
    r.headers['Cache-Control'] = 'private, max-age=300'
    r.headers['X-Content-Type-Options'] = 'nosniff'
    return r


# --- Mis Captaciones (filtros) + solicitudes de alta/baja
def _captaciones_agregar_render(u, *, tipo='', err='', form=None, status=200):
    """Primera pregunta de «Agregar captación»: inmueble nuevo (carga) o ya en inventario (solicitud)."""
    puede = u['role'] != 'admin'
    if tipo == 'existente' and not puede:
        return redirect('/mis-captaciones/agregar')
    n_cargas = 0
    try:
        n_cargas = len(carga.de_asesor(q, u['user']) or [])
    except Exception:
        n_cargas = 0
    return _hdr(render_template(
        'captaciones_agregar.html', tipo=tipo if tipo == 'existente' else '',
        err=err, form=form or {}, csrf=portal_lib.csrf_token(u), puede=puede, n_cargas=n_cargas,
    ), status)


@app.get('/mis-captaciones/agregar')
@require_login
def captaciones_agregar():
    u = g.user
    if u['role'] not in ('asesor', 'lider', 'admin'):
        return _forbidden()
    return _captaciones_agregar_render(u, tipo=request.args.get('tipo') or '')


@app.get('/mis-captaciones/equipo')
@require_login
def captaciones_de_mi_equipo():
    """Lista de asesores del equipo del usuario conectado."""
    u = g.user
    filas = _filas_captaciones_equipo(u)
    if not filas:
        return _forbidden()
    return _hdr(render_template('captaciones_equipo.html', filas=filas))


@app.get('/mis-captaciones/equipo/<slug>')
@require_login
def captaciones_de_asesor_equipo(slug):
    """Misma vista y datos que Mis Captaciones, filtrados por el asesor del equipo."""
    u = g.user
    slug = (slug or '').strip().lower()
    if not _puede_ver_captaciones_de(u, slug):
        return _forbidden()
    meta = portal_lib.asesor_by_user(slug) or {}
    nombre = meta.get('name') or slug
    f = request.args.get('f') or 'todas'
    if f not in ('propias', 'aliadas', 'todas'):
        f = 'todas'
    cap = portal_lib.load_captaciones(slug=slug)
    prop = [x for x in cap if x.get('origen') == 'propio']
    ali = [x for x in cap if x.get('origen') == 'alianza']
    filas = prop if f == 'propias' else ali if f == 'aliadas' else prop + ali
    inv = _inventario()
    base = f'/mis-captaciones/equipo/{slug}'
    return _hdr(render_template(
        'captaciones.html', filas=_fichas_publicas(filas, inv), f=f, n_prop=len(prop), n_ali=len(ali),
        solicitudes=[], inv_fecha=_fmt_actualizado(inv.get('actualizado') or ''), ok='', err='',
        csrf='', puede=False, cap_titulo='Captaciones de ' + nombre, cap_base=base,
        mostrar_agregar=False, mostrar_solicitudes=False,
    ))


@app.route('/mis-captaciones', methods=['GET', 'POST'], endpoint='mis_captaciones2')
@require_login
def mis_captaciones2():
    u = g.user
    err, ok = '', ''
    if request.method == 'POST':
        if u['role'] == 'admin':
            return _forbidden()
        if not _csrf_ok():
            err = 'La sesión expiró. Vuelve a intentar.'
        else:
            f = request.form
            accion = f.get('accion')
            if accion not in ('alta', 'baja'):
                err = 'Acción no válida.'
            else:
                mias = {x.get('codigo') for x in portal_lib.load_captaciones(slug=u['user'])}
                codigo = _txt(f, 'codigo', 40)
                titulo = _txt(f, 'titulo', 160)
                origen = f.get('origen') if f.get('origen') in ('propio', 'alianza') else ''
                if accion == 'baja' and codigo not in mias:
                    err = 'Solo puedes pedir el retiro de tus propias captaciones.'
                elif accion == 'alta' and len(titulo) < 4:
                    err = 'Indica el título o la dirección del inmueble.'
                if not err and not _idem_claim(u['user'], f'captacion_{accion}'):
                    return redirect('/mis-captaciones?ok=1')
                if not err:
                    try:
                        q('INSERT INTO captacion_solicitudes (asesor_slug, accion, codigo, titulo, operacion, tipo, zona, precio, origen, nota, estado, created_at) '
                          'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                          (u['user'], accion, codigo, titulo, _txt(f, 'operacion', 20), _txt(f, 'tipo', 60), _txt(f, 'zona', 120),
                           _txt(f, 'precio', 60), origen, (f.get('nota') or '').strip()[:400], 'pendiente', now_iso()))
                    except Exception:
                        _idem_release()
                        raise
                    que = 'agregar' if accion == 'alta' else 'retirar'
                    det = f"{titulo or codigo}" + (f" (código {codigo})" if codigo else '')
                    _correo(u['user'], f"Solicitud para {que} una captación",
                            f"Hola {u['name'].split(' ')[0]},\n\nRegistramos tu solicitud para {que} la captación: {det}.\n"
                            "La revisará tu líder; el inventario no cambia hasta que se apruebe.\n\nFor Rent Online", f'captacion_{accion}')
                    apr = _aprobador_de(u['user'])
                    aviso = f"Asesora: {u['name']}\nAcción: {que}\nInmueble: {det}\n\nApruébala o recházala en For Rent Online › Aprobaciones.\n"
                    if apr == 'jose':
                        notif.queue(q, now_iso, to_slug='jose', to_addr=notif.ADMIN_NOTIFY,
                                    subject=f"{u['name']} pidió {que} una captación", body=aviso, evento=f'captacion_{accion}_aprobador')
                    else:
                        _correo(apr, f"{u['name']} pidió {que} una captación", aviso, f'captacion_{accion}_aprobador')
                    return redirect('/mis-captaciones?ok=1')
        if err and (request.form.get('accion') == 'alta'):
            form = {k: (request.form.get(k) or '') for k in
                    ('titulo', 'codigo', 'operacion', 'origen', 'tipo', 'zona', 'precio', 'nota')}
            return _captaciones_agregar_render(u, tipo='existente', err=err, form=form, status=400)
    f = request.args.get('f') or 'todas'
    if f not in ('propias', 'aliadas', 'todas'):
        f = 'todas'
    cap = portal_lib.load_captaciones(slug=u['user'])
    prop = [x for x in cap if x.get('origen') == 'propio']
    ali = [x for x in cap if x.get('origen') == 'alianza']
    filas = prop if f == 'propias' else ali if f == 'aliadas' else prop + ali
    sol = q('SELECT * FROM captacion_solicitudes WHERE asesor_slug=%s ORDER BY id DESC', (u['user'],), fetch=True) or []
    if request.args.get('ok') == '1':
        ok = 'Solicitud registrada. Te enviamos un aviso por correo.'
    inv = _inventario()
    return _hdr(render_template('captaciones.html', filas=_fichas_publicas(filas, inv), f=f, n_prop=len(prop), n_ali=len(ali), solicitudes=sol,
                                inv_fecha=_fmt_actualizado(inv.get('actualizado') or ''), ok=ok, err=err,
                                csrf=portal_lib.csrf_token(u), puede=u['role'] != 'admin'), 400 if err else 200)


# --- Aprobaciones de captaciones (líder de la asesora; José todas)
@app.get('/aprobaciones')
@require_login
def aprobaciones():
    u = g.user
    if u['role'] not in ('admin', 'lider'):
        return _forbidden()
    rows = q('SELECT * FROM captacion_solicitudes ORDER BY id DESC', fetch=True) or []
    rows = [r for r in rows if _supervisa(u, r['asesor_slug'])]
    for r in rows:
        r['asesor_nombre'] = _nombre_asesor(r['asesor_slug'])
    t = 'historial' if request.args.get('t') == 'historial' else 'pendientes'
    pend = [r for r in rows if r['estado'] == 'pendiente']
    hist = [r for r in rows if r['estado'] != 'pendiente']
    ok = {'aprobada': 'Solicitud aprobada. Avisamos a la asesora e Inventario.', 'rechazada': 'Solicitud rechazada. Avisamos a la asesora.'}.get(request.args.get('ok'), '')
    return _hdr(render_template('aprobaciones.html', filas=pend if t == 'pendientes' else hist, t=t, n_pend=len(pend), n_hist=len(hist),
                                ok=ok, err='', csrf=portal_lib.csrf_token(u)))


@app.post('/aprobaciones/<int:sid>')
@require_login
def aprobar_solicitud(sid):
    u = g.user
    if u['role'] not in ('admin', 'lider'):
        return _forbidden()
    if not _csrf_ok():
        abort(400)
    rows = q('SELECT * FROM captacion_solicitudes WHERE id=%s', (sid,), fetch=True) or []
    if not rows:
        abort(404)
    r = rows[0]
    if not _supervisa(u, r['asesor_slug']):
        return _forbidden()
    if r['estado'] != 'pendiente':
        return redirect('/aprobaciones?t=historial')
    dec = request.form.get('decision')
    if dec not in ('aprobada', 'rechazada'):
        abort(400)
    nota = (request.form.get('nota') or '').strip()[:400]
    q('UPDATE captacion_solicitudes SET estado=%s, revisado_por=%s, revisado_at=%s, nota_revision=%s WHERE id=%s AND estado=%s',
      (dec, u['user'], now_iso(), nota, sid, 'pendiente'))
    que = 'agregar' if r['accion'] == 'alta' else 'retirar'
    det = (r['titulo'] or r['codigo'] or 'inmueble') + (f" (código {r['codigo']})" if r['codigo'] else '')
    nombre = _nombre_asesor(r['asesor_slug']).split(' ')[0]
    cuerpo = (f"Hola {nombre},\n\nTu solicitud para {que} la captación {det} fue {dec} por {u['name']}.\n"
              + (f"Nota: {nota}\n" if nota else '')
              + ("Queda pendiente de cargar en el inventario.\n" if dec == 'aprobada' else '') + "\nFor Rent Online")
    _correo(r['asesor_slug'], f"Solicitud de captación {dec}", cuerpo, f'captacion_{dec}')
    if dec == 'aprobada':
        notif.queue(q, now_iso, to_slug='inventario', to_addr=notif.ADMIN_NOTIFY,
                    subject=f"Cargar en inventario: {que} captación de {_nombre_asesor(r['asesor_slug'])}",
                    body=(f"Aprobada por {u['name']}.\nAcción: {que}\nInmueble: {det}\nOperación: {r['operacion'] or '—'} · Tipo: {r['tipo'] or '—'}"
                          f" · Zona: {r['zona'] or '—'} · Precio: {r['precio'] or '—'} · Origen: {r['origen'] or '—'}\nNota de la asesora: {r['nota'] or '—'}\n"),
                    evento='captacion_cargar_inventario')
    return redirect(f'/aprobaciones?ok={dec}')


# --- Visitas
def _clientes_estatus(slug, ocultar=True):
    asig, act, _ = portal_lib.load_asignados(slug=slug)
    asig = _asignados_visibles(slug, asig, ocultar=ocultar)
    out = [{'id': c.get('id') or '', 'nombre': c.get('nombre') or 'Cliente', 'estatus': c.get('estatus') or '',
            'inmueble': c.get('inmueble') or '', 'origen': 'Asignado'} for c in asig]
    out += [{'id': str(r.get('id') or ''), 'nombre': r['nombre'], 'estatus': r['status'], 'inmueble': _busca(r),
             'origen': 'Propio'} for r in _db_propios([slug])]
    return out, act


@app.route('/visitas', methods=['GET', 'POST'])
@require_login
def visitas():
    u = g.user
    err = ''
    if request.method == 'POST':
        if u['role'] == 'admin':
            return _forbidden()
        f = request.form
        cliente = _txt(f, 'cliente', 120)
        fecha = _txt(f, 'fecha', 10)
        hora = _txt(f, 'hora', 5)
        if not _csrf_ok():
            err = 'La sesión expiró. Vuelve a intentar.'
        elif len(cliente) < 2:
            err = 'Indica el cliente.'
        elif fecha and not _fecha_valida(fecha):
            err = 'La fecha no es válida.'
        else:
            q('INSERT INTO asesor_visitas (asesor_slug, fecha, hora, cliente, inmueble, nota, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)',
              (u['user'], fecha, hora, cliente, _txt(f, 'inmueble', 160), (f.get('nota') or '').strip()[:400], now_iso()))
            try:
                import crm_write
                crm_write.insert_visit(q, {
                    'asesor_slug': u['user'], 'fecha': fecha, 'hora': hora, 'cliente': cliente,
                    'inmueble': _txt(f, 'inmueble', 160), 'nota': (f.get('nota') or '').strip()[:400],
                    'source': 'portal',
                })
                _live_cache['t'] = 0.0
            except Exception:
                log.exception('crm visita')
            return redirect('/visitas?ok=1')
    cli, act = _clientes_estatus(u['user'])
    por_estatus = [c for c in cli if c['estatus'] == 'Visita agendada']
    propias = q('SELECT * FROM asesor_visitas WHERE asesor_slug=%s ORDER BY fecha DESC, hora DESC, id DESC', (u['user'],), fetch=True) or []
    return _hdr(render_template('visitas.html', por_estatus=por_estatus, propias=propias, act=_fecha_corta(act), err=err,
                                ok='Visita registrada.' if request.args.get('ok') == '1' else '', csrf=portal_lib.csrf_token(u),
                                puede=u['role'] != 'admin'), 400 if err else 200)


def _fecha_valida(s):
    try:
        datetime.strptime(s, '%Y-%m-%d')
        return True
    except ValueError:
        return False


# --- Ofertas y reservas (con adjuntos persistentes en la base de datos)
def _puede_ver_operacion(user, slug):
    if not user or not slug:
        return False
    if user.get('role') == 'admin':
        return True
    return slug in (portal_lib.visible_slugs(user) or [])


def _slugs_operacion(user):
    if user.get('role') == 'admin':
        return [a['user'] for a in portal_lib.asesores_meta()] or [user['user']]
    return list(portal_lib.visible_slugs(user) or [user['user']])


def _insert_id(sql, args):
    rows = q(sql + ' RETURNING id', args, fetch=True) or []
    return rows[0]['id'] if rows else None


def _cargar_regs(tabla, user, extra_sql='', extra_args=()):
    slugs = _slugs_operacion(user)
    ph = ','.join(['%s'] * len(slugs))
    rows = q(
        f'SELECT * FROM {tabla} WHERE asesor_slug IN ({ph}){extra_sql} ORDER BY fecha DESC, id DESC',
        tuple(slugs) + tuple(extra_args), fetch=True,
    ) or []
    tipo_adj = 'oferta' if tabla == 'asesor_ofertas' else 'reserva'
    counts = adjuntos.listar_conteos(q, tipo_adj, [r['id'] for r in rows])
    for r in rows:
        r['n_adjuntos'] = counts.get(int(r['id']), 0)
        r['asesor_nombre'] = _nombre_asesor(r.get('asesor_slug'))
    return rows, len(slugs) > 1


# Ofertas que ya avanzaron (José, 28-nov 2:57 PM): si el cliente llegó a reserva firmada o cierre,
# o tiene una comisión, la oferta sale de /ofertas (todas las pestañas). No se borra: sigue en la ficha
# del cliente, en la comisión y en /ofertas/<id>.
ESTATUS_AVANZADO = frozenset({'Reserva firmada', 'Documento privado', 'Documento notariado',
                              'Documento registrado', 'Inmueble entregado'})


def _nombre_clave(s):
    return ' '.join(portal_lib.norm(s or '').split())


def _clientes_avanzados(slugs):
    """{(asesor_slug, nombre_clave): comision_id o None} de clientes con reserva firmada, cierre o comisión."""
    out = {}
    slugs = [s for s in (slugs or []) if s]
    if not slugs:
        return out
    try:
        for r in q('SELECT id, asesor_slug, cliente FROM comisiones WHERE cliente IS NOT NULL', fetch=True) or []:
            k = _nombre_clave(r.get('cliente'))
            if k and r.get('asesor_slug') in slugs:
                out[(r['asesor_slug'], k)] = r['id']
    except Exception:
        log.exception('ofertas avanzadas: comisiones')
    try:
        for r in q('SELECT asesor_slug, cliente FROM asesor_reservas WHERE cliente IS NOT NULL', fetch=True) or []:
            k = _nombre_clave(r.get('cliente'))
            if k and r.get('asesor_slug') in slugs:
                out.setdefault((r['asesor_slug'], k), None)
    except Exception:
        log.exception('ofertas avanzadas: reservas')
    try:
        asig, _a, _f = portal_lib.load_asignados(slugs=slugs, todos=True)
        for c in asig:
            if (c.get('estatus') or '') in ESTATUS_AVANZADO:
                k = _nombre_clave(c.get('nombre'))
                if k:
                    out.setdefault((c.get('asesor') or '', k), None)
    except Exception:
        log.exception('ofertas avanzadas: asignados')
    try:
        for r in _db_propios(slugs, todos=True):
            if (r.get('status') or '') in ESTATUS_AVANZADO:
                k = _nombre_clave(r.get('nombre'))
                if k:
                    out.setdefault((r.get('asesor_slug') or '', k), None)
    except Exception:
        log.exception('ofertas avanzadas: propios')
    return out



def _ofertas_unificadas(regs, de_estatus):
    """Una fila por cliente: si hay oferta registrada se usa ese dato y el estatus
    queda como etiqueta; si solo hay estatus, aparece una vez como «sin registrar»."""
    by_id, by_nom = {}, {}
    for c in de_estatus or []:
        cid = str(c.get('id') or '').strip()
        k = _nombre_clave(c.get('nombre'))
        if cid:
            by_id[cid] = c
        if k:
            by_nom[k] = c

    def _match_status(cid, k):
        return (cid and by_id.get(cid)) or (k and by_nom.get(k)) or None

    filas, seen = [], set()
    used = set()

    def _mark(cid, k):
        if cid:
            seen.add(('id', cid))
            used.add(('id', cid))
        if k:
            seen.add(('nom', k))
            used.add(('nom', k))

    def _already(cid, k):
        return (cid and ('id', cid) in seen) or (k and ('nom', k) in seen)

    for r in regs or []:
        cid = str(r.get('cliente_id') or '').strip()
        k = _nombre_clave(r.get('cliente'))
        if _already(cid, k):
            for f in filas:
                fc, fk = str(f.get('cliente_id') or '').strip(), _nombre_clave(f.get('cliente'))
                if (cid and fc == cid) or (k and fk == k):
                    f.setdefault('otras', []).append(r)
                    break
            continue
        row = dict(r)
        row['origen'] = 'registrada'
        row.setdefault('otras', [])
        st = _match_status(cid, k)
        if st:
            row['estatus_cli'] = st.get('estatus') or ''
            if not row.get('cliente_id'):
                row['cliente_id'] = str(st.get('id') or '')
            _mark(str(st.get('id') or '').strip() or cid, _nombre_clave(st.get('nombre')) or k)
        else:
            _mark(cid, k)
        filas.append(row)

    solo = []
    for c in de_estatus or []:
        cid = str(c.get('id') or '').strip()
        k = _nombre_clave(c.get('nombre'))
        if _already(cid, k):
            continue
        _mark(cid, k)
        solo.append({
            'origen': 'sin_registrar',
            'cliente': c.get('nombre') or 'Cliente',
            'cliente_id': cid,
            'inmueble': c.get('inmueble') or '',
            'monto': '',
            'fecha': '',
            'nota': '',
            'n_adjuntos': 0,
            'tipo': '',
            'estatus_cli': c.get('estatus') or '',
            'asesor_nombre': '',
            'asesor_slug': '',
            'id': None,
            'otras': [],
        })
    return filas + solo


def _oferta_avanzada(reg, avanz):
    return (reg.get('asesor_slug') or '', _nombre_clave(reg.get('cliente'))) in avanz


def _ofertas_de_cliente(slug, nombre):
    """Ofertas registradas para ese cliente y asesor (para la ficha y la comisión)."""
    k = _nombre_clave(nombre)
    if not slug or not k:
        return []
    rows = q('SELECT id, asesor_slug, tipo, cliente, inmueble, monto, fecha FROM asesor_ofertas WHERE asesor_slug=%s '
             'ORDER BY fecha DESC, id DESC', (slug,), fetch=True) or []
    return [r for r in rows if _nombre_clave(r.get('cliente')) == k]


def _registro(tabla, rid):
    rows = q(f'SELECT * FROM {tabla} WHERE id=%s', (rid,), fetch=True) or []
    if not rows:
        return None
    r = rows[0]
    r['asesor_nombre'] = _nombre_asesor(r.get('asesor_slug'))
    return r


def _adjuntos_vista(tipo, rid):
    rows = adjuntos.listar(q, tipo, rid)
    for a in rows:
        a['tam_fmt'] = adjuntos.fmt_tam(a.get('tam'))
        mime = a.get('mime') or ''
        a['mime_corto'] = 'PDF' if mime == 'application/pdf' else (mime.split('/')[-1] or '').upper()
    return rows


def _enviar_adjunto(tipo, rid, aid, tabla):
    reg = _registro(tabla, rid)
    if not reg:
        abort(404)
    if not _puede_ver_operacion(g.user, reg.get('asesor_slug')):
        return _forbidden()
    a = adjuntos.uno(q, tipo, rid, aid)
    if not a or a.get('datos') is None:
        abort(404)
    data = bytes(a['datos'])
    descargar = request.args.get('dl') == '1'
    return send_file(
        io.BytesIO(data),
        mimetype=a.get('mime') or 'application/octet-stream',
        as_attachment=descargar,
        download_name=a.get('nombre') or 'archivo',
        max_age=0,
    )


def _agregar_adjuntos(tipo, rid, tabla, redir):
    u = g.user
    reg = _registro(tabla, rid)
    if not reg:
        abort(404)
    if not _puede_ver_operacion(u, reg.get('asesor_slug')):
        return _forbidden()
    if not _csrf_ok():
        return redirect(redir + '?err=sesion')
    err, archivos = adjuntos.leer_form(request.files.getlist('adjuntos'))
    if err:
        return redirect(redir + '?err=tipo')
    if not archivos:
        return redirect(redir + '?err=vacio')
    adjuntos.guardar(q, tipo, rid, archivos, u['user'], now_iso())
    return redirect(redir + '?ok=adj')


@app.route('/ofertas', methods=['GET', 'POST'])
@require_login
def ofertas():
    u = g.user
    err = ''
    if request.method == 'POST':
        if u['role'] == 'admin':
            return _forbidden()
        f = request.form
        tipo = f.get('tipo')
        cliente = _txt(f, 'cliente', 120)
        fecha = _txt(f, 'fecha', 10)
        ferr, archivos = adjuntos.leer_form(request.files.getlist('adjuntos'))
        if not _csrf_ok():
            err = 'La sesión expiró. Vuelve a intentar.'
        elif tipo not in ('recibida', 'realizada'):
            err = 'Indica si la oferta es recibida o realizada.'
        elif len(cliente) < 2:
            err = 'Indica el cliente.'
        elif fecha and not _fecha_valida(fecha):
            err = 'La fecha no es válida.'
        elif ferr:
            err = ferr
        else:
            oid = _insert_id(
                'INSERT INTO asesor_ofertas (asesor_slug, tipo, cliente, inmueble, monto, fecha, nota, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                (u['user'], tipo, cliente, _txt(f, 'inmueble', 160), _txt(f, 'monto', 40), fecha, (f.get('nota') or '').strip()[:400], now_iso()),
            )
            if oid and archivos:
                adjuntos.guardar(q, 'oferta', oid, archivos, u['user'], now_iso())
            try:
                import crm_write
                crm_write.insert_offer(q, {
                    'asesor_slug': u['user'], 'tipo': tipo, 'cliente': cliente,
                    'inmueble': _txt(f, 'inmueble', 160), 'monto': _txt(f, 'monto', 40),
                    'fecha': fecha, 'nota': (f.get('nota') or '').strip()[:400], 'source': 'portal',
                })
                _live_cache['t'] = 0.0
            except Exception:
                log.exception('crm oferta')
            return redirect(f'/ofertas/{oid}' if oid else f'/ofertas?t={tipo}&ok=1')
    t = (request.args.get('t') or 'todas').lower()
    # «Todas» (José, 28-nov): recibidas y realizadas/enviadas juntas, con el tipo en cada fila.
    # Sin parámetro, y al tocar «3. Ofertas», abre Todas (José, 28-nov 2:43 PM). ?t=enviadas/recibidas/realizadas siguen.
    t = ('todas' if t.startswith('toda')
         else 'realizada' if t.startswith('realizada') or t.startswith('enviada')
         else 'recibida')
    if t == 'todas':
        regs, ver_asesor = _cargar_regs('asesor_ofertas', u)
    else:
        regs, ver_asesor = _cargar_regs('asesor_ofertas', u, ' AND tipo=%s', (t,))
    avanz = _clientes_avanzados(_slugs_operacion(u))
    regs = [r for r in regs if not _oferta_avanzada(r, avanz)]
    cli, act = _clientes_estatus(u['user'])
    de_estatus = [c for c in cli if c['estatus'] in ('Oferta realizada', 'Oferta aceptada')
                  and (u['user'], _nombre_clave(c.get('nombre'))) not in avanz] if t in ('realizada', 'todas') else []
    por_nombre = {_nombre_clave(c.get('nombre')): c.get('id') for c in cli if c.get('id')}
    for r in regs:
        r['cliente_id'] = por_nombre.get(_nombre_clave(r.get('cliente'))) or ''
    filas = _ofertas_unificadas(regs, de_estatus)
    pref_cli = _txt(request.args, 'cliente', 120) if request.method == 'GET' else ''
    abrir_reg = bool(err or request.args.get('registrar') or pref_cli)
    return _hdr(render_template('ofertas.html', t=t, filas=filas, act=_fecha_corta(act), err=err,
                                ok='Oferta registrada.' if request.args.get('ok') == '1' else '', csrf=portal_lib.csrf_token(u),
                                puede=u['role'] != 'admin', ver_asesor=ver_asesor,
                                pref_cli=pref_cli, abrir_reg=abrir_reg), 400 if err else 200)


@app.get('/ofertas/<int:oid>')
@require_login
def oferta_detalle(oid):
    u = g.user
    reg = _registro('asesor_ofertas', oid)
    if not reg:
        abort(404)
    if not _puede_ver_operacion(u, reg.get('asesor_slug')):
        return _forbidden()
    ok = {'1': 'Oferta registrada.', 'adj': 'Adjunto guardado.'}.get(request.args.get('ok') or '', '')
    err = {'sesion': 'La sesión expiró. Vuelve a intentar.',
           'tipo': 'Solo se aceptan PDF e imágenes de hasta 5 MB.',
           'vacio': 'Elige al menos un archivo.'}.get(request.args.get('err') or '', '')
    avanz = _clientes_avanzados([reg.get('asesor_slug')])
    key = (reg.get('asesor_slug') or '', _nombre_clave(reg.get('cliente')))
    return _hdr(render_template(
        'oferta.html', reg=reg, adjuntos=_adjuntos_vista('oferta', oid),
        csrf=portal_lib.csrf_token(u), puede_adjuntar=True, ok=ok, err=err,
        avanzada=key in avanz, comision_id=avanz.get(key),
    ))


@app.post('/ofertas/<int:oid>/adjuntos')
@require_login
def oferta_agregar_adjuntos(oid):
    return _agregar_adjuntos('oferta', oid, 'asesor_ofertas', f'/ofertas/{oid}')


@app.get('/ofertas/<int:oid>/adjuntos/<int:aid>')
@require_login
def oferta_adjunto(oid, aid):
    return _enviar_adjunto('oferta', oid, aid, 'asesor_ofertas')


@app.post('/ofertas/<int:oid>/eliminar')
@require_login
def oferta_eliminar(oid):
    """Quita un registro (y sus adjuntos). Solo el dueño o un admin; para borrar un ejemplo de prueba."""
    u = g.user
    reg = _registro('asesor_ofertas', oid)
    if not reg:
        abort(404)
    if u['role'] != 'admin' and u['user'] != reg.get('asesor_slug'):
        return _forbidden()
    if not _csrf_ok():
        return _forbidden()
    adjuntos.borrar_de(q, 'oferta', oid)
    q('DELETE FROM asesor_ofertas WHERE id=%s', (oid,))
    tipo = reg.get('tipo') or 'recibida'
    return redirect(f"/ofertas?t={'realizadas' if tipo=='realizada' else 'recibidas'}")


@app.route('/reservas', methods=['GET', 'POST'])
@require_login
def reservas():
    u = g.user
    err = ''
    if request.method == 'POST':
        if u['role'] == 'admin':
            return _forbidden()
        f = request.form
        cliente = _txt(f, 'cliente', 120)
        fecha = _txt(f, 'fecha', 10)
        ferr, archivos = adjuntos.leer_form(request.files.getlist('adjuntos'))
        if not _csrf_ok():
            err = 'La sesión expiró. Vuelve a intentar.'
        elif len(cliente) < 2:
            err = 'Indica el cliente.'
        elif fecha and not _fecha_valida(fecha):
            err = 'La fecha no es válida.'
        elif ferr:
            err = ferr
        else:
            rid = _insert_id(
                'INSERT INTO asesor_reservas (asesor_slug, cliente, inmueble, monto, fecha, nota, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)',
                (u['user'], cliente, _txt(f, 'inmueble', 160), _txt(f, 'monto', 40), fecha, (f.get('nota') or '').strip()[:400], now_iso()),
            )
            if rid and archivos:
                adjuntos.guardar(q, 'reserva', rid, archivos, u['user'], now_iso())
            try:
                import crm_write
                crm_write.insert_reservation(q, {
                    'asesor_slug': u['user'], 'asesor_nombre': u.get('name'), 'cliente': cliente,
                    'inmueble': _txt(f, 'inmueble', 160), 'fecha': fecha, 'source': 'portal',
                })
                _live_cache['t'] = 0.0
            except Exception:
                log.exception('crm reserva')
            return redirect(f'/reservas/{rid}' if rid else '/reservas?ok=1')
    regs, ver_asesor = _cargar_regs('asesor_reservas', u)
    return _hdr(render_template(
        'reservas.html', regs=regs, err=err,
        ok='Reserva registrada.' if request.args.get('ok') == '1' else '',
        csrf=portal_lib.csrf_token(u), puede=u['role'] != 'admin', ver_asesor=ver_asesor,
    ), 400 if err else 200)


@app.get('/reservas/<int:rid>')
@require_login
def reserva_detalle(rid):
    u = g.user
    reg = _registro('asesor_reservas', rid)
    if not reg:
        abort(404)
    if not _puede_ver_operacion(u, reg.get('asesor_slug')):
        return _forbidden()
    ok = {'1': 'Reserva registrada.', 'adj': 'Adjunto guardado.'}.get(request.args.get('ok') or '', '')
    err = {'sesion': 'La sesión expiró. Vuelve a intentar.',
           'tipo': 'Solo se aceptan PDF e imágenes de hasta 5 MB.',
           'vacio': 'Elige al menos un archivo.'}.get(request.args.get('err') or '', '')
    return _hdr(render_template(
        'reserva.html', reg=reg, adjuntos=_adjuntos_vista('reserva', rid),
        csrf=portal_lib.csrf_token(u), puede_adjuntar=True, ok=ok, err=err,
    ))


@app.post('/reservas/<int:rid>/adjuntos')
@require_login
def reserva_agregar_adjuntos(rid):
    return _agregar_adjuntos('reserva', rid, 'asesor_reservas', f'/reservas/{rid}')


@app.get('/reservas/<int:rid>/adjuntos/<int:aid>')
@require_login
def reserva_adjunto(rid, aid):
    return _enviar_adjunto('reserva', rid, aid, 'asesor_reservas')


@app.post('/reservas/<int:rid>/eliminar')
@require_login
def reserva_eliminar(rid):
    u = g.user
    reg = _registro('asesor_reservas', rid)
    if not reg:
        abort(404)
    if u['role'] != 'admin' and u['user'] != reg.get('asesor_slug'):
        return _forbidden()
    if not _csrf_ok():
        return _forbidden()
    adjuntos.borrar_de(q, 'reserva', rid)
    q('DELETE FROM asesor_reservas WHERE id=%s', (rid,))
    return redirect('/reservas')



# --- 4. Comisiones (cierre → planilla → cuotas → cobros → pagos), José 28-nov-2026
def _com_alcance(u):
    """None = todo (Presidencia); lista de slugs (líder: su equipo y ella); asesor: solo él."""
    if u['role'] == 'admin':
        return None
    if u['role'] == 'lider':
        return list(portal_lib.visible_slugs(u) or [u['user']])
    return [u['user']]


def _com_gestor(u, c=None):
    """Líder (de ese asesor) o Presidencia: carga planilla, cobros y ve el reparto completo."""
    if u['role'] == 'admin':
        return True
    if u['role'] != 'lider':
        return False
    if c is None:
        return True
    vis = portal_lib.visible_slugs(u) or []
    return (c.get('asesor_slug') or '') in vis or (c.get('lider_slug') or '') == u['user']


def _com_puede_ver(u, c):
    if _com_gestor(u, c):
        return True
    return bool(c.get('asesor_slug')) and c.get('asesor_slug') == u['user']


def _com_autor():
    real = getattr(g, 'real_user', None) or g.user
    return real['user']


def _com_adj(c):
    ids_co = [x['id'] for x in c.get('cobros') or []]
    ids_pa = [x['id'] for x in c.get('pagos') or []]
    out = {}
    out.update({('comision', k): v for k, v in adjuntos.listar_conteos(q, 'comision', [c['id']]).items()})
    out.update({('com_cobro', k): v for k, v in adjuntos.listar_conteos(q, 'com_cobro', ids_co).items()})
    out.update({('com_pago', k): v for k, v in adjuntos.listar_conteos(q, 'com_pago', ids_pa).items()})
    return out


# Documentos de cada operación (José, 13-dic-2026 2:56 PM): tres botones de carga por operación abierta.
# Se guardan en operacion_adjuntos (Postgres, sobreviven al redeploy). La planilla reutiliza el tipo 'comision'.
# Orden (José, 13-dic-2026 4:23 PM): 1) documento de reserva (fija la comisión bruta y la inmobiliaria),
# 2) planilla de distribución (reparte según la reserva), 3) comprobante de transferencia (según la planilla).
# Solo cambian el orden y las etiquetas visibles; claves y tipos internos siguen igual.
COM_DOCS = (
    ('reserva', 'com_reserva', 'Documento de reserva', 'Cargar documento de reserva'),
    ('planilla', 'comision', 'Planilla de distribución', 'Cargar planilla de distribución'),
    ('transferencia', 'com_transf', 'Comprobante de transferencia', 'Cargar comprobante de transferencia'),
)
COM_DOC_TIPOS = tuple(d[1] for d in COM_DOCS)


def _com_docs_conteos(ids):
    """{comision_id: {clave: n}} para la lista (3 consultas, sin traer los archivos)."""
    out = {i: {} for i in ids}
    for clave, tipo, _t, _b in COM_DOCS:
        for k, v in adjuntos.listar_conteos(q, tipo, ids).items():
            out.setdefault(k, {})[clave] = v
    return out


def _com_docs_vista(cid):
    docs = []
    for clave, tipo, titulo, boton in COM_DOCS:
        arch = _adjuntos_vista(tipo, cid)
        docs.append({'clave': clave, 'tipo': tipo, 'titulo': titulo, 'boton': boton, 'archivos': arch, 'n': len(arch)})
    return docs


def _com_vista_asesor(c, slug):
    """Lo que ve el asesor: solo su parte. Sin líder, inmobiliaria, adelantos ni total de la comisión."""
    v = {k: c.get(k) for k in ('id', 'codigo', 'asesor_nombre', 'tipo', 'inmueble', 'cliente', 'precio',
                                'fecha_reserva', 'fecha_firma', 'estado', 'estado_clave', 'historico')}
    v['cuotas'] = [{'n': cu['n'], 'pct': cu.get('pct'), 'fecha_fmt': cu.get('fecha_fmt'), 'estado_txt': cu.get('estado_txt'),
                    'estado': cu.get('estado'), 'asesor_monto': cu.get('asesor_monto')} for cu in c.get('cuotas') or []]
    v['asesor_total'] = c.get('asesor_total')
    v['pagos'] = [p for p in c.get('pagos') or [] if p.get('beneficiario_slug') == slug]
    v['alertas'] = [a for a in c.get('alertas') or [] if a[0] in ('vencida', 'proxima')]
    return v


@app.get('/comisiones')
@require_login
def comisiones_lista():
    u = g.user
    if u['role'] not in ('admin', 'lider', 'asesor'):
        return _forbidden()
    alc = _com_alcance(u)
    rows = comisiones.listar(q, alc)
    if u['role'] == 'asesor':
        rows = [r for r in rows if r.get('asesor_slug') == u['user']]
    hoy = _hoy_caracas()
    gestor = _com_gestor(u)
    ids = [r['id'] for r in rows]
    adj = {('comision', k): v for k, v in adjuntos.listar_conteos(q, 'comision', ids).items()}
    co_ids = [x['id'] for r in rows for x in r['cobros']]
    pa_ids = [x['id'] for r in rows for x in r['pagos']]
    adj.update({('com_cobro', k): v for k, v in adjuntos.listar_conteos(q, 'com_cobro', co_ids).items()})
    adj.update({('com_pago', k): v for k, v in adjuntos.listar_conteos(q, 'com_pago', pa_ids).items()})
    for r in rows:
        comisiones.calcular(r, hoy, adj)
    if gestor:
        dc = _com_docs_conteos(ids)
        for r in rows:
            r['docs'] = dc.get(r['id'], {})
    prox = comisiones.listar_proximos(q, alc)
    # «Pendiente» y «Lo que viene» (José, 28-nov 1:56 PM). Lo que antes era alerta entra en «Pendiente».
    pendiente, viene = comisiones.agenda(rows, prox, hoy, asesor=None if gestor else u['user'])
    if not gestor:
        rows = [_com_vista_asesor(r, u['user']) for r in rows]
    t = request.args.get('t') or 'abiertas'
    abiertas = [r for r in rows if r.get('estado_clave') != 'pagada']
    pagadas = [r for r in rows if r.get('estado_clave') == 'pagada']
    filas = {'abiertas': abiertas, 'pagadas': pagadas}.get(t, rows)
    ok = {'cierre': 'Cierre registrado.', 'planilla': 'Planilla guardada.',
          'proximo': 'Próximo cierre guardado.', 'convertido': 'Cierre registrado: falta que el líder cargue la planilla.',
          'doc_planilla': 'Planilla cargada.', 'doc_transferencia': 'Comprobante de transferencia cargado.',
          'doc_reserva': 'Documento de reserva cargado.',
          }.get(request.args.get('ok') or '', '')
    return _hdr(render_template(
        'comisiones.html', filas=filas, t=t, n_abiertas=len(abiertas), n_pagadas=len(pagadas), n_todas=len(rows),
        pendiente=pendiente, viene=viene, gestor=gestor, usd=comisiones.usd, fecha_fmt=comisiones.fecha_fmt,
        fecha_corta=comisiones.fecha_corta, csrf=portal_lib.csrf_token(u) if gestor else '',
        asesores_op=_asesores_para_proximo(u) if gestor else [],
        ok=ok, err=(request.args.get('err') or '')[:200], editar=request.args.get('editar') or '',
    ))


def _com_form_ctx(u, c=None, err='', form=None):
    alc = _com_alcance(u)
    metas = [a for a in portal_lib.asesores_meta() if alc is None or a['user'] in alc]
    if u['role'] == 'admin':
        metas = list(portal_lib.asesores_meta())
    f = form or {}
    aslug = f.get('asesor') or (c or {}).get('asesor_slug') or (metas[0]['user'] if metas else '')
    sug = comisiones.siguiente_codigo(q, aslug, _nombre_asesor(aslug)) if aslug else ''
    return dict(c=c, err=err, f=f, asesores=metas, sugerido=sug,
                iniciales={a['user']: comisiones.iniciales(a['user'], a.get('name')) for a in metas},
                siguientes={a['user']: comisiones.siguiente_codigo(q, a['user'], a.get('name')) for a in metas},
                csrf=portal_lib.csrf_token(u), usd=comisiones.usd)


def _com_guardar_planilla(u, c=None):
    """Crea o completa la comisión con la planilla del líder. Devuelve (id, error)."""
    f = request.form
    aslug = (f.get('asesor') or '').strip()
    meta = portal_lib.asesor_by_user(aslug)
    if not meta:
        return None, 'Elige el asesor.'
    if u['role'] != 'admin' and aslug not in (portal_lib.visible_slugs(u) or []):
        return None, 'Ese asesor no es de tu equipo.'
    codigo = comisiones.norm_codigo(f.get('codigo'))
    err = comisiones.validar_codigo(q, codigo, aslug, meta.get('name'), excluir_id=(c or {}).get('id'))
    if err:
        return None, err
    cuotas = []
    for i in range(1, 5):
        monto = comisiones.num(f.get(f'cuota_monto_{i}'))
        if monto is None:
            continue
        fecha = (f.get(f'cuota_fecha_{i}') or '').strip()[:10]
        if fecha and not _fecha_valida(fecha):
            return None, f'La fecha de la cuota {i} no es válida.'
        cuotas.append({'n': len(cuotas) + 1, 'pct': comisiones.num(f.get(f'cuota_pct_{i}')), 'monto': monto,
                       'fecha': fecha or None,
                       'asesor': comisiones.num(f.get(f'cuota_asesor_{i}')),
                       'lider': comisiones.num(f.get(f'cuota_lider_{i}')),
                       'inmob': comisiones.num(f.get(f'cuota_inmob_{i}')),
                       'adelanto': comisiones.num(f.get(f'cuota_adelanto_{i}'))})
    if not cuotas:
        return None, 'Indica al menos una cuota con su monto.'
    rerr = comisiones.validar_reparto_estricto(cuotas, comisiones.num(f.get('monto_forrent')))
    if rerr:
        return None, rerr
    for k in ('fecha_reserva', 'fecha_firma'):
        v = (f.get(k) or '').strip()
        if v and not _fecha_valida(v):
            return None, 'Revisa las fechas de reserva y firma.'
    ferr, archivos = adjuntos.leer_form(request.files.getlist('planilla'))
    if ferr:
        return None, ferr
    tiene_pdf = c and adjuntos.listar_conteos(q, 'comision', [c['id']]).get(c['id'])
    if not archivos and not tiene_pdf:
        return None, 'Adjunta el PDF de la planilla.'
    lslug = meta.get('lider') or ''
    vals = (codigo, aslug, meta.get('name'), lslug, _nombre_asesor(lslug) if lslug else '',
            _txt(f, 'tipo', 20), _txt(f, 'inmueble', 200), _txt(f, 'cliente', 120), comisiones.num(f.get('precio')),
            (f.get('fecha_reserva') or '').strip() or None, (f.get('fecha_firma') or '').strip() or None,
            comisiones.num(f.get('comision_total')), comisiones.num(f.get('monto_forrent')),
            _txt(f, 'punta_forrent', 80), _txt(f, 'contraparte', 120), _txt(f, 'punta_contraparte', 120),
            (f.get('observaciones') or '').strip()[:2000])
    if c:
        q("""UPDATE comisiones SET codigo=%s, asesor_slug=%s, asesor_nombre=%s, lider_slug=%s, lider_nombre=%s, tipo=%s,
             inmueble=%s, cliente=%s, precio=%s, fecha_reserva=%s, fecha_firma=%s, comision_total=%s, monto_forrent=%s,
             punta_forrent=%s, contraparte=%s, punta_contraparte=%s, observaciones=%s, updated_at=%s WHERE id=%s""",
          vals + (now_iso(), c['id']))
        cid = c['id']
        q('DELETE FROM comision_cuotas WHERE comision_id=%s', (cid,))
    else:
        cid = _insert_id("""INSERT INTO comisiones (codigo, asesor_slug, asesor_nombre, lider_slug, lider_nombre, tipo, inmueble,
             cliente, precio, fecha_reserva, fecha_firma, comision_total, monto_forrent, punta_forrent, contraparte,
             punta_contraparte, observaciones, historico, creado_por, created_at)
             VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s)""", vals + (_com_autor(), now_iso()))
    for cu in cuotas:
        q("""INSERT INTO comision_cuotas (comision_id, n, pct, monto, fecha_prevista, asesor_monto, lider_monto,
             inmobiliaria_monto, adelanto) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
          (cid, cu['n'], cu['pct'], cu['monto'], cu['fecha'], cu['asesor'], cu['lider'], cu['inmob'], cu['adelanto']))
    if archivos:
        adjuntos.guardar(q, 'comision', cid, archivos, _com_autor(), now_iso())
    return cid, ''



def _asesores_para_proximo(u):
    """Asesores a los que este gestor puede cargar un próximo cierre."""
    metas = portal_lib.asesores_meta() or []
    if u['role'] == 'admin':
        return metas
    vis = set(portal_lib.visible_slugs(u) or [u['user']])
    return [a for a in metas if a.get('user') in vis]


def _com_proximo_visible(u, p):
    if not p:
        return False
    if u['role'] == 'admin':
        return True
    if u['role'] == 'lider':
        vis = portal_lib.visible_slugs(u) or []
        return (p.get('asesor_slug') or '') in vis
    return (p.get('asesor_slug') or '') == u['user']


def _proximo_de_form(f, u):
    slug = (f.get('asesor_slug') or '').strip().lower()
    meta = portal_lib.asesor_by_user(slug)
    if not meta:
        return None, 'Elige un asesor.'
    if u['role'] != 'admin' and slug not in (portal_lib.visible_slugs(u) or []):
        return None, 'No puedes cargar un cierre de ese asesor.'
    tipo = f.get('tipo') if f.get('tipo') in ('Venta', 'Alquiler') else ''
    fecha = (f.get('fecha_prevista') or '').strip()
    if not fecha or not _fecha_valida(fecha):
        return None, 'Indica la fecha prevista del cierre.'
    return {
        'asesor_slug': slug, 'asesor_nombre': meta.get('name') or slug, 'tipo': tipo,
        'inmueble': _txt(f, 'inmueble', 200), 'cliente_id': _txt(f, 'cliente_id', 80),
        'cliente': _txt(f, 'cliente', 120), 'fecha_prevista': fecha, 'nota': _txt(f, 'nota', 400),
    }, ''


@app.post('/comisiones/proximos')
@require_login
def comision_proximo_nuevo():
    u = g.user
    if not _com_gestor(u):
        return _forbidden()
    if not portal_lib.csrf_ok(u, request.form.get('csrf')):
        return redirect('/comisiones?err=' + quote('La sesión expiró. Vuelve a intentar.'))
    data, err = _proximo_de_form(request.form, u)
    if err:
        return redirect('/comisiones?err=' + quote(err))
    comisiones.upsert_proximo(q, data, now_iso(), autor=_com_autor())
    return redirect('/comisiones?ok=proximo')


@app.post('/comisiones/proximos/<int:pid>')
@require_login
def comision_proximo_editar(pid):
    u = g.user
    p = comisiones.cargar_proximo(q, pid)
    if not p or not _com_proximo_visible(u, p):
        return _forbidden()
    if not _com_gestor(u):
        return _forbidden()
    if (p.get('estado') or '') != 'proximo':
        return redirect('/comisiones?err=' + quote('Ese cierre ya se registró como comisión.'))
    if not portal_lib.csrf_ok(u, request.form.get('csrf')):
        return redirect('/comisiones?err=' + quote('La sesión expiró. Vuelve a intentar.'))
    data, err = _proximo_de_form(request.form, u)
    if err:
        return redirect(f'/comisiones?editar={pid}&err=' + quote(err))
    comisiones.actualizar_proximo(q, pid, data, now_iso())
    return redirect('/comisiones?ok=proximo')


@app.post('/comisiones/proximos/<int:pid>/cierre')
@require_login
def comision_proximo_convertir(pid):
    """Al firmar: crea la comisión sin montos (el líder carga la planilla) y cierra el próximo."""
    u = g.user
    p = comisiones.cargar_proximo(q, pid)
    if not p or not _com_proximo_visible(u, p) or not _com_gestor(u):
        return _forbidden()
    if not portal_lib.csrf_ok(u, request.form.get('csrf')):
        return redirect('/comisiones?err=' + quote('La sesión expiró. Vuelve a intentar.'))
    if (p.get('estado') or '') != 'proximo':
        if p.get('comision_id'):
            return redirect(f"/comisiones/{p['comision_id']}")
        return redirect('/comisiones')
    cid = (p.get('cliente_id') or '').strip()
    if cid:
        ex = q('SELECT id FROM comisiones WHERE cliente_id=%s', (cid,), fetch=True) or []
        if ex:
            comisiones.marcar_convertido(q, pid, ex[0]['id'], now_iso())
            return redirect(f"/comisiones/{ex[0]['id']}")
    meta = portal_lib.asesor_by_user(p.get('asesor_slug') or '') or {}
    aslug = meta.get('user') or p.get('asesor_slug') or u['user']
    lslug = meta.get('lider') or ''
    firma = (request.form.get('fecha_firma') or '').strip()
    if firma and not _fecha_valida(firma):
        return redirect('/comisiones?err=' + quote('Revisa la fecha de firma.'))
    nid = _insert_id("""INSERT INTO comisiones (codigo, asesor_slug, asesor_nombre, lider_slug, lider_nombre, tipo, inmueble,
            cliente_id, cliente, fecha_reserva, fecha_firma, observaciones, historico, creado_por, created_at)
            VALUES (NULL,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s)""",
                     (aslug, meta.get('name') or p.get('asesor_nombre') or aslug, lslug,
                      _nombre_asesor(lslug) if lslug else '', p.get('tipo') or '',
                      (p.get('inmueble') or '')[:200], cid or None, (p.get('cliente') or '')[:120],
                      None, firma or now_iso()[:10], (p.get('nota') or '')[:400], _com_autor(), now_iso()))
    comisiones.marcar_convertido(q, pid, nid, now_iso())
    return redirect(f'/comisiones/{nid}?ok=cierre')


@app.post('/admin/comisiones/proximos')
def comisiones_proximos_admin():
    """Carga o actualiza próximos cierres (idempotente por cliente_id). Orden de Presidencia / redeploy de prueba."""
    if not os.environ.get('PORTAL_SYNC_KEY'):
        return jsonify({'error': 'sync no configurado'}), 503
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    b = request.get_json(silent=True) or {}
    items = b.get('proximos') if isinstance(b.get('proximos'), list) else []
    if not items:
        return jsonify({'error': 'proximos vacío'}), 400
    now = now_iso()
    creadas, actualizadas, errores = [], [], []
    for it in items:
        if not isinstance(it, dict):
            continue
        slug = str(it.get('asesor_slug') or '').strip().lower()
        meta = portal_lib.asesor_by_user(slug)
        fecha = str(it.get('fecha_prevista') or '').strip()
        if not meta or not fecha or not _fecha_valida(fecha):
            errores.append({'cliente': it.get('cliente'), 'error': 'asesor_slug y fecha_prevista válida son obligatorios'})
            continue
        tipo = it.get('tipo') if it.get('tipo') in ('Venta', 'Alquiler') else ''
        pid, nueva = comisiones.upsert_proximo(q, {
            'asesor_slug': meta['user'], 'asesor_nombre': meta.get('name') or slug, 'tipo': tipo,
            'inmueble': str(it.get('inmueble') or '')[:200], 'cliente_id': str(it.get('cliente_id') or '')[:80],
            'cliente': str(it.get('cliente') or '')[:120], 'fecha_prevista': fecha,
            'nota': str(it.get('nota') or '')[:400],
        }, now, autor='jose')
        (creadas if nueva else actualizadas).append(pid)
    return jsonify({'ok': True, 'creadas': creadas, 'actualizadas': actualizadas, 'errores': errores,
                    'n': len(comisiones.listar_proximos(q))})


@app.route('/comisiones/nueva', methods=['GET', 'POST'])
@require_login
def comision_nueva():
    u = g.user
    if not _com_gestor(u):
        return _forbidden()
    if request.method == 'POST':
        if not _csrf_ok():
            return _hdr(render_template('comision_form.html', **_com_form_ctx(u, err='La sesión expiró. Vuelve a intentar.', form=request.form)), 400)
        cid, err = _com_guardar_planilla(u)
        if err:
            return _hdr(render_template('comision_form.html', **_com_form_ctx(u, err=err, form=request.form)), 400)
        return redirect(f'/comisiones/{cid}?ok=planilla')
    return _hdr(render_template('comision_form.html', **_com_form_ctx(u)))


@app.route('/comisiones/<int:cid>/planilla', methods=['GET', 'POST'])
@require_login
def comision_planilla(cid):
    u = g.user
    c = comisiones.cargar(q, cid)
    if not c:
        abort(404)
    if not _com_gestor(u, c):
        return _forbidden()
    if c.get('historico'):
        return redirect(f'/comisiones/{cid}')
    if request.method == 'POST':
        if not _csrf_ok():
            return _hdr(render_template('comision_form.html', **_com_form_ctx(u, c, err='La sesión expiró. Vuelve a intentar.', form=request.form)), 400)
        _, err = _com_guardar_planilla(u, c)
        if err:
            return _hdr(render_template('comision_form.html', **_com_form_ctx(u, c, err=err, form=request.form)), 400)
        return redirect(f'/comisiones/{cid}?ok=planilla')
    return _hdr(render_template('comision_form.html', **_com_form_ctx(u, c)))


@app.get('/comisiones/<int:cid>')
@require_login
def comision_detalle(cid):
    u = g.user
    c = comisiones.cargar(q, cid)
    if not c:
        abort(404)
    if not _com_puede_ver(u, c):
        return _forbidden()
    comisiones.calcular(c, _hoy_caracas(), _com_adj(c))
    gestor = _com_gestor(u, c)
    ok = {'planilla': 'Planilla guardada.', 'cobro': 'Cobro registrado.', 'llegada': 'Llegada del efectivo registrada.',
          'doc_planilla': 'Planilla cargada.', 'doc_transferencia': 'Comprobante de transferencia cargado.',
          'doc_reserva': 'Documento de reserva cargado.',
          'pago': 'Pago al asesor registrado con su comprobante.', 'cierre': 'Cierre registrado: falta que el líder cargue la planilla.'
          }.get(request.args.get('ok') or '', '')
    err = request.args.get('err') or ''
    err = {'sesion': 'La sesión expiró. Vuelve a intentar.'}.get(err, err[:200])
    ofertas_rel = _ofertas_de_cliente(c.get('asesor_slug'), c.get('cliente'))
    ctx = dict(gestor=gestor, es_admin=u['role'] == 'admin', usd=comisiones.usd, bs=comisiones.bs, ofertas_rel=ofertas_rel,
               fecha_fmt=comisiones.fecha_fmt, canales=comisiones.CANALES, canales_pago=comisiones.CANALES_PAGO,
               csrf=portal_lib.csrf_token(u), ok=ok, err=err, hoy=_hoy_caracas().isoformat(),
               titulos=comisiones.TITULO_ALERTA)
    if gestor:
        ctx['adj_planilla'] = [a for a in _adjuntos_vista('comision', cid)]
        ctx['docs'] = _com_docs_vista(cid)
        ctx['abierta'] = c.get('estado_clave') != 'pagada'
        ctx['adj_cobro'] = {co['id']: _adjuntos_vista('com_cobro', co['id']) for co in c['cobros']}
        ctx['adj_pago'] = {pa['id']: _adjuntos_vista('com_pago', pa['id']) for pa in c['pagos']}
        return _hdr(render_template('comision.html', c=c, **ctx))
    v = _com_vista_asesor(c, u['user'])
    ctx['adj_pago'] = {pa['id']: _adjuntos_vista('com_pago', pa['id']) for pa in v['pagos']}
    return _hdr(render_template('comision_asesor.html', c=v, **ctx))


@app.post('/comisiones/<int:cid>/cobros')
@require_login
def comision_cobro(cid):
    u = g.user
    c = comisiones.cargar(q, cid)
    if not c:
        abort(404)
    if not _com_gestor(u, c):
        return _forbidden()
    volver = f'/comisiones/{cid}'
    if not _csrf_ok():
        return redirect(volver + '?err=sesion')
    f = request.form
    canal = f.get('canal') or ''
    if canal not in comisiones.CANALES:
        return redirect(volver + '?err=' + quote('Canal no oficial. Solo Bancamiga Bs (Maritza), Zelle de Tara o efectivo en tránsito.'))
    fecha = (f.get('fecha') or '').strip()[:10]
    if not fecha or not _fecha_valida(fecha):
        return redirect(volver + '?err=' + quote('Indica la fecha del cobro.'))
    cuota_n = int(comisiones.num(f.get('cuota_n')) or 0) or None
    tasa = monto_bs = None
    if canal == 'bancamiga_maritza':
        monto_bs = comisiones.num(f.get('monto_bs'))
        tasa = comisiones.num(f.get('tasa_bcv'))
        if not monto_bs or not tasa:
            return redirect(volver + '?err=' + quote('En Bs indica el monto en Bs y la tasa BCV del día.'))
        monto_usd = round(monto_bs / tasa, 2)
        moneda = 'VES'
    else:
        monto_usd = comisiones.num(f.get('monto_usd'))
        moneda = 'USD'
        if not monto_usd:
            return redirect(volver + '?err=' + quote('Indica el monto en US$.'))
    # Suma estricta (José, 28-nov): cada cobro debe cuadrar exacto con lo que falta de su cuota.
    esperado = comisiones.esperado_cuota(c, cuota_n) if cuota_n else None
    if esperado is None:
        return redirect(volver + '?err=' + quote('Elige la cuota pendiente a la que corresponde el cobro.'))
    if esperado <= 0:
        return redirect(volver + '?err=' + quote(f'La cuota {cuota_n} ya está cubierta; no se registra otro cobro.'))
    if abs(monto_usd - esperado) >= 0.005 and not (moneda == 'VES' and abs(monto_usd - esperado) < 0.01):
        extra = f' ({comisiones.bs(monto_bs)} a {f.get("tasa_bcv")} Bs/US$ = {comisiones.usd(monto_usd)})' if moneda == 'VES' else ''
        return redirect(volver + '?err=' + quote(
            f'El cobro{extra} no cuadra: la cuota {cuota_n} espera {comisiones.usd(esperado)} y se indicó '
            f'{comisiones.usd(monto_usd)}. Suma estricta: no se guardó.'))
    monto_usd = esperado if moneda == 'VES' else monto_usd
    emisor = _txt(f, 'emisor', 120)
    if canal == 'zelle_tara' and not emisor:
        return redirect(volver + '?err=' + quote('Indica quién envía el Zelle (nombre del emisor).'))
    ferr, archivos = adjuntos.leer_form(request.files.getlist('comprobante'))
    if ferr:
        return redirect(volver + '?err=' + quote(ferr))
    if f.get('incluye_asesor') == '1':
        cu_as = next((x for x in c['cuotas'] if x['n'] == cuota_n), None) or {}
        if cu_as.get('asesor_monto') is None:
            return redirect(volver + '?err=' + quote(f'La cuota {cuota_n} no tiene la parte del asesor en la planilla.'))
        m_in = comisiones.num(f.get('monto_asesor'))
        if m_in is not None and comisiones._cent(m_in) != comisiones._cent(cu_as['asesor_monto']):
            return redirect(volver + '?err=' + quote(
                f"La parte del asesor no cuadra: la planilla dice {comisiones.usd(cu_as['asesor_monto'])} y se indicó "
                f"{comisiones.usd(m_in)}. Suma estricta: no se guardó."))
    estado = 'en_transito' if canal == 'efectivo_lider' else 'recibido'
    if estado == 'recibido' and not archivos:
        return redirect(volver + '?err=' + quote('Adjunta el comprobante del cobro.'))
    incluye = f.get('incluye_asesor') == '1'
    coid = _insert_id("""INSERT INTO comision_cobros (comision_id, cuota_n, canal, emisor, moneda, monto_usd, tasa_bcv, monto_bs,
            referencia, fecha, estado, incluye_asesor, nota, registrado_por, created_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                      (cid, cuota_n, canal, emisor, moneda, monto_usd, tasa, monto_bs, _txt(f, 'referencia', 80), fecha,
                       estado, 1 if incluye else 0, (f.get('nota') or '').strip()[:400], _com_autor(), now_iso()))
    if archivos:
        adjuntos.guardar(q, 'com_cobro', coid, archivos, _com_autor(), now_iso())
    if incluye:
        cu = next((x for x in c['cuotas'] if x['n'] == cuota_n), None)
        m_as = (cu or {}).get('asesor_monto')
        if m_as:
            q("""INSERT INTO comision_pagos (comision_id, cobro_id, beneficiario_slug, beneficiario, monto_usd, estado,
                 registrado_por, created_at) VALUES (%s,%s,%s,%s,%s,'pendiente',%s,%s)""",
              (cid, coid, c.get('asesor_slug'), c.get('asesor_nombre') or _nombre_asesor(c.get('asesor_slug')), m_as,
               _com_autor(), now_iso()))
    return redirect(volver + '?ok=cobro')


@app.post('/comisiones/<int:cid>/cobros/<int:coid>/llegada')
@require_login
def comision_cobro_llegada(cid, coid):
    """El efectivo en tránsito llegó a For Rent (por Zelle de Tara o Bancamiga) con su comprobante."""
    u = g.user
    c = comisiones.cargar(q, cid)
    if not c:
        abort(404)
    if not _com_gestor(u, c):
        return _forbidden()
    volver = f'/comisiones/{cid}'
    if not _csrf_ok():
        return redirect(volver + '?err=sesion')
    co = next((x for x in c['cobros'] if x['id'] == coid), None)
    if not co or co.get('estado') != 'en_transito':
        abort(404)
    f = request.form
    canal = f.get('canal') or 'zelle_tara'
    if canal not in ('zelle_tara', 'bancamiga_maritza'):
        return redirect(volver + '?err=' + quote('El efectivo debe llegar por Zelle de Tara o Bancamiga Bs.'))
    emisor = _txt(f, 'emisor', 120)
    if canal == 'zelle_tara' and not emisor:
        return redirect(volver + '?err=' + quote('Indica quién envió el Zelle (nombre del emisor).'))
    ferr, archivos = adjuntos.leer_form(request.files.getlist('comprobante'))
    if ferr or not archivos:
        return redirect(volver + '?err=' + quote(ferr or 'Adjunta el comprobante de la llegada.'))
    fecha = (f.get('fecha') or '').strip()[:10] or _hoy_caracas().isoformat()
    q("""UPDATE comision_cobros SET estado='recibido', canal=%s, emisor=%s, referencia=%s, llegada_at=%s,
         nota=COALESCE(nota,'') || %s WHERE id=%s""",
      (canal, emisor, _txt(f, 'referencia', 80), fecha, f' · Efectivo cobrado por el líder el {comisiones.fecha_fmt(co.get("fecha"))}; llegó el {comisiones.fecha_fmt(fecha)}.', coid))
    adjuntos.guardar(q, 'com_cobro', coid, archivos, _com_autor(), now_iso())
    return redirect(volver + '?ok=llegada')


@app.post('/comisiones/<int:cid>/pagos/<int:pid>/pagar')
@require_login
def comision_pago_pagar(cid, pid):
    """Presidencia cierra el pago de salida al asesor subiendo el comprobante."""
    u = g.user
    real = getattr(g, 'real_user', None) or u
    if real.get('role') != 'admin':
        return _forbidden()
    c = comisiones.cargar(q, cid)
    if not c:
        abort(404)
    volver = f'/comisiones/{cid}'
    if not portal_lib.csrf_ok(u, request.form.get('csrf')):
        return redirect(volver + '?err=sesion')
    pa = next((x for x in c['pagos'] if x['id'] == pid), None)
    if not pa or pa.get('estado') != 'pendiente':
        abort(404)
    f = request.form
    canal = f.get('canal') or ''
    if canal not in comisiones.CANALES_PAGO:
        return redirect(volver + '?err=' + quote('Indica el canal del pago.'))
    fecha = (f.get('fecha') or '').strip()[:10]
    if not fecha or not _fecha_valida(fecha):
        return redirect(volver + '?err=' + quote('Indica la fecha del pago.'))
    ferr, archivos = adjuntos.leer_form(request.files.getlist('comprobante'))
    if ferr or not archivos:
        return redirect(volver + '?err=' + quote(ferr or 'Adjunta el comprobante del pago.'))
    q("""UPDATE comision_pagos SET estado='pagado', canal=%s, tasa_bcv=%s, monto_bs=%s, referencia=%s, fecha=%s,
         pagado_por=%s, pagado_at=%s WHERE id=%s""",
      (canal, comisiones.num(f.get('tasa_bcv')), comisiones.num(f.get('monto_bs')), _txt(f, 'referencia', 80), fecha,
       real['user'], now_iso(), pid))
    adjuntos.guardar(q, 'com_pago', pid, archivos, real['user'], now_iso())
    return redirect(volver + '?ok=pago')


@app.post('/comisiones/<int:cid>/documentos/<clave>')
@require_login
def comision_documento(cid, clave):
    """Botones «Cargar planilla / comprobante de transferencia / documento de reserva» de una operación abierta.
    Mismos permisos que la planilla: líder del asesor o Presidencia."""
    u = g.user
    doc = next((d for d in COM_DOCS if d[0] == clave), None)
    if not doc:
        abort(404)
    c = comisiones.cargar(q, cid)
    if not c:
        abort(404)
    if not _com_gestor(u, c):
        return _forbidden()
    f = request.form
    vol = (f.get('volver') or '').strip()
    base = '/comisiones?t=' + ('todas' if vol == 'todas' else 'abiertas') if vol in ('abiertas', 'todas') else f'/comisiones/{cid}'

    def _vuelta(**kw):
        sep = '&' if '?' in base else '?'
        ancla = f'#com-{cid}' if base.startswith('/comisiones?') else ''
        return redirect(base + sep + '&'.join(f'{k}={quote(v)}' for k, v in kw.items()) + ancla)

    if not _csrf_ok():
        return _vuelta(err='La sesión expiró. Vuelve a intentar.')
    comisiones.calcular(c, _hoy_caracas(), _com_adj(c))
    if c.get('estado_clave') == 'pagada':
        return _vuelta(err='Esta operación ya está pagada: solo se cargan documentos en las abiertas.')
    ferr, archivos = adjuntos.leer_form(request.files.getlist('archivo'))
    if ferr:
        return _vuelta(err=ferr)
    if not archivos:
        return _vuelta(err=f'Elige el archivo para «{doc[3].replace("Cargar ", "")}».')
    adjuntos.guardar(q, doc[1], cid, archivos, _com_autor(), now_iso())
    return _vuelta(ok='doc_' + clave)


@app.get('/comisiones/<int:cid>/adjuntos/<tipo>/<int:rid>/<int:aid>')
@require_login
def comision_adjunto(cid, tipo, rid, aid):
    u = g.user
    if tipo not in ('comision', 'com_cobro', 'com_pago') + COM_DOC_TIPOS:
        abort(404)
    c = comisiones.cargar(q, cid)
    if not c:
        abort(404)
    if tipo in ('comision',) + COM_DOC_TIPOS and rid != cid:
        abort(404)
    if tipo == 'com_cobro' and not any(x['id'] == rid for x in c['cobros']):
        abort(404)
    if tipo == 'com_pago':
        pa = next((x for x in c['pagos'] if x['id'] == rid), None)
        if not pa:
            abort(404)
        if not (_com_gestor(u, c) or pa.get('beneficiario_slug') == u['user']):
            return _forbidden()
    elif not _com_gestor(u, c):
        return _forbidden()
    a = adjuntos.uno(q, tipo, rid, aid)
    if not a or a.get('datos') is None:
        abort(404)
    return send_file(io.BytesIO(bytes(a['datos'])), mimetype=a.get('mime') or 'application/octet-stream',
                     as_attachment=request.args.get('dl') == '1', download_name=a.get('nombre') or 'archivo', max_age=0)


@app.post('/asesor/asignados/<cid>/cierre')
@require_login
def asesor_cierre_cliente(cid):
    """Ficha del cliente → «Registrar cierre»: crea la comisión (sin planilla). El líder la completa."""
    cid = (cid or '').strip()[:80]
    f = request.form
    volver = (f.get('volver') or '').strip()
    if not portal_lib.csrf_ok(g.user, f.get('csrf')):
        return _ficha_redirect(volver, cid, err='La sesión expiró. Vuelve a intentar.')
    c = _cliente_visible(g.user, cid)
    if not c:
        return _panel_headers(Response('No puedes registrar el cierre de este cliente.\n', 403))
    ex = q('SELECT id FROM comisiones WHERE cliente_id=%s', (cid,), fetch=True) or []
    if ex:
        return redirect(f"/comisiones/{ex[0]['id']}")
    tipo = f.get('tipo') if f.get('tipo') in ('Venta', 'Alquiler') else ''
    if not tipo:
        return _ficha_redirect(volver, cid, err='Indica si el cierre es venta o alquiler.')
    for k in ('fecha_reserva', 'fecha_firma'):
        v = (f.get(k) or '').strip()
        if v and not _fecha_valida(v):
            return _ficha_redirect(volver, cid, err='Revisa las fechas del cierre.')
    aslug = c.get('asesor_slug') or c.get('asesor') or g.user['user']
    meta = portal_lib.asesor_by_user(aslug) or portal_lib.asesor_by_user(g.user['user']) or {}
    aslug = meta.get('user') or g.user['user']
    lslug = meta.get('lider') or ''
    nid = _insert_id("""INSERT INTO comisiones (codigo, asesor_slug, asesor_nombre, lider_slug, lider_nombre, tipo, inmueble,
            cliente_id, cliente, precio, fecha_reserva, fecha_firma, observaciones, historico, creado_por, created_at)
            VALUES (NULL,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s)""",
                     (aslug, meta.get('name') or aslug, lslug, _nombre_asesor(lslug) if lslug else '', tipo,
                      _txt(f, 'inmueble', 200) or c.get('resumen_corto') or '', cid, c.get('nombre') or '',
                      comisiones.num(f.get('precio')), (f.get('fecha_reserva') or '').strip() or None,
                      (f.get('fecha_firma') or '').strip() or None, (f.get('nota') or '').strip()[:400],
                      _com_autor(), now_iso()))
    return redirect(f'/comisiones/{nid}?ok=cierre')


@app.post('/admin/comisiones/import')
def comisiones_import():
    """Carga el historial inicial (filas del CSV + PDFs en base64). Idempotente por código."""
    if not os.environ.get('PORTAL_SYNC_KEY'):
        return jsonify({'error': 'sync no configurado'}), 503
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    import base64
    body = request.get_json(silent=True) or {}
    rows = body.get('rows')
    if not isinstance(rows, list) or not rows:
        return jsonify({'error': 'rows vacío'}), 400
    pdfs = {}
    for k, v in (body.get('pdfs') or {}).items():
        try:
            data = base64.b64decode(v)
        except Exception:
            continue
        if adjuntos.mime_de(data) == 'application/pdf' and len(data) <= adjuntos.MAX_BYTES:
            pdfs[str(k)[:120]] = data

    def _pdf(cid, nombre, data):
        if adjuntos.listar_conteos(q, 'comision', [cid]).get(cid):
            return
        adjuntos.guardar(q, 'comision', cid, [{'nombre': adjuntos.nombre_seguro(nombre, 'application/pdf'),
                                                'mime': 'application/pdf', 'tam': len(data), 'datos': data}], 'historial', now_iso())
    res = comisiones.importar_historial(q, rows, portal_lib.asesores_meta(), now_iso(), pdfs, _pdf,
                                        reemplazar=bool(body.get('reemplazar')))
    return jsonify({'ok': True, **res, 'estado': _com_estado()})


@app.post('/admin/comisiones/cierre')
def comisiones_cierre_admin():
    """Registra un cierre sin planilla (mismo resultado que «Registrar cierre» en la ficha), por orden de Presidencia.
    Sin montos: el líder carga la planilla. Idempotente por cliente_id."""
    if not os.environ.get('PORTAL_SYNC_KEY'):
        return jsonify({'error': 'sync no configurado'}), 503
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    b = request.get_json(silent=True) or {}
    cid = str(b.get('cliente_id') or '').strip()[:80]
    meta = portal_lib.asesor_by_user(str(b.get('asesor_slug') or ''))
    tipo = b.get('tipo') if b.get('tipo') in ('Venta', 'Alquiler') else ''
    if not cid or not meta or not tipo:
        return jsonify({'error': 'cliente_id, asesor_slug y tipo (Venta/Alquiler) son obligatorios'}), 400
    for k in ('fecha_reserva', 'fecha_firma'):
        if b.get(k) and not _fecha_valida(str(b[k])):
            return jsonify({'error': f'{k} inválida'}), 400
    ex = q('SELECT id FROM comisiones WHERE cliente_id=%s', (cid,), fetch=True) or []
    if ex:
        return jsonify({'ok': True, 'id': ex[0]['id'], 'creada': False, 'estado': _com_estado()})
    lslug = meta.get('lider') or ''
    nid = _insert_id("""INSERT INTO comisiones (codigo, asesor_slug, asesor_nombre, lider_slug, lider_nombre, tipo, inmueble,
            cliente_id, cliente, fecha_reserva, fecha_firma, observaciones, historico, creado_por, created_at)
            VALUES (NULL,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s)""",
                     (meta['user'], meta.get('name'), lslug, _nombre_asesor(lslug) if lslug else '', tipo,
                      str(b.get('inmueble') or '')[:200], cid, str(b.get('cliente') or '')[:120],
                      b.get('fecha_reserva') or None, b.get('fecha_firma') or None, str(b.get('nota') or '')[:400],
                      'jose', now_iso()))
    return jsonify({'ok': True, 'id': nid, 'creada': True, 'estado': _com_estado()})


def _com_estado():
    n = (q('SELECT COUNT(*) AS n FROM comisiones', fetch=True) or [{'n': 0}])[0]['n']
    nc = (q('SELECT COUNT(*) AS n FROM comision_cuotas', fetch=True) or [{'n': 0}])[0]['n']
    na = (q("SELECT COUNT(*) AS n FROM operacion_adjuntos WHERE tipo='comision'", fetch=True) or [{'n': 0}])[0]['n']
    return {'comisiones': int(n), 'cuotas': int(nc), 'planillas_pdf': int(na)}


@app.get('/admin/comisiones/import')
def comisiones_import_estado():
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    return jsonify(_com_estado())




# --- Cierres (Pendientes / Realizados), mismas reglas de comisión
@app.get('/cierres')
@require_login
def cierres():
    u = g.user
    if u['role'] == 'admin':
        items = portal_lib.load_cierres(full=True)
        for c in items:
            c['fecha_fmt'] = portal_lib.fmt_fecha(c.get('fecha') or '')
            calc = c.get('calc') or {}
            c['asesor_fmt'] = portal_lib.money(calc.get('asesor'))
            c['forrent_fmt'] = portal_lib.money(calc.get('forrent'))
            c['inmobiliaria_fmt'] = portal_lib.money(calc.get('inmobiliaria')) if 'inmobiliaria' in calc else '—'
            c['asesor_nombre'] = _nombre_asesor(c.get('asesor')) if c.get('asesor') else 'Sin asesor'
    else:
        items = _cierres_vista(u, full=u['role'] == 'lider')
    t = 'realizados' if request.args.get('t') == 'realizados' else 'pendientes'
    pend = [c for c in items if (c.get('estado_pago') or '') == 'pendiente']
    real = [c for c in items if (c.get('estado_pago') or '') in ('realizada', 'realizado', 'pagado', 'pagada', 'cobrado')]
    act = portal_lib._load('cierres.json', {}).get('actualizado') or ''
    return _hdr(render_template('cierres.html', t=t, filas=real if t == 'realizados' else pend, n_pend=len(pend), n_real=len(real),
                                act=_fecha_corta(act)))


# --- Actividades
def _destinatarios(row):
    d = (row.get('destinatarios') or '').strip()
    return [a['user'] for a in portal_lib.asesores_meta()] if d == '*' else [x for x in d.split(',') if x]


def _actividades_para(slug):
    rows = q('SELECT * FROM actividades ORDER BY fecha DESC, hora DESC, id DESC', fetch=True) or []
    return [r for r in rows if slug in _destinatarios(r)]


@app.get('/actividades')
@require_login
def actividades():
    u = g.user
    if u['role'] == 'admin':
        return redirect('/admin/actividades')
    hoy = _hoy_caracas().isoformat()
    rows = _actividades_para(u['user'])
    return _hdr(render_template('actividades.html', proximas=[r for r in rows if (r['fecha'] or '') >= hoy][::-1],
                                pasadas=[r for r in rows if (r['fecha'] or '') < hoy]))


@app.route('/admin/actividades', methods=['GET', 'POST'])
@require_admin
def admin_actividades():
    err = ''
    asesoras = portal_lib.asesores_meta()
    if request.method == 'POST':
        f = request.form
        titulo, fecha, hora = _txt(f, 'titulo', 140), _txt(f, 'fecha', 10), _txt(f, 'hora', 5)
        modalidad = f.get('modalidad')
        para = f.get('para')
        sel = [s for s in f.getlist('dest') if portal_lib.asesor_by_user(s)]
        if not _csrf_ok():
            err = 'La sesión expiró. Vuelve a intentar.'
        elif len(titulo) < 3:
            err = 'Indica el título.'
        elif not _fecha_valida(fecha):
            err = 'Indica una fecha válida.'
        elif modalidad not in ('online', 'presencial'):
            err = 'Indica la modalidad.'
        elif para != 'todas' and not sel:
            err = 'Elige al menos una asesora.'
        else:
            dest = '*' if para == 'todas' else ','.join(sel)
            lugar = _txt(f, 'enlace_lugar', 300)
            q('INSERT INTO actividades (titulo, fecha, hora, modalidad, enlace_lugar, destinatarios, creado_por, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
              (titulo, fecha, hora, modalidad, lugar, dest, g.user['user'], now_iso()))
            fecha_txt = portal_lib.fmt_fecha(fecha) + (f' a las {hora}' if hora else '')
            for s in _destinatarios({'destinatarios': dest}):
                nombre = (portal_lib.asesor_by_user(s) or {}).get('name', s).split(' ')[0]
                _correo(s, 'Tienes una nueva actividad',
                        f"Hola {nombre},\n\nTienes una nueva actividad: {titulo}\nFecha: {fecha_txt} (Caracas)\n"
                        f"Modalidad: {'En línea' if modalidad == 'online' else 'Presencial'}\n"
                        + (f"{'Enlace' if modalidad == 'online' else 'Lugar'}: {lugar}\n" if lugar else '')
                        + "\nLa ves en For Rent Online › Actividades.\n\nFor Rent Online", 'actividad_nueva')
            return redirect('/admin/actividades?ok=1')
    rows = q('SELECT * FROM actividades ORDER BY fecha DESC, hora DESC, id DESC', fetch=True) or []
    for r in rows:
        r['dest_txt'] = 'Todas' if r['destinatarios'] == '*' else ', '.join(_nombre_asesor(s).split(' ')[0] for s in _destinatarios(r))
    return _hdr(render_template('admin_actividades.html', rows=rows, asesoras=asesoras, err=err, csrf=portal_lib.csrf_token(g.user),
                                ok='Actividad creada; avisos registrados en Correos.' if request.args.get('ok') == '1' else ''), 400 if err else 200)


# --- Asignaciones nuevas -> correo (sin duplicar la rutina existente)
def revisar_asignaciones_nuevas():
    """Compara la copia de asignados con las ya notificadas. La primera vez solo marca la base (sin correos).
    ASSIGN_EMAIL_MODE=omitir (por defecto): registra 'omitido' porque la rutina de la caja ya avisa por Gmail."""
    asig, _, _ = portal_lib.load_asignados()
    vistos = {(r['asesor_slug'], r['cliente_id']) for r in (q('SELECT asesor_slug, cliente_id FROM asignaciones_notificadas', fetch=True) or [])}
    base = not vistos
    modo = (os.environ.get('ASSIGN_EMAIL_MODE') or 'omitir').lower()
    nuevos = 0
    for c in asig:
        key = (c.get('asesor') or '', str(c.get('id') or ''))
        if not all(key) or key in vistos:
            continue
        q('INSERT INTO asignaciones_notificadas (asesor_slug, cliente_id, created_at) VALUES (%s,%s,%s)', key + (now_iso(),))
        vistos.add(key)
        if base:
            continue
        nuevos += 1
        nombre = (portal_lib.asesor_by_user(key[0]) or {}).get('name', key[0]).split(' ')[0]
        cuerpo = (f"Hola {nombre},\n\nTienes una nueva asignación: {c.get('nombre') or 'cliente'}"
                  + (f" ({c.get('operacion')})" if c.get('operacion') else '') + ".\nLa ves en For Rent Online › Mis Clientes.\n\nFor Rent Online")
        if modo == 'enviar':
            _correo(key[0], 'Tienes una nueva asignación', cuerpo, 'asignacion_nueva')
        else:
            _correo(key[0], 'Tienes una nueva asignación', cuerpo, 'asignacion_nueva', estado='omitido',
                    motivo='la rutina de asignación ya envía este aviso por Gmail')
    return {'base': base, 'nuevos': nuevos}


# --- Cola de correos que envía la caja por Gmail (EMAIL_TRANSPORT=queue). Llave PORTAL_SYNC_KEY.
def _cola_vencer():
    vencidos = q('SELECT id, outbox_id FROM email_cola WHERE expira_at < %s', (datetime.now(timezone.utc).isoformat(),), fetch=True) or []
    for r in vencidos:
        if r.get('outbox_id'):
            q("UPDATE email_outbox SET estado=%s, motivo=%s WHERE id=%s", ('vencido', 'no se envió antes de vencer', r['outbox_id']))
        q('DELETE FROM email_cola WHERE id=%s', (r['id'],))
    return len(vencidos)


@app.get('/admin/correos/cola')
def correos_cola_listar():
    if not os.environ.get('PORTAL_SYNC_KEY'):
        return jsonify({'error': 'sync no configurado'}), 503
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    vencidos = _cola_vencer()
    rows = q('SELECT id, envio_to, asunto, cuerpo, html, evento, modo, created_at, expira_at FROM email_cola ORDER BY id ASC LIMIT 50',
             fetch=True) or []
    resp = jsonify({'modo': notif.mode(), 'transporte': notif.transport(),
                    'test_to': (os.environ.get('EMAIL_TEST_TO') or '').strip(), 'vencidos': vencidos,
                    'items': [{'id': r['id'], 'to': r['envio_to'], 'subject': r['asunto'], 'body': r['cuerpo'],
                               'html': r['html'], 'evento': r['evento'], 'modo': r['modo'],
                               'created_at': r['created_at'], 'expira_at': r['expira_at']} for r in rows]})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.post('/admin/correos/cola/<int:cid>')
def correos_cola_marcar(cid):
    if not os.environ.get('PORTAL_SYNC_KEY'):
        return jsonify({'error': 'sync no configurado'}), 503
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    body = request.get_json(silent=True) or {}
    est = (body.get('estado') or '').strip().lower()
    if est not in ('enviado', 'error'):
        return jsonify({'error': 'estado debe ser enviado o error'}), 400
    rows = q('SELECT id, outbox_id, modo FROM email_cola WHERE id=%s', (cid,), fetch=True) or []
    if not rows:
        return jsonify({'error': 'no está en la cola'}), 404
    r = rows[0]
    if est == 'enviado':
        final = 'enviado_prueba' if r.get('modo') == 'test' else 'enviado'
        motivo = ('gmail ' + str(body.get('ref') or ''))[:120].strip()
    else:
        final, motivo = 'error', ('caja: ' + str(body.get('motivo') or ''))[:200]
    if r.get('outbox_id'):
        q('UPDATE email_outbox SET estado=%s, motivo=%s WHERE id=%s', (final, motivo, r['outbox_id']))
    q('DELETE FROM email_cola WHERE id=%s', (cid,))  # el cuerpo (con el enlace) no se queda guardado
    return jsonify({'ok': True, 'estado': final})


@app.route('/admin/correos', methods=['GET', 'POST'])
@require_admin
def admin_correos():
    res = None
    if request.method == 'POST':
        if not _csrf_ok():
            abort(400)
        res = revisar_asignaciones_nuevas()
    rows = q('SELECT id, to_slug, to_addr, asunto, evento, estado, motivo, created_at FROM email_outbox ORDER BY id DESC LIMIT 200', fetch=True) or []
    for r in rows:
        r['cuando'] = _fmt_time(r['created_at'])
    return _hdr(render_template('admin_correos.html', rows=rows, modo=notif.mode(), res=res, csrf=portal_lib.csrf_token(g.user)))


def _fuera_de_horario(dt_caracas):
    return not (8 <= dt_caracas.hour < 20)


def maybe_auto_reply(wa_id, pnid):
    """Una vez por contacto por noche (reemplaza al workflow de GHL «fuera de horario»; queda auto=1)."""
    if os.environ.get('AUTO_REPLY_ENABLED') != '1' or not wa_id: return
    tok, pid, txt = os.environ.get('META_WA_TOKEN'), os.environ.get('WA_PHONE_NUMBER_ID') or pnid, os.environ.get('AUTO_REPLY_TEXT')
    if not (tok and pid and txt): log.warning('Auto-respuesta activada pero faltan META_WA_TOKEN/AUTO_REPLY_TEXT'); return
    now = datetime.now(CARACAS)
    if not _fuera_de_horario(now): return
    inicio = now.replace(hour=20, minute=0, second=0, microsecond=0)  # la noche empieza 8 p. m. Caracas
    if now.hour < 20: inicio -= timedelta(days=1)
    corte_utc = inicio.astimezone(timezone.utc).isoformat()
    ya = q("SELECT 1 FROM wa_events WHERE kind='outbound' AND auto=1 AND wa_id=%s AND ts >= %s LIMIT 1", (wa_id, corte_utc), fetch=True)
    if ya: return
    ver = os.environ.get('GRAPH_VERSION', 'v27.0')
    body = json.dumps({'messaging_product': 'whatsapp', 'recipient_type': 'individual', 'to': wa_id,
                       'type': 'text', 'text': {'preview_url': False, 'body': txt}}).encode()
    req = urllib.request.Request(f'https://graph.facebook.com/{ver}/{pid}/messages', data=body, method='POST',
                                 headers={'Authorization': 'Bearer ' + tok, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            wamid = (json.loads(r.read()).get('messages') or [{}])[0].get('id')
        insert_event(kind='outbound', wamid=wamid, wa_id=wa_id, direction='outbound', msg_type='text', text=txt,
                     ts=now_iso(), status='', auto=1, source='auto_fuera_horario', data={})
        log.info('Auto-respuesta fuera de horario enviada')
    except Exception as e:
        log.error('Auto-respuesta falló: %s', type(e).__name__)


# ---------------------------------------------------------------- Carga única de inmuebles (PRUEBA)
CARGA_ROLES = ('asesor', 'lider', 'admin')
REVISION_ROLES = ('admin', 'inventario')
CARGA_REQ_MAX = 50 * 1024 * 1024


def _carga_mia(cid):
    c = carga.una(q, cid)
    if not c or c['asesor_slug'] != g.user['user']:
        abort(404)
    return c


@app.get('/mis-inmuebles', endpoint='carga_mias')
@require_roles(*CARGA_ROLES)
def carga_mias():
    filas = carga.de_asesor(q, g.user['user'])
    for c in filas:
        c['n_fotos'] = len(carga.fotos(q, c['id']))
    msg = {'enviada': 'Enviado a Inventario para revisión.', 'guardado': 'Guardado.'}.get(request.args.get('ok') or '', '')
    return _hdr(render_template('carga_lista.html', filas=filas, ok=msg, csrf=portal_lib.csrf_token(g.user)))


@app.post('/mis-inmuebles/nuevo', endpoint='carga_nueva')
@require_roles(*CARGA_ROLES)
def carga_nueva():
    if not _csrf_ok():
        return redirect('/mis-inmuebles')
    if not _idem_claim(g.user['user'], 'carga_nueva'):
        return redirect('/mis-inmuebles')
    return redirect(f'/mis-inmuebles/{carga.crear(q, g.user)}/paso/1')


def _carga_paso_render(c, paso, err='', status=200):
    fts = carga.fotos(q, c['id'])
    zonas = sorted(set(carga.catalogo().get('zonas', {})) | {it.get('zona') for g_ in ('propio', 'alianza')
                   for it in (_inventario().get('grupos') or {}).get(g_) or [] if it.get('zona')}, key=str.lower)
    return _hdr(render_template('carga_paso.html', c=c, paso=paso, err=err, fotos=fts, zonas=zonas,
                                tipos=list(carga.TIPOS), operaciones=carga.OPERACIONES, municipios=carga.MUNICIPIOS,
                                estados_fisicos=list(carga.ESTADO_FISICO), fotos_min=carga.FOTOS_MIN, fotos_max=carga.FOTOS_MAX,
                                foto_mb=carga.FOTO_MAX_BYTES // (1024 * 1024), falta=carga.faltantes(c, len(fts)),
                                editable=carga.editable(c, g.user), csrf=portal_lib.csrf_token(g.user)), status)


@app.get('/mis-inmuebles/<int:cid>/paso/<int:paso>', endpoint='carga_paso')
@require_roles(*CARGA_ROLES)
def carga_paso(cid, paso):
    c = _carga_mia(cid)
    return _carga_paso_render(c, min(max(paso, 1), 4))


@app.post('/mis-inmuebles/<int:cid>/paso/<int:paso>', endpoint='carga_paso_guardar')
@require_roles(*CARGA_ROLES)
def carga_paso_guardar(cid, paso):
    c = _carga_mia(cid)
    paso = min(max(paso, 1), 4)
    if not _csrf_ok():
        return _carga_paso_render(c, paso, 'La sesión expiró. Vuelve a intentar.', 400)
    if not carga.editable(c, g.user):
        return _carga_paso_render(c, paso, 'Esta ficha ya fue enviada y no se puede editar.', 409)
    carga.guardar_paso(q, c, paso, request.form, g.user)
    sig = paso + 1 if request.form.get('ir') == 'siguiente' and paso < 4 else (paso - 1 if request.form.get('ir') == 'atras' and paso > 1 else paso)
    return redirect(f'/mis-inmuebles/{cid}/paso/{sig}')


@app.post('/mis-inmuebles/<int:cid>/fotos', endpoint='carga_fotos_subir')
@require_roles(*CARGA_ROLES)
def carga_fotos_subir(cid):
    c = _carga_mia(cid)
    if (request.content_length or 0) > CARGA_REQ_MAX:
        return _carga_paso_render(c, 4, 'Demasiado peso en un solo envío. Sube menos fotos a la vez.', 413)
    if not _csrf_ok():
        return _carga_paso_render(c, 4, 'La sesión expiró. Vuelve a intentar.', 400)
    if not carga.editable(c, g.user):
        return _carga_paso_render(c, 4, 'Esta ficha ya fue enviada y no se puede editar.', 409)
    errores, n = [], 0
    for fs in request.files.getlist('fotos')[:carga.FOTOS_MAX]:
        data = fs.read(carga.FOTO_MAX_BYTES + 1)
        if not data:
            continue
        fid, e = carga.agregar_foto(q, c, data, fs.filename, g.user)
        if e:
            errores.append(f'{(fs.filename or "foto")[:40]}: {e}')
        else:
            n += 1
    if n:
        carga.log_evento(q, cid, 'fotos_subidas', g.user['user'], {'n': n})
    if errores:
        return _carga_paso_render(carga.una(q, cid), 4, ' · '.join(errores[:4]), 400)
    return redirect(f'/mis-inmuebles/{cid}/paso/4')


@app.post('/mis-inmuebles/<int:cid>/fotos/<int:fid>/quitar', endpoint='carga_foto_quitar')
@require_roles(*CARGA_ROLES)
def carga_foto_quitar(cid, fid):
    c = _carga_mia(cid)
    if _csrf_ok() and carga.editable(c, g.user):
        carga.quitar_foto(q, c, fid, g.user)
    return redirect(f'/mis-inmuebles/{cid}/paso/4')


@app.post('/mis-inmuebles/<int:cid>/enviar', endpoint='carga_enviar')
@require_roles(*CARGA_ROLES)
def carga_enviar(cid):
    c = _carga_mia(cid)
    if not _csrf_ok():
        return _carga_paso_render(c, 4, 'La sesión expiró. Vuelve a intentar.', 400)
    if not carga.editable(c, g.user):
        return redirect('/mis-inmuebles')
    falta = carga.faltantes(c, len(carga.fotos(q, cid)))
    if falta:
        return _carga_paso_render(c, 4, 'Falta: ' + ', '.join(falta), 400)
    if not _idem_claim(g.user['user'], f'carga_enviar_{cid}'):
        return redirect('/mis-inmuebles?ok=enviada')
    q('UPDATE carga_inmuebles SET estado=%s, enviada_at=%s, updated_at=%s WHERE id=%s', ('enviada', now_iso(), now_iso(), cid))
    carga.log_evento(q, cid, 'enviada', g.user['user'])
    return redirect('/mis-inmuebles?ok=enviada')


@app.get('/carga/foto/<int:fid>', endpoint='carga_foto')
@require_login
def carga_foto(fid):
    f = carga.foto(q, fid)
    if not f:
        abort(404)
    c = carga.una(q, f['carga_id'])
    if g.user['role'] not in REVISION_ROLES and (not c or c['asesor_slug'] != g.user['user']):
        abort(404)
    r = make_response(bytes(f['datos']))
    r.headers['Content-Type'] = f['mime']
    r.headers['Cache-Control'] = 'private, max-age=86400'
    r.headers['X-Content-Type-Options'] = 'nosniff'
    return r


@app.get('/inventario/cola', endpoint='carga_cola')
@require_roles(*REVISION_ROLES)
def carga_cola():
    pend = carga.cola(q, ('enviada',))
    otras = [c for c in carga.todas(q) if c['estado'] in ('aprobada', 'devuelta', 'rechazada')][:30]
    for c in pend + otras:
        fts = carga.fotos(q, c['id'])
        c['n_fotos'], c['foto1'] = len(fts), (fts[0]['id'] if fts else None)
        c['asesora'] = _nombre_asesor(c['asesor_slug'])
    ok = {'aprobada': 'Aprobada. Wasi en modo prueba (no se escribió): payload registrado.',
          'devuelta': 'Devuelta a la asesora con tu nota.', 'rechazada': 'Rechazada (queda en el historial).'}.get(request.args.get('ok') or '', '')
    return _hdr(render_template('carga_cola.html', pend=pend, otras=otras, ok=ok, modo=carga.modo_wasi()))


def _carga_inventario_items():
    # Cruce interno de duplicados: incluye la red para no cargar de nuevo un aviso de otra inmobiliaria.
    # No se muestra en pantallas; esas leen _inventario() (solo propio y alianza).
    gr = _inventario_raw().get('grupos') or {}
    return list(gr.get('propio') or []) + list(gr.get('alianza') or []) + list(gr.get('red') or [])


@app.get('/inventario/cola/<int:cid>', endpoint='carga_revisar')
@require_roles(*REVISION_ROLES)
def carga_revisar(cid, err='', status=200):
    c = carga.una(q, cid)
    if not c:
        abort(404)
    fts = carga.fotos(q, cid)
    dups = carga.duplicados(c, _carga_inventario_items(), carga.todas(q))
    plan = c.get('wasi_payload') or carga.payload_wasi(c, len(fts))
    hist = []
    for e in q('SELECT * FROM carga_log WHERE carga_id=%s ORDER BY id', (cid,), fetch=True) or []:
        try:
            cuando = datetime.fromisoformat(e['at']).astimezone(CARACAS).strftime('%d/%m %H:%M')
        except (TypeError, ValueError):
            cuando = str(e['at'])[:16]
        hist.append({'at': cuando, 'evento': e['evento'], 'por': e['por']})
    return _hdr(render_template('carga_revisar.html', c=c, fotos=fts, dups=dups, plan=plan, asesora=_nombre_asesor(c['asesor_slug']),
                                falta=carga.faltantes(c, len(fts)), portales=carga.PORTALES_WASI,
                                defecto=carga.PORTALES_WASI_DEFECTO, modo=carga.modo_wasi(), err=err,
                                log=hist, plan_json=json.dumps(plan['pasos'][0], ensure_ascii=False, indent=2),
                                csrf=portal_lib.csrf_token(g.user)), status)


@app.post('/inventario/cola/<int:cid>/decidir', endpoint='carga_decidir')
@require_roles(*REVISION_ROLES)
def carga_decidir(cid):
    c = carga.una(q, cid)
    if not c:
        abort(404)
    if not _csrf_ok():
        return carga_revisar(cid, 'La sesión expiró. Vuelve a intentar.', 400)
    if c['estado'] != 'enviada':
        return carga_revisar(cid, 'Esta ficha ya fue decidida.', 409)
    accion, nota = request.form.get('accion'), carga._txt(request.form.get('nota'), 600)
    if accion not in ('aprobar', 'devolver', 'rechazar'):
        return carga_revisar(cid, 'Acción no válida.', 400)
    if accion in ('devolver', 'rechazar') and not nota:
        return carga_revisar(cid, 'Escribe una nota para la asesora.', 400)
    if not _idem_claim(g.user['user'], f'carga_decidir_{cid}'):
        return redirect('/inventario/cola')
    nuevo = {'aprobar': 'aprobada', 'devolver': 'devuelta', 'rechazar': 'rechazada'}[accion]
    q('UPDATE carga_inmuebles SET estado=%s, revisado_por=%s, revisado_at=%s, nota_revision=%s, updated_at=%s WHERE id=%s',
      (nuevo, g.user['user'], now_iso(), nota, now_iso(), cid))
    carga.log_evento(q, cid, nuevo, g.user['user'], {'nota': nota} if nota else None)
    if accion == 'aprobar':
        c = carga.una(q, cid)
        fts = carga.fotos(q, cid, con_datos=True)
        portales_sel = [int(x) for x in request.form.getlist('portales') if x.isdigit() and int(x) in carga.PORTALES_WASI]
        carga.publicar_wasi(q, c, fts, portales_sel, g.user, log=log)
        try:   # borrador en el planificador propio para Mercadeo (sin cuentas ni fecha; no publica)
            media = [f'media:{planif.guardar_media(q, bytes(f["datos"]), f["mime"], f["nombre"] or "foto", g.user)}'
                     for f in fts[:10] if f['mime'] in ('image/jpeg', 'image/png')]
            pid = planif.crear(q, {'estado': 'Borrador', 'texto': carga.texto_social(c), 'media': media, 'cuentas': [],
                                   'local': '', 'utc': ''}, g.user)
            q('UPDATE carga_inmuebles SET social_post_id=%s WHERE id=%s', (pid, cid))
            carga.log_evento(q, cid, 'borrador_planificador', g.user['user'], {'post': pid, 'fotos': len(media)})
        except Exception:
            log.exception('carga: borrador planificador')
    return redirect('/inventario/cola?ok=' + nuevo)


@app.get('/inventario/cola/<int:cid>/kit', endpoint='carga_kit')
@require_roles(*REVISION_ROLES)
def carga_kit(cid):
    c = carga.una(q, cid)
    if not c or c['estado'] != 'aprobada':
        abort(404)
    kits = [carga.kit(c, p) for p in carga.PORTALES_MANUALES if not (p == 'rex' and c['datos'].get('origen') != 'propia')]
    return _hdr(render_template('carga_kit.html', c=c, kits=kits, fotos=carga.fotos(q, cid),
                                nombres={p['key']: p['nombre'] for p in portales.PORTALES} | {'encuadras': 'Encuadras'}))


def _agentiz_feed():
    cs = [c for c in carga.todas(q) if c['estado'] == 'aprobada']
    for c in cs:
        c['_fotos'] = carga.fotos(q, c['id'])
    contacto = {'empresa': 'For Rent Inmobiliaria', 'codigo': '58', 'telefono': os.environ.get('AGENTIZ_TELEFONO', '4242294196')}
    return carga.agentiz_xml(cs, contacto, foto_url=lambda f: f.get('wasi_url') or None)


@app.get('/inventario/agentiz.xml', endpoint='carga_agentiz')
@require_roles(*REVISION_ROLES)
def carga_agentiz():
    return Response(_agentiz_feed(), mimetype='application/xml')


_FEED_AGENTIZ = 'feed_agentiz.json'


def _feed_agentiz_guardado():
    r = q('SELECT datos FROM portal_datos WHERE nombre = %s', (_FEED_AGENTIZ,), fetch=True) or []
    if not r:
        return None
    d = r[0]['datos']
    return json.loads(d) if isinstance(d, str) else d


def _feed_agentiz_token_ok(t):
    tok = os.environ.get('AGENTIZ_FEED_TOKEN', '').strip()
    return bool(tok) and hmac.compare_digest(str(t or '').encode(), tok.encode())


def _feed_agentiz_respuesta():
    d = _feed_agentiz_guardado()
    if not d or not d.get('xml'):
        abort(404)
    resp = Response(d['xml'], mimetype='application/xml')
    resp.headers['Cache-Control'] = 'private, max-age=300'
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return resp


@app.get('/feeds/agentiz.xml')
def feed_agentiz_publico():
    """Feed para Agentiz con las propiedades propias de la API de Wasi (lo empuja la caja; ver agentiz_feed.py).
    Apagado si no hay AGENTIZ_FEED_TOKEN; exige ?t=<token>."""
    if not _feed_agentiz_token_ok(request.args.get('t')):
        abort(404)
    return _feed_agentiz_respuesta()


@app.get('/feeds/agentiz/<token>.xml')
def feed_agentiz_publico_ruta(token):
    """Misma salida con el token en la ruta (por si Agentiz no acepta parámetros en la URL del feed)."""
    if not _feed_agentiz_token_ok(token):
        abort(404)
    return _feed_agentiz_respuesta()


@app.post('/admin/feeds/agentiz')
def feed_agentiz_empujar():
    """La caja empuja el XML generado desde la API de Wasi. Misma llave que /admin/portal-sync. Valida antes de guardar."""
    if not os.environ.get('PORTAL_SYNC_KEY'):
        return jsonify({'error': 'sync no configurado'}), 503
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    import agentiz_feed
    body = request.get_json(silent=True) or {}
    xml = body.get('xml')
    if not isinstance(xml, str) or len(xml) > 5_000_000:
        return jsonify({'error': 'falta xml'}), 400
    errs = agentiz_feed.validar_xml(xml)
    if errs:
        return jsonify({'error': 'xml inválido', 'errores': errs[:20]}), 422
    n = xml.count('<ad>')
    prev = _feed_agentiz_guardado() or {}
    if not n or (prev.get('n') and n < int(prev['n']) // 2):
        return jsonify({'error': f'{n} anuncios contra {prev.get("n")}; rechazado'}), 409
    act = datetime.now(timezone.utc).isoformat()
    d = {'xml': xml, 'n': n, 'actualizado': act, 'incluidos': body.get('incluidos') or [], 'omitidos': body.get('omitidos') or []}
    if IS_PG:
        q("""INSERT INTO portal_datos (nombre, datos, actualizado) VALUES (%s, %s, %s)
             ON CONFLICT (nombre) DO UPDATE SET datos = EXCLUDED.datos, actualizado = EXCLUDED.actualizado""", (_FEED_AGENTIZ, d, act))
    else:
        q('INSERT OR REPLACE INTO portal_datos (nombre, datos, actualizado) VALUES (%s, %s, %s)', (_FEED_AGENTIZ, d, act))
    _live_cache['t'] = 0.0
    return jsonify({'ok': True, 'anuncios': n, 'actualizado': act, 'token_configurado': bool(os.environ.get('AGENTIZ_FEED_TOKEN', '').strip())})


@app.get('/admin/feeds/agentiz')
def feed_agentiz_estado():
    """Estado del feed (sin el XML) para la caja. Misma llave."""
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    d = _feed_agentiz_guardado() or {}
    return jsonify({'anuncios': d.get('n', 0), 'actualizado': d.get('actualizado'), 'incluidos': d.get('incluidos', []),
                    'omitidos': d.get('omitidos', []), 'token_configurado': bool(os.environ.get('AGENTIZ_FEED_TOKEN', '').strip())})


# --- Feed Trovit para Bienes Online (solo propios permitidos; la caja lo genera desde Wasi y lo empuja) ---
_FEED_TROVIT = 'feed_trovit_bienesonline.json'


def _feed_trovit_guardado():
    r = q('SELECT datos FROM portal_datos WHERE nombre = %s', (_FEED_TROVIT,), fetch=True) or []
    if not r:
        return None
    d = r[0]['datos']
    return json.loads(d) if isinstance(d, str) else d


@app.get('/feeds/bienesonline-trovit.xml')
def feed_trovit_publico():
    """XML Trovit para la importación de Bienes Online. Público (solo datos de ficha + contacto de la empresa);
    404 mientras la caja no haya empujado nada."""
    d = _feed_trovit_guardado()
    if not d or not d.get('xml'):
        abort(404)
    resp = Response(d['xml'], mimetype='application/xml')
    resp.headers['Cache-Control'] = 'public, max-age=300'
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return resp


@app.post('/admin/feeds/trovit')
def feed_trovit_empujar():
    """La caja empuja el XML Trovit generado desde la API de Wasi. Misma llave que /admin/portal-sync. Valida antes de guardar."""
    if not os.environ.get('PORTAL_SYNC_KEY'):
        return jsonify({'error': 'sync no configurado'}), 503
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    import trovit_feed
    body = request.get_json(silent=True) or {}
    xml = body.get('xml')
    if not isinstance(xml, str) or len(xml) > 5_000_000:
        return jsonify({'error': 'falta xml'}), 400
    errs = trovit_feed.validar_xml(xml)
    if errs:
        return jsonify({'error': 'xml inválido', 'errores': errs[:20]}), 422
    n = xml.count('<ad>')
    prev = _feed_trovit_guardado() or {}
    if not n or (prev.get('n') and n < int(prev['n']) // 2):
        return jsonify({'error': f'{n} anuncios contra {prev.get("n")}; rechazado'}), 409
    act = datetime.now(timezone.utc).isoformat()
    d = {'xml': xml, 'n': n, 'actualizado': act, 'incluidos': body.get('incluidos') or [], 'omitidos': body.get('omitidos') or []}
    if IS_PG:
        q("""INSERT INTO portal_datos (nombre, datos, actualizado) VALUES (%s, %s, %s)
             ON CONFLICT (nombre) DO UPDATE SET datos = EXCLUDED.datos, actualizado = EXCLUDED.actualizado""", (_FEED_TROVIT, d, act))
    else:
        q('INSERT OR REPLACE INTO portal_datos (nombre, datos, actualizado) VALUES (%s, %s, %s)', (_FEED_TROVIT, d, act))
    return jsonify({'ok': True, 'anuncios': n, 'actualizado': act})


@app.get('/admin/feeds/trovit')
def feed_trovit_estado():
    """Estado del feed Trovit (sin el XML) para la caja. Misma llave."""
    if not _sync_key_ok():
        return jsonify({'error': 'forbidden'}), 403
    d = _feed_trovit_guardado() or {}
    return jsonify({'anuncios': d.get('n', 0), 'actualizado': d.get('actualizado'), 'incluidos': d.get('incluidos', []),
                    'omitidos': d.get('omitidos', [])})


def _cred_row(slug):
    return passwords.get_credential(q, slug)


portal_lib.set_credential_getter(_cred_row)
init_db()


_sync_lock_fd = None


def _soy_worker_de_sync():
    """Un solo worker del proceso gunicorn corre el hilo (lock de archivo no bloqueante)."""
    global _sync_lock_fd
    if _sync_lock_fd is not None:
        return True
    path = os.environ.get('GHL_SYNC_LOCK_PATH') or '/tmp/forrent-ghl-sync.lock'
    fd = None
    try:
        import fcntl
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        if fd is not None:
            os.close(fd)
        return False
    except (OSError, ImportError):
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        return True
    _sync_lock_fd = fd
    return True


def _arrancar_sync_fondo():
    if not _soy_worker_de_sync():
        return False

    def factory():
        return (q_fondo,)

    ghl_sync.iniciar_fondo(factory, insert_event=insert_event, is_pg=IS_PG, on_change=_invalidar_lista)
    clientes_sync.iniciar_fondo(factory, is_pg=IS_PG, invalidate=lambda: _live_cache.__setitem__('t', 0.0))
    return True


_arrancar_sync_fondo()


# ---------------------------------------------------------------- Avisos push al asesor (Web Push, PWA)
_push_lock = threading.Lock()


def _push_revisar():
    """Avisa a los dispositivos del asesor de las asignaciones nuevas. Nunca rompe quien la llama."""
    try:
        with _push_lock:
            asig, _, _ = portal_lib.load_asignados()
            res = push.revisar_asignaciones(q, asig, ahora=now_iso())
        return {k: res[k] for k in ('base', 'nuevos', 'enviados', 'codigos')}
    except Exception:
        log.exception('push revisar')
        return None


def _push_post_pasada():
    if push.activo():
        _live_cache['t'] = 0.0
        _push_revisar()


clientes_sync.post_pasada = _push_post_pasada


def _push_puede(u):
    """Quién ve el aviso de activación: asesores y líderes con su propia sesión. El admin que mira «como» una
    asesora no activa sus avisos en producción (se suscribiría su propio teléfono); en la copia de prueba sí."""
    if not u or u.get('role') in ('mercadeo', 'inventario'):
        return False
    if getattr(g, 'view_as', None):
        return bool(os.environ.get('PORTAL_COPIA_PRUEBA', '').strip())
    return u.get('role') != 'admin'


@app.context_processor
def _push_ctx():
    u = getattr(g, 'user', None)
    ok = bool(push.activo() and _push_puede(u))
    return {'push_mostrar': ok, 'push_pub': push.public_key() if ok else '',
            'push_csrf': portal_lib.csrf_token(u) if ok else ''}


@app.get('/sw.js')
def service_worker_js():
    """Service worker solo de avisos push (sin caché ni fetch). Siempre se revalida."""
    try:
        with open(os.path.join(app.static_folder, 'sw.js'), 'rb') as fh:
            cuerpo = fh.read()
    except OSError:
        abort(404)
    r = Response(cuerpo, mimetype='application/javascript')
    r.headers['Cache-Control'] = 'no-cache, max-age=0'
    r.headers['Service-Worker-Allowed'] = '/'
    return r


@app.post('/push/suscribir')
@require_login
def push_suscribir():
    u = g.user
    if not push.activo() or not _push_puede(u):
        return jsonify({'ok': False, 'error': 'no disponible'}), 403
    if not _csrf_ok():
        return jsonify({'ok': False, 'error': 'sesion'}), 400
    try:
        sub = json.loads(request.form.get('sub') or '{}')
    except ValueError:
        sub = None
    if not push.suscribir(q, u['user'], sub, request.headers.get('User-Agent', ''), now_iso()):
        return jsonify({'ok': False, 'error': 'suscripcion invalida'}), 400
    # Primera suscripción: la base de asignaciones ya vistas queda marcada para no avisar de lo anterior.
    _push_revisar()
    return jsonify({'ok': True, 'dispositivos': push.n_dispositivos(q, u['user'])})


@app.post('/push/baja')
@require_login
def push_baja():
    u = g.user
    if not _csrf_ok():
        return jsonify({'ok': False, 'error': 'sesion'}), 400
    push.desuscribir(q, u['user'], request.form.get('endpoint') or '')
    return jsonify({'ok': True})


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 8000)))
