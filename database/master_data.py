"""Cadastros mestres únicos do SGQ (tabelas ``md_*``).

Todos os módulos (CN, FTQ, Scrap, PPAP, Auditorias, Satisfação...) devem
referenciar clientes, projetos, famílias, part numbers, linhas, postos,
turnos e defeitos por ``id`` destas tabelas, nunca por texto livre.

Cada cadastro é descrito de forma declarativa (``Cadastro`` + ``Campo``) e
operado por um único conjunto de funções genéricas:

- ``listar_registros`` / ``obter_registro`` / ``opcoes_referencia``;
- ``criar_registro``;
- ``atualizar_registro`` (motivo obrigatório);
- ``desativar_registro`` / ``reativar_registro`` (motivo obrigatório).

Regras comuns (IATF 16949 §7.5.3):
- registros nunca são apagados: são desativados com motivo;
- o código é imutável após a criação (vai impresso em etiquetas/QR);
- códigos que diferem só por espaço/hífen/caixa são considerados iguais;
- referências só aceitam registros ativos;
- não se desativa um registro com dependentes ativos, nem se reativa um
  registro cujo "pai" está inativo;
- toda alteração vai para ``qmax_auditoria`` no módulo CADASTROS;
- campos sensíveis (custo padrão) ficam ocultos para quem não tem a
  permissão correspondente.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Iterable, Mapping
import unicodedata

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Table,
    Time,
    func,
    insert,
    inspect,
    or_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateTable

from core.auth import exigir_permissao, tem_permissao, validar_motivo
from core.text_utils import normalizar_codigo
from core.time_utils import agora_utc
from database.audit_store import MODULO_CADASTROS, registrar_alteracao_conexao
from database.engine import (
    colunas_da_tabela,
    inicializar_esquema,
    metadata,
    migracao,
    obter_engine,
)


PERMISSAO_VER = "cadastros.ver"
PERMISSAO_EDITAR = "cadastros.editar"
PERMISSAO_CUSTOS = "cadastros.custos.ver"

TIPO_DESATIVACAO = "DESATIVAÇÃO"
TIPO_REATIVACAO = "REATIVAÇÃO"

TAMANHO_CODIGO = 60
TAMANHO_DESCRICAO = 300
# Letras/números e separadores usuais de PN (ex.: 5G1.971.111.A, L01-P03) e
# parênteses (famílias como "INSTRUMENT PANEL (IP)").
# ":" fica de fora porque é o separador dos QR Codes (ex.: POSTO:L01-P03).
_PADRAO_CODIGO = re.compile(r"[A-Z0-9][A-Z0-9 ._/()-]*")

FASES_PROJETO = ("PROTÓTIPO", "PRÉ-SÉRIE", "SÉRIE", "REPOSIÇÃO")
TIPOS_POSTO = ("MONTAGEM", "TESTE ELÉTRICO", "MESA", "POKA-YOKE", "INSPEÇÃO")
CATEGORIAS_6M = (
    "MÃO DE OBRA",
    "MÁQUINA",
    "MATERIAL",
    "MÉTODO",
    "MEDIÇÃO",
    "MEIO AMBIENTE",
)
CRITICIDADES_DEFEITO = ("ALTA", "MÉDIA", "BAIXA")

# Colunas controladas pelo motor (não editáveis por ``atualizar_registro``).
COLUNAS_DE_CONTROLE = (
    "id",
    "codigo",
    "codigo_chave",
    "descricao",
    "ativo",
    "criado_em",
    "criado_por",
    "atualizado_em",
    "atualizado_por",
    "desativado_em",
    "desativado_por",
    "motivo_desativacao",
)


# ---------------------------------------------------------------------------
# Declaração
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Campo:
    """Campo específico de um cadastro (além de código e descrição)."""

    nome: str
    rotulo: str
    # texto | opcao | decimal | data | hora | booleano | referencia
    tipo: str
    obrigatorio: bool = False
    opcoes: tuple[str, ...] = ()
    referencia: str | None = None  # chave do cadastro referenciado
    minimo: Decimal | None = None
    maximo: Decimal | None = None
    tamanho_maximo: int = 200
    # Permissão necessária para ver/editar o campo (None = público).
    permissao: str | None = None
    # Incluído na busca (além de código e descrição).
    buscavel: bool = False


@dataclass(frozen=True)
class Cadastro:
    chave: str
    rotulo: str
    entidade: str  # entidade_tipo gravado na auditoria
    tabela: Table
    campos: tuple[Campo, ...] = ()
    rotulo_codigo: str = "Código"
    rotulo_descricao: str = "Descrição"

    def campo(self, nome: str) -> Campo:
        for campo in self.campos:
            if campo.nome == nome:
                return campo
        raise ValueError(f"Campo desconhecido em {self.rotulo}: {nome!r}.")


def _colunas_comuns() -> list[Column]:
    return [
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("codigo", String(TAMANHO_CODIGO), nullable=False),
        # Código sem espaços/hífens em maiúsculas: impede "L01-P01" e "L01 P01".
        Column("codigo_chave", String(TAMANHO_CODIGO), nullable=False, unique=True),
        Column("descricao", String(TAMANHO_DESCRICAO), nullable=False),
        Column("ativo", Boolean, nullable=False, default=True),
        Column("criado_em", DateTime(timezone=True), nullable=False),
        Column("criado_por", String(320), nullable=False),
        Column("atualizado_em", DateTime(timezone=True), nullable=False),
        Column("atualizado_por", String(320), nullable=False),
        Column("desativado_em", DateTime(timezone=True)),
        Column("desativado_por", String(320)),
        Column("motivo_desativacao", String(500)),
    ]


def _coluna_de(
    campo: Campo, tabelas: Mapping[str, Table], chave: str, nome_tabela: str
) -> Column:
    tipos = {
        "texto": String(campo.tamanho_maximo),
        "opcao": String(40),
        "decimal": Numeric(14, 4),
        "data": Date,
        "hora": Time,
        "booleano": Boolean,
    }
    if campo.tipo == "referencia":
        # Referência ao próprio cadastro (ex.: líder de um colaborador).
        alvo = (
            f"{nome_tabela}.id"
            if campo.referencia == chave
            else tabelas[campo.referencia].c.id
        )
        return Column(
            campo.nome,
            Integer,
            ForeignKey(alvo),
            nullable=not campo.obrigatorio,
            index=True,
        )
    if campo.tipo == "booleano":
        return Column(campo.nome, Boolean, nullable=False, default=False)
    return Column(campo.nome, tipos[campo.tipo], nullable=not campo.obrigatorio)


# Ordem importa: um cadastro só pode referenciar cadastros declarados antes.
_DECLARACOES: tuple[dict[str, Any], ...] = (
    dict(
        chave="clientes",
        rotulo="Clientes",
        entidade="CLIENTE",
        tabela="md_clientes",
        rotulo_descricao="Nome",
        campos=(
            # Preenche C.Custo e REF nos lançamentos de custo da não qualidade.
            Campo("centro_custo", "Centro de custo (não qualidade)", "texto",
                  tamanho_maximo=10),
        ),
    ),
    dict(
        # Empresas contratadas para contenção externa. "Autorizado" responde a
        # coluna "Contrato" da DPE; quem está fora da lista também pode ser
        # cadastrado, sem a marcação.
        chave="terceiros",
        rotulo="Terceiros (contenção)",
        entidade="TERCEIRO",
        tabela="md_terceiros",
        rotulo_descricao="Nome",
        campos=(
            Campo("autorizado", "Na lista autorizada (tem contrato)", "booleano"),
        ),
    ),
    dict(
        # "Família" da CN: agrupamento por veículo/programa (GM BSUV, GM PKP,
        # VW...). Não é 1:1 com Projetos (decisão do usuário, 2026-12-14).
        chave="programas",
        rotulo="Programas (família da CN)",
        entidade="PROGRAMA",
        tabela="md_programas",
        rotulo_descricao="Nome",
        campos=(
            Campo("cliente_id", "Cliente", "referencia", referencia="clientes"),
        ),
    ),
    dict(
        chave="projetos",
        rotulo="Projetos",
        entidade="PROJETO",
        tabela="md_projetos",
        campos=(
            Campo("cliente_id", "Cliente", "referencia", True, referencia="clientes"),
            Campo("fase", "Fase", "opcao", opcoes=FASES_PROJETO),
            Campo("data_sop", "Data de SOP", "data"),
        ),
    ),
    dict(
        chave="familias",
        rotulo="Famílias",
        entidade="FAMÍLIA",
        tabela="md_familias",
        campos=(),
    ),
    dict(
        chave="linhas",
        rotulo="Linhas",
        entidade="LINHA",
        tabela="md_linhas",
        campos=(
            Campo("area", "Área", "texto", tamanho_maximo=100),
            Campo(
                "meta_ftq", "Meta de FTQ (%)", "decimal",
                minimo=Decimal("0"), maximo=Decimal("100"),
            ),
            Campo("meta_ppm", "Meta de PPM", "decimal", minimo=Decimal("0")),
        ),
    ),
    dict(
        # Produto/chicote montado numa linha (ex.: BODY BSUV na GM GEM-20M).
        # É o que a CN escolhe; programa e linha vêm do produto.
        chave="produtos",
        rotulo="Produtos de linha",
        entidade="PRODUTO",
        tabela="md_produtos",
        rotulo_descricao="Nome do produto",
        campos=(
            Campo("programa_id", "Programa", "referencia", True, referencia="programas"),
            # Opcional: o produto "GERAL" afeta todas as linhas.
            Campo("linha_id", "Linha", "referencia", referencia="linhas"),
        ),
    ),
    dict(
        chave="part_numbers",
        rotulo="Part Numbers",
        entidade="PART NUMBER",
        tabela="md_part_numbers",
        rotulo_codigo="Part Number",
        campos=(
            Campo("projeto_id", "Projeto", "referencia", True, referencia="projetos"),
            Campo("familia_id", "Família", "referencia", True, referencia="familias"),
            Campo("linha_padrao_id", "Linha padrão", "referencia", referencia="linhas"),
            # Vários PNs do cliente para o mesmo PN Aptiv, separados por " / ".
            Campo("pn_cliente", "PN cliente", "texto", tamanho_maximo=300, buscavel=True),
            Campo("desenho_aptiv", "Desenho Aptiv", "texto", tamanho_maximo=60,
                  buscavel=True),
            Campo("desenho_cliente", "Desenho cliente", "texto", tamanho_maximo=60,
                  buscavel=True),
            # Revisão do desenho Aptiv vigente (último PPAP aprovado).
            Campo("revisao", "Revisão vigente", "texto", tamanho_maximo=20),
            Campo("peso_imds_g", "Peso IMDS (g)", "decimal", minimo=Decimal("0")),
            Campo(
                "custo_padrao", "Custo padrão (R$)", "decimal",
                minimo=Decimal("0"), permissao=PERMISSAO_CUSTOS,
            ),
        ),
    ),
    dict(
        chave="postos",
        rotulo="Postos",
        entidade="POSTO",
        tabela="md_postos",
        campos=(
            Campo("linha_id", "Linha", "referencia", True, referencia="linhas"),
            Campo("tipo", "Tipo de posto", "opcao", True, opcoes=TIPOS_POSTO),
        ),
    ),
    dict(
        chave="turnos",
        rotulo="Turnos",
        entidade="TURNO",
        tabela="md_turnos",
        campos=(
            Campo("hora_inicio", "Início", "hora", True),
            Campo("hora_fim", "Fim", "hora", True),
        ),
    ),
    dict(
        chave="defeitos",
        rotulo="Defeitos",
        entidade="DEFEITO",
        tabela="md_defeitos",
        campos=(
            Campo("categoria", "Categoria (6M)", "opcao", True, opcoes=CATEGORIAS_6M),
            Campo(
                "criticidade", "Criticidade", "opcao", True,
                opcoes=CRITICIDADES_DEFEITO,
            ),
            Campo("aplica_ftq", "Usado no FTQ", "booleano"),
            Campo("aplica_scrap", "Usado no Scrap", "booleano"),
            Campo("aplica_reclamacao", "Usado em Reclamações", "booleano"),
        ),
    ),
    dict(
        # Setor responsável por ações (Manufatura, Corte, Qualidade...).
        chave="setores",
        rotulo="Setores",
        entidade="SETOR",
        tabela="md_setores",
        rotulo_descricao="Nome",
        campos=(
            Campo("email_cobranca", "E-mail para cobrança", "texto",
                  tamanho_maximo=320),
        ),
    ),
    dict(
        # Lista de não conformidades observadas em campo (cartão Q-MAX).
        chave="nao_conformidades",
        rotulo="Não conformidades de campo",
        entidade="NÃO CONFORMIDADE",
        tabela="md_nao_conformidades",
        campos=(
            Campo("exige_descricao", "Exige descrição detalhada (ex.: Outro)",
                  "booleano"),
        ),
    ),
    dict(
        # Sincronizado com a exportação do RH (aba MO). Só os dados que os
        # indicadores usam (minimização de dados pessoais).
        chave="colaboradores",
        rotulo="Colaboradores",
        entidade="COLABORADOR",
        tabela="md_colaboradores",
        rotulo_codigo="Matrícula",
        rotulo_descricao="Nome",
        campos=(
            Campo("situacao", "Situação no RH", "texto", tamanho_maximo=80),
            Campo("turno", "Turno", "texto", tamanho_maximo=40),
            Campo("funcao", "Função", "texto", tamanho_maximo=120, buscavel=True),
            Campo("area", "Área / time", "texto", tamanho_maximo=120, buscavel=True),
            Campo("tipo_mao_obra", "Tipo de M.O", "texto", tamanho_maximo=30),
            Campo("lider_id", "Líder", "referencia", referencia="colaboradores"),
            Campo("supervisor_id", "Supervisor / gerente", "referencia",
                  referencia="colaboradores"),
            Campo("coordenador_id", "Coordenador", "referencia",
                  referencia="colaboradores"),
        ),
    ),
)


def _montar_cadastros() -> dict[str, Cadastro]:
    tabelas: dict[str, Table] = {}
    cadastros: dict[str, Cadastro] = {}
    for declaracao in _DECLARACOES:
        campos = declaracao["campos"]
        tabela = Table(
            declaracao["tabela"],
            metadata,
            *_colunas_comuns(),
            *(
                _coluna_de(campo, tabelas, declaracao["chave"], declaracao["tabela"])
                for campo in campos
            ),
        )
        tabelas[declaracao["chave"]] = tabela
        cadastros[declaracao["chave"]] = Cadastro(
            chave=declaracao["chave"],
            rotulo=declaracao["rotulo"],
            entidade=declaracao["entidade"],
            tabela=tabela,
            campos=campos,
            rotulo_codigo=declaracao.get("rotulo_codigo", "Código"),
            rotulo_descricao=declaracao.get("rotulo_descricao", "Descrição"),
        )
    return cadastros


CADASTROS: Mapping[str, Cadastro] = _montar_cadastros()


# ---------------------------------------------------------------------------
# Migrações
# ---------------------------------------------------------------------------


def _recriar_tabela_sqlite(conexao: Any, tabela: Table) -> None:
    """Recria a tabela no SQLite com a definição atual, preservando os dados.

    O SQLite não altera NOT NULL de uma coluna existente. A tabela nova é
    criada com nome temporário e renomeada no fim; a antiga não é renomeada,
    para que as referências (FK) de outras tabelas continuem apontando para
    o nome original.
    """
    temporaria = f"{tabela.name}__nova"
    ddl = str(CreateTable(tabela).compile(dialect=conexao.dialect))
    ddl = ddl.replace(f"TABLE {tabela.name} ", f"TABLE {temporaria} ", 1)
    conexao.exec_driver_sql(f"DROP TABLE IF EXISTS {temporaria}")
    conexao.exec_driver_sql(ddl)
    existentes = colunas_da_tabela(conexao, tabela.name)
    colunas = ", ".join(c.name for c in tabela.columns if c.name in existentes)
    conexao.exec_driver_sql(
        f"INSERT INTO {temporaria} ({colunas}) SELECT {colunas} FROM {tabela.name}"
    )
    conexao.exec_driver_sql(f"DROP TABLE {tabela.name}")
    conexao.exec_driver_sql(f"ALTER TABLE {temporaria} RENAME TO {tabela.name}")
    for indice in tabela.indexes:
        indice.create(conexao, checkfirst=True)


@migracao(
    ordem=50,
    versao="md_cadastros_v2",
    descricao="PN com PN cliente/desenhos/peso IMDS; revisão e fase opcionais",
)
def _migrar_cadastros_v2(conexao: Any) -> None:
    # Bancos novos já nascem com a definição atual (create_all); aqui só se
    # ajustam tabelas md_* criadas pela primeira versão.
    for cadastro in CADASTROS.values():
        tabela = cadastro.tabela
        detalhes = {c["name"]: c for c in inspect(conexao).get_columns(tabela.name)}
        faltando = [c for c in tabela.columns if c.name not in detalhes]
        relaxar = [
            c
            for c in tabela.columns
            if c.name in detalhes and c.nullable and not detalhes[c.name]["nullable"]
        ]
        if conexao.dialect.name == "sqlite":
            if faltando or relaxar:
                _recriar_tabela_sqlite(conexao, tabela)
            continue
        preparador = conexao.dialect.identifier_preparer
        nome_tabela = preparador.quote(tabela.name)
        for coluna in faltando:
            tipo = coluna.type.compile(dialect=conexao.dialect)
            conexao.exec_driver_sql(
                f"ALTER TABLE {nome_tabela} ADD COLUMN "
                f"{preparador.quote(coluna.name)} {tipo}"
            )
        for coluna in relaxar:
            conexao.exec_driver_sql(
                f"ALTER TABLE {nome_tabela} ALTER COLUMN "
                f"{preparador.quote(coluna.name)} DROP NOT NULL"
            )


@migracao(
    ordem=54,
    versao="md_cadastros_v3",
    descricao="Centro de custo no cadastro de clientes",
)
def _migrar_cadastros_v3(conexao: Any) -> None:
    _migrar_cadastros_v2(conexao)


def obter_cadastro(chave: str) -> Cadastro:
    try:
        return CADASTROS[chave]
    except KeyError as erro:
        raise ValueError(f"Cadastro desconhecido: {chave!r}.") from erro


def _dependentes(cadastro: Cadastro) -> list[tuple[Cadastro, Campo]]:
    """Campos de outros cadastros que apontam para ``cadastro``."""
    return [
        (outro, campo)
        for outro in CADASTROS.values()
        for campo in outro.campos
        if campo.tipo == "referencia" and campo.referencia == cadastro.chave
    ]


# ---------------------------------------------------------------------------
# Validação e conversão de valores
# ---------------------------------------------------------------------------


def normalizar_codigo_cadastro(codigo: Any) -> str:
    texto = " ".join(str(codigo or "").split()).upper()
    if not texto:
        raise ValueError("Informe o código.")
    if len(texto) > TAMANHO_CODIGO:
        raise ValueError(f"O código pode ter no máximo {TAMANHO_CODIGO} caracteres.")
    if not _PADRAO_CODIGO.fullmatch(texto):
        raise ValueError(
            "O código aceita apenas letras sem acento, números, espaço, "
            "parênteses e os separadores . _ / -"
        )
    return texto


def _validar_descricao(cadastro: Cadastro, valor: Any) -> str:
    texto = " ".join(str(valor or "").split())
    if not texto:
        raise ValueError(f"Informe {cadastro.rotulo_descricao.lower()}.")
    if len(texto) > TAMANHO_DESCRICAO:
        raise ValueError(
            f"{cadastro.rotulo_descricao} pode ter no máximo "
            f"{TAMANHO_DESCRICAO} caracteres."
        )
    return texto


def _vazio(valor: Any) -> bool:
    return valor is None or (isinstance(valor, str) and not valor.strip())


def _converter_decimal(campo: Campo, valor: Any) -> Decimal:
    if isinstance(valor, bool):
        raise ValueError(f"{campo.rotulo}: informe um número.")
    try:
        numero = Decimal(str(valor).strip().replace(",", "."))
    except InvalidOperation as erro:
        raise ValueError(f"{campo.rotulo}: informe um número.") from erro
    if not numero.is_finite():
        raise ValueError(f"{campo.rotulo}: informe um número.")
    if campo.minimo is not None and numero < campo.minimo:
        raise ValueError(f"{campo.rotulo} não pode ser menor que {campo.minimo}.")
    if campo.maximo is not None and numero > campo.maximo:
        raise ValueError(f"{campo.rotulo} não pode ser maior que {campo.maximo}.")
    return numero.quantize(Decimal("0.0001"))


def _converter_data(campo: Campo, valor: Any) -> date:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor).strip())
    except ValueError as erro:
        raise ValueError(f"{campo.rotulo}: use o formato AAAA-MM-DD.") from erro


def _converter_hora(campo: Campo, valor: Any) -> time:
    if isinstance(valor, time):
        return valor.replace(second=0, microsecond=0, tzinfo=None)
    try:
        return time.fromisoformat(str(valor).strip()).replace(second=0, microsecond=0)
    except ValueError as erro:
        raise ValueError(f"{campo.rotulo}: use o formato HH:MM.") from erro


def _converter_valor(conexao: Any, campo: Campo, valor: Any) -> Any:
    if campo.tipo == "booleano":
        if valor is None:
            return False
        if not isinstance(valor, bool):
            raise ValueError(f"{campo.rotulo}: informe Sim ou Não.")
        return valor
    if _vazio(valor):
        if campo.obrigatorio:
            raise ValueError(f"Informe {campo.rotulo.lower()}.")
        return None
    if campo.tipo == "texto":
        texto = " ".join(str(valor).split())
        if len(texto) > campo.tamanho_maximo:
            raise ValueError(
                f"{campo.rotulo} pode ter no máximo {campo.tamanho_maximo} caracteres."
            )
        return texto
    if campo.tipo == "opcao":
        texto = " ".join(str(valor).split()).upper()
        if texto not in campo.opcoes:
            raise ValueError(
                f"{campo.rotulo} inválido. Opções: {', '.join(campo.opcoes)}."
            )
        return texto
    if campo.tipo == "decimal":
        return _converter_decimal(campo, valor)
    if campo.tipo == "data":
        return _converter_data(campo, valor)
    if campo.tipo == "hora":
        return _converter_hora(campo, valor)
    if campo.tipo == "referencia":
        return _validar_referencia(conexao, campo, valor)
    raise ValueError(f"Tipo de campo não suportado: {campo.tipo!r}.")


def _validar_referencia(conexao: Any, campo: Campo, valor: Any) -> int:
    try:
        registro_id = int(valor)
    except (TypeError, ValueError) as erro:
        raise ValueError(f"{campo.rotulo}: seleção inválida.") from erro
    alvo = obter_cadastro(campo.referencia)
    linha = conexao.execute(
        select(alvo.tabela.c.ativo).where(alvo.tabela.c.id == registro_id)
    ).first()
    if linha is None:
        raise ValueError(f"{campo.rotulo}: registro não encontrado.")
    if not linha.ativo:
        raise ValueError(f"{campo.rotulo}: o registro selecionado está inativo.")
    return registro_id


def _validar_regras_do_registro(cadastro: Cadastro, valores: Mapping[str, Any]) -> None:
    if cadastro.chave == "turnos" and valores.get("hora_inicio") == valores.get(
        "hora_fim"
    ):
        raise ValueError("O início e o fim do turno não podem ser iguais.")


# ---------------------------------------------------------------------------
# Apresentação e auditoria
# ---------------------------------------------------------------------------


def _campo_visivel(campo: Campo, usuario: Mapping[str, Any]) -> bool:
    return campo.permissao is None or tem_permissao(usuario, campo.permissao)


def _exigir_campo_permitido(campo: Campo, usuario: Mapping[str, Any]) -> None:
    if not _campo_visivel(campo, usuario):
        raise PermissionError(
            f"Seu perfil não tem permissão para alterar {campo.rotulo.lower()}."
        )


def _codigo_referenciado(conexao: Any, campo: Campo, registro_id: Any) -> str:
    if registro_id is None:
        return ""
    alvo = obter_cadastro(campo.referencia)
    codigo = conexao.execute(
        select(alvo.tabela.c.codigo).where(alvo.tabela.c.id == registro_id)
    ).scalar_one_or_none()
    return codigo or f"#{registro_id}"


def _texto_auditoria(conexao: Any, campo: Campo | None, valor: Any) -> str:
    if valor is None:
        return ""
    if campo is not None and campo.tipo == "referencia":
        return _codigo_referenciado(conexao, campo, valor)
    if isinstance(valor, bool):
        return "Sim" if valor else "Não"
    if isinstance(valor, Decimal):
        return format(valor.normalize(), "f")
    if isinstance(valor, time):
        return valor.strftime("%H:%M")
    if isinstance(valor, date):
        return valor.isoformat()
    return str(valor)


def _auditar(
    conexao: Any,
    cadastro: Cadastro,
    usuario: str,
    codigo: str,
    campo: str,
    antigo: str,
    novo: str,
    tipo: str,
    motivo: str = "",
) -> None:
    registrar_alteracao_conexao(
        conexao,
        usuario=usuario,
        modulo=MODULO_CADASTROS,
        entidade_tipo=cadastro.entidade,
        entidade_id=codigo,
        campo=campo,
        valor_antigo=antigo,
        valor_novo=novo,
        tipo_alteracao=tipo,
        motivo=motivo,
    )


def _registro_publico(
    cadastro: Cadastro, linha: Mapping[str, Any], usuario: Mapping[str, Any]
) -> dict[str, Any]:
    registro = dict(linha)
    registro.pop("codigo_chave", None)
    for campo in cadastro.campos:
        if not _campo_visivel(campo, usuario):
            registro.pop(campo.nome, None)
    return registro


def _buscar_linha(conexao: Any, cadastro: Cadastro, registro_id: Any):
    linha = conexao.execute(
        select(cadastro.tabela).where(cadastro.tabela.c.id == int(registro_id))
    ).mappings().first()
    if linha is None:
        raise ValueError(f"Registro não encontrado em {cadastro.rotulo}.")
    return linha


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------


def listar_registros(
    chave: str,
    usuario: str,
    *,
    incluir_inativos: bool = False,
    busca: str = "",
    database_url: str | None = None,
) -> list[dict[str, Any]]:
    cadastro = obter_cadastro(chave)
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_VER)
        consulta = _consulta_listagem(cadastro, ator, incluir_inativos, busca)
        return [
            _registro_publico(cadastro, linha, ator)
            for linha in conexao.execute(consulta).mappings()
        ]


def _filtro_busca(cadastro: Cadastro, ator: Mapping[str, Any], busca: str):
    termo = " ".join(str(busca or "").split())
    if not termo:
        return None
    padrao = f"%{termo}%"
    tabela = cadastro.tabela
    colunas = [tabela.c.codigo, tabela.c.descricao] + [
        tabela.c[campo.nome]
        for campo in cadastro.campos
        if campo.buscavel and _campo_visivel(campo, ator)
    ]
    return or_(*(coluna.ilike(padrao) for coluna in colunas))


def _consulta_listagem(
    cadastro: Cadastro, ator: Mapping[str, Any], incluir_inativos: bool, busca: str
):
    tabela = cadastro.tabela
    consulta = select(tabela).order_by(tabela.c.codigo)
    if not incluir_inativos:
        consulta = consulta.where(tabela.c.ativo.is_(True))
    filtro = _filtro_busca(cadastro, ator, busca)
    if filtro is not None:
        consulta = consulta.where(filtro)
    return consulta


def contar_em_cadastros(
    usuario: str,
    busca: str,
    *,
    incluir_inativos: bool = False,
    database_url: str | None = None,
) -> dict[str, int]:
    """Quantos registros de cada cadastro correspondem à busca (só os > 0)."""
    inicializar_esquema(database_url)
    contagens: dict[str, int] = {}
    with obter_engine(database_url).connect() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_VER)
        for chave, cadastro in CADASTROS.items():
            filtro = _filtro_busca(cadastro, ator, busca)
            if filtro is None:
                return {}
            consulta = select(func.count()).select_from(cadastro.tabela).where(filtro)
            if not incluir_inativos:
                consulta = consulta.where(cadastro.tabela.c.ativo.is_(True))
            quantidade = int(conexao.execute(consulta).scalar_one())
            if quantidade:
                contagens[chave] = quantidade
    return contagens


def obter_registro(
    chave: str,
    registro_id: int,
    usuario: str,
    database_url: str | None = None,
) -> dict[str, Any]:
    cadastro = obter_cadastro(chave)
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_VER)
        return _registro_publico(
            cadastro, _buscar_linha(conexao, cadastro, registro_id), ator
        )


def opcoes_referencia(
    chave: str,
    usuario: str,
    *,
    incluir_inativos: bool = False,
    database_url: str | None = None,
) -> dict[int, str]:
    """``{id: "CÓDIGO — descrição"}`` para preencher listas de seleção."""
    return {
        registro["id"]: f"{registro['codigo']} — {registro['descricao']}"
        for registro in listar_registros(
            chave,
            usuario,
            incluir_inativos=incluir_inativos,
            database_url=database_url,
        )
    }


# ---------------------------------------------------------------------------
# Escrita
# ---------------------------------------------------------------------------


def _codigo_em_uso(conexao: Any, cadastro: Cadastro, codigo: str) -> bool:
    return (
        conexao.execute(
            select(cadastro.tabela.c.id).where(
                cadastro.tabela.c.codigo_chave == normalizar_codigo(codigo)
            )
        ).first()
        is not None
    )


def criar_registro(
    chave: str,
    dados: Mapping[str, Any],
    usuario: str,
    database_url: str | None = None,
) -> int:
    cadastro = obter_cadastro(chave)
    conhecidos = {"codigo", "descricao", *(campo.nome for campo in cadastro.campos)}
    desconhecidos = set(dados) - conhecidos
    if desconhecidos:
        raise ValueError(
            f"Campos desconhecidos em {cadastro.rotulo}: "
            f"{', '.join(sorted(desconhecidos))}."
        )
    codigo = normalizar_codigo_cadastro(dados.get("codigo"))
    descricao = _validar_descricao(cadastro, dados.get("descricao"))
    inicializar_esquema(database_url)
    try:
        with obter_engine(database_url).begin() as conexao:
            ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
            valores: dict[str, Any] = {}
            for campo in cadastro.campos:
                if campo.nome in dados and not _vazio(dados[campo.nome]):
                    _exigir_campo_permitido(campo, ator)
                padrao = False if campo.tipo == "booleano" else None
                valores[campo.nome] = _converter_valor(
                    conexao, campo, dados.get(campo.nome, padrao)
                )
            _validar_regras_do_registro(cadastro, valores)
            if _codigo_em_uso(conexao, cadastro, codigo):
                raise ValueError(
                    f"Já existe um registro com o código {codigo} em "
                    f"{cadastro.rotulo} (ativo ou inativo)."
                )
            agora = agora_utc()
            registro_id = conexao.execute(
                insert(cadastro.tabela).values(
                    codigo=codigo,
                    codigo_chave=normalizar_codigo(codigo),
                    descricao=descricao,
                    ativo=True,
                    criado_em=agora,
                    criado_por=ator["email"],
                    atualizado_em=agora,
                    atualizado_por=ator["email"],
                    **valores,
                )
            ).inserted_primary_key[0]
            _auditar(
                conexao, cadastro, ator["email"], codigo,
                cadastro.rotulo_descricao, "", descricao, "CRIAÇÃO",
            )
            for campo in cadastro.campos:
                texto = _texto_auditoria(conexao, campo, valores[campo.nome])
                if texto and not (campo.tipo == "booleano" and not valores[campo.nome]):
                    _auditar(
                        conexao, cadastro, ator["email"], codigo,
                        campo.rotulo, "", texto, "CRIAÇÃO",
                    )
    except IntegrityError as erro:
        # Corrida com outro usuário criando o mesmo código.
        raise ValueError(
            f"Já existe um registro com o código {codigo} em {cadastro.rotulo}."
        ) from erro
    return int(registro_id)


def atualizar_registro(
    chave: str,
    registro_id: int,
    alteracoes: Mapping[str, Any],
    usuario: str,
    *,
    motivo: str,
    database_url: str | None = None,
) -> int:
    """Atualiza descrição e campos específicos. Retorna quantos campos mudaram.

    Código e situação (ativo) não são alterados aqui.
    """
    cadastro = obter_cadastro(chave)
    if "codigo" in alteracoes:
        raise ValueError(
            "O código não pode ser alterado. Cadastre um novo registro e "
            "desative o antigo."
        )
    editaveis = {"descricao", *(campo.nome for campo in cadastro.campos)}
    invalidos = set(alteracoes) - editaveis
    if invalidos:
        raise ValueError(
            f"Campos não editáveis em {cadastro.rotulo}: "
            f"{', '.join(sorted(invalidos))}."
        )
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _buscar_linha(conexao, cadastro, registro_id)
        if not atual["ativo"]:
            raise ValueError("Reative o registro antes de editá-lo.")
        mudancas: dict[str, Any] = {}
        if "descricao" in alteracoes:
            descricao = _validar_descricao(cadastro, alteracoes["descricao"])
            if descricao != atual["descricao"]:
                mudancas["descricao"] = descricao
        for campo in cadastro.campos:
            if campo.nome not in alteracoes:
                continue
            _exigir_campo_permitido(campo, ator)
            antigo = atual[campo.nome]
            if (
                campo.tipo == "referencia"
                and alteracoes[campo.nome] is not None
                and str(alteracoes[campo.nome]).strip() == str(antigo)
            ):
                # Manter a referência atual é permitido mesmo se ela ficou inativa.
                continue
            novo = _converter_valor(conexao, campo, alteracoes[campo.nome])
            if campo.tipo == "decimal" and antigo is not None:
                antigo = Decimal(str(antigo)).quantize(Decimal("0.0001"))
            if novo != antigo:
                mudancas[campo.nome] = novo
        if not mudancas:
            return 0
        motivo = validar_motivo(motivo)
        _validar_regras_do_registro(cadastro, {**dict(atual), **mudancas})
        conexao.execute(
            update(cadastro.tabela)
            .where(cadastro.tabela.c.id == atual["id"])
            .values(
                **mudancas,
                atualizado_em=agora_utc(),
                atualizado_por=ator["email"],
            )
        )
        for nome, novo in mudancas.items():
            campo = None if nome == "descricao" else cadastro.campo(nome)
            _auditar(
                conexao,
                cadastro,
                ator["email"],
                atual["codigo"],
                cadastro.rotulo_descricao if campo is None else campo.rotulo,
                _texto_auditoria(conexao, campo, atual[nome]),
                _texto_auditoria(conexao, campo, novo),
                "EDIÇÃO",
                motivo,
            )
    return len(mudancas)


def _dependentes_ativos(conexao: Any, cadastro: Cadastro, registro_id: int) -> list[str]:
    encontrados = []
    for outro, campo in _dependentes(cadastro):
        quantidade = conexao.execute(
            select(func.count())
            .select_from(outro.tabela)
            .where(
                outro.tabela.c[campo.nome] == registro_id,
                outro.tabela.c.ativo.is_(True),
            )
        ).scalar_one()
        if quantidade:
            encontrados.append(f"{quantidade} em {outro.rotulo}")
    return encontrados


def _pais_inativos(conexao: Any, cadastro: Cadastro, linha: Mapping[str, Any]) -> list[str]:
    inativos = []
    for campo in cadastro.campos:
        if campo.tipo != "referencia" or linha[campo.nome] is None:
            continue
        alvo = obter_cadastro(campo.referencia)
        pai = conexao.execute(
            select(alvo.tabela.c.codigo, alvo.tabela.c.ativo).where(
                alvo.tabela.c.id == linha[campo.nome]
            )
        ).first()
        if pai is not None and not pai.ativo:
            inativos.append(f"{campo.rotulo} {pai.codigo}")
    return inativos


def desativar_registro(
    chave: str,
    registro_id: int,
    usuario: str,
    *,
    motivo: str,
    database_url: str | None = None,
) -> None:
    cadastro = obter_cadastro(chave)
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _buscar_linha(conexao, cadastro, registro_id)
        if not atual["ativo"]:
            raise ValueError("O registro já está inativo.")
        dependentes = _dependentes_ativos(conexao, cadastro, atual["id"])
        if dependentes:
            raise ValueError(
                f"Não é possível desativar {atual['codigo']}: há registros "
                f"ativos que dependem dele ({'; '.join(dependentes)}). "
                f"Desative-os primeiro."
            )
        agora = agora_utc()
        conexao.execute(
            update(cadastro.tabela)
            .where(cadastro.tabela.c.id == atual["id"])
            .values(
                ativo=False,
                desativado_em=agora,
                desativado_por=ator["email"],
                motivo_desativacao=motivo,
                atualizado_em=agora,
                atualizado_por=ator["email"],
            )
        )
        _auditar(
            conexao, cadastro, ator["email"], atual["codigo"],
            "Situação", "Ativo", "Inativo", TIPO_DESATIVACAO, motivo,
        )


def reativar_registro(
    chave: str,
    registro_id: int,
    usuario: str,
    *,
    motivo: str,
    database_url: str | None = None,
) -> None:
    cadastro = obter_cadastro(chave)
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _buscar_linha(conexao, cadastro, registro_id)
        if atual["ativo"]:
            raise ValueError("O registro já está ativo.")
        pais = _pais_inativos(conexao, cadastro, atual)
        if pais:
            raise ValueError(
                f"Não é possível reativar {atual['codigo']}: "
                f"{', '.join(pais)} está inativo. Reative-o primeiro."
            )
        conexao.execute(
            update(cadastro.tabela)
            .where(cadastro.tabela.c.id == atual["id"])
            .values(
                ativo=True,
                desativado_em=None,
                desativado_por=None,
                motivo_desativacao=None,
                atualizado_em=agora_utc(),
                atualizado_por=ator["email"],
            )
        )
        _auditar(
            conexao, cadastro, ator["email"], atual["codigo"],
            "Situação", "Inativo", "Ativo", TIPO_REATIVACAO, motivo,
        )


def cadastros_disponiveis() -> Iterable[Cadastro]:
    return CADASTROS.values()


# ---------------------------------------------------------------------------
# Primitivas por conexão (sem checagem de permissão: o chamador verifica).
# Usadas por outros módulos que gravam cadastros dentro da própria transação
# (ex.: catálogo de produtos da CN).
# ---------------------------------------------------------------------------


def codigo_a_partir_do_nome(nome: Any) -> str:
    """Código válido derivado de um nome livre (sem acentos, maiúsculo)."""
    texto = unicodedata.normalize("NFKD", str(nome or ""))
    texto = "".join(ch for ch in texto if not unicodedata.combining(ch)).upper()
    texto = re.sub(r"[^A-Z0-9 ._/()-]+", " ", texto)
    texto = " ".join(texto.split()).lstrip(" ._/()-")
    return normalizar_codigo_cadastro(texto[:TAMANHO_CODIGO].rstrip())


def codigo_livre_conexao(conexao: Any, chave: str, base: str) -> str:
    """``base`` ou ``base (2)``, ``base (3)``... — o primeiro ainda não usado."""
    cadastro = obter_cadastro(chave)
    candidato, numero = base, 1
    while _codigo_em_uso(conexao, cadastro, candidato):
        numero += 1
        sufixo = f" ({numero})"
        candidato = base[: TAMANHO_CODIGO - len(sufixo)] + sufixo
    return candidato


def inserir_registro_conexao(
    conexao: Any,
    chave: str,
    codigo: str,
    descricao: str,
    valores: Mapping[str, Any],
    usuario: str,
    *,
    motivo: str = "",
    tipo: str = "CRIAÇÃO",
) -> int:
    cadastro = obter_cadastro(chave)
    agora = agora_utc()
    registro_id = conexao.execute(
        insert(cadastro.tabela).values(
            codigo=codigo,
            codigo_chave=normalizar_codigo(codigo),
            descricao=descricao,
            ativo=True,
            criado_em=agora,
            criado_por=usuario,
            atualizado_em=agora,
            atualizado_por=usuario,
            **valores,
        )
    ).inserted_primary_key[0]
    _auditar(conexao, cadastro, usuario, codigo, cadastro.rotulo_descricao, "",
             descricao, tipo, motivo)
    for nome, valor in valores.items():
        campo = cadastro.campo(nome)
        texto = _texto_auditoria(conexao, campo, valor)
        if texto:
            _auditar(conexao, cadastro, usuario, codigo, campo.rotulo, "", texto, tipo, motivo)
    return int(registro_id)


def alterar_registro_conexao(
    conexao: Any,
    chave: str,
    registro_id: int,
    mudancas: Mapping[str, Any],
    usuario: str,
    *,
    motivo: str,
) -> None:
    cadastro = obter_cadastro(chave)
    atual = _buscar_linha(conexao, cadastro, registro_id)
    efetivas = {nome: valor for nome, valor in mudancas.items() if atual[nome] != valor}
    if not efetivas:
        return
    conexao.execute(
        update(cadastro.tabela)
        .where(cadastro.tabela.c.id == registro_id)
        .values(**efetivas, atualizado_em=agora_utc(), atualizado_por=usuario)
    )
    for nome, novo in efetivas.items():
        campo = None if nome == "descricao" else cadastro.campo(nome)
        _auditar(
            conexao, cadastro, usuario, atual["codigo"],
            cadastro.rotulo_descricao if campo is None else campo.rotulo,
            _texto_auditoria(conexao, campo, atual[nome]),
            _texto_auditoria(conexao, campo, novo),
            "EDIÇÃO", motivo,
        )


def alterar_situacao_conexao(
    conexao: Any,
    chave: str,
    registro_id: int,
    ativo: bool,
    usuario: str,
    *,
    motivo: str,
) -> None:
    cadastro = obter_cadastro(chave)
    atual = _buscar_linha(conexao, cadastro, registro_id)
    if bool(atual["ativo"]) == ativo:
        return
    agora = agora_utc()
    conexao.execute(
        update(cadastro.tabela)
        .where(cadastro.tabela.c.id == registro_id)
        .values(
            ativo=ativo,
            desativado_em=None if ativo else agora,
            desativado_por=None if ativo else usuario,
            motivo_desativacao=None if ativo else motivo,
            atualizado_em=agora,
            atualizado_por=usuario,
        )
    )
    _auditar(
        conexao, cadastro, usuario, atual["codigo"], "Situação",
        "Inativo" if ativo else "Ativo", "Ativo" if ativo else "Inativo",
        TIPO_REATIVACAO if ativo else TIPO_DESATIVACAO, motivo,
    )


__all__ = [
    "CADASTROS",
    "CATEGORIAS_6M",
    "COLUNAS_DE_CONTROLE",
    "CRITICIDADES_DEFEITO",
    "Cadastro",
    "Campo",
    "FASES_PROJETO",
    "PERMISSAO_CUSTOS",
    "PERMISSAO_EDITAR",
    "PERMISSAO_VER",
    "TIPOS_POSTO",
    "TIPO_DESATIVACAO",
    "TIPO_REATIVACAO",
    "alterar_registro_conexao",
    "alterar_situacao_conexao",
    "atualizar_registro",
    "cadastros_disponiveis",
    "codigo_a_partir_do_nome",
    "codigo_livre_conexao",
    "inserir_registro_conexao",
    "contar_em_cadastros",
    "criar_registro",
    "desativar_registro",
    "listar_registros",
    "normalizar_codigo_cadastro",
    "obter_cadastro",
    "obter_registro",
    "opcoes_referencia",
    "reativar_registro",
]
