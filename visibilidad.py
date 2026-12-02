"""Clientes nuevos ocultos hasta que la asesora tenga 0 clientes sin estatus (José, 2-dic-2026).

Regla
-----
* «Sin estatus» = sin avance, con el mismo criterio del embudo (portal_lib.es_sin_avance):
  estatus vacío, Sin estatus, Nuevo, ASIGNADO o No contactado, y no perdido.
* Cliente «nuevo» = asignado a la asesora a partir de ``desde`` (instante en que se activó la regla,
  guardado en la base la primera vez que arranca la app) que sigue sin avance y todavía no fue liberado.
* Los clientes asignados antes de ``desde`` NUNCA se ocultan (así la asesora puede ponerles estatus).
* Mientras la asesora tenga algún cliente sin estatus visible, los nuevos no se ven (ni en la lista, ni en
  Mensajes, ni en Visitas/Ofertas, ni en los avisos push). Cuando llega a 0, todos los nuevos se liberan
  juntos y quedan liberados para siempre (tabla asignacion_liberadas): un cliente liberado no se vuelve a ocultar.
* Un cliente nuevo que ya tiene un avance (estatus real) se ve siempre.
* Clientes propios de la asesora, admin y líder en la vista de su equipo: sin cambios (ven todo).

Apagado de emergencia: variable de entorno OCULTAR_NUEVOS=0 (sin tocar la base).
Fecha de activación manual: OCULTAR_NUEVOS_DESDE=2026-12-02T15:00:00-05:00 (opcional).
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

import portal_lib

log = logging.getLogger('visibilidad')

CLAVE_DESDE = 'ocultar_nuevos_desde'


def init(q):
    """Tablas aditivas. Fija la fecha de activación la primera vez (los clientes anteriores no se ocultan)."""
    q("""CREATE TABLE IF NOT EXISTS asignacion_liberadas (
        asesor_slug TEXT NOT NULL, cliente_id TEXT NOT NULL, liberada_at TEXT NOT NULL,
        PRIMARY KEY (asesor_slug, cliente_id))""")
    q("""CREATE TABLE IF NOT EXISTS regla_config (
        clave TEXT PRIMARY KEY, valor TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    ahora = datetime.now(timezone.utc).isoformat()
    if not q('SELECT valor FROM regla_config WHERE clave=%s', (CLAVE_DESDE,), fetch=True):
        try:
            q('INSERT INTO regla_config (clave, valor, updated_at) VALUES (%s,%s,%s)', (CLAVE_DESDE, ahora, ahora))
        except Exception:  # otro proceso la fijó al mismo tiempo
            log.info('regla_config ya fijada por otro proceso')


def activa() -> bool:
    return (os.environ.get('OCULTAR_NUEVOS') or '1').strip().lower() not in ('0', 'no', 'false', 'off')


def desde(q):
    """Instante de activación (datetime con zona) o None si la regla no aplica."""
    if not activa():
        return None
    raw = (os.environ.get('OCULTAR_NUEVOS_DESDE') or '').strip()
    if not raw:
        rows = q('SELECT valor FROM regla_config WHERE clave=%s', (CLAVE_DESDE,), fetch=True) or []
        raw = rows[0]['valor'] if rows else ''
    return portal_lib.parse_asignado_at(raw) if raw else None


def liberados(q, slug) -> set:
    rows = q('SELECT cliente_id FROM asignacion_liberadas WHERE asesor_slug=%s', (slug,), fetch=True) or []
    return {r['cliente_id'] for r in rows}


def sin_avance(c) -> bool:
    return portal_lib.es_sin_avance(c.get('estado') or '', c.get('situacion') or '',
                                    c.get('estatus') or c.get('status') or '', c.get('tg') or '')


def particionar(items, liberadas, inicio):
    """Separa los clientes asignados de UNA asesora. Función pura.

    Devuelve dict: visibles (lista), ocultos (lista), pendientes (n de sin estatus visibles),
    a_liberar (ids que hay que marcar como liberados porque ya llegó a 0).
    """
    items = list(items or [])
    if inicio is None:
        return {'visibles': items, 'ocultos': [], 'pendientes': sum(1 for c in items if sin_avance(c)), 'a_liberar': []}
    candidatos, firmes = [], []
    for c in items:
        cid = str(c.get('id') or '')
        dt = portal_lib.parse_asignado_at(c.get('asignado_at'))
        nuevo = bool(cid) and dt is not None and dt >= inicio and cid not in liberadas and sin_avance(c)
        (candidatos if nuevo else firmes).append(c)
    pendientes = sum(1 for c in firmes if sin_avance(c))
    if pendientes == 0:
        return {'visibles': items, 'ocultos': [], 'pendientes': 0,
                'a_liberar': [str(c['id']) for c in candidatos]}
    ids_ocultos = {id(c) for c in candidatos}
    return {'visibles': [c for c in items if id(c) not in ids_ocultos], 'ocultos': candidatos,
            'pendientes': pendientes, 'a_liberar': []}


def aplicar(q, slug, items, *, persistir=False):
    """Aplica la regla a los asignados de ``slug``. Con persistir=True (la propia asesora en su sesión) guarda la liberación."""
    inicio = desde(q)
    if inicio is None:
        return particionar(items, set(), None)
    r = particionar(items, liberados(q, slug), inicio)
    if persistir and r['a_liberar']:
        ahora = datetime.now(timezone.utc).isoformat()
        for cid in r['a_liberar']:
            try:
                q('INSERT INTO asignacion_liberadas (asesor_slug, cliente_id, liberada_at) VALUES (%s,%s,%s)',
                  (slug, cid, ahora))
            except Exception:
                pass  # ya estaba liberado (carrera entre dos pedidos)
        log.info('nuevos liberados user=%s n=%d', slug, len(r['a_liberar']))
    return r


def aviso(r):
    """Aviso corto para la asesora, sin datos de ningún cliente: {'texto', 'href'}. None si no hay nada oculto.

    El enlace lleva a la lista donde están sus pendientes (Sin estatus; si no hay, Nuevas Asignaciones).
    """
    n, p = len(r.get('ocultos') or []), int(r.get('pendientes') or 0)
    if not n:
        return None
    pend = [c for c in r.get('visibles') or [] if sin_avance(c)]
    tiles = {portal_lib.tile_de_asignacion(c.get('estado') or '', c.get('situacion') or '',
                                           c.get('estatus') or c.get('status') or '', c.get('tg') or '',
                                           c.get('asignado_at') or '') for c in pend}
    tile = 'sin_estatus' if 'sin_estatus' in tiles else ('nuevas' if 'nuevas' in tiles else '')
    if n == 1:
        texto = f'Tienes 1 cliente nuevo esperando. Pon el estatus a {"tu cliente pendiente" if p == 1 else f"tus {p} clientes pendientes"} para verlo.'
    else:
        texto = f'Tienes {n} clientes nuevos esperando. Pon el estatus a {"tu cliente pendiente" if p == 1 else f"tus {p} clientes pendientes"} para verlos.'
    return {'texto': texto, 'href': '/mis-clientes' + (f'?e={tile}' if tile else '')}
