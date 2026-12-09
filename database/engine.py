"""Ponto único de acesso ao banco de dados do SGQ.

Concentra:
- a resolução da URL do banco (secrets/variáveis de ambiente, com fallback
  SQLite local para desenvolvimento);
- o cache de engines SQLAlchemy;
- a ``metadata`` compartilhada por todos os módulos de dados;
- o registro de migrações versionadas (tabela ``qmax_schema_migracoes``).

Os módulos de dados (``calibration_store``, ``cn_store``, ``connection``)
declaram suas tabelas nesta ``metadata`` e registram suas migrações com
``@migracao(...)``. ``inicializar_esquema`` cria as tabelas e aplica as
migrações pendentes uma única vez por URL em cada processo.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import importlib
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Callable

from sqlalchemy import (
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    create_engine,
    insert,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

from core.time_utils import agora_utc


logger = logging.getLogger(__name__)

# Nome histórico do segredo mantido por compatibilidade com implantações
# existentes; QMAX_DATABASE_URL é aceito como alternativa mais neutra.
DATABASE_URL_SECRET = "QMAX_CALIBRACAO_DATABASE_URL"
DATABASE_URL_SECRET_ALTERNATIVO = "QMAX_DATABASE_URL"
REQUIRE_SHARED_DATABASE_SECRET = "QMAX_REQUIRE_SHARED_DATABASE"

LEGACY_DATABASE_PATH = Path(__file__).resolve().parent / "calibracao.db"
DATABASE_PATH = (
    Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share"))
    / "QMAX"
    / "calibracao.db"
)

# Módulos que declaram tabelas/migrações. A ordem define a ordem de import,
# mas a ordem de aplicação das migrações é dada pelo campo ``ordem``.
_MODULOS_DE_ESQUEMA = (
    "database.audit_store",
    "core.auth",
    "database.calibration_store",
    "database.cn_store",
    "database.connection",
)

metadata = MetaData()

schema_migracoes = Table(
    "qmax_schema_migracoes",
    metadata,
    Column("versao", String(100), primary_key=True),
    Column("aplicada_em", DateTime(timezone=True), nullable=False),
)


# ---------------------------------------------------------------------------
# URL e engine
# ---------------------------------------------------------------------------


def _ler_secrets(nome: str, padrao=None):
    try:
        return st.secrets.get(nome, padrao)
    except StreamlitSecretNotFoundError:
        return padrao


def _ler_url(nome: str) -> str | None:
    # Variável de ambiente vazia é tratada como ausente (comportamento histórico).
    return os.environ.get(nome) or _ler_secrets(nome)


def _ler_configuracao(nome: str, padrao=None):
    valor = os.environ.get(nome)
    if valor is not None:
        return valor
    return _ler_secrets(nome, padrao)


def _interpretar_booleano(valor, nome: str) -> bool:
    if isinstance(valor, bool):
        return valor
    texto = str(valor).strip().casefold()
    if texto in {"1", "true", "yes", "sim"}:
        return True
    if texto in {"0", "false", "no", "não", "nao", ""}:
        return False
    raise ValueError(f"{nome} deve ser true ou false.")


def url_configurada() -> str:
    url = _ler_url(DATABASE_URL_SECRET) or _ler_url(DATABASE_URL_SECRET_ALTERNATIVO)
    url = str(url).strip() if url else ""
    exigir_banco_compartilhado = _interpretar_booleano(
        _ler_configuracao(REQUIRE_SHARED_DATABASE_SECRET, False),
        REQUIRE_SHARED_DATABASE_SECRET,
    )
    if not url:
        if exigir_banco_compartilhado:
            raise RuntimeError(
                f"{DATABASE_URL_SECRET} não foi configurada. "
                f"Configure a conexão PostgreSQL persistente antes de iniciar o app."
            )
        migrar_banco_local(LEGACY_DATABASE_PATH, DATABASE_PATH)
        return f"sqlite:///{DATABASE_PATH.resolve().as_posix()}"
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    if exigir_banco_compartilhado and not url.startswith(
        ("postgresql://", "postgresql+psycopg://")
    ):
        raise ValueError(
            f"{REQUIRE_SHARED_DATABASE_SECRET} está ativo, mas "
            f"{DATABASE_URL_SECRET} não aponta para PostgreSQL."
        )
    return url


def migrar_banco_local(origem: Path, destino: Path) -> None:
    """Copia, uma única vez, o SQLite legado da pasta do projeto para LOCALAPPDATA.

    Mantido aqui porque faz parte da resolução da URL; será movido para
    ``database/legado.py`` na etapa de unificação da conexão.
    """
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


@lru_cache(maxsize=4)
def engine_para_url(url: str) -> Engine:
    if url.startswith("sqlite:///") and ":memory:" not in url:
        caminho = url[len("sqlite:///") :]
        Path(caminho).parent.mkdir(parents=True, exist_ok=True)
        return create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 30},
        )
    if url.endswith(":memory:"):
        return create_engine(
            url,
            connect_args={"check_same_thread": False},
        )
    return create_engine(url, pool_pre_ping=True)


def obter_engine(database_url: str | None = None) -> Engine:
    return engine_para_url(database_url or url_configurada())


# ---------------------------------------------------------------------------
# Migrações versionadas
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Migracao:
    ordem: int
    versao: str
    descricao: str
    aplicar: Callable[[Connection], None]


_MIGRACOES: dict[str, Migracao] = {}


def migracao(ordem: int, versao: str, descricao: str):
    """Registra uma migração. Deve ser idempotente quanto ao esquema.

    A função recebe uma ``Connection`` já dentro de transação; a versão só é
    marcada como aplicada se a função terminar sem erro.
    """

    def decorador(funcao: Callable[[Connection], None]):
        existente = _MIGRACOES.get(versao)
        if existente is not None and existente.aplicar is not funcao:
            raise RuntimeError(f"Migração duplicada: {versao}")
        _MIGRACOES[versao] = Migracao(ordem, versao, descricao, funcao)
        return funcao

    return decorador


def migracao_aplicada(conexao: Connection, versao: str) -> bool:
    return (
        conexao.execute(
            select(schema_migracoes.c.versao).where(
                schema_migracoes.c.versao == versao
            )
        ).first()
        is not None
    )


def marcar_migracao_aplicada(conexao: Connection, versao: str) -> None:
    conexao.execute(
        insert(schema_migracoes).values(versao=versao, aplicada_em=agora_utc())
    )


def colunas_da_tabela(conexao: Connection, tabela: str) -> set[str]:
    return {coluna["name"] for coluna in inspect(conexao).get_columns(tabela)}


def _importar_controle_legado(engine: Engine) -> None:
    """Copia para ``qmax_schema_migracoes`` as versões registradas nas tabelas
    de controle antigas (``cn_migracoes`` e ``qmax_historicos_migracoes``),
    para que migrações já aplicadas pelo código antigo não rodem de novo."""
    tabelas_legadas = {
        "cn_migracoes": "versao",
        "qmax_historicos_migracoes": "origem",
    }
    existentes = set(inspect(engine).get_table_names())
    with engine.begin() as conexao:
        ja_registradas = set(
            conexao.execute(select(schema_migracoes.c.versao)).scalars()
        )
        for tabela, coluna in tabelas_legadas.items():
            if tabela not in existentes:
                continue
            versoes = conexao.execute(
                text(f'SELECT "{coluna}" FROM "{tabela}"')
            ).scalars()
            for versao in versoes:
                if versao and versao not in ja_registradas:
                    marcar_migracao_aplicada(conexao, versao)
                    ja_registradas.add(versao)


def _aplicar_migracoes_pendentes(engine: Engine) -> None:
    for item in sorted(_MIGRACOES.values(), key=lambda m: (m.ordem, m.versao)):
        try:
            with engine.begin() as conexao:
                if migracao_aplicada(conexao, item.versao):
                    continue
                item.aplicar(conexao)
                marcar_migracao_aplicada(conexao, item.versao)
            logger.info("Migração aplicada: %s — %s", item.versao, item.descricao)
        except IntegrityError:
            # Outro processo aplicou a mesma versão em paralelo; a transação
            # desta tentativa foi desfeita por completo.
            logger.info("Migração %s já aplicada por outro processo.", item.versao)


def _carregar_modulos_de_esquema() -> None:
    for modulo in _MODULOS_DE_ESQUEMA:
        importlib.import_module(modulo)


@lru_cache(maxsize=8)
def _inicializar_esquema_para_url(database_url: str) -> None:
    _carregar_modulos_de_esquema()
    engine = engine_para_url(database_url)
    metadata.create_all(engine)
    _importar_controle_legado(engine)
    _aplicar_migracoes_pendentes(engine)


def inicializar_esquema(database_url: str | None = None) -> None:
    """Cria tabelas e aplica migrações pendentes (uma vez por URL/processo)."""
    _inicializar_esquema_para_url(database_url or url_configurada())


__all__ = [
    "DATABASE_PATH",
    "DATABASE_URL_SECRET",
    "DATABASE_URL_SECRET_ALTERNATIVO",
    "LEGACY_DATABASE_PATH",
    "REQUIRE_SHARED_DATABASE_SECRET",
    "Migracao",
    "agora_utc",
    "colunas_da_tabela",
    "engine_para_url",
    "inicializar_esquema",
    "marcar_migracao_aplicada",
    "metadata",
    "migracao",
    "migracao_aplicada",
    "migrar_banco_local",
    "obter_engine",
    "schema_migracoes",
    "url_configurada",
]
