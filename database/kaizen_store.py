"""Kaizen da equipe da Qualidade — Fase G, ciclo K1.

Substitui a aba "Qualidade" da planilha Conectados (que só tinha a quantidade
por pessoa). Regras definidas pelo usuário em 2026-12-21:

- só a equipe da Qualidade participa: a lista de participantes é editável e
  quem sai deixa de contar na meta, sem perder o histórico;
- meta anual por pessoa (12 por padrão), editável por ano, com motivo;
- etapas: ideia → em andamento → concluído; só o concluído conta na meta, no
  ano e no mês da conclusão;
- concluir exige o resultado; voltar etapa, corrigir e cancelar exigem
  motivo; nada é apagado e tudo vai para a auditoria (módulo QUALIDADE).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable, Mapping

import pandas as pd
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError

from core.auth import exigir_permissao, validar_motivo
from core.time_utils import agora_utc
from database.audit_store import MODULO_QUALIDADE, auditoria, registrar_alteracao_conexao
from database.engine import inicializar_esquema, metadata, obter_engine
from database.master_data import CADASTROS


PERMISSAO_VER = "kaizen.ver"
PERMISSAO_EDITAR = "kaizen.editar"
ENTIDADE = "KAIZEN"

ETAPA_IDEIA = "IDEIA"
ETAPA_ANDAMENTO = "EM ANDAMENTO"
ETAPA_CONCLUIDO = "CONCLUÍDO"
CANCELADO = "CANCELADO"
ETAPAS = (ETAPA_IDEIA, ETAPA_ANDAMENTO, ETAPA_CONCLUIDO)
META_PADRAO = 12

_CAMPO_DATA = {
    ETAPA_IDEIA: "data_ideia", ETAPA_ANDAMENTO: "data_inicio", ETAPA_CONCLUIDO: "concluido_em",
}
_COLABORADORES = CADASTROS["colaboradores"].tabela

kaizens = Table(
    "qa_kaizens",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("numero", Integer, nullable=False, unique=True),
    Column("colaborador_id", Integer, ForeignKey(_COLABORADORES.c.id), nullable=False),
    Column("colaborador_nome", String(300), nullable=False),
    Column("titulo", String(300), nullable=False),
    Column("area", String(300), nullable=False),
    Column("antes", Text, nullable=False, default=""),
    Column("resultado", Text, nullable=False, default=""),
    Column("ganho", Text, nullable=False, default=""),
    Column("etapa", String(20), nullable=False),
    Column("data_ideia", Date, nullable=False),
    Column("data_inicio", Date),
    Column("concluido_em", Date),
    Column("motivo_cancelamento", Text, nullable=False, default=""),
    Column("criado_em", DateTime(timezone=True), nullable=False),
    Column("criado_por", String(320), nullable=False),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)
Index("ix_qa_kaizens_colaborador", kaizens.c.colaborador_id)
Index("ix_qa_kaizens_concluido", kaizens.c.concluido_em)

participantes = Table(
    "qa_kaizen_participantes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("colaborador_id", Integer, ForeignKey(_COLABORADORES.c.id), nullable=False,
           unique=True),
    Column("ativo", Boolean, nullable=False, default=True),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)

metas = Table(
    "qa_kaizen_metas",
    metadata,
    Column("ano", Integer, primary_key=True, autoincrement=False),
    Column("meta_pessoa", Integer, nullable=False),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)


# ---------------------------------------------------------------------------
# Validação e auditoria
# ---------------------------------------------------------------------------


def _texto(valor: Any, campo: str, minimo: int = 0, maximo: int | None = None) -> str:
    texto = str(valor or "").strip()
    if len(texto) < minimo:
        raise ValueError(f"Informe {campo} (mínimo {minimo} caracteres).")
    if maximo and len(texto) > maximo:
        raise ValueError(f"{campo.capitalize()}: use no máximo {maximo} caracteres.")
    return texto


def _data(valor: Any) -> date:
    if isinstance(valor, datetime):
        valor = valor.date()
    if not isinstance(valor, date):
        raise ValueError("Informe uma data válida.")
    if valor > date.today():
        raise ValueError("A data não pode ser futura.")
    return valor


def _auditar(conexao, usuario, entidade, campo, antigo, novo, tipo="EDIÇÃO", motivo=""):
    registrar_alteracao_conexao(
        conexao, usuario=usuario, modulo=MODULO_QUALIDADE, entidade_tipo=ENTIDADE,
        entidade_id=entidade, campo=campo, valor_antigo=antigo, valor_novo=novo,
        tipo_alteracao=tipo, motivo=motivo,
    )


def _campos_texto(dados: Mapping[str, Any], etapa: str) -> dict[str, str]:
    return {
        "titulo": _texto(dados.get("titulo"), "o título", 5, 300),
        "area": _texto(dados.get("area"), "a área", 2, 300),
        "antes": _texto(dados.get("antes"), "a situação anterior"),
        "resultado": _texto(dados.get("resultado"), "o resultado",
                            5 if etapa == ETAPA_CONCLUIDO else 0),
        "ganho": _texto(dados.get("ganho"), "o ganho"),
    }


def _participante_ativo(conexao, colaborador_id: Any):
    pessoa = conexao.execute(
        select(_COLABORADORES.c.id, _COLABORADORES.c.descricao)
        .join(participantes, participantes.c.colaborador_id == _COLABORADORES.c.id)
        .where(_COLABORADORES.c.id == int(colaborador_id or 0), participantes.c.ativo.is_(True))
    ).first()
    if pessoa is None:
        raise ValueError("Selecione uma pessoa da lista de participantes.")
    return pessoa


def _kaizen(conexao, numero: int):
    linha = conexao.execute(
        select(kaizens).where(kaizens.c.numero == int(numero))
    ).mappings().first()
    if linha is None:
        raise ValueError(f"Kaizen {numero} não encontrado.")
    if linha["etapa"] == CANCELADO:
        raise ValueError("Este Kaizen foi cancelado e não pode ser alterado.")
    return linha


def _gravar(conexao, kaizen, valores, usuario, *, tipo="EDIÇÃO", motivo="") -> int:
    mudancas = {campo: novo for campo, novo in valores.items() if kaizen[campo] != novo}
    if not mudancas:
        return 0
    conexao.execute(update(kaizens).where(kaizens.c.id == kaizen["id"]).values(
        **mudancas, atualizado_em=agora_utc(), atualizado_por=usuario))
    for campo, novo in mudancas.items():
        _auditar(conexao, usuario, f"KZ-{kaizen['numero']}", campo, kaizen[campo], novo,
                 tipo, motivo)
    return len(mudancas)


# ---------------------------------------------------------------------------
# Kaizens
# ---------------------------------------------------------------------------


def criar_kaizen(
    dados: Mapping[str, Any], usuario: str, database_url: str | None = None
) -> int:
    """Lança um Kaizen em qualquer etapa; ``data`` é a data dessa etapa (as
    anteriores recebem a mesma). Retorna o número."""
    etapa = dados.get("etapa") or ETAPA_IDEIA
    if etapa not in ETAPAS:
        raise ValueError("Etapa inválida.")
    quando = _data(dados.get("data"))
    textos = _campos_texto(dados, etapa)
    datas = {_CAMPO_DATA[e]: quando for e in ETAPAS[:ETAPAS.index(etapa) + 1]}
    inicializar_esquema(database_url)
    for tentativa in range(3):
        try:
            with obter_engine(database_url).begin() as conexao:
                ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
                pessoa = _participante_ativo(conexao, dados.get("colaborador_id"))
                numero = int(conexao.execute(
                    select(func.coalesce(func.max(kaizens.c.numero), 0))).scalar_one()) + 1
                agora = agora_utc()
                conexao.execute(insert(kaizens).values(
                    numero=numero, colaborador_id=pessoa.id, colaborador_nome=pessoa.descricao,
                    etapa=etapa, criado_em=agora, criado_por=ator["email"],
                    atualizado_em=agora, atualizado_por=ator["email"], **textos, **datas,
                ))
                _auditar(conexao, ator["email"], f"KZ-{numero}", "Kaizen", "",
                         f"{pessoa.descricao} — {textos['titulo']} ({etapa})", "CRIAÇÃO")
                return numero
        except IntegrityError:
            if tentativa == 2:  # dois lançamentos simultâneos pegaram o mesmo número
                raise
    raise RuntimeError("Não foi possível numerar o Kaizen.")


def atualizar_kaizen(
    numero: int, alteracoes: Mapping[str, Any], usuario: str,
    database_url: str | None = None, *, motivo: str,
) -> int:
    """Corrige os textos de um Kaizen. Retorna quantos campos mudaram."""
    invalidos = set(alteracoes) - {"titulo", "area", "antes", "resultado", "ganho"}
    if invalidos:
        raise ValueError(f"Campos não editáveis: {', '.join(sorted(invalidos))}.")
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        kaizen = _kaizen(conexao, numero)
        textos = _campos_texto({**dict(kaizen), **alteracoes}, kaizen["etapa"])
        return _gravar(conexao, kaizen, textos, ator["email"], motivo=motivo)


def mudar_etapa(
    numero: int, etapa: str, usuario: str, database_url: str | None = None, *,
    quando: date | None = None, resultado: str | None = None, ganho: str | None = None,
    motivo: str = "",
) -> None:
    """Avança o Kaizen (concluir exige o resultado) ou volta uma etapa
    registrada por engano (exige motivo e limpa as datas posteriores)."""
    if etapa not in ETAPAS:
        raise ValueError("Etapa inválida.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        kaizen = _kaizen(conexao, numero)
        atual, nova = ETAPAS.index(kaizen["etapa"]), ETAPAS.index(etapa)
        if atual == nova:
            raise ValueError("O Kaizen já está nesta etapa.")
        valores: dict[str, Any] = {"etapa": etapa}
        if nova < atual:
            motivo = validar_motivo(motivo)
            valores.update({_CAMPO_DATA[e]: None for e in ETAPAS[nova + 1:]})
        else:
            quando = _data(quando or date.today())
            anterior = max(d for d in (kaizen["data_ideia"], kaizen["data_inicio"]) if d)
            if quando < anterior:
                raise ValueError(
                    f"A data não pode ser anterior à da etapa atual ({anterior:%d/%m/%Y}).")
            valores.update({_CAMPO_DATA[e]: quando for e in ETAPAS[atual + 1:nova + 1]})
            if resultado is not None:
                valores["resultado"] = resultado
            if ganho is not None:
                valores["ganho"] = ganho
            textos = _campos_texto({**dict(kaizen), **valores}, etapa)
            valores.update({c: textos[c] for c in ("resultado", "ganho")})
        _gravar(conexao, kaizen, valores, ator["email"], tipo="ETAPA", motivo=motivo)


def cancelar_kaizen(
    numero: int, usuario: str, database_url: str | None = None, *, motivo: str
) -> None:
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        _gravar(conexao, _kaizen(conexao, numero),
                {"etapa": CANCELADO, "motivo_cancelamento": motivo},
                ator["email"], tipo="CANCELAMENTO", motivo=motivo)


# ---------------------------------------------------------------------------
# Participantes e meta
# ---------------------------------------------------------------------------


def incluir_participantes(
    colaborador_ids: Iterable[int], usuario: str, database_url: str | None = None
) -> int:
    """Inclui (ou traz de volta) pessoas na lista. Retorna quantas entraram."""
    ids = sorted({int(i) for i in colaborador_ids})
    if not ids:
        raise ValueError("Selecione ao menos uma pessoa.")
    inicializar_esquema(database_url)
    incluidos = 0
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        for colaborador_id in ids:
            pessoa = conexao.execute(
                select(_COLABORADORES.c.descricao, _COLABORADORES.c.ativo)
                .where(_COLABORADORES.c.id == colaborador_id)
            ).first()
            if pessoa is None or not pessoa.ativo:
                raise ValueError("Selecione um colaborador ativo.")
            atual = conexao.execute(
                select(participantes).where(participantes.c.colaborador_id == colaborador_id)
            ).mappings().first()
            if atual is not None and atual["ativo"]:
                continue
            valores = dict(ativo=True, atualizado_em=agora_utc(), atualizado_por=ator["email"])
            if atual is None:
                conexao.execute(insert(participantes).values(
                    colaborador_id=colaborador_id, **valores))
            else:
                conexao.execute(update(participantes)
                                .where(participantes.c.id == atual["id"]).values(**valores))
            _auditar(conexao, ator["email"], pessoa.descricao, "Participante", "",
                     "incluído", "CRIAÇÃO")
            incluidos += 1
    return incluidos


def retirar_participante(
    colaborador_id: int, usuario: str, database_url: str | None = None, *, motivo: str
) -> None:
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        pessoa = _participante_ativo(conexao, colaborador_id)
        conexao.execute(
            update(participantes).where(participantes.c.colaborador_id == pessoa.id)
            .values(ativo=False, atualizado_em=agora_utc(), atualizado_por=ator["email"]))
        _auditar(conexao, ator["email"], pessoa.descricao, "Participante", "incluído",
                 "fora da lista", motivo=motivo)


def definir_meta(
    ano: int, meta_pessoa: Any, usuario: str, database_url: str | None = None, *, motivo: str
) -> None:
    try:
        valor = int(meta_pessoa)
    except (TypeError, ValueError) as erro:
        raise ValueError("Informe a meta em número inteiro.") from erro
    if not 1 <= valor <= 365:
        raise ValueError("A meta por pessoa deve ficar entre 1 e 365.")
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = conexao.execute(
            select(metas.c.meta_pessoa).where(metas.c.ano == int(ano))).scalar_one_or_none()
        if atual == valor:
            return
        valores = dict(meta_pessoa=valor, atualizado_em=agora_utc(),
                       atualizado_por=ator["email"])
        if atual is None:
            conexao.execute(insert(metas).values(ano=int(ano), **valores))
        else:
            conexao.execute(update(metas).where(metas.c.ano == int(ano)).values(**valores))
        _auditar(conexao, ator["email"], f"Meta {ano}", "Meta por pessoa",
                 META_PADRAO if atual is None else atual, valor, motivo=motivo)


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------

COLUNAS = {
    "numero": "Nº", "colaborador_id": "colaborador_id", "colaborador_nome": "Pessoa",
    "titulo": "Título", "area": "Área", "etapa": "Etapa", "data_ideia": "Ideia em",
    "data_inicio": "Iniciado em", "concluido_em": "Concluído em", "antes": "Antes",
    "resultado": "Resultado", "ganho": "Ganho", "motivo_cancelamento": "Motivo do cancelamento",
}


def carregar_kaizen(usuario: str, database_url: str | None = None) -> dict[str, Any]:
    """Tudo o que a tela usa numa leitura só: ``kaizens``, ``participantes``
    (ativos) e ``metas`` por ano."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        lista = conexao.execute(
            select(*(kaizens.c[c].label(rotulo) for c, rotulo in COLUNAS.items()))
            .order_by(kaizens.c.numero.desc())
        ).mappings().all()
        pessoas = conexao.execute(
            select(_COLABORADORES.c.id, _COLABORADORES.c.codigo.label("Matrícula"),
                   _COLABORADORES.c.descricao.label("Pessoa"),
                   _COLABORADORES.c.funcao.label("Função"))
            .join(participantes, participantes.c.colaborador_id == _COLABORADORES.c.id)
            .where(participantes.c.ativo.is_(True))
            .order_by(_COLABORADORES.c.descricao)
        ).mappings().all()
        por_ano = {linha.ano: linha.meta_pessoa for linha in conexao.execute(
            select(metas.c.ano, metas.c.meta_pessoa))}
    return {
        "kaizens": pd.DataFrame(lista, columns=list(COLUNAS.values())),
        "participantes": pd.DataFrame(pessoas, columns=["id", "Matrícula", "Pessoa", "Função"]),
        "metas": por_ano,
    }


def sugestoes_participantes(usuario: str, database_url: str | None = None) -> dict[int, str]:
    """Colaboradores ativos com função da Qualidade que ainda não estão na lista."""
    inicializar_esquema(database_url)
    na_lista = select(participantes.c.colaborador_id).where(participantes.c.ativo.is_(True))
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        return {linha.id: f"{linha.descricao} · {linha.funcao}" for linha in conexao.execute(
            select(_COLABORADORES.c.id, _COLABORADORES.c.descricao, _COLABORADORES.c.funcao)
            .where(_COLABORADORES.c.ativo.is_(True),
                   _COLABORADORES.c.funcao.ilike("%QUALIDADE%"),
                   _COLABORADORES.c.id.not_in(na_lista))
            .order_by(_COLABORADORES.c.descricao))}


def calcular_resultado(dados: Mapping[str, Any], ano: int, hoje: date) -> dict[str, Any]:
    """Resultado do ano contra a meta (função pura sobre ``carregar_kaizen``).

    Só os participantes atuais entram na conta; o que foi concluído por quem
    saiu da lista aparece à parte em ``fora``."""
    lista, pessoas = dados["kaizens"], dados["participantes"]
    meta = int(dados["metas"].get(ano, META_PADRAO))
    concluidos = lista[lista["Etapa"] == ETAPA_CONCLUIDO]
    datas = pd.to_datetime(concluidos["Concluído em"])
    do_ano = concluidos[datas.dt.year == ano]
    na_lista = do_ano["colaborador_id"].isin(pessoas["id"])
    validos = do_ano[na_lista]
    por_pessoa = validos["colaborador_id"].value_counts()
    abertos = lista[lista["Etapa"].isin((ETAPA_IDEIA, ETAPA_ANDAMENTO))
                    & lista["colaborador_id"].isin(pessoas["id"])]
    abertos_pessoa = abertos["colaborador_id"].value_counts()
    tabela = pessoas.assign(**{
        "Concluídos": pessoas["id"].map(por_pessoa).fillna(0).astype(int),
        "Em aberto": pessoas["id"].map(abertos_pessoa).fillna(0).astype(int),
        "Meta": meta,
    })
    tabela["Atingimento"] = tabela["Concluídos"] / meta
    meses = pd.to_datetime(validos["Concluído em"]).dt.month.value_counts()
    inicio, fim = date(ano, 1, 1), date(ano + 1, 1, 1)
    decorrido = min(max(((hoje - inicio).days + 1) / (fim - inicio).days, 0.0), 1.0)
    total = meta * len(pessoas)
    return {
        "meta_pessoa": meta, "meta_total": total, "concluidos": len(validos),
        "esperado": round(total * decorrido), "fora": int((~na_lista).sum()),
        "ideias": int((abertos["Etapa"] == ETAPA_IDEIA).sum()),
        "andamento": int((abertos["Etapa"] == ETAPA_ANDAMENTO).sum()),
        "pessoas": tabela, "mensal": [int(meses.get(m, 0)) for m in range(1, 13)],
    }


def versao_kaizen(database_url: str | None = None) -> tuple:
    """Assinatura barata para os caches de tela (toda escrita passa pela
    auditoria; o cadastro de colaboradores entra pelo horário)."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        return tuple(conexao.execute(select(
            select(func.max(auditoria.c.id)).scalar_subquery(),
            select(func.count()).select_from(kaizens).scalar_subquery(),
            select(func.max(_COLABORADORES.c.atualizado_em)).scalar_subquery(),
        )).one())


__all__ = [
    "CANCELADO", "ETAPAS", "ETAPA_ANDAMENTO", "ETAPA_CONCLUIDO", "ETAPA_IDEIA", "META_PADRAO",
    "PERMISSAO_EDITAR", "PERMISSAO_VER", "atualizar_kaizen", "calcular_resultado",
    "cancelar_kaizen", "carregar_kaizen", "criar_kaizen", "definir_meta",
    "incluir_participantes", "mudar_etapa", "retirar_participante", "sugestoes_participantes",
    "versao_kaizen",
]
