from datetime import date
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from core.cn_management import SECAO_ORGANOGRAMA, secoes_cns
from core.organograma_semanal import (
    SECAO_EQUIPE,
    SECAO_IMPORTAR,
    SECAO_REALIZADO,
    figura_historico,
    horas_br,
    lancamentos_alterados,
    rotulo_celula,
    tabela_realizado,
)
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)
from database.organograma_store import (
    adicionar_pessoa,
    atualizar_pessoa,
    carregar_semana,
    criar_atividade,
    historico_carga,
    listar_equipe,
    nivel_carga,
    registrar_realizados,
    semana_deslocada,
)
from core.pdf_batch import ArquivoCertificado as Arquivo
from tests.test_organograma_import import planilha

QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"
ADMIN = "admin@example.com"


def _tela(email, perfil):
    from core.organograma_semanal import render_organograma_semanal

    render_organograma_semanal({"email": email, "perfil": perfil, "nome": "Teste"})


class ApresentacaoTests(unittest.TestCase):
    def test_labels(self):
        self.assertEqual([horas_br(v) for v in (9.0, 1.3, 2.25, 0, 10.0)],
                         ["9", "1,3", "2,25", "0", "10"])
        for horas, jornada, texto in (
            (9, 8, "▲ +1 h"), (8, 8, "no limite"), (5, 8, "sobra 3 h"), (0, 8, "livre"),
            (0, 0, "sem jornada"),
        ):
            with self.subTest(horas=horas, jornada=jornada):
                self.assertIn(texto, rotulo_celula(horas, jornada, nivel_carga(horas, jornada)))


class TelaOrganogramaTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "tela.db").as_posix()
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
        iso = date.today().isocalendar()
        self.semana = (iso.year, iso.week)

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def _equipe(self):
        self.n = adicionar_pessoa("N", "Nickolas", QUALIDADE)
        self.g = adicionar_pessoa("G", "Giovana", QUALIDADE)

    def _app(self, email=QUALIDADE, perfil="QUALIDADE"):
        app = AppTest.from_function(_tela, args=(email, perfil), default_timeout=30)
        return self._run(app)

    def _run(self, app):
        app = app.run()  # aceita também um botão recém-clicado
        self.assertFalse(app.exception, app.exception)
        return app

    def _botao(self, app, rotulo):
        return next(b for b in app.button if b.label == rotulo)

    def test_tab_is_visible_to_every_profile(self):
        for perfil in ("ADMIN", "QUALIDADE", "LEITOR"):
            self.assertIn(SECAO_ORGANOGRAMA, secoes_cns({"perfil": perfil}))

    def test_team_is_created_and_edited_through_screen(self):
        app = self._app()
        self.assertIn("equipe ainda não foi cadastrada", app.info[0].value)
        app.session_state["qmax_abas_organograma"] = SECAO_EQUIPE
        self._run(app)
        app.text_input(key="org_pessoa_nova_sigla").input("n")
        app.text_input(key="org_pessoa_nova_nome").input("Nickolas")
        app.number_input(key="org_pessoa_nova_j4").set_value(4.0)
        self._run(self._botao(app, "Adicionar à equipe").click())
        pessoa = listar_equipe(LEITOR)[0]
        self.assertEqual((pessoa["sigla"], pessoa["jornada"]), ("N", (8.0, 8.0, 8.0, 8.0, 4.0)))
        self.assertIn("Nickolas entrou na equipe.", [s.value for s in app.success])
        app.checkbox(key=f"org_pessoa_{pessoa['id']}_ativo").uncheck()
        self._run(self._botao(app, "Salvar alterações").click())
        self.assertIn("motivo", app.error[0].value)
        self.assertTrue(listar_equipe(LEITOR))
        app.text_input(key=f"org_pessoa_{pessoa['id']}_motivo").input("Mudou de setor")
        self._run(self._botao(app, "Salvar alterações").click())
        self.assertEqual(listar_equipe(LEITOR), [])

    def test_activity_lifecycle_and_cell_click(self):
        self._equipe()
        app = self._app()
        celula = f"org_cel_{self.n}_1"
        self._run(app.button(key=celula).click())
        prefixo = f"org_nova_{self.semana[0]}_{self.semana[1]}_({self.n}, 1)"
        app.text_input(key=f"{prefixo}_descricao").input("Dimensional KSK")
        app.number_input(key=f"{prefixo}_horas").set_value(9.0)
        self._run(self._botao(app, "Adicionar atividade").click())
        atividade = carregar_semana(LEITOR, *self.semana)["atividades"][0]
        # Dia e pessoa vieram da célula clicada.
        self.assertEqual((atividade["dia"], atividade["pessoas"]), (1, [self.n]))
        self.assertIn("▲ +1 h", app.button(key=celula).label)

        # Outra célula filtra as atividades; clicar de novo mostra todas.
        outra = f"org_cel_{self.g}_1"
        self._run(app.button(key=outra).click())
        self.assertEqual(len(app.dataframe), 0)
        self._run(app.button(key=outra).click())
        self.assertEqual(app.dataframe[0].value["Atividade"].tolist(), ["Dimensional KSK"])

        prefixo = f"org_editar_{atividade['id']}"
        app.multiselect(key=f"{prefixo}_pessoas").set_value([self.n, self.g])
        app.number_input(key=f"{prefixo}_horas").set_value(4.0)
        app.text_input(key=f"{prefixo}_motivo").input("Dividido com a Giovana")
        self._run(self._botao(app, "Salvar alterações").click())
        self.assertIn("2 campo(s) atualizado(s).", [s.value for s in app.success])
        self.assertIn("4 / 8 h", app.button(key=outra).label)

        app.text_input(key=f"{prefixo}_motivo").input("Não será feita")
        self._run(self._botao(app, "Cancelar atividade").click())
        self.assertEqual(carregar_semana(LEITOR, *self.semana)["atividades"], [])

    def test_copy_previous_week_and_navigation(self):
        self._equipe()
        anterior = semana_deslocada(*self.semana, -1)
        criar_atividade(*anterior, 2, "Reunião", 1, [self.n, self.g], QUALIDADE)
        app = self._app()
        self._run(app.button(key="org_copiar").click())
        self.assertEqual(len(carregar_semana(LEITOR, *self.semana)["atividades"]), 1)
        self.assertNotIn("org_copiar", [b.key for b in app.button])
        self._run(app.button(key="org_proxima").click())
        self.assertIn("org_copiar", [b.key for b in app.button])
        self._run(app.button(key="org_atual").click())
        self.assertEqual(app.dataframe[0].value["Responsáveis"].tolist(), ["Nickolas + Giovana"])

    def test_reader_only_consults(self):
        self._equipe()
        criar_atividade(*self.semana, 1, "Reunião", 1, [self.n], QUALIDADE)
        app = self._app(LEITOR, "LEITOR")
        self.assertEqual(len(app.expander), 0)
        self.assertEqual(len(app.dataframe), 1)
        self.assertIn("1 / 8 h", app.button(key=f"org_cel_{self.n}_1").label)

    def test_person_who_left_still_editable_in_old_activity(self):
        self._equipe()
        criar_atividade(*self.semana, 1, "Antiga", 1, [self.g], QUALIDADE)
        atualizar_pessoa(self.g, QUALIDADE, motivo="Mudou de setor", ativo=False)
        app = self._app()
        self.assertIn(f"org_cel_{self.g}_1", [b.key for b in app.button])

    def test_actual_hours_tab(self):
        self._equipe()
        atividade = criar_atividade(*self.semana, 1, "Dimensional", 3, [self.n, self.g], QUALIDADE)
        antes = tabela_realizado(carregar_semana(LEITOR, *self.semana))
        self.assertEqual(lancamentos_alterados(antes, antes.copy()), [])
        depois = antes.copy()
        depois.loc[0, "Realizado"] = 4.0
        depois.loc[0, "Motivo do desvio"] = "Peça atrasou"
        alterados = lancamentos_alterados(antes, depois)
        self.assertEqual(alterados, [{"atividade_id": atividade, "pessoa_id": self.n,
                                      "horas": 4.0, "motivo": "Peça atrasou", "acao": None}])
        registrar_realizados(alterados, QUALIDADE)
        for email, perfil in ((QUALIDADE, "QUALIDADE"), (LEITOR, "LEITOR")):
            with self.subTest(perfil=perfil):
                app = self._app(email, perfil)
                app.session_state["qmax_abas_organograma"] = SECAO_REALIZADO
                self._run(app)
                html = " ".join(m.value for m in app.markdown)
                self.assertIn("1 de 2", html)
                self.assertIn("+1 h", html)
                salvar = [b for b in app.button if b.key == "org_realizado_salvar"]
                self.assertEqual(len(salvar), int(perfil == "QUALIDADE"))

    def test_import_screen_previews_and_saves(self):
        self._equipe()
        app = self._app()
        app.session_state["qmax_abas_organograma"] = SECAO_IMPORTAR
        arquivo = Arquivo("semana.xlsx", planilha([("Dimensional", 3, "NG")], semana=20))
        with patch("core.organograma_semanal.st.file_uploader", return_value=arquivo):
            self._run(app)
            self.assertEqual(app.dataframe[0].value["Responsáveis"].tolist(), ["N + G"])
            self._run(app.button(key="org_importar_gravar").click())
        self.assertIn("1 atividade(s) importada(s) para a semana 20",
                      " ".join(s.value for s in app.success))
        self.assertEqual(len(carregar_semana(LEITOR, date.today().isocalendar().year, 20)
                             ["atividades"]), 1)
        with patch("core.organograma_semanal.st.file_uploader",
                   return_value=Arquivo("ruim.xlsx", b"nao e excel")):
            self._run(app)
        self.assertIn("não é uma planilha Excel válida", app.error[0].value)

    def test_history_groups_extra_people(self):
        ids = [adicionar_pessoa(f"P{i}", f"Pessoa {i}", QUALIDADE) for i in range(6)]
        criar_atividade(*self.semana, 1, "Geral", 9, ids, QUALIDADE)
        figura = figura_historico(historico_carga(LEITOR, *self.semana, 4))
        self.assertEqual([t.name for t in figura.data],
                         ["Pessoa 0", "Pessoa 1", "Pessoa 2", "Pessoa 3", "Demais",
                          "Jornada da equipe"])
        self.assertEqual(figura.data[4].y[-1], 18)
        self.assertIn("▲ 6 dia(s)", figura.layout.annotations[0].text)


if __name__ == "__main__":
    unittest.main()
