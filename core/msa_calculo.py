"""Regras do MSA (procedimento EAGP_4-3_CS_07) — puras, sem banco.

Ciclo M1: tipos de estudo e vencimento da matriz, iguais à planilha
"2- SIQ MSA": o próximo estudo é o último mais 365 dias por ano de
periodicidade (5 anos = 1825 dias, a fórmula da coluna G) e a situação
compara só mês e ano com hoje (coluna K): mês do vencimento já passou →
vencido; é o mês corrente → a vencer; depois → no prazo.

Ciclo M2: os cálculos dos formulários do procedimento, célula a célula,
conferidos com os formulários recalculados no LibreOffice
(``tools/msa_validacao.py``, nota 2 da matriz):

- F01 — R&R por médias e amplitudes (``rr_medias_amplitudes``);
- F04 — atributo por tabulação cruzada (``atributo_tabulacao_cruzada``);
- F05 — tendência, linearidade e estabilidade.

Ciclo M3: ``calcular_estudo`` escolhe o cálculo pelo tipo do item (tela de
lançamento e gravação) e ``resumo_estudo`` resume os números no histórico.

Contas em float, como o Excel. Divergências dos formulários corrigidas com a
aprovação do usuário (2026-12-28): F01 reprova com ndc < 5 ou %GRR > 30% (no
formulário o ndc é texto e a regra nunca age, e o breakpoint aprovava acima
de 30%); F04 com 50 peças usa 150 decisões (o formulário divide por 90); F05
estabilidade conta as amplitudes dos 20 subgrupos (o formulário esquece o
20º) e também aponta médias fora dos limites, sem decidir sozinho. Também
não é repetido um efeito colateral do F01: peça cuja soma das leituras dá
exatamente zero sumia das médias.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
import math
import statistics
import unicodedata

ATRIBUTO = "ATRIBUTO"
ESTABILIDADE = "ESTABILIDADE"
LINEARIDADE = "LINEARIDADE"
RR = "R&R"
TENDENCIA = "TENDÊNCIA"
TIPOS_ESTUDO = (ATRIBUTO, ESTABILIDADE, LINEARIDADE, RR, TENDENCIA)
FORMULARIO_DO_TIPO = {  # formulário do procedimento que calcula cada tipo
    ATRIBUTO: "F04", ESTABILIDADE: "F05", LINEARIDADE: "F05", RR: "F01", TENDENCIA: "F05",
}

ANOS_PADRAO = 5
ANOS_MAXIMO = 20
DIAS_POR_ANO = 365  # a planilha soma 1825 dias para 5 anos (sem contar bissextos)

APROVADO = "APROVADO"
REPROVADO = "REPROVADO"
RESULTADOS = (APROVADO, REPROVADO)

NO_PRAZO = "No prazo"
A_VENCER = "A vencer"
VENCIDO = "Vencido"
SEM_ESTUDO = "Sem estudo"
SITUACAO_REPROVADO = "Reprovado"
SITUACOES = (VENCIDO, SITUACAO_REPROVADO, A_VENCER, NO_PRAZO, SEM_ESTUDO)


def _sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", texto)
                   if not unicodedata.combining(c))


_TIPOS_POR_CHAVE = {_sem_acento(t): t for t in TIPOS_ESTUDO} | {"R & R": RR, "RR": RR, "GRR": RR}


def tipo_estudo(valor) -> str:
    """Nome canônico do tipo ('Tendencia' → 'TENDÊNCIA'); recusa o desconhecido."""
    chave = _sem_acento(" ".join(str(valor or "").split()).upper())
    if chave not in _TIPOS_POR_CHAVE:
        raise ValueError(f"Tipo de estudo desconhecido: {str(valor or '')[:30] or '(vazio)'}. "
                         f"Use {', '.join(TIPOS_ESTUDO)}.")
    return _TIPOS_POR_CHAVE[chave]


def validar_anos(valor) -> int:
    try:
        anos = int(valor)
    except (TypeError, ValueError):
        raise ValueError("Informe a periodicidade em anos inteiros.") from None
    if isinstance(valor, bool) or anos != valor or not 1 <= anos <= ANOS_MAXIMO:
        raise ValueError(f"A periodicidade deve ser de 1 a {ANOS_MAXIMO} anos inteiros.")
    return anos


def proximo_estudo(ultimo: date | None, anos: int = ANOS_PADRAO) -> date | None:
    if ultimo is None:
        return None
    return ultimo + timedelta(days=DIAS_POR_ANO * validar_anos(anos))


def situacao(proximo: date | None, hoje: date, resultado: str = APROVADO) -> str:
    """Situação do item na matriz. Estudo reprovado vale mais que o prazo:
    o dispositivo não está liberado até um novo estudo aprovado."""
    if proximo is None:
        return SEM_ESTUDO
    if resultado == REPROVADO:
        return SITUACAO_REPROVADO
    if (proximo.year, proximo.month) < (hoje.year, hoje.month):
        return VENCIDO
    if (proximo.year, proximo.month) == (hoje.year, hoje.month):
        return A_VENCER
    return NO_PRAZO


# ---------------------------------------------------------------------------
# Apoio
# ---------------------------------------------------------------------------

PENDENTE = "PENDENTE"            # falta informação para decidir (RPN, matriz de risco)
DECISAO_QUALIDADE = "DECISÃO DA QUALIDADE"   # estabilidade: a Autoridade da Qualidade decide


def _numero(valor, rotulo: str) -> float:
    if isinstance(valor, bool):
        raise ValueError(f"{rotulo}: valor inválido.")
    if isinstance(valor, str):
        valor = valor.strip().replace(",", ".")
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        raise ValueError(f"{rotulo}: informe um número.") from None
    if not math.isfinite(numero):
        raise ValueError(f"{rotulo}: informe um número.")
    return numero


def _media(valores) -> float:
    valores = list(valores)
    return sum(valores) / len(valores)


def arredondar_excel(valor: float, casas: int = 0) -> float:
    """ROUND do Excel (meio para longe do zero)."""
    passo = Decimal(1).scaleb(-casas)
    return float(Decimal(repr(valor)).quantize(passo, rounding=ROUND_HALF_UP))


class _Resultado:
    def como_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# F01 — R&R por médias e amplitudes (aba "13 GRR ND")
# ---------------------------------------------------------------------------

TOLERANCIA = "TOLERANCIA"   # base: tolerância / 6 (liberação de produto)
VARIACAO_TOTAL = "VT"        # base: variação total do processo (melhoria)
METODOS_RR = (TOLERANCIA, VARIACAO_TOTAL)
BREAKPOINT = "BREAKPOINT"
MATRIZ_RISCO = "MATRIZ_RISCO"
AVALIACOES_RR = (BREAKPOINT, MATRIZ_RISCO)
OPERADORES = ("A", "B", "C")

K1 = {2: 0.8862, 3: 0.5908}                          # repetições (I49)
K2 = {2: 0.7071, 3: 0.5231}                          # operadores (I52)
K3 = {2: 0.7071, 3: 0.5231, 4: 0.4467, 5: 0.403, 6: 0.3742, 7: 0.3534, 8: 0.3375,
      9: 0.3249, 10: 0.3146}                         # peças (I59)
D4_RR = {2: 3.27, 3: 2.58}                           # limite das amplitudes (I39)
LIMITE_ACEITO = 10.0          # %GRR abaixo disso (ou igual): aprovado
LIMITE_REPROVADO = 30.0       # %GRR acima disso: reprovado (procedimento: 0–30%)
NDC_MINIMO = 5
BREAKPOINT_MAXIMO = 37.8      # RPN × %GRR/100


@dataclass
class ResultadoRR(_Resultado):
    metodo: str
    operadores: int
    repeticoes: int
    pecas: int
    media_operador: dict[str, float]
    amplitude_media_operador: dict[str, float]
    media_peca: list[float]
    amplitudes: dict[str, list[float]]      # por operador, uma por peça
    r_barra: float
    x_diff: float
    r_peca: float
    ucl_r: float
    amplitudes_fora: list[str]              # "A3" = operador A, peça 3
    ev: float
    av: float
    grr: float
    pv: float
    tv: float
    pct_ev: float
    pct_av: float
    pct_grr: float
    pct_pv: float
    ndc: float
    ndc_arredondado: int
    avaliacao: str
    rpn: float | None
    breakpoint: float | None
    resultado: str
    conclusao: str
    alertas: list[str] = field(default_factory=list)
    decisao_manual: bool = False            # decidido pela matriz de risco (exige justificativa)


def _medicoes_rr(medicoes) -> tuple[dict[str, list[list[float]]], int, int]:
    ops = [op for op in OPERADORES if op in medicoes and medicoes[op] is not None]
    extras = set(medicoes) - set(OPERADORES)
    if extras:
        raise ValueError(f"Operadores devem ser A, B e C (recebi {sorted(extras)[0]}).")
    if ops not in (["A", "B"], ["A", "B", "C"]):
        raise ValueError("O estudo deve ter 2 operadores (A e B) ou 3 (A, B e C).")
    repeticoes = len(medicoes["A"])
    if repeticoes not in (2, 3):
        raise ValueError("Cada operador mede 2 ou 3 vezes (repetições).")
    pecas = len(medicoes["A"][0]) if medicoes["A"] else 0
    if not 2 <= pecas <= 10:
        raise ValueError("O estudo deve ter de 2 a 10 peças.")
    dados: dict[str, list[list[float]]] = {}
    for op in ops:
        if len(medicoes[op]) != repeticoes:
            raise ValueError(f"Operador {op}: informe {repeticoes} repetições, como o operador A.")
        dados[op] = []
        for t, linha in enumerate(medicoes[op], start=1):
            if len(linha) != pecas:
                raise ValueError(f"Operador {op}, repetição {t}: informe as {pecas} peças.")
            dados[op].append([_numero(v, f"Operador {op}, repetição {t}, peça {p}")
                              for p, v in enumerate(linha, start=1)])
    return dados, repeticoes, pecas


def rr_medias_amplitudes(medicoes, usl, lsl, metodo: str = TOLERANCIA, *,
                         avaliacao: str = BREAKPOINT, rpn=None,
                         decisao_matriz_risco: str | None = None) -> ResultadoRR:
    """F01 (EAGP_4-3_CS_07-F01): ``medicoes[op][repetição][peça]``, op em A/B/C.

    Na zona de 10% a 30% o formulário pede uma avaliação: ``BREAKPOINT``
    (RPN do FMEA × %GRR < 37,8) ou ``MATRIZ_RISCO`` (decisão manual,
    ``decisao_matriz_risco`` = APROVADO/REPROVADO)."""
    if metodo not in METODOS_RR:
        raise ValueError("Escolha o método: tolerância ou variação total.")
    if avaliacao not in AVALIACOES_RR:
        raise ValueError("Escolha a avaliação da zona 10–30%: breakpoint ou matriz de risco.")
    dados, r, n = _medicoes_rr(medicoes)
    usl, lsl = _numero(usl, "LSE (USL)"), _numero(lsl, "LIE (LSL)")
    if usl <= lsl:
        raise ValueError("O limite superior (USL) deve ser maior que o inferior (LSL).")
    rpn = None if rpn in (None, "") else _numero(rpn, "RPN")
    if rpn is not None and rpn < 0:
        raise ValueError("RPN não pode ser negativo.")
    ops = list(dados)

    amplitudes = {op: [max(dados[op][t][p] for t in range(r)) - min(dados[op][t][p]
                                                                      for t in range(r))
                       for p in range(n)] for op in ops}
    media_op = {op: _media(_media(dados[op][t][p] for t in range(r)) for p in range(n))
                for op in ops}
    amp_op = {op: _media(amplitudes[op]) for op in ops}
    media_peca = [_media(dados[op][t][p] for op in ops for t in range(r)) for p in range(n)]
    r_barra = _media(amp_op.values())
    x_diff = max(media_op.values()) - min(media_op.values())
    r_peca = max(media_peca) - min(media_peca)
    ucl_r = r_barra * D4_RR[r]
    fora = [f"{op}{p + 1}" for op in ops for p in range(n) if amplitudes[op][p] > ucl_r]

    ev = r_barra * K1[r]
    termo = (x_diff * K2[len(ops)]) ** 2 - ev * ev / (n * r)
    av = 0.0 if termo < 0 else math.sqrt(termo)
    grr = math.sqrt(ev * ev + av * av)
    alertas: list[str] = []
    if metodo == TOLERANCIA:
        tv = (usl - lsl) / 6
        if grr > tv:
            alertas.append("GRR maior que tolerância/6: PV considerado zero.")
            pv = 0.0
        else:
            pv = math.sqrt(tv * tv - grr * grr)
    else:
        pv = r_peca * K3[n]
        tv = math.sqrt(grr * grr + pv * pv)
    if tv <= 0:
        raise ValueError("Variação total zero: confira as medições.")
    pct = {nome: valor / tv * 100 for nome, valor in
           (("ev", ev), ("av", av), ("grr", grr), ("pv", pv))}
    ndc = 1.41 * (pv / 0.001 if grr == 0 else pv / grr)
    ndc_inteiro = int(arredondar_excel(ndc))
    breakpoint = None if rpn is None else rpn * pct["grr"] / 100

    manual = False
    if fora:
        resultado, conclusao = REPROVADO, (
            "Amplitudes acima do limite (UCLr): repita as leituras dessas peças com o mesmo "
            "operador ou descarte-as e reavalie.")
    elif pct["grr"] > LIMITE_REPROVADO:
        resultado, conclusao = REPROVADO, "%GRR acima de 30%: o sistema de medição precisa melhorar."
    elif ndc_inteiro < NDC_MINIMO:
        resultado, conclusao = REPROVADO, ("Número de categorias distintas (ndc) menor que 5: o "
                                           "sistema de medição precisa melhorar.")
    elif pct["grr"] <= LIMITE_ACEITO:
        resultado, conclusao = APROVADO, "%GRR até 10%: sistema de medição aprovado."
    elif avaliacao == BREAKPOINT:
        if breakpoint is None or rpn == 0:
            resultado, conclusao = PENDENTE, ("%GRR entre 10% e 30%: informe o RPN do FMEA da "
                                              "característica para o breakpoint.")
        elif breakpoint > BREAKPOINT_MAXIMO:
            resultado, conclusao = REPROVADO, (f"Breakpoint {arredondar_excel(breakpoint, 1)} acima "
                                               "de 37,8: o sistema de medição precisa melhorar.")
        else:
            resultado, conclusao = APROVADO, (f"%GRR entre 10% e 30% com breakpoint "
                                              f"{arredondar_excel(breakpoint, 1)} até 37,8: aprovado.")
    else:
        decisao = (decisao_matriz_risco or "").strip().upper()
        if decisao not in RESULTADOS:
            resultado, conclusao = PENDENTE, ("%GRR entre 10% e 30%: decida pela matriz de risco "
                                              "do FMEA (EAGP_4-3_ME-EUO_05-A01) e justifique.")
        else:
            manual = True
            resultado, conclusao = decisao, ("%GRR entre 10% e 30%: "
                                             f"{decisao.lower()} pela matriz de risco do FMEA.")
    return ResultadoRR(
        metodo=metodo, operadores=len(ops), repeticoes=r, pecas=n, media_operador=media_op,
        amplitude_media_operador=amp_op, media_peca=media_peca, amplitudes=amplitudes,
        r_barra=r_barra, x_diff=x_diff, r_peca=r_peca, ucl_r=ucl_r, amplitudes_fora=fora,
        ev=ev, av=av, grr=grr, pv=pv, tv=tv, pct_ev=pct["ev"], pct_av=pct["av"],
        pct_grr=pct["grr"], pct_pv=pct["pv"], ndc=ndc, ndc_arredondado=ndc_inteiro,
        avaliacao=avaliacao, rpn=rpn, breakpoint=breakpoint, resultado=resultado,
        conclusao=conclusao, alertas=alertas, decisao_manual=manual)


# ---------------------------------------------------------------------------
# F04 — atributo por tabulação cruzada (abas "30/50 Hard Gage Study")
# ---------------------------------------------------------------------------

PECAS_ATRIBUTO = (30, 50)
ACEITAVEL = "Aceitável"
MARGINAL = "Marginalmente aceitável"
INACEITAVEL = "Inaceitável"


@dataclass
class TabelaCruzada(_Resultado):
    um_um: int          # linha 1 × coluna 1
    um_zero: int
    zero_um: int
    zero_zero: int
    total: int
    kappa: float | None


@dataclass
class ResultadoAtributo(_Resultado):
    pecas: int
    pecas_ruins: int
    entre_operadores: dict[str, TabelaCruzada]   # "A×B", "A×C", "B×C"
    contra_referencia: dict[str, TabelaCruzada]  # "A", "B", "C"
    acerto_bom: dict[str, int]       # as 3 leituras = 1 e peça boa
    acerto_ruim: dict[str, int]      # as 3 leituras = 0 e peça ruim
    erro_bom: dict[str, int]         # as 3 leituras = 0 e peça boa
    erro_ruim: dict[str, int]        # as 3 leituras = 1 e peça ruim
    misto: dict[str, int]
    eficacia: dict[str, float]
    taxa_perda: dict[str, float]          # ruim chamada de boa (erro tipo II)
    taxa_falso_alarme: dict[str, float | None]   # boa chamada de ruim (erro tipo I)
    classificacao: dict[str, str]
    resultado: str
    conclusao: str


def _kappa(a: list[int], b: list[int]) -> TabelaCruzada:
    total = len(a)
    n11 = sum(1 for x, y in zip(a, b) if x == 1 and y == 1)
    n10 = sum(1 for x, y in zip(a, b) if x == 1 and y == 0)
    n01 = sum(1 for x, y in zip(a, b) if x == 0 and y == 1)
    n00 = total - n11 - n10 - n01
    linha1, coluna1 = n11 + n10, n11 + n01
    linha0, coluna0 = n01 + n00, n10 + n00
    esperado = (linha1 * coluna1 + linha0 * coluna0) / total / total
    kappa = None if esperado == 1 else ((n11 + n00) / total - esperado) / (1 - esperado)
    return TabelaCruzada(n11, n10, n01, n00, total, kappa)


def _binario(valor, rotulo: str) -> int:
    if valor in (0, 1, "0", "1") and not isinstance(valor, bool):
        return int(valor)
    if isinstance(valor, float) and valor in (0.0, 1.0):
        return int(valor)
    raise ValueError(f"{rotulo}: use 1 (passa) ou 0 (falha).")


def _classificar(eficacia: float, perda: float, falso: float | None) -> str:
    if falso is None:
        return INACEITAVEL
    if eficacia >= 90 and perda <= 2 and falso <= 5:
        return ACEITAVEL
    if eficacia >= 80 and perda <= 5 and falso <= 10:
        return MARGINAL
    return INACEITAVEL


def atributo_tabulacao_cruzada(leituras, referencia) -> ResultadoAtributo:
    """F04: ``leituras[op][repetição][peça]`` (A, B e C × 3 repetições) e
    ``referencia[peça]`` (1 = peça boa, 0 = ruim); 30 ou 50 peças."""
    n = len(referencia or [])
    if n not in PECAS_ATRIBUTO:
        raise ValueError("O estudo de atributo usa 30 ou 50 peças.")
    ref = [_binario(v, f"Referência da peça {p}") for p, v in enumerate(referencia, start=1)]
    if set(leituras or {}) != set(OPERADORES):
        raise ValueError("O estudo de atributo usa 3 operadores (A, B e C).")
    dados: dict[str, list[list[int]]] = {}
    for op in OPERADORES:
        if len(leituras[op]) != 3 or any(len(linha) != n for linha in leituras[op]):
            raise ValueError(f"Operador {op}: informe as 3 repetições das {n} peças.")
        dados[op] = [[_binario(v, f"Operador {op}, repetição {t}, peça {p}")
                      for p, v in enumerate(linha, start=1)]
                     for t, linha in enumerate(leituras[op], start=1)]

    def em_serie(op):  # repetição 1 das n peças, depois a 2, depois a 3
        return [v for linha in dados[op] for v in linha]

    ref3 = ref * 3
    entre = {f"{a}×{b}": _kappa(em_serie(a), em_serie(b))
             for a, b in (("A", "B"), ("A", "C"), ("B", "C"))}
    contra = {op: _kappa(em_serie(op), ref3) for op in OPERADORES}
    ruins = ref.count(0)
    bons = n - ruins
    acerto_bom, acerto_ruim, erro_bom, erro_ruim, misto = {}, {}, {}, {}, {}
    eficacia, perda, falso, classe = {}, {}, {}, {}
    for op in OPERADORES:
        trios = list(zip(*dados[op]))
        acerto_bom[op] = sum(1 for t, r in zip(trios, ref) if set(t) == {1} and r == 1)
        acerto_ruim[op] = sum(1 for t, r in zip(trios, ref) if set(t) == {0} and r == 0)
        erro_bom[op] = sum(1 for t, r in zip(trios, ref) if set(t) == {0} and r == 1)
        erro_ruim[op] = sum(1 for t, r in zip(trios, ref) if set(t) == {1} and r == 0)
        misto[op] = n - acerto_bom[op] - acerto_ruim[op] - erro_bom[op] - erro_ruim[op]
        eficacia[op] = (acerto_bom[op] + acerto_ruim[op]) / n * 100
        tabela = contra[op]
        perda[op] = tabela.um_zero / (3 * ruins) * 100 if ruins else 0.0
        falso[op] = tabela.zero_um / (3 * bons) * 100 if bons else None
        classe[op] = _classificar(eficacia[op], perda[op], falso[op])
    faixa_ruins = 10 <= ruins <= 20 if n == 30 else ruins >= 10
    aprovado = faixa_ruins and all(
        eficacia[op] >= 80 and perda[op] <= 5 and falso[op] is not None and falso[op] <= 10
        for op in OPERADORES)
    if not faixa_ruins:
        conclusao = ("Peças ruins fora do exigido: com 30 peças use de 10 a 20 ruins; com 50, "
                     "pelo menos 10.")
    elif aprovado:
        conclusao = ("Todos os operadores com eficácia ≥ 80%, taxa de perda ≤ 5% e falso alarme "
                     "≤ 10%: dispositivo aprovado.")
    else:
        reprovados = [op for op in OPERADORES if classe[op] == INACEITAVEL]
        conclusao = ("Operador(es) " + ", ".join(reprovados) + " fora dos limites"
                     if reprovados else "Fora dos limites") + ": dispositivo reprovado."
    return ResultadoAtributo(
        pecas=n, pecas_ruins=ruins, entre_operadores=entre, contra_referencia=contra,
        acerto_bom=acerto_bom, acerto_ruim=acerto_ruim, erro_bom=erro_bom, erro_ruim=erro_ruim,
        misto=misto, eficacia=eficacia, taxa_perda=perda, taxa_falso_alarme=falso,
        classificacao=classe, resultado=APROVADO if aprovado else REPROVADO, conclusao=conclusao)


# ---------------------------------------------------------------------------
# F05 — tendência (aba "Bias")
# ---------------------------------------------------------------------------

LEITURAS_TENDENCIA = 12
T_TENDENCIA = 2.26215716279821     # TINV(0,05; 9) do formulário (gl fixo em 9)
PCT_EV_MAXIMO = 30.0


@dataclass
class ResultadoTendencia(_Resultado):
    referencia: float
    media: float
    tendencia: float
    sigma_repetibilidade: float
    sigma_tendencia: float
    t: float | None
    t_critico: float
    limite_inferior: float
    limite_superior: float
    variacao_total: float
    pct_ev: float
    resultado: str
    conclusao: str


def tendencia(leituras, referencia, usl, lsl) -> ResultadoTendencia:
    """F05 Bias: 12 leituras de uma amostra de referência por um operador."""
    if len(leituras or []) != LEITURAS_TENDENCIA:
        raise ValueError(f"O estudo de tendência usa {LEITURAS_TENDENCIA} leituras.")
    valores = [_numero(v, f"Leitura {i}") for i, v in enumerate(leituras, start=1)]
    referencia = _numero(referencia, "Valor de referência")
    usl, lsl = _numero(usl, "LSE (USL)"), _numero(lsl, "LIE (LSL)")
    if usl <= lsl:
        raise ValueError("O limite superior (USL) deve ser maior que o inferior (LSL).")
    desvios = [v - referencia for v in valores]
    media_desvio = _media(desvios)
    sigma = statistics.stdev(desvios)
    sigma_b = sigma / math.sqrt(LEITURAS_TENDENCIA)
    t = None if sigma_b == 0 else media_desvio / sigma_b
    inferior = media_desvio - sigma_b * T_TENDENCIA
    superior = media_desvio + sigma_b * T_TENDENCIA
    tv = (usl - lsl) / 6
    pct_ev = 100 * sigma / tv
    falhas = []
    if inferior > 0 or superior < 0:
        falhas.append("o zero está fora do intervalo de 95% da tendência")
    if pct_ev > PCT_EV_MAXIMO:
        falhas.append("%EV acima de 30%")
    conclusao = ("Zero dentro do intervalo de 95% e %EV até 30%: aprovado."
                 if not falhas else "Reprovado: " + " e ".join(falhas) + ".")
    return ResultadoTendencia(
        referencia=referencia, media=_media(valores), tendencia=_media(valores) - referencia,
        sigma_repetibilidade=sigma, sigma_tendencia=sigma_b, t=t, t_critico=T_TENDENCIA,
        limite_inferior=inferior, limite_superior=superior, variacao_total=tv, pct_ev=pct_ev,
        resultado=REPROVADO if falhas else APROVADO, conclusao=conclusao)


# ---------------------------------------------------------------------------
# F05 — linearidade (abas "Linearity Data Input/Results")
# ---------------------------------------------------------------------------

REFERENCIAS_LINEARIDADE = 5
LEITURAS_LINEARIDADE = 12
T_LINEARIDADE = 2.00172            # "table t-value" do formulário (D57)
T_BANDA = 2.00171748414523         # TINV(0,05; gm-2 = 58) das bandas de confiança


@dataclass
class ResultadoLinearidade(_Resultado):
    referencias: list[float]
    tendencia_media: list[float]
    inclinacao: float
    intercepto: float
    r2: float
    s: float
    t_inclinacao: float
    t_intercepto: float
    t_critico: float
    banda_inferior: list[float]
    reta: list[float]
    banda_superior: list[float]
    resultado: str
    conclusao: str


def linearidade(referencias, leituras) -> ResultadoLinearidade:
    """F05 Linearity: 5 referências × 12 leituras (``leituras[referência][leitura]``)."""
    g, m = REFERENCIAS_LINEARIDADE, LEITURAS_LINEARIDADE
    if len(referencias or []) != g or len(leituras or []) != g:
        raise ValueError(f"O estudo de linearidade usa {g} peças de referência.")
    refs = [_numero(v, f"Referência {j}") for j, v in enumerate(referencias, start=1)]
    if len(set(refs)) < 2:
        raise ValueError("As referências precisam cobrir a faixa de uso (valores diferentes).")
    x, y = [], []
    for j, (ref, linha) in enumerate(zip(refs, leituras), start=1):
        if len(linha) != m:
            raise ValueError(f"Referência {j}: informe as {m} leituras.")
        for i, v in enumerate(linha, start=1):
            x.append(ref)
            y.append(_numero(v, f"Referência {j}, leitura {i}") - ref)
    gm = g * m
    soma_y, soma_x = sum(y), sum(x)
    soma_y2 = sum(v * v for v in y)
    soma_x2 = sum(v * v for v in x)
    soma_xy = sum(a * b for a, b in zip(x, y))
    inclinacao = (soma_xy - soma_y * soma_x / gm) / (soma_x2 - soma_x * soma_x / gm)
    tendencias = [_media(y[j * m:(j + 1) * m]) for j in range(g)]
    x_barra = _media(refs)
    intercepto = _media(tendencias) - inclinacao * x_barra
    residuo = soma_y2 - intercepto * soma_y - inclinacao * soma_xy
    s = math.sqrt(max(residuo, 0.0) / (gm - 2))
    total = soma_y2 - soma_y * soma_y / gm
    r2 = (total - residuo) / total if total else 1.0
    sxx = sum((r - x_barra) ** 2 for r in refs) * m
    t_a = abs(inclinacao) / (s / math.sqrt(sxx)) if s else math.inf * (inclinacao != 0)
    t_b = (abs(intercepto) / (math.sqrt(1 / gm + x_barra * x_barra / sxx) * s)
           if s else math.inf * (intercepto != 0))
    reta = [intercepto + inclinacao * r for r in refs]
    meia = [math.sqrt((r - x_barra) ** 2 / sxx + 1 / gm) * T_BANDA * s for r in refs]
    aprovado = t_a < T_LINEARIDADE and t_b < T_LINEARIDADE
    if aprovado:
        conclusao = ("Inclinação e intercepto iguais a zero (|t| < 2,0017): linearidade "
                     "aceitável.")
    else:
        partes = [nome for nome, t in (("inclinação", t_a), ("intercepto", t_b))
                  if t >= T_LINEARIDADE]
        conclusao = ("Linearidade inaceitável: " + " e ".join(partes) + " diferente(s) de zero. "
                     "Recalibre; se a tendência não puder ser zerada em toda a faixa, use só "
                     "para controle de produto/processo, não para análise.")
    return ResultadoLinearidade(
        referencias=refs, tendencia_media=tendencias, inclinacao=inclinacao,
        intercepto=intercepto, r2=r2, s=s, t_inclinacao=t_a, t_intercepto=t_b,
        t_critico=T_LINEARIDADE, banda_inferior=[a - b for a, b in zip(reta, meia)], reta=reta,
        banda_superior=[a + b for a, b in zip(reta, meia)],
        resultado=APROVADO if aprovado else REPROVADO, conclusao=conclusao)


# ---------------------------------------------------------------------------
# F05 — estabilidade (aba "Stability Study")
# ---------------------------------------------------------------------------

SUBGRUPOS_MAXIMO = 20
A2 = {3: 1.02, 4: 0.73, 5: 0.58}      # como no formulário (S7:S9)
D4 = {3: 2.574, 4: 2.282, 5: 2.114}   # como no formulário (R7:R9)


@dataclass
class ResultadoEstabilidade(_Resultado):
    tamanho_subgrupo: int
    medias: list[float]
    amplitudes: list[float]
    x_duas_barras: float
    r_barra: float
    lsc_x: float
    lic_x: float
    lsc_r: float
    lic_r: float
    desvio_padrao: float
    amplitudes_fora: list[int]        # nº do subgrupo (1 a 20)
    medias_fora: list[int]
    resultado: str
    conclusao: str


def estabilidade(subgrupos) -> ResultadoEstabilidade:
    """F05 Stability: até 20 subgrupos (em ordem de tempo) de 3 a 5 leituras
    da mesma amostra padrão. Não há número de aprovação (procedimento, passo
    7): o sistema aponta os pontos fora de controle e a Qualidade decide."""
    grupos = list(subgrupos or [])
    if not 2 <= len(grupos) <= SUBGRUPOS_MAXIMO:
        raise ValueError(f"Informe de 2 a {SUBGRUPOS_MAXIMO} subgrupos.")
    tamanho = len(grupos[0])
    if tamanho not in A2:
        raise ValueError("Cada subgrupo deve ter de 3 a 5 leituras.")
    valores = []
    for g, grupo in enumerate(grupos, start=1):
        if len(grupo) != tamanho:
            raise ValueError(f"Subgrupo {g}: use {tamanho} leituras, como o primeiro.")
        valores.append([_numero(v, f"Subgrupo {g}, leitura {i}")
                        for i, v in enumerate(grupo, start=1)])
    medias = [_media(g) for g in valores]
    amplitudes = [max(g) - min(g) for g in valores]
    xbb, rb = _media(medias), _media(amplitudes)
    lsc_x, lic_x = xbb + A2[tamanho] * rb, xbb - A2[tamanho] * rb
    lsc_r = D4[tamanho] * rb
    amp_fora = [i for i, r in enumerate(amplitudes, start=1) if r > lsc_r]
    med_fora = [i for i, x in enumerate(medias, start=1) if x > lsc_x or x < lic_x]
    if amp_fora or med_fora:
        partes = []
        if med_fora:
            partes.append("média fora dos limites no(s) subgrupo(s) "
                          + ", ".join(map(str, med_fora)))
        if amp_fora:
            partes.append("amplitude acima do limite no(s) subgrupo(s) "
                          + ", ".join(map(str, amp_fora)))
        conclusao = ("Fora de controle: " + "; ".join(partes) + ". Investigue as causas "
                     "especiais antes de decidir.")
    else:
        conclusao = "Todos os pontos dentro dos limites de controle."
    return ResultadoEstabilidade(
        tamanho_subgrupo=tamanho, medias=medias, amplitudes=amplitudes, x_duas_barras=xbb,
        r_barra=rb, lsc_x=lsc_x, lic_x=lic_x, lsc_r=lsc_r, lic_r=0.0,
        desvio_padrao=statistics.stdev(v for g in valores for v in g),
        amplitudes_fora=amp_fora, medias_fora=med_fora, resultado=DECISAO_QUALIDADE,
        conclusao=conclusao)


# ---------------------------------------------------------------------------
# Ciclo M3: um ponto de entrada por tipo (lançamento e gravação)
# ---------------------------------------------------------------------------


def calcular_estudo(tipo, entrada) -> _Resultado:
    """Calcula o estudo do tipo do item a partir das medições digitadas.
    ``entrada`` (o que é gravado em ``medicoes_json``):

    - R&R: ``medicoes``, ``usl``, ``lsl``, ``metodo``, ``avaliacao``, ``rpn``,
      ``decisao_matriz_risco``;
    - ATRIBUTO: ``leituras``, ``referencia``;
    - TENDÊNCIA: ``leituras``, ``referencia``, ``usl``, ``lsl``;
    - LINEARIDADE: ``referencias``, ``leituras``;
    - ESTABILIDADE: ``subgrupos``."""
    tipo = tipo_estudo(tipo)
    e = dict(entrada or {})
    if tipo == RR:
        return rr_medias_amplitudes(
            e.get("medicoes") or {}, e.get("usl"), e.get("lsl"), e.get("metodo") or TOLERANCIA,
            avaliacao=e.get("avaliacao") or BREAKPOINT, rpn=e.get("rpn"),
            decisao_matriz_risco=e.get("decisao_matriz_risco"))
    if tipo == ATRIBUTO:
        return atributo_tabulacao_cruzada(e.get("leituras") or {}, e.get("referencia") or [])
    if tipo == TENDENCIA:
        return tendencia(e.get("leituras") or [], e.get("referencia"), e.get("usl"), e.get("lsl"))
    if tipo == LINEARIDADE:
        return linearidade(e.get("referencias") or [], e.get("leituras") or [])
    return estabilidade(e.get("subgrupos") or [])


def _br(valor, casas: int = 1) -> str:
    if valor is None:
        return "—"
    if math.isinf(valor):
        return "∞"
    return f"{valor:.{casas}f}".replace(".", ",")


def resumo_estudo(tipo, numeros) -> str:
    """Números principais de um estudo gravado, para o histórico do item."""
    n = numeros or {}
    try:
        tipo = tipo_estudo(tipo)
        if tipo == RR:
            return f"%GRR {_br(n['pct_grr'])}% · ndc {n['ndc_arredondado']}"
        if tipo == ATRIBUTO:
            return (f"eficácia mín. {_br(min(n['eficacia'].values()))}% · "
                    f"perda máx. {_br(max(n['taxa_perda'].values()))}%")
        if tipo == TENDENCIA:
            return f"tendência {_br(n['tendencia'], 4)} · %EV {_br(n['pct_ev'])}%"
        if tipo == LINEARIDADE:
            return (f"|t| inclinação {_br(n['t_inclinacao'], 2)} · "
                    f"intercepto {_br(n['t_intercepto'], 2)}")
        fora = len(set(n["medias_fora"]) | set(n["amplitudes_fora"]))
        return f"{len(n['medias'])} subgrupos · {fora} fora de controle"
    except (KeyError, TypeError, ValueError, AttributeError):
        return ""


__all__ = [
    "A2", "ACEITAVEL", "ANOS_MAXIMO", "ANOS_PADRAO", "APROVADO", "ATRIBUTO", "AVALIACOES_RR",
    "A_VENCER", "BREAKPOINT", "BREAKPOINT_MAXIMO", "D4", "DECISAO_QUALIDADE", "DIAS_POR_ANO",
    "ESTABILIDADE", "FORMULARIO_DO_TIPO", "INACEITAVEL", "LINEARIDADE", "MARGINAL",
    "MATRIZ_RISCO", "METODOS_RR", "NO_PRAZO", "OPERADORES", "PECAS_ATRIBUTO", "PENDENTE",
    "REPROVADO", "RESULTADOS", "RR", "ResultadoAtributo", "ResultadoEstabilidade",
    "ResultadoLinearidade", "ResultadoRR", "ResultadoTendencia", "SEM_ESTUDO",
    "SITUACAO_REPROVADO", "SITUACOES", "TENDENCIA", "TIPOS_ESTUDO", "TOLERANCIA", "TabelaCruzada",
    "VARIACAO_TOTAL", "VENCIDO", "arredondar_excel", "atributo_tabulacao_cruzada",
    "calcular_estudo", "estabilidade", "linearidade", "proximo_estudo", "resumo_estudo",
    "rr_medias_amplitudes", "situacao", "tendencia", "tipo_estudo", "validar_anos",
]
