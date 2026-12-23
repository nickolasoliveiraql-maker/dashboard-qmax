import os
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import unquote

import openpyxl
import pandas as pd
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from core.cartoes_visual import PERIODO_12_MESES, filtrar_periodo, periodos, rotulo_mes
from core.qualidade_cartoes import (
    SECAO_ACOES,
    SECAO_KAIZEN,
    SECAO_LANCAR,
    SECAO_METAS,
    SECAO_PAINEL,
    buscar_texto,
    indicadores,
    preparar_fila,
    secoes_cartoes,
)
from database.audit_store import MODULO_QUALIDADE, auditoria
from database.cartoes_import import executar_importacao, planejar_importacao
from database.cartoes_store import (
    atualizar_cartao,
    cancelar_cartao,
    concluir_cartao,
    criar_cartao,
    email_cobranca,
    listar_cartoes,
    registrar_cobranca,
    resumir_cartoes,
    situacao_prazo,
    versao_dados_cartoes,
)
from database.colaboradores_sync import executar_sincronizacao, planejar_sincronizacao
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)
from database.master_data import criar_registro, desativar_registro, listar_registros
from tests.test_colaboradores_sync import exportacao, pessoa

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"
HOJE = date.today()


def _tela(email, perfil):
    from core.qualidade_cartoes import render_cartoes

    render_cartoes({"email": email, "perfil": perfil, "nome": "Teste"})


def _detalhe(email, perfil, numero):
    from core.qualidade_cartoes import SITUACAO_TODAS, _detalhe_cartao, preparar_fila
    from database.cartoes_store import listar_cartoes
    from datetime import date

    fila = preparar_fila(listar_cartoes(email), SITUACAO_TODAS, date.today())
    cartao = fila.set_index("Nº", drop=False).loc[numero].to_dict()
    _detalhe_cartao({"email": email, "perfil": perfil, "nome": "Teste"}, cartao)


def planilha_forms() -> bytes:
    livro = openpyxl.Workbook()
    aba = livro.active
    aba.title = "FORMS"
    aba.append([
        "Nome", "Registro", "QUEM É O LIDER DESSA PESSOA?", "Turno",
        "Data da realização do cartão Q-MAX?", "SEMANA", "MÊS", "ID",
        "Área observada (colocar todas as informações necessárias).",
        "Selecione a não conformidade:", "Descreva a ação realizada ou planejada:",
        "Setor responsável pela ação?", "Pessoa responsável pela ação?",
        "Prazo da ação (o prazo deve ser alinhado)?", "STATUS", "Situação Prazo",
        "PORCENTAGEM", "E-MAIL", "OBS dos departamento", "DATA DO ENVIO DO E-MAIL",
    ])
    linhas = [
        ["Carla Operadora", 300, "BRUNO LIDER", "2° turno", datetime(2026, 12, 3), 49,
         "NOVEMBRO", 1, "Linha 1", "Circuitos no chão", "Orientação", "MANUFATURA",
         "Helen", datetime(2026, 12, 10), "Aberto", "", 0.01, "E-MAIL ENVIADO",
         "Em andamento", datetime(2026, 12, 11)],
        ["Carla Operadora", 300, "BRUNO LIDER", "2º TURNO", datetime(2026, 11, 5), 45,
         "NOVEMBRO", 2, "Body", "Outro", "Treinamento", "Manufatura", "Luiz", None,
         "Concluído", "", 0.01, "OK", None, None],
        ["Pessoa Externa", 999, "", "Administrativo", datetime(2026, 10, 1), 40,
         "OUTUBRO", 3, "Corte", "Circuitos no chão", "Ajuste", "Manutenção", "Ana",
         datetime(2026, 10, 9), "Concluído", "", 0.01, "OK", None, None],
        ["Sem Setor", 300, "", "Administrativo", datetime(2026, 10, 2), 40,
         "OUTUBRO", 4, "X", "Circuitos no chão", "Y", None, "Z", None, "Aberto", "",
         0.01, "", None, None],
    ]
    for linha in linhas:
        aba.append(linha)
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


class CartoesTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "cq.db").as_posix()
        self.env_patch = patch.dict(
            os.environ,
            {DATABASE_URL_SECRET: self.database_url, REQUIRE_SHARED_DATABASE_SECRET: "false"},
        )
        self.env_patch.start()
        inicializar_esquema()
        provisionar_administrador("Admin", ADMIN, "SenhaSegura!123")
        for nome, email, perfil in (("Qualidade", QUALIDADE, "QUALIDADE"),
                                    ("Leitor", LEITOR, "LEITOR")):
            aprovar_solicitacao(criar_usuario(nome, email, "SenhaSegura!456"), ADMIN, perfil)
        plano = planejar_sincronizacao(exportacao([
            pessoa(100, "Ana Gerente"),
            pessoa(200, "Bruno Líder", supervisor="ANA GERENTE"),
            pessoa(300, "Carla Operadora", supervisor="ANA GERENTE", lider="BRUNO LIDER",
                   turno="2º TURNO"),
        ]), "rh.xlsx", ADMIN)
        executar_sincronizacao(plano, ADMIN)
        self.pessoas = {r["codigo"]: r for r in listar_registros("colaboradores", ADMIN)}
        self.setor = criar_registro(
            "setores", {"codigo": "MANUFATURA", "descricao": "Manufatura",
                        "email_cobranca": "manufatura@example.com"}, ADMIN)
        self.nc = criar_registro(
            "nao_conformidades", {"codigo": "CHAO", "descricao": "Circuitos no chão"}, ADMIN)
        self.outro = criar_registro(
            "nao_conformidades",
            {"codigo": "OUTRO", "descricao": "Outro", "exige_descricao": True}, ADMIN)

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def dados(self, **extra):
        return {
            "data_observacao": HOJE - timedelta(days=2),
            "observador_id": self.pessoas["300"]["id"],
            "area_observada": "Linha 1 - posto 3", "nc_id": self.nc,
            "acao": "Orientação ao operador", "setor_id": self.setor,
            "responsavel_acao": "Helen", "prazo": HOJE + timedelta(days=5), **extra,
        }

    def test_create_numbers_cards_and_snapshots_leader(self):
        self.assertEqual(criar_cartao(self.dados(), QUALIDADE), 1)
        self.assertEqual(criar_cartao(self.dados(), QUALIDADE), 2)
        cartao = listar_cartoes(LEITOR).set_index("Nº").loc[1]
        self.assertEqual(
            (cartao["Observador"], cartao["Líder"], cartao["Turno"], cartao["Situação"]),
            ("Carla Operadora", "Bruno Líder", "2º TURNO", "NO PRAZO"),
        )
        self.assertEqual((cartao["Ano"], cartao["Mês"]),
                         ((HOJE - timedelta(days=2)).year, (HOJE - timedelta(days=2)).month))

    def test_validation_rules_and_permissions(self):
        casos = [
            (self.dados(data_observacao=HOJE + timedelta(days=1)), "futura"),
            (self.dados(prazo=HOJE - timedelta(days=5)), "anterior"),
            (self.dados(prazo=None), "prazo"),
            (self.dados(nc_id=self.outro), "exige o detalhe"),
            (self.dados(acao="ok"), "ação"),
            (self.dados(area_observada=" "), "área observada"),
        ]
        for dados, mensagem in casos:
            with self.subTest(mensagem=mensagem):
                with self.assertRaisesRegex(ValueError, mensagem):
                    criar_cartao(dados, QUALIDADE)
        self.assertEqual(criar_cartao(self.dados(nc_id=self.outro, detalhe_nc="Fita solta"),
                                      QUALIDADE), 1)
        with self.assertRaises(PermissionError):
            criar_cartao(self.dados(), LEITOR)
        desativar_registro("setores", self.setor, ADMIN, motivo="Setor extinto")
        with self.assertRaisesRegex(ValueError, "inativo"):
            criar_cartao(self.dados(), QUALIDADE)

    def test_lifecycle_charge_conclude_cancel_and_audit(self):
        numero = criar_cartao(self.dados(prazo=HOJE), QUALIDADE)
        mensagem = email_cobranca(numero, QUALIDADE, hoje=HOJE + timedelta(days=1))
        self.assertEqual(mensagem["para"], "manufatura@example.com")
        self.assertIn("vencida", unquote(mensagem["link"]))
        registrar_cobranca(numero, QUALIDADE)
        registrar_cobranca(numero, QUALIDADE)
        with self.assertRaisesRegex(ValueError, "motivo"):
            atualizar_cartao(numero, {"prazo": HOJE + timedelta(days=3)}, QUALIDADE, motivo="")
        atualizar_cartao(numero, {"prazo": HOJE + timedelta(days=3)}, QUALIDADE,
                         motivo="Peça em compra")
        with self.assertRaisesRegex(ValueError, "evidência"):
            concluir_cartao(numero, QUALIDADE, evidencia="")
        concluir_cartao(numero, QUALIDADE, evidencia="Foto do posto organizado")
        cartao = listar_cartoes(LEITOR).set_index("Nº").loc[numero]
        self.assertEqual((cartao["Status"], cartao["Cobranças"], cartao["Situação"]),
                         ("CONCLUÍDO", 2, "CONCLUÍDA"))
        with self.assertRaisesRegex(ValueError, "abertos"):
            atualizar_cartao(numero, {"acao": "Outra ação"}, QUALIDADE, motivo="Correção")

        outro = criar_cartao(self.dados(), QUALIDADE)
        with self.assertRaisesRegex(ValueError, "motivo"):
            cancelar_cartao(outro, QUALIDADE, motivo="")
        cancelar_cartao(outro, QUALIDADE, motivo="Lançado em duplicidade")
        self.assertEqual(listar_cartoes(LEITOR, status="CANCELADO")["Nº"].tolist(), [outro])

        with engine_para_url(self.database_url).connect() as conexao:
            tipos = [linha.tipo_alteracao for linha in conexao.execute(
                select(auditoria.c.tipo_alteracao).where(
                    auditoria.c.modulo == MODULO_QUALIDADE,
                    auditoria.c.entidade_id == f"CQ-{numero}",
                ).order_by(auditoria.c.id)
            )]
        self.assertEqual(tipos[0], "CRIAÇÃO")
        self.assertEqual(tipos.count("COBRANÇA"), 4)  # 2 cobranças × 2 campos
        self.assertIn("CONCLUSÃO", tipos)

    def test_situation_rule(self):
        self.assertEqual(situacao_prazo("ABERTO", HOJE - timedelta(days=1), HOJE), "VENCIDA")
        self.assertEqual(situacao_prazo("ABERTO", HOJE, HOJE), "NO PRAZO")
        self.assertEqual(situacao_prazo("ABERTO", None, HOJE), "SEM PRAZO")
        self.assertEqual(situacao_prazo("CONCLUÍDO", None, HOJE), "CONCLUÍDA")

    def test_history_import_normalizes_and_is_repeatable(self):
        with self.assertRaises(PermissionError):
            planejar_importacao(planilha_forms(), "forms.xlsx", QUALIDADE)
        plano = planejar_importacao(planilha_forms(), "forms.xlsx", ADMIN)
        mensagens = " | ".join(plano.tabela_pendencias()["Mensagem"])
        self.assertIn("Sem setor responsável", mensagens)
        self.assertIn("1 cartão(ões) com a coluna MÊS diferente", mensagens)
        resultado = executar_importacao(plano, ADMIN)
        self.assertEqual(resultado["cartoes"], 3)
        self.assertEqual(resultado["setores"], 1)  # Manutenção (Manufatura já existia)
        tabela = listar_cartoes(LEITOR).set_index("Nº")
        self.assertEqual(tabela.loc[1, "Mês"], 12)  # vale a data, não o MÊS digitado
        self.assertEqual(tabela.loc[1, "Turno"], "2º TURNO")
        self.assertEqual(tabela.loc[2, "Turno"], "2º TURNO")
        self.assertEqual(tabela.loc[1, "Líder"], "Bruno Líder")
        self.assertEqual(tabela.loc[1, "Cobranças"], 1)
        self.assertEqual(tabela.loc[1, "Resposta do setor"], "Em andamento")
        self.assertEqual(tabela.loc[2, "Situação"], "CONCLUÍDA")
        self.assertEqual(tabela.loc[3, "Observador"], "Pessoa Externa")
        self.assertEqual(tabela.loc[3, "Setor"], "Manutenção")
        self.assertEqual(
            {r["descricao"] for r in listar_registros("nao_conformidades", ADMIN)},
            {"Circuitos no chão", "Outro"},
        )
        self.assertEqual(planejar_importacao(planilha_forms(), "forms.xlsx", ADMIN).existentes, 3)

    def test_screens(self):
        criar_cartao(self.dados(), QUALIDADE)
        leitor = AppTest.from_function(_tela, args=(LEITOR, "LEITOR"), default_timeout=30)
        leitor.run()
        self.assertFalse(leitor.exception, leitor.exception)
        self.assertEqual(secoes_cartoes({"perfil": "LEITOR"}),
                         [SECAO_PAINEL, SECAO_ACOES, SECAO_METAS, SECAO_KAIZEN])
        self.assertIn("Ações abertas", " ".join(m.value for m in leitor.markdown))
        leitor.session_state["qmax_abas_cartoes"] = SECAO_ACOES
        leitor.run()
        self.assertFalse(leitor.exception, leitor.exception)
        self.assertIn("Nenhuma ação vencida", leitor.success[0].value)
        leitor.session_state["cq_situacao"] = "NO PRAZO"
        leitor.run()
        self.assertEqual(len(leitor.dataframe), 1)
        detalhe = AppTest.from_function(_detalhe, args=(LEITOR, "LEITOR", 1), default_timeout=30)
        detalhe.run()
        self.assertFalse(detalhe.exception, detalhe.exception)
        self.assertEqual(len(detalhe.tabs), 0)  # leitor vê, mas não trata

        app = AppTest.from_function(_tela, args=(QUALIDADE, "QUALIDADE"), default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)
        app.session_state["qmax_abas_cartoes"] = SECAO_LANCAR
        app.run()
        app.text_input(key="cq_matricula").input("300").run()
        self.assertIn("Bruno Líder", app.success[0].value)
        app.text_input[1].input("Posto 7")  # área observada
        app.text_area[0].input("Reorganização do posto")
        app.text_input[3].input("Helen")  # responsável
        next(b for b in app.button if b.label == "Lançar cartão").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("Cartão nº 2 lançado", app.success[0].value)
        self.assertEqual(sorted(listar_cartoes(LEITOR)["Nº"].tolist()), [1, 2])

        tratar = AppTest.from_function(_detalhe, args=(QUALIDADE, "QUALIDADE", 1),
                                       default_timeout=30)
        tratar.run()
        self.assertFalse(tratar.exception, tratar.exception)
        self.assertIn(":material/check: Concluir", [t.label for t in tratar.tabs])
        tratar.text_area(key="cq_conc_evid_1").input("Foto do posto").run()
        tratar.button(key="cq_conc_btn_1").click().run()
        self.assertFalse(tratar.exception, tratar.exception)
        self.assertEqual(listar_cartoes(LEITOR, status="CONCLUÍDO")["Nº"].tolist(), [1])

    def test_queue_summary_and_periods(self):
        atrasado = criar_cartao(self.dados(
            data_observacao=HOJE - timedelta(days=60), prazo=HOJE - timedelta(days=40)), QUALIDADE)
        recente = criar_cartao(self.dados(
            data_observacao=HOJE - timedelta(days=9), prazo=HOJE - timedelta(days=3)), QUALIDADE)
        criar_cartao(self.dados(prazo=HOJE), QUALIDADE)
        self.assertEqual(resumir_cartoes(), (3, 2))
        versao = versao_dados_cartoes()
        registrar_cobranca(recente, QUALIDADE)
        self.assertNotEqual(versao_dados_cartoes(), versao)

        tabela = listar_cartoes(LEITOR)
        fila = preparar_fila(tabela, "VENCIDA", HOJE)
        self.assertEqual(fila["Nº"].tolist(), [atrasado, recente])  # mais antiga primeiro
        self.assertEqual(fila["Dias de atraso"].tolist(), [40, 3])
        self.assertEqual(preparar_fila(tabela, "NO PRAZO", HOJE)["Dias de atraso"].count(), 0)
        self.assertEqual(indicadores(tabela), {"total": 3, "abertos": 3, "vencidos": 2,
                                               "sem_prazo": 0, "concluidos": 0})
        self.assertEqual(len(buscar_texto(tabela, "bruno LÍDER")), 3)
        self.assertTrue(buscar_texto(tabela, "inexistente").empty)
        mes = rotulo_mes(pd.Period(HOJE - timedelta(days=60), freq="M"))
        self.assertIn(mes, periodos(tabela))
        self.assertEqual(filtrar_periodo(tabela, mes, HOJE)["Nº"].tolist(), [atrasado])
        self.assertEqual(len(filtrar_periodo(tabela, PERIODO_12_MESES, HOJE)), 3)
        self.assertTrue(
            filtrar_periodo(tabela, PERIODO_12_MESES, HOJE + timedelta(days=800)).empty)
        self.assertTrue(preparar_fila(tabela.iloc[0:0], "VENCIDA", HOJE).empty)


if __name__ == "__main__":
    unittest.main()
