"""Usuario inactivo: sin acceso a For Rent Online (José, 7-dic-2026).

Tabla aditiva portal_usuarios_inactivos. Una fila con inactivo=1 bloquea el login, cierra la sesión
existente (cookie) y no manda correos de «olvidé mi contraseña» ni avisos push. No borra al usuario,
no toca su contraseña ni sus clientes: siguen contando en los reportes. Reactivar = inactivo=0.
"""
from __future__ import annotations

from datetime import datetime, timezone

MSG_INACTIVO = 'Usuario Inactivo'

# No se puede dejar sin acceso a la administración.
PROTEGIDOS = frozenset({'jose'})


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def init(q):
    q("""CREATE TABLE IF NOT EXISTS portal_usuarios_inactivos (
        user_slug TEXT PRIMARY KEY,
        inactivo INTEGER NOT NULL DEFAULT 1,
        motivo TEXT,
        updated_at TEXT NOT NULL,
        updated_by TEXT)""")


def _slug(s):
    return (s or '').strip().lower()


def esta_inactivo(q, slug) -> bool:
    slug = _slug(slug)
    if not slug or slug in PROTEGIDOS:
        return False
    try:
        rows = q('SELECT inactivo FROM portal_usuarios_inactivos WHERE user_slug=%s', (slug,), fetch=True) or []
    except Exception:
        return False  # si la tabla no está, nadie queda bloqueado
    if not rows:
        return False
    try:
        return int(rows[0]['inactivo'] or 0) == 1
    except (TypeError, ValueError, KeyError):
        return False


def listar(q):
    rows = q('SELECT user_slug, inactivo, motivo, updated_at, updated_by FROM portal_usuarios_inactivos ORDER BY user_slug',
             fetch=True) or []
    out = []
    for r in rows:
        out.append({
            'user': r['user_slug'],
            'inactivo': bool(int(r['inactivo'] or 0)),
            'motivo': r.get('motivo') or '',
            'updated_at': r.get('updated_at') or '',
            'updated_by': r.get('updated_by') or '',
        })
    return out


def fijar(q, slug, inactivo, *, motivo='', por=''):
    """Marca o reactiva. Devuelve (ok, error)."""
    slug = _slug(slug)
    if not slug:
        return False, 'Falta el usuario.'
    if slug in PROTEGIDOS and inactivo:
        return False, 'No se puede inactivar a la administración.'
    ts = now_iso()
    val = 1 if inactivo else 0
    rows = q('SELECT user_slug FROM portal_usuarios_inactivos WHERE user_slug=%s', (slug,), fetch=True) or []
    if rows:
        q('UPDATE portal_usuarios_inactivos SET inactivo=%s, motivo=%s, updated_at=%s, updated_by=%s WHERE user_slug=%s',
          (val, (motivo or '')[:300], ts, (por or '')[:80], slug))
    else:
        q('INSERT INTO portal_usuarios_inactivos (user_slug, inactivo, motivo, updated_at, updated_by) VALUES (%s,%s,%s,%s,%s)',
          (slug, val, (motivo or '')[:300], ts, (por or '')[:80]))
    return True, ''


# ------------------------------------------------------------------ reactivaciones de una sola vez
# José, 9-dic-2026 5:23 PM (Toronto): reactivar el usuario de Ana I. Teixeira. Reactivar = solo el acceso
# (login). No la mete en ninguna rueda ni en la lógica de asignación: eso lo decide la lista de permitidos
# (config/asesores_permitidos_asignacion.json: herlinda, miriam, cristina) y la pausa por inactividad.
# Cada reactivación se aplica UNA sola vez; queda registrada en regla_config (clave reactivacion_usuario:<lote>).
REACTIVACIONES_UNICAS = (
    {'lote': 'ana_20261209', 'user': 'ana',
     'motivo': 'Reactivada por orden de José (9-dic-2026 5:23 PM Toronto). Sin asignaciones hasta actualizar sus clientes sin estatus.'},
)
NO_TOCAR = frozenset({'maria', 'antonio', 'erika'})


def _marca_aplicada(q, clave):
    try:
        return bool(q('SELECT valor FROM regla_config WHERE clave=%s', (clave,), fetch=True))
    except Exception:
        return None  # tabla no disponible: no aplicar


def aplicar_reactivaciones(q):
    """Aplica las reactivaciones pendientes (una sola vez cada una). Devuelve la lista de lotes aplicados."""
    aplicados = []
    for r in REACTIVACIONES_UNICAS:
        slug = _slug(r.get('user'))
        if not slug or slug in NO_TOCAR:
            continue
        clave = 'reactivacion_usuario:' + str(r['lote'])
        ya = _marca_aplicada(q, clave)
        if ya is None or ya:
            continue
        # La marca se registra ANTES de reactivar: si dos procesos arrancan a la vez, solo uno la aplica,
        # y si alguien vuelve a inactivar a Ana más adelante, un reinicio no la reactiva otra vez.
        try:
            q('INSERT INTO regla_config (clave, valor, updated_at) VALUES (%s,%s,%s)', (clave, now_iso(), now_iso()))
        except Exception:
            continue
        fijar(q, slug, False, motivo=r.get('motivo', ''), por='reactivacion ' + str(r['lote']))
        aplicados.append(r['lote'])
    return aplicados
