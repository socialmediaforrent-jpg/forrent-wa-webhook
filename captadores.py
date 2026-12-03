"""Datos del captador por código de inmueble (SOLO para la asesora; nunca para el cliente).

Se calcula al mostrar la ficha: para cada inmueble con código Wasi/Rex se completan los
campos que falten con data/captadores_inmuebles.json. Lo que ya viene en la nota manda.
No se inventa nada: si no hay dato, la ficha dice «sin dato».
"""
import json
import os

_RUTA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'captadores_inmuebles.json')
_cache = {'mtime': None, 'datos': {}}
CAMPOS = ('nombre', 'oficina', 'telefono', 'email', 'oficina_telefono', 'oficina_email')


def _datos():
    try:
        mt = os.path.getmtime(_RUTA)
        if _cache['mtime'] != mt:
            with open(_RUTA, encoding='utf-8') as f:
                _cache['datos'] = (json.load(f) or {}).get('captadores') or {}
            _cache['mtime'] = mt
    except Exception:
        pass
    return _cache['datos']


def buscar(fuente, codigo):
    return _datos().get(f'{(fuente or "").lower()} {str(codigo or "").strip()}')


def completar(info):
    """Rellena info['inmuebles'][i]['captador'] por código. Idempotente."""
    for im in (info or {}).get('inmuebles') or []:
        cap = dict(im.get('captador') or {})
        for cod in im.get('codigos') or []:
            if (cod.get('fuente') or '').lower() not in ('wasi', 'rex'):
                continue
            ref = buscar(cod.get('fuente'), cod.get('codigo'))
            if ref:
                for k in CAMPOS:
                    if not cap.get(k) and ref.get(k):
                        cap[k] = ref[k]
                break
        if cap.get('nombre') or cap.get('telefono') or cap.get('email'):
            cap['solo_asesor'] = True
            cap['sin_telefono'] = not cap.get('telefono') and not cap.get('oficina_telefono')
            cap['sin_correo'] = not cap.get('email') and not cap.get('oficina_email')
            im['captador'] = cap
        else:
            im['captador'] = {'nombre': '', 'sin_dato': True, 'solo_asesor': True}
    return info
