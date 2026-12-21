from datetime import date
import unittest

from streamlit.testing.v1 import AppTest

from core.auth import aprovar_solicitacao, criar_usuario
from core.custos import (
    FILTRO_CANCELADOS,
    FILTRO_REVISAR,
    SECAO_ANTIGO,
    SECAO_DPE,
    SECAO_LANCAMENTOS,
    dias_parado,
    figura_clientes,
    figura_empresas,
    figura_mensal,
    filtrar,
    ocorrencias,
    reais,
    reais_curto,
    tabela_dpe,
    tabela_exportacao,
)
from database.cnq_store import (
    TIPO_CHARGEBACK,
    TIPO_CONTENCAO,
    TIPO_GARANTIA,
    cancelar_lancamento,
    criar_lancamento,
    inserir_lancamento_conexao,
    listar_lancamentos,
    registrar_etapa,
    resumir_custos,
)
from database.engine import engine_para_url
from database.master_data import criar_registro, listar_registros
from tests.test_cnq_store import ADMIN, LEITOR, MOTIVO, QUALIDADE, BancoTests

ANO = date.today().year


def _tela(email, perfil, antigo):
    import streamlit as st

    from core.custos import render_custos

    render_custos({"email": email, "perfil": perfil, "nome": "Teste"},
                  painel_antigo=(lambda: st.write("painel do Excel")) if antigo else None)


class FormatoTests(unittest.TestCase):
    def test_money(self):
        self.assertEqual(reais(298742.87), "R$ 298.742,87")
        self.assertEqual([reais_curto(v) for v in (812, 999.6, 38689.73, 298742.87, 999_960)],
                         ["812", "1,0 mil", "38,7 mil", "299 mil", "1,00 mi"])

    def test_waiting_days(self):
        linha = {"ano": 2026, "mes": 12, "etapas": {}}
        self.assertEqual(dias_parado(linha, date(2027, 1, 11)), 10)
        self.assertEqual(dias_parado(linha, date(2026, 12, 21)), 0)
        self.assertEqual(dias_parado({**linha, "mes": 3}, date(2026, 4, 3)), 2)
        linha["etapas"] = {1: {"data": date(2026, 12, 1)}, 2: {"data": date(2026, 12, 20)}}
        self.assertEqual(dias_parado(linha, date(2026, 12, 21)), 1)


class TelaCustosTests(BancoTests):
    def setUp(self):
        super().setUp()
        for nome, email, perfil in (("Qualidade", QUALIDADE, "QUALIDADE"),
                                    ("Leitor", LEITOR, "LEITOR")):
            aprovar_solicitacao(criar_usuario(nome, email, "SenhaSegura!456"), ADMIN, perfil)
        self.vw, self.gm = (
            criar_registro("clientes", {"codigo": c, "descricao": c, "centro_custo": cc}, ADMIN)
            for c, cc in (("VW", "1038"), ("GM", "1387")))
        self.terceiros = {r["codigo"]: r["id"] for r in listar_registros("terceiros", ADMIN)}

    def tearDown(self):
        super().tearDown()
        engine_para_url.cache_clear()

    def _lancar(self, **extra):
        return criar_lancamento({
            "ano": ANO, "mes": 1, "cliente_id": self.vw, "tipo": TIPO_CONTENCAO,
            "terceiro_id": self.terceiros["RBW"], "valor": "1.000,00",
            "descricao": "Clipe faltante", "referencia": "KPM 11003450", **extra}, QUALIDADE)

    def _base(self):
        self.contencao = self._lancar()
        self.chargeback = self._lancar(tipo=TIPO_CHARGEBACK, terceiro_id=None, valor="6.496,00",
                                       mes=2, descricao="Conector sem clipe",
                                       referencia="KPM11003450")
        self.garantia = self._lancar(tipo=TIPO_GARANTIA, terceiro_id=None, cliente_id=self.gm,
                                     mes=2, valor="7.000,00", descricao="Garantia GM",
                                     referencia="")

    def _app(self, email=QUALIDADE, perfil="QUALIDADE", secao=None, antigo=False):
        app = AppTest.from_function(_tela, args=(email, perfil, antigo), default_timeout=30)
        if secao:
            app.session_state["qmax_abas_custos"] = secao
        return self._run(app)

    def _run(self, app):
        app = app.run()  # aceita também um botão recém-clicado
        self.assertFalse(app.exception, app.exception)
        return app

    def _selecionar(self, app, prefixo, linha=0):
        """O AppTest não clica em tabela: simula o estado da seleção."""
        chave = next(d.key for d in app.dataframe if (d.key or "").startswith(prefixo))
        app.session_state[chave] = {"selection": {"rows": [linha], "columns": [], "cells": []}}
        return self._run(app)

    def test_occurrences_and_filters(self):
        self._base()
        linhas = listar_lancamentos(LEITOR)
        tabela = ocorrencias(linhas)
        # Contenção + chargeback do mesmo KPM (grafias diferentes) somam juntos.
        self.assertEqual(tabela.iloc[0][["KPM / nota", "Lançamentos", "Total"]].tolist(),
                         ["KPM 11003450", 2, 7496.0])
        self.assertEqual(tabela.iloc[0]["Ocorrência"], "Conector sem clipe")
        self.assertEqual(len(filtrar(linhas, busca="kpm 11003450")), 2)
        self.assertEqual(len(filtrar(linhas, busca="rbw")), 1)
        self.assertEqual(len(filtrar(linhas, cliente="GM", tipo=TIPO_GARANTIA)), 1)
        self.assertEqual(filtrar(linhas, ano=ANO - 1), [])
        exportada = tabela_exportacao(linhas)
        self.assertEqual(exportada.loc[1, ["Valor", "C. Custo", "Ent"]].tolist(),
                         ["6496,00", "1038", "P010"])

    def test_figures_add_up_to_the_total(self):
        self._base()
        linhas = listar_lancamentos(LEITOR)
        for figura, eixo in ((figura_mensal(linhas, ANO), "y"), (figura_clientes(linhas), "x")):
            self.assertEqual(sum(sum(t[eixo]) for t in figura.data), 14496.0)
        self.assertEqual(list(figura_empresas(linhas[:1]).data[0].x), [1000.0])
        self.assertEqual([a.text for a in figura_mensal(linhas, ANO).layout.annotations],
                         ["1,0 mil", "13,5 mil"])

    def test_empty_overview_and_central_summary(self):
        self.assertEqual(resumir_custos(), (None, 0.0, 0))
        self.assertIn("Ainda não há custos", self._app(LEITOR, "LEITOR").info[0].value)
        self._base()
        self.assertEqual(resumir_custos(), (ANO, 14496.0, 0))
        app = self._app(LEITOR, "LEITOR")
        self.assertEqual(app.dataframe[0].value["Total"].tolist(), [7496.0, 7000.0])
        self.assertTrue(any("R$ 14,5 mil" in m.value for m in app.markdown))
        # O filtro sem resultado não quebra a tela.
        app.selectbox(key="cnq_visao_cliente").set_value("GM")
        app.selectbox(key="cnq_visao_tipo").set_value(TIPO_CHARGEBACK)
        self.assertIn("Nenhum custo", self._run(app).info[0].value)

    def test_new_entry_fills_accounts_and_clears_form(self):
        app = self._app(secao=SECAO_LANCAMENTOS)
        app.selectbox(key="cnq_novo_0_cliente").set_value(self.gm)
        self._run(app)
        self.assertEqual(app.text_input(key=f"cnq_novo_0_centro_custo_{self.gm}").value, "1387")
        app.text_input(key="cnq_novo_0_valor").input("13.438,08")
        app.text_input(key="cnq_novo_0_descricao").input("Enfitamento ROOF")
        self._run(app.button(key="cnq_novo_salvar").click())
        self.assertIn("escolha quem executou", app.error[0].value)
        app.selectbox(key="cnq_novo_0_terceiro").set_value(self.terceiros["QS GM SCS"])
        self._run(app.button(key="cnq_novo_salvar").click())
        linha = listar_lancamentos(LEITOR)[0]
        self.assertEqual((linha["valor"], linha["empresa"], linha["centro_custo"]),
                         (13438.08, "QS GM SCS", "1387"))
        self.assertIn("lançado", app.success[0].value)
        self.assertEqual(app.text_input(key="cnq_novo_1_valor").value, "")
        # Garantia não pede empresa: é débito do cliente.
        app.selectbox(key="cnq_novo_1_tipo").set_value(TIPO_GARANTIA)
        self._run(app)
        self.assertNotIn("cnq_novo_1_terceiro", [s.key for s in app.selectbox])

    def test_edit_review_and_cancel(self):
        with engine_para_url(self.database_url).begin() as conexao:
            custo = inserir_lancamento_conexao(conexao, {
                "ano": ANO, "mes": 3, "cliente_id": self.gm, "tipo": TIPO_GARANTIA,
                "valor": 3000, "descricao": "Garantia 1800474155", "centro_custo": "1038",
            }, QUALIDADE, pendencia="GM com centro de custo da VW")
        app = self._app(secao=SECAO_LANCAMENTOS)
        app.pills(key="cnq_lanc_situacao").set_value(FILTRO_REVISAR)
        self._run(app)
        self._selecionar(app, "cnq_lanc_tabela")
        self.assertIn("GM com centro de custo da VW", [t.value for t in app.text])
        campo = next(t for t in app.text_input
                     if t.key.startswith(f"cnq_ed_{custo}_") and "_centro_custo_" in t.key)
        self.assertEqual(campo.value, "1038")
        campo.input("1387")
        next(t for t in app.text_input if t.key.startswith(f"cnq_ed_{custo}_")
             and t.key.endswith("_motivo")).input(MOTIVO)
        self._run(app.button(key=f"cnq_ed_salvar_{custo}").click())
        self.assertIn("1 campo(s)", app.success[0].value)
        self.assertEqual(listar_lancamentos(LEITOR)[0]["centro_custo"], "1387")
        self._selecionar(app, "cnq_lanc_tabela")
        app.text_input(key=f"cnq_rev_motivo_{custo}").input("Corrigido com Finanças")
        self._run(app.button(key=f"cnq_rev_{custo}").click())
        self.assertEqual(listar_lancamentos(LEITOR)[0]["pendencia"], "")
        app.pills(key="cnq_lanc_situacao").set_value("Ativos")
        self._run(app)
        self._selecionar(app, "cnq_lanc_tabela")
        self.assertTrue(app.button(key=f"cnq_canc_{custo}").disabled)
        app.text_input(key=f"cnq_canc_motivo_{custo}").input("Lançado em dobro")
        app.checkbox(key=f"cnq_canc_conf_{custo}").check()
        self._run(app)
        self._run(app.button(key=f"cnq_canc_{custo}").click())
        self.assertEqual(listar_lancamentos(LEITOR), [])
        app.pills(key="cnq_lanc_situacao").set_value(FILTRO_CANCELADOS)
        self._run(app)
        self._selecionar(app, "cnq_lanc_tabela")
        self.assertIn("Lançado em dobro", [t.value for t in app.text])

    def test_dpe_steps_through_screen(self):
        self._base()
        tabela = tabela_dpe(listar_lancamentos(LEITOR)[:1], date(ANO, 2, 11))
        self.assertEqual(tabela.iloc[0][["Parada há", "Último responsável"]].tolist(), [10, "—"])
        app = self._app(secao=SECAO_DPE)
        self.assertEqual(app.dataframe[0].value["Nº"].tolist(), [self.contencao])
        self._selecionar(app, "cnq_dpe_tabela")
        self.assertEqual(app.text_input(key=f"cnq_dpe_resp_{self.contencao}_1").value, "Teste")
        self._run(next(b for b in app.button if b.label == "Registrar etapa").click())
        linha = listar_lancamentos(LEITOR)[0]
        self.assertEqual((linha["proxima_etapa"], linha["etapas"][1]["data"]), (2, date.today()))
        self._selecionar(app, "cnq_dpe_tabela")
        chave = f"{self.contencao}_1"
        app.text_input(key=f"cnq_dpe_cmot_{chave}").input(MOTIVO)
        self._run(app.button(key=f"cnq_dpe_desfazer_{chave}").click())
        self.assertEqual(listar_lancamentos(LEITOR)[0]["proxima_etapa"], 1)

    def test_filtered_step_that_empties_falls_back(self):
        self._base()
        app = self._app(secao=SECAO_DPE)
        app.pills(key="cnq_dpe_filtro").set_value("Etapa 1")
        self._run(app)
        registrar_etapa(self.contencao, 1, date.today(), "Felipe", QUALIDADE)
        self._run(app)
        self.assertEqual(app.pills(key="cnq_dpe_filtro").value, "Em andamento")

    def test_reader_has_no_write_controls(self):
        self._base()
        cancelar_lancamento(self.garantia, QUALIDADE, motivo=MOTIVO)
        app = self._app(LEITOR, "LEITOR", SECAO_LANCAMENTOS)
        self._selecionar(app, "cnq_lanc_tabela")
        self.assertEqual([b.key for b in app.button], [])
        app.session_state["qmax_abas_custos"] = SECAO_DPE
        self._run(app)
        self._selecionar(app, "cnq_dpe_tabela")
        self.assertEqual([b.key for b in app.button], [])

    def test_old_panel_is_a_separate_tab(self):
        app = self._app(secao=SECAO_ANTIGO, antigo=True)
        self.assertIn("painel do Excel", [m.value for m in app.markdown])


if __name__ == "__main__":
    unittest.main()
