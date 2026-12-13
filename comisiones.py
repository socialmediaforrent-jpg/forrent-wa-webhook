"""Módulo «4. Comisiones»: cierre → planilla → cuotas → cobros → pagos, con comprobantes y alertas.

Reglas de José (28-nov-2026):
- El cierre nace en la ficha del cliente (la app sustituye al Sistema de Clientes) y crea la comisión.
- Código único obligatorio: iniciales del asesor + número (AT-011) o iniciales + número + año (HG-07-2026). Vacíos y duplicados se bloquean.
  Los códigos históricos irregulares (AT-006/AT-8, sin código…) quedan como observación.
- La planilla (PDF) la carga el líder. Cobros y pagos los registra el líder con comprobante; los pagos
  de salida al asesor los cierra Presidencia subiendo el comprobante.
- Canales oficiales de cobro: Bancamiga Bs (cuenta de Maritza) y Zelle de Tara. Un Zelle de tercero
  entra por Zelle Tara con el nombre del emisor. Efectivo cobrado por el líder = «en tránsito».
- Bs: tasa BCV del día (provisional); se guardan la tasa y el monto en Bs.
- Estados: Pendiente / Pagada X % (resto el dd/mm) / Pagada.
- El asesor ve SOLO su comisión; líder y Presidencia ven todo.
"""
import re
import unicodedata
from datetime import date, datetime

CANALES = {
    'bancamiga_maritza': 'Bancamiga Bs (cuenta de Maritza)',
    'zelle_tara': 'Zelle de Tara',
    'efectivo_lider': 'Efectivo cobrado por el líder – en tránsito',
}
CANALES_PAGO = {
    'zelle': 'Zelle',
    'bancamiga': 'Bancamiga Bs',
    'pago_movil': 'Pago móvil Bs',
    'efectivo': 'Efectivo',
    'otro': 'Otro',
}
DIAS_TRANSITO = 7      # provisional (José)
DIAS_AVISO_CUOTA = 3

# Iniciales del código (nombre + primer apellido), como en los históricos AT / HG / CP.
INICIALES = {
    'ana': 'AT', 'herlinda': 'HG', 'cristina': 'CP', 'antonio': 'AP', 'maria': 'MT',
    'erika': 'EN', 'ireida': 'IP', 'miriam': 'MA', 'luz': 'LJ', 'jose': 'JP',
}
# Formatos aceptados (José, 7-dic-2026): INICIALES-NNN (p. ej. AT-011, HG-005) o
# INICIALES-NN-AAAA = iniciales + número de cierre del asesor + año (p. ej. HG-07-2026).
COD_RE = re.compile(r'^([A-Z]{2,3})-(?:\d{3,}|\d{2,}-\d{4})$')


def init(q, is_pg):
    serial = 'BIGSERIAL PRIMARY KEY' if is_pg else 'INTEGER PRIMARY KEY AUTOINCREMENT'
    q(f"""CREATE TABLE IF NOT EXISTS comisiones (
        id {serial}, codigo TEXT, asesor_slug TEXT, asesor_nombre TEXT, lider_slug TEXT, lider_nombre TEXT,
        tipo TEXT, inmueble TEXT, cliente_id TEXT, cliente TEXT, precio REAL, fecha_reserva TEXT, fecha_firma TEXT,
        comision_total REAL, monto_forrent REAL, punta_forrent TEXT, contraparte TEXT, punta_contraparte TEXT,
        observaciones TEXT, comprobante_hist TEXT, historico INTEGER NOT NULL DEFAULT 0,
        estado_hist TEXT, creado_por TEXT, created_at TEXT NOT NULL, updated_at TEXT)""")
    q('CREATE UNIQUE INDEX IF NOT EXISTS comisiones_codigo_u ON comisiones (codigo)')
    q(f"""CREATE TABLE IF NOT EXISTS comision_cuotas (
        id {serial}, comision_id INTEGER NOT NULL, n INTEGER NOT NULL, pct REAL, monto REAL,
        fecha_prevista TEXT, fecha_real TEXT, cobrada_hist INTEGER NOT NULL DEFAULT 0,
        asesor_monto REAL, asesor_txt TEXT, lider_monto REAL, inmobiliaria_monto REAL, adelanto REAL, inmobiliaria_neto REAL)""")
    q(f"""CREATE TABLE IF NOT EXISTS comision_cobros (
        id {serial}, comision_id INTEGER NOT NULL, cuota_n INTEGER, canal TEXT NOT NULL, emisor TEXT,
        moneda TEXT NOT NULL, monto_usd REAL NOT NULL, tasa_bcv REAL, monto_bs REAL, referencia TEXT, fecha TEXT,
        estado TEXT NOT NULL, incluye_asesor INTEGER NOT NULL DEFAULT 0, nota TEXT,
        registrado_por TEXT, created_at TEXT NOT NULL, llegada_at TEXT)""")
    q(f"""CREATE TABLE IF NOT EXISTS comision_pagos (
        id {serial}, comision_id INTEGER NOT NULL, cobro_id INTEGER, beneficiario_slug TEXT, beneficiario TEXT,
        monto_usd REAL NOT NULL, canal TEXT, tasa_bcv REAL, monto_bs REAL, referencia TEXT, fecha TEXT,
        estado TEXT NOT NULL, registrado_por TEXT, created_at TEXT NOT NULL, pagado_por TEXT, pagado_at TEXT)""")
    q(f"""CREATE TABLE IF NOT EXISTS comision_proximos (
        id {serial}, asesor_slug TEXT NOT NULL, asesor_nombre TEXT, tipo TEXT, inmueble TEXT,
        cliente_id TEXT, cliente TEXT, fecha_prevista TEXT NOT NULL, nota TEXT,
        estado TEXT NOT NULL DEFAULT 'proximo', comision_id INTEGER,
        creado_por TEXT, created_at TEXT NOT NULL, updated_at TEXT)""")
    q('CREATE INDEX IF NOT EXISTS comision_proximos_asesor ON comision_proximos (asesor_slug, fecha_prevista)')


# ---------- utilidades
def num(v):
    """'2.187,50' / '2187.50' / 'US$ 1,750' → float; vacío → None."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r'[^\d,.\-]', '', str(v))
    if not s or s in ('-', '.', ','):
        return None
    if ',' in s and '.' in s:
        s = s.replace('.', '').replace(',', '.') if s.rfind(',') > s.rfind('.') else s.replace(',', '')
    elif ',' in s:
        s = s.replace(',', '.') if len(s.split(',')[-1]) in (1, 2) else s.replace(',', '')
    try:
        return float(s)
    except ValueError:
        return None


def suma_txt(s):
    """'156.25 captador Cristina + 250.00 cerrador' → 406.25."""
    vals = [float(x) for x in re.findall(r'-?\d+(?:\.\d+)?', (s or '').replace(',', ''))]
    return sum(vals) if vals else None


def usd(v):
    if v is None or v == '':
        return '—'
    v = float(v)
    s = f'{abs(v):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return ('−' if v < 0 else '') + 'US$ ' + s


def bs(v):
    if v is None or v == '':
        return '—'
    s = f'{float(v):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return 'Bs ' + s


def fecha_fmt(iso):
    try:
        return datetime.strptime((iso or '')[:10], '%Y-%m-%d').strftime('%d/%m/%Y')
    except ValueError:
        return ''

MESES_CORTOS = ('ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic')


def fecha_corta(iso):
    """'2026-12-26' → '26 dic 2026'."""
    d = _d(iso)
    return f'{d.day} {MESES_CORTOS[d.month - 1]} {d.year}' if d else ''


def _d(iso):
    try:
        return datetime.strptime((iso or '')[:10], '%Y-%m-%d').date()
    except ValueError:
        return None


def _sin_acentos(s):
    return ''.join(c for c in unicodedata.normalize('NFD', s or '') if unicodedata.category(c) != 'Mn').lower()


def slug_de_nombre(nombre, metas):
    n = _sin_acentos(nombre).split()
    if not n:
        return ''
    for a in metas:
        an = _sin_acentos(a.get('name')).split()
        if an and an[0] == n[0] and (len(n) == 1 or n[-1] in an):
            return a['user']
    return ''


# ---------- código único
def iniciales(slug, nombre=''):
    if slug in INICIALES:
        return INICIALES[slug]
    p = [x for x in _sin_acentos(nombre).split() if x not in ('de', 'del', 'la', 'los')]
    return (p[0][0] + (p[-1][0] if len(p) > 1 else '')).upper() if p else ''


def norm_codigo(c):
    return re.sub(r'\s+', '', (c or '').upper())


def validar_codigo(q, codigo, asesor_slug, asesor_nombre='', excluir_id=None):
    """'' si sirve; si no, el motivo. Bloquea vacío, formato, iniciales ajenas y duplicados."""
    c = norm_codigo(codigo)
    if not c:
        return 'El código único es obligatorio (iniciales del asesor + número + año, p. ej. HG-07-2026).'
    m = COD_RE.match(c)
    if not m:
        return 'Formato de código: iniciales del asesor + número + año (p. ej. HG-07-2026), o iniciales + número de 3 cifras (p. ej. AT-011).'
    ini = iniciales(asesor_slug, asesor_nombre)
    if ini and m.group(1) != ini:
        return f'El código debe empezar por las iniciales del asesor: {ini}-…'
    rows = q('SELECT id FROM comisiones WHERE UPPER(codigo)=%s', (c,), fetch=True) or []
    if any(r['id'] != excluir_id for r in rows):
        return f'El código {c} ya existe. Cada comisión lleva un código único.'
    return ''


def siguiente_codigo(q, asesor_slug, asesor_nombre=''):
    ini = iniciales(asesor_slug, asesor_nombre)
    if not ini:
        return ''
    rows = q('SELECT codigo FROM comisiones WHERE codigo LIKE %s', (ini + '-%',), fetch=True) or []
    mx = 0
    for r in rows:
        m = re.match(rf'^{ini}-0*(\d+)', (r['codigo'] or '').upper())
        if m:
            mx = max(mx, int(m.group(1)))
    return f'{ini}-{mx + 1:03d}'


# ---------- lectura y estado
def cargar(q, cid):
    rows = q('SELECT * FROM comisiones WHERE id=%s', (cid,), fetch=True) or []
    if not rows:
        return None
    c = rows[0]
    c['cuotas'] = q('SELECT * FROM comision_cuotas WHERE comision_id=%s ORDER BY n, id', (cid,), fetch=True) or []
    c['cobros'] = q('SELECT * FROM comision_cobros WHERE comision_id=%s ORDER BY fecha, id', (cid,), fetch=True) or []
    c['pagos'] = q('SELECT * FROM comision_pagos WHERE comision_id=%s ORDER BY id', (cid,), fetch=True) or []
    return c


def listar(q, slugs=None):
    rows = q('SELECT * FROM comisiones ORDER BY COALESCE(fecha_firma, fecha_reserva, created_at) DESC, id DESC', fetch=True) or []
    if slugs is not None:
        rows = [r for r in rows if (r.get('asesor_slug') or '') in slugs or (r.get('lider_slug') or '') in slugs]
    if not rows:
        return []
    ids = [r['id'] for r in rows]
    ph = ','.join(['%s'] * len(ids))
    cu = q(f'SELECT * FROM comision_cuotas WHERE comision_id IN ({ph}) ORDER BY n, id', tuple(ids), fetch=True) or []
    co = q(f'SELECT * FROM comision_cobros WHERE comision_id IN ({ph}) ORDER BY fecha, id', tuple(ids), fetch=True) or []
    pa = q(f'SELECT * FROM comision_pagos WHERE comision_id IN ({ph}) ORDER BY id', tuple(ids), fetch=True) or []
    by = {r['id']: r for r in rows}
    for r in rows:
        r['cuotas'], r['cobros'], r['pagos'] = [], [], []
    for x in cu:
        by[x['comision_id']]['cuotas'].append(x)
    for x in co:
        by[x['comision_id']]['cobros'].append(x)
    for x in pa:
        by[x['comision_id']]['pagos'].append(x)
    return rows


def calcular(c, hoy=None, adj=None):
    """Añade estado de cuotas, estado general y alertas. adj: {('com_cobro', id): n, ...}."""
    hoy = hoy or date.today()
    adj = adj or {}
    alertas = []
    recibido = {}
    transito = {}
    for co in c.get('cobros') or []:
        k = co.get('cuota_n') or 0
        if co.get('estado') == 'recibido':
            recibido[k] = recibido.get(k, 0) + float(co.get('monto_usd') or 0)
        elif co.get('estado') == 'en_transito':
            transito[k] = transito.get(k, 0) + float(co.get('monto_usd') or 0)
    pct_cob = 0.0
    pct_tot = 0.0
    resto = None
    for cu in c.get('cuotas') or []:
        monto = float(cu.get('monto') or 0)
        cob = recibido.get(cu['n'], 0)
        cu['cobrado'] = cob
        if cu.get('cobrada_hist') or (monto and cob >= monto - 0.01):
            cu['estado'] = 'cobrada'
        elif transito.get(cu['n']):
            cu['estado'] = 'en_transito'
        elif cob > 0:
            cu['estado'] = 'parcial'
        else:
            cu['estado'] = 'pendiente'
        cu['estado_txt'] = {'cobrada': 'Cobrada', 'en_transito': 'En tránsito (efectivo)', 'parcial': 'Cobro parcial',
                            'pendiente': 'Pendiente'}[cu['estado']]
        cu['fecha_fmt'] = fecha_fmt(cu.get('fecha_prevista'))
        pct = float(cu.get('pct') or 0)
        pct_tot += pct
        if cu['estado'] == 'cobrada':
            pct_cob += pct
        else:
            fp = _d(cu.get('fecha_prevista'))
            if resto is None or (fp and (not _d(resto) or fp < _d(resto))):
                resto = cu.get('fecha_prevista')
            if fp and cu['estado'] != 'cobrada':
                dias = (fp - hoy).days
                if dias < 0:
                    alertas.append(('vencida', f"Cuota {cu['n']} vencida desde el {cu['fecha_fmt']} ({usd(monto)}) sin cobro registrado."))
                elif dias <= DIAS_AVISO_CUOTA:
                    alertas.append(('proxima', f"Cuota {cu['n']} vence el {cu['fecha_fmt']} ({usd(monto)}): faltan {dias} día(s)."))
        # Reparto que no suma (asesor + líder + inmobiliaria = monto de la cuota)
        a_m = cu.get('asesor_monto') if cu.get('asesor_monto') is not None else suma_txt(cu.get('asesor_txt'))
        partes = [a_m, cu.get('lider_monto'), cu.get('inmobiliaria_monto')]
        if monto and any(p is not None for p in partes):
            s = sum(float(p or 0) for p in partes)
            cu['reparto_suma'] = s
            if abs(s - monto) > 0.05:
                if c.get('historico'):
                    # Historial: Presidencia sacó las cuentas y cuadraban (José, 28-nov 12:17). Sin alerta.
                    cu['cuadrado_presidencia'] = True
                    c['cuadrado_presidencia'] = True
                else:
                    cu['reparto_no_suma'] = True
                    alertas.append(('reparto', f"Cuota {cu['n']}: el reparto suma {usd(s)} y la cuota es {usd(monto)} (diferencia {usd(s - monto)})."))
    cuotas = c.get('cuotas') or []
    if not cuotas:
        estado = c.get('estado_hist') or 'Pendiente'
        clave = 'pagada' if (estado or '').lower().startswith('pagad') else 'pendiente'
    elif all(cu['estado'] == 'cobrada' for cu in cuotas):
        estado, clave = 'Pagada', 'pagada'
    elif any(cu['estado'] == 'cobrada' for cu in cuotas):
        p = round(pct_cob / pct_tot * 100) if pct_tot else 0
        estado = f'Pagada {p} %' + (f' (resto el {fecha_fmt(resto)})' if resto else '')
        clave = 'parcial'
    else:
        estado, clave = 'Pendiente', 'pendiente'
    if not c.get('codigo'):
        estado, clave = 'Cierre sin planilla', 'sin_planilla'
        alertas.append(('sin_planilla', 'Cierre registrado sin planilla: el líder debe cargarla con el código único y el PDF.'))
    elif not c.get('historico') and not adj.get(('comision', c['id'])):
        alertas.append(('comprobante', 'Falta el PDF de la planilla.'))
    for co in c.get('cobros') or []:
        co['canal_txt'] = CANALES.get(co.get('canal'), co.get('canal') or '')
        co['fecha_fmt'] = fecha_fmt(co.get('fecha'))
        if co.get('estado') == 'en_transito':
            d0 = _d(co.get('fecha')) or _d(co.get('created_at'))
            dias = (hoy - d0).days if d0 else 0
            co['dias_transito'] = dias
            if dias > DIAS_TRANSITO:
                alertas.append(('transito', f"Efectivo de {usd(co.get('monto_usd'))} en tránsito hace {dias} días: no ha llegado a For Rent."))
        elif not adj.get(('com_cobro', co['id'])):
            alertas.append(('comprobante', f"Cobro de {usd(co.get('monto_usd'))} del {co['fecha_fmt'] or 'sin fecha'} sin comprobante."))
    for pa in c.get('pagos') or []:
        pa['canal_txt'] = CANALES_PAGO.get(pa.get('canal'), pa.get('canal') or '')
        pa['fecha_fmt'] = fecha_fmt(pa.get('fecha'))
        if pa.get('estado') == 'pendiente':
            alertas.append(('sin_pagar', f"Cobro registrado sin pagar a {pa.get('beneficiario') or 'el asesor'}: {usd(pa.get('monto_usd'))}."))
        elif not adj.get(('com_pago', pa['id'])):
            alertas.append(('comprobante', f"Pago a {pa.get('beneficiario') or '—'} de {usd(pa.get('monto_usd'))} sin comprobante."))
    c['estado'] = estado
    c['estado_clave'] = clave
    c['alertas'] = alertas
    c['asesor_total'] = (sum(float(cu.get('asesor_monto') or 0) for cu in cuotas)
                         if cuotas and all(cu.get('asesor_monto') is not None for cu in cuotas) else None)
    c['codigo_irregular'] = bool(c.get('codigo')) and not COD_RE.match(norm_codigo(c.get('codigo')))
    return c


OBS_CUADRADO = 'Cuadrado por Presidencia (28-nov-2026)'


def _cent(v):
    return int(round(float(v or 0) * 100))


def validar_reparto_estricto(cuotas, monto_forrent=None):
    """Suma estricta para planillas nuevas (José, 28-nov): asesor + líder + inmobiliaria = monto de cada cuota,
    al céntimo; y las cuotas suman la parte de For Rent si se indicó. '' si cuadra; si no, el error."""
    for cu in cuotas:
        partes = [cu.get('asesor'), cu.get('lider'), cu.get('inmob')]
        if all(p is None for p in partes):
            return f"Cuota {cu['n']}: indica el reparto (asesor, líder e inmobiliaria). Debe sumar {usd(cu['monto'])}."
        s = sum(_cent(p) for p in partes)
        if s != _cent(cu['monto']):
            return (f"Cuota {cu['n']}: el reparto suma {usd(s / 100)} y la cuota es {usd(cu['monto'])} "
                    f"(diferencia {usd((s - _cent(cu['monto'])) / 100)}). Debe cuadrar exacto para guardar.")
    if monto_forrent is not None:
        tot = sum(_cent(cu['monto']) for cu in cuotas)
        if tot != _cent(monto_forrent):
            return (f"Las cuotas suman {usd(tot / 100)} y la parte de For Rent es {usd(monto_forrent)}. "
                    f"Deben cuadrar exacto para guardar.")
    return ''


def esperado_cuota(c, cuota_n):
    """Lo que falta por cobrar de esa cuota (recibido + en tránsito ya cuentan)."""
    cu = next((x for x in c.get('cuotas') or [] if x['n'] == cuota_n), None)
    if not cu or cu.get('cobrada_hist'):
        return None
    ya = sum(_cent(co.get('monto_usd')) for co in c.get('cobros') or []
             if co.get('cuota_n') == cuota_n and co.get('estado') in ('recibido', 'en_transito'))
    return (_cent(cu.get('monto')) - ya) / 100


ORDEN_ALERTA = ['vencida', 'transito', 'sin_pagar', 'proxima', 'sin_planilla', 'comprobante', 'reparto']
TITULO_ALERTA = {
    'vencida': 'Cuota vencida', 'proxima': 'Cuota en 3 días o menos', 'comprobante': 'Comprobante faltante',
    'sin_pagar': 'Cobro sin pagar al asesor', 'reparto': 'Reparto que no suma', 'transito': 'Efectivo en tránsito > 7 días',
    'sin_planilla': 'Cierre sin planilla',
}


# ---------- historial inicial (22 filas de historial_comisiones.csv)
def importar_historial(q, rows, metas, now, pdfs=None, guardar_pdf=None, reemplazar=False):
    """Agrupa por código (cada fila es una cuota). Idempotente: no duplica códigos ya cargados."""
    grupos = {}
    orden = []
    for r in rows:
        k = (r.get('codigo') or '').strip()
        if not k:
            continue
        if k not in grupos:
            grupos[k] = []
            orden.append(k)
        grupos[k].append(r)
    creadas, saltadas = [], []
    for k in orden:
        fs = grupos[k]
        r0 = fs[0]
        ex = q('SELECT id FROM comisiones WHERE codigo=%s', (k,), fetch=True) or []
        if ex:
            if not reemplazar:
                saltadas.append(k)
                continue
            cid = ex[0]['id']
            for t in ('comision_cuotas', 'comision_cobros', 'comision_pagos'):
                q(f'DELETE FROM {t} WHERE comision_id=%s', (cid,))
            q('DELETE FROM comisiones WHERE id=%s', (cid,))
        aslug = slug_de_nombre(r0.get('asesor'), metas)
        meta = next((a for a in metas if a['user'] == aslug), {})
        lnom = (r0.get('lider') or '').strip()
        lslug = slug_de_nombre(lnom, metas) or (meta.get('lider') or '')
        lnom_vis = lnom if lnom and not lnom.lower().startswith('por') else next((x.get('name') for x in metas if x['user'] == lslug), '') if lslug else lnom
        obs = [(r0.get('notas') or '').strip()]
        for f in fs[1:]:
            if (f.get('notas') or '').strip() and f.get('notas') != r0.get('notas'):
                obs.append(f"Cuota {f.get('cuota') or '?'}: {f['notas'].strip()}")
        if not COD_RE.match(norm_codigo(k)):
            obs.insert(0, f'Código histórico «{k}» fuera del formato (iniciales + número): queda como observación.')
        if lnom.lower().startswith('por confirmar') or not lnom:
            obs.append('Líder por confirmar en la planilla.')
        estados = [(f.get('estatus') or '').strip() for f in fs]
        rows_id = q("""INSERT INTO comisiones (codigo, asesor_slug, asesor_nombre, lider_slug, lider_nombre, tipo, inmueble,
                cliente, precio, fecha_firma, comision_total, monto_forrent, punta_forrent, contraparte, punta_contraparte,
                observaciones, comprobante_hist, historico, estado_hist, creado_por, created_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s) RETURNING id""",
                    (k, aslug, (r0.get('asesor') or '').strip(), lslug, lnom_vis, r0.get('tipo'), r0.get('inmueble'), '',
                     num(r0.get('precio_operacion')), (r0.get('fecha_firma') or '')[:10] or None,
                     num(r0.get('comision_total')), num(r0.get('monto_forrent')),
                     r0.get('punta_forrent'), r0.get('contraparte'), r0.get('punta_contraparte'),
                     '\n'.join(o for o in obs if o), '\n'.join(
                         (f"Cuota {f.get('cuota')}: " if len(fs) > 1 else '') + (f.get('comprobante') or '').strip()
                         for f in fs if (f.get('comprobante') or '').strip()),
                     'Pagada' if all(e.lower().startswith('pagad') for e in estados) else 'Pendiente',
                     'historial', now), fetch=True)
        cid = rows_id[0]['id']
        for i, f in enumerate(fs):
            monto = num(f.get('monto_cuota'))
            if monto is None and not f.get('cuota'):
                pass
            asesor_txt = (f.get('asesor_recibe') or '').strip()
            # Texto con varias personas («156.25 captador + 250 cerrador»): el asesor no ve una suma inventada.
            asesor_m = num(asesor_txt) if re.fullmatch(r'-?[\d.,]+', asesor_txt or 'x') else None
            q("""INSERT INTO comision_cuotas (comision_id, n, pct, monto, fecha_prevista, fecha_real, cobrada_hist,
                    asesor_monto, asesor_txt, lider_monto, inmobiliaria_monto, adelanto, inmobiliaria_neto)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
              (cid, int(num(f.get('cuota')) or (i + 1)), num(f.get('porcentaje_cuota')), monto,
               (f.get('fecha_pago') or '')[:10] or None,
               ((f.get('fecha_pago') or '')[:10] or None) if (f.get('estatus') or '').lower().startswith('pagad') else None,
               1 if (f.get('estatus') or '').lower().startswith('pagad') else 0,
               asesor_m, asesor_txt if asesor_txt and not re.fullmatch(r'-?[\d.,]+', asesor_txt) else None,
               num(f.get('lider_recibe')), num(f.get('inmobiliaria_recibe')), num(f.get('adelanto_descontado')),
               num(f.get('inmobiliaria_neto'))))
        if pdfs and guardar_pdf:
            fuentes = ' '.join(f.get('fuente') or '' for f in fs)
            for nombre, datos in pdfs.items():
                if nombre in fuentes:
                    guardar_pdf(cid, nombre, datos)
        creadas.append(k)
    return {'creadas': creadas, 'saltadas': saltadas}


# ---------- Pendiente y lo que viene (José, 28-nov-2026)
def listar_proximos(q, slugs=None, incluir_cerrados=False):
    rows = q('SELECT * FROM comision_proximos ORDER BY fecha_prevista, id', fetch=True) or []
    if not incluir_cerrados:
        rows = [r for r in rows if (r.get('estado') or 'proximo') == 'proximo']
    if slugs is not None:
        rows = [r for r in rows if (r.get('asesor_slug') or '') in slugs]
    for r in rows:
        r['fecha_fmt'] = fecha_fmt(r.get('fecha_prevista'))
        r['fecha_corta'] = fecha_corta(r.get('fecha_prevista'))
    return rows


def cargar_proximo(q, pid):
    rows = q('SELECT * FROM comision_proximos WHERE id=%s', (pid,), fetch=True) or []
    if not rows:
        return None
    r = rows[0]
    r['fecha_fmt'] = fecha_fmt(r.get('fecha_prevista'))
    r['fecha_corta'] = fecha_corta(r.get('fecha_prevista'))
    return r


def upsert_proximo(q, data, now, *, autor=''):
    """Crea o actualiza un próximo cierre. Idempotente por cliente_id (si viene) mientras esté abierto."""
    cid = (data.get('cliente_id') or '').strip() or None
    if cid:
        ex = q("SELECT id FROM comision_proximos WHERE cliente_id=%s AND estado='proximo'", (cid,), fetch=True) or []
        if ex:
            q("""UPDATE comision_proximos SET asesor_slug=%s, asesor_nombre=%s, tipo=%s, inmueble=%s, cliente=%s,
                  fecha_prevista=%s, nota=%s, updated_at=%s WHERE id=%s""",
              (data['asesor_slug'], data.get('asesor_nombre') or '', data.get('tipo') or '',
               data.get('inmueble') or '', data.get('cliente') or '', data['fecha_prevista'],
               (data.get('nota') or '')[:400], now, ex[0]['id']))
            return ex[0]['id'], False
    rows = q("""INSERT INTO comision_proximos (asesor_slug, asesor_nombre, tipo, inmueble, cliente_id, cliente,
                  fecha_prevista, nota, estado, creado_por, created_at)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'proximo',%s,%s) RETURNING id""",
             (data['asesor_slug'], data.get('asesor_nombre') or '', data.get('tipo') or '',
              data.get('inmueble') or '', cid, data.get('cliente') or '', data['fecha_prevista'],
              (data.get('nota') or '')[:400], autor or '', now), fetch=True) or []
    return rows[0]['id'], True


def actualizar_proximo(q, pid, data, now):
    q("""UPDATE comision_proximos SET asesor_slug=%s, asesor_nombre=%s, tipo=%s, inmueble=%s, cliente_id=%s,
          cliente=%s, fecha_prevista=%s, nota=%s, updated_at=%s WHERE id=%s AND estado='proximo'""",
      (data['asesor_slug'], data.get('asesor_nombre') or '', data.get('tipo') or '',
       data.get('inmueble') or '', (data.get('cliente_id') or '').strip() or None, data.get('cliente') or '',
       data['fecha_prevista'], (data.get('nota') or '')[:400], now, pid))


def marcar_convertido(q, pid, comision_id, now):
    q("""UPDATE comision_proximos SET estado='convertido', comision_id=%s, updated_at=%s
          WHERE id=%s AND estado='proximo'""", (comision_id, now, pid))


def _item(kind, fecha, asesor_slug, asesor_nombre, **extra):
    d = {'kind': kind, 'fecha': fecha or '9999-99-99', 'fecha_corta': fecha_corta(fecha) if fecha else '',
         'asesor_slug': asesor_slug or '', 'asesor_nombre': asesor_nombre or asesor_slug or 'Asesor'}
    d.update(extra)
    return d


def _agrupar(items):
    items = sorted(items, key=lambda x: (x.get('fecha') or '9999-99-99', x.get('orden', 5), x.get('cuota_n') or 0))
    grupos, visto = [], {}
    for it in items:
        k = it['asesor_slug'] or it['asesor_nombre']
        if k not in visto:
            visto[k] = {'asesor_slug': it['asesor_slug'], 'asesor_nombre': it['asesor_nombre'], 'puntos': []}
            grupos.append(visto[k])
        visto[k]['puntos'].append(it)
    return grupos


ETIQUETA_EXTRA = {'transito': 'Efectivo en tránsito', 'sin_pagar': 'Pago al asesor pendiente',
                  'comprobante': 'Falta comprobante', 'reparto': 'Reparto que no suma'}


def agenda(comisiones_calc, proximos, hoy=None, asesor=None):
    """Devuelve (pendiente, lo_que_viene), cada uno agrupado por asesor y ordenado por fecha.
    Pendiente: fecha hoy o anterior, o cierre firmado sin cobrar (sin planilla), y todo lo que antes era alerta.
    Lo que viene: cuotas con fecha futura y próximos cierres con fecha futura.
    asesor: slug del asesor que mira (solo ve su parte, sin montos de la cuota ni avisos internos)."""
    hoy = hoy or date.today()
    pend, viene = [], []
    for c in comisiones_calc or []:
        slug = c.get('asesor_slug') or ''
        if asesor and slug != asesor:
            continue
        nom = c.get('asesor_nombre') or slug
        inm = c.get('inmueble') or '—'
        titulo = f"{inm} ({c['codigo']})" if c.get('codigo') else inm
        base = dict(href=f"/comisiones/{c['id']}", comision_id=c['id'], cliente=c.get('cliente') or '',
                    inmueble=inm, tipo=c.get('tipo') or '')
        # José (13-dic-2026, 3:58 PM): «en pendiente arriba deben aparecer solo las 2 abiertas».
        # Una comisión Pagada no pone avisos (p. ej. «Cobro … sin comprobante») en «Pendiente».
        if not asesor and c.get('estado_clave') != 'pagada':
            # Avisos internos que no son cuotas ni el cierre sin planilla (antes «Alertas»).
            for tipo, txt in c.get('alertas') or []:
                if tipo in ETIQUETA_EXTRA:
                    pend.append(_item('aviso', (c.get('fecha_firma') or c.get('fecha_reserva') or '')[:10] or None,
                                      slug, nom, estado=ETIQUETA_EXTRA[tipo], estado_clave=tipo, titulo=titulo,
                                      txt=txt, orden=7, **base))
        if c.get('estado_clave') == 'pagada':
            continue
        if c.get('estado_clave') == 'sin_planilla' or not (c.get('cuotas') or []):
            f = c.get('fecha_reserva') or c.get('fecha_firma') or (c.get('created_at') or '')[:10]
            cli = c.get('cliente') or ''
            txt = ('Cierre firmado sin planilla: pago pendiente, monto sin definir.'
                   + ('' if asesor else ' El líder debe cargar la planilla con el código único y el PDF.'))
            if cli:
                txt = f'{cli}. {txt}'
            pend.append(_item('sin_planilla', f, slug, nom, estado='Cierre sin planilla', estado_clave='sin_planilla',
                              titulo=titulo, txt=txt, orden=2, **base))
            continue
        for cu in c.get('cuotas') or []:
            if cu.get('estado') == 'cobrada':
                continue
            fp = cu.get('fecha_prevista') or ''
            d = _d(fp)
            n = cu.get('n')
            if asesor:
                m = cu.get('asesor_monto')
                monto = f'tu parte {usd(m)}' if m is not None else 'tu parte por confirmar'
            else:
                monto = usd(cu.get('monto')) if cu.get('monto') is not None else 'monto sin definir'
            if cu.get('estado') == 'en_transito':
                extra = ' · efectivo en tránsito'
            elif cu.get('estado') == 'parcial':
                extra = ' · cobro parcial'
            else:
                extra = ''
            if not d or d <= hoy:
                if d and d < hoy:
                    est, clave, etxt = 'Vencida', 'vencida', f'Cuota {n} vencida desde el {fecha_corta(fp)}, sin cobro registrado'
                elif d:
                    est, clave, etxt = 'Vence hoy', 'vencida', f'Cuota {n} vence hoy'
                else:
                    est, clave, etxt = 'Pendiente', 'pendiente', f'Cuota {n} sin fecha prevista'
                pend.append(_item('cuota', fp or None, slug, nom, estado=est, estado_clave=clave, titulo=titulo,
                                  txt=f'{etxt} · {monto}{extra}', cuota_n=n, orden=1, **base))
            else:
                dias = (d - hoy).days
                if dias <= DIAS_AVISO_CUOTA:
                    est, clave = 'Próxima', 'proxima'
                    etxt = f'Cuota {n} vence el {fecha_corta(fp)} (faltan {dias} día{"s" if dias > 1 else ""})'
                else:
                    est, clave, etxt = 'Por cobrar', 'pendiente', f'Cuota {n} · {fecha_corta(fp)}'
                viene.append(_item('cuota', fp, slug, nom, estado=est, estado_clave=clave, titulo=titulo,
                                   txt=f'{etxt} · {monto}{extra}', cuota_n=n, orden=1, **base))
    for p in proximos or []:
        if (p.get('estado') or 'proximo') != 'proximo':
            continue
        if asesor and (p.get('asesor_slug') or '') != asesor:
            continue
        cli = p.get('cliente') or ''
        inm = p.get('inmueble') or '—'
        tipo = p.get('tipo') or ''
        titulo = f'{cli or inm}' + (f' · {inm}' if cli and inm and inm != '—' else '')
        nota = (p.get('nota') or '').strip()
        txt = (f'{tipo}. ' if tipo else '') + 'Aún no está firmado. Monto sin definir.' + (f' {nota}' if nota else '')
        fp = p.get('fecha_prevista') or ''
        d = _d(fp)
        it = _item('proximo_cierre', fp, p.get('asesor_slug') or '', p.get('asesor_nombre') or p.get('asesor_slug') or '',
                   estado='Próximo cierre' if (d and d > hoy) else 'Cierre por confirmar',
                   estado_clave='proximo_cierre', titulo=titulo, txt=txt, href='', comision_id=p.get('comision_id'),
                   proximo_id=p['id'], cliente=cli, inmueble=inm, tipo=tipo, nota=nota, fecha_prevista=fp,
                   cliente_id=p.get('cliente_id') or '', orden=3)
        (viene if (d and d > hoy) else pend).append(it)
    return _agrupar(pend), _agrupar(viene)
