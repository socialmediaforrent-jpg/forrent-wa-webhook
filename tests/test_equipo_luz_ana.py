"""Luz Jimenez queda en el equipo de Ana (no en el de Miriam) y sigue siendo admin."""
import json
from pathlib import Path

import portal_lib

ROOT = Path(__file__).resolve().parents[1]


def _by_user():
    data = json.loads((ROOT / 'data' / 'asesores.json').read_text(encoding='utf-8'))
    return {a['user']: a for a in data['asesores']}


def test_luz_en_equipo_de_ana():
    by = _by_user()
    assert by['luz']['role'] == 'admin'
    assert by['luz']['lider'] == 'ana'
    assert 'luz' in by['ana']['equipo']
    assert 'luz' not in by['miriam']['equipo']
    assert 'ireida' in by['miriam']['equipo']


def test_visibilidad_lider_y_admin():
    luz = portal_lib.perfil_conocido('luz')
    ana = portal_lib.perfil_conocido('ana')
    miriam = portal_lib.perfil_conocido('miriam')
    assert luz['role'] == 'admin' and luz['lider'] == 'ana'
    assert 'luz' in portal_lib.visible_slugs(ana)
    assert 'luz' not in portal_lib.visible_slugs(miriam)
    # Como admin, Luz sigue viendo a todas las asesoras.
    slugs = set(portal_lib.visible_slugs(luz))
    assert slugs >= {'ana', 'miriam', 'ireida', 'antonio', 'luz'}
