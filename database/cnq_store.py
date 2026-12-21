"""Custos da não Qualidade nativo — ciclo C1 (tabelas e regras).

Substitui a planilha "Custos da não Qualidade Cliente". Regras confirmadas
pelo usuário:

- Ent/Conta/Sub conta são fixos e C.Custo/REF vêm do cliente (VW 1038,
  GM 1387); tudo preenchido sozinho, mas editável;
- garantia e chargeback são débitos do próprio cliente; só a contenção
  externa pode ter um terceiro contratado;
- "Contrato" = SIM quando o terceiro está na lista autorizada. O valor é
  gravado no lançamento: mudar a lista depois não reescreve o histórico;
- as 6 etapas da DPE valem só para terceiros e exigem data e responsável;
- DPE concluída antes do sistema é encerrada com motivo, sem inventar datas;
- ADMIN e QUALIDADE editam; LEITOR só consulta;
- nada é apagado: lançamento sai por cancelamento, com motivo.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Iterable, Mapping

from sqlalchemy import (
    Boolean,
    Column,
    Date,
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
from core.text_utils import normalizar_codigo
from core.time_utils import agora_utc, converter_para_horario_local
from database.audit_store import MODULO_QUALIDADE, auditoria, registrar_alteracao_conexao
from database.cn_store import cn_registros
from database.engine import (
    colunas_da_tabela,
    inicializar_esquema,
    metadata,
    migracao,
    obter_engine,
)
from database.master_data import (
    CADASTROS,
    alterar_registro_conexao,
    inserir_registro_conexao,
)


PERMISSAO_VER = "custos.ver"
PERMISSAO_EDITAR = "custos.editar"
ENTIDADE_CUSTO = "CUSTO NÃO QUALIDADE"

TIPO_CONTENCAO = "CONTENÇÃO EXTERNA"
TIPO_CHARGEBACK = "CUSTOMER CHARGE BACK"
TIPO_GARANTIA = "GARANTIA"
TIPOS_CUSTO = (TIPO_CONTENCAO, TIPO_CHARGEBACK, TIPO_GARANTIA)

MESES = ("JANEIRO", "FEVEREIRO", "MARÇO", "ABRIL", "MAIO", "JUNHO", "JULHO",
         "AGOSTO", "SETEMBRO", "OUTUBRO", "NOVEMBRO", "DEZEMBRO")

ENT_PADRAO = "P010"
CONTA_PADRAO = "7000"  # Manufatura
SUB_CONTA_PADRAO = "07221"
VALOR_MAXIMO = Decimal("99999999.99")

# Colunas R a W da planilha, na ordem em que acontecem.
ETAPAS_DPE = (
    "Relatório do fornecedor recebido e solicitação no eCatalog",
    "Emissão da DPE",
    "Justificativa enviada à direção",
    "DPE enviada ao fornecedor",
    "NF recebida do fornecedor",
    "NF lançada no SharePoint para provisionamento",
)

_CLIENTES = CADASTROS["clientes"].tabela
_TERCEIROS = CADASTROS["terceiros"].tabela

# Situação inicial confirmada pelo usuário; depois se mantém nos cadastros.
_CENTROS_INICIAIS = {"VW": "1038", "GM": "1387"}
_TERCEIROS_INICIAIS = ("QS GM SCS", "RBW", "AL MIRANDA")

cnq_lancamentos = Table(
    "cnq_lancamentos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ano", Integer, nullable=False),
    Column("mes", Integer, nullable=False),  # competência ("Período Serviço")
    Column("cliente_id", Integer, ForeignKey(_CLIENTES.c.id), nullable=False),
    Column("tipo", String(40), nullable=False),
    # Vazio = débito do próprio cliente.
    Column("terceiro_id", Integer, ForeignKey(_TERCEIROS.c.id)),
    Column("contrato", Boolean, nullable=False),
    Column("valor", Numeric(12, 2), nullable=False),
    Column("descricao", String(500), nullable=False),
    # Número da reclamação ou da nota no cliente (KPM, nota de débito, SPPS…).
    Column("referencia", String(80), nullable=False, default=""),
    Column("observacao", Text, nullable=False, default=""),
    Column("cn_id", Integer, ForeignKey(cn_registros.c.id)),
    Column("ent", String(4), nullable=False),
    Column("conta", String(4), nullable=False),
    Column("sub_conta", String(10), nullable=False),
    Column("centro_custo", String(10), nullable=False),
    Column("ref", String(10), nullable=False),
    # O que ainda precisa ser conferido por uma pessoa; vazio = conferido.
    Column("pendencia", Text, nullable=False, default=""),
    # Motivo de a DPE ter sido encerrada sem as datas (concluída antes do sistema).
    Column("dpe_encerrada", Text),
    # Identifica a linha da planilha de origem; não muda quando o custo é editado.
    Column("chave_importacao", String(64)),
    Column("ativo", Boolean, nullable=False, default=True),
    Column("motivo_cancelamento", Text),
    Column("criado_em", DateTime(timezone=True), nullable=False),
    Column("criado_por", String(320), nullable=False),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)
Index("ix_cnq_lancamentos_periodo", cnq_lancamentos.c.ano, cnq_lancamentos.c.mes)

cnq_dpe_etapas = Table(
    "cnq_dpe_etapas",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("lancamento_id", Integer, ForeignKey(cnq_lancamentos.c.id), nullable=False),
    Column("etapa", Integer, nullable=False),  # 1 a 6
    Column("data", Date, nullable=False),
    Column("responsavel", String(200), nullable=False),
    UniqueConstraint("lancamento_id", "etapa", name="uq_cnq_dpe_etapa"),
)

_ROTULOS = {
    "ano": "Ano", "mes": "Período de serviço", "cliente_id": "Cliente",
    "tipo": "Custo com", "terceiro_id": "Empresa", "contrato": "Contrato",
    "valor": "Valor", "descricao": "Descrição", "referencia": "KPM / nota",
    "observacao": "Observações", "cn_id": "CN", "ent": "Ent", "conta": "Conta",
    "sub_conta": "Sub conta", "centro_custo": "C. Custo", "ref": "REF",
}
_CAMPOS_EDITAVEIS = frozenset(_ROTULOS) - {"contrato"}


@migracao(
    ordem=61,
    versao="cnq_cadastros_iniciais_v1",
    descricao="Centro de custo de VW/GM e lista inicial de terceiros autorizados",
)
def _migrar_cadastros_iniciais(conexao: Any) -> None:
    motivo = "Carga inicial dos Custos da não Qualidade"
    for codigo, centro in _CENTROS_INICIAIS.items():
        cliente = conexao.execute(
            select(_CLIENTES.c.id, _CLIENTES.c.centro_custo)
            .where(_CLIENTES.c.codigo_chave == codigo)
        ).first()
        if cliente is not None and not cliente.centro_custo:
            alterar_registro_conexao(conexao, "clientes", cliente.id,
                                     {"centro_custo": centro}, "sistema", motivo=motivo)
    for nome in _TERCEIROS_INICIAIS:
        existe = conexao.execute(
            select(_TERCEIROS.c.id).where(_TERCEIROS.c.codigo_chave == normalizar_codigo(nome))
        ).first()
        if existe is None:
            inserir_registro_conexao(conexao, "terceiros", nome, nome, {"autorizado": True},
                                     "sistema", motivo=motivo)


@migracao(
    ordem=62,
    versao="cnq_importacao_e_encerramento_v1",
    descricao="Origem da importação e encerramento de DPE antiga nos custos",
)
def _migrar_importacao_e_encerramento(conexao: Any) -> None:
    existentes = colunas_da_tabela(conexao, "cnq_lancamentos")
    for coluna, tipo in (("dpe_encerrada", "TEXT"), ("chave_importacao", "VARCHAR(64)")):
        if coluna not in existentes:
            conexao.exec_driver_sql(f"ALTER TABLE cnq_lancamentos ADD COLUMN {coluna} {tipo}")


# ---------------------------------------------------------------------------
# Regras puras
# ---------------------------------------------------------------------------


def converter_valor(valor: Any) -> Decimal:
    """Valor em reais. Texto segue o formato brasileiro ("1.234,56"); ponto
    sozinho só é milhar quando separa grupos de três ("1.234")."""
    texto = str(valor).replace("R$", "").replace("\u00a0", "").replace(" ", "")
    if isinstance(valor, str) and ("," in texto or re.fullmatch(r"\d{1,3}(\.\d{3})+", texto)):
        texto = texto.replace(".", "").replace(",", ".")
    try:
        numero = Decimal(texto)
        if numero.is_finite():
            numero = numero.quantize(Decimal("0.01"))
    except InvalidOperation as erro:
        raise ValueError("Valor: informe um número, por exemplo 1.234,56.") from erro
    if not numero.is_finite() or not 0 < numero <= VALOR_MAXIMO:
        raise ValueError("Valor: informe um valor maior que zero.")
    return numero


def _texto(valor: Any, campo: str, tamanho: int, *, obrigatorio: bool = True) -> str:
    texto = " ".join(str(valor or "").split())
    if obrigatorio and not texto:
        raise ValueError(f"{campo}: preenchimento obrigatório.")
    if len(texto) > tamanho:
        raise ValueError(f"{campo}: use no máximo {tamanho} caracteres.")
    return texto


def _inteiro(valor: Any, campo: str, minimo: int, maximo: int) -> int:
    try:
        numero = int(valor)
    except (TypeError, ValueError) as erro:
        raise ValueError(f"{campo}: valor inválido.") from erro
    if not minimo <= numero <= maximo:
        raise ValueError(f"{campo}: valor inválido.")
    return numero


# A planilha misturava "PO10" (letra O) com "P010"; o certo é com zero.
_FORMATOS_CONTABEIS = {
    "ent": (r"P\d{3}", "use P e três números, por exemplo P010 (com zero)"),
    "conta": (r"\d{4}", "use quatro números, por exemplo 7000"),
    "sub_conta": (r"\d{5,10}", "use no mínimo cinco números, por exemplo 07221"),
    "centro_custo": (r"\d{4,10}", "use só números, por exemplo 1038"),
    "ref": (r"\d{4,10}", "use só números, por exemplo 1038"),
}


def _codigo_contabil(campo: str, valor: Any) -> str:
    texto = str(valor or "").strip().upper()
    padrao, dica = _FORMATOS_CONTABEIS[campo]
    if not re.fullmatch(padrao, texto):
        raise ValueError(f"{_ROTULOS[campo]}: {dica}.")
    return texto


def _hoje() -> date:
    return converter_para_horario_local(agora_utc()).date()


# ---------------------------------------------------------------------------
# Apoio
# ---------------------------------------------------------------------------


def _auditar(conexao, usuario, lancamento_id, campo, antigo, novo, tipo="EDIÇÃO", motivo=""):
    registrar_alteracao_conexao(
        conexao, usuario=usuario, modulo=MODULO_QUALIDADE, entidade_tipo=ENTIDADE_CUSTO,
        entidade_id=f"Custo #{lancamento_id}", campo=campo, valor_antigo=antigo,
        valor_novo=novo, tipo_alteracao=tipo, motivo=motivo,
    )


def _cadastro_ativo(conexao, tabela: Table, registro_id: Any, campo: str, atual_id: Any):
    """Exige registro ativo; o que já estava no lançamento pode continuar."""
    linha = None
    if registro_id is not None:
        linha = conexao.execute(
            select(tabela).where(tabela.c.id == int(registro_id))
        ).mappings().first()
    if linha is None:
        raise ValueError(f"{campo}: selecione uma opção do cadastro.")
    if not linha["ativo"] and linha["id"] != atual_id:
        raise ValueError(f"{campo}: {linha['codigo']} está inativo no cadastro.")
    return linha


def _validar_cn(conexao, cn_id: Any, atual_id: Any) -> int | None:
    if cn_id is None:
        return None
    linha = conexao.execute(
        select(cn_registros.c.id, cn_registros.c.excluido_em)
        .where(cn_registros.c.id == int(cn_id))
    ).first()
    if linha is None or (linha.excluido_em is not None and linha.id != atual_id):
        raise ValueError("CN: selecione uma CN ativa.")
    return linha.id


def normalizar_lancamento_conexao(
    conexao, dados: Mapping[str, Any], atual: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Valida um lançamento completo e preenche contas e contrato."""
    anterior = atual or {}
    tipo = str(dados.get("tipo") or "").strip().upper()
    if tipo not in TIPOS_CUSTO:
        raise ValueError(f"Custo com: escolha entre {', '.join(TIPOS_CUSTO)}.")
    cliente = _cadastro_ativo(conexao, _CLIENTES, dados.get("cliente_id"), "Cliente",
                              anterior.get("cliente_id"))
    terceiro_id, contrato = None, True  # débito do cliente: "SIM", como na planilha
    if dados.get("terceiro_id") is not None:
        if tipo != TIPO_CONTENCAO:
            raise ValueError("Garantia e chargeback são débitos do cliente; "
                             "só contenção externa pode ter terceiro.")
        terceiro = _cadastro_ativo(conexao, _TERCEIROS, dados["terceiro_id"], "Empresa",
                                   anterior.get("terceiro_id"))
        terceiro_id = terceiro["id"]
        contrato = (bool(anterior["contrato"]) if terceiro_id == anterior.get("terceiro_id")
                    else bool(terceiro["autorizado"]))
    centro = dados.get("centro_custo") or cliente["centro_custo"]
    if not centro:
        raise ValueError(f"O cliente {cliente['codigo']} não tem centro de custo; preencha em "
                         "Cadastros Mestres ou informe no lançamento.")
    return {
        "ano": _inteiro(dados.get("ano"), "Ano", 2000, 2100),
        "mes": _inteiro(dados.get("mes"), "Período de serviço", 1, 12),
        "cliente_id": cliente["id"], "tipo": tipo,
        "terceiro_id": terceiro_id, "contrato": contrato,
        "valor": converter_valor(dados.get("valor")),
        "descricao": _texto(dados.get("descricao"), "Descrição", 500),
        "referencia": _texto(dados.get("referencia"), "KPM / nota", 80,
                             obrigatorio=False).upper(),
        "observacao": str(dados.get("observacao") or "").strip(),
        "cn_id": _validar_cn(conexao, dados.get("cn_id"), anterior.get("cn_id")),
        "ent": _codigo_contabil("ent", dados.get("ent") or ENT_PADRAO),
        "conta": _codigo_contabil("conta", dados.get("conta") or CONTA_PADRAO),
        "sub_conta": _codigo_contabil("sub_conta", dados.get("sub_conta") or SUB_CONTA_PADRAO),
        "centro_custo": _codigo_contabil("centro_custo", centro),
        "ref": _codigo_contabil("ref", dados.get("ref") or centro),
    }


def _texto_auditoria(conexao, campo: str, valor: Any) -> str:
    if valor is None or valor == "":
        return "Próprio cliente" if campo == "terceiro_id" else ""
    if campo in ("cliente_id", "terceiro_id"):
        tabela = _CLIENTES if campo == "cliente_id" else _TERCEIROS
        return conexao.execute(select(tabela.c.codigo).where(tabela.c.id == valor)).scalar_one()
    if campo == "cn_id":
        return conexao.execute(
            select(cn_registros.c.numero_cn).where(cn_registros.c.id == valor)).scalar_one()
    if campo == "contrato":
        return "SIM" if valor else "NÃO"
    return MESES[valor - 1] if campo == "mes" else str(valor)


def _recusar_repetido(conexao, novo: Mapping[str, Any], ignorar_id: int | None = None) -> None:
    """Mesmo cliente, período, tipo, valor e descrição: quase certo ser engano."""
    c = cnq_lancamentos.c
    consulta = select(c.id, c.descricao).where(
        c.ativo.is_(True), c.cliente_id == novo["cliente_id"], c.ano == novo["ano"],
        c.mes == novo["mes"], c.tipo == novo["tipo"], c.valor == novo["valor"])
    for linha in conexao.execute(consulta):
        if linha.id != ignorar_id and linha.descricao.casefold() == novo["descricao"].casefold():
            raise ValueError(f"Este custo já foi lançado (Custo #{linha.id}). Se for outra "
                             "ocorrência, diferencie na descrição.")


def _lancamento_ativo(conexao, lancamento_id: int) -> Mapping[str, Any]:
    linha = conexao.execute(
        select(cnq_lancamentos).where(cnq_lancamentos.c.id == int(lancamento_id))
        .with_for_update()
    ).mappings().first()
    if linha is None or not linha["ativo"]:
        raise ValueError("Lançamento não encontrado ou já cancelado.")
    return linha


def _etapas_do(conexao, lancamento_id: int) -> dict[int, Mapping[str, Any]]:
    return {linha["etapa"]: linha for linha in conexao.execute(
        select(cnq_dpe_etapas).where(cnq_dpe_etapas.c.lancamento_id == lancamento_id)
    ).mappings()}


def _gravar(conexao, lancamento_id: int, email: str, **valores: Any) -> None:
    conexao.execute(
        update(cnq_lancamentos).where(cnq_lancamentos.c.id == lancamento_id)
        .values(**valores, atualizado_em=agora_utc(), atualizado_por=email))


# ---------------------------------------------------------------------------
# Lançamentos
# ---------------------------------------------------------------------------


def _exigir_campos_conhecidos(dados: Mapping[str, Any]) -> None:
    desconhecidos = set(dados) - _CAMPOS_EDITAVEIS
    if desconhecidos:
        raise ValueError(f"Campos desconhecidos: {', '.join(sorted(desconhecidos))}.")


def inserir_lancamento_conexao(
    conexao: Any, dados: Mapping[str, Any], email: str, *, pendencia: str = "",
    chave_importacao: str | None = None,
) -> int:
    """Primitiva sem checagem de permissão (o chamador verifica)."""
    _exigir_campos_conhecidos(dados)
    novo = normalizar_lancamento_conexao(conexao, dados)
    _recusar_repetido(conexao, novo)
    agora = agora_utc()
    lancamento_id = conexao.execute(insert(cnq_lancamentos).values(
        **novo, pendencia=pendencia, chave_importacao=chave_importacao, ativo=True, criado_em=agora, criado_por=email,
        atualizado_em=agora, atualizado_por=email,
    )).inserted_primary_key[0]
    resumo = " · ".join((
        _texto_auditoria(conexao, "cliente_id", novo["cliente_id"]), novo["tipo"],
        _texto_auditoria(conexao, "terceiro_id", novo["terceiro_id"]),
        f"{MESES[novo['mes'] - 1]}/{novo['ano']}", f"R$ {novo['valor']}", novo["descricao"],
    ))
    _auditar(conexao, email, lancamento_id, "Lançamento", "", resumo, "CRIAÇÃO")
    return int(lancamento_id)


def criar_lancamento(
    dados: Mapping[str, Any], usuario: str, database_url: str | None = None
) -> int:
    """Obrigatórios: ano, mes, cliente_id, tipo, valor e descricao."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        return inserir_lancamento_conexao(conexao, dados, ator["email"])


def atualizar_lancamento(
    lancamento_id: int,
    alteracoes: Mapping[str, Any],
    usuario: str,
    database_url: str | None = None,
    *,
    motivo: str,
) -> int:
    """Altera o lançamento. Devolve quantos campos mudaram.

    Trocar o cliente troca também C.Custo e REF, salvo se vierem informados.
    """
    motivo = validar_motivo(motivo)
    _exigir_campos_conhecidos(alteracoes)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _lancamento_ativo(conexao, lancamento_id)
        dados = {**{campo: atual[campo] for campo in _CAMPOS_EDITAVEIS}, **alteracoes}
        if dados["cliente_id"] != atual["cliente_id"]:
            for campo in ("centro_custo", "ref"):
                if campo not in alteracoes:
                    dados[campo] = None
        novo = normalizar_lancamento_conexao(conexao, dados, atual)
        mudancas = {campo: valor for campo, valor in novo.items() if atual[campo] != valor}
        if not mudancas:
            return 0
        if novo["terceiro_id"] is None and (
                atual["dpe_encerrada"] or _etapas_do(conexao, atual["id"])):
            raise ValueError("Já há etapas da DPE registradas; desfaça-as antes de retirar "
                             "o terceiro.")
        _recusar_repetido(conexao, novo, atual["id"])
        _gravar(conexao, atual["id"], ator["email"], **mudancas)
        for campo, valor in mudancas.items():
            _auditar(conexao, ator["email"], atual["id"], _ROTULOS[campo],
                     _texto_auditoria(conexao, campo, atual[campo]),
                     _texto_auditoria(conexao, campo, valor), motivo=motivo)
        return len(mudancas)


def concluir_revisao(
    lancamento_id: int, usuario: str, database_url: str | None = None, *, motivo: str
) -> None:
    """Dá por conferida a pendência (corrigida antes, ou aceita como está)."""
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _lancamento_ativo(conexao, lancamento_id)
        if not atual["pendencia"]:
            raise ValueError("Este lançamento não tem pendência de revisão.")
        _gravar(conexao, atual["id"], ator["email"], pendencia="")
        _auditar(conexao, ator["email"], atual["id"], "Revisão", atual["pendencia"],
                 "Conferido", motivo=motivo)


def cancelar_lancamento(
    lancamento_id: int, usuario: str, database_url: str | None = None, *, motivo: str
) -> None:
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _lancamento_ativo(conexao, lancamento_id)
        _gravar(conexao, atual["id"], ator["email"], ativo=False, motivo_cancelamento=motivo)
        _auditar(conexao, ator["email"], atual["id"], "Situação", "Ativo", "Cancelado",
                 "CANCELAMENTO", motivo)


# ---------------------------------------------------------------------------
# Etapas da DPE
# ---------------------------------------------------------------------------


def _data(valor: Any) -> date:
    if isinstance(valor, datetime):
        return valor.date()
    if not isinstance(valor, date):
        raise ValueError("Data da etapa: preenchimento obrigatório.")
    return valor


def _etapa_texto(data: date, responsavel: str) -> str:
    return f"{data:%d/%m/%Y} — {responsavel}"


def registrar_etapa(
    lancamento_id: int,
    etapa: int,
    data: date,
    responsavel: str,
    usuario: str,
    database_url: str | None = None,
    *,
    motivo: str = "",
) -> None:
    """Registra a próxima etapa ou corrige uma já feita (aí exige motivo).

    As etapas seguem a ordem do processo e as datas não podem voltar no tempo.
    """
    etapa = _inteiro(etapa, "Etapa da DPE", 1, len(ETAPAS_DPE))
    data, responsavel = _data(data), _texto(responsavel, "Responsável", 200)
    if data > _hoje():
        raise ValueError("Data da etapa: não pode ser no futuro.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        lancamento = _lancamento_ativo(conexao, lancamento_id)
        if lancamento["terceiro_id"] is None:
            raise ValueError("A DPE vale só para serviço de terceiros.")
        if lancamento["dpe_encerrada"]:
            raise ValueError("A DPE foi encerrada; reabra antes de registrar etapas.")
        feitas = _etapas_do(conexao, lancamento["id"])
        if etapa > 1 and etapa - 1 not in feitas:
            raise ValueError(f"Registre antes a etapa {etapa - 1}: {ETAPAS_DPE[etapa - 2]}.")
        if etapa > 1 and data < feitas[etapa - 1]["data"]:
            raise ValueError(f"A data não pode ser anterior à da etapa {etapa - 1}.")
        if etapa + 1 in feitas and data > feitas[etapa + 1]["data"]:
            raise ValueError(f"A data não pode ser posterior à da etapa {etapa + 1}.")
        antiga = feitas.get(etapa)
        rotulo = f"DPE {etapa}: {ETAPAS_DPE[etapa - 1]}"
        if antiga is None:
            conexao.execute(insert(cnq_dpe_etapas).values(
                lancamento_id=lancamento["id"], etapa=etapa, data=data, responsavel=responsavel))
            _auditar(conexao, ator["email"], lancamento["id"], rotulo, "",
                     _etapa_texto(data, responsavel), "DPE")
            return
        if (antiga["data"], antiga["responsavel"]) == (data, responsavel):
            return
        motivo = validar_motivo(motivo)
        conexao.execute(update(cnq_dpe_etapas).where(cnq_dpe_etapas.c.id == antiga["id"])
                        .values(data=data, responsavel=responsavel))
        _auditar(conexao, ator["email"], lancamento["id"], rotulo,
                 _etapa_texto(antiga["data"], antiga["responsavel"]),
                 _etapa_texto(data, responsavel), "DPE", motivo)


def desfazer_ultima_etapa(
    lancamento_id: int, usuario: str, database_url: str | None = None, *, motivo: str
) -> int:
    """Desfaz a etapa mais adiantada (fica na auditoria). Devolve qual era."""
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        lancamento = _lancamento_ativo(conexao, lancamento_id)
        feitas = _etapas_do(conexao, lancamento["id"])
        if not feitas:
            raise ValueError("Nenhuma etapa da DPE foi registrada.")
        ultima = feitas[max(feitas)]
        conexao.execute(delete(cnq_dpe_etapas).where(cnq_dpe_etapas.c.id == ultima["id"]))
        _auditar(conexao, ator["email"], lancamento["id"],
                 f"DPE {ultima['etapa']}: {ETAPAS_DPE[ultima['etapa'] - 1]}",
                 _etapa_texto(ultima["data"], ultima["responsavel"]), "Desfeita", "DPE", motivo)
        return ultima["etapa"]


def encerrar_dpes(
    lancamentos: Iterable[int], usuario: str, database_url: str | None = None, *, motivo: str
) -> int:
    """Encerra DPEs concluídas antes do sistema, sem datas. É tudo ou nada."""
    motivo = validar_motivo(motivo)
    ids = list(dict.fromkeys(int(i) for i in lancamentos))
    if not ids:
        raise ValueError("Escolha pelo menos uma DPE para encerrar.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        for lancamento_id in ids:
            atual = _lancamento_ativo(conexao, lancamento_id)
            feitas = _etapas_do(conexao, atual["id"])
            if (atual["terceiro_id"] is None or atual["dpe_encerrada"]
                    or len(feitas) == len(ETAPAS_DPE)):
                raise ValueError(f"O custo nº {lancamento_id} não tem DPE em andamento.")
            _gravar(conexao, atual["id"], ator["email"], dpe_encerrada=motivo)
            _auditar(conexao, ator["email"], atual["id"], "DPE", f"{len(feitas)} etapa(s)",
                     "Encerrada", "DPE", motivo)
    return len(ids)


def reabrir_dpe(
    lancamento_id: int, usuario: str, database_url: str | None = None, *, motivo: str
) -> None:
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _lancamento_ativo(conexao, lancamento_id)
        if not atual["dpe_encerrada"]:
            raise ValueError("Esta DPE não está encerrada.")
        _gravar(conexao, atual["id"], ator["email"], dpe_encerrada=None)
        _auditar(conexao, ator["email"], atual["id"], "DPE", "Encerrada", "Reaberta", "DPE",
                 motivo)


# ---------------------------------------------------------------------------
# Consulta
# ---------------------------------------------------------------------------


def listar_lancamentos(
    usuario: str,
    database_url: str | None = None,
    *,
    ano: int | None = None,
    incluir_cancelados: bool = False,
) -> list[dict[str, Any]]:
    """Lançamentos com nomes resolvidos e as etapas da DPE já feitas.

    ``proxima_etapa`` é None quando a DPE não se aplica ou já terminou.
    """
    c = cnq_lancamentos.c
    consulta = (
        select(cnq_lancamentos, _CLIENTES.c.codigo.label("cliente"),
               _TERCEIROS.c.codigo.label("terceiro"), cn_registros.c.numero_cn)
        .join(_CLIENTES, c.cliente_id == _CLIENTES.c.id)
        .outerjoin(_TERCEIROS, c.terceiro_id == _TERCEIROS.c.id)
        .outerjoin(cn_registros, c.cn_id == cn_registros.c.id)
        .order_by(c.ano, c.mes, c.id)
    )
    if ano is not None:
        consulta = consulta.where(c.ano == int(ano))
    if not incluir_cancelados:
        consulta = consulta.where(c.ativo.is_(True))
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        linhas = [dict(linha) for linha in conexao.execute(consulta).mappings()]
        etapas: dict[int, dict[int, dict[str, Any]]] = {}
        for etapa in conexao.execute(select(cnq_dpe_etapas)).mappings():
            etapas.setdefault(etapa["lancamento_id"], {})[etapa["etapa"]] = {
                "data": etapa["data"], "responsavel": etapa["responsavel"]}
    for linha in linhas:
        feitas = etapas.get(linha["id"], {})
        linha["valor"] = float(linha["valor"])
        linha["empresa"] = linha["terceiro"] or "CLIENTE"
        linha["etapas"] = feitas
        proxima = len(feitas) + 1
        linha["proxima_etapa"] = (
            proxima if linha["terceiro_id"] is not None and not linha["dpe_encerrada"]
            and proxima <= len(ETAPAS_DPE) else None)
    return linhas


def opcoes_lancamento(usuario: str, database_url: str | None = None) -> dict[str, Any]:
    """Clientes, terceiros e CNs para preencher o formulário de lançamento."""
    inicializar_esquema(database_url)
    cn = cn_registros.c
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)

        def cadastro(tabela: Table) -> dict[int, dict[str, Any]]:
            consulta = select(tabela).order_by(tabela.c.codigo)
            return {linha["id"]: dict(linha) for linha in conexao.execute(consulta).mappings()}

        cns = {linha.id: f"{linha.numero_cn} — {linha.descricao}" for linha in conexao.execute(
            select(cn.id, cn.numero_cn, cn.descricao).where(cn.excluido_em.is_(None))
            .order_by(cn.id.desc()))}
        return {"clientes": cadastro(_CLIENTES), "terceiros": cadastro(_TERCEIROS), "cns": cns}


def resumir_custos(database_url: str | None = None) -> tuple[int | None, float, int]:
    """(ano mais recente, total desse ano, lançamentos a revisar) para a Central."""
    c = cnq_lancamentos.c
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        ano = conexao.execute(select(func.max(c.ano)).where(c.ativo.is_(True))).scalar()
        if ano is None:
            return None, 0.0, 0
        total = conexao.execute(
            select(func.sum(c.valor)).where(c.ativo.is_(True), c.ano == ano)).scalar_one()
        revisar = conexao.execute(
            select(func.count()).select_from(cnq_lancamentos)
            .where(c.ativo.is_(True), c.pendencia != "")).scalar_one()
    return int(ano), float(total), int(revisar)


def versao_custos(database_url: str | None = None) -> tuple:
    """Assinatura barata para os caches de tela: toda gravação é auditada."""
    entidades = (ENTIDADE_CUSTO, CADASTROS["clientes"].entidade, CADASTROS["terceiros"].entidade)
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        return tuple(conexao.execute(
            select(func.max(auditoria.c.id), func.count())
            .where(auditoria.c.entidade_tipo.in_(entidades))
        ).one())


__all__ = [
    "CONTA_PADRAO",
    "ENT_PADRAO",
    "ETAPAS_DPE",
    "MESES",
    "PERMISSAO_EDITAR",
    "PERMISSAO_VER",
    "SUB_CONTA_PADRAO",
    "TIPOS_CUSTO",
    "TIPO_CHARGEBACK",
    "TIPO_CONTENCAO",
    "TIPO_GARANTIA",
    "atualizar_lancamento",
    "cancelar_lancamento",
    "concluir_revisao",
    "converter_valor",
    "criar_lancamento",
    "desfazer_ultima_etapa",
    "encerrar_dpes",
    "inserir_lancamento_conexao",
    "listar_lancamentos",
    "normalizar_lancamento_conexao",
    "opcoes_lancamento",
    "reabrir_dpe",
    "registrar_etapa",
    "resumir_custos",
    "versao_custos",
]
