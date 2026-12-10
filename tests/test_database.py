import inspect
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
from sqlalchemy import inspect as inspect_database
from unittest.mock import patch

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.connection import (
    _salvar_no_banco_compartilhado,
    carregar_dataframe,
    inicializar_banco,
    salvar_dataframe,
)
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
)


class DatabasePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = (
            "sqlite:///" + (Path(self.temp_dir.name) / "shared.db").as_posix()
        )
        # Nenhum teste deve ler o qualidade.db real da pasta do projeto.
        self.legado_patch = patch(
            "database.connection.CAMINHO_HISTORICO_LEGADO",
            Path(self.temp_dir.name) / "inexistente.db",
        )
        self.env_patch = patch.dict(
            os.environ,
            {
                DATABASE_URL_SECRET: self.database_url,
                REQUIRE_SHARED_DATABASE_SECRET: "false",
            },
        )
        self.legado_patch.start()
        self.env_patch.start()
        engine_para_url.cache_clear()
        inicializar_banco()
        provisionar_administrador("Admin", "admin@example.com", "SenhaSegura!123")

    def tearDown(self):
        self.env_patch.stop()
        self.legado_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def test_initializes_shared_history_table(self):
        tabelas = set(
            inspect_database(engine_para_url(self.database_url)).get_table_names()
        )
        self.assertIn("qmax_historicos", tabelas)
        # O modelo antigo (uma tabela SQLite por histórico) não é mais criado.
        self.assertFalse({"acoes_qualidade", "custos_qualidade"} & tabelas)

    def test_save_function_requires_the_uploading_user(self):
        self.assertEqual(
            list(inspect.signature(salvar_dataframe).parameters),
            ["tabela", "dataframe", "nome_arquivo", "usuario"],
        )

    def test_appends_rows_and_preserves_numeric_values(self):
        self.assertEqual(
            salvar_dataframe(
                "custos_qualidade",
                pd.DataFrame({"Projeto": ["A"], "Valor": [12.5]}),
                "custos.xlsx",
                "admin@example.com",
            ),
            1,
        )
        salvar_dataframe(
            "custos_qualidade",
            pd.DataFrame({"Projeto": ["B"], "Valor": [7.0]}),
            "custos-2.xlsx",
            "admin@example.com",
        )

        history = carregar_dataframe("custos_qualidade")
        self.assertEqual(history["Projeto"].tolist(), ["A", "B"])
        self.assertEqual(history["Valor"].tolist(), [12.5, 7.0])
        self.assertEqual(
            history["origem_arquivo"].tolist(),
            ["custos.xlsx", "custos-2.xlsx"],
        )

    def test_adds_new_columns_without_losing_existing_history(self):
        salvar_dataframe(
            "acoes_qualidade",
            pd.DataFrame({"Status": ["Aberto"]}),
            "acoes.xlsx",
            "admin@example.com",
        )
        salvar_dataframe(
            "acoes_qualidade",
            pd.DataFrame({"Status": ["Concluído"], "Mês": ["Outubro"]}),
            "acoes-outubro.xlsx",
            "admin@example.com",
        )

        history = carregar_dataframe("acoes_qualidade")
        self.assertEqual(history["Status"].tolist(), ["Aberto", "Concluído"])
        self.assertTrue(pd.isna(history.loc[0, "Mês"]))
        self.assertEqual(history.loc[1, "Mês"], "Outubro")

    def test_rejects_internal_column_names_and_unknown_tables(self):
        with self.assertRaisesRegex(ValueError, "reservados"):
            salvar_dataframe(
                "acoes_qualidade",
                pd.DataFrame({"__qmax_id": [1]}),
                "acoes.xlsx",
                "admin@example.com",
            )
        with self.assertRaisesRegex(ValueError, "inválida"):
            carregar_dataframe("usuarios")

    def test_shared_history_requires_permission_and_is_deduplicated(self):
        leitor = criar_usuario("Leitor", "leitor@example.com", "SenhaSegura!456")
        aprovar_solicitacao(leitor, "admin@example.com", "LEITOR")
        dados = pd.DataFrame({"Número da Ação": ["A-1"], "Status": ["Aberto"]})
        # Upload anônimo ou de LEITOR é recusado no servidor.
        for usuario in ("leitor@example.com", "anonimo@example.com"):
            with self.assertRaises(PermissionError):
                salvar_dataframe("acoes_qualidade", dados, "acoes.xlsx", usuario)
        self.assertEqual(
            salvar_dataframe("acoes_qualidade", dados, "acoes.xlsx", "admin@example.com"),
            1,
        )
        self.assertEqual(
            salvar_dataframe("acoes_qualidade", dados, "acoes.xlsx", "admin@example.com"),
            0,
        )
        with engine_para_url(self.database_url).connect() as conexao:
            autores = conexao.exec_driver_sql(
                "SELECT usuario FROM qmax_historicos"
            ).scalars().all()
        self.assertEqual(autores, ["admin@example.com"])

        dados_concorrentes = pd.DataFrame(
            {"Número da Ação": ["A-2"], "Status": ["Aberto"]}
        )
        with ThreadPoolExecutor(max_workers=8) as executor:
            resultados = list(
                executor.map(
                    lambda _: _salvar_no_banco_compartilhado(
                        "acoes_qualidade",
                        dados_concorrentes,
                        "acoes.xlsx",
                        "admin@example.com",
                    ),
                    range(8),
                )
            )
        self.assertEqual(sum(resultados), 1)
        historico = carregar_dataframe("acoes_qualidade")
        self.assertEqual(historico["Número da Ação"].tolist(), ["A-1", "A-2"])
        indices = {
            indice["name"]
            for indice in inspect_database(
                engine_para_url(self.database_url)
            ).get_indexes("qmax_historicos")
        }
        self.assertIn("ix_qmax_historicos_tabela_id", indices)


class LegacyHistoryMigrationTests(unittest.TestCase):
    def test_migrates_legacy_sqlite_history_into_shared_store_once(self):
        with tempfile.TemporaryDirectory() as pasta:
            legado = Path(pasta) / "quality-legacy.db"
            conexao_legado = sqlite3.connect(legado)
            try:
                conexao_legado.execute(
                    'CREATE TABLE acoes_qualidade ('
                    '"__qmax_id" INTEGER PRIMARY KEY, '
                    '"__qmax_data_upload" TEXT NOT NULL, '
                    '"__qmax_arquivo_origem" TEXT NOT NULL, '
                    '"Ação" TEXT, "Status" TEXT)'
                )
                conexao_legado.execute(
                    "INSERT INTO acoes_qualidade VALUES (?, ?, ?, ?, ?)",
                    (1, "2026-10-01T10:00:00+00:00", "legado.xlsx", "Q-1", "Aberto"),
                )
                conexao_legado.commit()
            finally:
                conexao_legado.close()
            database_url = (
                "sqlite:///" + (Path(pasta) / "shared-migrated.db").as_posix()
            )
            with patch.dict(
                os.environ,
                {
                    DATABASE_URL_SECRET: database_url,
                    REQUIRE_SHARED_DATABASE_SECRET: "false",
                },
            ), patch("database.connection.CAMINHO_HISTORICO_LEGADO", legado):
                engine_para_url.cache_clear()
                try:
                    inicializar_banco()
                    inicializar_banco()
                    historico = carregar_dataframe("acoes_qualidade")
                    self.assertEqual(historico["Ação"].tolist(), ["Q-1"])
                    self.assertEqual(historico["Status"].tolist(), ["Aberto"])
                    self.assertEqual(len(historico), 1)
                finally:
                    engine_para_url(database_url).dispose()
                    engine_para_url.cache_clear()


if __name__ == "__main__":
    unittest.main()
