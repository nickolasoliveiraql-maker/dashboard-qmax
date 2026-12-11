"""Trilha de auditoria única do SGQ (``qmax_auditoria``).

Substitui as três tabelas antigas (``auditoria_alteracoes``,
``auditoria_eventos`` e ``cn_auditoria``). Os registros antigos são copiados
uma única vez pela migração ``qmax_auditoria_importar_legado_v1``; as
tabelas antigas permanecem no banco apenas como arquivo, sem novas gravações.

A tabela é somente inserção: triggers no banco (SQLite e PostgreSQL)
recusam UPDATE, DELETE e TRUNCATE (IATF 16949 §7.5.3 — registros
protegidos contra alteração).

Cada linha é uma *alteração* (campo com valor antigo/novo) ou um *evento*
(``tipo_alteracao == "EVENTO"``, com ``campo`` = tipo do evento e
``detalhe`` = descrição).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable

from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    insert,
    inspect,
    select,
)
from sqlalchemy.sql import Select

from core.audit import valor_auditoria
from core.text_utils import normalizar_codigo
from core.time_utils import agora_utc, intervalo_data_utc
from database.engine import colunas_da_tabela, metadata, migracao


MODULO_CALIBRACAO = "CALIBRAÇÃO"
MODULO_CN = "CN"
MODULO_ACESSO = "ACESSO"
MODULO_QUALIDADE = "QUALIDADE"
MODULO_SISTEMA = "SISTEMA"
MODULO_CADASTROS = "CADASTROS"
MODULOS_AUDITORIA = (
    MODULO_ACESSO,
    MODULO_CADASTROS,
    MODULO_CALIBRACAO,
    MODULO_CN,
    MODULO_QUALIDADE,
    MODULO_SISTEMA,
)

ENTIDADE_EQUIPAMENTO = "EQUIPAMENTO"
ENTIDADE_CN = "CN"
ENTIDADE_USUARIO = "USUÁRIO"

TIPO_EVENTO = "EVENTO"

auditoria = Table(
    "qmax_auditoria",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("data_hora", DateTime(timezone=True), nullable=False),
    Column("usuario", String(320), nullable=False),
    Column("modulo", String(30), nullable=False),
    Column("entidade_tipo", String(50), nullable=False, default=""),
    Column("entidade_id", String(200), nullable=False, default=""),
    # Código normalizado da entidade (busca do histórico de equipamento).
    Column("entidade_chave", String(200), nullable=False, default=""),
    Column("campo", String(200), nullable=False),
    Column("valor_antigo", Text, nullable=False, default=""),
    Column("valor_novo", Text, nullable=False, default=""),
    Column("tipo_alteracao", String(50), nullable=False),
    Column("motivo", Text, nullable=False, default=""),
    Column("detalhe", Text, nullable=False, default=""),
    # Rastreia linhas copiadas das tabelas antigas ("tabela#id").
    Column("origem", String(100), nullable=False, default=""),
)
Index("ix_qmax_auditoria_data_id", auditoria.c.data_hora, auditoria.c.id)
Index(
    "ix_qmax_auditoria_modulo_data",
    auditoria.c.modulo,
    auditoria.c.data_hora,
    auditoria.c.id,
)
Index(
    "ix_qmax_auditoria_entidade",
    auditoria.c.modulo,
    auditoria.c.entidade_chave,
    auditoria.c.data_hora,
)
Index(
    "ix_qmax_auditoria_cn",
    auditoria.c.modulo,
    auditoria.c.entidade_id,
    auditoria.c.tipo_alteracao,
    auditoria.c.id,
)
# Usado pelo bloqueio de login (falhas por e-mail numa janela de tempo).
Index(
    "ix_qmax_auditoria_usuario_campo_data",
    auditoria.c.usuario,
    auditoria.c.campo,
    auditoria.c.data_hora,
)

_TABELAS_LEGADAS = ("auditoria_alteracoes", "auditoria_eventos", "cn_auditoria")

# Tipos de evento gravados pela autenticação/gestão de usuários antes da
# unificação; usados só para classificar o módulo dos registros antigos.
_EVENTOS_LEGADOS_DE_ACESSO = {
    "Solicitação de acesso",
    "Administrador inicial provisionado",
    "Administrador migrado do SQLite",
    "Primeiro administrador recuperado",
    "Senha de administrador redefinida",
    "Login realizado",
    "Tentativa de login inválida",
    "Login bloqueado",
    "Usuário aprovado",
    "Solicitação rejeitada",
    "Perfil alterado",
    "Usuário desativado",
    "Usuário reativado",
}


# ---------------------------------------------------------------------------
# Migrações
# ---------------------------------------------------------------------------


def _tabelas_existentes(conexao: Any) -> set[str]:
    return set(inspect(conexao).get_table_names())


@migracao(
    ordem=10,
    versao="cal_auditoria_codigo_normalizado_v1",
    descricao="Adiciona codigo_normalizado às auditorias da calibração",
)
def _migrar_codigo_normalizado_auditoria(conexao: Any) -> None:
    existentes = _tabelas_existentes(conexao)
    for tabela in ("auditoria_alteracoes", "auditoria_eventos"):
        if tabela not in existentes:
            continue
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
    # Obsoleta desde a tabela única; mantida no registro para bancos que já
    # a aplicaram. O bloqueio de login usa ix_qmax_auditoria_usuario_campo_data.
    return None


def _linhas_legadas(conexao: Any, nome: str) -> Iterable[dict[str, Any]]:
    tabela = Table(nome, MetaData(), autoload_with=conexao)
    consulta = select(tabela).order_by(tabela.c.id)
    return conexao.execute(consulta).mappings()


def _data_hora(valor: Any) -> datetime:
    # Bancos SQLite antigos podem ter a coluna como TEXT (valor em string).
    if isinstance(valor, datetime):
        return valor
    return datetime.fromisoformat(str(valor).strip())


def _converter_alteracao_calibracao(linha: dict[str, Any]) -> dict[str, Any]:
    equipamento = linha.get("equipamento") or ""
    return {
        "data_hora": _data_hora(linha["data_hora"]),
        "usuario": linha["usuario"],
        "modulo": MODULO_CALIBRACAO,
        "entidade_tipo": ENTIDADE_EQUIPAMENTO,
        "entidade_id": equipamento,
        "entidade_chave": linha.get("codigo_normalizado")
        or normalizar_codigo(equipamento),
        "campo": linha["campo"],
        "valor_antigo": linha["valor_antigo"] or "",
        "valor_novo": linha["valor_novo"] or "",
        "tipo_alteracao": linha["tipo_alteracao"],
        "motivo": "",
        "detalhe": "",
        "origem": f"auditoria_alteracoes#{linha['id']}",
    }


def _converter_evento(linha: dict[str, Any]) -> dict[str, Any]:
    equipamento = linha.get("equipamento") or ""
    tipo_evento = linha["tipo_evento"]
    if equipamento:
        modulo = MODULO_CALIBRACAO
    elif tipo_evento in _EVENTOS_LEGADOS_DE_ACESSO:
        modulo = MODULO_ACESSO
    else:
        modulo = MODULO_CALIBRACAO
    return {
        "data_hora": _data_hora(linha["data_hora"]),
        "usuario": linha["usuario"],
        "modulo": modulo,
        "entidade_tipo": ENTIDADE_EQUIPAMENTO if equipamento else "",
        "entidade_id": equipamento,
        "entidade_chave": linha.get("codigo_normalizado")
        or normalizar_codigo(equipamento),
        "campo": tipo_evento,
        "valor_antigo": "",
        "valor_novo": "",
        "tipo_alteracao": TIPO_EVENTO,
        "motivo": "",
        "detalhe": linha["descricao"] or "",
        "origem": f"auditoria_eventos#{linha['id']}",
    }


def _converter_cn(linha: dict[str, Any]) -> dict[str, Any]:
    numero_cn = linha["numero_cn"] or ""
    return {
        "data_hora": _data_hora(linha["data_hora"]),
        "usuario": linha["usuario"],
        "modulo": MODULO_CN,
        "entidade_tipo": ENTIDADE_CN,
        "entidade_id": numero_cn,
        "entidade_chave": normalizar_codigo(numero_cn),
        "campo": linha["campo"],
        "valor_antigo": linha["valor_antigo"] or "",
        "valor_novo": linha["valor_novo"] or "",
        "tipo_alteracao": linha["tipo_alteracao"],
        "motivo": "",
        "detalhe": linha.get("detalhe") or "",
        "origem": f"cn_auditoria#{linha['id']}",
    }


_CONVERSORES = {
    "auditoria_alteracoes": _converter_alteracao_calibracao,
    "auditoria_eventos": _converter_evento,
    "cn_auditoria": _converter_cn,
}


@migracao(
    ordem=12,
    versao="qmax_auditoria_importar_legado_v1",
    descricao="Copia auditoria_alteracoes, auditoria_eventos e cn_auditoria "
    "para a tabela única qmax_auditoria",
)
def _importar_auditorias_legadas(conexao: Any) -> None:
    # Roda numa única transação com o registro da versão: ou copia tudo e
    # marca como aplicada, ou não copia nada.
    existentes = _tabelas_existentes(conexao)
    for nome in _TABELAS_LEGADAS:
        if nome not in existentes:
            continue
        converter = _CONVERSORES[nome]
        lote: list[dict[str, Any]] = []
        for linha in _linhas_legadas(conexao, nome):
            lote.append(converter(dict(linha)))
            if len(lote) >= 1000:
                conexao.execute(insert(auditoria), lote)
                lote = []
        if lote:
            conexao.execute(insert(auditoria), lote)


_MENSAGEM_SOMENTE_INSERCAO = (
    "qmax_auditoria é somente inserção: registros de auditoria não podem "
    "ser alterados nem excluídos."
)


@migracao(
    ordem=13,
    versao="qmax_auditoria_somente_insercao_v1",
    descricao="Triggers que bloqueiam UPDATE/DELETE/TRUNCATE em qmax_auditoria",
)
def _criar_triggers_somente_insercao(conexao: Any) -> None:
    dialeto = conexao.dialect.name
    if dialeto == "sqlite":
        for operacao in ("UPDATE", "DELETE"):
            conexao.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS qmax_auditoria_bloqueia_{operacao.lower()} "
                f"BEFORE {operacao} ON qmax_auditoria "
                f"BEGIN SELECT RAISE(ABORT, '{_MENSAGEM_SOMENTE_INSERCAO}'); END"
            )
    elif dialeto == "postgresql":
        conexao.exec_driver_sql(
            "CREATE OR REPLACE FUNCTION qmax_auditoria_somente_insercao() "
            "RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
            f"RAISE EXCEPTION '{_MENSAGEM_SOMENTE_INSERCAO}'; "
            "END; $$"
        )
        conexao.exec_driver_sql(
            "DROP TRIGGER IF EXISTS qmax_auditoria_bloqueia_alteracao ON qmax_auditoria"
        )
        conexao.exec_driver_sql(
            "CREATE TRIGGER qmax_auditoria_bloqueia_alteracao "
            "BEFORE UPDATE OR DELETE ON qmax_auditoria "
            "FOR EACH ROW EXECUTE FUNCTION qmax_auditoria_somente_insercao()"
        )
        conexao.exec_driver_sql(
            "DROP TRIGGER IF EXISTS qmax_auditoria_bloqueia_truncate ON qmax_auditoria"
        )
        conexao.exec_driver_sql(
            "CREATE TRIGGER qmax_auditoria_bloqueia_truncate "
            "BEFORE TRUNCATE ON qmax_auditoria "
            "FOR EACH STATEMENT EXECUTE FUNCTION qmax_auditoria_somente_insercao()"
        )
    else:
        raise RuntimeError(
            f"Banco '{dialeto}' sem proteção de auditoria implementada."
        )


# ---------------------------------------------------------------------------
# Gravação (sempre na transação do chamador)
# ---------------------------------------------------------------------------


def registrar_alteracao_conexao(
    conexao: Any,
    *,
    usuario: str,
    modulo: str,
    entidade_tipo: str,
    entidade_id: Any,
    campo: str,
    valor_antigo: Any,
    valor_novo: Any,
    tipo_alteracao: str = "EDIÇÃO",
    motivo: str = "",
    detalhe: str = "",
) -> None:
    """Grava uma alteração de campo na transação corrente."""
    conexao.execute(
        insert(auditoria).values(
            **montar_alteracao(
                usuario=usuario,
                modulo=modulo,
                entidade_tipo=entidade_tipo,
                entidade_id=entidade_id,
                campo=campo,
                valor_antigo=valor_antigo,
                valor_novo=valor_novo,
                tipo_alteracao=tipo_alteracao,
                motivo=motivo,
                detalhe=detalhe,
            )
        )
    )


def montar_alteracao(
    *,
    usuario: str,
    modulo: str,
    entidade_tipo: str,
    entidade_id: Any,
    campo: str,
    valor_antigo: Any,
    valor_novo: Any,
    tipo_alteracao: str = "EDIÇÃO",
    motivo: str = "",
    detalhe: str = "",
) -> dict[str, Any]:
    """Linha de auditoria pronta para inserção (usada também em lote)."""
    entidade = valor_auditoria(entidade_id)
    return {
        "data_hora": agora_utc(),
        "usuario": str(usuario).strip(),
        "modulo": modulo,
        "entidade_tipo": entidade_tipo,
        "entidade_id": entidade,
        "entidade_chave": normalizar_codigo(entidade),
        "campo": str(campo).strip(),
        "valor_antigo": valor_auditoria(valor_antigo),
        "valor_novo": valor_auditoria(valor_novo),
        "tipo_alteracao": (tipo_alteracao.strip().upper() or "EDIÇÃO"),
        "motivo": str(motivo or "").strip(),
        "detalhe": str(detalhe or "").strip(),
    }


def registrar_alteracoes_em_lote(conexao: Any, linhas: list[dict[str, Any]]) -> None:
    """Insere várias linhas montadas por ``montar_alteracao`` de uma vez."""
    if linhas:
        conexao.execute(insert(auditoria), linhas)


def registrar_evento_conexao(
    conexao: Any,
    usuario: str,
    tipo_evento: str,
    descricao: str,
    equipamento: str = "",
    *,
    modulo: str = MODULO_SISTEMA,
    entidade_tipo: str | None = None,
    entidade_id: str | None = None,
    motivo: str = "",
) -> None:
    """Grava um evento na transação corrente (não abre transação própria).

    ``equipamento`` é atalho para eventos de calibração ligados a um
    equipamento; para outras entidades use ``entidade_tipo``/``entidade_id``.
    """
    if equipamento:
        entidade_tipo = entidade_tipo or ENTIDADE_EQUIPAMENTO
        entidade_id = equipamento
    entidade = valor_auditoria(entidade_id)
    conexao.execute(
        insert(auditoria).values(
            data_hora=agora_utc(),
            usuario=str(usuario).strip(),
            modulo=modulo,
            entidade_tipo=entidade_tipo or "",
            entidade_id=entidade,
            entidade_chave=normalizar_codigo(entidade),
            campo=tipo_evento,
            valor_antigo="",
            valor_novo="",
            tipo_alteracao=TIPO_EVENTO,
            motivo=str(motivo or "").strip(),
            detalhe=descricao,
        )
    )


# ---------------------------------------------------------------------------
# Consulta (sem verificação de permissão: os chamadores verificam)
# ---------------------------------------------------------------------------


def consulta_auditoria(
    *,
    modulo: str = "",
    somente_eventos: bool | None = None,
    busca_entidade: str = "",
    busca_usuario: str = "",
    busca_campo: str = "",
    busca_tipo: str = "",
    data_inicio: date | None = None,
    data_fim: date | None = None,
) -> Select:
    """Monta a consulta padrão (todas as colunas, mais recentes primeiro).

    ``somente_eventos``: ``True`` só eventos, ``False`` só alterações,
    ``None`` ambos.
    """
    filtros = []
    if modulo:
        filtros.append(auditoria.c.modulo == modulo)
    if somente_eventos is True:
        filtros.append(auditoria.c.tipo_alteracao == TIPO_EVENTO)
    elif somente_eventos is False:
        filtros.append(auditoria.c.tipo_alteracao != TIPO_EVENTO)
    for coluna, termo in (
        (auditoria.c.entidade_id, busca_entidade),
        (auditoria.c.usuario, busca_usuario),
        (auditoria.c.campo, busca_campo),
        (auditoria.c.tipo_alteracao, busca_tipo),
    ):
        termo = (termo or "").strip()
        if termo:
            filtros.append(coluna.contains(termo, autoescape=True))
    inicio_utc, fim_utc = intervalo_data_utc(data_inicio, data_fim)
    if inicio_utc is not None:
        filtros.append(auditoria.c.data_hora >= inicio_utc)
    if fim_utc is not None:
        filtros.append(auditoria.c.data_hora < fim_utc)
    consulta = select(auditoria).order_by(
        auditoria.c.data_hora.desc(), auditoria.c.id.desc()
    )
    if filtros:
        consulta = consulta.where(*filtros)
    return consulta


__all__ = [
    "ENTIDADE_CN",
    "ENTIDADE_EQUIPAMENTO",
    "ENTIDADE_USUARIO",
    "MODULOS_AUDITORIA",
    "MODULO_ACESSO",
    "MODULO_CALIBRACAO",
    "MODULO_CN",
    "MODULO_QUALIDADE",
    "MODULO_SISTEMA",
    "TIPO_EVENTO",
    "auditoria",
    "consulta_auditoria",
    "registrar_alteracao_conexao",
    "registrar_evento_conexao",
]
