#!/usr/bin/env python3
"""Regenera data/captadores_inmuebles.json desde wasi_captadores_contacto.csv.

Regla permanente: nunca pisa una entrada marcada con ``manual: true``.
Ahí están las lecturas hechas a mano (fichas públicas de Wasi, registros de
Inventario, captadores de Rex, códigos sin ficha). Las filas que solo vienen
del CSV sí se actualizan o se agregan. Las entradas que no están en el CSV
(Rex u otras manuales) se conservan.

Uso, desde la raíz del repo:

    python scripts/regenerar_captadores.py /ruta/a/wasi_captadores_contacto.csv

Si no se pasa ruta, busca:
  1) ../../reports/wasi_captadores_contacto.csv  (caja For Rent)
  2) reports/wasi_captadores_contacto.csv
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESTINO = ROOT / 'data' / 'captadores_inmuebles.json'
CAMPOS = ('nombre', 'oficina', 'telefono', 'email', 'oficina_telefono', 'oficina_email')


def ruta_csv_por_defecto() -> Path:
    candidatos = [
        ROOT.parent.parent / 'reports' / 'wasi_captadores_contacto.csv',
        ROOT / 'reports' / 'wasi_captadores_contacto.csv',
        Path('/workspace/forrent/reports/wasi_captadores_contacto.csv'),
    ]
    for p in candidatos:
        if p.is_file():
            return p
    return candidatos[0]


def entrada_desde_fila(fila: dict) -> dict | None:
    codigo = (fila.get('codigo_wasi') or '').strip()
    if not codigo:
        return None
    aliado = (fila.get('aliado') or '').strip()
    nombre, _, oficina_aliado = aliado.partition(' · ')
    return {
        'nombre': nombre.strip(),
        'oficina': (fila.get('oficina') or oficina_aliado).strip(),
        'telefono': (fila.get('telefono') or fila.get('celular') or '').strip(),
        'email': (fila.get('correo') or '').strip(),
        'oficina_telefono': (fila.get('tel_oficina') or '').strip(),
        'oficina_email': (fila.get('correo_oficina') or '').strip(),
        'fuente': 'wasi_captadores_contacto.csv',
    }


def es_manual(entrada: dict | None) -> bool:
    return bool(entrada) and bool(entrada.get('manual'))


def regenerar(data: dict, filas: list[dict]) -> dict:
    """Actualiza data['captadores'] con el CSV, sin pisar manual=true."""
    caps = dict(data.get('captadores') or {})
    for fila in filas:
        nueva = entrada_desde_fila(fila)
        if not nueva:
            continue
        clave = f"wasi { (fila.get('codigo_wasi') or '').strip() }"
        if es_manual(caps.get(clave)):
            continue
        caps[clave] = nueva
    out = dict(data)
    out['captadores'] = caps
    out['generado'] = date.today().isoformat()
    fuente = out.get('fuente') or ''
    if 'manual=true' not in fuente:
        aviso = 'Las entradas con manual=true no se pisan al regenerar el CSV.'
        out['fuente'] = (fuente + ' ' + aviso).strip() if fuente else aviso
    return out


def cargar_csv(ruta: Path) -> list[dict]:
    with ruta.open(encoding='utf-8', newline='') as f:
        return list(csv.DictReader(f))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    ruta = Path(args[0]) if args else ruta_csv_por_defecto()
    if not ruta.is_file():
        print(f'No encuentro el CSV: {ruta}', file=sys.stderr)
        return 1
    data = json.loads(DESTINO.read_text(encoding='utf-8'))
    data = regenerar(data, cargar_csv(ruta))
    DESTINO.write_text(json.dumps(data, ensure_ascii=False, indent=0) + '\n', encoding='utf-8')
    n_manual = sum(1 for v in data['captadores'].values() if es_manual(v))
    print(f'Actualizado {DESTINO} ({len(data["captadores"])} entradas, {n_manual} manuales conservadas).')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
