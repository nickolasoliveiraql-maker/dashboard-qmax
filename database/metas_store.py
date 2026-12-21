"""Metas e Target do programa Conectados com a Qualidade — Fase G, ciclo G3.

Substitui a aba "Target Gerência" da planilha. O sistema CALCULA e o
usuário pode AJUSTAR (exigência do usuário: o target é editável):

- meta mensal da fábrica por ano (ex.: 546 cartões/mês em 2026) — editável;
- gestores da meta (gerentes e líderes) com peso — editáveis;
- M.O de cada gestor = colaboradores ativos (situação ATIVO no RH; afastados
  ficam fora) da sua equipe: SUPERVISOR = gerente, LÍDER = líder;
- target calculado = meta × (peso × M.O) / Σ(peso × M.O) dos GERENTES —
  para gerentes e também para líderes, como na planilha (a equipe do líder
  é parte da do gerente; ex.: 546 × 152 / 4.140 = 20,05);
- target do mês de cada gestor pode ser AJUSTADO (com motivo); o ajuste
  substitui o calculado só naquele mês;
- semanas: target do mês dividido pelos dias úteis (seg–sex) de cada semana
  ISO dentro do mês;
- realizado = cartões Q-MAX (não cancelados) do mês da equipe do gestor:
  gerente → observador é ele ou tem ele como supervisor; líder → cartão
  registrado com ele como líder do observador, ou feito por ele.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    insert,
    select,
    update,
)

from core.auth import exigir_permissao, validar_motivo
from core.time_utils import agora_utc
from database.audit_store import MODULO_QUALIDADE, auditoria, registrar_alteracao_conexao
from database.cartoes_store import STATUS_CANCELADO, cartoes
from database.engine import inicializar_esquema, metadata, obter_engine
from database.master_data import CADASTROS


PERMISSAO_VER = "cartoes.ver"
PERMISSAO_EDITAR = "cartoes.editar"
PAPEL_GERENTE = "GERENTE"
PAPEL_LIDER = "LÍDER"
PAPEIS = (PAPEL_GERENTE, PAPEL_LIDER)
ENTIDADE_META = "META CONECTADOS"
SITUACAO_RH_ATIVA = "ATIVO"

_COLABORADORES = CADASTROS["colaboradores"].tabela

metas_ano = Table(
    "qa_metas_ano",
    metadata,
    Column("ano", Integer, primary_key=True, autoincrement=False),
    Column("meta_mensal", Integer, nullable=False),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)

metas_gestores = Table(
    "qa_metas_gestores",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("gestor_id", Integer, ForeignKey(_COLABORADORES.c.id), nullable=False),
    Column("papel", String(20), nullable=False),
    Column("peso", Numeric(6, 2), nullable=False),
    Column("ativo", Boolean, nullable=False, default=True),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
    UniqueConstraint("gestor_id", "papel", name="uq_qa_metas_gestor_papel"),
)

metas_ajustes = Table(
    "qa_metas_ajustes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ano", Integer, nullable=False),
    Column("mes", Integer, nullable=False),
    Column("gestor_meta_id", Integer, ForeignKey(metas_gestores.c.id), nullable=False),
    Column("target", Numeric(10, 2), nullable=False),
    Column("motivo", Text, nullable=False),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
    UniqueConstraint("ano", "mes", "gestor_meta_id", name="uq_qa_metas_ajuste_mes"),
)


# ---------------------------------------------------------------------------
# Regras puras
# ---------------------------------------------------------------------------


def semanas_do_mes(ano: int, mes: int) -> list[tuple[int, int]]:
    """[(semana ISO, dias úteis dela dentro do mês)], na ordem do mês."""
    dias = calendar.monthrange(ano, mes)[1]
    semanas: dict[int, int] = {}
    for dia in range(1, dias + 1):
        atual = date(ano, mes, dia)
        semana = atual.isocalendar()[1]
        semanas.setdefault(semana, 0)
        if atual.weekday() < 5:
            semanas[semana] += 1
    return list(semanas.items())


def distribuir(meta: float, fatores: dict[Any, float]) -> dict[Any, float]:
    total = sum(fatores.values())
    return {chave: (meta * fator / total if total else 0.0) for chave, fator in fatores.items()}


def _numero(valor: Any, campo: str, *, minimo: float = 0.0) -> Decimal:
    try:
        numero = Decimal(str(valor).replace(",", "."))
    except (InvalidOperation, ValueError) as erro:
        raise ValueError(f"{campo}: informe um número.") from erro
    if not numero.is_finite() or numero < Decimal(str(minimo)):
        raise ValueError(f"{campo}: informe um número maior ou igual a {minimo:g}.")
    return numero


def _auditar(conexao, usuario, entidade, campo, antigo, novo, tipo="EDIÇÃO", motivo=""):
    registrar_alteracao_conexao(
        conexao, usuario=usuario, modulo=MODULO_QUALIDADE, entidade_tipo=ENTIDADE_META,
        entidade_id=entidade, campo=campo, valor_antigo=antigo, valor_novo=novo,
        tipo_alteracao=tipo, motivo=motivo,
    )


def _nome_gestor(conexao, gestor_id) -> str:
    return conexao.execute(
        select(_COLABORADORES.c.descricao).where(_COLABORADORES.c.id == gestor_id)
    ).scalar_one_or_none() or f"#{gestor_id}"


# ---------------------------------------------------------------------------
# Escrita (todas editáveis, com motivo e auditoria)
# ---------------------------------------------------------------------------


def definir_meta_mensal(
    ano: int, meta: Any, usuario: str, database_url: str | None = None, *, motivo: str
) -> None:
    valor = int(_numero(meta, "Meta mensal", minimo=1))
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = conexao.execute(
            select(metas_ano.c.meta_mensal).where(metas_ano.c.ano == int(ano))
        ).scalar_one_or_none()
        if atual == valor:
            return
        valores = dict(meta_mensal=valor, atualizado_em=agora_utc(),
                       atualizado_por=ator["email"])
        if atual is None:
            conexao.execute(insert(metas_ano).values(ano=int(ano), **valores))
        else:
            conexao.execute(update(metas_ano).where(metas_ano.c.ano == int(ano)).values(**valores))
        _auditar(conexao, ator["email"], f"Meta {ano}", "Meta mensal", atual, valor,
                 motivo=motivo)


def adicionar_gestor(
    gestor_id: int, papel: str, peso: Any, usuario: str, database_url: str | None = None
) -> int:
    if papel not in PAPEIS:
        raise ValueError("Papel inválido: use GERENTE ou LÍDER.")
    peso = _numero(peso, "Peso", minimo=0.01)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        colaborador = conexao.execute(
            select(_COLABORADORES.c.descricao, _COLABORADORES.c.ativo)
            .where(_COLABORADORES.c.id == int(gestor_id))
        ).first()
        if colaborador is None or not colaborador.ativo:
            raise ValueError("Selecione um colaborador ativo.")
        existente = conexao.execute(
            select(metas_gestores).where(
                metas_gestores.c.gestor_id == int(gestor_id), metas_gestores.c.papel == papel
            )
        ).mappings().first()
        agora = agora_utc()
        if existente is not None:
            if existente["ativo"]:
                raise ValueError(f"{colaborador.descricao} já é {papel.lower()} da meta.")
            conexao.execute(update(metas_gestores).where(metas_gestores.c.id == existente["id"])
                            .values(ativo=True, peso=peso, atualizado_em=agora,
                                    atualizado_por=ator["email"]))
            gestor_meta_id = existente["id"]
        else:
            gestor_meta_id = conexao.execute(insert(metas_gestores).values(
                gestor_id=int(gestor_id), papel=papel, peso=peso, ativo=True,
                atualizado_em=agora, atualizado_por=ator["email"],
            )).inserted_primary_key[0]
        _auditar(conexao, ator["email"], colaborador.descricao, f"Gestor da meta ({papel})",
                 "", f"peso {peso.normalize()}", "CRIAÇÃO")
        return int(gestor_meta_id)


def atualizar_gestor(
    gestor_meta_id: int,
    usuario: str,
    database_url: str | None = None,
    *,
    motivo: str,
    peso: Any = None,
    ativo: bool | None = None,
) -> None:
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = conexao.execute(
            select(metas_gestores).where(metas_gestores.c.id == int(gestor_meta_id))
        ).mappings().first()
        if atual is None:
            raise ValueError("Gestor da meta não encontrado.")
        mudancas = {}
        if peso is not None:
            novo = _numero(peso, "Peso", minimo=0.01)
            if Decimal(str(atual["peso"])) != novo:
                mudancas["peso"] = novo
        if ativo is not None and bool(atual["ativo"]) != ativo:
            mudancas["ativo"] = ativo
        if not mudancas:
            return
        conexao.execute(update(metas_gestores).where(metas_gestores.c.id == atual["id"])
                        .values(**mudancas, atualizado_em=agora_utc(),
                                atualizado_por=ator["email"]))
        nome = _nome_gestor(conexao, atual["gestor_id"])
        for campo, novo in mudancas.items():
            _auditar(conexao, ator["email"], nome, f"{campo.capitalize()} ({atual['papel']})",
                     atual[campo], novo, motivo=motivo)


def ajustar_target(
    ano: int,
    mes: int,
    gestor_meta_id: int,
    target: Any,
    usuario: str,
    database_url: str | None = None,
    *,
    motivo: str,
) -> None:
    """Fixa o target de um gestor no mês (None remove o ajuste e volta ao
    calculado)."""
    motivo = validar_motivo(motivo)
    if not 1 <= int(mes) <= 12:
        raise ValueError("Mês inválido.")
    novo = None if target is None else _numero(target, "Target", minimo=0)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        gestor = conexao.execute(
            select(metas_gestores).where(metas_gestores.c.id == int(gestor_meta_id))
        ).mappings().first()
        if gestor is None:
            raise ValueError("Gestor da meta não encontrado.")
        filtro = (metas_ajustes.c.ano == int(ano), metas_ajustes.c.mes == int(mes),
                  metas_ajustes.c.gestor_meta_id == gestor["id"])
        atual = conexao.execute(select(metas_ajustes).where(*filtro)).mappings().first()
        antigo = None if atual is None else Decimal(str(atual["target"]))
        if antigo == novo:
            return
        agora = agora_utc()
        if novo is None:
            # Histórico preservado na auditoria; o ajuste deixa de valer.
            conexao.execute(metas_ajustes.delete().where(*filtro))
        elif atual is None:
            conexao.execute(insert(metas_ajustes).values(
                ano=int(ano), mes=int(mes), gestor_meta_id=gestor["id"], target=novo,
                motivo=motivo, atualizado_em=agora, atualizado_por=ator["email"],
            ))
        else:
            conexao.execute(update(metas_ajustes).where(*filtro).values(
                target=novo, motivo=motivo, atualizado_em=agora, atualizado_por=ator["email"],
            ))
        _auditar(
            conexao, ator["email"], _nome_gestor(conexao, gestor["gestor_id"]),
            f"Target ajustado {mes:02d}/{ano}",
            "" if antigo is None else antigo.normalize(),
            "calculado" if novo is None else novo.normalize(),
            motivo=motivo,
        )


# ---------------------------------------------------------------------------
# Cálculo
# ---------------------------------------------------------------------------


def meta_mensal(conexao: Any, ano: int) -> int | None:
    return conexao.execute(
        select(metas_ano.c.meta_mensal).where(metas_ano.c.ano == int(ano))
    ).scalar_one_or_none()


def _carregar_base(
    usuario: str, ano: int, inicio: date, fim: date, database_url: str | None
) -> dict[str, Any]:
    """Dados do cálculo numa leitura só (cartões em [inicio, fim))."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        meta = meta_mensal(conexao, ano)
        gestores = conexao.execute(
            select(metas_gestores, _COLABORADORES.c.descricao.label("nome"),
                   _COLABORADORES.c.turno)
            .join(_COLABORADORES, metas_gestores.c.gestor_id == _COLABORADORES.c.id)
            .where(metas_gestores.c.ativo.is_(True))
            .order_by(metas_gestores.c.papel, _COLABORADORES.c.descricao)
        ).mappings().all()
        equipe = conexao.execute(
            select(_COLABORADORES.c.id, _COLABORADORES.c.lider_id,
                   _COLABORADORES.c.supervisor_id, _COLABORADORES.c.situacao,
                   _COLABORADORES.c.ativo)
        ).mappings().all()
        ajustes = {
            (linha.mes, linha.gestor_meta_id): float(linha.target)
            for linha in conexao.execute(
                select(metas_ajustes.c.mes, metas_ajustes.c.gestor_meta_id,
                       metas_ajustes.c.target)
                .where(metas_ajustes.c.ano == ano)
            )
        }
        cartoes_periodo = conexao.execute(
            select(cartoes.c.data_observacao, cartoes.c.observador_id, cartoes.c.lider_id)
            .where(cartoes.c.data_observacao >= inicio, cartoes.c.data_observacao < fim,
                   cartoes.c.status != STATUS_CANCELADO)
        ).mappings().all()
    return {"meta": meta, "gestores": gestores, "equipe": equipe, "ajustes": ajustes,
            "cartoes": cartoes_periodo}


def _limites_mes(ano: int, mes: int) -> tuple[date, date]:
    return (date(ano, mes, 1),
            date(ano, mes, calendar.monthrange(ano, mes)[1]) + timedelta(days=1))


def calcular_target(
    usuario: str, ano: int, mes: int, database_url: str | None = None
) -> dict[str, Any]:
    """Painel do mês: meta, semanas e, por gestor, M.O, fator, target
    (calculado/ajustado), realizado por semana e no mês."""
    base = _carregar_base(usuario, ano, *_limites_mes(ano, mes), database_url)
    return _montar_painel(base, ano, mes)


def evolucao_anual(
    usuario: str, ano: int, database_url: str | None = None
) -> pd.DataFrame:
    """Target e realizado dos gerentes mês a mês, pela mesma regra do painel
    mensal (M.O atual do cadastro; ajustes de cada mês)."""
    base = _carregar_base(usuario, ano, date(ano, 1, 1), date(ano + 1, 1, 1), database_url)
    linhas = []
    for mes in range(1, 13):
        inicio, fim = _limites_mes(ano, mes)
        do_mes = [c for c in base["cartoes"] if inicio <= c["data_observacao"] < fim]
        tabela = _montar_painel({**base, "cartoes": do_mes}, ano, mes)["tabela"]
        gerentes = tabela[tabela["Papel"] == PAPEL_GERENTE] if not tabela.empty else None
        linhas.append({
            "Mês": mes,
            "Target": float(gerentes["Target"].sum()) if gerentes is not None else 0.0,
            "Realizado": int(gerentes["Realizado"].sum()) if gerentes is not None else 0,
        })
    return pd.DataFrame(linhas)


def versao_metas(database_url: str | None = None) -> tuple:
    """Assinatura barata de metas, ajustes, gestores e equipe (caches de tela)."""
    inicializar_esquema(database_url)
    # Os horários são gravados em segundos; o id da auditoria distingue duas
    # alterações no mesmo segundo.
    colunas = [select(func.max(auditoria.c.id)).scalar_subquery()]
    for tabela in (metas_ano, metas_gestores, metas_ajustes, _COLABORADORES):
        colunas.append(select(func.count()).select_from(tabela).scalar_subquery())
        colunas.append(select(func.max(tabela.c.atualizado_em)).scalar_subquery())
    with obter_engine(database_url).connect() as conexao:
        return tuple(conexao.execute(select(*colunas)).one())


def _montar_painel(base: dict[str, Any], ano: int, mes: int) -> dict[str, Any]:
    meta, gestores, equipe = base["meta"], base["gestores"], base["equipe"]
    cartoes_mes = base["cartoes"]
    ajustes = {gestor: target for (m, gestor), target in base["ajustes"].items() if m == mes}
    semanas = semanas_do_mes(ano, mes)
    dias_uteis = sum(d for _, d in semanas) or 1
    supervisor_de = {p["id"]: p["supervisor_id"] for p in equipe}
    ativos_rh = [
        p for p in equipe
        if p["ativo"] and str(p["situacao"] or "").strip().upper() == SITUACAO_RH_ATIVA
    ]

    def mao_de_obra(gestor) -> int:
        campo = "supervisor_id" if gestor["papel"] == PAPEL_GERENTE else "lider_id"
        return sum(1 for p in ativos_rh if p[campo] == gestor["gestor_id"])

    def credita(gestor, cartao) -> bool:
        if cartao["observador_id"] == gestor["gestor_id"]:
            return True
        if gestor["papel"] == PAPEL_GERENTE:
            return supervisor_de.get(cartao["observador_id"]) == gestor["gestor_id"]
        return cartao["lider_id"] == gestor["gestor_id"]

    mo = {g["id"]: mao_de_obra(g) for g in gestores}
    fatores = {g["id"]: float(g["peso"]) * mo[g["id"]] for g in gestores}
    soma_gerentes = sum(fatores[g["id"]] for g in gestores if g["papel"] == PAPEL_GERENTE)
    linhas = []
    for papel in PAPEIS:
        grupo = [g for g in gestores if g["papel"] == papel]
        # Como na planilha: a equipe do líder é parte da do gerente, então o
        # líder recebe a fração da meta sobre o total dos GERENTES (sem
        # gerentes cadastrados, sobre o próprio grupo).
        denominador = soma_gerentes or sum(fatores[g["id"]] for g in grupo)
        calculados = {
            g["id"]: (float(meta or 0) * fatores[g["id"]] / denominador if denominador else 0.0)
            for g in grupo
        }
        for g in grupo:
            target = ajustes.get(g["id"], calculados[g["id"]])
            linha = {
                "id": g["id"], "Gestor": g["nome"], "Papel": papel, "Turno": g["turno"] or "",
                "Peso": float(g["peso"]), "M.O": mo[g["id"]], "Fator": fatores[g["id"]],
                "Target calculado": round(calculados[g["id"]], 1),
                "Ajustado": g["id"] in ajustes, "Target": round(target, 1),
            }
            realizado_mes = 0
            for semana, dias in semanas:
                feitos = sum(
                    1 for c in cartoes_mes
                    if c["data_observacao"].isocalendar()[1] == semana and credita(g, c)
                )
                realizado_mes += feitos
                linha[f"Target S{semana}"] = round(target * dias / dias_uteis, 1)
                linha[f"Realizado S{semana}"] = feitos
            linha["Realizado"] = realizado_mes
            linha["Pendente"] = max(0, round(target - realizado_mes))
            linha["Atingimento"] = realizado_mes / target if target else 0.0
            linhas.append(linha)
    return {
        "ano": ano, "mes": mes, "meta_mensal": meta, "semanas": semanas,
        "tabela": pd.DataFrame(linhas),
    }


def listar_gestores(usuario: str, database_url: str | None = None) -> pd.DataFrame:
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        return pd.DataFrame(conexao.execute(
            select(metas_gestores.c.id, _COLABORADORES.c.codigo.label("Matrícula"),
                   _COLABORADORES.c.descricao.label("Gestor"),
                   metas_gestores.c.papel.label("Papel"), metas_gestores.c.peso.label("Peso"),
                   metas_gestores.c.ativo.label("Ativo"))
            .join(_COLABORADORES, metas_gestores.c.gestor_id == _COLABORADORES.c.id)
            .order_by(metas_gestores.c.papel, _COLABORADORES.c.descricao)
        ).mappings().all(), columns=["id", "Matrícula", "Gestor", "Papel", "Peso", "Ativo"])


__all__ = [
    "PAPEIS",
    "PAPEL_GERENTE",
    "PAPEL_LIDER",
    "adicionar_gestor",
    "ajustar_target",
    "atualizar_gestor",
    "calcular_target",
    "definir_meta_mensal",
    "distribuir",
    "evolucao_anual",
    "listar_gestores",
    "semanas_do_mes",
    "versao_metas",
]
