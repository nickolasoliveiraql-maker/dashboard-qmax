"""Organograma semanal nativo — Fase O, ciclo O1 (tabelas e regras).

Substitui a planilha "Organograma Semanal". Regras confirmadas pelo usuário:

- equipe configurável (quantas pessoas quiser), com jornada por pessoa e por
  dia da semana (segunda a sexta);
- atividade feita por mais de uma pessoa conta as horas CHEIAS para cada uma,
  como na planilha (não divide);
- o foco é mostrar sobrecarga: horas do dia acima da jornada da pessoa;
- ADMIN e QUALIDADE editam; LEITOR só consulta;
- nada é apagado: atividade sai do plano por cancelamento, com motivo.

A ocupação usa a jornada atual da pessoa, inclusive para semanas passadas.
O realizado é lançado por pessoa em cada atividade ("DIA / N-G" na planilha).
Passar do previsto, ou não fazer (0 h), exige o motivo do desvio.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Mapping

import pandas as pd
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    delete,
    func,
    insert,
    select,
    update,
)

from core.auth import exigir_permissao, validar_motivo
from core.time_utils import agora_utc
from database.audit_store import MODULO_QUALIDADE, auditoria, registrar_alteracao_conexao
from database.engine import inicializar_esquema, metadata, obter_engine
from database.master_data import CADASTROS


PERMISSAO_VER = "organograma.ver"
PERMISSAO_EDITAR = "organograma.editar"
ENTIDADE_ATIVIDADE = "ORGANOGRAMA"
ENTIDADE_EQUIPE = "ORGANOGRAMA EQUIPE"

DIAS = ("Segunda", "Terça", "Quarta", "Quinta", "Sexta")
JORNADA_PADRAO = 8
_COLUNAS_JORNADA = ("jornada_1", "jornada_2", "jornada_3", "jornada_4", "jornada_5")

NIVEL_LIVRE = "LIVRE"
NIVEL_FOLGA = "FOLGA"
NIVEL_LIMITE = "NO LIMITE"
NIVEL_SOBRECARGA = "SOBRECARGA"
OCUPACAO_LIMITE = 0.9  # a partir daqui o dia está "no limite"

_COLABORADORES = CADASTROS["colaboradores"].tabela

org_equipe = Table(
    "org_equipe",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("sigla", String(10), nullable=False, unique=True),
    Column("nome", String(200), nullable=False),
    Column("colaborador_id", Integer, ForeignKey(_COLABORADORES.c.id)),
    *(Column(coluna, Numeric(4, 2), nullable=False) for coluna in _COLUNAS_JORNADA),
    Column("ativo", Boolean, nullable=False, default=True),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)

org_semanas = Table(
    "org_semanas",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ano", Integer, nullable=False),
    Column("semana", Integer, nullable=False),
    Column("responsavel", String(200), nullable=False, default=""),
    Column("area", String(200), nullable=False, default=""),
    Column("objetivo", Text, nullable=False, default=""),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
    UniqueConstraint("ano", "semana", name="uq_org_semanas_ano_semana"),
)

org_atividades = Table(
    "org_atividades",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("semana_id", Integer, ForeignKey(org_semanas.c.id), nullable=False),
    Column("dia", Integer, nullable=False),  # 1 = segunda … 5 = sexta
    Column("descricao", String(300), nullable=False),
    Column("horas", Numeric(5, 2), nullable=False),
    Column("ativo", Boolean, nullable=False, default=True),
    Column("motivo_cancelamento", Text),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)
Index("ix_org_atividades_semana", org_atividades.c.semana_id, org_atividades.c.dia)

org_atividade_pessoas = Table(
    "org_atividade_pessoas",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("atividade_id", Integer, ForeignKey(org_atividades.c.id), nullable=False),
    Column("pessoa_id", Integer, ForeignKey(org_equipe.c.id), nullable=False),
    Column("horas_realizadas", Numeric(5, 2)),
    Column("motivo_desvio", Text),
    Column("acao_corretiva", Text),
    UniqueConstraint("atividade_id", "pessoa_id", name="uq_org_atividade_pessoa"),
)


# ---------------------------------------------------------------------------
# Regras puras
# ---------------------------------------------------------------------------


def _numero(valor: Any, campo: str, *, permite_zero: bool = False) -> Decimal:
    try:
        numero = Decimal(str(valor).strip().replace(",", ".")).quantize(Decimal("0.01"))
    except InvalidOperation as erro:
        raise ValueError(f"{campo}: informe um número.") from erro
    if not numero.is_finite() or numero > 24 or numero < 0 or (numero == 0 and not permite_zero):
        minimo = "0" if permite_zero else "mais que 0"
        raise ValueError(f"{campo}: informe de {minimo} a 24 horas.")
    return numero


def _texto(valor: Any, campo: str, tamanho: int) -> str:
    texto = " ".join(str(valor or "").split())
    if not texto:
        raise ValueError(f"{campo}: preenchimento obrigatório.")
    if len(texto) > tamanho:
        raise ValueError(f"{campo}: use no máximo {tamanho} caracteres.")
    return texto


def _dia(valor: Any) -> int:
    if valor not in range(1, 6):
        raise ValueError("Dia inválido: use de segunda (1) a sexta (5).")
    return int(valor)


def segunda_feira(ano: int, semana: int) -> date:
    """Segunda-feira da semana ISO (erro claro se a semana não existir)."""
    try:
        return date.fromisocalendar(int(ano), int(semana), 1)
    except ValueError as erro:
        raise ValueError(f"A semana {semana} não existe em {ano}.") from erro


def semana_deslocada(ano: int, semana: int, passo: int) -> tuple[int, int]:
    """Semana ISO ``passo`` semanas à frente (ou atrás), virando o ano."""
    iso = (segunda_feira(ano, semana) + timedelta(weeks=passo)).isocalendar()
    return iso.year, iso.week


def nivel_carga(horas: float, jornada: float) -> str:
    # Arredonda para a soma de frações (0,1 + 0,2…) não virar sobrecarga falsa.
    horas, jornada = round(horas, 2), round(jornada, 2)
    if horas == 0:
        return NIVEL_LIVRE
    if horas > jornada:
        return NIVEL_SOBRECARGA
    return NIVEL_LIMITE if horas >= jornada * OCUPACAO_LIMITE else NIVEL_FOLGA


def calcular_carga(
    equipe: Iterable[Mapping[str, Any]], atividades: Iterable[Mapping[str, Any]]
) -> pd.DataFrame:
    """Uma linha por pessoa e dia: horas, jornada, ocupação e nível.

    Cada atividade soma as horas cheias para todas as suas pessoas. Quem saiu
    da equipe só aparece se tiver atividade na semana.
    """
    soma: dict[tuple[int, int], float] = {}
    quantidade: dict[tuple[int, int], int] = {}
    for atividade in atividades:
        for pessoa_id in atividade["pessoas"]:
            chave = (pessoa_id, atividade["dia"])
            soma[chave] = soma.get(chave, 0.0) + float(atividade["horas"])
            quantidade[chave] = quantidade.get(chave, 0) + 1
    com_carga = {pessoa_id for pessoa_id, _ in soma}
    linhas = []
    for pessoa in equipe:
        if not pessoa["ativo"] and pessoa["id"] not in com_carga:
            continue
        for dia in range(1, 6):
            horas = round(soma.get((pessoa["id"], dia), 0.0), 2)
            jornada = float(pessoa["jornada"][dia - 1])
            linhas.append({
                "pessoa_id": pessoa["id"], "sigla": pessoa["sigla"], "nome": pessoa["nome"],
                "dia": dia, "horas": horas, "jornada": jornada,
                "atividades": quantidade.get((pessoa["id"], dia), 0),
                "ocupacao": horas / jornada if jornada else None,
                "excesso": round(max(0.0, horas - jornada), 2),
                "nivel": nivel_carga(horas, jornada),
            })
    return pd.DataFrame(linhas, columns=[
        "pessoa_id", "sigla", "nome", "dia", "horas", "jornada", "atividades",
        "ocupacao", "excesso", "nivel",
    ])


# ---------------------------------------------------------------------------
# Apoio
# ---------------------------------------------------------------------------


def _auditar(conexao, usuario, entidade, identificador, campo, antigo, novo,
             tipo="EDIÇÃO", motivo=""):
    registrar_alteracao_conexao(
        conexao, usuario=usuario, modulo=MODULO_QUALIDADE, entidade_tipo=entidade,
        entidade_id=identificador, campo=campo, valor_antigo=antigo, valor_novo=novo,
        tipo_alteracao=tipo, motivo=motivo,
    )


def _pessoa_dict(linha: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": linha["id"], "sigla": linha["sigla"], "nome": linha["nome"],
        "colaborador_id": linha["colaborador_id"], "ativo": bool(linha["ativo"]),
        "jornada": tuple(float(linha[coluna]) for coluna in _COLUNAS_JORNADA),
    }


def _ler_equipe(conexao) -> list[dict[str, Any]]:
    return [
        _pessoa_dict(linha) for linha in
        conexao.execute(select(org_equipe).order_by(org_equipe.c.nome)).mappings()
    ]


def _validar_jornada(jornada: Iterable[Any]) -> dict[str, Decimal]:
    valores = list(jornada)
    if len(valores) != 5:
        raise ValueError("Informe a jornada dos cinco dias, de segunda a sexta.")
    return {
        coluna: _numero(valor, f"Jornada de {dia.lower()}", permite_zero=True)
        for coluna, dia, valor in zip(_COLUNAS_JORNADA, DIAS, valores)
    }


def _validar_pessoas(conexao, pessoas: Iterable[int], mantidas: Iterable[int] = ()) -> list[int]:
    """Exige pessoas ativas; quem já estava na atividade pode continuar."""
    ids = list(dict.fromkeys(int(pessoa) for pessoa in pessoas))
    if not ids:
        raise ValueError("Escolha pelo menos uma pessoa para a atividade.")
    situacao = {
        linha.id: linha.ativo for linha in conexao.execute(
            select(org_equipe.c.id, org_equipe.c.ativo).where(org_equipe.c.id.in_(ids)))
    }
    mantidas = set(mantidas)
    if any(i not in situacao or not (situacao[i] or i in mantidas) for i in ids):
        raise ValueError("Escolha somente pessoas ativas da equipe.")
    return ids


def _siglas(conexao, ids: Iterable[int]) -> str:
    return " + ".join(conexao.execute(
        select(org_equipe.c.sigla).where(org_equipe.c.id.in_(list(ids)))
        .order_by(org_equipe.c.sigla)
    ).scalars())


def _id_semana(conexao, ano: int, semana: int) -> int | None:
    return conexao.execute(
        select(org_semanas.c.id)
        .where(org_semanas.c.ano == int(ano), org_semanas.c.semana == int(semana))
    ).scalar_one_or_none()


def _garantir_semana(conexao, ano: int, semana: int, email: str) -> int:
    segunda_feira(ano, semana)
    existente = _id_semana(conexao, ano, semana)
    if existente is not None:
        return existente
    return conexao.execute(insert(org_semanas).values(
        ano=int(ano), semana=int(semana), responsavel="", area="", objetivo="",
        atualizado_em=agora_utc(), atualizado_por=email,
    )).inserted_primary_key[0]


def _rotulo_semana(ano: int, semana: int) -> str:
    return f"S{int(semana):02d}/{int(ano)}"


def _horas_texto(valor: Any) -> str:
    return format(Decimal(str(valor)).normalize(), "f")


def _inserir_atividade(conexao, semana_id, dia, descricao, horas, pessoas, email) -> int:
    atividade_id = conexao.execute(insert(org_atividades).values(
        semana_id=semana_id, dia=dia, descricao=descricao, horas=horas, ativo=True,
        atualizado_em=agora_utc(), atualizado_por=email,
    )).inserted_primary_key[0]
    conexao.execute(insert(org_atividade_pessoas), [
        {"atividade_id": atividade_id, "pessoa_id": pessoa} for pessoa in pessoas
    ])
    return int(atividade_id)


def _ler_atividades(conexao, semanas: Iterable[int]) -> list[dict[str, Any]]:
    """Atividades ativas das semanas (por id), com a lista de pessoas."""
    semanas = list(semanas)
    if not semanas:
        return []
    atividades = {
        linha["id"]: {
            "id": linha["id"], "semana_id": linha["semana_id"], "dia": linha["dia"],
            "descricao": linha["descricao"], "horas": float(linha["horas"]), "pessoas": [],
            "realizado": {},
        }
        for linha in conexao.execute(
            select(org_atividades)
            .where(org_atividades.c.semana_id.in_(semanas), org_atividades.c.ativo.is_(True))
            .order_by(org_atividades.c.dia, org_atividades.c.id)
        ).mappings()
    }
    vinculos = conexao.execute(
        select(org_atividade_pessoas)
        .join(org_atividades, org_atividade_pessoas.c.atividade_id == org_atividades.c.id)
        .where(org_atividades.c.semana_id.in_(semanas), org_atividades.c.ativo.is_(True))
        .order_by(org_atividade_pessoas.c.id)
    ).mappings()
    for vinculo in vinculos:
        atividade = atividades[vinculo["atividade_id"]]
        atividade["pessoas"].append(vinculo["pessoa_id"])
        if vinculo["horas_realizadas"] is not None:
            atividade["realizado"][vinculo["pessoa_id"]] = {
                "horas": float(vinculo["horas_realizadas"]),
                "motivo": vinculo["motivo_desvio"] or "",
                "acao": vinculo["acao_corretiva"] or "",
            }
    return list(atividades.values())


# ---------------------------------------------------------------------------
# Equipe
# ---------------------------------------------------------------------------


def adicionar_pessoa(
    sigla: str,
    nome: str,
    usuario: str,
    database_url: str | None = None,
    *,
    jornada: Iterable[Any] = (JORNADA_PADRAO,) * 5,
    colaborador_id: int | None = None,
) -> int:
    sigla = _texto(sigla, "Sigla", 10).upper()
    if not sigla.isalnum():
        raise ValueError("Sigla: use apenas letras e números.")
    nome = _texto(nome, "Nome", 200)
    horas = _validar_jornada(jornada)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        repetida = conexao.execute(
            select(org_equipe.c.nome).where(org_equipe.c.sigla == sigla)
        ).scalar_one_or_none()
        if repetida is not None:
            raise ValueError(f"A sigla {sigla} já é usada por {repetida}.")
        if colaborador_id is not None:
            ativo = conexao.execute(
                select(_COLABORADORES.c.ativo).where(_COLABORADORES.c.id == int(colaborador_id))
            ).scalar_one_or_none()
            if not ativo:
                raise ValueError("Selecione um colaborador ativo.")
        pessoa_id = conexao.execute(insert(org_equipe).values(
            sigla=sigla, nome=nome, colaborador_id=colaborador_id, ativo=True,
            atualizado_em=agora_utc(), atualizado_por=ator["email"], **horas,
        )).inserted_primary_key[0]
        _auditar(conexao, ator["email"], ENTIDADE_EQUIPE, nome, "Pessoa", "",
                 f"{sigla}, jornada " + "/".join(map(_horas_texto, horas.values())), "CRIAÇÃO")
        return int(pessoa_id)


def atualizar_pessoa(
    pessoa_id: int,
    usuario: str,
    database_url: str | None = None,
    *,
    motivo: str,
    nome: str | None = None,
    jornada: Iterable[Any] | None = None,
    ativo: bool | None = None,
) -> int:
    """Altera nome, jornada ou situação. Devolve quantos campos mudaram."""
    motivo = validar_motivo(motivo)
    novos: dict[str, Any] = {}
    if nome is not None:
        novos["nome"] = _texto(nome, "Nome", 200)
    if jornada is not None:
        novos.update(_validar_jornada(jornada))
    if ativo is not None:
        novos["ativo"] = bool(ativo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = conexao.execute(
            select(org_equipe).where(org_equipe.c.id == int(pessoa_id))
        ).mappings().first()
        if atual is None:
            raise ValueError("Pessoa não encontrada na equipe.")
        mudancas = {campo: valor for campo, valor in novos.items() if atual[campo] != valor}
        if not mudancas:
            return 0
        conexao.execute(update(org_equipe).where(org_equipe.c.id == atual["id"]).values(
            **mudancas, atualizado_em=agora_utc(), atualizado_por=ator["email"]))
        rotulos = {"nome": "Nome", "ativo": "Ativo",
                   **{c: f"Jornada {d.lower()}" for c, d in zip(_COLUNAS_JORNADA, DIAS)}}
        for campo, valor in mudancas.items():
            _auditar(conexao, ator["email"], ENTIDADE_EQUIPE, atual["nome"], rotulos[campo],
                     atual[campo], valor, motivo=motivo)
        return len(mudancas)


def listar_equipe(
    usuario: str, database_url: str | None = None, *, incluir_inativos: bool = False
) -> list[dict[str, Any]]:
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        return [p for p in _ler_equipe(conexao) if incluir_inativos or p["ativo"]]


# ---------------------------------------------------------------------------
# Semana e atividades
# ---------------------------------------------------------------------------


def definir_semana(
    ano: int,
    semana: int,
    usuario: str,
    database_url: str | None = None,
    *,
    responsavel: str = "",
    area: str = "",
    objetivo: str = "",
) -> int:
    """Cabeçalho da semana. Devolve quantos campos mudaram."""
    novos = {"responsavel": " ".join(str(responsavel or "").split()),
             "area": " ".join(str(area or "").split()),
             "objetivo": str(objetivo or "").strip()}
    for campo in ("responsavel", "area"):
        if len(novos[campo]) > 200:
            raise ValueError("Responsável e área: use no máximo 200 caracteres.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        semana_id = _garantir_semana(conexao, ano, semana, ator["email"])
        atual = conexao.execute(
            select(org_semanas).where(org_semanas.c.id == semana_id)
        ).mappings().one()
        mudancas = {campo: valor for campo, valor in novos.items() if atual[campo] != valor}
        if not mudancas:
            return 0
        conexao.execute(update(org_semanas).where(org_semanas.c.id == semana_id).values(
            **mudancas, atualizado_em=agora_utc(), atualizado_por=ator["email"]))
        rotulos = {"responsavel": "Responsável", "area": "Setor / área", "objetivo": "Objetivo"}
        for campo, valor in mudancas.items():
            _auditar(conexao, ator["email"], ENTIDADE_ATIVIDADE, _rotulo_semana(ano, semana),
                     rotulos[campo], atual[campo], valor)
        return len(mudancas)


def criar_atividade(
    ano: int,
    semana: int,
    dia: int,
    descricao: str,
    horas: Any,
    pessoas: Iterable[int],
    usuario: str,
    database_url: str | None = None,
) -> int:
    dia, descricao = _dia(dia), _texto(descricao, "Atividade", 300)
    horas = _numero(horas, "Horas")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        ids = _validar_pessoas(conexao, pessoas)
        semana_id = _garantir_semana(conexao, ano, semana, ator["email"])
        atividade_id = _inserir_atividade(
            conexao, semana_id, dia, descricao, horas, ids, ator["email"])
        _auditar(conexao, ator["email"], ENTIDADE_ATIVIDADE, _rotulo_semana(ano, semana),
                 f"Atividade #{atividade_id}", "",
                 f"{DIAS[dia - 1]}: {descricao} ({_horas_texto(horas)} h, {_siglas(conexao, ids)})",
                 "CRIAÇÃO")
        return atividade_id


def _atividade_ativa(conexao, atividade_id: int) -> Mapping[str, Any]:
    atual = conexao.execute(
        select(org_atividades, org_semanas.c.ano, org_semanas.c.semana)
        .join(org_semanas, org_atividades.c.semana_id == org_semanas.c.id)
        .where(org_atividades.c.id == int(atividade_id))
    ).mappings().first()
    if atual is None or not atual["ativo"]:
        raise ValueError("Atividade não encontrada ou já cancelada.")
    return atual


def _exigir_sem_realizado(
    conexao, atividade_id: int, pessoas: Iterable[int] | None = None
) -> None:
    """Hora já trabalhada não some do histórico por edição do plano."""
    vinculo = org_atividade_pessoas.c
    consulta = select(func.count()).select_from(org_atividade_pessoas).where(
        vinculo.atividade_id == atividade_id, vinculo.horas_realizadas.is_not(None))
    if pessoas is not None:
        consulta = consulta.where(vinculo.pessoa_id.in_(list(pessoas)))
    if conexao.execute(consulta).scalar():
        raise ValueError("Já há horas realizadas lançadas; apague o realizado antes.")


def atualizar_atividade(
    atividade_id: int,
    usuario: str,
    database_url: str | None = None,
    *,
    motivo: str,
    dia: int | None = None,
    descricao: str | None = None,
    horas: Any = None,
    pessoas: Iterable[int] | None = None,
) -> int:
    """Altera a atividade. Devolve quantos campos mudaram."""
    motivo = validar_motivo(motivo)
    novos: dict[str, Any] = {}
    if dia is not None:
        novos["dia"] = _dia(dia)
    if descricao is not None:
        novos["descricao"] = _texto(descricao, "Atividade", 300)
    if horas is not None:
        novos["horas"] = _numero(horas, "Horas")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _atividade_ativa(conexao, atividade_id)
        mudancas = {campo: valor for campo, valor in novos.items() if atual[campo] != valor}
        registros = [
            ({"dia": "Dia", "descricao": "Descrição", "horas": "Horas"}[campo],
             DIAS[atual["dia"] - 1] if campo == "dia" else atual[campo],
             DIAS[valor - 1] if campo == "dia" else valor)
            for campo, valor in mudancas.items()
        ]
        if pessoas is not None:
            vinculo = org_atividade_pessoas.c
            antigas = set(conexao.execute(
                select(vinculo.pessoa_id).where(vinculo.atividade_id == atual["id"])
            ).scalars())
            novas = _validar_pessoas(conexao, pessoas, antigas)
            if set(novas) != antigas:
                registros.append(
                    ("Pessoas", _siglas(conexao, antigas), _siglas(conexao, novas)))
                retiradas = antigas - set(novas)
                if retiradas:
                    _exigir_sem_realizado(conexao, atual["id"], retiradas)
                    conexao.execute(delete(org_atividade_pessoas).where(
                        vinculo.atividade_id == atual["id"], vinculo.pessoa_id.in_(retiradas)))
                incluidas = [p for p in novas if p not in antigas]
                if incluidas:
                    conexao.execute(insert(org_atividade_pessoas), [
                        {"atividade_id": atual["id"], "pessoa_id": p} for p in incluidas])
        if not registros:
            return 0
        conexao.execute(update(org_atividades).where(org_atividades.c.id == atual["id"]).values(
            **mudancas, atualizado_em=agora_utc(), atualizado_por=ator["email"]))
        for rotulo, antigo, novo in registros:
            _auditar(conexao, ator["email"], ENTIDADE_ATIVIDADE,
                     _rotulo_semana(atual["ano"], atual["semana"]),
                     f"Atividade #{atual['id']} — {rotulo}", antigo, novo, motivo=motivo)
        return len(registros)


def cancelar_atividade(
    atividade_id: int, usuario: str, database_url: str | None = None, *, motivo: str
) -> None:
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _atividade_ativa(conexao, atividade_id)
        _exigir_sem_realizado(conexao, atual["id"])
        conexao.execute(update(org_atividades).where(org_atividades.c.id == atual["id"]).values(
            ativo=False, motivo_cancelamento=motivo, atualizado_em=agora_utc(),
            atualizado_por=ator["email"]))
        _auditar(conexao, ator["email"], ENTIDADE_ATIVIDADE,
                 _rotulo_semana(atual["ano"], atual["semana"]), f"Atividade #{atual['id']}",
                 atual["descricao"], "Cancelada", "CANCELAMENTO", motivo)


def copiar_semana_anterior(
    ano: int, semana: int, usuario: str, database_url: str | None = None
) -> int:
    """Copia as atividades da semana anterior para uma semana ainda vazia.

    Pessoas que saíram da equipe não são copiadas; atividade que ficaria sem
    ninguém é pulada. Devolve quantas atividades foram criadas.
    """
    ano_origem, semana_origem = semana_deslocada(ano, semana, -1)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        destino = _id_semana(conexao, ano, semana)
        if destino is not None and _ler_atividades(conexao, [destino]):
            raise ValueError("Esta semana já tem atividades; a cópia é só para semana vazia.")
        origem = _id_semana(conexao, ano_origem, semana_origem)
        ativas = {p["id"] for p in _ler_equipe(conexao) if p["ativo"]}
        copiar = [
            (atividade, [p for p in atividade["pessoas"] if p in ativas])
            for atividade in _ler_atividades(conexao, [origem] if origem is not None else [])
        ]
        copiar = [(atividade, pessoas) for atividade, pessoas in copiar if pessoas]
        if not copiar:
            raise ValueError("A semana anterior não tem atividades para copiar.")
        destino = _garantir_semana(conexao, ano, semana, ator["email"])
        for atividade, pessoas in copiar:
            _inserir_atividade(conexao, destino, atividade["dia"], atividade["descricao"],
                               _numero(atividade["horas"], "Horas"), pessoas, ator["email"])
        _auditar(conexao, ator["email"], ENTIDADE_ATIVIDADE, _rotulo_semana(ano, semana),
                 "Cópia da semana anterior", "",
                 f"{len(copiar)} atividade(s) de {_rotulo_semana(ano_origem, semana_origem)}",
                 "CRIAÇÃO")
        return len(copiar)


# ---------------------------------------------------------------------------
# Realizado
# ---------------------------------------------------------------------------


def desvio_exige_motivo(previsto: float, realizado: float) -> bool:
    """Passou do previsto ou não foi feita; terminar antes não é problema."""
    return round(realizado, 2) > round(previsto, 2) or realizado == 0


def registrar_realizados(
    lancamentos: Iterable[Mapping[str, Any]], usuario: str, database_url: str | None = None
) -> int:
    """Grava horas realizadas, motivo e ação por atividade e pessoa.

    Cada lançamento: ``atividade_id``, ``pessoa_id``, ``horas`` (None apaga o
    lançamento), ``motivo`` e ``acao``. É tudo ou nada; devolve quantos mudaram.
    """
    lancamentos = list(lancamentos)
    inicializar_esquema(database_url)
    vinculo = org_atividade_pessoas.c
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        alterados = 0
        for item in lancamentos:
            atividade = _atividade_ativa(conexao, item["atividade_id"])
            atual = conexao.execute(
                select(org_atividade_pessoas, org_equipe.c.nome)
                .join(org_equipe, vinculo.pessoa_id == org_equipe.c.id)
                .where(vinculo.atividade_id == atividade["id"],
                       vinculo.pessoa_id == int(item["pessoa_id"]))
            ).mappings().first()
            if atual is None:
                raise ValueError("Essa pessoa não está na atividade.")
            onde = f"{atual['nome']}, {DIAS[atividade['dia'] - 1].lower()}, “{atividade['descricao']}”"
            motivo = " ".join(str(item.get("motivo") or "").split())
            acao = " ".join(str(item.get("acao") or "").split())
            horas = item.get("horas")
            if horas is None:
                if motivo or acao:
                    raise ValueError(f"{onde}: informe as horas realizadas.")
            else:
                horas = _numero(horas, f"{onde}: horas realizadas", permite_zero=True)
                if desvio_exige_motivo(float(atividade["horas"]), float(horas)) and not motivo:
                    raise ValueError(f"{onde}: informe o motivo do desvio.")
            novos = {"horas_realizadas": horas, "motivo_desvio": motivo or None,
                     "acao_corretiva": acao or None}
            mudancas = {c: v for c, v in novos.items() if atual[c] != v}
            if not mudancas:
                continue
            conexao.execute(update(org_atividade_pessoas)
                            .where(vinculo.id == atual["id"]).values(**mudancas))
            rotulos = {"horas_realizadas": "Horas realizadas",
                       "motivo_desvio": "Motivo do desvio", "acao_corretiva": "Ação corretiva"}
            for campo, valor in mudancas.items():
                _auditar(conexao, ator["email"], ENTIDADE_ATIVIDADE,
                         _rotulo_semana(atividade["ano"], atividade["semana"]),
                         f"Atividade #{atividade['id']} — {rotulos[campo]} ({atual['nome']})",
                         atual[campo], valor, "REALIZADO", motivo)
            alterados += 1
        return alterados


# ---------------------------------------------------------------------------
# Consulta
# ---------------------------------------------------------------------------


def carregar_semana(
    usuario: str, ano: int, semana: int, database_url: str | None = None
) -> dict[str, Any]:
    """Cabeçalho, equipe, atividades e carga por pessoa e dia da semana."""
    inicio = segunda_feira(ano, semana)
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        semana_id = _id_semana(conexao, ano, semana)
        cabecalho = {"responsavel": "", "area": "", "objetivo": ""}
        if semana_id is not None:
            linha = conexao.execute(
                select(org_semanas).where(org_semanas.c.id == semana_id)
            ).mappings().one()
            cabecalho = {campo: linha[campo] for campo in cabecalho}
        equipe = _ler_equipe(conexao)
        atividades = _ler_atividades(conexao, [semana_id] if semana_id is not None else [])
    return {"ano": int(ano), "semana": int(semana), "inicio": inicio, **cabecalho,
            "equipe": equipe, "atividades": atividades,
            "carga": calcular_carga(equipe, atividades)}


def historico_carga(
    usuario: str, ano: int, semana: int, quantidade: int = 8, database_url: str | None = None
) -> pd.DataFrame:
    """Horas, jornada e excesso por pessoa nas últimas ``quantidade`` semanas
    até a informada (semana sem planejamento entra com zero hora)."""
    if quantidade < 1:
        raise ValueError("Informe pelo menos uma semana.")
    periodo = [semana_deslocada(ano, semana, -passo) for passo in reversed(range(quantidade))]
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        equipe = _ler_equipe(conexao)
        ids = {
            (linha.ano, linha.semana): linha.id
            for linha in conexao.execute(
                select(org_semanas.c.id, org_semanas.c.ano, org_semanas.c.semana)
                .where(org_semanas.c.ano.in_({a for a, _ in periodo}))
            )
        }
        ids = {chave: ids[chave] for chave in periodo if chave in ids}
        atividades = _ler_atividades(conexao, ids.values())
    linhas = []
    for chave in periodo:
        carga = calcular_carga(
            equipe, [a for a in atividades if a["semana_id"] == ids.get(chave)])
        for (pessoa_id, nome), grupo in carga.groupby(["pessoa_id", "nome"], sort=False):
            jornada = float(grupo["jornada"].sum())
            horas = round(float(grupo["horas"].sum()), 2)
            linhas.append({
                "ano": chave[0], "semana": chave[1], "pessoa_id": pessoa_id, "nome": nome,
                "horas": horas, "jornada": jornada,
                "ocupacao": horas / jornada if jornada else None,
                "dias_sobrecarga": int((grupo["nivel"] == NIVEL_SOBRECARGA).sum()),
            })
    return pd.DataFrame(linhas, columns=[
        "ano", "semana", "pessoa_id", "nome", "horas", "jornada", "ocupacao", "dias_sobrecarga"])


def versao_organograma(database_url: str | None = None) -> tuple:
    """Assinatura barata para os caches de tela: toda gravação é auditada."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        return tuple(conexao.execute(
            select(func.max(auditoria.c.id), func.count())
            .where(auditoria.c.entidade_tipo.in_((ENTIDADE_ATIVIDADE, ENTIDADE_EQUIPE)))
        ).one())


__all__ = [
    "DIAS",
    "JORNADA_PADRAO",
    "NIVEL_FOLGA",
    "NIVEL_LIMITE",
    "NIVEL_LIVRE",
    "NIVEL_SOBRECARGA",
    "PERMISSAO_EDITAR",
    "PERMISSAO_VER",
    "adicionar_pessoa",
    "atualizar_atividade",
    "atualizar_pessoa",
    "calcular_carga",
    "cancelar_atividade",
    "carregar_semana",
    "copiar_semana_anterior",
    "criar_atividade",
    "definir_semana",
    "desvio_exige_motivo",
    "historico_carga",
    "listar_equipe",
    "nivel_carga",
    "registrar_realizados",
    "segunda_feira",
    "semana_deslocada",
    "versao_organograma",
]
