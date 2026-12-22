"""Projetos da Curva de Arranque da Qualidade — ciclo A2.

Cada projeto guarda as condições de arranque (A–D), o FTQ do processo
semelhante, os dias de aprendizagem (que definem a curva) e a melhoria
(automática pela curva ou manual). A curva teórica é sempre recalculada por
``core.arranque_calculo``; nada calculado é gravado.

Os números ficam como texto decimal exato (sem float). Os PNs do projeto
(PN cliente, como vem no FTQ) ligam os defeitos à curva no ciclo A3.
Alterar ou encerrar exige motivo; nada é apagado e tudo vai para a
auditoria (módulo QUALIDADE).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import re
from typing import Any, Iterable, Mapping

import pandas as pd
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    insert,
    select,
    update,
)

from core.arranque_calculo import (
    CurvaTeorica,
    curva_por_dias,
    curva_teorica,
    decimal_exato,
    melhoria,
)
from core.auth import exigir_permissao, validar_motivo
from core.time_utils import agora_utc
from database.audit_store import MODULO_QUALIDADE, auditoria, registrar_alteracao_conexao
from database.engine import inicializar_esquema, metadata, obter_engine


PERMISSAO_VER = "arranque.ver"
PERMISSAO_EDITAR = "arranque.editar"
ENTIDADE = "CURVA DE ARRANQUE"
CONDICOES = ("cond_a", "cond_b", "cond_c", "cond_d")
_ROTULOS = {
    "nome": "Projeto", "data_inicio": "Início", "ftq_semelhante": "FTQ do processo semelhante",
    "cond_a": "Condição A", "cond_b": "Condição B", "cond_c": "Condição C",
    "cond_d": "Condição D", "dias": "Dias de aprendizagem", "melhoria_manual": "Melhoria manual",
    "observacao": "Observação", "ativo": "Situação",
}
_MAX_PNS = 200

projetos = Table(
    "qa_arranque_projetos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("nome", String(200), nullable=False, unique=True),
    Column("data_inicio", Date, nullable=False),
    Column("ftq_semelhante", String(40), nullable=False),  # PPM, decimal exato em texto
    Column("cond_a", String(4), nullable=False),
    Column("cond_b", String(4), nullable=False),
    Column("cond_c", String(4), nullable=False),
    Column("cond_d", String(4), nullable=False),
    Column("dias", Integer, nullable=False),
    Column("melhoria_manual", String(40), nullable=False, default=""),  # fração; "" = automática
    Column("observacao", Text, nullable=False, default=""),
    Column("ativo", Boolean, nullable=False, default=True),
    Column("criado_em", DateTime(timezone=True), nullable=False),
    Column("criado_por", String(320), nullable=False),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)

pns = Table(
    "qa_arranque_pns",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("projeto_id", Integer, ForeignKey(projetos.c.id), nullable=False),
    Column("pn", String(60), nullable=False),
    Column("ativo", Boolean, nullable=False, default=True),
    UniqueConstraint("projeto_id", "pn", name="uq_qa_arranque_pn"),
)


# ---------------------------------------------------------------------------
# Validação
# ---------------------------------------------------------------------------


def texto_decimal(valor: Decimal) -> str:
    """Decimal exato em texto simples (sem notação científica nem zeros sobrando)."""
    texto = format(valor.normalize(), "f")
    return texto


def normalizar_pn(valor: Any) -> str:
    return re.sub(r"\s+", "", str(valor or "")).upper()


def _pns(valores: Iterable[Any]) -> list[str]:
    lista = sorted({normalizar_pn(v) for v in valores or ()} - {""})
    if not lista:
        raise ValueError("Informe ao menos um PN do projeto.")
    if len(lista) > _MAX_PNS:
        raise ValueError(f"Use no máximo {_MAX_PNS} PNs por projeto.")
    longos = [pn for pn in lista if len(pn) > 60]
    if longos:
        raise ValueError(f"PN longo demais: {longos[0][:20]}…")
    return lista


def _data(valor: Any) -> date:
    if isinstance(valor, datetime):
        valor = valor.date()
    if not isinstance(valor, date):
        raise ValueError("Informe a data de início.")
    return valor


def _campos(dados: Mapping[str, Any]) -> dict[str, Any]:
    """Valida o projeto inteiro (também calculando a curva) e devolve o que
    vai para o banco."""
    nome = re.sub(r"\s+", " ", str(dados.get("nome") or "")).strip()
    if len(nome) < 3:
        raise ValueError("Informe o nome do projeto (mínimo 3 caracteres).")
    if len(nome) > 200:
        raise ValueError("Nome do projeto: use no máximo 200 caracteres.")
    try:
        dias = int(dados.get("dias"))
    except (TypeError, ValueError):
        raise ValueError("Informe os dias de aprendizagem.") from None
    curva = curva_por_dias(dias)
    manual = dados.get("melhoria_manual")
    manual = "" if manual in (None, "") else texto_decimal(melhoria(curva, manual))
    campos = {
        "nome": nome,
        "data_inicio": _data(dados.get("data_inicio")),
        "ftq_semelhante": texto_decimal(decimal_exato(dados.get("ftq_semelhante"),
                                                      "FTQ do processo semelhante")),
        **{c: str(dados.get(c) or "").strip().upper() for c in CONDICOES},
        "dias": dias,
        "melhoria_manual": manual,
        "observacao": str(dados.get("observacao") or "").strip()[:2000],
    }
    teorica_de(campos)  # recusa FTQ ≤ 0 e condições inválidas
    return campos


def teorica_de(projeto: Mapping[str, Any]) -> CurvaTeorica:
    """Curva teórica exata de um projeto (linha do banco ou ``carregar_arranque``)."""
    return curva_teorica(
        projeto["ftq_semelhante"], projeto["cond_a"], projeto["cond_b"], projeto["cond_c"],
        projeto["cond_d"], curva_por_dias(int(projeto["dias"])),
        melhoria_manual=projeto.get("melhoria_manual") or None)


def _auditar(conexao, usuario, projeto, campo, antigo, novo, tipo="EDIÇÃO", motivo=""):
    registrar_alteracao_conexao(
        conexao, usuario=usuario, modulo=MODULO_QUALIDADE, entidade_tipo=ENTIDADE,
        entidade_id=f"ARR-{projeto}", campo=campo, valor_antigo=antigo, valor_novo=novo,
        tipo_alteracao=tipo, motivo=motivo,
    )


def _nome_livre(conexao, nome: str, exceto: int | None = None) -> None:
    consulta = select(projetos.c.id).where(func.upper(projetos.c.nome) == nome.upper())
    if exceto is not None:
        consulta = consulta.where(projetos.c.id != exceto)
    if conexao.execute(consulta).first() is not None:
        raise ValueError(f"Já existe um projeto chamado {nome}.")


def _projeto(conexao, projeto_id: int):
    linha = conexao.execute(
        select(projetos).where(projetos.c.id == int(projeto_id))).mappings().first()
    if linha is None:
        raise ValueError("Projeto não encontrado.")
    return linha


def _pns_ativos(conexao, projeto_id: int) -> list[str]:
    return sorted(conexao.execute(
        select(pns.c.pn).where(pns.c.projeto_id == projeto_id, pns.c.ativo.is_(True))
    ).scalars())


def _gravar_pns(conexao, projeto_id: int, lista: list[str]) -> tuple[list[str], list[str]]:
    atuais = {linha.pn: linha.ativo for linha in conexao.execute(
        select(pns.c.pn, pns.c.ativo).where(pns.c.projeto_id == projeto_id))}
    novos = [pn for pn in lista if not atuais.get(pn)]
    saem = [pn for pn, ativo in atuais.items() if ativo and pn not in lista]
    for pn in novos:
        if pn in atuais:
            conexao.execute(update(pns).where(pns.c.projeto_id == projeto_id, pns.c.pn == pn)
                            .values(ativo=True))
        else:
            conexao.execute(insert(pns).values(projeto_id=projeto_id, pn=pn, ativo=True))
    if saem:
        conexao.execute(update(pns).where(pns.c.projeto_id == projeto_id, pns.c.pn.in_(saem))
                        .values(ativo=False))
    return novos, saem


# ---------------------------------------------------------------------------
# Escrita
# ---------------------------------------------------------------------------


def criar_projeto(dados: Mapping[str, Any], usuario: str,
                  database_url: str | None = None) -> int:
    campos, lista = _campos(dados), _pns(dados.get("pns"))
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        _nome_livre(conexao, campos["nome"])
        agora = agora_utc()
        projeto_id = int(conexao.execute(insert(projetos).values(
            **campos, ativo=True, criado_em=agora, criado_por=ator["email"],
            atualizado_em=agora, atualizado_por=ator["email"],
        )).inserted_primary_key[0])
        _gravar_pns(conexao, projeto_id, lista)
        _auditar(conexao, ator["email"], projeto_id, "Projeto", "",
                 f"{campos['nome']} — {campos['dias']} dias, PNs {', '.join(lista)}", "CRIAÇÃO")
        return projeto_id


def atualizar_projeto(projeto_id: int, dados: Mapping[str, Any], usuario: str,
                      database_url: str | None = None, *, motivo: str) -> int:
    """Corrige o projeto (inclusive os PNs). Retorna quantos campos mudaram."""
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _projeto(conexao, projeto_id)
        if not atual["ativo"]:
            raise ValueError("Projeto encerrado: reabra antes de alterar.")
        campos = _campos({**dict(atual), **dados})
        if campos["nome"] != atual["nome"]:
            _nome_livre(conexao, campos["nome"], atual["id"])
        mudancas = {c: v for c, v in campos.items() if atual[c] != v}
        if mudancas:
            conexao.execute(update(projetos).where(projetos.c.id == atual["id"]).values(
                **mudancas, atualizado_em=agora_utc(), atualizado_por=ator["email"]))
            for campo, novo in mudancas.items():
                _auditar(conexao, ator["email"], atual["id"], _ROTULOS[campo], atual[campo],
                         novo, motivo=motivo)
        total = len(mudancas)
        if "pns" in dados:
            antes = _pns_ativos(conexao, atual["id"])
            novos, saem = _gravar_pns(conexao, atual["id"], _pns(dados["pns"]))
            if novos or saem:
                _auditar(conexao, ator["email"], atual["id"], "PNs", ", ".join(antes),
                         ", ".join(_pns_ativos(conexao, atual["id"])), motivo=motivo)
                total += 1
        return total


def mudar_situacao(projeto_id: int, ativo: bool, usuario: str,
                   database_url: str | None = None, *, motivo: str) -> None:
    """Encerra (sai da lista principal) ou reabre um projeto."""
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _projeto(conexao, projeto_id)
        if bool(atual["ativo"]) == bool(ativo):
            raise ValueError("O projeto já está " + ("ativo." if ativo else "encerrado."))
        conexao.execute(update(projetos).where(projetos.c.id == atual["id"]).values(
            ativo=bool(ativo), atualizado_em=agora_utc(), atualizado_por=ator["email"]))
        _auditar(conexao, ator["email"], atual["id"], _ROTULOS["ativo"],
                 "encerrado" if ativo else "ativo", "ativo" if ativo else "encerrado",
                 "REABERTURA" if ativo else "ENCERRAMENTO", motivo)


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------


def carregar_arranque(usuario: str, database_url: str | None = None) -> list[dict[str, Any]]:
    """Projetos (ativos primeiro, depois por início mais recente) com os PNs."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        linhas = conexao.execute(select(projetos).order_by(
            projetos.c.ativo.desc(), projetos.c.data_inicio.desc(), projetos.c.nome)
        ).mappings().all()
        por_projeto: dict[int, list[str]] = {}
        for linha in conexao.execute(select(pns.c.projeto_id, pns.c.pn)
                                     .where(pns.c.ativo.is_(True)).order_by(pns.c.pn)):
            por_projeto.setdefault(linha.projeto_id, []).append(linha.pn)
    return [{**dict(linha), "pns": por_projeto.get(linha["id"], [])} for linha in linhas]


def opcoes_pns(usuario: str, database_url: str | None = None) -> list[str]:
    """PNs cliente que já apareceram no FTQ (para escolher sem digitar)."""
    from database.ftq_store import registros  # evita import circular no esquema

    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        textos = conexao.execute(select(registros.c.pn_cliente_texto).distinct()).scalars()
        return sorted({normalizar_pn(t) for t in textos} - {""})


def tabela_curva(teorica: CurvaTeorica) -> pd.DataFrame:
    """Dia de produção × meta exata (a tela arredonda só na exibição)."""
    return pd.DataFrame({"Dia": range(1, teorica.dias + 1), "Meta": list(teorica.valores)})


def versao_arranque(database_url: str | None = None) -> tuple:
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        return tuple(conexao.execute(select(
            select(func.max(auditoria.c.id)).scalar_subquery(),
            select(func.count()).select_from(projetos).scalar_subquery(),
        )).one())


__all__ = [
    "CONDICOES", "PERMISSAO_EDITAR", "PERMISSAO_VER", "atualizar_projeto", "carregar_arranque",
    "criar_projeto", "mudar_situacao", "normalizar_pn", "opcoes_pns", "tabela_curva",
    "teorica_de", "texto_decimal", "versao_arranque",
]
