"""Botón Compartir del submenú Venezuela Renace: siempre la ficha pública de For Rent Online (producción), nunca Rex/Wasi/ML."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from test_bandeja import appmod  # noqa: E402
import venezuela_renace as vr  # noqa: E402
import vr_store  # noqa: E402


def usar_items(monkeypatch, items):
    """Los datos viven en la base: estas pruebas inyectan la lista directamente."""
    monkeypatch.setattr(vr_store, 'con_fotos', lambda q, its: its)
    monkeypatch.setattr(vr_store, 'listar', lambda q, archivados=False: [] if archivados else [dict(i) for i in items])


def _render(tmp_path, monkeypatch, items, mapa=None):
    usar_items(monkeypatch, items)
    if mapa is not None:
        m = tmp_path / 'mapa.json'
        m.write_text(json.dumps({'fichas': mapa}), encoding='utf-8')
        monkeypatch.setattr(vr, 'RUTA_MAPA', str(m))
    c = appmod.app.test_client()
    with c.session_transaction() as s:
        s['uid'] = 'jose'
    return c.get('/inventario/venezuela-renace').get_data(as_text=True)


def test_boton_comparte_url_produccion_en_tabla_y_tarjetas(tmp_path, monkeypatch):
    h = _render(tmp_path, monkeypatch, [
        {'codigo': '3849695823', 'fuente': 'rex', 'tipo': 'Apartamento', 'zona': 'Miravila', 'precio_usd': 80000},
        {'codigo': 'XX-000', 'fuente': 'wasi', 'tipo': 'Casa', 'zona': 'Z'}])
    urls = re.findall(r'data-url="([^"]+)"', h)
    assert len(urls) == 1                                   # una sola lista (filas contraídas, escritorio y móvil)
    assert all(u == 'https://online.grupoinmobiliarioforrent.com/inmueble/apartamento-venta-miravila-ma2z7t' for u in urls)
    assert h.count('Ficha pública pendiente') == 1          # el que no tiene ficha: deshabilitado
    assert 'disabled>Ficha pública pendiente' in h
    assert 'navigator.share' in h and 'wa.me/?text=' in h and 'Copiar link' in h
    assert not re.search(r'data-url="[^"]*(rex|wasi|mercadolibre)', h, re.I)
    for w in re.findall(r'data-wa="([^"]+)"', h):
        assert w.startswith('https://wa.me/?text=') and not re.search(r'\d{7,}', w)


def test_mapa_con_link_externo_no_se_comparte(tmp_path, monkeypatch):
    h = _render(tmp_path, monkeypatch,
                [{'codigo': 'A1', 'fuente': 'rex', 'tipo': 'Apartamento', 'zona': 'Z'}],
                mapa=[{'codigo': 'A1', 'url_produccion': 'https://rexup.com/ficha/A1'},
                      {'codigo': 'B2', 'url_produccion': 'https://forrent-online-prueba.onrender.com/inmueble/x-abc123'}])
    assert 'data-share data-url' not in h
    assert 'Ficha pública pendiente' in h


def test_validador_de_ficha():
    assert vr.ficha_valida('https://online.grupoinmobiliarioforrent.com/inmueble/apartamento-venta-miravila-ma2z7t')
    for mala in ('', None, 'https://wasi.co/x', 'http://online.grupoinmobiliarioforrent.com/inmueble/a',
                 'https://forrent-online-prueba.onrender.com/inmueble/a-b1', 'https://online.grupoinmobiliarioforrent.com/inventario'):
        assert not vr.ficha_valida(mala), mala
