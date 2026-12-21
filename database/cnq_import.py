"""Importação da planilha "Custos da não Qualidade Cliente" — ciclo C3.

- a planilha não informa o ano: ele vem do nome do arquivo ou de quem importa;
- enviar de novo a planilha atualizada só traz o que é novo, mesmo que o
  lançamento tenha sido editado ou cancelado no sistema;
- linha parecida com um lançamento existente (ex.: valor corrigido na planilha)
  aparece desmarcada, para a pessoa decidir;
- "PO10" (letra O) vira "P010"; as demais divergências entram como estão e
  ficam marcadas para revisão;
- linha com erro não entra e aparece nas pendências.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import hashlib
from io import BytesIO
import re
from typing import Any, Iterable, Mapping

import openpyxl
import pandas as pd
from sqlalchemy import select

from core.auth import exigir_permissao
from core.dashboard_imports import validar_planilha_conteudo
from core.text_utils import chave_coluna, normalizar_codigo
from database.cnq_store import (
    ENTIDADE_CUSTO,
    MESES,
    cnq_lancamentos,
    inserir_lancamento_conexao,
    normalizar_lancamento_conexao,
)
from database.audit_store import MODULO_QUALIDADE, registrar_alteracao_conexao
from database.engine import inicializar_esquema, obter_engine
from database.master_data import CADASTROS


PERMISSAO_IMPORTAR = "custos.importar"

_COLUNAS = {
    "ENT": "ent", "CONTA": "conta", "SUB CONTA": "sub_conta", "C CUSTO": "centro_custo",
    "REF": "ref", "PROJETO": "cliente", "VALOR": "valor", "PERIODO SERVICO": "mes",
    "EMPRESA": "empresa", "CUSTO COM": "tipo", "DESCRICAO": "descricao",
    "CONTRATO": "contrato", "OBSERVACOES": "observacao",
}
_OBRIGATORIAS = {"cliente", "valor", "mes", "empresa", "tipo", "descricao"}
# Colunas R a W: datas da DPE, que no sistema exigem também o responsável.
_COLUNA_ETAPA = re.compile(r"RELATORIO DO FORNECEDOR|DPE|JUSTIFICATIVA|\bNF\b")
_MESES = {chave_coluna(nome): numero for numero, nome in enumerate(MESES, 1)}


@dataclass
class PlanoCustos:
    arquivo: str
    ano: int
    # Cada item: linha, dados (para o store), chave, revisar, parecido (nº ou None).
    itens: list[dict[str, Any]] = field(default_factory=list)
    ja_lancados: int = 0
    pendencias: list[dict[str, Any]] = field(default_factory=list)
    total_planilha: float = 0.0

    def tabela(self) -> pd.DataFrame:
        return pd.DataFrame([{
            "Importar": item["parecido"] is None, "Linha": item["linha"],
            "Período": f"{MESES[item['dados']['mes'] - 1][:3].capitalize()}/{self.ano}",
            "Cliente": item["cliente"], "Empresa": item["empresa"],
            "Valor": item["valor"], "Descrição": item["dados"]["descricao"],
            "KPM / nota": item["dados"]["referencia"],
            "Atenção": item["aviso"],
        } for item in self.itens], columns=[
            "Importar", "Linha", "Período", "Cliente", "Empresa", "Valor", "Descrição",
            "KPM / nota", "Atenção"])

    def tabela_pendencias(self) -> pd.DataFrame:
        return pd.DataFrame(self.pendencias, columns=["Linha", "Conteúdo", "Problema"])


def ano_do_arquivo(nome: str, padrao: int | None = None) -> int:
    achado = re.search(r"(?<!\d)20\d{2}(?!\d)", str(nome or ""))
    return int(achado.group()) if achado else (padrao or date.today().year)


def _texto(valor: Any) -> str:
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return " ".join(str(valor if valor is not None else "").split())


def _kpm(texto: str) -> str:
    achado = re.search(r"\bKPM\s*-?\s*(\d{8})(?!\d)", texto, re.IGNORECASE)
    return f"KPM {achado[1]}" if achado else ""


def referencia_do_texto(descricao: str, observacao: str) -> str:
    """KPM, reclamação ou nota de débito citada no texto (a planilha não tem
    coluna própria). A descrição vale mais que a observação."""
    if _kpm(descricao) or _kpm(observacao):
        return _kpm(descricao) or _kpm(observacao)
    for padrao in (r"\bSPPS\s*(\d{4,})", r"\bB ?\d{4} ?\d{6,7}(?!\d)", r"(?<!\d)18\d{8}(?!\d)"):
        for texto in (descricao, observacao):
            achado = re.search(padrao, texto, re.IGNORECASE)
            if achado:
                return f"SPPS {achado[1]}" if "SPPS" in padrao else achado[0]
    return ""


def _comentario(celulas: Iterable[Any]) -> str:
    textos = [c.comment.text.split("Comentário:")[-1] for c in celulas if c.comment]
    return " · ".join(" ".join(t.split()) for t in textos if t.strip())


def _localizar_tabela(livro) -> tuple[Any, int, dict[str, int], list[int]]:
    for aba in livro.worksheets:
        for linha in aba.iter_rows(max_row=min(aba.max_row, 40)):
            chaves = {chave_coluna(c.value): c.column - 1 for c in linha if c.value is not None}
            if "PROJETO" not in chaves or "VALOR" not in chaves:
                continue
            colunas = {campo: chaves[chave] for chave, campo in _COLUNAS.items() if chave in chaves}
            faltam = [chave for chave, campo in _COLUNAS.items()
                      if campo in _OBRIGATORIAS and campo not in colunas]
            if faltam:
                raise ValueError(f"A planilha não tem a(s) coluna(s): {', '.join(faltam)}.")
            etapas = [i for chave, i in chaves.items() if _COLUNA_ETAPA.search(chave)]
            return aba, linha[0].row, colunas, etapas
    raise ValueError("Não foi encontrado o cabeçalho com as colunas Projeto e Valor.")


def _chave(novo: Mapping[str, Any]) -> str:
    partes = (novo["ano"], novo["mes"], novo["cliente_id"], novo["tipo"], novo["terceiro_id"],
              f"{novo['valor']:.2f}", normalizar_codigo(novo["descricao"]))
    return hashlib.sha256("|".join(map(str, partes)).encode()).hexdigest()


def _ler_linha(
    valores: Mapping[str, Any], ano: int, clientes: Mapping[str, Any], terceiros: Mapping[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """Dados para o store e o que uma pessoa precisa conferir."""
    cliente = clientes.get(normalizar_codigo(_texto(valores["cliente"])))
    if cliente is None:
        raise ValueError(f"cliente “{_texto(valores['cliente'])}” não está em Cadastros Mestres")
    mes = _MESES.get(chave_coluna(_texto(valores["mes"])))
    if mes is None:
        raise ValueError(f"período “{_texto(valores['mes'])}” não é um mês")
    empresa, terceiro = _texto(valores["empresa"]), None
    if not empresa:
        raise ValueError("empresa em branco")
    if chave_coluna(empresa) != "CLIENTE":
        terceiro = terceiros.get(normalizar_codigo(empresa))
        if terceiro is None:
            raise ValueError(f"empresa “{empresa}” não está em Cadastros Mestres › Terceiros")
    descricao, observacao = _texto(valores["descricao"]), _texto(valores.get("observacao"))
    dados = {
        "ano": ano, "mes": mes, "cliente_id": cliente["id"],
        "tipo": _texto(valores["tipo"]).upper(),
        "terceiro_id": terceiro["id"] if terceiro else None, "valor": valores["valor"],
        "descricao": descricao[:500], "observacao": "" if observacao == "/" else observacao,
        "referencia": referencia_do_texto(descricao, observacao),
        "ent": re.sub(r"^PO(?=\d)", "P0", _texto(valores.get("ent")).upper()),
        **{campo: _texto(valores.get(campo)) for campo in
           ("conta", "sub_conta", "centro_custo", "ref")},
    }
    revisar = []
    usual = cliente["centro_custo"]
    if dados["centro_custo"] and usual and dados["centro_custo"] != usual:
        revisar.append(f"Planilha: {cliente['codigo']} com centro de custo "
                       f"{dados['centro_custo']}; o usual é {usual}.")
    na_descricao, na_observacao = _kpm(descricao), _kpm(observacao)
    if na_descricao and na_observacao and na_descricao != na_observacao:
        revisar.append(f"Planilha: KPM diferente na descrição ({na_descricao}) e na "
                       f"observação ({na_observacao}).")
    contrato = chave_coluna(_texto(valores.get("contrato")))
    esperado = "SIM" if terceiro is None or terceiro["autorizado"] else "NAO"
    if contrato in ("SIM", "NAO") and contrato != esperado:
        revisar.append(f"Planilha: Contrato = {_texto(valores['contrato'])}, diferente da lista "
                       "de terceiros autorizados.")
    return dados, revisar


def _parecido(novo: Mapping[str, Any], existentes: list[Mapping[str, Any]]) -> int | None:
    """Mesmo mês, cliente e tipo, com a mesma descrição ou o mesmo valor e KPM."""
    descricao = normalizar_codigo(novo["descricao"])
    referencia = normalizar_codigo(novo["referencia"])
    for linha in existentes:
        if any(linha[c] != novo[c] for c in ("ano", "mes", "cliente_id", "tipo")):
            continue
        mesma_nota = referencia and referencia == normalizar_codigo(linha["referencia"])
        if (normalizar_codigo(linha["descricao"]) == descricao
                or mesma_nota and linha["valor"] == novo["valor"]):
            return linha["id"]
    return None


def _existentes(conexao, ano: int) -> tuple[list[Mapping[str, Any]], set[str]]:
    linhas = conexao.execute(
        select(cnq_lancamentos).where(cnq_lancamentos.c.ano == ano)).mappings().all()
    # A chave de origem sobrevive a edições; a do conteúdo cobre os digitados.
    chaves = {linha["chave_importacao"] for linha in linhas if linha["chave_importacao"]}
    return list(linhas), chaves | {_chave(linha) for linha in linhas}


def planejar_importacao(
    conteudo: bytes, nome: str, usuario: str, ano: int, database_url: str | None = None
) -> PlanoCustos:
    """Lê a planilha e devolve o que entraria (não grava nada)."""
    if not str(nome or "").lower().endswith((".xlsx", ".xlsm")):
        raise ValueError("Envie a planilha em .xlsx ou .xlsm.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_IMPORTAR)
        validar_planilha_conteudo(conteudo, nome)
        livro = openpyxl.load_workbook(BytesIO(conteudo), data_only=True)
        aba, cabecalho, colunas, etapas = _localizar_tabela(livro)
        cadastros = {
            chave: {linha["codigo_chave"]: linha for linha in conexao.execute(
                select(CADASTROS[chave].tabela)).mappings()}
            for chave in ("clientes", "terceiros")
        }
        existentes, chaves = _existentes(conexao, ano)
        plano = PlanoCustos(arquivo=nome, ano=int(ano))
        vistas: dict[str, int] = {}
        com_etapas = 0
        for celulas in aba.iter_rows(min_row=cabecalho + 1):
            valores = {campo: celulas[i].value for campo, i in colunas.items()}
            if not any(_texto(valores[c]) for c in ("cliente", "descricao", "tipo", "valor")):
                continue  # linha vazia ou o total no rodapé
            numero = celulas[0].row
            if isinstance(valores["valor"], (int, float)):
                plano.total_planilha += float(valores["valor"])
            com_etapas += any(celulas[i].value is not None for i in etapas)
            try:
                dados, revisar = _ler_linha(
                    valores, plano.ano, cadastros["clientes"], cadastros["terceiros"])
                comentario = _comentario(celulas)
                if comentario:
                    dados["observacao"] = "\n".join(
                        filter(None, (dados["observacao"], f"Comentário: {comentario}")))
                novo = normalizar_lancamento_conexao(conexao, dados)
            except ValueError as erro:
                plano.pendencias.append({
                    "Linha": numero, "Conteúdo": _texto(valores["descricao"])[:120],
                    "Problema": f"{erro} — não será importada"})
                continue
            chave = _chave(novo)
            if chave in vistas:
                plano.pendencias.append({
                    "Linha": numero, "Conteúdo": novo["descricao"][:120],
                    "Problema": f"igual à linha {vistas[chave]} — não será importada"})
                continue
            vistas[chave] = numero
            if chave in chaves:
                plano.ja_lancados += 1
                continue
            parecido = _parecido(novo, existentes)
            aviso = " ".join(revisar)
            if parecido is not None:
                aviso = f"Parecido com o custo nº {parecido}; confira. {aviso}".strip()
            plano.itens.append({
                "linha": numero, "dados": dados, "chave": chave, "revisar": "\n".join(revisar),
                "parecido": parecido, "aviso": aviso, "valor": float(novo["valor"]),
                "cliente": _texto(valores["cliente"]), "empresa": _texto(valores["empresa"])})
        livro.close()
    if com_etapas:
        plano.pendencias.append({
            "Linha": None, "Conteúdo": f"{com_etapas} linha(s) com colunas da DPE preenchidas",
            "Problema": "as etapas não são importadas (falta o responsável); registre na aba DPE"})
    return plano


def executar_importacao(
    plano: PlanoCustos, linhas: Iterable[int], usuario: str, database_url: str | None = None
) -> int:
    """Grava as linhas escolhidas do plano, tudo ou nada. Devolve quantas."""
    escolhidas = set(linhas)
    itens = [item for item in plano.itens if item["linha"] in escolhidas]
    if not itens:
        raise ValueError("Escolha pelo menos uma linha para importar.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_IMPORTAR)
        _, chaves = _existentes(conexao, plano.ano)
        if any(item["chave"] in chaves for item in itens):
            raise ValueError("Parte destas linhas já foi lançada; envie a planilha de novo.")
        for item in itens:
            try:
                inserir_lancamento_conexao(conexao, item["dados"], ator["email"],
                                           pendencia=item["revisar"],
                                           chave_importacao=item["chave"])
            except ValueError as erro:
                raise ValueError(f"Linha {item['linha']}: {erro}") from erro
        registrar_alteracao_conexao(
            conexao, usuario=ator["email"], modulo=MODULO_QUALIDADE,
            entidade_tipo=ENTIDADE_CUSTO, entidade_id=str(plano.ano),
            campo="Importação da planilha", valor_antigo="",
            valor_novo=f"{len(itens)} lançamento(s) de {plano.arquivo}",
            tipo_alteracao="IMPORTAÇÃO")
    return len(itens)


__all__ = [
    "PERMISSAO_IMPORTAR",
    "PlanoCustos",
    "ano_do_arquivo",
    "executar_importacao",
    "planejar_importacao",
    "referencia_do_texto",
]
