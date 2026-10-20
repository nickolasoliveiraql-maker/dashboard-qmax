from datetime import date, datetime, timedelta
from io import BytesIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
import pandas as pd

from core.cn_management import (
    _contagens_status,
    _formatar_identificador_cn,
    _indicadores_dashboard,
    analisar_planilha_cns,
)
from database.calibration_store import (
    DATABASE_URL_SECRET,
    _engine_para_url,
    aprovar_solicitacao,
    criar_usuario,
    provisionar_administrador,
)
from database.cn_store import (
    ETAPAS_CN,
    administrar_responsavel,
    atualizar_etapa,
    carregar_auditoria,
    carregar_auditoria_administracao,
    carregar_cns,
    carregar_notificacoes,
    carregar_referencias_cns,
    carregar_todas_notificacoes_administracao,
    confirmar_recebimento,
    criar_cn,
    data_para_iso,
    excluir_cn,
    importar_cns,
    inicializar_banco,
    limpar_cns_importadas,
    listar_numeros_cns_importadas,
    listar_responsaveis_administracao,
    processar_escalonamentos,
    registrar_alerta_importacao,
    salvar_referencias_cns,
    salvar_responsavel,
    resumir_cns,
)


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


class CNManagementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = (
            "sqlite:///" + (Path(self.temp_dir.name) / "cn.db").as_posix()
        )
        self.env_patch = patch.dict(
            os.environ,
            {DATABASE_URL_SECRET: self.database_url},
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
        self.assertEqual(resultado, {"novas": 1, "duplicadas": 0})
        cns = carregar_cns(self.database_url)
        self.assertEqual(cns.iloc[0]["status"], "ATRASADO")
        self.assertIsNone(cns.iloc[0]["etapas"][0]["data_conclusao"])
        self.assertEqual(cns.iloc[0]["etapas"][0]["status_calculado"], "ATRASADO")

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
            ]
        }
        salvar_referencias_cns(
            referencias,
            "admin@example.com",
            self.database_url,
        )

        carregadas = carregar_referencias_cns(self.database_url)
        self.assertEqual(carregadas["familias"], ["Família A", "Família B"])
        self.assertEqual(
            carregadas["descricoes"],
            ["Descrição A", "Descrição B"],
        )
        self.assertEqual(
            carregadas["codigo_linha"]["descrição a"],
            "Linha automática",
        )
        self.assertEqual(carregadas["linhas"], referencias["linhas"])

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
        auditoria = carregar_auditoria(self.database_url)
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
            carregar_notificacoes("admin@example.com", self.database_url).iloc[0]["Tipo"],
            "CN Criada",
        )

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
        auditoria_antes = len(carregar_auditoria(self.database_url))
        notificacoes_antes = len(
            carregar_notificacoes("admin@example.com", self.database_url)
        )

        with patch(
            "database.cn_store.inicializar_banco",
            side_effect=AssertionError("The summary must not initialize or migrate the database."),
        ):
            self.assertEqual(resumir_cns(self.database_url), (1, 1))

        self.assertEqual(len(carregar_auditoria(self.database_url)), auditoria_antes)
        self.assertEqual(
            len(carregar_notificacoes("admin@example.com", self.database_url)),
            notificacoes_antes,
        )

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
        excluir_cn(cn_id, "admin@example.com", self.database_url)

        self.assertTrue(carregar_cns(self.database_url).empty)
        auditoria = carregar_auditoria_administracao(
            "admin@example.com",
            self.database_url,
        )
        exclusao = auditoria[auditoria["Tipo Alteração"] == "EXCLUSÃO"]
        self.assertEqual(len(exclusao), 1)
        self.assertEqual(exclusao.iloc[0]["CN"], "CN-DELETE")
        self.assertIn("Descrição a excluir", exclusao.iloc[0]["Valor Antigo"])
        self.assertTrue(
            carregar_todas_notificacoes_administracao(
                "admin@example.com",
                self.database_url,
            ).empty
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
            limpar_cns_importadas("admin@example.com", self.database_url),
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
        exclusoes = auditoria[
            auditoria["Tipo Alteração"] == "LIMPEZA DE IMPORTAÇÃO"
        ]
        self.assertEqual(len(exclusoes), 1)
        self.assertEqual(exclusoes.iloc[0]["CN"], "7")
        self.assertIn("CN-700", exclusoes.iloc[0]["Valor Antigo"])

    def test_cleanup_does_not_remove_manually_recreated_imported_number(self):
        registros, alertas = analisar_planilha_cns(criar_planilha_cns())
        self.assertEqual(alertas, [])
        registros[0]["responsavel_email"] = "admin@example.com"
        cn_id_importada = importar_cns(
            registros,
            "admin@example.com",
            self.database_url,
        )
        self.assertEqual(cn_id_importada, {"novas": 1, "duplicadas": 0})
        cn_importada = carregar_cns(self.database_url).iloc[0]
        excluir_cn(
            int(cn_importada["id"]),
            "admin@example.com",
            self.database_url,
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

        self.assertEqual(
            listar_numeros_cns_importadas(
                "admin@example.com",
                self.database_url,
            ),
            [],
        )
        self.assertEqual(
            limpar_cns_importadas("admin@example.com", self.database_url),
            0,
        )
        self.assertEqual(carregar_cns(self.database_url).iloc[0]["descricao"], "CN recriada manualmente")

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
            limpar_cns_importadas(
                "qualidade@example.com",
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
        self.assertEqual(resultado, {"novas": 2, "duplicadas": 0})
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
        auditoria = carregar_auditoria(self.database_url)
        self.assertIn("CONFIRMAÇÃO DE RECEBIMENTO", auditoria["Tipo Alteração"].tolist())
        self.assertIn("ALTERAÇÃO DE DATAS", auditoria["Tipo Alteração"].tolist())
        notificacoes = carregar_notificacoes("admin@example.com", self.database_url)
        self.assertIn("CN Criada", notificacoes["Tipo"].tolist())

    def test_confirmation_escalation_emits_reminder_and_alert_after_72_hours(self):
        registros, _ = analisar_planilha_cns(criar_planilha_cns(None))
        registros[0]["responsavel_email"] = "admin@example.com"
        importar_cns(registros, "admin@example.com", self.database_url)
        with _engine_para_url(self.database_url).begin() as conexao:
            conexao.exec_driver_sql(
                "UPDATE cn_confirmacoes SET solicitada_em = ?",
                (datetime.now() - timedelta(hours=73),),
            )
        self.assertEqual(processar_escalonamentos(self.database_url), 4)
        notificacoes = carregar_notificacoes("admin@example.com", self.database_url)
        self.assertIn("CN sem confirmação — lembrete", notificacoes["Tipo"].tolist())
        self.assertIn("CN sem confirmação — alerta", notificacoes["Tipo"].tolist())


if __name__ == "__main__":
    unittest.main()
