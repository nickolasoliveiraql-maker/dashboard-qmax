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

from dataclasses import dataclass, field
from datetime import date, datetime, time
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
    dia_produtivo,
    melhoria,
)
from core.auth import exigir_permissao, validar_motivo
from core.time_utils import agora_utc
from database.arranque_import import TURNOS, ler_relatorio
from database.audit_store import MODULO_QUALIDADE, auditoria, registrar_alteracao_conexao
from database.engine import inicializar_esquema, metadata, obter_engine
from database.ftq_store import registros
from database.master_data import CADASTROS

_TURNOS = CADASTROS["turnos"].tabela
VIRADA_PADRAO = time(5, 30)  # início do 1º turno (ftq_store.TURNOS_PADRAO)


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


ORIGEM_RELATORIO = "RELATÓRIO"
ORIGEM_MANUAL = "MANUAL"

producao = Table(
    "qa_arranque_producao",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("projeto_id", Integer, ForeignKey(projetos.c.id), nullable=False),
    Column("data", Date, nullable=False),
    Column("turno", String(4), nullable=False),
    Column("pecas", Integer, nullable=False),
    Column("origem", String(20), nullable=False),
    Column("arquivo", String(200), nullable=False, default=""),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
    UniqueConstraint("projeto_id", "data", "turno", name="uq_qa_arranque_producao"),
)

# Produção planejada (coluna G do relatório), base dos defeitos permitidos nos
# dias que ainda não produziram. Texto decimal exato; "" = célula com erro (#REF!).
planejamento = Table(
    "qa_arranque_planejado",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("projeto_id", Integer, ForeignKey(projetos.c.id), nullable=False),
    Column("data", Date, nullable=False),
    Column("turno", String(4), nullable=False),
    Column("pecas", String(40), nullable=False),
    Column("arquivo", String(200), nullable=False, default=""),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
    UniqueConstraint("projeto_id", "data", "turno", name="uq_qa_arranque_planejado"),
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
# Produção (relatório da engenharia ou lançamento manual)
# ---------------------------------------------------------------------------


@dataclass
class PlanoProducao:
    projeto_id: int
    turno: str
    arquivo: str
    valores: dict[date, int]
    novos: list[date] = field(default_factory=list)
    alterados: list[tuple[date, int, int, str]] = field(default_factory=list)  # data, antes, depois, origem
    iguais: int = 0
    antes_do_inicio: int = 0
    sem_valor: int = 0
    planejado: dict[date, Decimal | None] = field(default_factory=dict)  # para o FTQ Plan
    planejado_mudou: int = 0   # dias com produção planejada nova ou diferente da gravada

    @property
    def tem_mudanca(self) -> bool:
        return bool(self.novos or self.alterados or self.planejado_mudou)


def _texto_planejado(valor: Decimal | None) -> str:
    return "" if valor is None else texto_decimal(valor)


def _planejado_atual(conexao, projeto_id: int, turno: str) -> dict[date, Any]:
    return {linha.data: linha for linha in conexao.execute(
        select(planejamento).where(planejamento.c.projeto_id == projeto_id,
                                   planejamento.c.turno == turno))}


def _turno(turno: Any) -> str:
    if turno not in TURNOS:
        raise ValueError("Escolha o turno do relatório.")
    return turno


def _producao_atual(conexao, projeto_id: int, turno: str) -> dict[date, Any]:
    return {linha.data: linha for linha in conexao.execute(
        select(producao).where(producao.c.projeto_id == projeto_id, producao.c.turno == turno))}


def planejar_producao(projeto_id: int, conteudo: bytes, arquivo: str, turno: Any,
                      usuario: str, database_url: str | None = None) -> PlanoProducao:
    """Compara o relatório com o que já está gravado (nada é escrito)."""
    turno = _turno(turno)
    relatorio = ler_relatorio(conteudo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        projeto = _projeto(conexao, projeto_id)
        atual = _producao_atual(conexao, projeto["id"], turno)
        planejado_atual = _planejado_atual(conexao, projeto["id"], turno)
    plano = PlanoProducao(projeto["id"], turno, str(arquivo or "")[:200], {},
                          sem_valor=relatorio.sem_valor,
                          planejado={d: v for d, v in relatorio.planejado.items()
                                     if d >= projeto["data_inicio"]})
    plano.planejado_mudou = sum(
        d not in planejado_atual or planejado_atual[d].pecas != _texto_planejado(v)
        for d, v in plano.planejado.items())
    for data, pecas in sorted(relatorio.producao.items()):
        if data < projeto["data_inicio"]:
            plano.antes_do_inicio += 1
            continue
        plano.valores[data] = pecas
        if data not in atual:
            plano.novos.append(data)
        elif atual[data].pecas != pecas or atual[data].origem != ORIGEM_RELATORIO:
            plano.alterados.append((data, atual[data].pecas, pecas, atual[data].origem))
        else:
            plano.iguais += 1
    return plano


def gravar_producao(plano: PlanoProducao, usuario: str, database_url: str | None = None) -> int:
    """Grava o relatório (produção real e planejada): ele substitui o que foi
    lançado à mão. Retorna os dias de produção real gravados."""
    if not plano.tem_mudanca:
        return 0
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        projeto = _projeto(conexao, plano.projeto_id)
        if not projeto["ativo"]:
            raise ValueError("Projeto encerrado: reabra antes de lançar produção.")
        atual = _producao_atual(conexao, projeto["id"], plano.turno)
        agora, gravados = agora_utc(), 0
        for data, pecas in sorted(plano.valores.items()):
            existente = atual.get(data)
            valores = dict(pecas=pecas, origem=ORIGEM_RELATORIO, arquivo=plano.arquivo,
                           atualizado_em=agora, atualizado_por=ator["email"])
            if existente is None:
                conexao.execute(insert(producao).values(
                    projeto_id=projeto["id"], data=data, turno=plano.turno, **valores))
            elif existente.pecas != pecas or existente.origem != ORIGEM_RELATORIO:
                conexao.execute(update(producao).where(producao.c.id == existente.id)
                                .values(**valores))
                _auditar(conexao, ator["email"], projeto["id"],
                         f"Produção {data:%d/%m/%Y} {plano.turno} turno",
                         f"{existente.pecas} ({existente.origem.lower()})", pecas,
                         motivo=f"Relatório da engenharia {plano.arquivo}")
            else:
                continue
            gravados += 1
        planejado_atual, planejados = _planejado_atual(conexao, projeto["id"], plano.turno), 0
        for data, valor in sorted(plano.planejado.items()):
            texto, existente = _texto_planejado(valor), planejado_atual.get(data)
            valores = dict(pecas=texto, arquivo=plano.arquivo, atualizado_em=agora,
                           atualizado_por=ator["email"])
            if existente is None:
                conexao.execute(insert(planejamento).values(
                    projeto_id=projeto["id"], data=data, turno=plano.turno, **valores))
            elif existente.pecas != texto:
                conexao.execute(update(planejamento).where(planejamento.c.id == existente.id)
                                .values(**valores))
            else:
                continue
            planejados += 1
        _auditar(conexao, ator["email"], projeto["id"], f"Produção {plano.turno} turno", "",
                 f"{len(plano.novos)} dia(s) novo(s), {len(plano.alterados)} alterado(s), "
                 f"{planejados} planejado(s) atualizado(s) — {plano.arquivo}", "IMPORTAÇÃO")
        return gravados


def lancar_producao(projeto_id: int, data: Any, turno: Any, pecas: Any, usuario: str,
                    database_url: str | None = None, *, motivo: str = "") -> None:
    """Lançamento manual (quando o relatório atrasa). Trocar um valor já
    gravado exige motivo; o relatório, quando chegar, substitui este valor."""
    turno, data = _turno(turno), _data(data)
    if data > date.today():
        raise ValueError("A data da produção não pode ser futura.")
    try:
        quantidade = int(pecas)
    except (TypeError, ValueError):
        raise ValueError("Informe as peças produzidas em número inteiro.") from None
    if isinstance(pecas, bool) or quantidade < 0 or quantidade != pecas:
        raise ValueError("Informe as peças produzidas em número inteiro, sem sinal.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        projeto = _projeto(conexao, projeto_id)
        if not projeto["ativo"]:
            raise ValueError("Projeto encerrado: reabra antes de lançar produção.")
        if data < projeto["data_inicio"]:
            raise ValueError(f"A data é anterior ao início do projeto "
                             f"({projeto['data_inicio']:%d/%m/%Y}).")
        existente = _producao_atual(conexao, projeto["id"], turno).get(data)
        valores = dict(pecas=quantidade, origem=ORIGEM_MANUAL, arquivo="", atualizado_em=agora_utc(),
                       atualizado_por=ator["email"])
        campo = f"Produção {data:%d/%m/%Y} {turno} turno"
        if existente is None:
            conexao.execute(insert(producao).values(
                projeto_id=projeto["id"], data=data, turno=turno, **valores))
            _auditar(conexao, ator["email"], projeto["id"], campo, "", quantidade, "CRIAÇÃO")
            return
        if existente.pecas == quantidade and existente.origem == ORIGEM_MANUAL:
            return
        motivo = validar_motivo(motivo)
        conexao.execute(update(producao).where(producao.c.id == existente.id).values(**valores))
        _auditar(conexao, ator["email"], projeto["id"], campo,
                 f"{existente.pecas} ({existente.origem.lower()})", quantidade, motivo=motivo)


def carregar_curva_real(projeto_id: int, usuario: str,
                        database_url: str | None = None) -> dict[str, Any]:
    """Produção por dia e turno e defeitos do FTQ dos PNs do projeto por dia
    produtivo (todos os turnos e locais, inclusive o GATE)."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        projeto = _projeto(conexao, projeto_id)
        lista_pns = _pns_ativos(conexao, projeto["id"])
        linhas = conexao.execute(
            select(producao.c.data, producao.c.turno, producao.c.pecas, producao.c.origem,
                   producao.c.arquivo)
            .where(producao.c.projeto_id == projeto["id"])
            .order_by(producao.c.data, producao.c.turno)).all()
        planejadas = conexao.execute(
            select(planejamento.c.data, planejamento.c.turno, planejamento.c.pecas)
            .where(planejamento.c.projeto_id == projeto["id"])).all()
        inicios = [h for h in conexao.execute(
            select(_TURNOS.c.hora_inicio).where(_TURNOS.c.ativo.is_(True))).scalars() if h]
        virada = min(inicios) if inicios else VIRADA_PADRAO
        pn_limpo = func.upper(func.replace(func.replace(registros.c.pn_cliente_texto, " ", ""),
                                           "\t", ""))
        momentos = conexao.execute(
            select(registros.c.data_deteccao, registros.c.local_deteccao)
            .where(pn_limpo.in_(lista_pns),
                   registros.c.data_deteccao >= datetime.combine(projeto["data_inicio"], time()))
        ).all() if lista_pns else []
    pecas: dict[date, int] = {}
    pecas_turno: dict[date, dict[str, int]] = {}
    for linha in linhas:
        pecas[linha.data] = pecas.get(linha.data, 0) + int(linha.pecas)
        pecas_turno.setdefault(linha.data, {})[linha.turno] = int(linha.pecas)
    planejado: dict[date, dict[str, Decimal | None]] = {}
    for linha in planejadas:
        planejado.setdefault(linha.data, {})[linha.turno] = (
            Decimal(linha.pecas) if linha.pecas else None)
    defeitos: dict[date, int] = {}
    locais: dict[str, int] = {}
    for momento, local in momentos:
        dia = dia_produtivo(momento, virada)
        if dia >= projeto["data_inicio"]:
            defeitos[dia] = defeitos.get(dia, 0) + 1
            locais[local or "—"] = locais.get(local or "—", 0) + 1
    tabela = pd.DataFrame(
        [(l.data, l.turno, int(l.pecas), l.origem, l.arquivo) for l in linhas],
        columns=["Data", "Turno", "Peças", "Origem", "Arquivo"])
    return {"pecas": pecas, "pecas_turno": pecas_turno, "planejado": planejado,
            "defeitos": defeitos, "locais": locais, "virada": virada, "producao": tabela}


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
            # defeitos novos chegam pela importação do FTQ
            select(func.max(registros.c.id)).scalar_subquery(),
            select(func.count()).select_from(registros).scalar_subquery(),
        )).one())


__all__ = [
    "CONDICOES", "ORIGEM_MANUAL", "ORIGEM_RELATORIO", "PERMISSAO_EDITAR", "PERMISSAO_VER",
    "PlanoProducao", "TURNOS", "atualizar_projeto", "carregar_arranque", "carregar_curva_real",
    "criar_projeto", "gravar_producao", "lancar_producao", "mudar_situacao", "normalizar_pn",
    "opcoes_pns", "planejar_producao", "tabela_curva", "teorica_de", "texto_decimal",
    "versao_arranque",
]
