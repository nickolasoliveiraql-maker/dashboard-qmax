"""Regras do MSA (procedimento EAGP_4-3_CS_07) — puras, sem banco.

Ciclo M1: tipos de estudo e vencimento da matriz, iguais à planilha
"2- SIQ MSA": o próximo estudo é o último mais 365 dias por ano de
periodicidade (5 anos = 1825 dias, a fórmula da coluna G) e a situação
compara só mês e ano com hoje (coluna K): mês do vencimento já passou →
vencido; é o mês corrente → a vencer; depois → no prazo.

Os cálculos estatísticos dos formulários F01/F04/F05 entram no ciclo M2.
"""

from __future__ import annotations

from datetime import date, timedelta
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


__all__ = [
    "ANOS_MAXIMO", "ANOS_PADRAO", "APROVADO", "ATRIBUTO", "A_VENCER", "DIAS_POR_ANO",
    "ESTABILIDADE", "FORMULARIO_DO_TIPO", "LINEARIDADE", "NO_PRAZO", "REPROVADO", "RESULTADOS",
    "RR", "SEM_ESTUDO", "SITUACAO_REPROVADO", "SITUACOES", "TENDENCIA", "TIPOS_ESTUDO", "VENCIDO",
    "proximo_estudo", "situacao", "tipo_estudo", "validar_anos",
]
