"""Consulta da trilha de auditoria completa (tela Administração › Auditoria Geral).

Fica separada de ``database.audit_store`` porque precisa da checagem de
permissão de ``core.auth``, que por sua vez grava eventos pelo audit_store.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from core.auth import exigir_permissao
from core.pagination import validar_paginacao
from database.audit_store import MODULOS_AUDITORIA, auditoria, consulta_auditoria
from database.engine import inicializar_esquema, obter_engine


def carregar_auditoria_geral(
    usuario: str,
    limite: int = 51,
    deslocamento: int = 0,
    *,
    modulo: str = "",
    busca_entidade: str = "",
    busca_usuario: str = "",
    busca_campo: str = "",
    busca_tipo: str = "",
    data_inicio: date | None = None,
    data_fim: date | None = None,
    database_url: str | None = None,
) -> pd.DataFrame:
    """Todos os módulos, mais recentes primeiro. Exige ``auditoria.ver_global``."""
    validar_paginacao(limite, deslocamento)
    if modulo and modulo not in MODULOS_AUDITORIA:
        raise ValueError("Módulo de auditoria inválido.")
    inicializar_esquema(database_url)
    consulta = consulta_auditoria(
        modulo=modulo,
        busca_entidade=busca_entidade,
        busca_usuario=busca_usuario,
        busca_campo=busca_campo,
        busca_tipo=busca_tipo,
        data_inicio=data_inicio,
        data_fim=data_fim,
    ).with_only_columns(
        auditoria.c.data_hora.label("Data/Hora"),
        auditoria.c.modulo.label("Módulo"),
        auditoria.c.usuario.label("Usuário"),
        auditoria.c.entidade_tipo.label("Tipo de Registro"),
        auditoria.c.entidade_id.label("Registro"),
        auditoria.c.campo.label("Campo / Evento"),
        auditoria.c.valor_antigo.label("Valor Antigo"),
        auditoria.c.valor_novo.label("Valor Novo"),
        auditoria.c.tipo_alteracao.label("Tipo"),
        auditoria.c.motivo.label("Motivo"),
        auditoria.c.detalhe.label("Detalhe"),
    )
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, "auditoria.ver_global")
        return pd.read_sql(consulta.limit(limite).offset(deslocamento), conexao)


__all__ = ["carregar_auditoria_geral"]
