import unittest
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from core.arranque_calculo import (
    ATENDE, COEFICIENTES, DIAS_POR_CURVA, FATORES, NAO_ATENDE, PREVISTO, SEM_PRODUCAO,
    arredondar, plano_diario,
    curva_por_dias, curva_real, curva_teorica, decimal_exato, dia_produtivo, fator, ftq_plan,
    ftq_ppm,
    melhoria, valor_final, valor_inicial, valores_da_curva)

# Valores exibidos pelo Excel na folha EAEW_0-3_CS_POR_00-51-F01 (aba Dados,
# C13:J52), com valor inicial I7 = 50 000 e valor final J7 = 8 911.
GABARITO_F01 = {
    1: (50000, 47946, 45891, 41782, 37673, 33564, 31510, 29456, 27401, 25347,
        23703, 22470, 21238, 20416, 19594, 18772, 18361, 17951, 17540, 17129,
        16718, 16307, 15896, 15485, 15074, 14663, 14253, 13842, 13431, 13020,
        12609, 12198, 11787, 11376, 10965, 10555, 10144, 9733, 9322, 8911),
    2: (50000, 45891, 41782, 37673, 33564, 31510, 29456, 27401, 25347, 23703,
        22470, 21238, 20005, 19183, 18361, 17540, 16718, 15896, 15485, 15074,
        14663, 14253, 13842, 13431, 13020, 12609, 12198, 11787, 11376, 10965,
        10555, 10144, 9733, 9322, 8911),
    3: (50000, 45891, 39728, 35619, 31510, 29456, 27401, 25347, 23703, 22470,
        21238, 20005, 18772, 17951, 17129, 16307, 15485, 14663, 13842, 13020,
        12609, 12198, 11787, 11376, 10965, 10555, 10144, 9733, 9322, 8911),
    4: (50000, 43837, 37673, 33564, 29456, 27401, 25347, 23292, 21238, 19594,
        18361, 17129, 15896, 15074, 14253, 13431, 12609, 11787, 11376, 10965,
        10555, 10144, 9733, 9322, 8911),
    5: (47946, 39728, 33564, 29456, 25347, 22059, 19183, 17129, 15896, 15074,
        14253, 13431, 12609, 11787, 10965, 10555, 10144, 9733, 9322, 8911),
    6: (43837, 33564, 27401, 23292, 20005, 17540, 15074, 13431, 12198, 11376,
        10555, 10144, 9733, 9322, 8911),
    7: (37673, 29456, 19183, 15074, 13020, 11376, 10144, 9733, 9322, 8911),
    8: (29456, 21238, 15074, 10965, 8911),
}


class FolhaF01Test(unittest.TestCase):
    def test_all_180_cells_match_excel(self):
        conferidas = 0
        for curva, esperados in GABARITO_F01.items():
            calculados = [int(arredondar(v)) for v in valores_da_curva(50000, 8911, curva)]
            for dia, (calculado, excel) in enumerate(zip(calculados, esperados), start=1):
                with self.subTest(curva=curva, dia=dia):
                    self.assertEqual(calculado, excel)
                conferidas += 1
            self.assertEqual(len(calculados), len(esperados))
        self.assertEqual(conferidas, 180)

    def test_exact_values_without_float_noise(self):
        valores = valores_da_curva(50000, 8911, 1)
        self.assertEqual(valores[1], Decimal("47945.55"))  # 50000 − 0,05 × 41089
        self.assertEqual(valores[-1], Decimal(8911))
        self.assertTrue(all(isinstance(v, Decimal) for v in valores))

    def test_coefficient_table_shape(self):
        self.assertEqual(DIAS_POR_CURVA, {1: 40, 2: 35, 3: 30, 4: 25, 5: 20, 6: 15, 7: 10, 8: 5})
        for curva, ks in COEFICIENTES.items():
            with self.subTest(curva=curva):
                self.assertEqual(ks[-1], Decimal(1))
                self.assertTrue(all(a < b for a, b in zip(ks, ks[1:])))
                self.assertEqual(ks[0] == 0, curva <= 4)


class DocumentoTest(unittest.TestCase):
    """Exemplo do documento EAEW_0-3_CS_POR_00-51: 50 000 PPM, curva de 40 dias."""

    def test_document_example_initial_value(self):
        # o documento omite o fator D e chega a 300 000; com D ele entra na conta
        self.assertEqual(valor_inicial(50000, "A.2", "B.3", "C.1", "D.2"), Decimal(300000))
        self.assertEqual(valor_inicial(50000, "A.2", "B.3", "C.1", "D.3"), Decimal(360000))
        self.assertEqual(valor_inicial(50000, "A.2", "B.3", "C.1", "D.1"), Decimal(240000))

    def test_document_example_final_value(self):
        self.assertEqual(valor_final(50000, 1), Decimal(32500))
        self.assertEqual(valor_final(50000, 4), Decimal(40000))
        self.assertEqual(valor_final(50000, 8), Decimal(45000))

    def test_document_example_curve(self):
        teorica = curva_teorica(50000, "A.2", "B.3", "C.1", "D.3", curva_por_dias(40))
        self.assertEqual((teorica.curva, teorica.dias), (1, 40))
        self.assertEqual(teorica.fator_total, Decimal("7.2"))
        self.assertEqual(teorica.valores[0], Decimal(360000))     # X1
        self.assertEqual(teorica.valores[-1], Decimal(32500))     # X40
        self.assertEqual(teorica.valores[1], Decimal("343625"))   # 360000 − 0,05 × 327500
        self.assertEqual(teorica.meta_do_dia(41), Decimal(32500))  # depois da curva: final
        self.assertFalse(teorica.melhoria_manual)

    def test_all_factor_values(self):
        esperados = {"A.1": "2", "A.2": "1.5", "A.3": "1.0", "A.4": "0.8",
                     "B.1": "1", "B.2": "1.5", "B.3": "2",
                     "C.1": "2", "C.2": "1.5", "C.3": "1.2", "C.4": "1",
                     "D.1": "0.8", "D.2": "1", "D.3": "1.2"}
        self.assertEqual(sum(len(g[1]) for g in FATORES.values()), len(esperados))
        for codigo, valor in esperados.items():
            self.assertEqual(fator(codigo), Decimal(valor))
        self.assertEqual(fator(" a.2 "), Decimal("1.5"))

    def test_improvement_by_curve_and_manual(self):
        self.assertEqual([melhoria(c) for c in range(1, 9)],
                         [Decimal(x) for x in ("0.35",) * 3 + ("0.20",) * 3 + ("0.10",) * 2])
        self.assertEqual(melhoria(1, 0.25), Decimal("0.25"))
        self.assertEqual(melhoria(1, "0,3"), Decimal("0.3"))
        manual = curva_teorica(50000, "A.3", "B.1", "C.4", "D.2", 4, melhoria_manual="0.5")
        self.assertTrue(manual.melhoria_manual)
        self.assertEqual(manual.final, Decimal(25000))
        for invalida in (-0.1, 1, "1.5", "abc"):
            with self.assertRaises(ValueError):
                melhoria(1, invalida)


class FtqPpmTest(unittest.TestCase):
    def test_ppm_formula(self):
        self.assertEqual(ftq_ppm(3, 1500), Decimal("2000.00"))
        self.assertEqual(ftq_ppm(1, 3), Decimal("333333.33"))
        self.assertEqual(ftq_ppm(2, 3), Decimal("666666.67"))
        self.assertEqual(ftq_ppm(1, 3, casas=0), Decimal(333333))
        self.assertEqual(ftq_ppm(0, 800), Decimal("0.00"))
        self.assertIsNone(ftq_ppm(5, 0))

    def test_half_up_rounding_like_excel(self):
        self.assertEqual(arredondar(Decimal("2.5")), Decimal(3))
        self.assertEqual(arredondar(Decimal("3.5")), Decimal(4))
        self.assertEqual(arredondar(Decimal("-2.5")), Decimal(-3))
        self.assertEqual(ftq_ppm(1, 8, casas=0), Decimal(125000))
        self.assertEqual(ftq_ppm(1, 16, casas=0), Decimal(62500))
        self.assertEqual(ftq_ppm(1, 32, casas=0), Decimal(31250))
        self.assertEqual(ftq_ppm(1, 64, casas=0), Decimal(15625))
        self.assertEqual(ftq_ppm(1, 128, casas=0), Decimal(7813))  # 7812,5 → 7813

    def test_ppm_rejects_fractions_and_negatives(self):
        for defeitos, pecas in ((1.5, 10), (-1, 10), (1, -10), (1, 2.5)):
            with self.assertRaises(ValueError):
                ftq_ppm(defeitos, pecas)


class CurvaRealTest(unittest.TestCase):
    def setUp(self):
        # 300 000 → 32 500 em 40 dias (exemplo do documento com D.3)
        self.teorica = curva_teorica(50000, "A.2", "B.3", "C.1", "D.3", 1)

    def test_production_day_turns_at_first_shift_start(self):
        virada = time(5, 30)
        self.assertEqual(dia_produtivo(datetime(2027, 1, 5, 2, 0), virada), date(2027, 1, 4))
        self.assertEqual(dia_produtivo(datetime(2027, 1, 5, 5, 29), virada), date(2027, 1, 4))
        self.assertEqual(dia_produtivo(datetime(2027, 1, 5, 5, 30), virada), date(2027, 1, 5))
        self.assertEqual(dia_produtivo(datetime(2027, 1, 5, 23, 59), virada), date(2027, 1, 5))

    def test_only_days_with_production_advance_the_curve(self):
        inicio = date(2027, 1, 4)
        pecas = {date(2027, 1, 3): 100,       # antes do início: ignorado
                 date(2027, 1, 4): 200, date(2027, 1, 5): 0,  # dia 5 sem produção
                 date(2027, 1, 6): 400}
        defeitos = {date(2027, 1, 4): 72, date(2027, 1, 6): 138, date(2027, 1, 7): 3}
        dias = curva_real(self.teorica, inicio, pecas, defeitos)
        self.assertEqual([(d.data.day, d.dia, d.situacao) for d in dias],
                         [(4, 1, ATENDE), (6, 2, NAO_ATENDE), (7, None, SEM_PRODUCAO)])
        # dia 1: 72 × 10⁶ ÷ 200 = 360 000 = meta → atende (igual vale)
        self.assertEqual((dias[0].ftq, dias[0].meta), (Decimal(360000), Decimal(360000)))
        # dia 2: 138 × 10⁶ ÷ 400 = 345 000 > meta 343 625
        self.assertEqual((dias[1].ftq, dias[1].meta), (Decimal(345000), Decimal(343625)))

    def test_exact_comparison_without_rounding(self):
        inicio = date(2027, 1, 4)
        # meta do dia 1 = 360 000; 1 defeito em 3 peças = 333 333,33… → atende
        dia = curva_real(self.teorica, inicio, {inicio: 3}, {inicio: 1})[0]
        self.assertEqual(dia.situacao, ATENDE)
        self.assertEqual(arredondar(dia.ftq, 2), Decimal("333333.33"))
        # 360 001 PPM fica acima por 1 PPM: 360 001 defeitos em 10⁶ peças
        dia = curva_real(self.teorica, inicio, {inicio: 1_000_000}, {inicio: 360_001})[0]
        self.assertEqual(dia.situacao, NAO_ATENDE)

    def test_after_curve_end_target_is_final_value(self):
        inicio = date(2027, 1, 1)
        pecas = {inicio + timedelta(days=i): 1000 for i in range(42)}
        dias = curva_real(self.teorica, inicio, pecas, {})
        self.assertEqual([d.dia for d in dias][-2:], [41, 42])
        self.assertEqual(dias[-1].meta, Decimal(32500))
        self.assertTrue(all(d.situacao == ATENDE and d.ftq == 0 for d in dias))
        with self.assertRaises(ValueError):
            curva_real(self.teorica, inicio, {inicio: -1}, {})


class FtqPlanTest(unittest.TestCase):
    """Coluna M da curva da engenharia: defeitos permitidos no turno."""

    def setUp(self):
        self.teorica = curva_teorica(50000, "A.2", "B.3", "C.1", "D.3", 1)  # 360 000 → 32 500
        self.d = [date(2027, 1, 4) + timedelta(days=i) for i in range(5)]

    def test_plan_follows_real_days_then_planned_days(self):
        d = self.d
        planejado = {d[0]: Decimal(100), d[1]: Decimal("93.15"), d[2]: Decimal(0),
                     d[3]: Decimal(200), d[4]: None}
        # d1 teve produção real 0 (não avança); depois de d1 vale o planejado
        linhas = ftq_plan(self.teorica, d[0], {d[0]: 50, d[1]: 0}, planejado)
        self.assertEqual([(l.dia, l.ftq_plan) for l in linhas], [
            (1, Decimal(36)),                       # 360 000 × 100 ÷ 10⁶
            (None, None),                           # produção real zero
            (None, None),                           # planejado zero
            (2, Decimal("68.725")),                 # 343 625 × 200 ÷ 10⁶
            (None, None),                           # planejado inválido (#REF!)
        ])
        self.assertEqual(linhas[3].meta, Decimal(343625))

    def test_plan_without_real_production_uses_planned_days(self):
        d = self.d
        linhas = ftq_plan(self.teorica, d[0], {}, {d[0]: Decimal("93.15"), d[1]: Decimal("153.9")})
        self.assertEqual([l.dia for l in linhas], [1, 2])
        self.assertEqual(linhas[0].ftq_plan, Decimal("33.534"))       # 360 000 × 93,15 ÷ 10⁶
        self.assertEqual(linhas[1].ftq_plan, Decimal("52.8838875"))   # 343 625 × 153,9 ÷ 10⁶
        # datas antes do início não entram
        self.assertEqual(ftq_plan(self.teorica, d[1], {}, {d[0]: Decimal(1)}), [])


class FtqPlanTurnosTest(unittest.TestCase):
    def test_one_numbering_for_all_shifts(self):
        teorica = curva_teorica(50000, "A.2", "B.3", "C.1", "D.3", 1)
        d = [date(2027, 1, 4) + timedelta(days=i) for i in range(3)]
        # 1º turno com #REF! no 2º dia; o 2º turno produz nos três dias
        primeiro = {d[0]: Decimal(100), d[1]: None, d[2]: Decimal(100)}
        segundo = {x: Decimal(50) for x in d}
        planejado = {x: {"1º": primeiro[x], "2º": segundo[x]} for x in d}
        dias = {x.data: x.dia for x in plano_diario(teorica, d[0], {}, planejado, {})}
        self.assertEqual(dias, {d[0]: 1, d[1]: 2, d[2]: 3})
        linhas = ftq_plan(teorica, d[0], {}, primeiro, dias)
        self.assertEqual([(x.dia, x.ftq_plan) for x in linhas],
                         [(1, Decimal(36)), (2, None), (3, Decimal("32.725"))])
        # sem a numeração conjunta, o 1º turno pularia o dia com #REF! (dia 3 viraria 2)
        self.assertEqual([x.dia for x in ftq_plan(teorica, d[0], {}, primeiro)], [1, None, 2])


class PlanoDiarioTest(unittest.TestCase):
    """Defeitos permitidos por dia (visão principal da tela)."""

    def setUp(self):
        self.teorica = curva_teorica(50000, "A.2", "B.3", "C.1", "D.3", 1)  # 360 000 → 32 500
        self.d = [date(2027, 1, 4) + timedelta(days=i) for i in range(6)]

    def test_real_days_use_real_pieces_future_days_use_plan(self):
        d = self.d
        pecas = {d[0]: {"1º": 100, "2º": 50}, d[1]: {"1º": 0}, d[2]: {"1º": 200}}
        plano = {x: {"1º": Decimal("93.15"), "2º": Decimal("124.8")} for x in d}
        plano[d[4]] = {"1º": Decimal(0), "2º": Decimal(0)}     # feriado planejado
        plano[d[5]] = {"1º": Decimal(10), "2º": None}           # #REF! no 2º turno
        defeitos = {d[0]: 54, d[2]: 69}
        dias = plano_diario(self.teorica, d[0], pecas, plano, defeitos)
        self.assertEqual([(x.data.day, x.dia, x.situacao) for x in dias], [
            (4, 1, ATENDE), (6, 2, NAO_ATENDE), (7, 3, PREVISTO), (9, 4, PREVISTO)])
        # dia 1: 360 000 × (100 + 50) ÷ 10⁶ = 54 permitidos; 54 ocorridos → atende (igual vale)
        self.assertEqual(dias[0].permitidos_turno, {"1º": Decimal(36), "2º": Decimal(18)})
        self.assertEqual(dias[0].permitidos, Decimal(54))
        # dia 2 (o dia 5/1 não produziu): 343 625 × 200 ÷ 10⁶ = 68,725 → 69 estoura
        self.assertEqual(dias[1].permitidos, Decimal("68.725"))
        # dia 3, futuro: 327 250 × (93,15 + 124,8) ÷ 10⁶
        self.assertEqual(dias[2].permitidos, Decimal("71.3241375"))
        self.assertEqual(dias[2].planejado, Decimal("217.95"))
        # turno com produção planejada inválida: sem total
        self.assertEqual(dias[3].permitidos_turno["2º"], None)
        self.assertIsNone(dias[3].permitidos)

    def test_same_verdict_as_ppm(self):
        d = self.d[0]
        for defeitos, pecas in ((1, 3), (36, 100), (37, 100), (360_001, 1_000_000)):
            ppm = curva_real(self.teorica, d, {d: pecas}, {d: defeitos})[0].situacao
            qtd = plano_diario(self.teorica, d, {d: {"1º": pecas}}, {}, {d: defeitos})[0].situacao
            self.assertEqual(ppm, qtd, (defeitos, pecas))

    def test_defects_without_production(self):
        d = self.d
        dias = plano_diario(self.teorica, d[0], {d[1]: {"1º": 100}}, {}, {d[0]: 2, d[3]: 1})
        self.assertEqual([(x.data.day, x.situacao) for x in dias],
                         [(4, SEM_PRODUCAO), (5, ATENDE), (7, SEM_PRODUCAO)])


class ValidacaoTest(unittest.TestCase):
    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            valor_inicial(0, "A.1", "B.1", "C.1", "D.1")
        with self.assertRaises(ValueError):
            valor_inicial(50000, "A.1", "A.1", "C.1", "D.1")  # B trocado por A
        with self.assertRaises(ValueError):
            valor_inicial(50000, "A.5", "B.1", "C.1", "D.1")
        with self.assertRaises(ValueError):
            valor_inicial(50000, "A.1", "B.1", "C.1", "")
        for curva in (0, 9, "1", True, 1.0):
            with self.assertRaises(ValueError):
                valor_final(50000, curva)
        with self.assertRaises(ValueError):
            curva_por_dias(22)
        with self.assertRaises(ValueError):
            curva_teorica(50000, "A.1", "B.1", "C.1", "D.1", 1).meta_do_dia(0)

    def test_decimal_conversion(self):
        self.assertEqual(decimal_exato(0.1), Decimal("0.1"))
        self.assertEqual(decimal_exato("12,5"), Decimal("12.5"))
        self.assertEqual(decimal_exato(" 50000 "), Decimal(50000))
        for invalido in ("50.000,5", "nan", "inf", None, True, ""):
            with self.assertRaises(ValueError):
                decimal_exato(invalido)


if __name__ == "__main__":
    unittest.main()
