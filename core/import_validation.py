from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Iterable, Sequence
import pandas as pd


@dataclass(frozen=True)
class ProblemaImportacao:
    linha: int | None
    coluna: str
    valor: str
    problema: str

    def para_dict(self) -> dict[str, object]:
        return asdict(self)


def normalizar_colunas(colunas: Iterable[object]) -> set[str]:
    return {str(coluna).strip().casefold() for coluna in colunas if coluna is not None}


def validar_colunas_obrigatorias(
    dataframe: pd.DataFrame,
    obrigatorias: Sequence[str],
) -> list[ProblemaImportacao]:
    existentes = normalizar_colunas(dataframe.columns)
    return [
        ProblemaImportacao(None, coluna, "", "Coluna obrigatória ausente")
        for coluna in obrigatorias
        if coluna.strip().casefold() not in existentes
    ]


def validar_duplicidade_colunas(dataframe: pd.DataFrame) -> list[ProblemaImportacao]:
    colunas = [str(coluna).strip().casefold() for coluna in dataframe.columns]
    repetidas = sorted({coluna for coluna in colunas if colunas.count(coluna) > 1})
    return [
        ProblemaImportacao(None, coluna, "", "Cabeçalho duplicado")
        for coluna in repetidas
    ]


def validar_valores_obrigatorios(
    dataframe: pd.DataFrame,
    colunas: Sequence[str],
) -> list[ProblemaImportacao]:
    problemas: list[ProblemaImportacao] = []
    for coluna in colunas:
        chave = coluna.strip().casefold()
        indice_coluna = next(
            (
                indice for indice, nome in enumerate(dataframe.columns)
                if str(nome).strip().casefold() == chave
            ),
            None,
        )
        if indice_coluna is None:
            continue
        for indice_linha, valor in dataframe.iloc[:, indice_coluna].items():
            if pd.isna(valor) or not str(valor).strip():
                problemas.append(
                    ProblemaImportacao(int(indice_linha) + 2, coluna, "", "Valor obrigatório vazio")
                )
    return problemas


def relatorio_importacao(problemas: Sequence[ProblemaImportacao]) -> pd.DataFrame:
    if not problemas:
        return pd.DataFrame(columns=["Linha", "Coluna", "Valor", "Problema"])
    return pd.DataFrame([
        {
            "Linha": problema.linha,
            "Coluna": problema.coluna,
            "Valor": problema.valor,
            "Problema": problema.problema,
        }
        for problema in problemas
    ])
