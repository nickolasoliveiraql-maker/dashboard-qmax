import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import inspect

from database import engine as engine_module
from database.engine import (
    DATABASE_URL_SECRET,
    DATABASE_URL_SECRET_ALTERNATIVO,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
    migracao,
    url_configurada,
)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = (
            "sqlite:///" + (Path(self.temp_dir.name) / "sgq.db").as_posix()
        )

    def tearDown(self):
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def test_alternative_database_url_name_is_accepted(self):
        # Isola o teste do .streamlit/secrets.toml real da máquina.
        with patch("database.engine.st.secrets", {}), patch.dict(
            os.environ,
            {
                DATABASE_URL_SECRET: "",
                DATABASE_URL_SECRET_ALTERNATIVO: "postgresql://u:p@host/db",
                REQUIRE_SHARED_DATABASE_SECRET: "true",
            },
        ):
            self.assertEqual(url_configurada(), "postgresql+psycopg://u:p@host/db")

    def test_schema_creates_all_module_tables_in_one_metadata(self):
        inicializar_esquema(self.database_url)
        tabelas = set(inspect(engine_para_url(self.database_url)).get_table_names())
        self.assertTrue(
            {
                "qmax_schema_migracoes",
                "cal_usuarios",
                "cn_registros",
                "qmax_historicos",
            }.issubset(tabelas)
        )
        # As tabelas de controle antigas não são mais criadas em bancos novos.
        self.assertNotIn("cn_migracoes", tabelas)
        self.assertNotIn("qmax_historicos_migracoes", tabelas)

    def test_registered_migration_runs_once_and_is_recorded(self):
        chamadas = []
        versao = "teste_engine_migracao_unica_v1"

        @migracao(ordem=999, versao=versao, descricao="Migração de teste")
        def _migracao_teste(conexao):
            chamadas.append(1)

        try:
            inicializar_esquema(self.database_url)
            # Novo processo simulado: limpa o cache e inicializa de novo.
            engine_module._inicializar_esquema_para_url.cache_clear()
            inicializar_esquema(self.database_url)
            with engine_para_url(self.database_url).connect() as conexao:
                registradas = set(
                    conexao.exec_driver_sql(
                        "SELECT versao FROM qmax_schema_migracoes"
                    ).scalars()
                )
        finally:
            engine_module._MIGRACOES.pop(versao, None)
            engine_module._inicializar_esquema_para_url.cache_clear()
        self.assertEqual(len(chamadas), 1)
        self.assertIn(versao, registradas)

    def test_legacy_history_migration_control_is_imported(self):
        engine = engine_para_url(self.database_url)
        with engine.begin() as conexao:
            conexao.exec_driver_sql(
                "CREATE TABLE qmax_historicos_migracoes ("
                "origem VARCHAR(100) PRIMARY KEY, migrado_em DATETIME NOT NULL)"
            )
            conexao.exec_driver_sql(
                "INSERT INTO qmax_historicos_migracoes VALUES "
                "('database.quality_sqlite.v1', '2026-01-01 00:00:00')"
            )
        inicializar_esquema(self.database_url)
        with engine.connect() as conexao:
            registradas = set(
                conexao.exec_driver_sql(
                    "SELECT versao FROM qmax_schema_migracoes"
                ).scalars()
            )
        self.assertIn("database.quality_sqlite.v1", registradas)


if __name__ == "__main__":
    unittest.main()
