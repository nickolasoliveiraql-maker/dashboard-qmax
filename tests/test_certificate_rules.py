import unittest

from core.certificate_rules import avaliar_correcao_com_incerteza


class CertificateRulesTests(unittest.TestCase):
    def test_accepts_finite_result_inside_both_limits(self):
        self.assertTrue(
            avaliar_correcao_com_incerteza(0.5, 0.2, -1.0, 1.0, True)
        )

    def test_rejects_result_whose_uncertainty_crosses_limit(self):
        self.assertFalse(
            avaliar_correcao_com_incerteza(0.9, 0.2, -1.0, 1.0, True)
        )

    def test_requires_finite_inputs_and_nonnegative_uncertainty(self):
        self.assertIsNone(
            avaliar_correcao_com_incerteza(float("nan"), 0.1, -1.0, 1.0, True)
        )
        self.assertIsNone(
            avaliar_correcao_com_incerteza(0.0, float("inf"), -1.0, 1.0, True)
        )
        self.assertIsNone(
            avaliar_correcao_com_incerteza(0.0, -0.1, -1.0, 1.0, True)
        )

    def test_maximum_only_mode_does_not_require_a_minimum(self):
        self.assertTrue(
            avaliar_correcao_com_incerteza(0.5, 0.2, None, 1.0, False)
        )


if __name__ == "__main__":
    unittest.main()
