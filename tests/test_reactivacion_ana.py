"""Reactivar a Ana (José, 9-dic-2026 5:23 PM): una sola vez; Maria, Antonio y Erika siguen inactivos."""
from test_bandeja import appmod
import usuarios_inactivos


def _reset():
    appmod.q('DELETE FROM portal_usuarios_inactivos')
    appmod.q("DELETE FROM regla_config WHERE clave LIKE 'reactivacion_usuario:%'")
    for u in ('ana', 'maria', 'antonio', 'erika'):
        usuarios_inactivos.fijar(appmod.q, u, True, motivo='sin estatus', por='jose')


def test_reactiva_ana_y_no_toca_a_los_demas():
    _reset()
    assert usuarios_inactivos.aplicar_reactivaciones(appmod.q) == ['ana_20261209']
    assert usuarios_inactivos.esta_inactivo(appmod.q, 'ana') is False
    for u in ('maria', 'antonio', 'erika'):
        assert usuarios_inactivos.esta_inactivo(appmod.q, u) is True


def test_no_se_reaplica_si_ana_se_vuelve_a_inactivar():
    _reset()
    usuarios_inactivos.aplicar_reactivaciones(appmod.q)
    usuarios_inactivos.fijar(appmod.q, 'ana', True, motivo='otra vez', por='jose')
    assert usuarios_inactivos.aplicar_reactivaciones(appmod.q) == []
    assert usuarios_inactivos.esta_inactivo(appmod.q, 'ana') is True
