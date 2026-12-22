from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import BytesIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
import pandas as pd
from streamlit.testing.v1 import AppTest

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.arranque_import import ler_relatorio, planilha_ftq_plan, turno_do_nome
from database.arranque_store import (
    atualizar_projeto,
    carregar_arranque,
    carregar_curva_real,
    criar_projeto,
    gravar_producao,
    lancar_producao,
    mudar_situacao,
    normalizar_pn,
    planejar_producao,
    tabela_curva,
    teorica_de,
)
from database.audit_store import auditoria
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
    obter_engine,
)

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"
MOTIVO = "Ajuste combinado"
EXEMPLO = {  # exemplo do documento EAEW_0-3_CS_POR_00-51, com o fator D
    "nome": "Body 01 MY27.5", "data_inicio": date(2027, 1, 4), "ftq_semelhante": "50000",
    "cond_a": "A.2", "cond_b": "B.3", "cond_c": "C.1", "cond_d": "D.3", "dias": 40,
    "pns": ["84 123 456", "84123457"],
}


INICIO = date.today() - timedelta(days=10)


def relatorio(dias, *, extra=None, cabecalho=("Data", "Real production")) -> bytes:
    """Relatório da engenharia no layout real: título, cabeçalho (linha 4),
    sub-cabeçalho e a tabela diária (Data na coluna A, produção real na H)."""
    livro = openpyxl.Workbook()
    aba = livro.active
    aba.title = "GRÁFICO 1º TURNO"
    aba["H1"], aba["H2"] = "VEÍCULO: BODY 01", "TURNO: 1º TURNO"
    aba["A4"], aba["G4"], aba["H4"], aba["I4"] = cabecalho[0], "Planned production", \
        cabecalho[1], "Real \nPacked"
    aba["K5"], aba["L5"] = "Planned", "Real"
    for linha, (quando, pecas) in enumerate(dias, start=6):
        aba.cell(linha, 1, datetime.combine(quando, time()))
        aba.cell(linha, 7, 93.15)  # G: Planned production
        if pecas is not None:
            aba.cell(linha, 8, pecas)
    for celula, valor in (extra or {}).items():
        aba[celula] = valor
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


class RelatorioEngenhariaTests(unittest.TestCase):
    def test_reads_daily_table_by_header_names(self):
        d = date(2027, 1, 4)
        lido = ler_relatorio(relatorio([(d, 180), (d + timedelta(days=1), 0),
                                        (d + timedelta(days=2), None)]))
        self.assertEqual(lido.producao, {d: 180, d + timedelta(days=1): 0})
        self.assertEqual((lido.sem_valor, lido.veiculo, lido.linha_cabecalho), (1, "BODY 01", 4))
        self.assertEqual(ler_relatorio(relatorio([(d, 180.0)])).producao, {d: 180})

    def test_rejects_invalid_values(self):
        d = date(2027, 1, 4)
        casos = {
            "erro do Excel": relatorio([(d, "#REF!")]),
            "inteiro": relatorio([(d, 12.5)]),
            "inteiro de peças": relatorio([(d, -3)]),
            "não é número": relatorio([(d, "muitas")]),
            "duas vezes": relatorio([(d, 1), (d, 2)]),
            "Real production": relatorio([(d, 1)], cabecalho=("Data", "Produção")),
            "data inválida": relatorio([(d, 1)], extra={"A7": "texto", "H7": 3}),
            "Excel": b"isto nao e um xlsx",
            "vazio": b"",
        }
        for trecho, conteudo in casos.items():
            with self.subTest(trecho), self.assertRaisesRegex(ValueError, trecho):
                ler_relatorio(conteudo)

    def test_planned_production_and_ftq_plan_sheet(self):
        from core.arranque_calculo import curva_teorica, ftq_plan

        d = date(2027, 1, 4)
        conteudo = relatorio([(d, None), (d + timedelta(days=1), None)],
                             extra={"G6": 11.5 * 8.1, "G7": "#REF!"})
        lido = ler_relatorio(conteudo)
        self.assertEqual(lido.planejado, {d: Decimal("93.15"), d + timedelta(days=1): None})
        teorica = curva_teorica(50000, "A.2", "B.3", "C.1", "D.3", 1)
        linhas = ftq_plan(teorica, d, {}, lido.planejado)
        livro = openpyxl.load_workbook(BytesIO(planilha_ftq_plan(linhas, "1º", "Body 01")))
        aba = livro.active
        self.assertEqual([c.value for c in aba[4]],
                         ["Data", "Dia da curva", "Turno", "Produção planejada", "Meta (PPM)",
                          "FTQ Plan (defeitos)"])
        self.assertEqual([c.value for c in aba[5]][1:],
                         [1, "1º", 93.15, 360000.0, 33.534])
        self.assertEqual([c.value for c in aba[6]][1:], [None, "1º", None, None, None])

    def test_shift_from_file_name(self):
        self.assertEqual(turno_do_nome(
            "01-Curva de ArranqueOK- Projeto Body 01 1ºT 04-01 - MY27.5.xlsm"), "1º")
        self.assertEqual(turno_do_nome(
            "02-Curva de Arranque OK- Projeto Body 1 2º T 04-01 - MY27.5.xlsm"), "2º")
        self.assertEqual(turno_do_nome("Curva 3° turno.xlsx"), "3º")
        self.assertIsNone(turno_do_nome("Curva Body 01 MY27.5.xlsm"))


def _tela(email, perfil):
    from core.arranque import tela_curva_arranque

    tela_curva_arranque({"email": email, "perfil": perfil, "nome": "Teste"})


class ArranqueTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "arr.db").as_posix()
        self.env_patch = patch.dict(os.environ, {
            DATABASE_URL_SECRET: self.database_url, REQUIRE_SHARED_DATABASE_SECRET: "false"})
        self.env_patch.start()
        inicializar_esquema()
        provisionar_administrador("Admin", ADMIN, "SenhaSegura!123")
        for nome, email, perfil in (("Qualidade", QUALIDADE, "QUALIDADE"),
                                    ("Leitor", LEITOR, "LEITOR")):
            aprovar_solicitacao(criar_usuario(nome, email, "SenhaSegura!456"), ADMIN, perfil)

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def projeto(self, nome=EXEMPLO["nome"]):
        return next(p for p in carregar_arranque(LEITOR) if p["nome"] == nome)

    def test_create_stores_exact_inputs_and_recomputes_curve(self):
        criar_projeto({**EXEMPLO, "ftq_semelhante": 50000.0}, QUALIDADE)
        projeto = self.projeto()
        self.assertEqual(projeto["ftq_semelhante"], "50000")
        self.assertEqual(projeto["pns"], ["84123456", "84123457"])
        self.assertEqual(projeto["melhoria_manual"], "")
        teorica = teorica_de(projeto)
        self.assertEqual((teorica.inicial, teorica.final), (Decimal(360000), Decimal(32500)))
        tabela = tabela_curva(teorica)
        self.assertEqual(len(tabela), 40)
        self.assertEqual(tabela["Meta"].iloc[1], Decimal(343625))

    def test_manual_improvement_is_exact(self):
        criar_projeto({**EXEMPLO, "melhoria_manual": "0.125", "dias": 25}, QUALIDADE)
        teorica = teorica_de(self.projeto())
        self.assertEqual(self.projeto()["melhoria_manual"], "0.125")
        self.assertEqual((teorica.curva, teorica.final), (4, Decimal(43750)))
        self.assertTrue(teorica.melhoria_manual)

    def test_validation(self):
        casos = {
            "PN": {"pns": [" ", ""]},
            "nome": {"nome": "ab"},
            "dias": {"dias": 22},
            "maior que zero": {"ftq_semelhante": "0"},
            "desconhecida": {"cond_b": "B.9"},
            "condição D": {"cond_d": ""},
            "melhoria": {"melhoria_manual": "1"},
            "data": {"data_inicio": None},
        }
        for trecho, alteracao in casos.items():
            with self.subTest(trecho), self.assertRaisesRegex(ValueError, trecho):
                criar_projeto({**EXEMPLO, **alteracao}, QUALIDADE)
        criar_projeto(EXEMPLO, QUALIDADE)
        with self.assertRaisesRegex(ValueError, "Já existe"):
            criar_projeto({**EXEMPLO, "nome": "body 01 my27.5"}, QUALIDADE)
        with self.assertRaises(PermissionError):
            criar_projeto({**EXEMPLO, "nome": "Outro"}, LEITOR)
        self.assertEqual(normalizar_pn(" 84 12\t3 "), "84123")

    def test_edit_pns_and_situation_with_audit(self):
        projeto_id = criar_projeto(EXEMPLO, QUALIDADE)
        with self.assertRaisesRegex(ValueError, "motivo"):
            atualizar_projeto(projeto_id, {"dias": 30}, QUALIDADE, motivo="")
        mudou = atualizar_projeto(projeto_id, {"dias": 30, "pns": ["84123456", "99"]},
                                  QUALIDADE, motivo=MOTIVO)
        self.assertEqual(mudou, 2)
        projeto = self.projeto()
        self.assertEqual((projeto["dias"], projeto["pns"]), (30, ["84123456", "99"]))
        self.assertEqual(teorica_de(projeto).curva, 3)
        # PN que saiu e voltou reaproveita a linha (sem duplicar)
        atualizar_projeto(projeto_id, {"pns": ["84123457", "84123456"]}, QUALIDADE, motivo=MOTIVO)
        self.assertEqual(self.projeto()["pns"], ["84123456", "84123457"])
        self.assertEqual(atualizar_projeto(projeto_id, dict(EXEMPLO, dias=30), QUALIDADE,
                                           motivo=MOTIVO), 0)
        mudar_situacao(projeto_id, False, QUALIDADE, motivo="Arranque finalizado")
        with self.assertRaisesRegex(ValueError, "encerrado"):
            atualizar_projeto(projeto_id, {"dias": 40}, QUALIDADE, motivo=MOTIVO)
        mudar_situacao(projeto_id, True, QUALIDADE, motivo="Reaberto por engano")
        with self.assertRaises(PermissionError):
            mudar_situacao(projeto_id, False, LEITOR, motivo=MOTIVO)
        with obter_engine().connect() as conexao:
            tipos = [linha.tipo_alteracao for linha in conexao.execute(
                auditoria.select().where(auditoria.c.entidade_id == f"ARR-{projeto_id}"))]
        self.assertEqual(set(tipos), {"CRIAÇÃO", "EDIÇÃO", "ENCERRAMENTO", "REABERTURA"})

    # -- A3: produção e FTQ real ------------------------------------------------

    def _projeto_hoje(self, **extra):
        return criar_projeto({**EXEMPLO, "data_inicio": INICIO, "pns": ["52203342"], **extra},
                             QUALIDADE)

    def test_report_import_sums_shifts_and_replaces_manual_entry(self):
        projeto_id = self._projeto_hoje()
        d1, d2, antes = INICIO, INICIO + timedelta(days=1), INICIO - timedelta(days=1)
        lancar_producao(projeto_id, d1, "2º", 50, QUALIDADE)
        plano = planejar_producao(projeto_id, relatorio([(antes, 10), (d1, 200), (d2, 0),
                                                         (d2 + timedelta(days=1), None)]),
                                  "02-Curva 2º T.xlsm", "2º", QUALIDADE)
        self.assertEqual((plano.novos, plano.antes_do_inicio, plano.sem_valor), ([d2], 1, 1))
        self.assertEqual(plano.alterados, [(d1, 50, 200, "MANUAL")])
        self.assertEqual(gravar_producao(plano, QUALIDADE), 2)
        gravar_producao(planejar_producao(projeto_id, relatorio([(d1, 300)]), "01.xlsm", "1º",
                                          QUALIDADE), QUALIDADE)
        dados = carregar_curva_real(projeto_id, LEITOR)
        self.assertEqual(dados["pecas"], {d1: 500, d2: 0})
        self.assertEqual(set(dados["producao"]["Origem"]), {"RELATÓRIO"})
        # reimportar o mesmo arquivo não muda nada
        replano = planejar_producao(projeto_id, relatorio([(d1, 200), (d2, 0)]), "x.xlsm", "2º",
                                    QUALIDADE)
        self.assertEqual((replano.novos, replano.alterados, replano.iguais), ([], [], 2))
        self.assertEqual(gravar_producao(replano, QUALIDADE), 0)
        with obter_engine().connect() as conexao:
            campos = [linha.campo for linha in conexao.execute(
                auditoria.select().where(auditoria.c.entidade_id == f"ARR-{projeto_id}"))]
        self.assertIn(f"Produção {d1:%d/%m/%Y} 2º turno", campos)
        # produção planejada (coluna G) gravada por turno, a partir do início
        planejado = carregar_curva_real(projeto_id, LEITOR)["planejado"]
        self.assertEqual(planejado[d1], {"1º": Decimal("93.15"), "2º": Decimal("93.15")})
        self.assertNotIn(antes, planejado)
        # mudar só o planejado também conta como mudança
        replano = planejar_producao(projeto_id, relatorio([(d1, 200), (d2, 0)],
                                                          extra={"G6": "#REF!"}),
                                    "x.xlsm", "2º", QUALIDADE)
        self.assertEqual((replano.alterados, replano.planejado_mudou), ([], 1))
        self.assertEqual(gravar_producao(replano, QUALIDADE), 0)
        self.assertIsNone(carregar_curva_real(projeto_id, LEITOR)["planejado"][d1]["2º"])

    def test_manual_entry_rules(self):
        projeto_id = self._projeto_hoje()
        lancar_producao(projeto_id, INICIO, "1º", 120, QUALIDADE)
        with self.assertRaisesRegex(ValueError, "motivo"):
            lancar_producao(projeto_id, INICIO, "1º", 130, QUALIDADE)
        lancar_producao(projeto_id, INICIO, "1º", 130, QUALIDADE, motivo=MOTIVO)
        lancar_producao(projeto_id, INICIO, "1º", 130, QUALIDADE)  # igual: nada muda
        self.assertEqual(carregar_curva_real(projeto_id, LEITOR)["pecas"], {INICIO: 130})
        casos = {"futura": dict(data=date.today() + timedelta(days=1)),
                 "anterior ao início": dict(data=INICIO - timedelta(days=1)),
                 "turno": dict(turno="4º"), "inteiro": dict(pecas=-1)}
        for trecho, alteracao in casos.items():
            argumentos = {"data": INICIO, "turno": "1º", "pecas": 1, **alteracao}
            with self.subTest(trecho), self.assertRaisesRegex(ValueError, trecho):
                lancar_producao(projeto_id, argumentos["data"], argumentos["turno"],
                                argumentos["pecas"], QUALIDADE, motivo=MOTIVO)
        with self.assertRaises(PermissionError):
            lancar_producao(projeto_id, INICIO, "2º", 1, LEITOR)
        mudar_situacao(projeto_id, False, QUALIDADE, motivo="Arranque finalizado")
        with self.assertRaisesRegex(ValueError, "encerrado"):
            lancar_producao(projeto_id, INICIO, "2º", 1, QUALIDADE)

    def test_defects_by_project_pn_and_production_day(self):
        from database.ftq_store import executar_importacao, planejar_importacao
        from tests.test_ftq import linha, planilha

        projeto_id = self._projeto_hoje(pns=["52203342"])
        dia = datetime.combine(INICIO, time())
        def defeito(jit, quando, pn="52203342", local="FTQ - ROB"):
            item = linha(jit, deteccao=quando)
            item[3], item[5] = pn, local
            return item
        exportacao = planilha([
            defeito(1, dia + timedelta(hours=9)),                       # 1º turno do dia 1
            defeito(2, dia + timedelta(hours=26), local="GATE"),        # 02:00 do dia 2 → dia 1
            defeito(3, dia + timedelta(hours=30), pn="5220 3342"),      # 06:00 do dia 2
            defeito(4, dia + timedelta(hours=10), pn="99999999"),       # outro PN: fora
            defeito(5, dia - timedelta(hours=20)),                      # antes do início: fora
        ])
        executar_importacao(planejar_importacao(exportacao, "ftq.xlsx", QUALIDADE), QUALIDADE)
        dados = carregar_curva_real(projeto_id, LEITOR)
        self.assertEqual(dados["defeitos"], {INICIO: 2, INICIO + timedelta(days=1): 1})
        self.assertEqual(dados["locais"], {"FTQ - ROB": 2, "GATE": 1})
        self.assertEqual(dados["virada"], time(5, 30))

    def test_production_screen(self):
        projeto_id = self._projeto_hoje()
        app = self._app()
        self.assertIn("Ainda sem produção", app.info[0].value)
        app.number_input(key=f"arr_man_pecas_{projeto_id}_0").set_value(400)
        app.selectbox(key=f"arr_man_turno_{projeto_id}_0").set_value("1º")
        app.date_input(key=f"arr_man_data_{projeto_id}_0").set_value(INICIO).run()
        app.button(key=f"arr_man_btn_{projeto_id}").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("lançada", app.success[0].value)
        textos = " ".join(m.value for m in app.markdown)
        self.assertIn("Dias dentro da meta", textos)
        self.assertEqual(len(app.dataframe), 2)  # farol em defeitos + metas
        farol = app.dataframe[0].value
        self.assertEqual(list(farol["Situação"]), ["🟢 Atende"])
        # 360 000 PPM × 400 peças ÷ 10⁶ = 144 defeitos permitidos
        self.assertEqual(list(farol["Permitidos no dia"]), ["144,00"])
        self.assertEqual(list(farol["Permitidos 1º"]), ["144,00"])
        # a visão em PPM continua disponível
        app.segmented_control(key=f"arr_modo_{projeto_id}").set_value("📈 PPM").run()
        self.assertFalse(app.exception, app.exception)
        self.assertEqual(list(app.dataframe[0].value["Meta (PPM)"]), ["360.000,00"])
        self.assertIn("Dias com produção", " ".join(m.value for m in app.markdown))

    def test_ftq_plan_section(self):
        def tela(projeto):
            from datetime import timedelta
            from decimal import Decimal
            from types import SimpleNamespace

            from core.arranque import _ftq_plan

            plano = SimpleNamespace(turno="2º", planejado={
                projeto["data_inicio"]: Decimal("124.8"),
                projeto["data_inicio"] + timedelta(days=1): None})
            _ftq_plan(projeto, plano, {"pecas": {}}, "02-Curva 2º T.xlsm")

        criar_projeto(EXEMPLO, QUALIDADE)
        app = AppTest.from_function(tela, args=(self.projeto(),), default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)
        tabela = app.dataframe[0].value
        self.assertEqual(list(tabela["FTQ Plan (defeitos)"]), ["44,93", "—"])
        self.assertIn("1 dia(s) com produção planejada inválida", app.caption[0].value)
        self.assertEqual(len(app.get("download_button")), 1)

    def test_reader_sees_red_light_and_alert(self):
        projeto_id = self._projeto_hoje()
        lancar_producao(projeto_id, INICIO, "1º", 1, QUALIDADE)
        with patch("core.arranque.carregar_curva_real", return_value={
                "pecas": {INICIO: 1}, "pecas_turno": {INICIO: {"1º": 1}}, "planejado": {},
                "defeitos": {INICIO: 1}, "locais": {"GATE": 1},
                "virada": time(5, 30), "producao": pd.DataFrame(
                    columns=["Data", "Turno", "Peças", "Origem", "Arquivo"])}):
            app = self._app(LEITOR, "LEITOR")
        self.assertIn("não deve avançar", app.error[0].value)
        self.assertEqual(list(app.dataframe[0].value["Situação"]), ["🔴 Acima da meta"])
        self.assertIn("GATE 1", " ".join(c.value for c in app.caption))

    def _app(self, email=QUALIDADE, perfil="QUALIDADE"):
        app = AppTest.from_function(_tela, args=(email, perfil), default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)
        return app

    def test_screen_create_and_show_curve(self):
        app = self._app()
        self.assertIn("Cadastre o primeiro", app.info[0].value)
        botao = app.button(key="arr_novo_btn")
        self.assertTrue(botao.disabled)
        app.text_input(key="arr_novo_0_nome").set_value("Body 02")
        app.multiselect(key="arr_novo_0_pns").set_value(["84123456"])
        app.number_input(key="arr_novo_0_ftq").set_value(50000.0)
        for campo, valor in (("cond_a", "A.2"), ("cond_b", "B.3"), ("cond_c", "C.1"),
                             ("cond_d", "D.3")):
            app.selectbox(key=f"arr_novo_0_{campo}").set_value(valor)
        app.run()
        self.assertIn("360.000 PPM", " ".join(c.value for c in app.caption))
        app.button(key="arr_novo_btn").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("Body 02 cadastrado", app.success[0].value)
        textos = " ".join(m.value for m in app.markdown)
        self.assertIn("360.000 PPM", textos)
        self.assertIn("32.500 PPM", textos)
        self.assertEqual(teorica_de(self.projeto("Body 02")).inicial, Decimal(360000))

    def test_manual_improvement_on_screen(self):
        criar_projeto(EXEMPLO, QUALIDADE)
        app = self._app()
        projeto_id = self.projeto()["id"]
        app.toggle(key=f"arr_ed_{projeto_id}_0_auto").set_value(False).run()
        app.number_input(key=f"arr_ed_{projeto_id}_0_manual").set_value(50.0)
        app.text_input(key=f"arr_ed_mot_{projeto_id}_0").set_value(MOTIVO).run()
        app.button(key=f"arr_ed_btn_{projeto_id}").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertEqual(self.projeto()["melhoria_manual"], "0.5")
        self.assertIn("25.000 PPM", " ".join(m.value for m in app.markdown))

    def test_reader_sees_curve_without_management(self):
        criar_projeto(EXEMPLO, QUALIDADE)
        app = self._app(LEITOR, "LEITOR")
        self.assertEqual([e.label for e in app.expander],
                         ["📋 Meta de cada dia de produção (40 dias)"])
        self.assertEqual(len(app.get("plotly_chart")), 1)
        vazio = AppTest.from_function(_tela, args=(LEITOR, "LEITOR"), default_timeout=30)
        with patch("core.arranque.carregar_arranque", return_value=[]):
            vazio.run()
        self.assertFalse(vazio.exception, vazio.exception)


if __name__ == "__main__":
    unittest.main()
