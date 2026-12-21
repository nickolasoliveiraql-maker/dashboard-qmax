"""Importação da planilha "Organograma Semanal" — Fase O, ciclo O3.

Lê uma semana do modelo em Excel (blocos ATIVIDADE | HORAS | N/G, de segunda a
sexta) e grava como planejamento nativo. Regras:

- só entra em semana ainda sem atividades (repetir o arquivo não duplica);
- "NG" vira as duas pessoas, cada uma com as horas cheias;
- linha com problema não entra e aparece nas pendências da pré-visualização;
- responsável, área e objetivo só preenchem o que estiver vazio na semana.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO
import re
from typing import Any, Iterable, Mapping

import openpyxl
import pandas as pd
from sqlalchemy import select, update

from core.auth import exigir_permissao
from core.dashboard_imports import validar_planilha_conteudo
from core.text_utils import chave_coluna
from core.time_utils import agora_utc
from database.engine import inicializar_esquema, obter_engine
from database.organograma_store import (
    DIAS,
    ENTIDADE_ATIVIDADE,
    _auditar,
    _garantir_semana,
    _id_semana,
    _inserir_atividade,
    _ler_atividades,
    _ler_equipe,
    _numero,
    _rotulo_semana,
    _texto,
    _validar_pessoas,
    org_semanas,
    segunda_feira,
)

PERMISSAO_IMPORTAR = "organograma.importar"
_CABECALHOS = {"RESPONSAVEL": "responsavel", "SETOR": "area", "SEMANA": "semana",
               "OBJETIVO": "objetivo"}


@dataclass
class PlanoOrganograma:
    arquivo: str
    semana: int | None = None
    ano: int | None = None
    responsavel: str = ""
    area: str = ""
    objetivo: str = ""
    atividades: list[dict[str, Any]] = field(default_factory=list)
    pendencias: list[dict[str, str]] = field(default_factory=list)

    def tabela(self) -> pd.DataFrame:
        return pd.DataFrame(
            [{"Dia": DIAS[a["dia"] - 1], "Atividade": a["descricao"],
              "Horas": f"{a['horas'].normalize():f}".replace(".", ","),
              "Responsáveis": a["siglas"]} for a in self.atividades],
            columns=["Dia", "Atividade", "Horas", "Responsáveis"])

    def tabela_pendencias(self) -> pd.DataFrame:
        return pd.DataFrame(self.pendencias, columns=["Local", "Conteúdo", "Problema"])


def resolver_siglas(texto: Any, por_sigla: Mapping[str, int]) -> list[int]:
    """ "N", "NG", "N/G" ou "Nickolas"→ ids. Lista vazia se algo não casar.

    Primeiro tenta a sigla inteira, depois os pedaços separados e, por último,
    letra a letra (o "NG" da planilha).
    """
    chave = chave_coluna(texto)
    partes = [parte for parte in re.split(r"[^A-Z0-9]+", chave) if parte and parte != "E"]
    tentativas = [[chave], partes]
    if len(partes) == 1:
        tentativas.append(list(partes[0]))
    for tentativa in tentativas:
        if tentativa and all(parte in por_sigla for parte in tentativa):
            return list(dict.fromkeys(por_sigla[parte] for parte in tentativa))
    return []


def _vazio(valor: Any) -> bool:
    return valor is None or not str(valor).strip()


def _semana_do_valor(valor: Any) -> tuple[int | None, int | None]:
    """(ano, semana) a partir de data, número ou texto ("51", "WK51")."""
    if isinstance(valor, (date, datetime)):
        iso = valor.isocalendar()
        return iso[0], iso[1]
    achado = re.search(r"\d{1,2}(?!\d)", str(valor if valor is not None else ""))
    semana = int(achado.group()) if achado else None
    return None, semana if semana is not None and 1 <= semana <= 53 else None


def _localizar_tabela(livro) -> tuple[list[tuple], int, list[int]]:
    for aba in livro.worksheets:
        linhas = list(aba.iter_rows(values_only=True))
        for indice, linha in enumerate(linhas):
            chaves = [chave_coluna(v) if not _vazio(v) else "" for v in linha]
            if "ATIVIDADE" not in chaves or "HORAS" not in chaves:
                continue
            colunas = [i for i, chave in enumerate(chaves) if chave == "HORAS"]
            if len(colunas) != 5 or colunas[0] < 1:
                raise ValueError(
                    "O modelo precisa de cinco blocos ATIVIDADE | HORAS | N/G, de segunda a "
                    f"sexta; foram encontrados {len(colunas)}.")
            return linhas, indice, colunas
    raise ValueError("Não foi encontrado o cabeçalho com as colunas ATIVIDADE e HORAS.")


def _ler_cabecalho(linhas: Iterable[tuple], plano: PlanoOrganograma) -> None:
    for linha in linhas:
        for indice, valor in enumerate(linha):
            if _vazio(valor):
                continue
            campo = next((c for inicio, c in _CABECALHOS.items()
                          if chave_coluna(valor).startswith(inicio)), None)
            if campo is None:
                continue
            conteudo = next((v for v in linha[indice + 1:] if not _vazio(v)), None)
            if campo == "semana":
                plano.ano, plano.semana = _semana_do_valor(conteudo)
            elif conteudo is not None:
                texto = " ".join(str(conteudo).split())
                setattr(plano, campo, texto if campo == "objetivo" else texto[:200])
            break


def planejar_importacao(
    conteudo: bytes, nome: str, usuario: str, database_url: str | None = None
) -> PlanoOrganograma:
    """Lê a planilha e devolve o que entraria (não grava nada)."""
    if not str(nome or "").lower().endswith((".xlsx", ".xlsm")):
        raise ValueError("Envie a planilha em .xlsx ou .xlsm.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_IMPORTAR)
        equipe = [p for p in _ler_equipe(conexao) if p["ativo"]]
    if not equipe:
        raise ValueError("Cadastre a equipe (com as siglas da planilha) antes de importar.")
    validar_planilha_conteudo(conteudo, nome)
    livro = openpyxl.load_workbook(BytesIO(conteudo), read_only=True, data_only=True)
    try:
        linhas, inicio, colunas = _localizar_tabela(livro)
    finally:
        livro.close()

    plano = PlanoOrganograma(arquivo=nome)
    _ler_cabecalho(linhas[:inicio], plano)
    por_sigla = {p["sigla"]: p["id"] for p in equipe}
    for p in equipe:
        por_sigla.setdefault(chave_coluna(p["nome"]), p["id"])
    siglas = {p["id"]: p["sigla"] for p in equipe}

    fim = len(linhas)
    for numero in range(inicio + 1, len(linhas)):
        linha = linhas[numero]
        primeira = chave_coluna(linha[0]) if linha and not _vazio(linha[0]) else ""
        if "TOTAL" in primeira or "HORAS PREVISTAS" in primeira:
            fim = numero
            break
        for dia, coluna in enumerate(colunas, 1):
            atividade, horas, quem = (
                linha[i] if i < len(linha) else None for i in (coluna - 1, coluna, coluna + 1))
            # Na segunda, a coluna ao lado de HORAS pode ser só o número da linha.
            if _vazio(horas) and (_vazio(atividade) or isinstance(atividade, (int, float))):
                continue
            local = f"{DIAS[dia - 1]}, linha {numero + 1}"
            try:
                if _vazio(horas):
                    raise ValueError("atividade sem horas")
                pessoas = resolver_siglas(quem, por_sigla) if not _vazio(quem) else []
                item = {"dia": dia, "descricao": _texto(atividade, "Atividade", 300),
                        "horas": _numero(horas, "Horas"), "pessoas": pessoas,
                        "siglas": " + ".join(siglas[p] for p in pessoas)}
                if not pessoas:
                    raise ValueError(f"responsável “{'' if _vazio(quem) else quem}” não está "
                                     "na equipe")
            except ValueError as erro:
                plano.pendencias.append({
                    "Local": local, "Conteúdo": "" if _vazio(atividade) else str(atividade),
                    "Problema": f"{erro} — não será importada"})
            else:
                plano.atividades.append(item)
    _avisar_justificativas(linhas[fim:], fim, plano)
    plano.atividades.sort(key=lambda a: a["dia"])
    return plano


def _avisar_justificativas(linhas: list[tuple], inicio: int, plano: PlanoOrganograma) -> None:
    dentro = False
    for deslocamento, linha in enumerate(linhas):
        textos = [str(v) for v in linha if not _vazio(v)]
        chaves = [chave_coluna(v) for v in textos]
        if any(c.startswith("ATIVIDADE AFETADA") for c in chaves):
            dentro = True
        elif any(c.startswith("RESPONSAVEL PELA") for c in chaves):
            return
        elif dentro and textos:
            plano.pendencias.append({
                "Local": f"Justificativas, linha {inicio + deslocamento + 1}",
                "Conteúdo": " · ".join(textos)[:200],
                "Problema": "justificativa não é importada; lance na aba Realizado"})


def executar_importacao(
    plano: PlanoOrganograma, ano: int, semana: int, usuario: str,
    database_url: str | None = None,
) -> int:
    """Grava o plano na semana indicada, tudo ou nada. Devolve as atividades criadas."""
    segunda_feira(ano, semana)
    if not plano.atividades:
        raise ValueError("A planilha não tem atividades para importar.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_IMPORTAR)
        existente = _id_semana(conexao, ano, semana)
        if existente is not None and _ler_atividades(conexao, [existente]):
            raise ValueError(
                f"A semana {semana} de {ano} já tem atividades; nada foi importado.")
        semana_id = _garantir_semana(conexao, ano, semana, ator["email"])
        atual = conexao.execute(
            select(org_semanas).where(org_semanas.c.id == semana_id)).mappings().one()
        novos = {campo: getattr(plano, campo) for campo in ("responsavel", "area", "objetivo")
                 if getattr(plano, campo) and not atual[campo]}
        if novos:
            conexao.execute(update(org_semanas).where(org_semanas.c.id == semana_id).values(
                **novos, atualizado_em=agora_utc(), atualizado_por=ator["email"]))
        for item in plano.atividades:
            _inserir_atividade(conexao, semana_id, item["dia"], item["descricao"], item["horas"],
                               _validar_pessoas(conexao, item["pessoas"]), ator["email"])
        _auditar(conexao, ator["email"], ENTIDADE_ATIVIDADE, _rotulo_semana(ano, semana),
                 "Importação da planilha", "",
                 f"{len(plano.atividades)} atividade(s) de {plano.arquivo}", "IMPORTAÇÃO")
    return len(plano.atividades)


__all__ = [
    "PERMISSAO_IMPORTAR",
    "PlanoOrganograma",
    "executar_importacao",
    "planejar_importacao",
    "resolver_siglas",
]
