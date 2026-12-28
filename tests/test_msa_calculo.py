"""Cálculos do MSA contra os formulários padrão recalculados no LibreOffice.

Os valores de referência vêm de ``tests/dados/msa_referencias.json``, gerado
por ``tools/msa_validacao.py`` (nota 2 da matriz: digitar as bases dos estudos
nas planilhas padrão e confrontar). Onde o SGQ corrige o formulário (correções
aprovadas), o teste diz qual é a diferença.
"""

from __future__ import annotations

import json
import math
import unittest
from pathlib import Path

from core import msa_calculo as m

REFERENCIAS = json.loads((Path(__file__).parent / "dados" / "msa_referencias.json")
                         .read_text(encoding="utf-8"))


def _rr(entrada, **extra):
    return m.rr_medias_amplitudes(entrada["medicoes"], entrada["usl"], entrada["lsl"],
                                  entrada["metodo"],
                                  avaliacao=entrada.get("avaliacao", m.BREAKPOINT),
                                  rpn=entrada.get("rpn"), **extra)


class RRTests(unittest.TestCase):
    CELULAS = {"O37": "r_barra", "O38": "x_diff", "O36": "r_peca", "O39": "ucl_r", "E49": "ev",
               "E52": "av", "E55": "grr", "E58": "pv", "E61": "tv", "M48": "pct_ev",
               "M51": "pct_av", "M54": "pct_grr", "M57": "pct_pv", "L61": "ndc"}

    # Resultado do SGQ e o texto do formulário (B75) para cada caso.
    ESPERADO = {
        "aiag_variacao_total": (m.REPROVADO, "GAGE NEEDS IMPROVEMENT; RANGES OUT OF UCLr"),
        "aiag_tolerancia_rpn_100": (m.REPROVADO, "GAGE NEEDS IMPROVEMENT; RANGES OUT OF UCLr"),
        "aiag_tolerancia_rpn_200": (m.REPROVADO, "GAGE NEEDS IMPROVEMENT; RANGES OUT OF UCLr"),
        "aiag_tolerancia_sem_rpn": (m.REPROVADO, "GAGE NEEDS IMPROVEMENT; RANGES OUT OF UCLr"),
        "aiag_tolerancia_estreita_rpn_10": (m.REPROVADO,
                                            "GAGE NEEDS IMPROVEMENT; RANGES OUT OF UCLr"),
        "limpo_vt": (m.PENDENTE, "MUST ENTER RPN #"),
        "limpo_rpn_100": (m.APROVADO, "GAGE APPROVED, USE IT"),
        "limpo_rpn_200": (m.REPROVADO, "GAGE SYSTEM NEEDS IMPROVEMENT"),
        "limpo_sem_rpn": (m.PENDENTE, "MUST ENTER RPN #"),
        "limpo_matriz_risco": (m.PENDENTE, "CONSIDER RISK MATRIX"),
        # Correção aprovada: %GRR 88,7% reprova; o formulário aprova pelo breakpoint.
        "limpo_estreita_rpn_10": (m.REPROVADO, "GAGE APPROVED, USE IT"),
        "limpo_largo": (m.APROVADO, "GAGE APPROVED, USE IT"),
        "pequeno_aprovado": (m.APROVADO, "GAGE APPROVED, USE IT"),
        "amplitude_fora_do_limite": (m.REPROVADO, "GAGE NEEDS IMPROVEMENT; RANGES OUT OF UCLr"),
    }

    def test_todos_os_casos_tem_expectativa(self):
        self.assertEqual(set(REFERENCIAS["F01"]), set(self.ESPERADO))

    def test_numeros_iguais_ao_formulario(self):
        for nome, caso in REFERENCIAS["F01"].items():
            with self.subTest(nome):
                r, planilha = _rr(caso["entrada"]), caso["planilha"]
                for celula, campo in self.CELULAS.items():
                    self.assertAlmostEqual(getattr(r, campo), planilha[celula], places=9,
                                           msg=f"{campo} ({celula})")
                self.assertEqual(bool(r.amplitudes_fora), bool(planilha["U41"]))
                if caso["entrada"].get("rpn"):
                    self.assertAlmostEqual(r.breakpoint, planilha["J73"], places=9)

    def test_decisao(self):
        for nome, caso in REFERENCIAS["F01"].items():
            with self.subTest(nome):
                resultado, texto = self.ESPERADO[nome]
                self.assertEqual(_rr(caso["entrada"]).resultado, resultado)
                self.assertEqual(caso["planilha"]["B75"], texto)

    def test_amplitude_fora_aponta_operador_e_peca(self):
        r = _rr(REFERENCIAS["F01"]["aiag_variacao_total"]["entrada"])
        self.assertEqual(r.amplitudes_fora, ["B4"])

    def test_matriz_de_risco_decisao_manual(self):
        entrada = REFERENCIAS["F01"]["limpo_matriz_risco"]["entrada"]
        self.assertEqual(_rr(entrada, decisao_matriz_risco="aprovado").resultado, m.APROVADO)
        self.assertEqual(_rr(entrada, decisao_matriz_risco=m.REPROVADO).resultado, m.REPROVADO)

    def test_ndc_menor_que_5_reprova_mesmo_com_grr_ate_30(self):
        # Correção aprovada: o formulário compara o ndc com o texto "~ 5" e nunca reprova.
        entrada = dict(REFERENCIAS["F01"]["limpo_rpn_100"]["entrada"])
        base = _rr(entrada)
        tv = base.grr / 0.29                     # %GRR = 29%
        entrada["usl"], entrada["lsl"] = 3 * tv, -3 * tv
        r = _rr(entrada)
        self.assertAlmostEqual(r.pct_grr, 29.0, places=6)
        self.assertEqual(r.ndc_arredondado, 5)   # 1,41·√(1/0,29²−1) = 4,63 → 5
        tv = base.grr / 0.30
        entrada["usl"], entrada["lsl"] = 3 * tv, -3 * tv
        r = _rr(entrada)
        self.assertAlmostEqual(r.ndc, 1.41 * math.sqrt(1 / 0.09 - 1), places=6)  # 4,48
        self.assertEqual(r.ndc_arredondado, 4)
        self.assertEqual(r.resultado, m.REPROVADO)
        self.assertIn("ndc", r.conclusao)

    def test_grr_exatamente_10_aprova_sem_rpn(self):
        entrada = dict(REFERENCIAS["F01"]["limpo_sem_rpn"]["entrada"])
        tv = _rr(entrada).grr / 0.10
        entrada["usl"], entrada["lsl"] = 3 * tv, -3 * tv
        r = _rr(entrada)
        self.assertAlmostEqual(r.pct_grr, 10.0, places=9)
        self.assertEqual(r.resultado, m.APROVADO)

    def test_grr_maior_que_tolerancia(self):
        entrada = dict(REFERENCIAS["F01"]["limpo_sem_rpn"]["entrada"], usl=0.5, lsl=-0.5)
        r = _rr(entrada)
        self.assertEqual(r.pv, 0.0)
        self.assertTrue(r.alertas)
        self.assertEqual(r.resultado, m.REPROVADO)

    def test_entradas_invalidas(self):
        entrada = REFERENCIAS["F01"]["limpo_vt"]["entrada"]
        with self.assertRaises(ValueError):
            m.rr_medias_amplitudes(entrada["medicoes"], 1, 2)
        with self.assertRaises(ValueError):
            m.rr_medias_amplitudes({"A": entrada["medicoes"]["A"]}, 2, 1)
        quebrado = {op: [list(t) for t in v] for op, v in entrada["medicoes"].items()}
        quebrado["C"][0][3] = "x"
        with self.assertRaisesRegex(ValueError, "Operador C, repetição 1, peça 4"):
            m.rr_medias_amplitudes(quebrado, 2, 1)
        quebrado["C"][0][3] = "0,5"   # vírgula decimal aceita
        m.rr_medias_amplitudes(quebrado, 2, 1)
        with self.assertRaises(ValueError):
            m.rr_medias_amplitudes(entrada["medicoes"], 2, 1, "OUTRO")

    def test_como_dict_serializa(self):
        dados = _rr(REFERENCIAS["F01"]["limpo_rpn_100"]["entrada"]).como_dict()
        json.dumps(dados)
        self.assertEqual(dados["resultado"], m.APROVADO)


class AtributoTests(unittest.TestCase):
    def _calcular(self, caso):
        return m.atributo_tabulacao_cruzada(caso["entrada"]["leituras"],
                                            caso["entrada"]["referencia"])

    def _celulas(self, n):
        if n == 30:
            return ("E68", "F68", "F69", "K68", "L68", "M68", 74, 91, "I94", "K38")
        return ("E88", "F88", "F89", "K88", "L88", "M88", 94, 111, "I114", "K98")

    def test_iguais_ao_formulario(self):
        for nome, caso in REFERENCIAS["F04"].items():
            with self.subTest(nome):
                r, p = self._calcular(caso), caso["planilha"]
                ab, ac, bc, ka, kb, kc, linha_tab, linha_ef, decisao, ruins = self._celulas(r.pecas)
                kappas = [r.entre_operadores[k].kappa for k in ("A×B", "A×C", "B×C")]
                kappas += [r.contra_referencia[op].kappa for op in m.OPERADORES]
                for valor, celula in zip(kappas, (ab, ac, bc, ka, kb, kc)):
                    self.assertAlmostEqual(valor, p[celula], places=9, msg=celula)
                self.assertEqual(r.pecas_ruins, p[ruins])
                for i, op in enumerate(m.OPERADORES):
                    linha = linha_tab + i
                    self.assertEqual(r.acerto_bom[op], p[f"B{linha}"])
                    self.assertEqual(r.acerto_ruim[op], p[f"C{linha}"])
                    self.assertEqual(r.erro_bom[op] + r.erro_ruim[op],
                                     p[f"D{linha}"] + p[f"E{linha}"])
                    self.assertAlmostEqual(r.eficacia[op], p[f"J{linha_ef + i}"], places=9)
                    if r.pecas == 30:
                        self.assertAlmostEqual(r.taxa_perda[op], p[f"L{linha_ef + i}"], places=9)
                        self.assertAlmostEqual(r.taxa_falso_alarme[op], p[f"M{linha_ef + i}"],
                                               places=9)
                        self.assertEqual(r.misto[op], p[f"F{linha}"])
                self.assertEqual(r.resultado == m.APROVADO, p[decisao] == "Gage Passes")

    def test_cinquenta_pecas_usa_as_pecas_ruins_e_boas_reais(self):
        # Correção aprovada: o formulário de 50 peças divide por 90 e calcula o
        # "misto" negativo; o SGQ divide por 3 × peças ruins/boas.
        caso = REFERENCIAS["F04"]["cinquenta_com_erros"]
        r, p = self._calcular(caso), caso["planilha"]
        self.assertEqual(r.pecas_ruins, 18)
        tabela = r.contra_referencia["A"]
        self.assertAlmostEqual(r.taxa_perda["A"], tabela.um_zero / 54 * 100)
        self.assertAlmostEqual(r.taxa_falso_alarme["A"], tabela.zero_um / 96 * 100)
        self.assertAlmostEqual(p["L111"], tabela.um_zero / 90 * 100)
        self.assertLess(p["F94"], 0)
        for op in m.OPERADORES:
            self.assertGreaterEqual(r.misto[op], 0)
            self.assertEqual(r.acerto_bom[op] + r.acerto_ruim[op] + r.erro_bom[op]
                             + r.erro_ruim[op] + r.misto[op], 50)

    def test_classificacao(self):
        r = self._calcular(REFERENCIAS["F04"]["exemplo_do_formulario"])
        # A e C: perda 2,38% (> 2%, ≤ 5%) → marginal; B sem erros → aceitável
        self.assertEqual(r.classificacao, {"A": m.MARGINAL, "B": m.ACEITAVEL, "C": m.MARGINAL})
        r = self._calcular(REFERENCIAS["F04"]["trinta_com_erros"])
        self.assertEqual(r.classificacao["A"], m.INACEITAVEL)   # perda 8,3% > 5%
        self.assertEqual(r.classificacao["B"], m.MARGINAL)      # perda 2,78%
        self.assertEqual(r.classificacao["C"], m.MARGINAL)      # eficácia 86,7%
        self.assertIn("A", r.conclusao)

    def test_quantidade_de_pecas_ruins(self):
        ref = [0] * 9 + [1] * 21
        leituras = {op: [list(ref) for _ in range(3)] for op in m.OPERADORES}
        r = m.atributo_tabulacao_cruzada(leituras, ref)
        self.assertEqual(r.resultado, m.REPROVADO)
        self.assertIn("10 a 20", r.conclusao)
        ref = [0] * 10 + [1] * 20
        leituras = {op: [list(ref) for _ in range(3)] for op in m.OPERADORES}
        self.assertEqual(m.atributo_tabulacao_cruzada(leituras, ref).resultado, m.APROVADO)

    def test_entradas_invalidas(self):
        ref = [1, 0] * 10
        with self.assertRaisesRegex(ValueError, "30 ou 50"):
            m.atributo_tabulacao_cruzada({}, ref)
        ref = [1, 0] * 15
        leituras = {op: [list(ref) for _ in range(3)] for op in m.OPERADORES}
        leituras["B"][2][5] = 2
        with self.assertRaisesRegex(ValueError, "Operador B, repetição 3, peça 6"):
            m.atributo_tabulacao_cruzada(leituras, ref)


class TendenciaTests(unittest.TestCase):
    def test_iguais_ao_formulario(self):
        for nome, caso in REFERENCIAS["TENDENCIA"].items():
            with self.subTest(nome):
                e, p = caso["entrada"], caso["planilha"]
                r = m.tendencia(e["leituras"], e["referencia"], e["usl"], e["lsl"])
                for campo, celula in (("media", "C22"), ("tendencia", "C24"),
                                      ("sigma_repetibilidade", "C25"),
                                      ("variacao_total", "C26"), ("pct_ev", "C27"),
                                      ("t", "X26"), ("t_critico", "N24"),
                                      ("limite_inferior", "E32"), ("limite_superior", "I32")):
                    self.assertAlmostEqual(getattr(r, campo), p[celula], places=9, msg=celula)
                self.assertEqual(r.resultado == m.APROVADO, p["E37"] == "GAGE PASSES")

    def test_motivos_da_reprovacao(self):
        e = REFERENCIAS["TENDENCIA"]["deslocada"]["entrada"]
        self.assertIn("zero", m.tendencia(e["leituras"], e["referencia"], e["usl"],
                                          e["lsl"]).conclusao)
        e = REFERENCIAS["TENDENCIA"]["repetibilidade_alta"]["entrada"]
        self.assertIn("%EV", m.tendencia(e["leituras"], e["referencia"], e["usl"],
                                         e["lsl"]).conclusao)

    def test_quantidade_de_leituras(self):
        with self.assertRaisesRegex(ValueError, "12"):
            m.tendencia([1.0] * 11, 1, 2, 0)


class LinearidadeTests(unittest.TestCase):
    def test_iguais_ao_formulario(self):
        for nome, caso in REFERENCIAS["LINEARIDADE"].items():
            with self.subTest(nome):
                e, p = caso["entrada"], caso["planilha"]
                r = m.linearidade(e["referencias"], e["leituras"])
                for campo, celula in (("inclinacao", "C18"), ("intercepto", "C19"),
                                      ("r2", "G19"), ("s", "C22"), ("t_inclinacao", "D48"),
                                      ("t_intercepto", "D55")):
                    self.assertAlmostEqual(getattr(r, campo), p[celula], places=9, msg=celula)
                self.assertAlmostEqual(r.banda_inferior[0], p["I25"], places=9)
                self.assertAlmostEqual(r.banda_superior[0], p["K25"], places=9)
                self.assertAlmostEqual(r.banda_inferior[-1], p["I29"], places=9)
                self.assertAlmostEqual(r.banda_superior[-1], p["K29"], places=9)
                self.assertEqual(r.resultado == m.APROVADO, p["F61"] == "GAGE PASSES")

    def test_exemplo_aiag_reprova_por_inclinacao_e_intercepto(self):
        e = REFERENCIAS["LINEARIDADE"]["aiag"]["entrada"]
        r = m.linearidade(e["referencias"], e["leituras"])
        self.assertIn("inclinação e intercepto", r.conclusao)

    def test_referencias_iguais(self):
        with self.assertRaises(ValueError):
            m.linearidade([1] * 5, [[1] * 12] * 5)


class EstabilidadeTests(unittest.TestCase):
    def test_iguais_ao_formulario(self):
        for nome, caso in REFERENCIAS["ESTABILIDADE"].items():
            with self.subTest(nome):
                p = caso["planilha"]
                r = m.estabilidade(caso["entrada"]["subgrupos"])
                self.assertEqual(r.tamanho_subgrupo, p["O4"])
                for campo, celula in (("x_duas_barras", "Q15"), ("r_barra", "Q16"),
                                      ("lsc_x", "Q17"), ("lic_x", "Q18"), ("lsc_r", "Q19"),
                                      ("desvio_padrao", "O16")):
                    self.assertAlmostEqual(getattr(r, campo), p[celula], places=9, msg=celula)
                colunas = ["R", "S", "T", "U", "V", "W", "X", "Y", "Z", "AA", "AB", "AC",
                           "AD", "AE", "AF", "AG"]
                marcados = [i + 1 for i, c in enumerate(colunas) if p[f"{c}22"]]
                marcados += [17 + i for i, c in enumerate("RSTU") if p[f"{c}23"]]
                self.assertEqual(r.amplitudes_fora, marcados)
                self.assertEqual(r.resultado, m.DECISAO_QUALIDADE)

    def test_conta_o_subgrupo_20_e_aponta_medias(self):
        # Correção aprovada: o formulário (V23) não soma o subgrupo 20 (U23).
        caso = REFERENCIAS["ESTABILIDADE"]["fora_de_controle_5"]
        r = m.estabilidade(caso["entrada"]["subgrupos"])
        self.assertEqual(caso["planilha"]["V23"], 0)
        self.assertEqual(r.amplitudes_fora, [20])
        self.assertEqual(r.medias_fora, [8, 20])
        self.assertIn("Fora de controle", r.conclusao)

    def test_estavel(self):
        r = m.estabilidade(REFERENCIAS["ESTABILIDADE"]["estavel_5"]["entrada"]["subgrupos"])
        self.assertEqual((r.amplitudes_fora, r.medias_fora), ([], []))

    def test_tamanhos(self):
        with self.assertRaisesRegex(ValueError, "3 a 5"):
            m.estabilidade([[1, 2]] * 5)
        with self.assertRaisesRegex(ValueError, "Subgrupo 2"):
            m.estabilidade([[1, 2, 3], [1, 2]])
        with self.assertRaises(ValueError):
            m.estabilidade([[1, 2, 3]] * 21)


class ArredondamentoTests(unittest.TestCase):
    def test_meio_para_longe_do_zero(self):
        self.assertEqual(m.arredondar_excel(4.5), 5)
        self.assertEqual(m.arredondar_excel(2.5), 3)
        self.assertEqual(m.arredondar_excel(-2.5), -3)
        self.assertEqual(m.arredondar_excel(1.25, 1), 1.3)


if __name__ == "__main__":
    unittest.main()
