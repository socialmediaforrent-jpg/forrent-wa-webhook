# -*- coding: utf-8 -*-
"""Submenú Inventario › Construcción de alianzas: asignaciones de asesores externos (colegas individuales).

Cuenta 100 % aparte de las asignaciones de clientes: tabla propia «alianza_asignaciones» (aditiva,
CREATE TABLE IF NOT EXISTS) y su bitácora «alianza_asignaciones_log». Nunca lee ni escribe tablas de clientes,
retenidos, rueda ni embudo.

Flujo (José, 20-dic-2026): Mónica «palabra» primero al asesor externo (redes sociales / intercambio de cartera,
sin mencionar Mercado Libre) y solo los ya palabreados pasan como Oportunidad de Alianza asignada a una asesora
de For Rent. La asesora contacta, conversa y marca la alianza concretada (permiso escrito para Mercado Libre
sí/no y cantidad de inmuebles sumados).
"""
import re
import unicodedata
from datetime import datetime, timezone

ESTATUS = (
    ('pendiente_contacto', 'Pendiente contacto'),
    ('contactado', 'Contactado'),
    ('en_conversacion', 'En conversación'),
    ('alianza_concretada', 'Alianza concretada'),
    ('descartado', 'Descartado'),
)
ESTATUS_LABEL = dict(ESTATUS)
PENDIENTES = ('pendiente_contacto', 'contactado', 'en_conversacion')

# Orden de las asesoras en filtros y desglose (las 4 de la rueda + Luz). Otras activas van después.
ORDEN_ASESORAS = ('miriam', 'cristina', 'herlinda', 'ana', 'luz')
NOMBRES_CORTOS = {'miriam': 'Miriam Acosta', 'cristina': 'Cristina Paiva', 'herlinda': 'Herlinda Guerrero',
                  'ana': 'Ana I. Teixeira', 'luz': 'Luz Jimenez'}

CAMPOS_ADMIN = ('nombre', 'telefono', 'correo', 'inmobiliaria', 'cartera', 'palabreo', 'asesora_slug',
                'estatus', 'notas', 'permiso_ml', 'inmuebles_sumados')
CAMPOS_ASESORA = ('estatus', 'notas', 'permiso_ml', 'inmuebles_sumados')
LARGOS = {'nombre': 160, 'telefono': 40, 'correo': 160, 'inmobiliaria': 160, 'cartera': 2000, 'palabreo': 3000,
          'notas': 4000}


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def init(q, is_pg):
    serial = 'BIGSERIAL PRIMARY KEY' if is_pg else 'INTEGER PRIMARY KEY AUTOINCREMENT'
    q(f"""CREATE TABLE IF NOT EXISTS alianza_asignaciones (
        id {serial}, nombre TEXT NOT NULL, telefono TEXT NOT NULL DEFAULT '', correo TEXT NOT NULL DEFAULT '',
        inmobiliaria TEXT NOT NULL DEFAULT '', cartera TEXT NOT NULL DEFAULT '', palabreo TEXT NOT NULL DEFAULT '',
        asesora_slug TEXT NOT NULL, asignado_at TEXT NOT NULL,
        estatus TEXT NOT NULL DEFAULT 'pendiente_contacto', notas TEXT NOT NULL DEFAULT '',
        permiso_ml TEXT NOT NULL DEFAULT '', inmuebles_sumados INTEGER,
        archivado INTEGER NOT NULL DEFAULT 0, archivado_at TEXT, archivado_por TEXT,
        origen TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, created_por TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL, updated_por TEXT NOT NULL DEFAULT '')""")
    q("CREATE INDEX IF NOT EXISTS alianza_asignaciones_asesora ON alianza_asignaciones (asesora_slug, archivado)")
    q(f"""CREATE TABLE IF NOT EXISTS alianza_asignaciones_log (
        id {serial}, asignacion_id INTEGER NOT NULL, ts TEXT NOT NULL, por TEXT NOT NULL DEFAULT '',
        accion TEXT NOT NULL, detalle TEXT NOT NULL DEFAULT '')""")


def _log(q, aid, por, accion, detalle=''):
    q("INSERT INTO alianza_asignaciones_log (asignacion_id, ts, por, accion, detalle) VALUES (%s,%s,%s,%s,%s)",
      (int(aid), now_iso(), por or '', accion, (detalle or '')[:2000]))


def _norm(s):
    s = unicodedata.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'\s+', ' ', s).strip()


def normalizar_estatus(v):
    """Acepta la clave ('en_conversacion') o la etiqueta ('En conversación'). Devuelve la clave o ''."""
    n = _norm(v).replace('-', ' ').replace('_', ' ')
    if not n:
        return ''
    for k, lab in ESTATUS:
        if n == k.replace('_', ' ') or n == _norm(lab):
            return k
    alias = {'pendiente': 'pendiente_contacto', 'conversacion': 'en_conversacion', 'concretada': 'alianza_concretada',
             'concretado': 'alianza_concretada', 'descartada': 'descartado'}
    return alias.get(n, '')


def normalizar_permiso(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return 'si' if v else 'no'
    n = _norm(v)
    if n in ('si', 's', 'yes', 'true', '1'):
        return 'si'
    if n in ('no', 'false', '0'):
        return 'no'
    return ''


def wa_numero(tel):
    """Dígitos para https://wa.me/<n>. Números locales venezolanos (0412..., 412...) llevan 58."""
    d = re.sub(r'\D', '', str(tel or ''))
    if d.startswith('00'):
        d = d[2:]
    if len(d) == 11 and d.startswith('0'):
        d = '58' + d[1:]
    elif len(d) == 10 and d.startswith('4'):
        d = '58' + d
    return d if len(d) >= 8 else ''


def limpiar(datos, campos, asesoras_validas=None, parcial=True):
    """Valida y normaliza. datos: dict (form o JSON). parcial: los campos ausentes no se tocan.
    Devuelve (limpio, errores)."""
    out, errs = {}, []
    for c in campos:
        if c not in datos:
            if not parcial and c in ('nombre', 'asesora_slug'):
                errs.append('Falta el nombre del asesor externo.' if c == 'nombre' else 'Falta la asesora asignada.')
            continue
        v = datos.get(c)
        if c == 'estatus':
            e = normalizar_estatus(v)
            if not e:
                errs.append('Estatus no válido.')
            else:
                out[c] = e
        elif c == 'permiso_ml':
            p = normalizar_permiso(v)
            if p is None:
                p = ''
            out[c] = p
        elif c == 'inmuebles_sumados':
            s = str(v if v is not None else '').strip()
            if s == '':
                out[c] = None
            elif s.isdigit() and int(s) <= 10000:
                out[c] = int(s)
            else:
                errs.append('La cantidad de inmuebles sumados debe ser un número entero.')
        elif c == 'asesora_slug':
            s = _norm(v).replace(' ', '_')
            if asesoras_validas is not None:
                s = resolver_asesora(v, asesoras_validas)
            if not s:
                errs.append('Asesora asignada no válida.')
            else:
                out[c] = s
        else:
            s = str(v if v is not None else '').strip()
            if len(s) > LARGOS.get(c, 500):
                errs.append(f'El campo {c} es demasiado largo.')
            out[c] = s
    if 'nombre' in out and not out['nombre']:
        errs.append('Falta el nombre del asesor externo.')
    if 'telefono' in out and out['telefono'] and not wa_numero(out['telefono']) and len(re.sub(r'\D', '', out['telefono'])) < 7:
        errs.append('El teléfono no parece válido.')
    if 'correo' in out and out['correo'] and not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', out['correo']):
        errs.append('El correo no parece válido.')
    return out, errs


def resolver_asesora(v, asesoras):
    """asesoras: lista de dicts {'user', 'name'}. Acepta slug o nombre (completo, corto o nombre de pila único)."""
    n = _norm(v)
    if not n:
        return ''
    for a in asesoras:
        if n == _norm(a['user']):
            return a['user']
    cand = []
    for a in asesoras:
        nombres = {_norm(a.get('name')), _norm(NOMBRES_CORTOS.get(a['user'], ''))}
        if n in nombres or n == _norm((a.get('name') or '').split(' ')[0]):
            cand.append(a['user'])
    cand = list(dict.fromkeys(cand))
    return cand[0] if len(cand) == 1 else ''


def crear(q, d, por, origen=''):
    ts = now_iso()
    args = (d['nombre'], d.get('telefono', ''), d.get('correo', ''), d.get('inmobiliaria', ''), d.get('cartera', ''),
            d.get('palabreo', ''), d['asesora_slug'], d.get('asignado_at') or ts,
            d.get('estatus') or 'pendiente_contacto', d.get('notas', ''), d.get('permiso_ml', ''),
            d.get('inmuebles_sumados'), origen or '', ts, por or '', ts, por or '')
    sql = """INSERT INTO alianza_asignaciones (nombre, telefono, correo, inmobiliaria, cartera, palabreo, asesora_slug,
             asignado_at, estatus, notas, permiso_ml, inmuebles_sumados, origen, created_at, created_por,
             updated_at, updated_por) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""
    rows = q(sql + " RETURNING id", args, fetch=True)
    aid = rows[0]['id'] if rows else q("SELECT MAX(id) AS id FROM alianza_asignaciones WHERE created_at=%s", (ts,), fetch=True)[0]['id']
    _log(q, aid, por, 'crear', f"{d['nombre']} -> {d['asesora_slug']}")
    return int(aid)


def uno(q, aid):
    rows = q("SELECT * FROM alianza_asignaciones WHERE id=%s", (int(aid),), fetch=True) or []
    return rows[0] if rows else None


def listar(q, asesora=None, estatus=None, archivados=False):
    sql = "SELECT * FROM alianza_asignaciones WHERE archivado=%s"
    args = [1 if archivados else 0]
    if asesora:
        sql += " AND asesora_slug=%s"
        args.append(asesora)
    if estatus:
        sql += " AND estatus=%s"
        args.append(estatus)
    sql += " ORDER BY asignado_at DESC, id DESC"
    return q(sql, tuple(args), fetch=True) or []


def actualizar(q, aid, d, por):
    antes = uno(q, aid)
    if not antes or not d:
        return antes
    sets, args, cambios = [], [], []
    for c in CAMPOS_ADMIN:
        if c in d:
            sets.append(f"{c}=%s")
            args.append(d[c])
            if str(antes.get(c)) != str(d[c]):
                cambios.append(f"{c}: {antes.get(c)!s} -> {d[c]!s}"[:300])
    if 'asesora_slug' in d and d['asesora_slug'] != antes.get('asesora_slug'):
        sets.append("asignado_at=%s")
        args.append(now_iso())
    if not sets:
        return antes
    sets += ["updated_at=%s", "updated_por=%s"]
    args += [now_iso(), por or '', int(aid)]
    q(f"UPDATE alianza_asignaciones SET {', '.join(sets)} WHERE id=%s", tuple(args))
    if cambios:
        accion = 'reasignar' if any(c.startswith('asesora_slug') for c in cambios) else 'actualizar'
        _log(q, aid, por, accion, '; '.join(cambios))
    return uno(q, aid)


def archivar(q, aid, por):
    q("UPDATE alianza_asignaciones SET archivado=1, archivado_at=%s, archivado_por=%s, updated_at=%s, updated_por=%s WHERE id=%s",
      (now_iso(), por or '', now_iso(), por or '', int(aid)))
    _log(q, aid, por, 'archivar')


def restaurar(q, aid, por):
    q("UPDATE alianza_asignaciones SET archivado=0, archivado_at=NULL, archivado_por=NULL, updated_at=%s, updated_por=%s WHERE id=%s",
      (now_iso(), por or '', int(aid)))
    _log(q, aid, por, 'restaurar')


def eliminar(q, aid, por):
    """Borrado definitivo (solo admin). Queda registrado en la bitácora."""
    it = uno(q, aid)
    if not it:
        return None
    _log(q, aid, por, 'eliminar', f"{it.get('nombre')} ({it.get('asesora_slug')})")
    q("DELETE FROM alianza_asignaciones WHERE id=%s", (int(aid),))
    return it


def contadores(filas):
    c = {'total': len(filas), 'pendientes': 0, 'pendiente_contacto': 0, 'contactado': 0, 'en_conversacion': 0,
         'alianza_concretada': 0, 'descartado': 0, 'inmuebles_sumados': 0}
    for f in filas:
        e = f.get('estatus') or 'pendiente_contacto'
        if e in c:
            c[e] += 1
        if e in PENDIENTES:
            c['pendientes'] += 1
        c['inmuebles_sumados'] += int(f.get('inmuebles_sumados') or 0)
    return c
