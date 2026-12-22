from __future__ import annotations

from datetime import date, timedelta
from io import BytesIO
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import openpyxl
import pandas as pd
from sqlalchemy import inspect as inspect_database
from sqlalchemy import delete

from core.auth import (
    aprovar_solicitacao,
    autenticar_usuario,
    criar_usuario,
    listar_usuarios,
    migrar_administrador_sqlite,
    provisionar_administrador,
    recuperar_primeiro_administrador,
    redefinir_senha_administrador,
    usuarios,
)
from database.calibration_store import (
    carregar_auditoria_alteracoes,
    carregar_auditoria_eventos,
    carregar_analise_certificado,
    carregar_equipamentos,
    carregar_historico_equipamento,
    importar_equipamentos,
    inicializar_banco,
    listar_analises_certificados,
    registrar_evento,
    resumir_equipamentos,
    salvar_analise_certificado,
    exportar_dataframe_csv,
    exportar_dataframe_excel,
)
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url as _engine_para_url,
    metadata,
    url_configurada as _url_configurada,
)
from database.legado import migrar_banco_local as _migrar_banco_local
from core.time_utils import APPLICATION_TIMEZONE
from core.calibration_management import importar_planilha_cal


def dataframe_equipamentos(fabricante: str = "Acme") -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "Nº Equipamento": "E-10060",
                "Descrição": "Paquímetro",
                "Unidade": "mm",
                "Capacidade": "150",
                "Valor Divisão / Resolução": "0,01",
                "Faixa de Uso": "0 a 150",
                "Local de Uso": "Laboratório",
                "Próxima Calibração": pd.Timestamp(date.today() + timedelta(days=30)),
                "Status Calibração": "A VENCER",
                "Data Calibração": pd.Timestamp(date.today()),
                "Setor": "Qualidade",
                "Fabricante": fabricante,
                "Status Equipamento": "ATIVO",
                "FREQUENCIA_CALIBRACAO": "365",
                "Código Normalizado": "E10060",
            }
        ]
    )


class CalibrationStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        database_path = Path(self.temp_dir.name) / "calibracao.db"
        database_url = "sqlite:///" + database_path.as_posix()
        self.database_url = database_url
        self.env_patch = patch.dict(
            os.environ,
            {
                DATABASE_URL_SECRET: database_url,
                REQUIRE_SHARED_DATABASE_SECRET: "false",
            },
        )
        self.env_patch.start()
        inicializar_banco()
        provisionar_administrador(
            "Admin QMAX",
            "admin@example.com",
            "SenhaSegura!123",
        )

    def tearDown(self):
        self.env_patch.stop()
        _engine_para_url(self.database_url).dispose()
        _engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def test_required_shared_database_fails_without_connection_url(self):
        with patch("database.engine.st.secrets", {}):
            with patch.dict(
                os.environ,
                {
                    DATABASE_URL_SECRET: "",
                    REQUIRE_SHARED_DATABASE_SECRET: "true",
                },
            ):
                with self.assertRaisesRegex(RuntimeError, DATABASE_URL_SECRET):
                    _url_configurada()

    def test_calibration_schema_creates_query_indexes_idempotently(self):
        inicializar_banco()
        inspector = inspect_database(_engine_para_url(self.database_url))
        indices = {
            tabela: {indice["name"] for indice in inspector.get_indexes(tabela)}
            for tabela in (
                "cal_equipamentos",
                "cal_certificados",
                "qmax_auditoria",
            )
        }

        self.assertIn(
            "ix_cal_equipamentos_proxima_calibracao",
            indices["cal_equipamentos"],
        )
        self.assertIn(
            "ix_cal_certificados_criado_id",
            indices["cal_certificados"],
        )
        self.assertIn("ix_qmax_auditoria_data_id", indices["qmax_auditoria"])
        self.assertIn("ix_qmax_auditoria_entidade", indices["qmax_auditoria"])
        self.assertIn(
            "ix_qmax_auditoria_usuario_campo_data",
            indices["qmax_auditoria"],
        )
        tabelas = set(inspector.get_table_names())
        self.assertNotIn("auditoria_alteracoes", tabelas)
        self.assertNotIn("auditoria_eventos", tabelas)

    def test_exports_include_query_context_in_excel_and_csv(self):
        dataframe = pd.DataFrame([{"Equipamento": "E-1", "Status": "VENCIDO"}])
        contexto = {"Status": "VENCIDO", "Página": 2}

        arquivo_excel = openpyxl.load_workbook(
            BytesIO(exportar_dataframe_excel(dataframe, "Auditoria", contexto)),
            data_only=True,
        )
        self.assertEqual(arquivo_excel.sheetnames, ["Auditoria", "Contexto"])
        metadados = {
            linha[0]: linha[1]
            for linha in arquivo_excel["Contexto"].iter_rows(
                min_row=2,
                values_only=True,
            )
        }
        self.assertEqual(metadados["Registros exportados"], 1)
        self.assertEqual(metadados["Status"], "VENCIDO")
        self.assertEqual(metadados["Página"], "2")
        arquivo_excel.close()

        arquivo_csv = exportar_dataframe_csv(dataframe, contexto).decode("utf-8-sig")
        self.assertIn("# Status: VENCIDO", arquivo_csv)
        self.assertIn("# Página: 2", arquivo_csv)
        importado = pd.read_csv(
            BytesIO(exportar_dataframe_csv(dataframe, contexto)),
            comment="#",
        )
        self.assertEqual(importado.to_dict(orient="records"), dataframe.to_dict(orient="records"))

    def test_excel_export_normalizes_timezone_and_invalid_xml_characters(self):
        data_hora = pd.Timestamp("2026-10-30T14:55:25+00:00")
        dataframe = pd.DataFrame(
            {
                "Data/Hora": [data_hora],
                "Detalhe": ["texto\x01 válido"],
            }
        )

        arquivo = openpyxl.load_workbook(
            BytesIO(exportar_dataframe_excel(dataframe, "Auditoria CN")),
            data_only=True,
        )

        data_local = data_hora.tz_convert(
            APPLICATION_TIMEZONE
        ).tz_localize(None)
        self.assertEqual(arquivo["Auditoria CN"]["A2"].value, data_local)
        self.assertEqual(arquivo["Auditoria CN"]["B2"].value, "texto válido")
        arquivo.close()

    def test_required_shared_database_normalizes_postgres_url(self):
        url = "postgres://user:password@db.example.com:5432/qmax?sslmode=require"
        with patch.dict(
            os.environ,
            {
                DATABASE_URL_SECRET: url,
                REQUIRE_SHARED_DATABASE_SECRET: "true",
            },
        ):
            self.assertEqual(
                _url_configurada(),
                "postgresql+psycopg://user:password@db.example.com:5432/qmax?sslmode=require",
            )

    def test_required_shared_database_rejects_sqlite_url(self):
        with patch.dict(
            os.environ,
            {
                DATABASE_URL_SECRET: "sqlite:///local.db",
                REQUIRE_SHARED_DATABASE_SECRET: "true",
            },
        ):
            with self.assertRaisesRegex(ValueError, "não aponta para PostgreSQL"):
                _url_configurada()

    def test_invalid_shared_database_setting_is_rejected(self):
        with patch.dict(
            os.environ,
            {REQUIRE_SHARED_DATABASE_SECRET: "treu"},
        ):
            with self.assertRaisesRegex(ValueError, "deve ser true ou false"):
                _url_configurada()

    def test_equipment_summary_initializes_empty_database(self):
        with tempfile.TemporaryDirectory() as diretorio:
            database_url = "sqlite:///" + (
                Path(diretorio) / "resumo-vazio.db"
            ).as_posix()
            with patch.dict(os.environ, {DATABASE_URL_SECRET: database_url}):
                try:
                    self.assertEqual(resumir_equipamentos(), (0, 0))
                finally:
                    _engine_para_url(database_url).dispose()

    def test_database_schema_initialization_runs_once_per_database_url(self):
        database_url = "sqlite:///" + (
            Path(self.temp_dir.name) / "schema-cache.db"
        ).as_posix()
        with patch(
            "database.calibration_store.metadata.create_all",
            wraps=metadata.create_all,
        ) as criar_tabelas:
            inicializar_banco(database_url)
            inicializar_banco(database_url)

        self.assertEqual(criar_tabelas.call_count, 1)
        _engine_para_url(database_url).dispose()

    def test_registration_requires_admin_approval_and_hashes_password(self):
        solicitacao_id = criar_usuario(
            "Pessoa Qualidade",
            "PESSOA@example.com",
            "SenhaSegura!456",
        )
        self.assertIsNone(autenticar_usuario("pessoa@example.com", "SenhaSegura!456"))
        pendentes = listar_usuarios("admin@example.com", "PENDENTE")
        self.assertEqual(len(pendentes), 1)
        self.assertNotIn("senha_hash", pendentes.columns)

        admin = autenticar_usuario("admin@example.com", "SenhaSegura!123")
        self.assertIsNotNone(admin)
        aprovar_solicitacao(solicitacao_id, "admin@example.com", "QUALIDADE")

        pessoa = autenticar_usuario("pessoa@example.com", "SenhaSegura!456")
        self.assertEqual(pessoa["perfil"], "QUALIDADE")
        self.assertIsNone(autenticar_usuario("pessoa@example.com", "senha errada"))

        eventos = carregar_auditoria_eventos("admin@example.com")
        self.assertIn("Usuário aprovado", eventos["Tipo de Evento"].tolist())
        self.assertIn("Tentativa de login inválida", eventos["Tipo de Evento"].tolist())

    def test_database_reads_and_event_writes_enforce_user_profiles(self):
        solicitacao_id = criar_usuario(
            "Leitor",
            "leitor@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(solicitacao_id, "admin@example.com", "LEITOR")

        with self.assertRaises(PermissionError):
            listar_usuarios("leitor@example.com")
        with self.assertRaises(PermissionError):
            carregar_auditoria_eventos("leitor@example.com")
        with self.assertRaises(PermissionError):
            registrar_evento(
                "leitor@example.com",
                "Evento não autorizado",
                "Não deve ser persistido.",
            )
        with self.assertRaises(PermissionError):
            redefinir_senha_administrador(
                "admin@example.com",
                "OutraSenhaSegura!789",
                "leitor@example.com",
            )

        self.assertIsInstance(carregar_equipamentos("leitor@example.com"), pd.DataFrame)

    def test_recovers_pending_user_as_first_admin_when_no_active_admin_exists(self):
        with _engine_para_url(self.database_url).begin() as conexao:
            conexao.execute(
                delete(usuarios).where(usuarios.c.email == "admin@example.com")
            )
        criar_usuario(
            "Nickolas",
            "nickolas@example.com",
            "SenhaAntiga!123",
        )

        recuperar_primeiro_administrador(
            "Nickolas Oliveira",
            "nickolas@example.com",
            "NovaSenhaSegura!456",
        )

        admin = autenticar_usuario(
            "nickolas@example.com",
            "NovaSenhaSegura!456",
        )
        self.assertEqual(admin["perfil"], "ADMIN")
        self.assertEqual(admin["nome"], "Nickolas Oliveira")
        self.assertIsNone(
            autenticar_usuario("nickolas@example.com", "SenhaAntiga!123")
        )

    def test_first_admin_recovery_refuses_when_active_admin_exists(self):
        criar_usuario(
            "Conta Pendente",
            "pendente@example.com",
            "SenhaSegura!456",
        )

        with self.assertRaisesRegex(ValueError, "Já existe um administrador ativo"):
            recuperar_primeiro_administrador(
                "Conta Pendente",
                "pendente@example.com",
                "NovaSenhaSegura!456",
            )

        self.assertIsNone(
            autenticar_usuario("pendente@example.com", "NovaSenhaSegura!456")
        )

    def test_migrates_active_admin_from_sqlite_and_preserves_password(self):
        origem = Path(self.temp_dir.name) / "legado.db"
        origem_url = "sqlite:///" + origem.as_posix()
        destino = Path(self.temp_dir.name) / "destino.db"
        destino_url = "sqlite:///" + destino.as_posix()
        provisionar_administrador(
            "Admin Legado",
            "legado@example.com",
            "SenhaLegada!123",
            database_url=origem_url,
        )

        try:
            migrar_administrador_sqlite(
                origem,
                "LEGADO@example.com",
                database_url=destino_url,
            )
            with patch.dict(os.environ, {DATABASE_URL_SECRET: destino_url}):
                admin = autenticar_usuario(
                    "legado@example.com",
                    "SenhaLegada!123",
                )
            if admin is None:
                self.fail("A senha do administrador migrado não autenticou.")
            self.assertEqual(admin["perfil"], "ADMIN")
            self.assertEqual(admin["nome"], "Admin Legado")
        finally:
            _engine_para_url(origem_url).dispose()
            _engine_para_url(destino_url).dispose()

    def test_sqlite_admin_migration_refuses_to_replace_active_destination_admin(self):
        origem = Path(self.temp_dir.name) / "legado-com-admin.db"
        origem_url = "sqlite:///" + origem.as_posix()
        provisionar_administrador(
            "Outro Admin",
            "outro-admin@example.com",
            "SenhaLegada!123",
            database_url=origem_url,
        )

        try:
            with self.assertRaisesRegex(ValueError, "Já existe um administrador ativo"):
                migrar_administrador_sqlite(
                    origem,
                    "outro-admin@example.com",
                    database_url=self.database_url,
                )
            self.assertIsNotNone(
                autenticar_usuario("admin@example.com", "SenhaSegura!123")
            )
        finally:
            _engine_para_url(origem_url).dispose()

    def test_approval_and_account_creation_validate_permissions(self):
        request_id = criar_usuario("Visitante", "visitante@example.com", "SenhaSegura!456")
        with self.assertRaises(PermissionError):
            aprovar_solicitacao(request_id, "visitante@example.com", "LEITOR")
        with self.assertRaises(ValueError):
            criar_usuario("Pessoa", "pessoa@example.com", "curta")
        with self.assertRaisesRegex(ValueError, "72 bytes"):
            criar_usuario("Pessoa", "pessoa@example.com", "SenhaSegura!123" * 8)

    def test_initialization_migrates_existing_audit_table(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.db"
        legacy_url = "sqlite:///" + legacy_path.as_posix()
        connection = sqlite3.connect(legacy_path)
        connection.execute(
            """
            CREATE TABLE auditoria_alteracoes (
                id INTEGER PRIMARY KEY,
                data_hora TEXT NOT NULL,
                usuario TEXT NOT NULL,
                equipamento TEXT NOT NULL,
                campo TEXT NOT NULL,
                valor_antigo TEXT NOT NULL,
                valor_novo TEXT NOT NULL,
                tipo_alteracao TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO auditoria_alteracoes VALUES "
            "(1, '2025-03-01 10:00:00', 'antigo@example.com', 'E 10060', "
            "'Fabricante', 'Acme', 'Beta', 'IMPORTACAO')"
        )
        connection.commit()
        connection.close()
        inicializar_banco(legacy_url)
        from sqlalchemy import create_engine, inspect

        legacy_engine = create_engine(legacy_url)
        columns = {
            column["name"]
            for column in inspect(legacy_engine).get_columns(
                "auditoria_alteracoes"
            )
        }
        self.assertIn("codigo_normalizado", columns)
        with legacy_engine.connect() as conexao:
            # Só as linhas copiadas das tabelas antigas (origem preenchida);
            # o banco novo também registra a criação do catálogo da CN.
            copiadas = conexao.exec_driver_sql(
                "SELECT modulo, entidade_id, entidade_chave, campo, valor_antigo, "
                "valor_novo, origem FROM qmax_auditoria WHERE origem <> ''"
            ).fetchall()
        self.assertEqual(
            copiadas,
            [
                (
                    "CALIBRAÇÃO",
                    "E 10060",
                    "E10060",
                    "Fabricante",
                    "Acme",
                    "Beta",
                    "auditoria_alteracoes#1",
                )
            ],
        )
        legacy_engine.dispose()
        _engine_para_url(legacy_url).dispose()

    def test_local_database_migration_preserves_existing_data_and_is_one_time(self):
        legacy_path = Path(self.temp_dir.name) / "network" / "calibracao.db"
        local_path = Path(self.temp_dir.name) / "local" / "calibracao.db"
        legacy_path.parent.mkdir()
        connection = sqlite3.connect(legacy_path)
        try:
            connection.execute("CREATE TABLE migration_test (value TEXT)")
            connection.execute("INSERT INTO migration_test VALUES ('preserved')")
            connection.commit()
        finally:
            connection.close()

        _migrar_banco_local(legacy_path, local_path)
        _migrar_banco_local(legacy_path, local_path)

        connection = sqlite3.connect(local_path)
        try:
            self.assertEqual(
                connection.execute("SELECT value FROM migration_test").fetchone(),
                ("preserved",),
            )
        finally:
            connection.close()

    def test_admin_password_can_be_reset_and_new_password_authenticates(self):
        redefinir_senha_administrador(
            "admin@example.com",
            "NovaSenhaSegura!789",
            "admin@example.com",
        )

        self.assertIsNone(autenticar_usuario("admin@example.com", "SenhaSegura!123"))
        admin = autenticar_usuario("admin@example.com", "NovaSenhaSegura!789")
        self.assertEqual(admin["perfil"], "ADMIN")
        eventos = carregar_auditoria_eventos("admin@example.com")
        self.assertIn(
            "Senha de administrador redefinida",
            eventos["Tipo de Evento"].tolist(),
        )

    def test_import_upserts_equipment_and_logs_field_and_event_history(self):
        quality = criar_usuario(
            "Pessoa Qualidade",
            "qualidade@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(quality, "admin@example.com", "QUALIDADE")

        first = importar_equipamentos(
            dataframe_equipamentos(),
            "qualidade@example.com",
        )
        second = importar_equipamentos(
            dataframe_equipamentos("Fabricante Novo"),
            "qualidade@example.com",
        )
        self.assertEqual(first, {"novos": 1, "atualizados": 0, "inalterados": 0})
        self.assertEqual(second, {"novos": 0, "atualizados": 1, "inalterados": 0})

        equipamentos = carregar_equipamentos("admin@example.com")
        self.assertEqual(len(equipamentos), 1)
        self.assertEqual(equipamentos.iloc[0]["Fabricante"], "Fabricante Novo")
        self.assertEqual(equipamentos.iloc[0]["Código Normalizado"], "E10060")

        alteracoes = carregar_auditoria_alteracoes("admin@example.com")
        self.assertIn("Cadastro", alteracoes["Campo Alterado"].tolist())
        self.assertIn("Fabricante", alteracoes["Campo Alterado"].tolist())
        self.assertEqual(
            len(carregar_historico_equipamento("E 10060", "admin@example.com")),
            2,
        )
        registrar_evento(
            "qualidade@example.com",
            "Equipamento excluído",
            "Registro excluído por solicitação administrativa.",
            "E 10060",
        )
        historico = carregar_historico_equipamento("E 10060", "admin@example.com")
        self.assertEqual(len(historico), 3)
        self.assertIn("Equipamento excluído", historico["Campo"].tolist())
        eventos = carregar_auditoria_eventos("admin@example.com")
        self.assertIn("Equipamento cadastrado", eventos["Tipo de Evento"].tolist())
        self.assertEqual(
            eventos["Tipo de Evento"].tolist().count("Importação realizada"),
            2,
        )

    def test_equipment_audit_events_are_loaded_in_pages(self):
        existentes = len(carregar_auditoria_eventos("admin@example.com", 500))
        for indice in range(55):
            registrar_evento(
                "admin@example.com",
                "Evento de paginação",
                f"Registro {indice}",
            )

        primeira_pagina = carregar_auditoria_eventos("admin@example.com")
        segunda_pagina = carregar_auditoria_eventos("admin@example.com", 51, 50)

        self.assertEqual(len(primeira_pagina), 51)
        self.assertEqual(len(segunda_pagina), existentes + 5)
        self.assertNotEqual(
            primeira_pagina.iloc[49]["Descrição"],
            segunda_pagina.iloc[0]["Descrição"],
        )

    def test_equipment_audit_rejects_invalid_pagination(self):
        with self.assertRaisesRegex(ValueError, "limite da página"):
            carregar_auditoria_eventos("admin@example.com", 0)
        with self.assertRaisesRegex(ValueError, "deslocamento da página"):
            carregar_auditoria_eventos("admin@example.com", 10, -1)

    def test_equipment_summary_initializes_before_reading_existing_data(self):
        quality = criar_usuario(
            "Pessoa Qualidade",
            "qualidade@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(quality, "admin@example.com", "QUALIDADE")
        equipment = dataframe_equipamentos()
        equipment.loc[0, "Próxima Calibração"] = pd.Timestamp(
            date.today() - timedelta(days=1)
        )
        importar_equipamentos(equipment, "qualidade@example.com")

        self.assertEqual(resumir_equipamentos(), (1, 1))

    def test_import_rejects_duplicate_normalized_codes_and_readers(self):
        quality = criar_usuario(
            "Pessoa Qualidade",
            "qualidade@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(quality, "admin@example.com", "QUALIDADE")
        duplicados = pd.concat(
            [
                dataframe_equipamentos(),
                dataframe_equipamentos().assign(**{"Nº Equipamento": "E 10060"}),
            ],
            ignore_index=True,
        )
        with self.assertRaisesRegex(ValueError, "mais de uma linha"):
            importar_equipamentos(duplicados, "qualidade@example.com")

        leitor = criar_usuario(
            "Leitor",
            "leitor@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(leitor, "admin@example.com", "LEITOR")
        with self.assertRaises(PermissionError):
            importar_equipamentos(dataframe_equipamentos(), "leitor@example.com")

    def test_certificate_analysis_is_persisted_and_shared(self):
        pdf = b"%PDF-1.4 shared certificate"
        resultado = {
            "Arquivo": "certificado.pdf",
            "Resultado": "Conforme",
            "Equipamento": "E-10060",
            "Critério aplicado": "± 1%",
        }
        medicoes = pd.DataFrame(
            [{"Ponto": "1", "Erro": 0.1, "Resultado": "Conforme"}]
        )

        primeira_gravacao = salvar_analise_certificado(
            "certificado.pdf",
            pdf,
            resultado,
            medicoes,
            "admin@example.com",
        )
        segunda_gravacao = salvar_analise_certificado(
            "certificado.pdf",
            pdf,
            resultado,
            medicoes,
            "admin@example.com",
        )

        self.assertEqual(primeira_gravacao, segunda_gravacao)
        with ThreadPoolExecutor(max_workers=8) as executor:
            gravacoes_concorrentes = list(
                executor.map(
                    lambda _: salvar_analise_certificado(
                        "certificado.pdf",
                        pdf,
                        resultado,
                        medicoes,
                        "admin@example.com",
                    ),
                    range(8),
                )
            )
        self.assertEqual(set(gravacoes_concorrentes), {primeira_gravacao})
        historico = listar_analises_certificados("admin@example.com")
        self.assertEqual(len(historico), 1)
        self.assertEqual(historico["Analisado por"].tolist(), ["admin@example.com"])
        analise = carregar_analise_certificado(primeira_gravacao, "admin@example.com")
        self.assertEqual(analise["conteudo_pdf"], pdf)
        self.assertEqual(analise["resultado"]["Resultado"], "Conforme")
        self.assertEqual(analise["medicoes"]["Ponto"].tolist(), ["1"])

    def test_reader_can_view_but_not_analyze_certificates(self):
        leitor = criar_usuario("Leitor", "leitor@example.com", "SenhaSegura!456")
        aprovar_solicitacao(leitor, "admin@example.com", "LEITOR")
        pdf = b"%PDF-1.4 leitor"
        resultado = {"Arquivo": "c.pdf", "Resultado": "Conforme", "Critério aplicado": ""}

        with self.assertRaises(PermissionError):
            salvar_analise_certificado(
                "c.pdf", pdf, resultado, pd.DataFrame(), "leitor@example.com"
            )
        with self.assertRaises(PermissionError):
            salvar_analise_certificado(
                "c.pdf", pdf, resultado, pd.DataFrame(), "anonimo@example.com"
            )
        analise_id = salvar_analise_certificado(
            "c.pdf", pdf, resultado, pd.DataFrame(), "admin@example.com"
        )
        self.assertEqual(len(listar_analises_certificados("leitor@example.com")), 1)
        self.assertEqual(
            carregar_analise_certificado(analise_id, "leitor@example.com")["conteudo_pdf"],
            pdf,
        )
        with self.assertRaises(PermissionError):
            listar_analises_certificados("anonimo@example.com")

    def test_importar_planilha_cal_loads_workbook_and_persists_it(self):
        quality = criar_usuario(
            "Pessoa Qualidade",
            "qualidade@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(quality, "admin@example.com", "QUALIDADE")
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "CAL"
        sheet.append(
            [
                "Nº EQUIPAMENTO",
                "DESCRIÇÃO",
                "PRÓXIMA CALIBRAÇÃO",
                "STATUS CALIBRAÇÃO",
                "FABRICANTE",
                "SETOR",
            ]
        )
        sheet.append(
            [
                "E-20001",
                "Micrômetro",
                date.today() + timedelta(days=20),
                "FORMULA IGNORADA",
                "-",
                "Qualidade",
            ]
        )
        content = BytesIO()
        workbook.save(content)
        result = importar_planilha_cal(
            content.getvalue(),
            "qualidade@example.com",
        )
        self.assertEqual(result, {"novos": 1, "atualizados": 0, "inalterados": 0})
        persisted = carregar_equipamentos("admin@example.com")
        self.assertEqual(persisted.loc[0, "Nº Equipamento"], "E-20001")
        self.assertEqual(persisted.loc[0, "Status Calibração"], "A VENCER")
        self.assertEqual(persisted.loc[0, "Fabricante"], "Não Definido")

    def test_screens_render_every_section_and_cache_follows_writes(self):
        from streamlit.testing.v1 import AppTest

        from core.calibration_management import (
            SECAO_AUDITORIA,
            SECAO_CERTIFICADOS,
            SECAO_IMPORTAR,
            secoes_calibracao,
        )
        from database.calibration_store import versao_dados_calibracao

        antes = versao_dados_calibracao()
        importar_equipamentos(dataframe_equipamentos(), "admin@example.com")
        salvar_analise_certificado(
            "c.pdf", b"%PDF-1.4 tela",
            {"Arquivo": "c.pdf", "Resultado": "Reprovado — fora", "Critério aplicado": "x"},
            pd.DataFrame([{"Correção": 0.1}]), "admin@example.com",
        )
        self.assertNotEqual(versao_dados_calibracao(), antes)

        def tela(perfil):
            from core.calibration_management import render_gestao_calibracao

            render_gestao_calibracao({"email": "admin@example.com", "perfil": perfil})

        admin = {"email": "admin@example.com", "perfil": "ADMIN"}
        secoes = secoes_calibracao(admin)
        for gestao in (SECAO_IMPORTAR, SECAO_AUDITORIA, SECAO_CERTIFICADOS):
            self.assertIn(gestao, secoes)
        app = AppTest.from_function(tela, args=("ADMIN",), default_timeout=60)
        for secao in secoes:
            app.session_state["qmax_abas_calibracao"] = secao
            app.run()
            self.assertFalse(app.exception, f"{secao}: {app.exception}")
        # Certificados: selecionar a linha libera o download do PDF.
        app.session_state["qmax_abas_calibracao"] = SECAO_CERTIFICADOS
        app.run()
        self.assertIn("Reprovados", " ".join(m.value for m in app.markdown))

        # Análise de PDF dentro da aba: grava no histórico uma vez só.
        from core.calibration_management import (
            ABA_CERT_ANALISAR,
            ABA_CERT_CRITERIOS,
            _pdf_calibracao,
        )
        from core.pdf_batch import ArquivoCertificado

        app.session_state["qmax_abas_cal_certificados"] = ABA_CERT_CRITERIOS
        app.run()
        self.assertFalse(app.exception, app.exception)
        self.assertGreater(len(app.dataframe[0].value), 60)
        self.assertEqual(len(listar_analises_certificados("admin@example.com")), 1)
        pdf = ArquivoCertificado("novo.pdf", _pdf_calibracao(dataframe_equipamentos()))
        app.session_state["qmax_abas_cal_certificados"] = ABA_CERT_ANALISAR
        with patch("core.certificate_analysis.st.file_uploader", return_value=[pdf]):
            app.run()
            self.assertFalse(app.exception, app.exception)
            self.assertIn("Análise concluída", app.success[0].value)
            with patch("core.certificate_analysis.salvar_analise_certificado") as salvar:
                app.run()
                salvar.assert_not_called()
        self.assertEqual(len(listar_analises_certificados("admin@example.com")), 2)
        visao_leitor = AppTest.from_function(tela, args=("LEITOR",), default_timeout=60)
        visao_leitor.session_state["qmax_abas_calibracao"] = SECAO_CERTIFICADOS
        visao_leitor.session_state["qmax_abas_cal_certificados"] = ABA_CERT_ANALISAR
        visao_leitor.run()
        self.assertFalse(visao_leitor.exception, visao_leitor.exception)
        self.assertNotEqual(visao_leitor.session_state["qmax_abas_cal_certificados"],
                            ABA_CERT_ANALISAR)

        leitor = secoes_calibracao({"email": "x", "perfil": "LEITOR"})
        self.assertNotIn(SECAO_IMPORTAR, leitor)
        self.assertNotIn(SECAO_AUDITORIA, leitor)

    def _leitor(self):
        aprovar_solicitacao(criar_usuario("Leitor", "leitor@example.com", "SenhaSegura!456"),
                            "admin@example.com", "LEITOR")

    def test_native_equipment_register_and_edit(self):
        from database.calibration_store import (
            atualizar_equipamento,
            criar_equipamento,
            validade_por_tipo,
        )

        self._leitor()
        hoje = date.today()
        dados = {"numero_equipamento": " E-777/14 ", "descricao": "paquímetro",
                 "status_equipamento": "ATIVO", "frequencia_calibracao": 365,
                 "data_calibracao": hoje - timedelta(days=350), "setor": "QUALIDADE",
                 "fabricante": "-", "unidade": "mm"}
        with self.assertRaises(PermissionError):
            criar_equipamento(dados, "leitor@example.com")
        for errado, trecho in (({"numero_equipamento": " "}, "número"),
                               ({"descricao": ""}, "descrição"),
                               ({"status_equipamento": "QUEBRADO"}, "Status"),
                               ({"frequencia_calibracao": None}, "dias"),
                               ({"frequencia_calibracao": 0}, "entre 1"),
                               ({"data_calibracao": hoje + timedelta(days=1)}, "futura")):
            with self.subTest(trecho), self.assertRaisesRegex(ValueError, trecho):
                criar_equipamento({**dados, **errado}, "admin@example.com")
        self.assertEqual(criar_equipamento(dados, "admin@example.com"), "E-777/14")
        with self.assertRaisesRegex(ValueError, "já está cadastrado"):
            criar_equipamento({**dados, "numero_equipamento": "e-777/14"}, "admin@example.com")

        linha = carregar_equipamentos("leitor@example.com").iloc[0]
        self.assertEqual(linha["Descrição"], "PAQUÍMETRO")
        self.assertEqual(linha["Fabricante"], "Não Definido")
        self.assertEqual(linha["Próxima Calibração"].date(), hoje + timedelta(days=15))
        self.assertEqual(linha["Status Calibração"], "A VENCER")  # calculado, não digitado
        self.assertEqual(validade_por_tipo(carregar_equipamentos("admin@example.com")),
                         {"PAQUÍMETRO": 365})

        # Nova calibração: muda a data → próxima e status recalculados, com motivo.
        with self.assertRaisesRegex(ValueError, "motivo"):
            atualizar_equipamento("E777/14", {**dados, "data_calibracao": hoje},
                                  "admin@example.com", motivo="")
        mudou = atualizar_equipamento(
            "E777/14", {**dados, "numero_equipamento": "OUTRO", "data_calibracao": hoje},
            "admin@example.com", motivo="Calibrado no laboratório")
        self.assertEqual(mudou, 3)  # data, próxima e status (o número não muda)
        linha = carregar_equipamentos("admin@example.com").iloc[0]
        self.assertEqual(linha["Nº Equipamento"], "E-777/14")
        self.assertEqual(linha["Status Calibração"], "NO PRAZO")
        self.assertEqual(atualizar_equipamento("E777/14", {**dados, "data_calibracao": hoje},
                                               "admin@example.com", motivo="Sem mudança"), 0)
        historico = carregar_historico_equipamento("E-777/14", "admin@example.com")
        self.assertIn("Data Calibração", set(historico["Campo"]))
        from database.audit_store import auditoria
        from database.engine import obter_engine

        with obter_engine().connect() as conexao:
            motivos = set(conexao.execute(auditoria.select().with_only_columns(
                auditoria.c.motivo).where(auditoria.c.tipo_alteracao == "EDIÇÃO")).scalars())
        self.assertEqual(motivos, {"Calibrado no laboratório"})

    def test_equipment_form_on_screen(self):
        from streamlit.testing.v1 import AppTest

        from core.calibration_management import SECAO_EQUIPAMENTOS

        self._leitor()
        importar_equipamentos(dataframe_equipamentos(), "admin@example.com")

        def tela(email, perfil):
            from core.calibration_management import render_gestao_calibracao

            render_gestao_calibracao({"email": email, "perfil": perfil})

        app = AppTest.from_function(tela, args=("admin@example.com", "ADMIN"),
                                    default_timeout=60)
        app.session_state["qmax_abas_calibracao"] = SECAO_EQUIPAMENTOS
        app.run()
        self.assertFalse(app.exception, app.exception)
        app.text_input(key="cal_novo_numero").set_value("E-900")
        app.selectbox(key="cal_novo_desc").set_value("Paquímetro")
        app.date_input(key="cal_novo_data").set_value(date.today())
        next(b for b in app.button if b.label == "Cadastrar equipamento").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("E-900 cadastrado", app.success[0].value)
        novo = carregar_equipamentos("admin@example.com").set_index("Nº Equipamento")
        # validade vazia no formulário = a do mesmo tipo (E-10060: 30 dias)
        self.assertEqual(novo.loc["E-900", "FREQUENCIA_CALIBRACAO"], "30")
        self.assertIn("Editar equipamento", [e.label for e in app.expander])

        leitor = AppTest.from_function(tela, args=("leitor@example.com", "LEITOR"),
                                       default_timeout=60)
        leitor.session_state["qmax_abas_calibracao"] = SECAO_EQUIPAMENTOS
        leitor.run()
        self.assertFalse(leitor.exception, leitor.exception)
        rotulos = [e.label for e in leitor.expander]
        self.assertNotIn("Novo equipamento", rotulos)
        self.assertNotIn("Editar equipamento", rotulos)


if __name__ == "__main__":
    unittest.main()
