"""Tabelas de auditoria e gravação de eventos.

Nesta etapa contém as duas tabelas de auditoria herdadas da Calibração
(``auditoria_alteracoes`` e ``auditoria_eventos``), movidas para cá para que
autenticação e demais módulos registrem eventos sem depender da Calibração.
A unificação com ``cn_auditoria`` em uma tabela única (``qmax_auditoria``,
com motivo e proteção contra exclusão) acontece na etapa 4.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Table,
    Text,
    insert,
    inspect,
)

from core.text_utils import normalizar_codigo
from core.time_utils import agora_utc
from database.engine import colunas_da_tabela, metadata, migracao


auditoria_alteracoes = Table(
    "auditoria_alteracoes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("data_hora", DateTime(timezone=True), nullable=False),
    Column("usuario", String(320), nullable=False),
    Column("equipamento", String(200), nullable=False),
    Column("codigo_normalizado", String(200), nullable=False, default=""),
    Column("campo", String(200), nullable=False),
    Column("valor_antigo", Text, nullable=False),
    Column("valor_novo", Text, nullable=False),
    Column("tipo_alteracao", String(30), nullable=False),
)
Index(
    "ix_cal_auditoria_alteracoes_data_id",
    auditoria_alteracoes.c.data_hora,
    auditoria_alteracoes.c.id,
)
Index(
    "ix_cal_auditoria_alteracoes_codigo_data",
    auditoria_alteracoes.c.codigo_normalizado,
    auditoria_alteracoes.c.data_hora,
    auditoria_alteracoes.c.id,
)

auditoria_eventos = Table(
    "auditoria_eventos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("data_hora", DateTime(timezone=True), nullable=False),
    Column("usuario", String(320), nullable=False),
    Column("tipo_evento", String(100), nullable=False),
    Column("descricao", Text, nullable=False),
    Column("equipamento", String(200), nullable=False, default=""),
    Column("codigo_normalizado", String(200), nullable=False, default=""),
)
Index(
    "ix_cal_auditoria_eventos_data_id",
    auditoria_eventos.c.data_hora,
    auditoria_eventos.c.id,
)
Index(
    "ix_cal_auditoria_eventos_codigo_data",
    auditoria_eventos.c.codigo_normalizado,
    auditoria_eventos.c.data_hora,
    auditoria_eventos.c.id,
)
# Usado pelo bloqueio de login (contagem de falhas por e-mail numa janela).
Index(
    "ix_auditoria_eventos_usuario_tipo_data",
    auditoria_eventos.c.usuario,
    auditoria_eventos.c.tipo_evento,
    auditoria_eventos.c.data_hora,
)


@migracao(
    ordem=10,
    versao="cal_auditoria_codigo_normalizado_v1",
    descricao="Adiciona codigo_normalizado às auditorias da calibração",
)
def _migrar_codigo_normalizado_auditoria(conexao: Any) -> None:
    for tabela in ("auditoria_alteracoes", "auditoria_eventos"):
        if "codigo_normalizado" not in colunas_da_tabela(conexao, tabela):
            conexao.exec_driver_sql(
                f"ALTER TABLE {tabela} "
                "ADD COLUMN codigo_normalizado VARCHAR(200) NOT NULL DEFAULT ''"
            )


@migracao(
    ordem=11,
    versao="auditoria_eventos_indice_login_v1",
    descricao="Índice por usuário/tipo/data em auditoria_eventos (bloqueio de login)",
)
def _migrar_indice_login(conexao: Any) -> None:
    # Em bancos novos o índice já nasce com create_all; em bancos existentes
    # a tabela já existia e create_all não cria índices de tabelas existentes.
    indices = {
        indice["name"]
        for indice in inspect(conexao).get_indexes("auditoria_eventos")
    }
    if "ix_auditoria_eventos_usuario_tipo_data" not in indices:
        conexao.exec_driver_sql(
            "CREATE INDEX ix_auditoria_eventos_usuario_tipo_data "
            "ON auditoria_eventos (usuario, tipo_evento, data_hora)"
        )


def registrar_evento_conexao(
    conexao: Any,
    usuario: str,
    tipo_evento: str,
    descricao: str,
    equipamento: str = "",
) -> None:
    """Grava um evento na transação corrente (não abre transação própria)."""
    conexao.execute(
        insert(auditoria_eventos).values(
            data_hora=agora_utc(),
            usuario=usuario,
            tipo_evento=tipo_evento,
            descricao=descricao,
            equipamento=equipamento,
            codigo_normalizado=normalizar_codigo(equipamento),
        )
    )


__all__ = [
    "auditoria_alteracoes",
    "auditoria_eventos",
    "registrar_evento_conexao",
]
