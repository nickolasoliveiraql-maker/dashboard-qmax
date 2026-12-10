"""Leitura de bancos SQLite locais de versões antigas do SGQ.

É o único módulo que usa ``sqlite3`` diretamente: tudo aqui só **lê**
arquivos antigos (ou copia o arquivo inteiro) para que os dados sejam
migrados ao banco configurado. A gravação no banco do sistema é sempre feita
pelos módulos de dados, via SQLAlchemy.

Não importa módulos do projeto, para poder ser usado por ``database.engine``
sem ciclos de import.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any

import pandas as pd


logger = logging.getLogger(__name__)

# Banco local de calibração usado antes do banco compartilhado.
LEGACY_DATABASE_PATH = Path(__file__).resolve().parent / "calibracao.db"
# Histórico de Ações/Custos gravado em tabelas dinâmicas antes de qmax_historicos.
QUALIDADE_LEGADO_PATH = Path(__file__).resolve().parent / "qualidade.db"

COLUNAS_INTERNAS_QUALIDADE = frozenset(
    {"__qmax_id", "__qmax_data_upload", "__qmax_arquivo_origem"}
)


def _abrir_somente_leitura(caminho: Path) -> sqlite3.Connection:
    uri = f"{caminho.resolve().as_uri()}?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=30)


def migrar_banco_local(origem: Path, destino: Path) -> None:
    """Copia, uma única vez, o SQLite legado da pasta do projeto para LOCALAPPDATA."""
    if destino.exists() or not origem.exists() or origem.resolve() == destino.resolve():
        return
    destino.parent.mkdir(parents=True, exist_ok=True)
    arquivo_temporario = tempfile.NamedTemporaryFile(
        prefix="calibracao-",
        suffix=".db",
        dir=destino.parent,
        delete=False,
    )
    caminho_temporario = Path(arquivo_temporario.name)
    arquivo_temporario.close()
    banco_origem: sqlite3.Connection | None = None
    banco_destino: sqlite3.Connection | None = None
    try:
        banco_origem = sqlite3.connect(str(origem), timeout=30)
        banco_destino = sqlite3.connect(str(caminho_temporario), timeout=30)
        banco_origem.backup(banco_destino)
        banco_destino.close()
        banco_destino = None
        banco_origem.close()
        banco_origem = None
        os.replace(caminho_temporario, destino)
    except (OSError, sqlite3.Error) as erro:
        logger.exception(
            "Falha ao migrar o banco de calibração para o armazenamento local."
        )
        raise OSError(
            "Não foi possível copiar o banco de calibração da unidade de rede "
            "para o armazenamento local."
        ) from erro
    finally:
        if banco_destino is not None:
            banco_destino.close()
        if banco_origem is not None:
            banco_origem.close()
        caminho_temporario.unlink(missing_ok=True)
    logger.info("Banco de calibração migrado para armazenamento local: %s", destino)


def ler_administrador(caminho: str | Path, email: str) -> dict[str, Any] | None:
    """Lê (somente leitura) a conta ``email`` da tabela ``cal_usuarios``."""
    origem = Path(caminho).expanduser()
    if not origem.is_file():
        raise FileNotFoundError(f"Banco SQLite de origem não encontrado: {origem}")
    try:
        banco = _abrir_somente_leitura(origem)
    except sqlite3.Error as erro:
        raise OSError("Não foi possível abrir o banco SQLite de origem.") from erro
    try:
        banco.row_factory = sqlite3.Row
        tabela = banco.execute(
            "SELECT 1 FROM sqlite_master "
            "WHERE type = 'table' AND name = 'cal_usuarios'"
        ).fetchone()
        if tabela is None:
            raise ValueError(
                "O banco de origem não contém usuários da Gestão de Calibração."
            )
        linha = banco.execute(
            "SELECT nome, email, senha_hash, perfil, status, criado_em, "
            "aprovado_por, aprovado_em FROM cal_usuarios "
            "WHERE email = ? COLLATE NOCASE",
            (email,),
        ).fetchone()
    except sqlite3.Error as erro:
        logger.exception("Falha ao ler o administrador do banco SQLite de origem.")
        raise OSError("Não foi possível ler o banco SQLite de origem.") from erro
    finally:
        banco.close()
    return dict(linha) if linha is not None else None


def ler_historicos_qualidade(
    caminho: Path,
    tabelas: tuple[str, ...],
) -> dict[str, pd.DataFrame]:
    """Lê as tabelas de histórico antigas existentes em ``caminho``.

    Retorna ``{}`` se o arquivo não existe.
    """
    if not caminho.exists():
        return {}
    banco = _abrir_somente_leitura(caminho)
    try:
        existentes = {
            linha[0]
            for linha in banco.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        return {
            tabela: pd.read_sql_query(
                f'SELECT * FROM "{tabela}" ORDER BY "__qmax_id"',
                banco,
            )
            for tabela in tabelas
            if tabela in existentes
        }
    finally:
        banco.close()


__all__ = [
    "COLUNAS_INTERNAS_QUALIDADE",
    "LEGACY_DATABASE_PATH",
    "QUALIDADE_LEGADO_PATH",
    "ler_administrador",
    "ler_historicos_qualidade",
    "migrar_banco_local",
]
