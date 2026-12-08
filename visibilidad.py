"""Clientes nuevos ocultos hasta que la asesora tenga 0 clientes sin estatus (José, 2-dic-2026).

Regla (ajustada 6-dic-2026, aprobada por José)
-----------------------------------------------
* «Sin estatus» = sin avance, con el mismo criterio del embudo (portal_lib.es_sin_avance):
  estatus vacío, Sin estatus, Nuevo, ASIGNADO o No contactado, y no perdido.
* «Pendiente» = sin estatus con 24 h o más desde la asignación (o sin fecha): la baldosa «Sin estatus» del
  portal (portal_lib.destino_sin_avance). Un cliente con menos de 24 h sin avance NO es pendiente, haya sido
  liberado o no.
* Cliente «nuevo» = asignado a la asesora a partir de ``desde`` (instante en que se activó la regla,
  guardado en la base la primera vez que arranca la app), con menos de 24 h, sin avance y todavía no liberado.
* Basta con 1 pendiente (aunque la asesora nunca haya tenido una liberación) para que los nuevos queden
  RETENIDOS: no se ven (ni en la lista, ni en Mensajes, ni en Visitas/Ofertas, ni en los avisos push).
* Al llegar a 0 pendientes se liberan todos los retenidos juntos y quedan liberados para siempre (tabla
  asignacion_liberadas): un cliente liberado no se vuelve a ocultar.
* Los clientes con 24 h o más sin avance y los asignados antes de ``desde`` NUNCA se ocultan (así la asesora
  puede ponerles estatus). Un retenido que cumple 24 h sin avance pasa a ser pendiente y se ve.
* Un cliente nuevo que ya tiene un avance (estatus real) se ve siempre.
* Clientes propios de la asesora, admin y líder en la vista de su equipo: sin cambios (ven todo).
* Estado de solo lectura por asesora: ``estado_por_asesora`` (lo expone /admin/retenidos).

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


def es_pendiente(c, now=None) -> bool:
    """Sin estatus con 24 h o más (misma regla que la baldosa «Sin estatus» de portal_lib)."""
    return sin_avance(c) and portal_lib.destino_sin_avance(c.get('asignado_at') or '', now=now) == 'sin_estatus'


def particionar(items, liberadas, inicio, now=None):
    """Separa los clientes asignados de UNA asesora. Función pura.

    Devuelve dict: visibles (lista), ocultos (lista de retenidos), pendientes (n de sin estatus de 24 h o más),
    a_liberar (ids que hay que marcar como liberados porque ya llegó a 0 pendientes).
    """
    items = list(items or [])
    ahora = now or portal_lib.ahora_caracas()
    pendientes = sum(1 for c in items if es_pendiente(c, ahora))
    if inicio is None:
        return {'visibles': items, 'ocultos': [], 'pendientes': pendientes, 'a_liberar': []}
    candidatos = []
    for c in items:
        cid = str(c.get('id') or '')
        dt = portal_lib.parse_asignado_at(c.get('asignado_at'))
        if (cid and dt is not None and dt >= inicio and cid not in liberadas and sin_avance(c)
                and not es_pendiente(c, ahora)):
            candidatos.append(c)
    if pendientes == 0:
        return {'visibles': items, 'ocultos': [], 'pendientes': 0,
                'a_liberar': [str(c['id']) for c in candidatos]}
    ids_ocultos = {id(c) for c in candidatos}
    return {'visibles': [c for c in items if id(c) not in ids_ocultos], 'ocultos': candidatos,
            'pendientes': pendientes, 'a_liberar': []}


def aplicar(q, slug, items, *, persistir=False, now=None):
    """Aplica la regla a los asignados de ``slug``. Con persistir=True (la propia asesora en su sesión) guarda la liberación."""
    inicio = desde(q)
    if inicio is None:
        return particionar(items, set(), None, now=now)
    r = particionar(items, liberados(q, slug), inicio, now=now)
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

    El enlace lleva a la lista donde están sus pendientes (Sin estatus).
    """
    n, p = len(r.get('ocultos') or []), int(r.get('pendientes') or 0)
    if not n:
        return None
    tile = 'sin_estatus' if p else ''  # los pendientes son siempre de 24 h o más
    if n == 1:
        texto = f'Tienes 1 cliente nuevo esperando. Pon el estatus a {"tu cliente pendiente" if p == 1 else f"tus {p} clientes pendientes"} para verlo.'
    else:
        texto = f'Tienes {n} clientes nuevos esperando. Pon el estatus a {"tu cliente pendiente" if p == 1 else f"tus {p} clientes pendientes"} para verlos.'
    return {'texto': texto, 'href': '/mis-clientes' + (f'?e={tile}' if tile else '')}


def estado_por_asesora(q, items_por_slug, *, now=None, detalle=False, ultimas=5):
    """Solo lectura (no libera nada). Por asesora: pendientes (sin estatus de 24 h o más), retenidos (ocultos ahora) y liberaciones.

    ``items_por_slug``: {slug: [clientes asignados]}. Con la regla apagada, retenidos = 0 en todas.
    """
    inicio = desde(q)
    ahora = now or portal_lib.ahora_caracas()
    out = {}
    for slug, items in sorted(items_por_slug.items()):
        r = particionar(items, liberados(q, slug) if inicio is not None else set(), inicio, now=ahora)
        rows = q('SELECT cliente_id, liberada_at FROM asignacion_liberadas WHERE asesor_slug=%s ORDER BY liberada_at DESC',
                 (slug,), fetch=True) or []
        nuevas = sum(1 for c in items if sin_avance(c) and not es_pendiente(c, ahora))
        e = {'sin_estatus_24h': r['pendientes'], 'retenidos': len(r['ocultos']),
             'nuevas_menos_24h': nuevas, 'asignados': len(items),
             'liberaciones': {'total': len(rows), 'ultima_at': rows[0]['liberada_at'] if rows else None,
                              'ultimas': [{'cliente_id': x['cliente_id'], 'liberada_at': x['liberada_at']}
                                          for x in rows[:ultimas]]}}
        if detalle:
            e['pendientes_detalle'] = [{'id': c.get('id'), 'nombre': c.get('nombre'), 'asignado_at': c.get('asignado_at')}
                                       for c in items if es_pendiente(c, ahora)]
            e['retenidos_detalle'] = [{'id': c.get('id'), 'nombre': c.get('nombre'), 'asignado_at': c.get('asignado_at')}
                                      for c in r['ocultos']]
        out[slug] = e
    return {'activa': inicio is not None, 'desde': inicio.isoformat() if inicio else None,
            'ahora': ahora.isoformat(), 'asesoras': out}
