"""Validação do cálculo de MSA contra os formulários padrão (nota 2 da matriz).

"Para validar o software: digitar na planilha alterada as bases dos estudos da
planilha padrão, confrontar os valores encontrados com os da planilha padrão e
simular a análise de todo o range de resultados APROVADO e REPROVADO."

Este script preenche cópias dos formulários originais do procedimento
EAGP_4-3_CS_07 (F01, F04, F05) com conjuntos de dados de teste, recalcula
no LibreOffice (sem macros) e grava as entradas e os resultados de cada
célula em ``tests/dados/msa_referencias.json``. Os testes
(``tests/test_msa_calculo.py``) comparam ``core.msa_calculo`` com esses
valores, então o LibreOffice só é necessário para regenerar o arquivo.

Uso:
    python tools/msa_validacao.py [pasta_dos_formularios] [--soffice caminho]
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path

import openpyxl

RAIZ = Path(__file__).resolve().parents[1]
SAIDA = RAIZ / "tests" / "dados" / "msa_referencias.json"
SOFFICE_PADRAO = r"C:\Program Files\LibreOffice\program\soffice.exe"
F01 = "EAGP_4-3_CS_07-F01_EN.xlsm"
F04 = "EAGP_4-3_CS_07-F04_EN.xlsx"
F05 = "EAGP_4-3_CS_07-F05_EN.xlsm"
_COLUNAS = "DEFGHIJKLM"

# ---------------------------------------------------------------------------
# Conjuntos de dados
# ---------------------------------------------------------------------------

# Exemplo de R&R do manual MSA (AIAG, 4ª ed.): 3 operadores × 3 repetições × 10 peças.
AIAG_RR = {
    "A": [[0.29, -0.56, 1.34, 0.47, -0.80, 0.02, 0.59, -0.31, 2.26, -1.36],
          [0.41, -0.68, 1.17, 0.50, -0.92, -0.11, 0.75, -0.20, 1.99, -1.25],
          [0.64, -0.58, 1.27, 0.64, -0.84, -0.21, 0.66, -0.17, 2.01, -1.31]],
    "B": [[0.08, -0.47, 1.19, 0.01, -0.56, -0.20, 0.47, -0.63, 1.80, -1.68],
          [0.25, -1.22, 0.94, 1.03, -1.20, 0.22, 0.55, 0.08, 2.12, -1.62],
          [0.07, -0.68, 1.34, 0.20, -1.28, 0.06, 0.83, -0.34, 2.19, -1.50]],
    "C": [[0.04, -1.38, 0.88, 0.14, -1.46, -0.29, 0.02, -0.46, 1.77, -1.49],
          [-0.11, -1.13, 1.09, 0.20, -1.07, -0.67, 0.01, -0.56, 1.45, -1.77],
          [-0.15, -0.96, 0.67, 0.11, -1.45, -0.49, 0.21, -0.49, 1.87, -2.16]],
}
PEQUENO_RR = {  # 2 operadores × 2 repetições × 5 peças, sistema bom
    "A": [[10.02, 10.11, 9.95, 10.20, 9.88], [10.03, 10.10, 9.96, 10.21, 9.87]],
    "B": [[10.01, 10.12, 9.95, 10.19, 9.89], [10.02, 10.11, 9.94, 10.20, 9.88]],
}
# O mesmo exemplo sem a leitura discrepante do operador B (peça 4, repetição 2:
# 1,03 → 0,10), para exercitar a zona 10–30% sem a reprovação por amplitude.
AIAG_LIMPO = {op: [list(linha) for linha in tentativas] for op, tentativas in AIAG_RR.items()}
AIAG_LIMPO["B"][1][3] = 0.10
FORA_UCL_RR = {  # 2 operadores × 3 repetições × 5 peças, uma amplitude estourada
    "A": [[5.10, 5.32, 4.95, 5.20, 5.05], [5.11, 5.30, 4.96, 5.22, 5.04],
          [5.12, 5.31, 4.94, 5.21, 5.06]],
    "B": [[5.09, 5.33, 4.95, 5.60, 5.05], [5.10, 5.31, 4.97, 5.19, 5.03],
          [5.11, 5.32, 4.96, 5.20, 5.05]],
}

CASOS_F01 = {
    "aiag_variacao_total": {"medicoes": AIAG_RR, "metodo": "VT", "usl": 2.5, "lsl": -2.5},
    "aiag_tolerancia_rpn_100": {"medicoes": AIAG_RR, "metodo": "TOLERANCIA", "usl": 4,
                                "lsl": -4, "avaliacao": "BREAKPOINT", "rpn": 100},
    "aiag_tolerancia_rpn_200": {"medicoes": AIAG_RR, "metodo": "TOLERANCIA", "usl": 4,
                                "lsl": -4, "avaliacao": "BREAKPOINT", "rpn": 200},
    "aiag_tolerancia_sem_rpn": {"medicoes": AIAG_RR, "metodo": "TOLERANCIA", "usl": 4,
                                "lsl": -4, "avaliacao": "BREAKPOINT"},
    # %GRR > 30% com RPN pequeno: o formulário aprova pelo breakpoint (corrigido no SGQ)
    "aiag_tolerancia_estreita_rpn_10": {"medicoes": AIAG_RR, "metodo": "TOLERANCIA", "usl": 1,
                                        "lsl": -1, "avaliacao": "BREAKPOINT", "rpn": 10},
    "limpo_vt": {"medicoes": AIAG_LIMPO, "metodo": "VT", "usl": 2.5, "lsl": -2.5},
    "limpo_rpn_100": {"medicoes": AIAG_LIMPO, "metodo": "TOLERANCIA", "usl": 4, "lsl": -4,
                      "avaliacao": "BREAKPOINT", "rpn": 100},
    "limpo_rpn_200": {"medicoes": AIAG_LIMPO, "metodo": "TOLERANCIA", "usl": 4, "lsl": -4,
                      "avaliacao": "BREAKPOINT", "rpn": 200},
    "limpo_sem_rpn": {"medicoes": AIAG_LIMPO, "metodo": "TOLERANCIA", "usl": 4, "lsl": -4,
                      "avaliacao": "BREAKPOINT"},
    "limpo_matriz_risco": {"medicoes": AIAG_LIMPO, "metodo": "TOLERANCIA", "usl": 4,
                           "lsl": -4, "avaliacao": "MATRIZ_RISCO"},
    # %GRR > 30% com RPN pequeno: o formulário aprova pelo breakpoint (corrigido no SGQ)
    "limpo_estreita_rpn_10": {"medicoes": AIAG_LIMPO, "metodo": "TOLERANCIA", "usl": 1,
                              "lsl": -1, "avaliacao": "BREAKPOINT", "rpn": 10},
    "limpo_largo": {"medicoes": AIAG_LIMPO, "metodo": "TOLERANCIA", "usl": 20, "lsl": -20},
    "pequeno_aprovado": {"medicoes": PEQUENO_RR, "metodo": "TOLERANCIA", "usl": 11, "lsl": 9},
    "amplitude_fora_do_limite": {"medicoes": FORA_UCL_RR, "metodo": "TOLERANCIA", "usl": 6,
                                 "lsl": 4},
}

# Exemplo que já vem no F04 (aba "Hard Gage Study Example").
_EXEMPLO_F04_REF = [1, 1, 0, 0, 0, 1, 1, 1, 0, 1, 0, 0, 1, 1, 0, 1, 0, 1, 0, 1, 1, 1, 1, 1, 0,
                    0, 0, 0, 1, 0]


def _atributo(n: int, ruins: int, erros: int, semente: int) -> dict:
    sorteio = random.Random(semente)
    ref = [0] * ruins + [1] * (n - ruins)
    sorteio.shuffle(ref)
    leituras = {op: [list(ref) for _ in range(3)] for op in "ABC"}
    for _ in range(erros):
        op, t, p = sorteio.choice("ABC"), sorteio.randrange(3), sorteio.randrange(n)
        leituras[op][t][p] = 1 - leituras[op][t][p]
    return {"leituras": leituras, "referencia": ref}


def _exemplo_f04() -> dict:
    leituras = {op: [list(_EXEMPLO_F04_REF) for _ in range(3)] for op in "ABC"}
    leituras["A"][1][25] = 1   # peça 26: A-2 = 1
    leituras["C"][2][25] = 1   # peça 26: C-3 = 1
    return {"leituras": leituras, "referencia": list(_EXEMPLO_F04_REF)}


CASOS_F04 = {
    "exemplo_do_formulario": _exemplo_f04(),
    "trinta_com_erros": _atributo(30, 12, 9, 7),
    "trinta_muitos_erros": _atributo(30, 15, 40, 11),
    "cinquenta_com_erros": _atributo(50, 18, 10, 23),
}

CASOS_TENDENCIA = {
    "centrada": {"leituras": [5.8, 5.7, 5.9, 5.9, 6.0, 6.1, 6.0, 6.1, 6.4, 6.3, 6.0, 6.1],
                 "referencia": 6.0, "usl": 8.0, "lsl": 4.0},
    "deslocada": {"leituras": [6.25, 6.31, 6.28, 6.30, 6.27, 6.33, 6.29, 6.26, 6.32, 6.30,
                               6.28, 6.31], "referencia": 6.0, "usl": 7.5, "lsl": 4.5},
    "repetibilidade_alta": {"leituras": [5.8, 5.7, 5.9, 5.9, 6.0, 6.1, 6.0, 6.1, 6.4, 6.3, 6.0,
                                         6.1], "referencia": 6.0, "usl": 6.5, "lsl": 5.5},
}

AIAG_LINEARIDADE = {  # exemplo de linearidade do manual MSA (AIAG, 4ª ed.)
    "referencias": [2.0, 4.0, 6.0, 8.0, 10.0],
    "leituras": [
        [2.7, 2.5, 2.4, 2.5, 2.7, 2.3, 2.5, 2.5, 2.4, 2.4, 2.6, 2.4],
        [5.1, 3.9, 4.2, 5.0, 3.8, 3.9, 3.9, 3.9, 3.9, 4.0, 4.1, 3.8],
        [5.8, 5.7, 5.9, 5.9, 6.0, 6.1, 6.0, 6.1, 6.4, 6.3, 6.0, 6.1],
        [7.6, 7.7, 7.8, 7.7, 7.8, 7.8, 7.8, 7.7, 7.8, 7.5, 7.6, 7.7],
        [9.1, 9.3, 9.5, 9.3, 9.4, 9.5, 9.5, 9.5, 9.6, 9.2, 9.3, 9.4],
    ],
}


def _linearidade_boa() -> dict:
    sorteio = random.Random(5)
    refs = [1.0, 3.0, 5.0, 7.0, 9.0]
    return {"referencias": refs,
            "leituras": [[round(r + sorteio.gauss(0, 0.02), 3) for _ in range(12)] for r in refs]}


CASOS_LINEARIDADE = {"aiag": AIAG_LINEARIDADE, "boa": _linearidade_boa()}


def _estabilidade(tamanho: int, semente: int, extra: dict | None = None) -> list[list[float]]:
    sorteio = random.Random(semente)
    grupos = [[round(10 + sorteio.gauss(0, 0.05), 3) for _ in range(tamanho)] for _ in range(20)]
    for (grupo, leitura), valor in (extra or {}).items():
        grupos[grupo][leitura] = valor
    return grupos


CASOS_ESTABILIDADE = {
    "estavel_5": {"subgrupos": _estabilidade(5, 1)},
    # subgrupo 20 com amplitude fora do limite (o formulário não conta) e
    # subgrupo 8 com a média fora
    "fora_de_controle_5": {"subgrupos": _estabilidade(5, 4, {(19, 0): 10.6, (7, 0): 10.35,
                                                              (7, 1): 10.3, (7, 2): 10.32,
                                                              (7, 3): 10.31, (7, 4): 10.33})},
    "estavel_3": {"subgrupos": _estabilidade(3, 1)},
}

# ---------------------------------------------------------------------------
# Preenchimento dos formulários
# ---------------------------------------------------------------------------


def _preencher_f01(aba, caso: dict) -> None:
    medicoes = caso["medicoes"]
    ops, repeticoes, pecas = len(medicoes), len(medicoes["A"]), len(medicoes["A"][0])
    aba["E8"], aba["E9"], aba["E10"] = repeticoes, ops, pecas
    aba["N8"], aba["N9"] = caso["usl"], caso["lsl"]
    aba["Q2"] = 1 if caso["metodo"] == "TOLERANCIA" else 2
    aba["U65"] = 3 if caso.get("avaliacao") == "MATRIZ_RISCO" else 4
    aba["M73"] = caso.get("rpn")
    for op, linha0 in zip("ABC", (20, 25, 30)):
        for t in range(3):
            for p in range(10):
                valor = None
                if op in medicoes and t < repeticoes and p < pecas:
                    valor = medicoes[op][t][p]
                aba[f"{_COLUNAS[p]}{linha0 + t}"] = valor


SAIDAS_F01 = ("O37", "O38", "O36", "O39", "E49", "E52", "E55", "E58", "E61", "K11", "M48",
              "M51", "M54", "M57", "L61", "M61", "L62", "J73", "B75", "U41")


def _preencher_f04(aba, caso: dict) -> None:
    for p, ref in enumerate(caso["referencia"]):
        linha = 8 + p
        for i, op in enumerate("ABC"):
            for t in range(3):
                aba.cell(linha, 2 + 3 * i + t, caso["leituras"][op][t][p])
        aba.cell(linha, 11, ref)


SAIDAS_F04 = {
    30: ("E68", "F68", "F69", "K68", "L68", "M68", "B74", "C74", "D74", "E74", "F74", "B75",
         "C75", "D75", "E75", "F75", "B76", "C76", "D76", "E76", "F76", "J91", "J92", "J93",
         "L91", "L92", "L93", "M91", "M92", "M93", "I94", "K38"),
    50: ("E88", "F88", "F89", "K88", "L88", "M88", "B94", "C94", "D94", "E94", "F94", "B95",
         "C95", "D95", "E95", "F95", "B96", "C96", "D96", "E96", "F96", "J111", "J112", "J113",
         "L111", "L112", "L113", "M111", "M112", "M113", "I114", "K98"),
}


def _preencher_tendencia(aba, caso: dict) -> None:
    aba["B6"], aba["B7"], aba["C6"] = caso["usl"], caso["lsl"], caso["referencia"]
    for i, valor in enumerate(caso["leituras"]):
        aba[f"C{10 + i}"] = valor


SAIDAS_TENDENCIA = ("C22", "C24", "C25", "C26", "C27", "X26", "N24", "E32", "I32", "E37")


def _preencher_linearidade(aba, caso: dict) -> None:
    for j, ref in enumerate(caso["referencias"]):
        coluna = "CDEFG"[j]
        aba[f"{coluna}8"] = ref
        for i, valor in enumerate(caso["leituras"][j]):
            aba[f"{coluna}{10 + i}"] = valor


SAIDAS_LINEARIDADE = ("C18", "C19", "G19", "C22", "D31", "D47", "D48", "D55", "J18", "F61",
                      "H25", "H26", "H27", "H28", "H29", "I25", "I29", "K25", "K29")


def _preencher_estabilidade(aba, caso: dict) -> None:
    for g, grupo in enumerate(caso["subgrupos"]):
        for i, valor in enumerate(grupo):
            if g < 16:
                aba.cell(7 + i, 2 + g, valor)
            else:
                aba.cell(16 + i, 2 + g - 16, valor)


SAIDAS_ESTABILIDADE = ("O4", "Q15", "Q16", "Q17", "Q18", "Q19", "O16", "V23",
                       *[f"{c}22" for c in ("R", "S", "T", "U", "V", "W", "X", "Y", "Z", "AA",
                                            "AB", "AC", "AD", "AE", "AF", "AG")],
                       "R23", "S23", "T23", "U23")

# ---------------------------------------------------------------------------
# LibreOffice
# ---------------------------------------------------------------------------

_PERFIL = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry"
 xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="ODFRecalcMode" oor:op="fuse"><value>0</value></prop></item>
</oor:items>
"""


def _recalcular(soffice: str, arquivos: list[Path], pasta: Path) -> dict[str, Path]:
    """Converte para .xlsx recalculando tudo (perfil próprio: recálculo sempre)."""
    perfil = pasta / "perfil"
    (perfil / "user").mkdir(parents=True, exist_ok=True)
    (perfil / "user" / "registrymodifications.xcu").write_text(_PERFIL, encoding="utf-8")
    saida = pasta / "recalculado"
    saida.mkdir(exist_ok=True)
    subprocess.run([soffice, f"-env:UserInstallation={perfil.as_uri()}", "--headless",
                    "--norestore", "--convert-to", "xlsx", "--outdir", str(saida),
                    *map(str, arquivos)], check=True, capture_output=True, timeout=600)
    return {a.stem: saida / f"{a.stem}.xlsx" for a in arquivos}



def _ler(arquivo: Path, aba: str, celulas) -> dict:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        folha = openpyxl.load_workbook(arquivo, data_only=True)[aba]
    return {c: folha[c].value for c in celulas}


def gerar(pasta_formularios: Path, soffice: str) -> dict:
    temporaria = Path(tempfile.mkdtemp(prefix="msa_validacao_"))
    try:
        entradas: list[tuple[str, str, str, dict, Path, str, tuple]] = []

        def copia(origem: str, nome: str, aba: str, preencher, caso: dict, saidas) -> None:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                livro = openpyxl.load_workbook(pasta_formularios / origem,
                                               keep_vba=origem.endswith(".xlsm"))
            preencher(livro[aba], caso)
            destino = temporaria / f"{nome}{Path(origem).suffix}"
            livro.save(destino)
            entradas.append((nome, origem, aba, caso, destino, aba, saidas))

        for nome, caso in CASOS_F01.items():
            copia(F01, f"F01_{nome}", "13 GRR ND", _preencher_f01, caso, SAIDAS_F01)
        for nome, caso in CASOS_F04.items():
            n = len(caso["referencia"])
            aba = "30 Hard Gage Study" if n == 30 else "50 Hard Gage Study"
            copia(F04, f"F04_{nome}", aba, _preencher_f04, caso, SAIDAS_F04[n])
        for nome, caso in CASOS_TENDENCIA.items():
            copia(F05, f"F05T_{nome}", "Bias", _preencher_tendencia, caso, SAIDAS_TENDENCIA)
        for nome, caso in CASOS_LINEARIDADE.items():
            copia(F05, f"F05L_{nome}", "Linearity Data Input", _preencher_linearidade, caso,
                  SAIDAS_LINEARIDADE)
        for nome, caso in CASOS_ESTABILIDADE.items():
            copia(F05, f"F05E_{nome}", "Stability Study", _preencher_estabilidade, caso,
                  SAIDAS_ESTABILIDADE)

        recalculados = _recalcular(soffice, [e[4] for e in entradas], temporaria)
        resultado: dict[str, dict] = {"F01": {}, "F04": {}, "TENDENCIA": {}, "LINEARIDADE": {},
                                      "ESTABILIDADE": {}}
        grupo = {"F01": "F01", "F04": "F04", "F05T": "TENDENCIA", "F05L": "LINEARIDADE",
                 "F05E": "ESTABILIDADE"}
        for nome, origem, aba, caso, destino, _, saidas in entradas:
            prefixo, caso_nome = nome.split("_", 1)
            aba_saida = "Linearity Results" if prefixo == "F05L" else aba
            resultado[grupo[prefixo]][caso_nome] = {
                "formulario": origem, "aba": aba_saida, "entrada": caso,
                "planilha": _ler(recalculados[destino.stem], aba_saida, saidas),
            }
        return resultado
    finally:
        shutil.rmtree(temporaria, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pasta", nargs="?", default=str(RAIZ.parent / "Planilhas"))
    parser.add_argument("--soffice", default=SOFFICE_PADRAO)
    argumentos = parser.parse_args()
    pasta = Path(argumentos.pasta)
    for nome in (F01, F04, F05):
        if not (pasta / nome).is_file():
            sys.exit(f"Formulário não encontrado: {pasta / nome}")
    dados = gerar(pasta, argumentos.soffice)
    SAIDA.parent.mkdir(parents=True, exist_ok=True)
    SAIDA.write_text(json.dumps(dados, ensure_ascii=False, indent=1, default=str) + "\n",
                     encoding="utf-8")
    total = sum(len(v) for v in dados.values())
    print(f"{total} caso(s) recalculado(s) no LibreOffice → {SAIDA}")


if __name__ == "__main__":
    main()
