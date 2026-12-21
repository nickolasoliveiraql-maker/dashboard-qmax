import os
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.cartoes_store import cancelar_cartao, criar_cartao
from database.colaboradores_sync import executar_sincronizacao, planejar_sincronizacao
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)
from database.master_data import criar_registro, listar_registros
from database.metas_store import (
    adicionar_gestor,
    ajustar_target,
    atualizar_gestor,
    calcular_target,
    definir_meta_mensal,
    distribuir,
    evolucao_anual,
    semanas_do_mes,
)
from tests.test_colaboradores_sync import exportacao, pessoa

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"
HOJE = date.today()


def _tela(email, perfil):
    from core.qualidade_cartoes import _tela_metas

    _tela_metas({"email": email, "perfil": perfil, "nome": "Teste"})


class MetasTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "mt.db").as_posix()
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
        executar_sincronizacao(planejar_sincronizacao(exportacao([
            pessoa(100, "Ana Gerente"),
            pessoa(200, "Bruno Lider", supervisor="ANA GERENTE"),
            pessoa(300, "Carla", supervisor="ANA GERENTE", lider="BRUNO LIDER"),
            pessoa(400, "Davi", supervisor="ANA GERENTE", lider="BRUNO LIDER",
                   situacao="BE - Auxilio Doença"),
            pessoa(500, "Eva Gerente"),
            pessoa(600, "F1", supervisor="EVA GERENTE"),
            pessoa(700, "F2", supervisor="EVA GERENTE"),
            pessoa(800, "F3", supervisor="EVA GERENTE"),
        ]), "rh.xlsx", ADMIN), ADMIN)
        self.p = {r["codigo"]: r["id"] for r in listar_registros("colaboradores", ADMIN)}
        self.setor = criar_registro("setores", {"codigo": "MANUF", "descricao": "Manufatura"}, ADMIN)
        self.nc = criar_registro("nao_conformidades", {"codigo": "NC1", "descricao": "Chão"}, ADMIN)
        definir_meta_mensal(HOJE.year, 100, QUALIDADE, motivo="Meta do ano")
        self.ana = adicionar_gestor(self.p["100"], "GERENTE", 2, QUALIDADE)
        self.eva = adicionar_gestor(self.p["500"], "GERENTE", 1, QUALIDADE)
        self.bruno = adicionar_gestor(self.p["200"], "LÍDER", 1, QUALIDADE)

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def cartao(self, observador, data=HOJE):
        return criar_cartao({
            "data_observacao": data, "observador_id": self.p[observador],
            "area_observada": "Linha 1", "nc_id": self.nc, "acao": "Orientação feita",
            "setor_id": self.setor, "responsavel_acao": "Helen", "prazo": HOJE + timedelta(days=3),
        }, QUALIDADE)

    def painel(self, usuario=LEITOR):
        tabela = calcular_target(usuario, HOJE.year, HOJE.month)["tabela"]
        return tabela.set_index("Gestor")

    def test_pure_rules(self):
        semanas = semanas_do_mes(2026, 2)
        self.assertEqual(sum(d for _, d in semanas), 20)  # fev/2026: 20 dias úteis
        self.assertEqual(semanas[0][0], 5)  # 1/fev/2026 é domingo da semana ISO 5
        self.assertEqual(distribuir(100, {"a": 4, "b": 3, "c": 0}),
                         {"a": 100 * 4 / 7, "b": 100 * 3 / 7, "c": 0.0})
        self.assertEqual(distribuir(100, {"a": 0}), {"a": 0.0})

    def test_target_uses_active_team_and_credits_cards(self):
        self.cartao("300")  # Carla: equipe da Ana (supervisor) e do Bruno (líder)
        self.cartao("100")  # a própria Ana
        cancelar_cartao(self.cartao("300"), QUALIDADE, motivo="Lançado em duplicidade")
        if HOJE.day > 1:  # mesmo mês, outro dia
            self.cartao("300", HOJE - timedelta(days=1))
        self.cartao("600", HOJE.replace(day=1) - timedelta(days=1))  # mês anterior
        painel = self.painel()
        extra = 1 if HOJE.day > 1 else 0
        # Ana: Bruno e Carla ativos (Davi afastado fica fora) → M.O 2, fator 4.
        self.assertEqual(painel.loc["Ana Gerente", "M.O"], 2)
        self.assertEqual(painel.loc["Eva Gerente", "M.O"], 3)
        self.assertAlmostEqual(painel.loc["Ana Gerente", "Target"], round(100 * 4 / 7, 1))
        self.assertAlmostEqual(painel.loc["Eva Gerente", "Target"], round(100 * 3 / 7, 1))
        self.assertEqual(painel.loc["Ana Gerente", "Realizado"], 2 + extra)
        self.assertEqual(painel.loc["Eva Gerente", "Realizado"], 0)
        self.assertEqual(painel.loc["Bruno Lider", "Realizado"], 1 + extra)
        # Líder: fator 1 (peso 1 × M.O 1) sobre o total dos gerentes (7).
        self.assertAlmostEqual(painel.loc["Bruno Lider", "Target"], round(100 / 7, 1))
        semanais = [c for c in painel.columns if c.startswith("Target S")]
        self.assertAlmostEqual(sum(painel.loc["Ana Gerente", semanais]),
                               painel.loc["Ana Gerente", "Target"], delta=0.5)

    def test_target_is_editable_per_month_and_reversible(self):
        ajustar_target(HOJE.year, HOJE.month, self.ana, 70, QUALIDADE, motivo="Férias coletivas")
        painel = self.painel()
        self.assertEqual(painel.loc["Ana Gerente", "Target"], 70.0)
        self.assertTrue(painel.loc["Ana Gerente", "Ajustado"])
        self.assertAlmostEqual(painel.loc["Ana Gerente", "Target calculado"],
                               round(100 * 4 / 7, 1))
        # Mês seguinte não é afetado.
        proximo = (HOJE.replace(day=28) + timedelta(days=5))
        seguinte = calcular_target(LEITOR, proximo.year, proximo.month)["tabela"]
        self.assertFalse(seguinte.set_index("Gestor").loc["Ana Gerente", "Ajustado"])
        ajustar_target(HOJE.year, HOJE.month, self.ana, None, QUALIDADE, motivo="Volta ao normal")
        self.assertFalse(self.painel().loc["Ana Gerente", "Ajustado"])

        atualizar_gestor(self.eva, QUALIDADE, motivo="Equipe crítica", peso=4)
        self.assertEqual(self.painel().loc["Eva Gerente", "Fator"], 12)
        atualizar_gestor(self.eva, QUALIDADE, motivo="Saiu do programa", ativo=False)
        self.assertNotIn("Eva Gerente", self.painel().index)
        self.assertAlmostEqual(self.painel().loc["Ana Gerente", "Target"], 100.0)

    def test_validation_and_permissions(self):
        with self.assertRaises(PermissionError):
            definir_meta_mensal(HOJE.year, 200, LEITOR, motivo="Mudança")
        with self.assertRaises(PermissionError):
            ajustar_target(HOJE.year, HOJE.month, self.ana, 5, LEITOR, motivo="Mudança")
        with self.assertRaisesRegex(ValueError, "maior ou igual"):
            definir_meta_mensal(HOJE.year, 0, QUALIDADE, motivo="Mudança")
        with self.assertRaisesRegex(ValueError, "motivo"):
            ajustar_target(HOJE.year, HOJE.month, self.ana, 5, QUALIDADE, motivo="")
        with self.assertRaisesRegex(ValueError, "já é gerente"):
            adicionar_gestor(self.p["100"], "GERENTE", 3, QUALIDADE)
        sem_meta = calcular_target(LEITOR, HOJE.year + 1, 1)
        self.assertIsNone(sem_meta["meta_mensal"])
        self.assertEqual(sem_meta["tabela"]["Target"].sum(), 0)

    def test_import_from_target_sheet(self):
        import openpyxl
        from io import BytesIO

        from database.metas_import import executar_target, planejar_target

        livro = openpyxl.Workbook()
        aba = livro.active
        aba.title = "Target Gerência outubro"
        cabecalho = ["Reg", "GERENTE", "TURNO", "LOCAÇÃO", "PESO", "Qtd. M.O"]
        aba.append(["CONECTADOS COM A QUALIDADE"])
        aba.append(cabecalho + [None] * 18 + ["TARGET ANUAL"])
        aba.append([100, "ANA GERENTE", "ADM", None, 2, 10] + [None] * 18 + [2026, 300])
        aba.append([500, "EVA GERENTE", "ADM", None, 3, 10] + [None] * 18 + [HOJE.year + 1, 320])
        aba.append([None, "Total programado"])
        aba.append(cabecalho)
        aba.append([200, "BRUNO LIDER", "1º TURNO", None, 1, 5])
        aba.append([900, "FORA DO RH", "1º TURNO", None, 1, 5])
        saida = BytesIO()
        livro.save(saida)
        plano = planejar_target(saida.getvalue(), "target.xlsx", ADMIN)
        situacoes = {g["Gestor"]: (g["Papel"], g["Situação"]) for g in plano.gestores}
        self.assertEqual(situacoes["ANA GERENTE"], ("GERENTE", "Já cadastrado (ignorado)"))
        self.assertEqual(situacoes["BRUNO LIDER"], ("LÍDER", "Já cadastrado (ignorado)"))
        self.assertIn("fora do cadastro", situacoes["FORA DO RH"][1])
        # 2026 (ou o ano atual) já tem meta definida no setUp: não é sobrescrita.
        self.assertNotIn(HOJE.year, plano.metas)
        self.assertEqual(plano.metas.get(HOJE.year + 1), 320)
        with self.assertRaises(PermissionError):
            planejar_target(saida.getvalue(), "target.xlsx", QUALIDADE)
        self.assertEqual(executar_target(plano, ADMIN)["metas"], 1)

    def test_screen(self):
        self.cartao("300")
        app = AppTest.from_function(_tela, args=(QUALIDADE, "QUALIDADE"), default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("Meta do mês", " ".join(m.value for m in app.markdown))
        self.assertIn("🎯 Ajustar target", " ".join(e.label for e in app.expander))
        leitor = AppTest.from_function(_tela, args=(LEITOR, "LEITOR"), default_timeout=30)
        leitor.run()
        self.assertFalse(leitor.exception, leitor.exception)
        self.assertEqual(len(leitor.expander), 0)
        self.assertEqual(len(leitor.dataframe), 1)
        self.assertEqual(leitor.dataframe[0].value["Gestor"].tolist(),
                         ["Ana Gerente", "Eva Gerente"])
        leitor.session_state["qmax_abas_metas_papel"] = "Líderes"
        leitor.run()
        self.assertEqual(leitor.dataframe[0].value["Gestor"].tolist(), ["Bruno Lider"])

    def test_yearly_evolution_matches_monthly_panel(self):
        self.cartao("300")
        self.cartao("600")
        ajustar_target(HOJE.year, HOJE.month, self.ana, 70, QUALIDADE, motivo="Férias coletivas")
        evolucao = evolucao_anual(LEITOR, HOJE.year).set_index("Mês")
        for mes in (1, HOJE.month):
            tabela = calcular_target(LEITOR, HOJE.year, mes)["tabela"]
            gerentes = tabela[tabela["Papel"] == "GERENTE"]
            self.assertAlmostEqual(evolucao.loc[mes, "Target"], gerentes["Target"].sum())
            self.assertEqual(evolucao.loc[mes, "Realizado"], gerentes["Realizado"].sum())
        self.assertEqual(evolucao.loc[HOJE.month, "Realizado"], 2)


if __name__ == "__main__":
    unittest.main()
