import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import delete, select, update
from sqlalchemy.exc import DBAPIError

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.audit_queries import carregar_auditoria_geral
from database.audit_store import auditoria
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)


class AuditoriaUnicaTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = (
            "sqlite:///" + (Path(self.temp_dir.name) / "auditoria.db").as_posix()
        )
        self.env_patch = patch.dict(
            os.environ,
            {
                DATABASE_URL_SECRET: self.database_url,
                REQUIRE_SHARED_DATABASE_SECRET: "false",
            },
        )
        self.env_patch.start()
        self.urls = [self.database_url]
        inicializar_esquema()
        provisionar_administrador("Admin", "admin@example.com", "SenhaSegura!123")

    def tearDown(self):
        self.env_patch.stop()
        for url in self.urls:
            engine_para_url(url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def test_audit_rows_cannot_be_updated_or_deleted(self):
        engine = engine_para_url(self.database_url)
        with engine.connect() as conexao:
            total = conexao.execute(select(auditoria.c.id)).all()
        self.assertTrue(total)

        with self.assertRaisesRegex(DBAPIError, "somente inserção"):
            with engine.begin() as conexao:
                conexao.execute(update(auditoria).values(usuario="outro@example.com"))
        with self.assertRaisesRegex(DBAPIError, "somente inserção"):
            with engine.begin() as conexao:
                conexao.execute(delete(auditoria))

        with engine.connect() as conexao:
            self.assertEqual(conexao.execute(select(auditoria.c.id)).all(), total)
            # "sistema" = criação automática do catálogo da CN nos cadastros.
            self.assertEqual(
                set(conexao.execute(select(auditoria.c.usuario)).scalars()),
                {"admin@example.com", "sistema"},
            )

    def test_global_audit_requires_admin_and_filters_by_module(self):
        pessoa = criar_usuario("Qualidade", "qualidade@example.com", "SenhaSegura!456")
        aprovar_solicitacao(pessoa, "admin@example.com", "QUALIDADE")

        with self.assertRaises(PermissionError):
            carregar_auditoria_geral("qualidade@example.com")
        with self.assertRaisesRegex(ValueError, "Módulo"):
            carregar_auditoria_geral("admin@example.com", modulo="INEXISTENTE")

        geral = carregar_auditoria_geral("admin@example.com", limite=500)
        self.assertIn("Motivo", geral.columns)
        self.assertEqual(set(geral["Módulo"]), {"ACESSO", "CADASTROS"})
        self.assertEqual(
            set(carregar_auditoria_geral("admin@example.com", modulo="ACESSO")["Módulo"]),
            {"ACESSO"},
        )
        self.assertIn("Usuário aprovado", geral["Campo / Evento"].tolist())
        self.assertTrue(
            carregar_auditoria_geral("admin@example.com", modulo="CN").empty
        )
        por_registro = carregar_auditoria_geral(
            "admin@example.com", busca_entidade="qualidade@"
        )
        self.assertEqual(
            set(por_registro["Registro"]), {"qualidade@example.com"}
        )

    def test_legacy_tables_are_copied_once_with_module_and_origin(self):
        legado = Path(self.temp_dir.name) / "legado.db"
        url = "sqlite:///" + legado.as_posix()
        self.urls.append(url)
        conexao = sqlite3.connect(legado)
        conexao.executescript(
            """
            CREATE TABLE auditoria_eventos (
                id INTEGER PRIMARY KEY, data_hora DATETIME NOT NULL,
                usuario TEXT NOT NULL, tipo_evento TEXT NOT NULL,
                descricao TEXT NOT NULL, equipamento TEXT NOT NULL DEFAULT ''
            );
            INSERT INTO auditoria_eventos VALUES
                (1, '2025-01-02 08:00:00.000000', 'a@example.com',
                 'Tentativa de login inválida', 'Credenciais inválidas.', ''),
                (2, '2025-01-02 09:00:00.000000', 'a@example.com',
                 'Usuário aprovado', 'Usuário b aprovado.', ''),
                (3, '2025-01-02 10:00:00.000000', 'a@example.com',
                 'Equipamento excluído', 'Excluído.', 'E-1');
            CREATE TABLE cn_auditoria (
                id INTEGER PRIMARY KEY, data_hora DATETIME NOT NULL,
                usuario TEXT NOT NULL, numero_cn TEXT NOT NULL,
                campo TEXT NOT NULL, valor_antigo TEXT NOT NULL,
                valor_novo TEXT NOT NULL, tipo_alteracao TEXT NOT NULL,
                detalhe TEXT NOT NULL DEFAULT ''
            );
            INSERT INTO cn_auditoria VALUES
                (7, '2025-02-01 08:00:00.000000', 'q@example.com', 'CN-77',
                 'Importação da planilha', '', 'Criada', 'CRIAÇÃO', 'lote 1');
            """
        )
        conexao.commit()
        conexao.close()

        inicializar_esquema(url)

        with engine_para_url(url).connect() as conexao:
            linhas = conexao.execute(
                select(
                    auditoria.c.origem,
                    auditoria.c.modulo,
                    auditoria.c.entidade_id,
                    auditoria.c.campo,
                    auditoria.c.tipo_alteracao,
                    auditoria.c.detalhe,
                ).where(auditoria.c.origem != "").order_by(auditoria.c.id)
            ).all()
        self.assertEqual(
            [tuple(linha) for linha in linhas],
            [
                ("auditoria_eventos#1", "ACESSO", "", "Tentativa de login inválida",
                 "EVENTO", "Credenciais inválidas."),
                ("auditoria_eventos#2", "ACESSO", "", "Usuário aprovado",
                 "EVENTO", "Usuário b aprovado."),
                ("auditoria_eventos#3", "CALIBRAÇÃO", "E-1", "Equipamento excluído",
                 "EVENTO", "Excluído."),
                ("cn_auditoria#7", "CN", "CN-77", "Importação da planilha",
                 "CRIAÇÃO", "lote 1"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
