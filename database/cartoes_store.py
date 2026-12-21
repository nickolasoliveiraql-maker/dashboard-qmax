"""Cartões Q-MAX (programa "Conectados com a Qualidade") — Fase G, ciclo G2.

Cada cartão é uma observação de campo feita por um colaborador: o que foi
visto (não conformidade), onde, a ação, o setor e a pessoa responsáveis e o
prazo. Substitui o MS Forms + planilha "Conectados com a QUALIDADE".

Regras:
- mês e semana vêm da data da observação (nunca digitados);
- prazo obrigatório nos cartões novos (no histórico importado pode faltar);
- a não conformidade "Outro" (exige descrição) obriga o detalhe;
- o líder é gravado no lançamento (retrato da hierarquia naquele dia);
- concluir exige evidência; cancelar exige motivo; nada é apagado;
- toda alteração vai para a auditoria única (módulo QUALIDADE).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Mapping
from urllib.parse import quote

import pandas as pd
from sqlalchemy import (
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
    or_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError

from core.auth import exigir_permissao, validar_motivo
from core.time_utils import agora_utc
from database.audit_store import MODULO_QUALIDADE, auditoria, registrar_alteracao_conexao
from database.engine import inicializar_esquema, metadata, obter_engine
from database.master_data import CADASTROS


PERMISSAO_VER = "cartoes.ver"
PERMISSAO_EDITAR = "cartoes.editar"
ENTIDADE = "CARTÃO Q-MAX"

STATUS_ABERTO = "ABERTO"
STATUS_CONCLUIDO = "CONCLUÍDO"
STATUS_CANCELADO = "CANCELADO"
STATUS_CARTAO = (STATUS_ABERTO, STATUS_CONCLUIDO, STATUS_CANCELADO)

SITUACAO_NO_PRAZO = "NO PRAZO"
SITUACAO_VENCIDA = "VENCIDA"
SITUACAO_SEM_PRAZO = "SEM PRAZO"
SITUACAO_CONCLUIDA = "CONCLUÍDA"
SITUACAO_CANCELADA = "CANCELADA"

ORIGEM_MANUAL = "MANUAL"
ORIGEM_FORMS = "IMPORTAÇÃO FORMS"

_COLABORADORES = CADASTROS["colaboradores"].tabela
_LINHAS = CADASTROS["linhas"].tabela
_NCS = CADASTROS["nao_conformidades"].tabela
_SETORES = CADASTROS["setores"].tabela

cartoes = Table(
    "qa_cartoes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("numero", Integer, nullable=False, unique=True),
    Column("data_observacao", Date, nullable=False),
    Column("observador_id", Integer, ForeignKey(_COLABORADORES.c.id)),
    Column("observador_nome", String(300), nullable=False),
    Column("observador_matricula", String(60), nullable=False, default=""),
    Column("lider_id", Integer, ForeignKey(_COLABORADORES.c.id)),
    Column("lider_nome", String(300), nullable=False, default=""),
    Column("turno", String(40), nullable=False, default=""),
    Column("area_observada", Text, nullable=False),
    Column("linha_id", Integer, ForeignKey(_LINHAS.c.id)),
    Column("nc_id", Integer, ForeignKey(_NCS.c.id), nullable=False),
    Column("detalhe_nc", Text, nullable=False, default=""),
    Column("acao", Text, nullable=False),
    Column("setor_id", Integer, ForeignKey(_SETORES.c.id), nullable=False),
    Column("responsavel_acao", String(300), nullable=False),
    Column("prazo", Date),
    Column("status", String(20), nullable=False),
    Column("concluido_em", Date),
    Column("evidencia", Text, nullable=False, default=""),
    Column("motivo_cancelamento", Text, nullable=False, default=""),
    Column("cobrancas", Integer, nullable=False, default=0),
    Column("ultima_cobranca_em", DateTime(timezone=True)),
    Column("resposta_setor", Text, nullable=False, default=""),
    Column("origem", String(30), nullable=False, default=ORIGEM_MANUAL),
    Column("criado_em", DateTime(timezone=True), nullable=False),
    Column("criado_por", String(320), nullable=False),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)
Index("ix_qa_cartoes_data", cartoes.c.data_observacao)
Index("ix_qa_cartoes_status_prazo", cartoes.c.status, cartoes.c.prazo)
Index("ix_qa_cartoes_setor", cartoes.c.setor_id)
Index("ix_qa_cartoes_lider", cartoes.c.lider_id)


# ---------------------------------------------------------------------------
# Regras puras
# ---------------------------------------------------------------------------


def situacao_prazo(status: str, prazo: date | None, hoje: date) -> str:
    if status == STATUS_CONCLUIDO:
        return SITUACAO_CONCLUIDA
    if status == STATUS_CANCELADO:
        return SITUACAO_CANCELADA
    if prazo is None or pd.isna(prazo):
        return SITUACAO_SEM_PRAZO
    return SITUACAO_VENCIDA if prazo < hoje else SITUACAO_NO_PRAZO


def mes_e_semana(data: date) -> tuple[int, int, int]:
    """(ano, mês, semana ISO) da observação."""
    return data.year, data.month, data.isocalendar()[1]


def _data(valor: Any, campo: str, obrigatoria: bool) -> date | None:
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        if obrigatoria:
            raise ValueError(f"Informe {campo}.")
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor).strip()[:10])
    except ValueError as erro:
        raise ValueError(f"{campo.capitalize()}: data inválida.") from erro


def _texto(valor: Any, campo: str, obrigatorio: bool = True, minimo: int = 1) -> str:
    texto = " ".join(str(valor or "").split()) if campo != "ação" else str(valor or "").strip()
    if obrigatorio and len(texto) < minimo:
        raise ValueError(
            f"Informe {campo}" + (f" (mínimo {minimo} caracteres)." if minimo > 1 else ".")
        )
    return texto


def _ativo(conexao: Any, tabela, registro_id: Any, rotulo: str):
    if registro_id in (None, ""):
        raise ValueError(f"Selecione {rotulo}.")
    linha = conexao.execute(
        select(tabela).where(tabela.c.id == int(registro_id))
    ).mappings().first()
    if linha is None or not linha["ativo"]:
        raise ValueError(f"{rotulo.capitalize()}: registro inexistente ou inativo.")
    return linha


def _auditar(conexao, usuario, numero, campo, antigo, novo, tipo="EDIÇÃO", motivo=""):
    registrar_alteracao_conexao(
        conexao, usuario=usuario, modulo=MODULO_QUALIDADE, entidade_tipo=ENTIDADE,
        entidade_id=f"CQ-{numero}", campo=campo, valor_antigo=antigo,
        valor_novo=novo, tipo_alteracao=tipo, motivo=motivo,
    )


# ---------------------------------------------------------------------------
# Observador
# ---------------------------------------------------------------------------


def buscar_observador(
    matricula: str, usuario: str, database_url: str | None = None
) -> dict[str, Any] | None:
    """Dados do colaborador ativo para preencher o cartão (ou None)."""
    from core.text_utils import normalizar_codigo

    inicializar_esquema(database_url)
    lider = _COLABORADORES.alias("lider")
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        linha = conexao.execute(
            select(
                _COLABORADORES.c.id,
                _COLABORADORES.c.codigo,
                _COLABORADORES.c.descricao,
                _COLABORADORES.c.turno,
                _COLABORADORES.c.lider_id,
                lider.c.descricao.label("lider_nome"),
            )
            .select_from(
                _COLABORADORES.outerjoin(lider, _COLABORADORES.c.lider_id == lider.c.id)
            )
            .where(
                _COLABORADORES.c.codigo_chave == normalizar_codigo(str(matricula or "")),
                _COLABORADORES.c.ativo.is_(True),
            )
        ).mappings().first()
    return dict(linha) if linha else None


# ---------------------------------------------------------------------------
# Escrita
# ---------------------------------------------------------------------------


def _proximo_numero(conexao: Any) -> int:
    return int(conexao.execute(select(func.coalesce(func.max(cartoes.c.numero), 0))).scalar_one()) + 1


def _validar_dados(
    conexao: Any, dados: Mapping[str, Any], cartao: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Valida um cartão novo, ou a edição de ``cartao`` (que mantém data,
    observador e líder gravados no lançamento)."""
    if cartao is not None:
        data_observacao = cartao["data_observacao"]
        observador = {
            "id": cartao["observador_id"], "descricao": cartao["observador_nome"],
            "codigo": cartao["observador_matricula"], "lider_id": cartao["lider_id"],
            "turno": cartao["turno"],
        }
    else:
        data_observacao = _data(dados.get("data_observacao"), "a data da observação", True)
        if data_observacao > date.today():
            raise ValueError("A data da observação não pode ser futura.")
        observador = _ativo(
            conexao, _COLABORADORES, dados.get("observador_id"), "o observador"
        )
    nc = _ativo(conexao, _NCS, dados.get("nc_id"), "a não conformidade")
    setor = _ativo(conexao, _SETORES, dados.get("setor_id"), "o setor responsável")
    linha_id = dados.get("linha_id")
    if linha_id not in (None, ""):
        _ativo(conexao, _LINHAS, linha_id, "a linha")
    detalhe = _texto(dados.get("detalhe_nc"), "o detalhe da não conformidade", False)
    if nc["exige_descricao"] and len(detalhe) < 5:
        raise ValueError(
            f"A não conformidade '{nc['descricao']}' exige o detalhe (mínimo 5 caracteres)."
        )
    prazo = _data(dados.get("prazo"), "o prazo da ação", True)
    if prazo < data_observacao:
        raise ValueError("O prazo não pode ser anterior à data da observação.")
    lider_nome = cartao["lider_nome"] if cartao is not None else ""
    if cartao is None and observador["lider_id"]:
        lider_nome = conexao.execute(
            select(_COLABORADORES.c.descricao).where(
                _COLABORADORES.c.id == observador["lider_id"]
            )
        ).scalar_one_or_none() or ""
    return {
        "data_observacao": data_observacao,
        "observador_id": observador["id"],
        "observador_nome": observador["descricao"],
        "observador_matricula": observador["codigo"],
        "lider_id": observador["lider_id"],
        "lider_nome": lider_nome,
        "turno": observador["turno"] or "",
        "area_observada": _texto(dados.get("area_observada"), "a área observada"),
        "linha_id": int(linha_id) if linha_id not in (None, "") else None,
        "nc_id": nc["id"],
        "detalhe_nc": detalhe,
        "acao": _texto(dados.get("acao"), "ação", minimo=5),
        "setor_id": setor["id"],
        "responsavel_acao": _texto(dados.get("responsavel_acao"), "o responsável pela ação"),
        "prazo": prazo,
    }


def criar_cartao(
    dados: Mapping[str, Any], usuario: str, database_url: str | None = None
) -> int:
    """Lança um cartão. Retorna o número do cartão."""
    inicializar_esquema(database_url)
    for tentativa in range(3):
        try:
            with obter_engine(database_url).begin() as conexao:
                ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
                valores = _validar_dados(conexao, dados)
                numero = _proximo_numero(conexao)
                agora = agora_utc()
                conexao.execute(insert(cartoes).values(
                    numero=numero, status=STATUS_ABERTO, origem=ORIGEM_MANUAL,
                    criado_em=agora, criado_por=ator["email"],
                    atualizado_em=agora, atualizado_por=ator["email"], **valores,
                ))
                _auditar(conexao, ator["email"], numero, "Cartão", "",
                         f"{valores['observador_nome']} — {valores['area_observada']}",
                         "CRIAÇÃO")
                return numero
        except IntegrityError:
            if tentativa == 2:  # dois lançamentos simultâneos pegaram o mesmo número
                raise
    raise RuntimeError("Não foi possível numerar o cartão.")


def _cartao(conexao: Any, numero: int):
    linha = conexao.execute(
        select(cartoes).where(cartoes.c.numero == int(numero))
    ).mappings().first()
    if linha is None:
        raise ValueError(f"Cartão {numero} não encontrado.")
    return linha


def _gravar(conexao, cartao, valores, usuario, *, tipo="EDIÇÃO", motivo=""):
    mudancas = {k: v for k, v in valores.items() if cartao[k] != v}
    if not mudancas:
        return 0
    conexao.execute(
        update(cartoes).where(cartoes.c.id == cartao["id"])
        .values(**mudancas, atualizado_em=agora_utc(), atualizado_por=usuario)
    )
    for campo, novo in mudancas.items():
        _auditar(conexao, usuario, cartao["numero"], campo, cartao[campo], novo, tipo, motivo)
    return len(mudancas)


def atualizar_cartao(
    numero: int,
    alteracoes: Mapping[str, Any],
    usuario: str,
    database_url: str | None = None,
    *,
    motivo: str,
) -> int:
    """Corrige um cartão aberto (prazo, ação, responsável, setor...)."""
    permitidos = {"area_observada", "linha_id", "nc_id", "detalhe_nc", "acao",
                  "setor_id", "responsavel_acao", "prazo"}
    invalidos = set(alteracoes) - permitidos
    if invalidos:
        raise ValueError(f"Campos não editáveis: {', '.join(sorted(invalidos))}.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        cartao = _cartao(conexao, numero)
        if cartao["status"] != STATUS_ABERTO:
            raise ValueError("Só cartões abertos podem ser editados.")
        validados = _validar_dados(conexao, {**dict(cartao), **alteracoes}, cartao)
        novos = {campo: validados[campo] for campo in alteracoes}
        if not any(cartao[c] != v for c, v in novos.items()):
            return 0
        return _gravar(conexao, cartao, novos, ator["email"], motivo=validar_motivo(motivo))


def concluir_cartao(
    numero: int,
    usuario: str,
    database_url: str | None = None,
    *,
    evidencia: str,
    concluido_em: date | None = None,
) -> None:
    evidencia = _texto(evidencia, "a evidência da conclusão", minimo=5)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        cartao = _cartao(conexao, numero)
        if cartao["status"] != STATUS_ABERTO:
            raise ValueError("O cartão não está aberto.")
        quando = concluido_em or date.today()
        if quando < cartao["data_observacao"] or quando > date.today():
            raise ValueError("Data de conclusão fora do intervalo permitido.")
        _gravar(conexao, cartao, {
            "status": STATUS_CONCLUIDO, "concluido_em": quando, "evidencia": evidencia,
        }, ator["email"], tipo="CONCLUSÃO", motivo=evidencia)


def cancelar_cartao(
    numero: int, usuario: str, database_url: str | None = None, *, motivo: str
) -> None:
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        cartao = _cartao(conexao, numero)
        if cartao["status"] != STATUS_ABERTO:
            raise ValueError("O cartão não está aberto.")
        _gravar(conexao, cartao, {
            "status": STATUS_CANCELADO, "motivo_cancelamento": motivo,
        }, ator["email"], tipo="CANCELAMENTO", motivo=motivo)


def registrar_cobranca(
    numero: int, usuario: str, database_url: str | None = None
) -> None:
    """Registra que o setor responsável foi cobrado (e-mail enviado)."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        cartao = _cartao(conexao, numero)
        if cartao["status"] != STATUS_ABERTO:
            raise ValueError("Só cartões abertos podem ser cobrados.")
        _gravar(conexao, cartao, {
            "cobrancas": int(cartao["cobrancas"] or 0) + 1,
            "ultima_cobranca_em": agora_utc(),
        }, ator["email"], tipo="COBRANÇA")


def registrar_resposta_setor(
    numero: int, resposta: str, usuario: str, database_url: str | None = None
) -> None:
    resposta = _texto(resposta, "a resposta do setor", minimo=3)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        cartao = _cartao(conexao, numero)
        _gravar(conexao, cartao, {"resposta_setor": resposta}, ator["email"])


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------

COLUNAS_LISTAGEM = [
    "Nº", "Data", "Ano", "Mês", "Semana", "Observador", "Líder", "Turno",
    "Área observada", "Linha", "Não conformidade", "Detalhe", "Ação", "Setor",
    "Responsável", "Prazo", "Status", "Situação", "Concluído em", "Evidência",
    "Cobranças", "Última cobrança", "Resposta do setor", "Origem",
]


def listar_cartoes(
    usuario: str,
    database_url: str | None = None,
    *,
    ano: int | None = None,
    mes: int | None = None,
    status: str | None = None,
    setor_id: int | None = None,
    busca: str = "",
    hoje: date | None = None,
) -> pd.DataFrame:
    hoje = hoje or date.today()
    inicializar_esquema(database_url)
    consulta = (
        select(
            cartoes,
            _LINHAS.c.codigo.label("linha_codigo"),
            _NCS.c.descricao.label("nc_nome"),
            _SETORES.c.descricao.label("setor_nome"),
        )
        .select_from(
            cartoes.join(_NCS, cartoes.c.nc_id == _NCS.c.id)
            .join(_SETORES, cartoes.c.setor_id == _SETORES.c.id)
            .outerjoin(_LINHAS, cartoes.c.linha_id == _LINHAS.c.id)
        )
        .order_by(cartoes.c.data_observacao.desc(), cartoes.c.numero.desc())
    )
    if ano is not None:
        inicio = date(ano, mes or 1, 1)
        fim = date(ano + (mes or 12) // 12, (mes or 12) % 12 + 1, 1)
        consulta = consulta.where(
            cartoes.c.data_observacao >= inicio, cartoes.c.data_observacao < fim
        )
    if status:
        consulta = consulta.where(cartoes.c.status == status)
    if setor_id:
        consulta = consulta.where(cartoes.c.setor_id == int(setor_id))
    termo = " ".join(str(busca or "").split())
    if termo:
        padrao = f"%{termo}%"
        consulta = consulta.where(or_(
            cartoes.c.observador_nome.ilike(padrao),
            cartoes.c.area_observada.ilike(padrao),
            cartoes.c.acao.ilike(padrao),
            cartoes.c.responsavel_acao.ilike(padrao),
            cartoes.c.lider_nome.ilike(padrao),
        ))
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        linhas = conexao.execute(consulta).mappings().all()
    registros = []
    for c in linhas:
        ano_obs, mes_obs, semana = mes_e_semana(c["data_observacao"])
        registros.append({
            "Nº": c["numero"], "Data": c["data_observacao"], "Ano": ano_obs,
            "Mês": mes_obs, "Semana": semana, "Observador": c["observador_nome"],
            "Líder": c["lider_nome"], "Turno": c["turno"],
            "Área observada": c["area_observada"], "Linha": c["linha_codigo"] or "",
            "Não conformidade": c["nc_nome"], "Detalhe": c["detalhe_nc"],
            "Ação": c["acao"], "Setor": c["setor_nome"],
            "Responsável": c["responsavel_acao"], "Prazo": c["prazo"],
            "Status": c["status"],
            "Situação": situacao_prazo(c["status"], c["prazo"], hoje),
            "Concluído em": c["concluido_em"], "Evidência": c["evidencia"],
            "Cobranças": c["cobrancas"], "Última cobrança": c["ultima_cobranca_em"],
            "Resposta do setor": c["resposta_setor"], "Origem": c["origem"],
        })
    return pd.DataFrame(registros, columns=COLUNAS_LISTAGEM)


def versao_dados_cartoes(database_url: str | None = None) -> tuple:
    """Assinatura barata dos dados (cartões e cadastros exibidos) para
    invalidar caches de tela: muda a cada lançamento, ação ou cadastro."""
    inicializar_esquema(database_url)
    # Os horários são gravados em segundos; o id da auditoria distingue duas
    # alterações no mesmo segundo.
    colunas = [select(func.max(auditoria.c.id)).scalar_subquery()]
    for tabela in (cartoes, _NCS, _SETORES, _LINHAS):
        colunas.append(select(func.count()).select_from(tabela).scalar_subquery())
        colunas.append(select(func.max(tabela.c.atualizado_em)).scalar_subquery())
    with obter_engine(database_url).connect() as conexao:
        return tuple(conexao.execute(select(*colunas)).one())


def resumir_cartoes(
    database_url: str | None = None, *, hoje: date | None = None
) -> tuple[int, int]:
    """(ações abertas, ações abertas com prazo vencido) para a Central."""
    hoje = hoje or date.today()
    inicializar_esquema(database_url)
    abertos = select(func.count()).select_from(cartoes).where(
        cartoes.c.status == STATUS_ABERTO)
    with obter_engine(database_url).connect() as conexao:
        return (
            int(conexao.execute(abertos).scalar_one()),
            int(conexao.execute(abertos.where(cartoes.c.prazo < hoje)).scalar_one()),
        )


def email_cobranca(
    numero: int, usuario: str, database_url: str | None = None, *, hoje: date | None = None
) -> dict[str, str]:
    """E-mail pronto para cobrar o setor responsável (destinatário, assunto,
    corpo e link mailto:). O envio é feito pelo Outlook de quem cobra."""
    hoje = hoje or date.today()
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        cartao = _cartao(conexao, numero)
        setor = conexao.execute(
            select(_SETORES.c.descricao, _SETORES.c.email_cobranca)
            .where(_SETORES.c.id == cartao["setor_id"])
        ).one()
        nc = conexao.execute(
            select(_NCS.c.descricao).where(_NCS.c.id == cartao["nc_id"])
        ).scalar_one()
    prazo = cartao["prazo"].strftime("%d/%m/%Y") if cartao["prazo"] else "sem prazo"
    situacao = situacao_prazo(cartao["status"], cartao["prazo"], hoje)
    assunto = f"[Conectados com a Qualidade] Ação pendente — cartão Q-MAX nº {numero}"
    corpo = (
        f"Prezados ({setor.descricao}),\n\n"
        f"A ação abaixo, sob responsabilidade do setor, está {situacao.lower()} "
        f"(prazo: {prazo}).\n\n"
        f"Cartão Q-MAX nº {numero} — {cartao['data_observacao'].strftime('%d/%m/%Y')}\n"
        f"Área observada: {cartao['area_observada']}\n"
        f"Não conformidade: {nc}"
        + (f" — {cartao['detalhe_nc']}" if cartao["detalhe_nc"] else "") + "\n"
        f"Ação: {cartao['acao']}\n"
        f"Responsável: {cartao['responsavel_acao']}\n\n"
        "Por favor, respondam com a situação da ação e a evidência da conclusão.\n\n"
        "Obrigado,\nQualidade"
    )
    destino = setor.email_cobranca or ""
    link = f"mailto:{destino}?subject={quote(assunto)}&body={quote(corpo)}"
    return {"para": destino, "assunto": assunto, "corpo": corpo, "link": link}


__all__ = [
    "COLUNAS_LISTAGEM",
    "ENTIDADE",
    "PERMISSAO_EDITAR",
    "PERMISSAO_VER",
    "STATUS_ABERTO",
    "STATUS_CANCELADO",
    "STATUS_CARTAO",
    "STATUS_CONCLUIDO",
    "atualizar_cartao",
    "buscar_observador",
    "cancelar_cartao",
    "cartoes",
    "concluir_cartao",
    "criar_cartao",
    "email_cobranca",
    "listar_cartoes",
    "mes_e_semana",
    "registrar_cobranca",
    "resumir_cartoes",
    "versao_dados_cartoes",
    "registrar_resposta_setor",
    "situacao_prazo",
]
