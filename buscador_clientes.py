"""Buscador de Mis Clientes (José, 7-dic-2026).

El índice se arma SOLO con los clientes que la pantalla ya muestra a ese usuario (la misma lista que alimenta el
embudo): ni más ni menos. Así el buscador no puede saltarse el alcance (asesora = los suyos) ni la regla de
retenidos (los clientes nuevos ocultos no están en esa lista, por lo tanto tampoco en el índice).

La búsqueda corre en el navegador mientras se escribe (static/buscador-clientes.js, mismas reglas que ``buscar``
de aquí, que se usa en las pruebas): sin distinguir mayúsculas ni acentos; cada palabra debe aparecer en el nombre,
el teléfono (dígitos, p. ej. los últimos), el código o título del inmueble, o el asesor (solo Presidencia).
"""
from __future__ import annotations

import re
import unicodedata

MAX_RESULTADOS = 30


def norm(s) -> str:
    s = unicodedata.normalize('NFD', str(s or '').lower())
    return ''.join(c for c in s if unicodedata.category(c) != 'Mn').strip()


def digitos(s) -> str:
    return ''.join(c for c in str(s or '') if c.isdigit())


def telefonos(raw) -> str:
    """Dígitos del teléfono y, si es venezolano con prefijo 58, también la forma local con 0 (0412…)."""
    d = digitos(raw)
    if d.startswith('58') and len(d) == 12:
        return d + ' 0' + d[2:]
    return d


def _codigos(c) -> list:
    out = []
    for i in ((c.get('info') or {}).get('inmuebles') or []):
        for cod in i.get('codigos') or []:
            for k in ('codigo', 'label'):
                v = str(cod.get(k) or '').strip()
                if v and v not in out:
                    out.append(v)
    return out


def _titulos(c) -> list:
    out = []
    for i in ((c.get('info') or {}).get('inmuebles') or []):
        t = str(i.get('titulo') or '').strip()
        if t and t not in out:
            out.append(t)
    return out


def indice(embudo, *, mostrar_asesor=False) -> list:
    """Una entrada por cliente de las baldosas del embudo (cada cliente está en una sola baldosa)."""
    out, vistos = [], set()
    for tid, t in (embudo.get('tiles') or {}).items():
        for c in t.get('clientes') or []:
            cid = str(c.get('id') or '')
            if not cid or cid in vistos:
                continue
            vistos.add(cid)
            asesor = (c.get('asesor_nombre') or '') if mostrar_asesor else ''
            e = {
                'id': cid,
                'n': c.get('nombre') or 'Cliente',
                'st': c.get('estatus') or 'Sin estatus',
                'et': t.get('label') or '',
                'tile': tid,
                'fase': c.get('fase') or 'otros',
                'tel': telefonos(c.get('telefono')),
                'cod': ' '.join(_codigos(c)),
                'inm': ' · '.join(_titulos(c))[:120],
            }
            if mostrar_asesor:
                e['as'] = asesor
            out.append(e)
    return out


def _campos(e) -> dict:
    return {'n': norm(e.get('n')), 'tel': (e.get('tel') or '').split(), 'cod': norm(e.get('cod')),
            'inm': norm(e.get('inm')), 'as': norm(e.get('as'))}


def puntaje(e, consulta) -> int | None:
    """None = no coincide. Menor es mejor: nombre que empieza con la consulta, luego palabra del nombre, etc."""
    toks = [t for t in norm(consulta).split() if t]
    if not toks:
        return None
    f = _campos(e)
    total = 0
    for t in toks:
        d = digitos(t)
        mejor = None
        pal = f['n'].split()
        if f['n'].startswith(t):
            mejor = 0
        elif any(p.startswith(t) for p in pal):
            mejor = 1
        elif t in f['n']:
            mejor = 2
        if d and len(d) == len(t) and len(d) >= 3 and f['tel']:
            if any(x.endswith(d) for x in f['tel']):
                mejor = 0 if mejor is None else min(mejor, 0)
            elif any(d in x for x in f['tel']):
                mejor = 3 if mejor is None else min(mejor, 3)
        if f['cod'] and t in f['cod']:
            mejor = 3 if mejor is None else min(mejor, 3)
        if f['as'] and t in f['as']:
            mejor = 4 if mejor is None else min(mejor, 4)
        if f['inm'] and t in f['inm']:
            mejor = 5 if mejor is None else min(mejor, 5)
        if mejor is None:
            return None
        total += mejor
    return total


def buscar(entradas, consulta, limite=MAX_RESULTADOS):
    """(resultados, total_coincidencias)."""
    hits = []
    for i, e in enumerate(entradas):
        p = puntaje(e, consulta)
        if p is not None:
            hits.append((p, norm(e.get('n')), i, e))
    hits.sort(key=lambda x: (x[0], x[1], x[2]))
    return [h[3] for h in hits[:limite]], len(hits)
