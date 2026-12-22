"""Ações de contenção do FTQ, abertas a partir do Radar de surtos.

Um surto é o mesmo produto + posto + conector + defeito repetido no mesmo dia
e turno. A contenção guarda essa identificação (retrato do surto no momento
da abertura), a ação imediata, o responsável e o prazo.

Regras:
- só uma contenção aberta por surto;
- prazo de uma contenção nova não pode estar no passado;
- concluir exige evidência; cancelar exige motivo; nada é apagado;
- toda alteração vai para a auditoria única (módulo QUALIDADE).
"""

from __future__ import annotations

from datetime import date, datetime
import hashlib
from typing import Any, Mapping

import pandas as pd
from sqlalchemy import (
    Column,
    Date,
    DateTime,
    Index,
    Integer,
    String,
    Table,
    Text,
    insert,
    select,
    update,
)

from core.auth import exigir_permissao, validar_motivo
from core.time_utils import agora_utc
from database.audit_store import MODULO_QUALIDADE, registrar_alteracao_conexao
from database.engine import inicializar_esquema, metadata, obter_engine


PERMISSAO_VER = "ftq.ver"
PERMISSAO_EDITAR = "ftq.contencao"
ENTIDADE = "CONTENÇÃO FTQ"

ABERTA = "ABERTA"
CONCLUIDA = "CONCLUÍDA"
CANCELADA = "CANCELADA"
VENCIDA = "VENCIDA"  # situação calculada: aberta com prazo passado

CAMPOS_SURTO = ("dia", "turno", "produto", "posto", "conector", "defeito")
_MINIMO_TEXTO = 5

contencoes = Table(
    "qa_ftq_contencoes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chave_surto", String(64), nullable=False),
    Column("dia", Date, nullable=False),
    Column("turno", String(60), nullable=False),
    Column("produto", String(300), nullable=False),
    Column("posto", String(300), nullable=False),
    Column("conector", String(300), nullable=False),
    Column("defeito", String(300), nullable=False),
    Column("ocorrencias", Integer, nullable=False),
    Column("janela", String(20), nullable=False, default=""),
    Column("acao", Text, nullable=False),
    Column("responsavel", String(300), nullable=False),
    Column("prazo", Date, nullable=False),
    Column("status", String(20), nullable=False),
    Column("concluido_em", Date),
    Column("evidencia", Text, nullable=False, default=""),
    Column("motivo_cancelamento", Text, nullable=False, default=""),
    Column("criado_em", DateTime(timezone=True), nullable=False),
    Column("criado_por", String(320), nullable=False),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)
Index("ix_qa_ftq_contencoes_chave", contencoes.c.chave_surto)
Index("ix_qa_ftq_contencoes_status_prazo", contencoes.c.status, contencoes.c.prazo)


# ---------------------------------------------------------------------------
# Regras puras
# ---------------------------------------------------------------------------


def _dia(valor: Any) -> date:
    if isinstance(valor, pd.Timestamp):
        return valor.date()
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor).strip()[:10])
    except ValueError as erro:
        raise ValueError("Dia do surto inválido.") from erro


def _texto(valor: Any) -> str:
    return " ".join(str(valor if valor is not None else "").split())


def chave_surto(surto: Mapping[str, Any]) -> str:
    """Identidade estável do surto (dia, turno, produto, posto, conector, defeito)."""
    partes = [_dia(surto["dia"]).isoformat()]
    partes += [_texto(surto[campo]).upper() for campo in CAMPOS_SURTO[1:]]
    return hashlib.sha256("|".join(partes).encode("utf-8")).hexdigest()


def situacao(status: str, prazo: date, hoje: date | None = None) -> str:
    if status == ABERTA and prazo < (hoje or date.today()):
        return VENCIDA
    return status


def _exigir_texto(valor: Any, rotulo: str, minimo: int = 1) -> str:
    texto = str(valor or "").strip()
    if len(texto) < minimo:
        sufixo = f" (mínimo {minimo} caracteres)." if minimo > 1 else "."
        raise ValueError(f"Informe {rotulo}{sufixo}")
    return texto


def _auditar(conexao, usuario, contencao_id, campo, antigo, novo, tipo="EDIÇÃO", motivo=""):
    registrar_alteracao_conexao(
        conexao, usuario=usuario, modulo=MODULO_QUALIDADE, entidade_tipo=ENTIDADE,
        entidade_id=f"CT-{contencao_id}", campo=campo, valor_antigo=antigo,
        valor_novo=novo, tipo_alteracao=tipo, motivo=motivo,
    )


# ---------------------------------------------------------------------------
# Escrita
# ---------------------------------------------------------------------------


def criar_contencao(surto: Mapping[str, Any], dados: Mapping[str, Any], usuario: str,
                    database_url: str | None = None) -> int:
    """Abre a contenção de um surto. Retorna o número (CT-n)."""
    acao = _exigir_texto(dados.get("acao"), "a ação de contenção", _MINIMO_TEXTO)
    responsavel = " ".join(_exigir_texto(dados.get("responsavel"), "o responsável").split())
    prazo = dados.get("prazo")
    if not isinstance(prazo, date):
        raise ValueError("Informe o prazo.")
    if isinstance(prazo, datetime):
        prazo = prazo.date()
    if prazo < date.today():
        raise ValueError("O prazo não pode estar no passado.")
    ocorrencias = int(surto["ocorrencias"])
    if ocorrencias < 1:
        raise ValueError("Surto sem ocorrências.")
    chave = chave_surto(surto)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        aberta = conexao.execute(select(contencoes.c.id).where(
            contencoes.c.chave_surto == chave, contencoes.c.status == ABERTA)).scalar()
        if aberta is not None:
            raise ValueError(f"Este surto já tem a contenção CT-{aberta} aberta.")
        agora = agora_utc()
        contencao_id = int(conexao.execute(insert(contencoes).values(
            chave_surto=chave, dia=_dia(surto["dia"]),
            **{campo: _texto(surto[campo]) for campo in CAMPOS_SURTO[1:]},
            ocorrencias=ocorrencias, janela=_texto(surto.get("janela")),
            acao=acao, responsavel=responsavel, prazo=prazo, status=ABERTA,
            criado_em=agora, criado_por=ator["email"],
            atualizado_em=agora, atualizado_por=ator["email"],
        )).inserted_primary_key[0])
        _auditar(conexao, ator["email"], contencao_id, "Contenção", "",
                 f"{_texto(surto['produto'])} · posto {_texto(surto['posto'])} · "
                 f"{_texto(surto['defeito'])} — {acao}", "CRIAÇÃO")
        return contencao_id


def _aberta(conexao: Any, contencao_id: int):
    linha = conexao.execute(
        select(contencoes).where(contencoes.c.id == int(contencao_id))
    ).mappings().first()
    if linha is None:
        raise ValueError(f"Contenção CT-{contencao_id} não encontrada.")
    if linha["status"] != ABERTA:
        raise ValueError(f"A contenção CT-{contencao_id} já está {linha['status'].lower()}.")
    return linha


def concluir_contencao(contencao_id: int, evidencia: str, usuario: str,
                       database_url: str | None = None) -> None:
    evidencia = _exigir_texto(evidencia, "a evidência", _MINIMO_TEXTO)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _aberta(conexao, contencao_id)
        conexao.execute(update(contencoes).where(contencoes.c.id == atual["id"]).values(
            status=CONCLUIDA, concluido_em=date.today(), evidencia=evidencia,
            atualizado_em=agora_utc(), atualizado_por=ator["email"]))
        _auditar(conexao, ator["email"], atual["id"], "Situação", ABERTA, CONCLUIDA,
                 "CONCLUSÃO", evidencia)


def cancelar_contencao(contencao_id: int, motivo: str, usuario: str,
                       database_url: str | None = None) -> None:
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _aberta(conexao, contencao_id)
        conexao.execute(update(contencoes).where(contencoes.c.id == atual["id"]).values(
            status=CANCELADA, motivo_cancelamento=motivo,
            atualizado_em=agora_utc(), atualizado_por=ator["email"]))
        _auditar(conexao, ator["email"], atual["id"], "Situação", ABERTA, CANCELADA,
                 "CANCELAMENTO", motivo)


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------


def listar_contencoes(usuario: str, database_url: str | None = None) -> pd.DataFrame:
    """Todas as contenções, mais recentes primeiro, com a situação calculada."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        linhas = conexao.execute(
            select(contencoes).order_by(contencoes.c.id.desc())
        ).mappings().all()
    tabela = pd.DataFrame([dict(linha) for linha in linhas],
                          columns=[coluna.name for coluna in contencoes.columns])
    hoje = date.today()
    tabela["situacao"] = [situacao(s, p, hoje) for s, p in zip(tabela["status"], tabela["prazo"])]
    return tabela


def contencao_por_surto(tabela: pd.DataFrame) -> dict[str, Mapping[str, Any]]:
    """Contenção que representa cada surto: a aberta; senão a mais recente
    concluída (canceladas não contam, o surto volta a pedir contenção)."""
    resultado: dict[str, Mapping[str, Any]] = {}
    for linha in tabela.sort_values("id").to_dict("records"):
        if linha["status"] == CANCELADA:
            continue
        atual = resultado.get(linha["chave_surto"])
        if atual is None or atual["status"] != ABERTA:
            resultado[linha["chave_surto"]] = linha
    return resultado
