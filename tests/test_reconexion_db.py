"""Reconexión a Postgres cuando la base cierra la conexión (mantenimiento de Render, 7-dic-2026 5:50 PM Toronto)."""
import sqlite3

from test_bandeja import appmod


class OperationalError(Exception):
    pass
OperationalError.__module__ = 'psycopg'


class FakeConn:
    def __init__(self):
        self.inner = sqlite3.connect(':memory:')
        self.closed = False
        self.broken = False

    def execute(self, sql, args=()):
        if self.closed:
            raise OperationalError('the connection is closed')
        return self.inner.execute(sql.replace('%s', '?'), args)

    def close(self):
        self.closed = True


def preparar(monkeypatch):
    creadas = []

    def conectar(*a, **k):
        c = FakeConn()
        creadas.append(c)
        return c

    monkeypatch.setattr(appmod, 'IS_PG', True)
    monkeypatch.setattr(appmod, '_REUSE_DB', True)
    monkeypatch.setattr(appmod, 'Jsonb', lambda a: a, raising=False)
    monkeypatch.setattr(appmod, 'psycopg', type('P', (), {'connect': staticmethod(conectar)}), raising=False)
    appmod._tls.conn = None
    appmod._tls.sync_conn = None
    return creadas


def test_q_reconecta_si_la_conexion_guardada_esta_cerrada(monkeypatch):
    creadas = preparar(monkeypatch)
    assert appmod.q('SELECT 1 AS x', fetch=True) == [{'x': 1}]
    creadas[0].closed = True  # la base la cerró (mantenimiento)
    assert appmod.q('SELECT 2 AS x', fetch=True) == [{'x': 2}]
    assert len(creadas) == 2


def test_q_reintenta_una_vez_si_falla_en_plena_consulta(monkeypatch):
    creadas = preparar(monkeypatch)
    appmod.q('SELECT 1')
    orig = FakeConn.execute

    def execute(self, sql, args=()):
        if self is creadas[0] and not self.closed:
            self.closed = True
            raise OperationalError('terminating connection due to administrator command')
        return orig(self, sql, args)

    monkeypatch.setattr(FakeConn, 'execute', execute)
    assert appmod.q('SELECT 3 AS x', fetch=True) == [{'x': 3}]
    assert len(creadas) == 2


def test_q_no_reintenta_errores_que_no_son_de_conexion(monkeypatch):
    creadas = preparar(monkeypatch)
    import pytest
    with pytest.raises(sqlite3.OperationalError):
        appmod.q('SELECT * FROM tabla_que_no_existe')
    assert len(creadas) == 1


def test_q_fondo_reconecta(monkeypatch):
    creadas = preparar(monkeypatch)
    assert appmod.q_fondo('SELECT 1 AS x', fetch=True) == [{'x': 1}]
    creadas[0].closed = True
    assert appmod.q_fondo('SELECT 2 AS x', fetch=True) == [{'x': 2}]
    assert len(creadas) == 2
