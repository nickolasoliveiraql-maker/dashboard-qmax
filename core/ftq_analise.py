"""Análises do FTQ (funções puras sobre o DataFrame de ``carregar_registros``).

Cuidados de engenharia embutidos:
- sem quantidade produzida não há FTQ %/PPM: os indicadores são contagens
  (defeitos, chicotes com defeito, defeitos por chicote);
- tempo até detecção usa mediana e p90 (a média é distorcida por extremos)
  e informa a cobertura (OCORRIDO só existe em parte dos registros);
- processo × operador exige um mínimo de ocorrências e trata o resultado
  como hipótese (há viés de exposição: quem monta mais, erra mais).
"""

from __future__ import annotations

import pandas as pd

NAO_IDENTIFICADO = "(não identificado)"
CLASSE_PROCESSO = "Processo / instrução do posto"
CLASSE_TREINAMENTO = "Treinamento individual"
CLASSE_INCONCLUSIVO = "Inconclusivo"


def indicadores(dados: pd.DataFrame) -> dict[str, object]:
    if dados.empty:
        return {"Defeitos": 0, "Chicotes com defeito": 0, "Defeitos por chicote": "—",
                "Saneados": "—", "Mediana até detecção": "—"}
    chicotes = dados["jit"].nunique()
    tempos = dados["tempo_deteccao_minutos"].dropna()
    return {
        "Defeitos": len(dados),
        "Chicotes com defeito": chicotes,
        "Defeitos por chicote": f"{len(dados) / chicotes:.2f}".replace(".", ","),
        "Saneados": f"{(dados['status_saneamento'] == 'COMPLETO').mean():.0%}",
        "Mediana até detecção": f"{tempos.median() / 60:.1f} h".replace(".", ",")
        if not tempos.empty else "—",
    }


def pareto(dados: pd.DataFrame, coluna: str, top: int = 10) -> pd.DataFrame:
    if dados.empty:
        return pd.DataFrame(columns=[coluna, "Defeitos", "% acumulado"])
    contagem = dados[coluna].fillna(NAO_IDENTIFICADO).value_counts().head(top)
    tabela = contagem.rename_axis(coluna).reset_index(name="Defeitos")
    tabela["% acumulado"] = (tabela["Defeitos"].cumsum() / len(dados) * 100).round(1)
    return tabela


def tendencia_diaria(dados: pd.DataFrame) -> pd.DataFrame:
    if dados.empty:
        return pd.DataFrame(columns=["Dia", "turno", "Defeitos"])
    base = dados.assign(Dia=dados["data_deteccao"].dt.date)
    return base.groupby(["Dia", "turno"]).size().reset_index(name="Defeitos")


def ranking_pontos(dados: pd.DataFrame, top: int = 15) -> pd.DataFrame:
    """Ponto exato do chicote: produto + conector + cavidade + circuito."""
    colunas = ["produto", "conector", "cav1_numero", "cav1_circuitos"]
    if dados.empty:
        return pd.DataFrame(columns=["Produto", "Conector", "Cavidade", "Circuito",
                                     "Defeitos", "Tipos de defeito"])
    tabela = (
        dados.groupby(colunas)
        .agg(Defeitos=("id", "size"),
             tipos=("defeito", lambda s: ", ".join(s.value_counts().index[:3])))
        .reset_index().sort_values("Defeitos", ascending=False).head(top)
    )
    return tabela.rename(columns={
        "produto": "Produto", "conector": "Conector", "cav1_numero": "Cavidade",
        "cav1_circuitos": "Circuito", "tipos": "Tipos de defeito",
    })


def pares_invertidos(dados: pd.DataFrame, minimo: int = 2) -> pd.DataFrame:
    """Pares de circuitos invertidos que se repetem (candidatos a poka-yoke)."""
    colunas = ["Produto", "Conector", "Par de circuitos", "Inversões", "Postos", "Operadores"]
    if dados.empty:
        return pd.DataFrame(columns=colunas)
    inversoes = dados[dados["defeito"].str.upper().str.contains("INVERT", na=False)].copy()
    inversoes = inversoes[(inversoes["cav1_circuitos"] != "") & (inversoes["cav2_circuitos"] != "")]
    if inversoes.empty:
        return pd.DataFrame(columns=colunas)
    inversoes["par"] = inversoes.apply(
        lambda l: " ⇄ ".join(sorted([f"cav {l['cav1_numero']} ({l['cav1_circuitos']})",
                                     f"cav {l['cav2_numero']} ({l['cav2_circuitos']})"])),
        axis=1,
    )
    agregacoes = {"Inversões": ("id", "size"), "Postos": ("posto", "nunique")}
    if "operador" in inversoes.columns:
        agregacoes["Operadores"] = ("operador", "nunique")
    tabela = (
        inversoes.groupby(["produto", "conector", "par"]).agg(**agregacoes).reset_index()
        .rename(columns={"produto": "Produto", "conector": "Conector", "par": "Par de circuitos"})
    )
    tabela = tabela[tabela["Inversões"] >= minimo].sort_values("Inversões", ascending=False)
    return tabela.reindex(columns=[c for c in colunas if c in tabela.columns])


def surtos(dados: pd.DataFrame, limite: int = 3) -> pd.DataFrame:
    """Mesma linha + posto + conector + defeito >= ``limite`` vezes no mesmo dia/turno."""
    colunas = ["Dia", "Turno", "Produto", "Posto", "Conector", "Defeito", "Ocorrências",
               "Primeira", "Última"]
    if dados.empty:
        return pd.DataFrame(columns=colunas)
    base = dados.assign(Dia=dados["data_deteccao"].dt.date)
    tabela = (
        base.groupby(["Dia", "turno", "produto", "posto", "conector", "defeito"])
        .agg(Ocorrências=("id", "size"), Primeira=("data_deteccao", "min"),
             Última=("data_deteccao", "max"))
        .reset_index()
    )
    tabela = tabela[tabela["Ocorrências"] >= limite]
    tabela = tabela.rename(columns={"turno": "Turno", "produto": "Produto", "posto": "Posto",
                                    "conector": "Conector", "defeito": "Defeito"})
    return tabela.sort_values(["Ocorrências", "Dia"], ascending=[False, False])[colunas]


def processo_operador(dados: pd.DataFrame, minimo: int = 5) -> pd.DataFrame:
    """Posto + conector com >= ``minimo`` erros identificados: vários
    operadores errando o mesmo ponto sugere processo/instrução; um operador
    concentrando o erro sugere treinamento individual. É hipótese."""
    colunas = ["Produto", "Posto", "Conector", "Erros", "Operadores", "Maior concentração",
               "Operador mais frequente", "Hipótese"]
    if dados.empty or "operador" not in dados.columns:
        return pd.DataFrame(columns=colunas)
    base = dados[dados["operador"] != NAO_IDENTIFICADO]
    linhas = []
    for (produto, posto, conector), grupo in base.groupby(["produto", "posto", "conector"]):
        if len(grupo) < minimo:
            continue
        por_pessoa = grupo["operador"].value_counts()
        concentracao = por_pessoa.iloc[0] / len(grupo)
        if por_pessoa.size >= 3 and concentracao < 0.5:
            hipotese = CLASSE_PROCESSO
        elif concentracao >= 0.7:
            hipotese = CLASSE_TREINAMENTO
        else:
            hipotese = CLASSE_INCONCLUSIVO
        linhas.append({
            "Produto": produto, "Posto": posto, "Conector": conector, "Erros": len(grupo),
            "Operadores": por_pessoa.size, "Maior concentração": f"{concentracao:.0%}",
            "Operador mais frequente": por_pessoa.index[0], "Hipótese": hipotese,
        })
    return pd.DataFrame(linhas, columns=colunas).sort_values("Erros", ascending=False) \
        if linhas else pd.DataFrame(columns=colunas)


def tempo_deteccao(dados: pd.DataFrame) -> pd.DataFrame:
    colunas = ["Produto", "Turno", "Registros", "Com horário de montagem", "Cobertura",
               "Mediana (h)", "P90 (h)"]
    if dados.empty:
        return pd.DataFrame(columns=colunas)
    linhas = []
    for (produto, turno), grupo in dados.groupby(["produto", "turno"]):
        tempos = grupo["tempo_deteccao_minutos"].dropna() / 60
        linhas.append({
            "Produto": produto, "Turno": turno, "Registros": len(grupo),
            "Com horário de montagem": len(tempos),
            "Cobertura": f"{len(tempos) / len(grupo):.0%}",
            "Mediana (h)": round(tempos.median(), 1) if not tempos.empty else None,
            "P90 (h)": round(tempos.quantile(0.9), 1) if not tempos.empty else None,
        })
    return pd.DataFrame(linhas, columns=colunas).sort_values("Mediana (h)", ascending=False)


__all__ = [
    "CLASSE_INCONCLUSIVO", "CLASSE_PROCESSO", "CLASSE_TREINAMENTO", "NAO_IDENTIFICADO",
    "indicadores", "pareto", "pares_invertidos", "processo_operador", "ranking_pontos",
    "surtos", "tempo_deteccao", "tendencia_diaria",
]
