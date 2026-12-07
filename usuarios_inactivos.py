"""Usuario inactivo: sin acceso a For Rent Online (José, 7-dic-2026).

Tabla aditiva portal_usuarios_inactivos. Una fila con inactivo=1 bloquea el login, cierra la sesión
existente (cookie) y no manda correos de «olvidé mi contraseña» ni avisos push. No borra al usuario,
no toca su contraseña ni sus clientes: siguen contando en los reportes. Reactivar = inactivo=0.
"""
from __future__ import annotations

from datetime import datetime, timezone

MSG_INACTIVO = 'Usuario inactivo. No tienes acceso.'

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
