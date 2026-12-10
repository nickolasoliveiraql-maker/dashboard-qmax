"""Histórico compartilhado dos uploads de Ações e Custos da Qualidade.

Cada upload é gravado como um registro JSON em ``qmax_historicos`` (com autor
e impressão digital para evitar duplicidade). Todo acesso ao banco é feito
via SQLAlchemy; a leitura de arquivos SQLite antigos fica em
``database.legado``.
"""

from datetime import date, datetime
import hashlib
import json
from pathlib import Path
from io import StringIO
from typing import Any

import pandas as pd
from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    insert,
    select,
)
from sqlalchemy.exc import IntegrityError

from core.auth import exigir_permissao
from database.engine import (
    colunas_da_tabela,
    inicializar_esquema,
    marcar_migracao_aplicada,
    metadata,
    migracao,
    migracao_aplicada,
)
from database.engine import obter_engine as _engine
from database.legado import (
    COLUNAS_INTERNAS_QUALIDADE,
    QUALIDADE_LEGADO_PATH,
    ler_historicos_qualidade,
)


# Arquivo SQLite antigo importado uma única vez (substituível em testes).
CAMINHO_HISTORICO_LEGADO: Path = QUALIDADE_LEGADO_PATH
TABLES = {
    "acoes_qualidade": "acoes_qualidade",
    "custos_qualidade": "custos_qualidade",
}
# Permissão exigida para gravar cada histórico.
PERMISSAO_POR_TABELA = {
    "acoes_qualidade": "acoes.importar",
    "custos_qualidade": "custos.importar",
}
_INTERNAL_COLUMNS = COLUNAS_INTERNAS_QUALIDADE
_VERSAO_MIGRACAO_HISTORICO_LEGADO = "database.quality_sqlite.v1"
historicos = Table(
    "qmax_historicos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tabela", String(50), nullable=False),
    Column("data_upload", DateTime(timezone=True), nullable=False),
    Column("arquivo_origem", Text, nullable=False),
    Column("conteudo_json", Text, nullable=False),
    Column("fingerprint", String(64), nullable=False),
    # Autor do upload; nulo apenas em registros anteriores ao login obrigatório.
    Column("usuario", String(320)),
    UniqueConstraint("tabela", "fingerprint", name="uq_qmax_historico_fingerprint"),
)
Index("ix_qmax_historicos_tabela_id", historicos.c.tabela, historicos.c.id)


@migracao(
    ordem=40,
    versao="qmax_historicos_usuario_v1",
    descricao="Registra o autor de cada upload de histórico",
)
def _migrar_usuario_historicos(conexao: Any) -> None:
    if "usuario" not in colunas_da_tabela(conexao, "qmax_historicos"):
        conexao.exec_driver_sql(
            "ALTER TABLE qmax_historicos ADD COLUMN usuario VARCHAR(320)"
        )


def _validar_tabela(tabela: str) -> str:
    try:
        return TABLES[tabela]
    except KeyError as erro:
        raise ValueError(f"Tabela de histórico inválida: {tabela!r}.") from erro


def inicializar_banco() -> None:
    inicializar_esquema()
    _migrar_historicos_sqlite_legados(_engine())


def _normalizar_valor_json(valor: Any) -> Any:
    if valor is None or valor is pd.NA or valor is pd.NaT:
        return None
    if hasattr(valor, "item"):
        valor = valor.item()
    if pd.isna(valor):
        return None
    if isinstance(valor, (pd.Timestamp, datetime, date)):
        return valor.isoformat()
    if isinstance(valor, (str, int, float, bool)):
        return valor
    return str(valor)


def _json_linhas(linhas: list[dict[str, Any]]) -> str:
    return json.dumps(
        linhas,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_normalizar_valor_json,
    )


def _fingerprint(tabela: str, linhas_json: str, sal: str = "") -> str:
    return hashlib.sha256(
        f"{tabela}\0{sal}\0{linhas_json}".encode("utf-8")
    ).hexdigest()


def _salvar_no_banco_compartilhado(
    tabela: str,
    dataframe: pd.DataFrame,
    nome_arquivo: str,
    usuario: str,
    sal_fingerprint: str = "",
) -> int:
    dataframe_para_salvar = dataframe.copy()
    dataframe_para_salvar.columns = [
        str(coluna) for coluna in dataframe_para_salvar.columns
    ]
    nomes_colunas = list(dataframe_para_salvar.columns)
    if len(nomes_colunas) != len(set(nomes_colunas)):
        raise ValueError("O arquivo possui nomes de colunas duplicados.")
    colunas_reservadas = _INTERNAL_COLUMNS.intersection(nomes_colunas)
    if colunas_reservadas:
        raise ValueError(
            "O arquivo utiliza nomes de coluna reservados pelo banco: "
            + ", ".join(sorted(colunas_reservadas))
        )
    dataframe_para_salvar["origem_arquivo"] = str(nome_arquivo)
    linhas = [
        {
            str(chave): _normalizar_valor_json(valor)
            for chave, valor in linha.items()
        }
        for linha in dataframe_para_salvar.to_dict(orient="records")
    ]
    conteudo_json = _json_linhas(linhas)
    fingerprint = _fingerprint(tabela, conteudo_json, sal_fingerprint)
    engine = _engine()
    try:
        with engine.begin() as conexao:
            actor = exigir_permissao(conexao, usuario, PERMISSAO_POR_TABELA[tabela])
            conexao.execute(
                insert(historicos).values(
                    tabela=tabela,
                    data_upload=datetime.now().astimezone(),
                    arquivo_origem=str(nome_arquivo),
                    conteudo_json=conteudo_json,
                    fingerprint=fingerprint,
                    usuario=actor["email"],
                )
            )
    except IntegrityError:
        with engine.connect() as conexao:
            existente = conexao.execute(
                select(historicos.c.id).where(
                    historicos.c.tabela == tabela,
                    historicos.c.fingerprint == fingerprint,
                )
            ).first()
        if existente is None:
            raise
        return 0
    return len(dataframe_para_salvar)


def _migrar_historicos_sqlite_legados(engine: Any) -> None:
    """Importa, uma única vez, o histórico gravado pelo SQLite antigo."""
    origem = _VERSAO_MIGRACAO_HISTORICO_LEGADO
    with engine.connect() as conexao:
        if migracao_aplicada(conexao, origem):
            return
    legados = ler_historicos_qualidade(
        CAMINHO_HISTORICO_LEGADO, tuple(TABLES.values())
    )
    with engine.begin() as conexao:
        for tabela, dataframe in legados.items():
            colunas_publicas = [
                coluna for coluna in dataframe.columns if coluna not in _INTERNAL_COLUMNS
            ]
            for _, linha in dataframe.iterrows():
                dados = {
                    coluna: _normalizar_valor_json(linha[coluna])
                    for coluna in colunas_publicas
                }
                conteudo_json = _json_linhas([dados])
                data_upload = pd.to_datetime(
                    linha.get("__qmax_data_upload"), errors="coerce"
                )
                conexao.execute(
                    insert(historicos).values(
                        tabela=tabela,
                        data_upload=data_upload.to_pydatetime()
                        if pd.notna(data_upload)
                        else datetime.now().astimezone(),
                        arquivo_origem=str(linha.get("__qmax_arquivo_origem", "")),
                        conteudo_json=conteudo_json,
                        fingerprint=_fingerprint(
                            tabela, conteudo_json, str(linha.get("__qmax_id", ""))
                        ),
                    )
                )
        marcar_migracao_aplicada(conexao, origem)


def salvar_dataframe(
    tabela: str,
    dataframe: pd.DataFrame,
    nome_arquivo: str,
    usuario: str,
) -> int:
    """Acrescenta um upload ao histórico compartilhado.

    Exige a permissão de importação da tabela (ADMIN/QUALIDADE) e grava o
    autor. Retorna o número de linhas gravadas (0 se o mesmo conteúdo já
    havia sido enviado).
    """
    tabela = _validar_tabela(tabela)
    if dataframe.empty:
        raise ValueError("Não há registros válidos para salvar no histórico.")
    inicializar_banco()
    return _salvar_no_banco_compartilhado(tabela, dataframe, nome_arquivo, usuario)


def carregar_dataframe(tabela: str) -> pd.DataFrame:
    tabela = _validar_tabela(tabela)
    inicializar_banco()
    with _engine().connect() as conexao:
        historicos_tabela = conexao.execute(
            select(historicos.c.conteudo_json)
            .where(historicos.c.tabela == tabela)
            .order_by(historicos.c.id)
        ).scalars()
        registros = [
            registro
            for conteudo in historicos_tabela
            for registro in json.loads(conteudo)
        ]
    if not registros:
        return pd.DataFrame()
    return pd.read_json(StringIO(_json_linhas(registros)), orient="records")
