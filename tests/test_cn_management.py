from datetime import date, datetime, timedelta, timezone
from io import BytesIO
import json
import os
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
import pandas as pd
from sqlalchemy import func, inspect, insert, select
from streamlit.testing.v1 import AppTest

from core.gantt_visual import (
    carga_semanal,
    etapas_da_semana,
    figura_cn,
    figura_gantt,
    resumo_cns,
)
from core.cn_management import (
    _acoes_prioritarias,
    _contagens_status,
    _codigo_linha_para_familia,
    _dados_gantt_cns,
    _pendencias_cns,
    _formatar_identificador_cn,
    _formatar_data_hora_local,
    _garantir_responsavel_usuario,
    _indicadores_dashboard,
    _referencias_para_familia,
    analisar_planilha_cns,
)
from core.time_utils import converter_para_horario_local
from core.auth import (
    aprovar_solicitacao,
    autenticar_usuario,
    criar_usuario,
    provisionar_administrador,
)
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url as _engine_para_url,
)
from database.audit_store import auditoria
from database.cn_store import (
    ETAPAS_CN,
    FAMILIA_REFERENCIA_GLOBAL,
    administrar_responsavel,
    atualizar_etapa,
    carregar_auditoria,
    carregar_auditoria_administracao,
    baixar_backup_cns,
    cn_etapas,
    cn_notificacoes,
    cn_registros,
    carregar_cns,
    carregar_responsaveis,
    carregar_notificacoes,
    carregar_referencias_cns,
    carregar_todas_notificacoes_administracao,
    confirmar_recebimento,
    confirmar_recebimento_etapa,
    criar_cn,
    data_para_iso,
    arquivar_cn,
    arquivar_cns_importadas,
    arquivar_todas_cns,
    importar_cns,
    inicializar_banco,
    listar_cns_arquivadas,
    listar_cns_sem_cadastro,
    listar_backups_cns,
    listar_numeros_cns_importadas,
    listar_responsaveis_administracao,
    processar_escalonamentos,
    registrar_alerta_importacao,
    reimportar_base_cns,
    restaurar_cn,
    salvar_referencias_cns,
    salvar_responsavel,
    resumir_cns,
    sincronizar_status_cns,
    _notificar,
    _resolver_notificacoes,
)
from database import engine as engine_modulo
from database.engine import obter_engine as _engine
from database.engine import schema_migracoes


def criar_planilha_cns(valor_etapa: object = datetime(2026, 10, 18)) -> bytes:
    workbook = openpyxl.Workbook()
    controle = workbook.active
    controle.title = "CONTROLE DE CN'S 2026"
    controle.append([])
    controle.append(
        [
            "Contador",
            "Família",
            "Descrição",
            "Código da linha",
            "CN'S",
            "Resumo",
            *ETAPAS_CN,
            "Observações",
            "Status",
        ]
    )
    controle.append(
        [
            7,
            "Família A",
            "Descrição A",
            "Linha antiga",
            "CN-700",
            "Resumo da alteração",
            valor_etapa,
            "NA",
            " - ",
            "_",
            "?",
            "NULL",
            None,
            None,
            None,
            None,
            "Observação importada",
            "IMPLEMENTADO",
        ]
    )
    apoio = workbook.create_sheet("Planilha1")
    apoio.append(["Família A", None, "Descrição A", "Linha automática"])
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _com_codigo_de_linha(linhas):
    """Referências como passam a ser lidas: a linha vira o código do cadastro."""
    from database.master_data import codigo_a_partir_do_nome

    return [
        {**linha, "codigo_linha": codigo_a_partir_do_nome(linha["codigo_linha"])}
        for linha in linhas
    ]


def _tela_pendencias_e_notificacoes(usuario):
    from core.cn_management import _tela_minhas_pendencias, _tela_notificacoes
    from database.cn_store import carregar_cns

    _tela_minhas_pendencias(usuario, carregar_cns())
    _tela_notificacoes(usuario)


def _tela_gantt(dataframe):
    from core.cn_management import _render_gantt_anual

    _render_gantt_anual(dataframe)


def _tela_dashboard(dataframe):
    from core.cn_management import _gerar_dashboard

    _gerar_dashboard(dataframe)


class CNManagementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = (
            "sqlite:///" + (Path(self.temp_dir.name) / "cn.db").as_posix()
        )
        self.env_patch = patch.dict(
            os.environ,
            {
                DATABASE_URL_SECRET: self.database_url,
                REQUIRE_SHARED_DATABASE_SECRET: "false",
            },
        )
        self.env_patch.start()
        inicializar_banco(self.database_url)
        provisionar_administrador(
            "Admin CN",
            "admin@example.com",
            "SenhaSegura!123",
            self.database_url,
        )
        salvar_responsavel(
            "Admin CN",
            "admin@example.com",
            "Qualidade",
            "admin@example.com",
            self.database_url,
        )

    def tearDown(self) -> None:
        self.env_patch.stop()
        _engine_para_url(self.database_url).dispose()
        _engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def test_import_reads_reference_line_and_never_marks_plan_as_completion(self):
        registros, alertas = analisar_planilha_cns(criar_planilha_cns())
        self.assertEqual(alertas, [])
        self.assertEqual(len(registros), 1)
        self.assertEqual(registros[0]["numero_cn"], "7")
        self.assertEqual(registros[0]["codigo_cn"], "CN-700")
        self.assertEqual(registros[0]["codigo_linha"], "Linha automática")
        self.assertEqual(registros[0]["etapas"][ETAPAS_CN[0]], "2026-10-18")
        self.assertEqual(registros[0]["etapas"][ETAPAS_CN[1]], "NA")

        registros[0]["responsavel_email"] = "admin@example.com"
        resultado = importar_cns(registros, "admin@example.com", self.database_url)
        self.assertEqual(resultado, {"novas": 1, "atualizadas": 0, "restauradas": 0, "duplicadas": 0})
        cns = carregar_cns(self.database_url)
        self.assertEqual(cns.iloc[0]["status"], "ATRASADO")
        self.assertIsNone(cns.iloc[0]["etapas"][0]["data_conclusao"])
        self.assertEqual(cns.iloc[0]["etapas"][0]["status_calculado"], "ATRASADO")

    def test_cn_summary_initializes_empty_database(self):
        with tempfile.TemporaryDirectory() as diretorio:
            database_url = "sqlite:///" + (Path(diretorio) / "cn-summary.db").as_posix()
            try:
                self.assertEqual(resumir_cns(database_url), (0, 0))
            finally:
                _engine_para_url(database_url).dispose()

    def test_cn_loader_initializes_empty_database(self):
        with tempfile.TemporaryDirectory() as diretorio:
            database_url = "sqlite:///" + (Path(diretorio) / "cn-loader.db").as_posix()
            try:
                registros = carregar_cns(database_url)
                self.assertTrue(registros.empty)
                self.assertTrue(inspect(_engine(database_url)).has_table("cn_registros"))
            finally:
                _engine_para_url(database_url).dispose()

    def test_cn_schema_creates_indexes_for_list_and_history_queries(self):
        inicializar_banco(self.database_url)
        inspector = inspect(_engine(self.database_url))
        indices_registros = {
            indice["name"]
            for indice in inspector.get_indexes("cn_registros")
        }
        indices_etapas = {
            indice["name"]
            for indice in inspector.get_indexes("cn_etapas")
        }
        indices_auditoria = {
            indice["name"]
            for indice in inspector.get_indexes("qmax_auditoria")
        }
        indices_notificacoes = {
            indice["name"]
            for indice in inspector.get_indexes("cn_notificacoes")
        }

        self.assertIn("ix_cn_registros_status", indices_registros)
        self.assertIn("ix_cn_registros_familia", indices_registros)
        self.assertIn("ix_cn_etapas_responsavel_prazo", indices_etapas)
        self.assertIn("ix_qmax_auditoria_cn", indices_auditoria)
        self.assertIn("ix_cn_notificacoes_dest_data_id", indices_notificacoes)

    def test_approved_user_is_added_as_responsible_when_none_are_active(self):
        responsavel = carregar_responsaveis(self.database_url).iloc[0]
        administrar_responsavel(
            int(responsavel["id"]),
            responsavel["usuario"],
            responsavel["email"],
            responsavel["setor"],
            False,
            "admin@example.com",
            self.database_url,
            motivo="Ajuste de cadastro",
        )

        responsaveis = _garantir_responsavel_usuario(
            {
                "nome": "Admin CN",
                "email": "admin@example.com",
                "perfil": "ADMIN",
            },
            self.database_url,
        )

        self.assertEqual(responsaveis["email"].tolist(), ["admin@example.com"])
        self.assertEqual(responsaveis.iloc[0]["setor"], "Não informado")

    def test_active_cn_users_are_added_as_responsibles_and_pending_users_are_omitted(self):
        request_id = criar_usuario(
            "Giovana Oliveira",
            "giovana@example.com",
            "SenhaSegura!456",
        )
        usuario_sessao = {
            "nome": "Admin CN",
            "email": "admin@example.com",
            "perfil": "ADMIN",
        }

        responsaveis = _garantir_responsavel_usuario(
            usuario_sessao,
            self.database_url,
        )
        self.assertNotIn("giovana@example.com", responsaveis["email"].tolist())

        aprovar_solicitacao(request_id, "admin@example.com", "QUALIDADE")
        responsaveis = _garantir_responsavel_usuario(
            usuario_sessao,
            self.database_url,
        )

        giovana = responsaveis.loc[
            responsaveis["email"] == "giovana@example.com"
        ].iloc[0]
        self.assertEqual(giovana["usuario"], "Giovana Oliveira")
        self.assertEqual(giovana["setor"], "Não informado")

        administrar_responsavel(
            int(giovana["id"]),
            giovana["usuario"],
            giovana["email"],
            "Engenharia",
            True,
            "admin@example.com",
            self.database_url,
            motivo="Ajuste de cadastro",
        )
        responsaveis = _garantir_responsavel_usuario(
            usuario_sessao,
            self.database_url,
        )
        giovana = responsaveis.loc[
            responsaveis["email"] == "giovana@example.com"
        ]
        self.assertEqual(len(giovana), 1)
        self.assertEqual(giovana.iloc[0]["setor"], "Engenharia")

    def test_leitor_is_not_added_as_a_responsible_for_cn_registration(self):
        request_id = criar_usuario(
            "Leitor CN",
            "leitor@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(request_id, "admin@example.com", "LEITOR")

        responsaveis = _garantir_responsavel_usuario(
            {
                "nome": "Admin CN",
                "email": "admin@example.com",
                "perfil": "ADMIN",
            },
            self.database_url,
        )

        self.assertNotIn("leitor@example.com", responsaveis["email"].tolist())

    def test_import_matches_line_code_by_family_and_description(self):
        workbook = openpyxl.load_workbook(BytesIO(criar_planilha_cns()))
        workbook["CONTROLE DE CN'S 2026"]["B3"] = "Família B"
        workbook["Planilha1"].append(
            ["Família B", None, "Descrição A", "Linha B"]
        )
        buffer = BytesIO()
        workbook.save(buffer)
        workbook.close()

        registros, _ = analisar_planilha_cns(buffer.getvalue())

        self.assertEqual(registros[0]["codigo_linha"], "Linha B")

    def test_reference_lists_persist_for_family_description_and_line_code(self):
        referencias = {
            "linhas": [
                {
                    "familia": "Família A",
                    "descricao": "Descrição A",
                    "codigo_linha": "Linha automática",
                },
                {
                    "familia": "Família B",
                    "descricao": "Descrição B",
                    "codigo_linha": "Linha B",
                },
                {
                    "familia": float("nan"),
                    "descricao": float("nan"),
                    "codigo_linha": float("nan"),
                },
            ]
        }
        salvar_referencias_cns(
            referencias,
            "admin@example.com",
            self.database_url,
            motivo="Atualização das listas",
        )

        carregadas = carregar_referencias_cns(self.database_url)
        self.assertEqual(carregadas["familias"], ["Família A", "Família B"])
        self.assertEqual(
            carregadas["descricoes"],
            ["Descrição A", "Descrição B"],
        )
        # A linha passou a ser um registro do cadastro de Linhas: vale o código.
        self.assertEqual(
            carregadas["codigo_linha"]["descrição a"],
            "LINHA AUTOMATICA",
        )
        self.assertEqual(
            carregadas["linhas"], _com_codigo_de_linha(referencias["linhas"][:2])
        )

    def test_initial_master_catalog_is_seeded_once_with_family_description_and_line(self):
        referencias = carregar_referencias_cns(self.database_url)
        esperado = {
            ("GM BSUV", "BODY BSUV"): "GM GEM-20M",
            ("GM BSUV", "CONSOLE BSUV"): "GM GEM-80M",
            ("GM BSUV", "FOG LAMP BSUV"): "GM GEM-60M",
            ("GM BSUV", "FRONT BUMPER BSUV"): "GM GEM-90M",
            ("GM BSUV", "FRONT DOOR CO DRIVER BSUV"): "GM BSUV-PKP-70M",
            ("GM BSUV", "FRONT DOOR DRIVER BSUV"): "GM BSUV-PKP-74M",
            ("GM BSUV", "IP EXTENSION BSUV"): "GM GEM-42M",
            ("GM BSUV", "LIFT GATE JPR BSUV"): "GM GEM-43M",
            ("GM BSUV", "LIFT GATE WRG BSUV"): "GM GEM-41M",
            ("GM BSUV", "REAR BUMPER BSUV"): "GM GEM-91M",
            ("GM BSUV", "REAR DOOR LEFT BSUV"): "GM GEM-75M",
            ("GM BSUV", "REAR DOOR RIGHT BSUV"): "GM GEM-71M",
            ("GM BSUV", "ROOF BSUV"): "GM GEM-50M",
            ("GM BSUV", "SUN ROOF BSUV"): "GM GEM-50M",
            ("GM PKP", "BODY PKP"): "GM PKP-21M",
            ("GM PKP", "BODY REAR JPR PKP"): "GM PKP-110M",
            ("GM PKP", "BODY REAR WRG PKP"): "GM PKP-121M",
            ("GM PKP", "CARGO LAMP PKP"): "GM PKP-40M",
            ("GM PKP", "CONSOLE PKP"): "GM PKP-81M",
            ("GM PKP", "END GATE PKP"): "GM PKP-100M",
            ("GM PKP", "FOG LAMP PKP"): "GM PKP-60M",
            ("GM PKP", "FRONT BUMPER PKP"): "GM PKP-60/65M",
            ("GM PKP", "FRONT DOOR CO DRIVER PKP"): "GM BSUV-PKP-70M",
            ("GM PKP", "FRONT DOOR DRIVER PKP"): "GM BSUV-PKP-74M",
            ("GM PKP", "IP EXTENSION PKP"): "GM PKP-42M",
            ("GM PKP", "REAR BUMPER PKP"): "GM PKP-120M",
            ("GM PKP", "REAR DOOR LEFT PKP"): "GM PKP-73M",
            ("GM PKP", "REAR DOOR RIGHT PKP"): "GM PKP-72M",
            ("GM PKP", "REAR VIEW CAMERA PKP"): "GM PKP-40M",
            ("GM PKP", "ROOF PKP"): "GM PKP-51M",
            ("GM BSUV/PKP", "CONSOLE BSUV/PKP"): "GM BSUV/PKP-82M BC",
            ("GM BSUV/PKP", "ENGINE LINHA 1 - MM1"): "GM BSUV/PKP-34M",
            ("GM BSUV/PKP", "ENGINE LINHA 2 - MM1"): "GM BSUV/PKP-30/32M",
            ("GM BSUV/PKP", "ENGINE LINHA 3 - MM3"): "GM BSUV/PKP-31/33M",
            ("GM BSUV/PKP", "IP BSUV/PKP"): "GM GEM-12M BC",
            ("VW", "CABO MASSA"): "NF-91M/E",
            ("VW", "CABO BATERIA"): "FX-92M/E",
            ("VW", "AMAROK MIRGOR"): "AMK-80M BC/AMK-81M BC",
            ("VW", "YAPP"): "VW YAPP-15M",
            ("VW", "PRINCIPAL GP"): "VW GP -13M",
            ("VW", "PRINCIPAL KSK 246"): "VW 246 - 20M BC",
            ("GM BSUV/PKP", "ENGINE"): "GM BSUV/PKP-36M BC",
            ("GM PKP", "ENGINE MM3"): "GM PKP-35M",
            ("GM BSUV/PKP", "FRONT BUMPER PKP-BSUV"): "GM BSUV-PKP-60E",
            (FAMILIA_REFERENCIA_GLOBAL, "GERAL"): "afeta todas as familias",
        }
        self.assertEqual(
            {
                (linha["familia"], linha["descricao"]): linha["codigo_linha"]
                for linha in referencias["linhas"]
            },
            esperado,
        )
        referencias_gm = _referencias_para_familia(
            referencias["linhas"],
            "GM PKP",
        )
        self.assertIn(
            {
                "familia": FAMILIA_REFERENCIA_GLOBAL,
                "descricao": "GERAL",
                "codigo_linha": "afeta todas as familias",
            },
            referencias_gm,
        )
        self.assertIn(
            {
                "familia": "GM PKP",
                "descricao": "ENGINE MM3",
                "codigo_linha": "GM PKP-35M",
            },
            referencias_gm,
        )
        self.assertEqual(
            _codigo_linha_para_familia(referencias_gm, "GM PKP", "GERAL"),
            "afeta todas as familias",
        )

        linhas_antes = referencias["linhas"]
        inicializar_banco(self.database_url)
        self.assertEqual(
            carregar_referencias_cns(self.database_url)["linhas"],
            linhas_antes,
        )

    def test_quality_user_updates_master_data_shared_with_other_users(self):
        solicitacao_id = criar_usuario(
            "Pessoa Qualidade",
            "qualidade@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(
            solicitacao_id,
            "admin@example.com",
            "QUALIDADE",
        )
        referencias = {
            "linhas": [
                {
                    "familia": "Família Compartilhada",
                    "descricao": "Descrição Compartilhada",
                    "codigo_linha": "Linha Compartilhada",
                }
            ]
        }

        salvar_referencias_cns(
            referencias,
            "qualidade@example.com",
            self.database_url,
            motivo="Atualização das listas",
        )

        self.assertEqual(
            carregar_referencias_cns(self.database_url)["linhas"],
            _com_codigo_de_linha(referencias["linhas"]),
        )

    def test_approved_users_share_cn_data_after_database_reconnect(self):
        solicitacao_id = criar_usuario(
            "Nickolas",
            "nickolas@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(
            solicitacao_id,
            "admin@example.com",
            "QUALIDADE",
        )
        solicitacao_id = criar_usuario(
            "Giovana",
            "giovana@example.com",
            "SenhaSegura!789",
        )
        aprovar_solicitacao(
            solicitacao_id,
            "admin@example.com",
            "LEITOR",
        )

        etapas = {
            nome: {
                "data_planejada": "NA",
                "responsavel_email": "admin@example.com",
            }
            for nome in ETAPAS_CN
        }
        criar_cn(
            {
                "numero_cn": "CN-SHARED",
                "codigo_cn": "CODE-SHARED",
                "familia": "Família Compartilhada",
                "descricao": "Descrição Compartilhada",
                "codigo_linha": "Linha Compartilhada",
                "resumo_modificacao": "Criada por Nickolas",
                "observacao": "Dados globais da CN",
                "responsavel_email": "admin@example.com",
                "criticidade": "Alta",
            },
            etapas,
            "nickolas@example.com",
            self.database_url,
        )

        _engine_para_url(self.database_url).dispose()
        giovana = autenticar_usuario(
            "giovana@example.com",
            "SenhaSegura!789",
        )
        self.assertIsNotNone(giovana)
        cns = carregar_cns(self.database_url)
        cn = cns.loc[cns["numero_cn"] == "CN-SHARED"].iloc[0]

        self.assertEqual(cn["resumo_modificacao"], "Criada por Nickolas")
        self.assertEqual(cn["observacao"], "Dados globais da CN")
        self.assertEqual(len(cn["etapas"]), len(ETAPAS_CN))
        self.assertEqual(cn["etapas"][0]["etapa"], ETAPAS_CN[0])

    def test_multiple_dates_raise_auditable_import_warning(self):
        registros, alertas = analisar_planilha_cns(
            criar_planilha_cns("10/10/2026\n15/10/2026")
        )
        self.assertEqual(len(registros), 1)
        self.assertEqual(registros[0]["etapas"][ETAPAS_CN[0]], "NA")
        self.assertEqual(len(alertas), 1)
        self.assertEqual(alertas[0]["coluna"], "G")
        self.assertEqual(alertas[0]["linha"], 3)
        registrar_alerta_importacao(
            "admin@example.com",
            "7",
            "G",
            3,
            alertas[0]["detalhe"],
            self.database_url,
        )
        auditoria = carregar_auditoria(
            self.database_url,
            usuario="admin@example.com",
        )
        self.assertEqual(auditoria.iloc[0]["CN"], "7")
        self.assertEqual(auditoria.iloc[0]["Campo"], "G")
        self.assertEqual(auditoria.iloc[0]["Tipo Alteração"], "ALERTA DE IMPORTAÇÃO")

    def test_create_cn_starts_with_pending_confirmation_and_notification(self):
        etapas = {
            nome: {
                "data_planejada": (
                    date.today() + timedelta(days=5) if nome == ETAPAS_CN[0] else "NA"
                ),
                "responsavel_email": "admin@example.com",
            }
            for nome in ETAPAS_CN
        }
        cn_id = criar_cn(
            {
                "numero_cn": "CN-001",
                "codigo_cn": "CODE-001",
                "familia": "Família A",
                "descricao": "Descrição A",
                "codigo_linha": "Linha A",
                "resumo_modificacao": "Mudança de teste",
                "observacao": "",
                "responsavel_email": "admin@example.com",
                "criticidade": "Alta",
            },
            etapas,
            "admin@example.com",
            self.database_url,
        )
        cn = carregar_cns(self.database_url).iloc[0]
        self.assertEqual(int(cn["id"]), cn_id)
        self.assertEqual(cn["status"], "PROGRAMADO")
        self.assertEqual(cn["status_confirmacao"], "PENDENTE")
        self.assertEqual(
            carregar_notificacoes(
                "admin@example.com",
                self.database_url,
                usuario="admin@example.com",
            ).iloc[0]["Tipo"],
            "CN Criada",
        )

    def test_existing_cn_database_migrates_stage_receipt_columns(self):
        # Banco criado por uma versão antiga: cn_etapas sem as colunas de
        # recebimento e sem registro de migrações versionadas.
        legado_url = (
            "sqlite:///" + (Path(self.temp_dir.name) / "cn-legado.db").as_posix()
        )
        engine = _engine_para_url(legado_url)
        try:
            with engine.begin() as conexao:
                conexao.exec_driver_sql(
                    "CREATE TABLE cn_etapas ("
                    "id INTEGER PRIMARY KEY, cn_id INTEGER NOT NULL, "
                    "etapa VARCHAR(100) NOT NULL, "
                    "data_planejada VARCHAR(30) NOT NULL DEFAULT 'NA', "
                    "data_conclusao VARCHAR(30), "
                    "responsavel_email VARCHAR(320) NOT NULL)"
                )
                conexao.exec_driver_sql(
                    "CREATE TABLE cn_migracoes ("
                    "versao VARCHAR(100) PRIMARY KEY, aplicada_em DATETIME NOT NULL)"
                )
                conexao.exec_driver_sql(
                    "INSERT INTO cn_migracoes VALUES "
                    "('cn_referencias_mestres_2026_01', '2026-01-01 00:00:00')"
                )

            inicializar_banco(legado_url)

            colunas = {
                coluna["name"]
                for coluna in inspect(engine).get_columns("cn_etapas")
            }
            self.assertIn("data_recebimento", colunas)
            self.assertIn("recebido_por", colunas)
            with engine.connect() as conexao:
                versoes = set(
                    conexao.exec_driver_sql(
                        "SELECT versao FROM qmax_schema_migracoes"
                    ).scalars()
                )
                referencias = conexao.exec_driver_sql(
                    "SELECT COUNT(*) FROM cn_referencias"
                ).scalar_one()
            self.assertIn("cn_etapas_recebimento_v1", versoes)
            # A versão já aplicada pelo controle antigo foi importada e não
            # foi reexecutada; só a complementar semeou cadastros.
            self.assertIn("cn_referencias_mestres_2026_01", versoes)
            self.assertIn("cn_referencias_mestres_2026_02", versoes)
            self.assertEqual(referencias, 6)
        finally:
            engine.dispose()

    def test_cn_summary_is_read_only_and_uses_calculated_stage_status(self):
        etapas = {
            nome: {
                "data_planejada": (
                    date.today() - timedelta(days=1)
                    if nome == ETAPAS_CN[0]
                    else "NA"
                ),
                "responsavel_email": "admin@example.com",
            }
            for nome in ETAPAS_CN
        }
        criar_cn(
            {
                "numero_cn": "CN-002",
                "codigo_cn": "CODE-002",
                "familia": "Família A",
                "descricao": "Descrição A",
                "codigo_linha": "Linha A",
                "resumo_modificacao": "Mudança de teste",
                "observacao": "",
                "responsavel_email": "admin@example.com",
                "criticidade": "Alta",
            },
            etapas,
            "admin@example.com",
            self.database_url,
        )
        auditoria_antes = len(
            carregar_auditoria(
                self.database_url,
                usuario="admin@example.com",
            )
        )
        notificacoes_antes = len(
            carregar_notificacoes(
                "admin@example.com",
                self.database_url,
                usuario="admin@example.com",
            )
        )

        self.assertEqual(resumir_cns(self.database_url), (1, 1))

        self.assertEqual(
            len(carregar_auditoria(self.database_url, usuario="admin@example.com")),
            auditoria_antes,
        )
        self.assertEqual(
            len(
                carregar_notificacoes(
                    "admin@example.com",
                    self.database_url,
                    usuario="admin@example.com",
                )
            ),
            notificacoes_antes,
        )

    def test_loading_cns_calculates_status_without_writing_records_audit_or_notifications(self):
        etapas = {
            nome: {
                "data_planejada": (
                    date.today() - timedelta(days=1)
                    if nome == ETAPAS_CN[0]
                    else "NA"
                ),
                "responsavel_email": "admin@example.com",
            }
            for nome in ETAPAS_CN
        }
        cn_id = criar_cn(
            {
                "numero_cn": "CN-READ-ONLY",
                "codigo_cn": "CODE-READ-ONLY",
                "familia": "Família A",
                "descricao": "CN para teste de leitura",
                "codigo_linha": "Linha A",
                "resumo_modificacao": "Verificar consulta sem gravação",
                "observacao": "",
                "responsavel_email": "admin@example.com",
                "criticidade": "Alta",
            },
            etapas,
            "admin@example.com",
            self.database_url,
        )
        engine = _engine(self.database_url)
        with engine.connect() as conexao:
            status_antes = conexao.execute(
                select(cn_registros.c.status).where(cn_registros.c.id == cn_id)
            ).scalar_one()
            auditorias_antes = conexao.execute(
                select(func.count()).select_from(auditoria)
            ).scalar_one()
            notificacoes_antes = conexao.execute(
                select(func.count()).select_from(cn_notificacoes)
            ).scalar_one()

        cns = carregar_cns(self.database_url)

        self.assertEqual(cns.iloc[0]["status"], "ATRASADO")
        with engine.connect() as conexao:
            self.assertEqual(
                conexao.execute(
                    select(cn_registros.c.status).where(cn_registros.c.id == cn_id)
                ).scalar_one(),
                status_antes,
            )
            self.assertEqual(
                conexao.execute(
                    select(func.count()).select_from(auditoria)
                ).scalar_one(),
                auditorias_antes,
            )
            self.assertEqual(
                conexao.execute(
                    select(func.count()).select_from(cn_notificacoes)
                ).scalar_one(),
                notificacoes_antes,
            )

    def test_status_sync_persists_calculated_changes_and_audits_them(self):
        etapas = {
            nome: {
                "data_planejada": (
                    date.today() - timedelta(days=1)
                    if nome == ETAPAS_CN[0]
                    else "NA"
                ),
                "responsavel_email": "admin@example.com",
            }
            for nome in ETAPAS_CN
        }
        cn_id = criar_cn(
            {
                "numero_cn": "CN-STATUS-SYNC",
                "codigo_cn": "CODE-STATUS-SYNC",
                "familia": "Família A",
                "descricao": "CN para sincronização explícita",
                "codigo_linha": "Linha A",
                "resumo_modificacao": "Verificar sincronização explícita",
                "observacao": "",
                "responsavel_email": "admin@example.com",
                "criticidade": "Alta",
            },
            etapas,
            "admin@example.com",
            self.database_url,
        )

        self.assertEqual(sincronizar_status_cns(self.database_url), 1)
        with _engine(self.database_url).connect() as conexao:
            self.assertEqual(
                conexao.execute(
                    select(cn_registros.c.status).where(cn_registros.c.id == cn_id)
                ).scalar_one(),
                "ATRASADO",
            )
        auditoria = carregar_auditoria(
            self.database_url,
            usuario="admin@example.com",
        )
        self.assertIn("ALTERAÇÃO DE STATUS", auditoria["Tipo Alteração"].tolist())

    def test_admin_management_updates_responsibles_and_preserves_delete_audit(self):
        etapas = {
            nome: {
                "data_planejada": "NA",
                "responsavel_email": "admin@example.com",
            }
            for nome in ETAPAS_CN
        }
        cn_id = criar_cn(
            {
                "numero_cn": "CN-DELETE",
                "codigo_cn": "CODE-DELETE",
                "familia": "Família A",
                "descricao": "Descrição a excluir",
                "codigo_linha": "Linha A",
                "resumo_modificacao": "CN de teste administrativo",
                "observacao": "",
                "responsavel_email": "admin@example.com",
                "criticidade": "Média",
            },
            etapas,
            "admin@example.com",
            self.database_url,
        )
        responsaveis = listar_responsaveis_administracao(
            "admin@example.com",
            self.database_url,
        )
        responsavel = responsaveis.iloc[0]
        administrar_responsavel(
            int(responsavel["id"]),
            responsavel["usuario"],
            responsavel["email"],
            "Engenharia",
            True,
            "admin@example.com",
            self.database_url,
            motivo="Ajuste de cadastro",
        )
        self.assertEqual(
            listar_responsaveis_administracao(
                "admin@example.com",
                self.database_url,
            ).iloc[0]["setor"],
            "Engenharia",
        )

        notificacoes = carregar_todas_notificacoes_administracao(
            "admin@example.com",
            self.database_url,
        )
        self.assertIn("admin@example.com", notificacoes["Destinatário"].tolist())
        with self.assertRaisesRegex(ValueError, "motivo"):
            arquivar_cn(cn_id, "admin@example.com", " ", self.database_url)
        arquivar_cn(
            cn_id, "admin@example.com", "CN aberta em duplicidade", self.database_url
        )

        self.assertTrue(carregar_cns(self.database_url).empty)
        auditoria = carregar_auditoria_administracao(
            "admin@example.com",
            self.database_url,
        )
        arquivamento = auditoria[auditoria["Tipo Alteração"] == "ARQUIVAMENTO"]
        self.assertEqual(len(arquivamento), 1)
        self.assertEqual(arquivamento.iloc[0]["CN"], "CN-DELETE")
        self.assertEqual(arquivamento.iloc[0]["Valor Novo"], "ARQUIVADA")
        self.assertEqual(arquivamento.iloc[0]["Motivo"], "CN aberta em duplicidade")
        # Nada foi apagado: a CN continua no banco, arquivada.
        arquivadas = listar_cns_arquivadas("admin@example.com", self.database_url)
        self.assertEqual(arquivadas["CN"].tolist(), ["CN-DELETE"])
        self.assertEqual(arquivadas.iloc[0]["Motivo"], "CN aberta em duplicidade")
        self.assertTrue(
            carregar_todas_notificacoes_administracao(
                "admin@example.com",
                self.database_url,
            ).empty
        )

    def test_cn_audit_is_loaded_in_pages(self):
        # O setUp já audita a inclusão automática de responsáveis (módulo CN).
        existentes = len(
            carregar_auditoria(
                self.database_url, limite=500, usuario="admin@example.com"
            )
        )
        agora = datetime.now().astimezone()
        with _engine(self.database_url).begin() as conexao:
            conexao.execute(
                insert(auditoria),
                [
                    {
                        "data_hora": agora + timedelta(seconds=indice),
                        "usuario": "admin@example.com",
                        "modulo": "CN",
                        "entidade_tipo": "CN",
                        "entidade_id": f"CN-{indice}",
                        "campo": "Status",
                        "valor_antigo": "PENDENTE",
                        "valor_novo": "IMPLEMENTADO",
                        "tipo_alteracao": "EDIÇÃO",
                        "detalhe": "",
                    }
                    for indice in range(55)
                ],
            )

        primeira_pagina = carregar_auditoria(
            self.database_url,
            limite=51,
            usuario="admin@example.com",
        )
        segunda_pagina = carregar_auditoria(
            self.database_url,
            limite=51,
            deslocamento=50,
            usuario="admin@example.com",
        )

        self.assertEqual(len(primeira_pagina), 51)
        self.assertEqual(len(segunda_pagina), existentes + 5)
        self.assertNotEqual(
            primeira_pagina.iloc[49]["CN"],
            segunda_pagina.iloc[0]["CN"],
        )

    def test_cn_audit_filters_apply_before_pagination(self):
        agora = datetime.now().astimezone()
        with _engine(self.database_url).begin() as conexao:
            conexao.execute(
                insert(auditoria),
                [
                    {
                        "data_hora": agora,
                        "usuario": "admin@example.com",
                        "modulo": "CN",
                        "entidade_tipo": "CN",
                        "entidade_id": f"CN-{indice}",
                        "campo": "Prazo da etapa",
                        "valor_antigo": "",
                        "valor_novo": "2026-10-30",
                        "tipo_alteracao": "ALTERAÇÃO DE DATAS",
                        "detalhe": "",
                    }
                    for indice in range(60)
                ],
            )

        filtrada = carregar_auditoria(
            self.database_url,
            limite=10,
            usuario="admin@example.com",
            busca_cn="CN-5",
            busca_usuario="admin",
            busca_tipo="DATAS",
            data_inicio=agora.date(),
            data_fim=agora.date(),
        )

        self.assertEqual(len(filtrada), 10)
        self.assertTrue(filtrada["CN"].str.contains("CN-5").all())
        self.assertTrue(filtrada["Tipo Alteração"].eq("ALTERAÇÃO DE DATAS").all())

    def test_cn_audit_rejects_invalid_pagination(self):
        with self.assertRaisesRegex(ValueError, "limite da página"):
            carregar_auditoria(
                self.database_url,
                limite=0,
                usuario="admin@example.com",
            )
        with self.assertRaisesRegex(ValueError, "deslocamento da página"):
            carregar_auditoria(
                self.database_url,
                deslocamento=-1,
                usuario="admin@example.com",
            )

    def test_cn_audit_and_notifications_enforce_authenticated_profiles(self):
        solicitacao_id = criar_usuario(
            "Leitor CN",
            "leitor@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(solicitacao_id, "admin@example.com", "LEITOR")

        with self.assertRaises(PermissionError):
            carregar_auditoria(
                self.database_url,
                usuario="leitor@example.com",
            )
        with self.assertRaises(PermissionError):
            carregar_auditoria(self.database_url)
        with self.assertRaises(PermissionError):
            carregar_notificacoes(
                "admin@example.com",
                self.database_url,
                usuario="leitor@example.com",
            )

        self.assertIsInstance(
            carregar_notificacoes(
                "leitor@example.com",
                self.database_url,
                usuario="leitor@example.com",
            ),
            pd.DataFrame,
        )

    def test_full_cleanup_backs_up_cn_data_and_preserves_users_master_and_audit(self):
        registros, _ = analisar_planilha_cns(criar_planilha_cns())
        registros[0]["responsavel_email"] = "admin@example.com"
        importar_cns(registros, "admin@example.com", self.database_url)
        salvar_referencias_cns(
            {
                "linhas": [
                    {
                        "familia": "Família A",
                        "descricao": "Descrição A",
                        "codigo_linha": "Linha automática",
                    }
                ]
            },
            "admin@example.com",
            self.database_url,
            motivo="Atualização das listas",
        )

        resultado = arquivar_todas_cns(
            "admin@example.com", "Encerramento do ciclo 2026", self.database_url
        )

        self.assertEqual(resultado["cns_arquivadas"], 1)
        self.assertEqual(
            listar_cns_arquivadas("admin@example.com", self.database_url)["CN"].tolist(),
            ["7"],
        )
        self.assertEqual(resultado["cns_no_backup"], 1)
        self.assertTrue(carregar_cns(self.database_url).empty)
        self.assertTrue(
            carregar_todas_notificacoes_administracao(
                "admin@example.com",
                self.database_url,
            ).empty
        )
        self.assertEqual(
            listar_responsaveis_administracao(
                "admin@example.com",
                self.database_url,
            )["email"].tolist(),
            ["admin@example.com"],
        )
        self.assertEqual(
            carregar_referencias_cns(self.database_url)["familias"],
            ["Família A"],
        )
        self.assertEqual(
            carregar_auditoria_administracao(
                "admin@example.com",
                self.database_url,
            )["Tipo Alteração"].tolist().count("ARQUIVAMENTO"),
            1,
        )
        backup = json.loads(
            baixar_backup_cns(
                resultado["backup_id"],
                "admin@example.com",
                self.database_url,
            )
        )
        self.assertEqual(backup["cn_registros"][0]["numero_cn"], "7")
        self.assertEqual(len(backup["cn_etapas"]), len(ETAPAS_CN))
        self.assertEqual(
            len(listar_backups_cns("admin@example.com", self.database_url)),
            1,
        )

    def test_reimport_replaces_cn_base_atomically_and_generates_backup(self):
        antigos, _ = analisar_planilha_cns(criar_planilha_cns())
        antigos[0]["responsavel_email"] = "admin@example.com"
        importar_cns(antigos, "admin@example.com", self.database_url)
        novos, _ = analisar_planilha_cns(criar_planilha_cns())
        novos[0]["numero_cn"] = "CN-NOVA"
        novos[0]["codigo_cn"] = "CODE-NOVA"
        novos[0]["responsavel_email"] = "admin@example.com"

        resultado = reimportar_base_cns(
            novos,
            "admin@example.com",
            self.database_url,
        )

        self.assertEqual(resultado["backup_id"], 1)
        self.assertEqual(resultado["arquivadas"], 1)
        self.assertEqual(resultado["novas"], 1)
        self.assertEqual(
            listar_cns_arquivadas("admin@example.com", self.database_url)["CN"].tolist(),
            ["7"],
        )
        self.assertEqual(carregar_cns(self.database_url)["numero_cn"].tolist(), ["CN-NOVA"])
        backup = json.loads(
            baixar_backup_cns(
                resultado["backup_id"],
                "admin@example.com",
                self.database_url,
            )
        )
        self.assertEqual(backup["cn_registros"][0]["numero_cn"], "7")

    def test_failed_reimport_rolls_back_cleanup_and_backup(self):
        antigos, _ = analisar_planilha_cns(criar_planilha_cns())
        antigos[0]["responsavel_email"] = "admin@example.com"
        importar_cns(antigos, "admin@example.com", self.database_url)
        referencias_antigas = {
            "linhas": [
                {
                    "familia": "Família Antiga",
                    "descricao": "Descrição Antiga",
                    "codigo_linha": "Linha Antiga",
                }
            ]
        }
        salvar_referencias_cns(
            referencias_antigas,
            "admin@example.com",
            self.database_url,
            motivo="Atualização das listas",
        )
        invalidos, _ = analisar_planilha_cns(criar_planilha_cns())
        invalidos[0]["numero_cn"] = "CN-INVALIDA"
        invalidos[0]["responsavel_email"] = "inexistente@example.com"
        referencias_novas = {
            "linhas": [
                {
                    "familia": "Família Nova",
                    "descricao": "Descrição Nova",
                    "codigo_linha": "Linha Nova",
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "responsável ativo"):
            reimportar_base_cns(
                invalidos,
                "admin@example.com",
                self.database_url,
                referencias_novas,
            )

        self.assertEqual(carregar_cns(self.database_url)["numero_cn"].tolist(), ["7"])
        self.assertEqual(
            carregar_referencias_cns(self.database_url)["linhas"],
            _com_codigo_de_linha(referencias_antigas["linhas"]),
        )
        self.assertTrue(
            listar_backups_cns("admin@example.com", self.database_url).empty
        )

    def test_admin_cleans_only_imported_cns_and_preserves_audit(self):
        registros, alertas = analisar_planilha_cns(criar_planilha_cns())
        self.assertEqual(alertas, [])
        registros[0]["responsavel_email"] = "admin@example.com"
        importar_cns(registros, "admin@example.com", self.database_url)
        etapas = {
            nome: {
                "data_planejada": "NA",
                "responsavel_email": "admin@example.com",
            }
            for nome in ETAPAS_CN
        }
        criar_cn(
            {
                "numero_cn": "CN-MANUAL",
                "codigo_cn": "CODE-MANUAL",
                "familia": "Família A",
                "descricao": "CN manual",
                "codigo_linha": "Linha A",
                "resumo_modificacao": "Cadastro manual",
                "observacao": "",
                "responsavel_email": "admin@example.com",
                "criticidade": "Média",
            },
            etapas,
            "admin@example.com",
            self.database_url,
        )

        self.assertEqual(
            listar_numeros_cns_importadas(
                "admin@example.com",
                self.database_url,
            ),
            ["7"],
        )
        self.assertEqual(
            arquivar_cns_importadas(
                "admin@example.com", "Carga de teste incorreta", self.database_url
            ),
            1,
        )

        cns_restantes = carregar_cns(self.database_url)
        self.assertEqual(cns_restantes["numero_cn"].tolist(), ["CN-MANUAL"])
        notificacoes = carregar_todas_notificacoes_administracao(
            "admin@example.com",
            self.database_url,
        )
        self.assertEqual(notificacoes["CN"].tolist(), ["CN-MANUAL"])
        auditoria = carregar_auditoria_administracao(
            "admin@example.com",
            self.database_url,
        )
        self.assertEqual(
            len(
                auditoria[
                    (auditoria["CN"] == "7")
                    & (auditoria["Campo"] == "Importação da planilha")
                    & (auditoria["Tipo Alteração"] == "CRIAÇÃO")
                ]
            ),
            1,
        )
        arquivamentos = auditoria[auditoria["Tipo Alteração"] == "ARQUIVAMENTO"]
        self.assertEqual(len(arquivamentos), 1)
        self.assertEqual(arquivamentos.iloc[0]["CN"], "7")
        self.assertEqual(arquivamentos.iloc[0]["Motivo"], "Carga de teste incorreta")

    def test_manually_restored_cn_is_no_longer_treated_as_imported(self):
        registros, alertas = analisar_planilha_cns(criar_planilha_cns())
        self.assertEqual(alertas, [])
        registros[0]["responsavel_email"] = "admin@example.com"
        self.assertEqual(
            importar_cns(registros, "admin@example.com", self.database_url),
            {"novas": 1, "atualizadas": 0, "restauradas": 0, "duplicadas": 0},
        )
        cn_id = int(carregar_cns(self.database_url).iloc[0]["id"])
        arquivar_cn(cn_id, "admin@example.com", "Arquivada por engano", self.database_url)

        etapas = {
            nome: {"data_planejada": "NA", "responsavel_email": "admin@example.com"}
            for nome in ETAPAS_CN
        }
        with self.assertRaisesRegex(ValueError, "arquivada"):
            criar_cn(
                {
                    "numero_cn": "7",
                    "codigo_cn": "CODE-RECREATED",
                    "familia": "Família A",
                    "descricao": "CN recriada manualmente",
                    "codigo_linha": "Linha A",
                    "resumo_modificacao": "Cadastro manual",
                    "observacao": "",
                    "responsavel_email": "admin@example.com",
                    "criticidade": "Média",
                },
                etapas,
                "admin@example.com",
                self.database_url,
            )

        restaurar_cn(cn_id, "admin@example.com", "Arquivamento indevido", self.database_url)

        self.assertEqual(carregar_cns(self.database_url)["numero_cn"].tolist(), ["7"])
        self.assertTrue(
            listar_cns_arquivadas("admin@example.com", self.database_url).empty
        )
        self.assertEqual(
            listar_numeros_cns_importadas("admin@example.com", self.database_url),
            [],
        )
        self.assertEqual(
            arquivar_cns_importadas(
                "admin@example.com", "Nada a arquivar", self.database_url
            ),
            0,
        )

    def test_reimporting_archived_cn_restores_it_and_keeps_progress(self):
        registros, _ = analisar_planilha_cns(criar_planilha_cns())
        registros[0]["responsavel_email"] = "admin@example.com"
        importar_cns(registros, "admin@example.com", self.database_url)
        cn_id = int(carregar_cns(self.database_url).iloc[0]["id"])
        atualizar_etapa(
            cn_id,
            ETAPAS_CN[0],
            date.today() + timedelta(days=5),
            date.today(),
            "admin@example.com",
            "admin@example.com",
            self.database_url,
            motivo="Prazo renegociado com o cliente",
        )
        arquivar_cn(cn_id, "admin@example.com", "Arquivada por engano", self.database_url)

        novamente, _ = analisar_planilha_cns(criar_planilha_cns())
        novamente[0]["responsavel_email"] = "admin@example.com"
        resultado = importar_cns(novamente, "admin@example.com", self.database_url)

        self.assertEqual(resultado["restauradas"], 1)
        self.assertEqual(resultado["novas"], 0)
        cns = carregar_cns(self.database_url)
        self.assertEqual(cns["id"].tolist(), [cn_id])
        with _engine(self.database_url).connect() as conexao:
            conclusao = conexao.execute(
                select(cn_etapas.c.data_conclusao).where(
                    cn_etapas.c.cn_id == cn_id,
                    cn_etapas.c.etapa == ETAPAS_CN[0],
                )
            ).scalar_one()
        self.assertEqual(conclusao, date.today().isoformat())
        auditoria = carregar_auditoria_administracao(
            "admin@example.com", self.database_url
        )
        self.assertIn("RESTAURAÇÃO", auditoria["Tipo Alteração"].tolist())

    def test_admin_only_cn_management_endpoints_reject_non_admin_users(self):
        solicitacao_id = criar_usuario(
            "Pessoa Qualidade",
            "qualidade@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(
            solicitacao_id,
            "admin@example.com",
            "QUALIDADE",
        )
        with self.assertRaises(PermissionError):
            listar_responsaveis_administracao(
                "qualidade@example.com",
                self.database_url,
            )
        with self.assertRaises(PermissionError):
            carregar_auditoria_administracao(
                "qualidade@example.com",
                self.database_url,
            )
        with self.assertRaises(PermissionError):
            carregar_todas_notificacoes_administracao(
                "qualidade@example.com",
                self.database_url,
            )
        with self.assertRaises(PermissionError):
            listar_numeros_cns_importadas(
                "qualidade@example.com",
                self.database_url,
            )
        with self.assertRaises(PermissionError):
            arquivar_cns_importadas(
                "qualidade@example.com",
                "Tentativa sem permissão",
                self.database_url,
            )
        with self.assertRaises(PermissionError):
            restaurar_cn(
                1,
                "qualidade@example.com",
                "Tentativa sem permissão",
                self.database_url,
            )

    def test_admin_can_create_and_deactivate_cn_responsible(self):
        solicitacao_id = criar_usuario(
            "Pessoa Qualidade",
            "qualidade@example.com",
            "SenhaSegura!456",
        )
        aprovar_solicitacao(
            solicitacao_id,
            "admin@example.com",
            "QUALIDADE",
        )
        administrar_responsavel(
            None,
            "Pessoa Qualidade",
            "qualidade@example.com",
            "Engenharia",
            True,
            "admin@example.com",
            self.database_url,
            motivo="Ajuste de cadastro",
        )
        responsaveis = listar_responsaveis_administracao(
            "admin@example.com",
            self.database_url,
        )
        novo = responsaveis[
            responsaveis["email"] == "qualidade@example.com"
        ].iloc[0]
        self.assertEqual(int(novo["ativo"]), 1)

        administrar_responsavel(
            int(novo["id"]),
            novo["usuario"],
            novo["email"],
            novo["setor"],
            False,
            "admin@example.com",
            self.database_url,
            motivo="Ajuste de cadastro",
        )
        responsaveis = listar_responsaveis_administracao(
            "admin@example.com",
            self.database_url,
        )
        novo = responsaveis[
            responsaveis["email"] == "qualidade@example.com"
        ].iloc[0]
        self.assertEqual(int(novo["ativo"]), 0)

    def test_repeated_code_is_allowed_when_reference_number_differs(self):
        registros, _ = analisar_planilha_cns(criar_planilha_cns())
        second = dict(registros[0])
        second["numero_cn"] = "8"
        second["etapas"] = dict(registros[0]["etapas"])
        registros.append(second)
        for registro in registros:
            registro["responsavel_email"] = "admin@example.com"
        resultado = importar_cns(registros, "admin@example.com", self.database_url)
        self.assertEqual(resultado, {"novas": 2, "atualizadas": 0, "restauradas": 0, "duplicadas": 0})
        self.assertEqual(len(carregar_cns(self.database_url)), 2)

    def test_date_normalization_and_stage_status(self):
        for value in (None, "", "-", "_", "?", "NULL"):
            self.assertEqual(data_para_iso(value, "G", 3)[0], "NA")
        self.assertEqual(data_para_iso("19/10/2026", "G", 3)[0], "2026-10-19")
        self.assertIsNotNone(data_para_iso("10/10/2026\n15/10/2026", "G", 3)[1])

    def test_display_identifier_uses_sequence_and_pads_three_digits(self):
        self.assertEqual(_formatar_identificador_cn("1"), "CN #001")
        self.assertEqual(_formatar_identificador_cn("125"), "CN #125")
        self.assertEqual(
            _formatar_identificador_cn("3616947-06"),
            "CN #3616947-06",
        )

    def test_local_datetime_display_converts_utc_to_machine_timezone(self):
        valor = "2026-10-30T14:55:25+00:00"

        self.assertEqual(
            _formatar_data_hora_local(valor),
            converter_para_horario_local(
                datetime.fromisoformat(valor)
            ).strftime("%d/%m/%Y %H:%M:%S"),
        )

    def test_dashboard_priority_actions_include_overdue_and_near_due_stages(self):
        hoje = date(2026, 10, 30)
        dataframe = pd.DataFrame(
            [
                {
                    "numero_cn": "129",
                    "criticidade": "Alta",
                    "etapas": [
                        {
                            "etapa": "PROG. (QUALY)",
                            "status_calculado": "ATRASADO",
                            "data_planejada": date(2026, 10, 20),
                            "data_conclusao": None,
                            "responsavel_email": "owner@example.com",
                        },
                        {
                            "etapa": "MASTER BOARD",
                            "status_calculado": "PENDENTE",
                            "data_planejada": date(2026, 11, 5),
                            "data_conclusao": None,
                            "responsavel_email": "owner@example.com",
                        },
                        {
                            "etapa": "Fechamento",
                            "status_calculado": "PENDENTE",
                            "data_planejada": date(2026, 12, 1),
                            "data_conclusao": None,
                            "responsavel_email": "owner@example.com",
                        },
                    ],
                }
            ]
        )

        acoes = _acoes_prioritarias(dataframe, hoje)

        self.assertEqual(acoes["Situação"].tolist(), ["Atrasada", "Prazo próximo"])
        self.assertEqual(acoes["Dias"].tolist(), [10, 6])

    def test_dashboard_status_buckets_normalize_text_and_reconcile_total(self):
        dataframe = pd.DataFrame(
            {
                "status": [
                    " ATRASADO ",
                    "PROGRAMADO",
                    "IMPLEMENTADO",
                    "atrasada",
                    None,
                ],
                "status_confirmacao": [
                    "PENDENTE",
                    "CONFIRMADO",
                    "CONFIRMADO",
                    None,
                    "PENDENTE",
                ],
                "criticidade": ["Alta", "Média", "Alta", "Alta", "Baixa"],
            }
        )
        self.assertEqual(
            _contagens_status(dataframe),
            {
                "IMPLEMENTADO": 1,
                "PROGRAMADO": 1,
                "ATRASADO": 2,
                "OUTROS": 1,
            },
        )
        indicadores = _indicadores_dashboard(dataframe)
        self.assertEqual(indicadores["total"], 5)
        self.assertEqual(indicadores["implementadas"], 1)
        self.assertEqual(indicadores["programadas"], 1)
        self.assertEqual(indicadores["atrasadas"], 2)
        self.assertEqual(indicadores["sem_status"], 1)
        self.assertEqual(
            indicadores["implementadas"]
            + indicadores["programadas"]
            + indicadores["atrasadas"]
            + indicadores["sem_status"],
            indicadores["total"],
        )

    def test_confirmation_audit_and_automatic_implementation_status(self):
        registros, _ = analisar_planilha_cns(
            criar_planilha_cns(date.today() + timedelta(days=10))
        )
        registros[0]["responsavel_email"] = "admin@example.com"
        importar_cns(registros, "admin@example.com", self.database_url)
        cn_id = int(carregar_cns(self.database_url).iloc[0]["id"])
        confirmar_recebimento(cn_id, "admin@example.com", self.database_url)
        for etapa in ETAPAS_CN:
            atualizar_etapa(
                cn_id,
                etapa,
                date.today() + timedelta(days=10),
                date.today(),
                "admin@example.com",
                "admin@example.com",
                self.database_url,
            )
        cns = carregar_cns(self.database_url)
        self.assertEqual(cns.iloc[0]["status"], "IMPLEMENTADO")
        self.assertEqual(cns.iloc[0]["status_confirmacao"], "CONFIRMADO")
        self.assertEqual(
            cns.iloc[0]["etapas"][0]["status_calculado"],
            "CONCLUÍDO",
        )
        auditoria = carregar_auditoria(
            self.database_url,
            usuario="admin@example.com",
        )
        self.assertIn("CONFIRMAÇÃO DE RECEBIMENTO", auditoria["Tipo Alteração"].tolist())
        self.assertIn("ALTERAÇÃO DE DATAS", auditoria["Tipo Alteração"].tolist())
        notificacoes = carregar_notificacoes(
            "admin@example.com",
            self.database_url,
            usuario="admin@example.com",
        )
        self.assertIn("CN Criada", notificacoes["Tipo"].tolist())

    def test_stage_receipt_confirms_progress_and_closes_cn_after_all_stages(self):
        etapas = {
            nome: {
                "data_planejada": date.today() + timedelta(days=10),
                "responsavel_email": "admin@example.com",
            }
            for nome in ETAPAS_CN
        }
        cn_id = criar_cn(
            {
                "numero_cn": "CN-ETAPAS",
                "codigo_cn": "CODE-ETAPAS",
                "familia": "Família A",
                "descricao": "CN por etapas",
                "codigo_linha": "Linha A",
                "resumo_modificacao": "Confirmação etapa a etapa",
                "observacao": "",
                "responsavel_email": "admin@example.com",
                "criticidade": "Média",
            },
            etapas,
            "admin@example.com",
            self.database_url,
        )

        confirmar_recebimento_etapa(
            cn_id,
            ETAPAS_CN[0],
            "admin@example.com",
            self.database_url,
        )
        cn = carregar_cns(self.database_url).iloc[0]
        primeira_etapa = next(
            etapa for etapa in cn["etapas"] if etapa["etapa"] == ETAPAS_CN[0]
        )
        self.assertEqual(primeira_etapa["status_calculado"], "CONCLUÍDO")
        self.assertEqual(primeira_etapa["data_recebimento"], date.today().isoformat())
        self.assertEqual(primeira_etapa["data_conclusao"], date.today().isoformat())
        self.assertEqual(cn["status_confirmacao"], "PENDENTE")
        self.assertEqual(cn["status"], "PROGRAMADO")

        for nome_etapa in ETAPAS_CN[1:]:
            confirmar_recebimento_etapa(
                cn_id,
                nome_etapa,
                "admin@example.com",
                self.database_url,
            )
        cn = carregar_cns(self.database_url).iloc[0]
        self.assertEqual(cn["status_confirmacao"], "CONFIRMADO")
        self.assertEqual(cn["status"], "IMPLEMENTADO")
        self.assertTrue(
            all(etapa["data_recebimento"] for etapa in cn["etapas"])
        )
        auditoria = carregar_auditoria(
            self.database_url,
            usuario="admin@example.com",
        )
        self.assertEqual(
            int(auditoria["Tipo Alteração"].eq("CONFIRMAÇÃO DE RECEBIMENTO").sum()),
            len(ETAPAS_CN) + 1,
        )

    def test_gantt_data_uses_schedule_dates_and_filters_by_year(self):
        criada = date(2026, 1, 5)
        dataframe = pd.DataFrame(
            [
                {
                    "numero_cn": "CN-2026",
                    "data_criacao": criada,
                    "familia": "Família A",
                    "etapas": [
                        {
                            "etapa": ETAPAS_CN[0],
                            "data_planejada": "2026-01-15",
                            "data_conclusao": "2026-01-12",
                            "data_recebimento": None,
                            "responsavel_email": "admin@example.com",
                            "status_calculado": "CONCLUÍDO",
                        },
                        {
                            "etapa": ETAPAS_CN[1],
                            "data_planejada": "2026-02-10",
                            "data_conclusao": None,
                            "data_recebimento": None,
                            "responsavel_email": "admin@example.com",
                            "status_calculado": "EM ANDAMENTO",
                        },
                        {
                            "etapa": ETAPAS_CN[2],
                            "data_planejada": "2027-01-10",
                            "data_conclusao": None,
                            "data_recebimento": None,
                            "responsavel_email": "admin@example.com",
                            "status_calculado": "PENDENTE",
                        },
                    ],
                }
            ]
        )

        tarefas = _dados_gantt_cns(dataframe, 2026)

        self.assertEqual(len(tarefas), 2)
        self.assertEqual(tarefas.iloc[0]["Início"], date(2026, 1, 5))
        self.assertEqual(tarefas.iloc[0]["Prazo"], date(2026, 1, 15))
        self.assertEqual(tarefas.iloc[0]["Conclusão real"], date(2026, 1, 12))
        self.assertEqual(tarefas.iloc[1]["Início"], date(2026, 1, 15))
        self.assertEqual(tarefas.iloc[1]["Prazo"], date(2026, 2, 10))

    def test_gantt_weekly_load_counts_open_stages(self):
        hoje = date(2026, 3, 18)  # quarta-feira
        def etapa(cn, nome, inicio, prazo, conclusao, status):
            return {"CN": cn, "Etapa": nome, "Início": inicio, "Prazo": prazo,
                    "Conclusão real": conclusao, "Status": status, "Responsável": "a@x.com",
                    "Família": "F", "Ordem etapa": 0}
        tarefas = pd.DataFrame([
            # concluída com atraso: aberta de 02/03 a 12/03, prazo 06/03
            etapa("A", "E1", date(2026, 3, 2), date(2026, 3, 6), date(2026, 3, 12), "CONCLUÍDO"),
            # vencida e ainda aberta: conta até a semana de hoje
            etapa("A", "E2", date(2026, 3, 6), date(2026, 3, 13), None, "ATRASADO"),
            # futura: conta pelo planejado
            etapa("B", "E1", date(2026, 3, 16), date(2026, 3, 27), None, "EM ANDAMENTO"),
            etapa("C", "E1", date(2026, 3, 3), date(2026, 3, 5), date(2026, 3, 4), "CONCLUÍDO"),
        ])
        carga = carga_semanal(tarefas, hoje).set_index("Semana")
        self.assertEqual(carga.index.tolist(), [date(2026, 3, 2), date(2026, 3, 9),
                                                date(2026, 3, 16), date(2026, 3, 23)])
        self.assertEqual(carga["Total"].tolist(), [3, 2, 2, 1])
        self.assertEqual(carga["Em atraso"].tolist(), [1, 2, 1, 0])
        for semana, linha in carga.iterrows():
            abertas = etapas_da_semana(tarefas, semana, hoje)
            self.assertEqual((len(abertas), int(abertas["Em atraso"].sum())),
                             (linha["Total"], linha["Em atraso"]))
        resumo = resumo_cns(tarefas, hoje)
        self.assertEqual(resumo["CN"].tolist()[0], "A")  # mais atrasada no topo
        self.assertEqual(resumo.set_index("CN")["Atraso"].to_dict(), {"A": 5, "B": 0, "C": 0})
        figura = figura_gantt(tarefas, resumo, carga.reset_index(), hoje)
        barras = [tr for tr in figura.data if tr.type == "bar" and tr.orientation == "h"]
        self.assertEqual({y for tr in barras for y in tr.y},
                         {"A  ·  1/2", "B  ·  0/1", "C  ·  1/1"})  # uma linha por CN
        nomes = {tr.name for tr in figura_cn(tarefas[tarefas["CN"] == "A"], "A", hoje).data}
        self.assertEqual(nomes, {"Planejado", "Atraso", "Conclusão real"})

    def _primeira_cn_importada(self):
        registros, _ = analisar_planilha_cns(criar_planilha_cns())
        registros[0]["responsavel_email"] = "admin@example.com"
        importar_cns(registros, "admin@example.com", self.database_url)
        with _engine_para_url(self.database_url).connect() as conexao:
            return conexao.execute(
                select(cn_registros.c.id, cn_registros.c.numero_cn).order_by(
                    cn_registros.c.id
                )
            ).first()

    def test_keyed_notification_is_written_once_and_can_be_resolved(self):
        cn = self._primeira_cn_importada()
        engine = _engine_para_url(self.database_url)
        parametros = dict(etapa=ETAPAS_CN[0], severidade="AVISO", chave="a_vencer:1:2026-10-18")
        with engine.begin() as conexao:
            self.assertTrue(_notificar(conexao, cn.id, "a@x.com", "Prazo próximo", "m", **parametros))
        with engine.begin() as conexao:
            # Outra sessão processando o mesmo alerta: não duplica.
            self.assertFalse(_notificar(conexao, cn.id, "a@x.com", "Prazo próximo", "m", **parametros))
            self.assertTrue(_notificar(conexao, cn.id, "b@x.com", "Prazo próximo", "m", **parametros))
            with self.assertRaisesRegex(ValueError, "Severidade"):
                _notificar(conexao, cn.id, "a@x.com", "x", "m", severidade="URGENTE")
        with engine.begin() as conexao:
            self.assertEqual(_resolver_notificacoes(conexao, cn.id, ETAPAS_CN[1]), 0)
            self.assertEqual(_resolver_notificacoes(conexao, cn.id, ETAPAS_CN[0]), 2)
            self.assertEqual(_resolver_notificacoes(conexao, cn.id), 0)
            chaveadas = conexao.execute(
                select(cn_notificacoes.c.resolvida_em).where(
                    cn_notificacoes.c.chave.is_not(None)
                )
            ).scalars().all()
        self.assertEqual(len(chaveadas), 2)
        self.assertTrue(all(chaveadas))

    def test_migrations_upgrade_notifications_and_normalize_legacy_dates(self):
        cn = self._primeira_cn_importada()
        engine = _engine_para_url(self.database_url)
        with engine.begin() as conexao:
            # Simula um banco anterior a estas migrações.
            conexao.exec_driver_sql("DROP INDEX ux_cn_notificacoes_chave")
            for coluna in ("etapa", "severidade", "chave", "resolvida_em"):
                conexao.exec_driver_sql(f"ALTER TABLE cn_notificacoes DROP COLUMN {coluna}")
            conexao.execute(
                schema_migracoes.delete().where(
                    schema_migracoes.c.versao.in_(
                        ["cn_notificacoes_regras_v2", "cn_etapas_datas_iso_v1"]
                    )
                )
            )
            etapas = conexao.execute(
                select(cn_etapas.c.id).where(cn_etapas.c.cn_id == cn.id).order_by(cn_etapas.c.id)
            ).scalars().all()
            for etapa_id, valores in zip(etapas, (
                {"data_planejada": "18/10/2026", "data_conclusao": "05-01-2026"},
                {"data_planejada": "sem data"},
                {"data_planejada": "2026-11-30 00:00:00", "data_recebimento": "???"},
            )):
                conexao.execute(cn_etapas.update().where(cn_etapas.c.id == etapa_id).values(**valores))
        engine_modulo._inicializar_esquema_para_url.cache_clear()
        inicializar_banco(self.database_url)

        colunas = {c["name"] for c in inspect(engine).get_columns("cn_notificacoes")}
        self.assertTrue({"etapa", "severidade", "chave", "resolvida_em"} <= colunas)
        self.assertIn(
            "ux_cn_notificacoes_chave",
            {i["name"] for i in inspect(engine).get_indexes("cn_notificacoes")},
        )
        with engine.connect() as conexao:
            datas = conexao.execute(
                select(cn_etapas.c.data_planejada, cn_etapas.c.data_conclusao,
                       cn_etapas.c.data_recebimento)
                .where(cn_etapas.c.id.in_(etapas[:3])).order_by(cn_etapas.c.id)
            ).all()
            trilha = conexao.execute(
                select(auditoria.c.valor_antigo, auditoria.c.valor_novo, auditoria.c.tipo_alteracao)
                .where(auditoria.c.usuario == "sistema", auditoria.c.entidade_id == cn.numero_cn)
                .order_by(auditoria.c.id)
            ).all()
        self.assertEqual(
            [tuple(linha) for linha in datas],
            [("2026-10-18", "2026-01-05", None), ("NA", None, None), ("2026-11-30", None, None)],
        )
        self.assertEqual(
            sorted((a, n) for a, n, _ in trilha),
            sorted([("18/10/2026", "2026-10-18"), ("05-01-2026", "2026-01-05"),
                    ("sem data", "NA"), ("2026-11-30 00:00:00", "2026-11-30"), ("???", "")]),
        )
        self.assertEqual({t for *_, t in trilha}, {"SISTEMA"})

    def test_gantt_screen_renders_chart_and_ordered_table(self):
        ano = date.today().year
        etapa = {
            "data_conclusao": None,
            "data_recebimento": None,
            "responsavel_email": "admin@example.com",
            "status_calculado": "PENDENTE",
        }
        dataframe = pd.DataFrame(
            [
                {
                    "numero_cn": "CN-GANTT",
                    "data_criacao": date(ano, 1, 2),
                    "familia": "Família A",
                    "etapas": [
                        {**etapa, "etapa": ETAPAS_CN[1], "data_planejada": f"{ano}-02-10"},
                        {**etapa, "etapa": ETAPAS_CN[0], "data_planejada": f"{ano}-01-15"},
                    ],
                }
            ]
        )
        app = AppTest.from_function(_tela_gantt, args=(dataframe,), default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)
        self.assertEqual(len(app.get("plotly_chart")), 1)
        self.assertEqual(
            app.dataframe[0].value["Etapa"].tolist(), [ETAPAS_CN[0], ETAPAS_CN[1]]
        )
        app.selectbox(key="gantt_cns_detalhe").select_index(1).run()
        self.assertFalse(app.exception, app.exception)
        self.assertEqual(len(app.get("plotly_chart")), 2)
        semanas = app.selectbox(key="gantt_cns_semana")
        semanas.select_index(len(semanas.options) - 1).run()  # primeira semana
        self.assertFalse(app.exception, app.exception)
        self.assertIn("1 etapa(s) aberta(s)", " ".join(m.value for m in app.markdown))
        self.assertEqual(app.dataframe[0].value["Etapa"].tolist(), [ETAPAS_CN[0]])
        app.pills(key="gantt_cns_grupo").set_value("Concluídas").run()
        self.assertFalse(app.exception, app.exception)

    def test_dashboard_ignores_missing_conclusion_dates(self):
        # Dado legado: etapa dada como concluída sem data de conclusão (NaN no
        # DataFrame). O painel não pode usá-la como data de implementação.
        etapas = {
            nome: {"data_planejada": "2026-03-10", "data_conclusao": "2026-03-12"}
            for nome in ETAPAS_CN
        }
        criar_cn(
            {
                "numero_cn": "CN-NA", "codigo_cn": "C-NA", "familia": "F",
                "descricao": "D", "codigo_linha": "L", "resumo_modificacao": "",
                "observacao": "", "responsavel_email": "admin@example.com",
                "criticidade": "Média",
            },
            etapas,
            "admin@example.com",
            self.database_url,
        )
        sincronizar_status_cns(self.database_url)
        dataframe = carregar_cns(self.database_url)
        self.assertEqual(dataframe.iloc[0]["status"], "IMPLEMENTADO")
        dataframe.iloc[0]["etapas"][0]["data_conclusao"] = float("nan")
        app = AppTest.from_function(_tela_dashboard, args=(dataframe,), default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)

    def test_deadline_alerts_lifecycle(self):
        aprovar_solicitacao(
            criar_usuario("Qualidade", "q@example.com", "SenhaSegura!456"),
            "admin@example.com",
            "QUALIDADE",
        )
        salvar_responsavel("Qualidade", "q@example.com", "Qualidade",
                           "admin@example.com", self.database_url)
        prazos = {
            ETAPAS_CN[0]: "2026-06-15",  # faltam 5 dias -> aviso de 7 dias
            ETAPAS_CN[1]: "2026-06-11",  # falta 1 dia  -> alerta de 2 dias
            ETAPAS_CN[2]: "2026-06-05",  # 5 dias de atraso (Média) -> vencida
            ETAPAS_CN[3]: "2026-06-01",  # 9 dias de atraso -> vencida + crítico
        }
        etapas = {
            nome: {"data_planejada": prazos.get(nome, "NA"), "responsavel_email": "q@example.com"}
            for nome in ETAPAS_CN
        }
        etapas[ETAPAS_CN[4]].update(data_planejada="2026-05-01", data_conclusao="2026-05-02")
        cn_id = criar_cn(
            {
                "numero_cn": "CN-PRAZOS", "codigo_cn": "C-1", "familia": "F",
                "descricao": "D", "codigo_linha": "L", "resumo_modificacao": "",
                "observacao": "", "responsavel_email": "admin@example.com",
                "criticidade": "Média",
            },
            etapas, "admin@example.com", self.database_url,
        )
        agora = datetime(2026, 6, 10, 15, 0, tzinfo=timezone.utc)

        self.assertEqual(processar_escalonamentos(self.database_url, agora=agora), 6)
        self.assertEqual(processar_escalonamentos(self.database_url, agora=agora), 0)

        def ativas(email):
            tabela = carregar_notificacoes(email, self.database_url, usuario=email, ativas=True)
            tabela = tabela[tabela["Tipo"] != "CN Criada"]  # aviso informativo, não lido
            return sorted(zip(tabela["Tipo"], tabela["Etapa"], tabela["Severidade"]))

        self.assertEqual(ativas("q@example.com"), sorted([
            ("Prazo próximo", ETAPAS_CN[0], "AVISO"),
            ("Prazo próximo", ETAPAS_CN[1], "ALERTA"),
            ("Etapa vencida", ETAPAS_CN[2], "ALERTA"),
            ("Etapa vencida", ETAPAS_CN[3], "ALERTA"),
            ("Atraso crítico", ETAPAS_CN[3], "CRÍTICO"),
        ]))
        self.assertEqual(ativas("admin@example.com"), [("Atraso crítico", ETAPAS_CN[3], "CRÍTICO")])

        # Etapa crítica concluída e prazo da 1ª etapa adiado: alertas encerrados.
        with _engine_para_url(self.database_url).begin() as conexao:
            for nome, valores in (
                (ETAPAS_CN[3], {"data_conclusao": "2026-06-10"}),
                (ETAPAS_CN[0], {"data_planejada": "2026-06-30"}),
            ):
                conexao.execute(
                    cn_etapas.update()
                    .where(cn_etapas.c.cn_id == cn_id, cn_etapas.c.etapa == nome)
                    .values(**valores)
                )
        self.assertEqual(processar_escalonamentos(self.database_url, agora=agora), 0)
        self.assertEqual(ativas("admin@example.com"), [])
        self.assertEqual(
            [etapa for _, etapa, _ in ativas("q@example.com")],
            sorted([ETAPAS_CN[1], ETAPAS_CN[2]]),
        )
        resolvidas = carregar_notificacoes(
            "q@example.com", self.database_url, usuario="q@example.com", ativas=False
        )
        self.assertEqual(len(resolvidas), 3)

        # Novo prazo dentro da janela: novo alerta (a chave inclui o prazo).
        with _engine_para_url(self.database_url).begin() as conexao:
            conexao.execute(
                cn_etapas.update()
                .where(cn_etapas.c.cn_id == cn_id, cn_etapas.c.etapa == ETAPAS_CN[0])
                .values(data_planejada="2026-06-16")
            )
        self.assertEqual(processar_escalonamentos(self.database_url, agora=agora), 1)
        todas = carregar_notificacoes("q@example.com", self.database_url, usuario="q@example.com")
        self.assertNotIn("PPAP pendente", todas["Tipo"].tolist())
        self.assertNotIn("Data BP pendente", todas["Tipo"].tolist())

    def test_pending_and_notification_screens_render(self):
        hoje = date.today()
        etapas = {
            nome: {"data_planejada": "NA", "responsavel_email": "admin@example.com"}
            for nome in ETAPAS_CN
        }
        etapas[ETAPAS_CN[0]]["data_planejada"] = (hoje - timedelta(days=10)).isoformat()
        etapas[ETAPAS_CN[1]]["data_planejada"] = (hoje + timedelta(days=1)).isoformat()
        criar_cn(
            {
                "numero_cn": "CN-TELA", "codigo_cn": "C-2", "familia": "F",
                "descricao": "D", "codigo_linha": "L", "resumo_modificacao": "",
                "observacao": "", "responsavel_email": "admin@example.com",
                "criticidade": "Média",
            },
            etapas, "admin@example.com", self.database_url,
        )
        processar_escalonamentos(self.database_url)
        usuario = {"email": "admin@example.com", "perfil": "ADMIN", "nome": "Admin"}
        app = AppTest.from_function(
            _tela_pendencias_e_notificacoes, args=(usuario,), default_timeout=30
        )
        app.run()
        self.assertFalse(app.exception, app.exception)
        textos = " ".join(m.value for m in app.markdown)
        metricas = dict(re.findall(
            r"(\w[\w ]*)</div><div class='qmax-kpi-valor qmax-conta' "
            r"style='--qmax-alvo:(\d+)'", textos))
        self.assertEqual(metricas["Críticas"], "1")
        self.assertEqual(metricas["A vencer"], "1")
        self.assertIn(":red[:material/error:] Atraso crítico", textos)
        self.assertIn(":orange[:material/warning:] Prazo próximo", textos)
        app.session_state["qmax_abas_pendencias_cns_visao"] = "Toda a equipe"
        app.run()
        self.assertFalse(app.exception, app.exception)
        self.assertEqual(len(app.dataframe), 2)

    def _criar_cn_catalogo(self, numero, familia, descricao, codigo_linha):
        etapas = {
            nome: {"data_planejada": "NA", "responsavel_email": "admin@example.com"}
            for nome in ETAPAS_CN
        }
        return criar_cn(
            {
                "numero_cn": numero, "codigo_cn": f"C-{numero}", "familia": familia,
                "descricao": descricao, "codigo_linha": codigo_linha,
                "resumo_modificacao": "", "observacao": "",
                "responsavel_email": "admin@example.com", "criticidade": "Média",
            },
            etapas, "admin@example.com", self.database_url,
        )

    def _vinculo(self, cn_id):
        from database.master_data import CADASTROS

        with _engine_para_url(self.database_url).connect() as conexao:
            cn = conexao.execute(
                select(cn_registros.c.programa_id, cn_registros.c.produto_id,
                       cn_registros.c.linha_id).where(cn_registros.c.id == cn_id)
            ).one()
            nomes = []
            for chave, valor in zip(("programas", "produtos", "linhas"), cn):
                tabela = CADASTROS[chave].tabela
                nomes.append(None if valor is None else conexao.execute(
                    select(tabela.c.codigo).where(tabela.c.id == valor)
                ).scalar_one())
        return tuple(nomes)

    def test_data_version_changes_on_every_write(self):
        from database.cn_store import atualizar_etapa, versao_dados_cns

        antes = versao_dados_cns(self.database_url)
        self.assertEqual(antes, versao_dados_cns(self.database_url))  # estável sem gravação
        cn_id = self._criar_cn_catalogo("CN-V1", "GM BSUV", "BODY BSUV", "GM GEM-20M")
        depois_criar = versao_dados_cns(self.database_url)
        self.assertNotEqual(antes, depois_criar)
        etapa = carregar_cns(self.database_url).iloc[0]["etapas"][0]
        atualizar_etapa(cn_id, etapa["etapa"], "2026-12-31", None, "admin@example.com",
                        "admin@example.com", self.database_url,
                        motivo="Ajuste de prazo do teste")
        self.assertNotEqual(depois_criar, versao_dados_cns(self.database_url))

    def test_cn_links_to_master_data_and_unmatched_go_to_cleanup(self):
        ligada = self._criar_cn_catalogo("CN-L1", "GM BSUV", "BODY BSUV", "GM GEM-20M")
        geral = self._criar_cn_catalogo(
            "CN-L2", FAMILIA_REFERENCIA_GLOBAL, "GERAL", "afeta todas as familias"
        )
        solta = self._criar_cn_catalogo("CN-L3", "Família X", "Produto X", "GM GEM-20M")
        self.assertEqual(self._vinculo(ligada), ("GM BSUV", "BODY BSUV", "GM GEM-20M"))
        self.assertEqual(self._vinculo(geral), ("TODAS AS FAMILIAS", "GERAL", None))
        self.assertEqual(self._vinculo(solta), (None, None, "GM GEM-20M"))

        pendentes = listar_cns_sem_cadastro("admin@example.com", self.database_url)
        self.assertEqual(pendentes["CN"].tolist(), ["CN-L3"])
        self.assertEqual(pendentes.loc[0, "Não encontrado no cadastro"], "programa, produto")

        # Cadastrar o produto liga a CN pendente automaticamente.
        referencias = carregar_referencias_cns(self.database_url)
        salvar_referencias_cns(
            {"linhas": referencias["linhas"] + [
                {"familia": "Família X", "descricao": "Produto X", "codigo_linha": "GM GEM-20M"}
            ]},
            "admin@example.com", self.database_url, motivo="Novo produto",
        )
        self.assertEqual(self._vinculo(solta), ("FAMILIA X", "PRODUTO X", "GM GEM-20M"))
        self.assertTrue(listar_cns_sem_cadastro("admin@example.com", self.database_url).empty)

    def test_reference_removed_from_list_is_deactivated_not_deleted(self):
        from database.master_data import CADASTROS

        produtos = CADASTROS["produtos"].tabela
        with _engine_para_url(self.database_url).connect() as conexao:
            total = conexao.execute(select(func.count()).select_from(produtos)).scalar_one()
        salvar_referencias_cns(
            {"linhas": [{"familia": "GM BSUV", "descricao": "BODY BSUV",
                         "codigo_linha": "GM GEM-20M"}]},
            "admin@example.com", self.database_url, motivo="Lista reduzida",
        )
        self.assertEqual(
            [(l["familia"], l["descricao"]) for l in carregar_referencias_cns(self.database_url)["linhas"]],
            [("GM BSUV", "BODY BSUV")],
        )
        with _engine_para_url(self.database_url).connect() as conexao:
            self.assertEqual(
                conexao.execute(select(func.count()).select_from(produtos)).scalar_one(), total
            )
            desativacoes = conexao.execute(
                select(func.count()).select_from(auditoria).where(
                    auditoria.c.modulo == "CADASTROS",
                    auditoria.c.tipo_alteracao == "DESATIVAÇÃO",
                    auditoria.c.motivo == "Lista reduzida",
                )
            ).scalar_one()
        self.assertEqual(desativacoes, total - 1)
        # Voltar à lista reativa o produto.
        salvar_referencias_cns(
            {"linhas": [
                {"familia": "GM BSUV", "descricao": "BODY BSUV", "codigo_linha": "GM GEM-20M"},
                {"familia": "GM PKP", "descricao": "ROOF PKP", "codigo_linha": "GM PKP-51M"},
            ]},
            "admin@example.com", self.database_url, motivo="Produto retomado",
        )
        self.assertEqual(len(carregar_referencias_cns(self.database_url)["linhas"]), 2)

    def test_migration_links_existing_cns(self):
        cn_id = self._criar_cn_catalogo("CN-M1", "VW", "YAPP", "VW YAPP-15M")
        engine = _engine_para_url(self.database_url)
        with engine.begin() as conexao:
            for indice in ("ix_cn_registros_produto_id", "ix_cn_registros_linha_id"):
                conexao.exec_driver_sql(f"DROP INDEX {indice}")
            for coluna in ("programa_id", "produto_id", "linha_id"):
                conexao.exec_driver_sql(f"ALTER TABLE cn_registros DROP COLUMN {coluna}")
            conexao.execute(
                schema_migracoes.delete().where(
                    schema_migracoes.c.versao == "cn_registros_cadastros_v1"
                )
            )
        engine_modulo._inicializar_esquema_para_url.cache_clear()
        inicializar_banco(self.database_url)
        self.assertEqual(self._vinculo(cn_id), ("VW", "YAPP", "VW YAPP-15M"))

    def test_pending_items_are_ordered_by_urgency(self):
        dataframe = pd.DataFrame([{
            "numero_cn": "CN-9", "responsavel_email": "dono@x.com", "criticidade": "Alta",
            "etapas": [
                {"etapa": "A", "data_planejada": "2026-06-20", "data_conclusao": None,
                 "data_recebimento": None, "responsavel_email": "a@x.com"},
                {"etapa": "B", "data_planejada": "2026-06-06", "data_conclusao": None,
                 "data_recebimento": None, "responsavel_email": "b@x.com"},
                {"etapa": "C", "data_planejada": "NA", "data_conclusao": None,
                 "data_recebimento": None, "responsavel_email": "a@x.com"},
                {"etapa": "D", "data_planejada": "2026-06-12", "data_conclusao": None,
                 "data_recebimento": None, "responsavel_email": "A@X.com"},
                {"etapa": "E", "data_planejada": "2026-06-01", "data_conclusao": "2026-06-02",
                 "data_recebimento": None, "responsavel_email": "a@x.com"},
            ],
        }])
        tabela = _pendencias_cns(dataframe, date(2026, 6, 10))
        self.assertEqual(
            [
                (etapa, situacao, None if pd.isna(dias) else int(dias))
                for etapa, situacao, dias in zip(
                    tabela["Etapa"], tabela["Situação"], tabela["Dias"]
                )
            ],
            [("B", "CRÍTICA", -4), ("D", "A VENCER", 2), ("C", "SEM PRAZO", None),
             ("A", "NO PRAZO", 10)],
        )
        self.assertEqual(tabela.loc[1, "Responsável da etapa"], "a@x.com")

    def test_confirmation_escalation_emits_reminder_and_alert_after_72_hours(self):
        registros, _ = analisar_planilha_cns(criar_planilha_cns(None))
        registros[0]["responsavel_email"] = "admin@example.com"
        importar_cns(registros, "admin@example.com", self.database_url)
        with _engine_para_url(self.database_url).begin() as conexao:
            conexao.exec_driver_sql(
                "UPDATE cn_confirmacoes SET solicitada_em = ?",
                (datetime.now() - timedelta(hours=73),),
            )
        # Só os 2 avisos de confirmação: etapas sem prazo não geram mais
        # "PPAP pendente"/"Data BP pendente".
        self.assertEqual(processar_escalonamentos(self.database_url), 2)
        notificacoes = carregar_notificacoes(
            "admin@example.com",
            self.database_url,
            usuario="admin@example.com",
        )
        self.assertIn("CN sem confirmação — lembrete", notificacoes["Tipo"].tolist())
        self.assertIn("CN sem confirmação — alerta", notificacoes["Tipo"].tolist())
        lembretes_nao_lidos = carregar_notificacoes(
            "admin@example.com",
            self.database_url,
            usuario="admin@example.com",
            lida=False,
            busca="lembrete",
        )
        self.assertEqual(lembretes_nao_lidos["Tipo"].tolist(), [
            "CN sem confirmação — lembrete"
        ])


if __name__ == "__main__":
    unittest.main()
