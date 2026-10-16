from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
import sqlite3
from typing import Any

import pandas as pd


DATABASE_PATH = Path(__file__).resolve().parent / "qualidade.db"
TABLES = {
    "acoes_qualidade": "acoes_qualidade",
    "custos_qualidade": "custos_qualidade",
}
_INTERNAL_COLUMNS = {
    "__qmax_id",
    "__qmax_data_upload",
    "__qmax_arquivo_origem",
}


def _identificador_sql(nome: str) -> str:
    return '"' + nome.replace('"', '""') + '"'


def _validar_tabela(tabela: str) -> str:
    try:
        return TABLES[tabela]
    except KeyError as erro:
        raise ValueError(f"Tabela de histórico inválida: {tabela!r}.") from erro


@contextmanager
def _conectar(caminho_banco: str | Path | None = None):
    caminho = Path(caminho_banco) if caminho_banco else DATABASE_PATH
    caminho.parent.mkdir(parents=True, exist_ok=True)
    conexao = sqlite3.connect(caminho, timeout=30)
    try:
        with conexao:
            yield conexao
    finally:
        conexao.close()


def inicializar_banco(caminho_banco: str | Path | None = None) -> None:
    with _conectar(caminho_banco) as conexao:
        for tabela in TABLES.values():
            conexao.execute(
                f"""
                CREATE TABLE IF NOT EXISTS "{tabela}" (
                    "__qmax_id" INTEGER PRIMARY KEY AUTOINCREMENT,
                    "__qmax_data_upload" TEXT NOT NULL,
                    "__qmax_arquivo_origem" TEXT NOT NULL
                )
                """
            )


def _tipo_sqlite(coluna: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(coluna.dtype) or pd.api.types.is_integer_dtype(
        coluna.dtype
    ):
        return "INTEGER"
    if pd.api.types.is_float_dtype(coluna.dtype):
        return "REAL"
    return "TEXT"


def _valor_sqlite(valor: Any) -> Any:
    if valor is None or valor is pd.NA or valor is pd.NaT:
        return None
    if hasattr(valor, "item"):
        valor = valor.item()
    if pd.isna(valor):
        return None
    if isinstance(valor, (pd.Timestamp, datetime, date)):
        return valor.isoformat()
    if isinstance(valor, (str, int, float, bytes)):
        return valor
    if isinstance(valor, bool):
        return int(valor)
    return str(valor)


def salvar_dataframe(
    tabela: str,
    dataframe: pd.DataFrame,
    nome_arquivo: str,
) -> int:
    tabela = _validar_tabela(tabela)
    if dataframe.empty:
        raise ValueError("Não há registros válidos para salvar no histórico.")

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
    dataframe_para_salvar["__qmax_data_upload"] = datetime.now().astimezone().isoformat(
        timespec="seconds"
    )
    dataframe_para_salvar["__qmax_arquivo_origem"] = str(nome_arquivo)

    inicializar_banco()
    with _conectar() as conexao:
        colunas_existentes = {
            linha[1]
            for linha in conexao.execute(
                f"PRAGMA table_info({_identificador_sql(tabela)})"
            )
        }
        for nome, serie in dataframe_para_salvar.items():
            if nome not in colunas_existentes:
                conexao.execute(
                    f"ALTER TABLE {_identificador_sql(tabela)} "
                    f"ADD COLUMN {_identificador_sql(nome)} {_tipo_sqlite(serie)}"
                )

        for coluna in dataframe_para_salvar.columns:
            dataframe_para_salvar[coluna] = dataframe_para_salvar[coluna].map(
                _valor_sqlite
            )
        dataframe_para_salvar.to_sql(
            tabela,
            conexao,
            if_exists="append",
            index=False,
        )
    return len(dataframe_para_salvar)


def carregar_dataframe(
    tabela: str,
    caminho_banco: str | Path | None = None,
) -> pd.DataFrame:
    tabela = _validar_tabela(tabela)
    inicializar_banco(caminho_banco)
    with _conectar(caminho_banco) as conexao:
        colunas = [
            linha[1]
            for linha in conexao.execute(
                f"PRAGMA table_info({_identificador_sql(tabela)})"
            )
            if linha[1] not in _INTERNAL_COLUMNS
        ]
        if not colunas:
            return pd.DataFrame()
        colunas_sql = ", ".join(_identificador_sql(coluna) for coluna in colunas)
        return pd.read_sql_query(
            f"SELECT {colunas_sql} FROM {_identificador_sql(tabela)} "
            f"ORDER BY {_identificador_sql('__qmax_id')}",
            conexao,
        )


inicializar_banco()
