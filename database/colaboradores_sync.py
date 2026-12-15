"""Sincronização do cadastro de Colaboradores com a exportação do RH.

A lista de colaboradores (≈2.000 pessoas, muda todo mês) vem de outro
sistema: é importada periodicamente, nunca redigitada (mesma regra dos dados
do Power BI). Cada sincronização:

- cria quem é novo, atualiza quem mudou (nome, turno, função, área, tipo de
  M.O, situação e hierarquia), reativa quem voltou e desativa quem saiu da
  exportação (nunca apaga);
- resolve a hierarquia (líder, supervisor, coordenador) pelo NOME, como a
  planilha do RH informa, e lista o que não casou como pendência;
- grava tudo numa única transação, com auditoria no módulo CADASTROS.

Só os campos que os indicadores usam são importados (minimização de dados
pessoais): cidade, sexo e data de admissão ficam de fora.

Fluxo: ``planejar_sincronizacao`` (não grava) → ``executar_sincronizacao``.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, BinaryIO

import pandas as pd
from sqlalchemy import bindparam, insert, select, update

from core.auth import exigir_permissao
from core.text_utils import chave_coluna, limpar_texto, normalizar_codigo
from core.time_utils import agora_utc
from database.audit_store import (
    MODULO_CADASTROS,
    montar_alteracao,
    registrar_alteracoes_em_lote,
)
from database.engine import inicializar_esquema, obter_engine
from database.master_data import (
    CADASTROS,
    TAMANHO_DESCRICAO,
    alterar_situacao_conexao,
    normalizar_codigo_cadastro,
)
from database.master_data_import import AVISO, ERRO, Pendencia


PERMISSAO_SINCRONIZAR = "colaboradores.sincronizar"
ABA_RH = "MO"
TIPO_SINCRONIZACAO = "IMPORTAÇÃO"

CAMPOS_SIMPLES = ("situacao", "turno", "funcao", "area", "tipo_mao_obra")
CAMPOS_HIERARQUIA = {
    "lider": "lider_id",
    "supervisor": "supervisor_id",
    "coordenador": "coordenador_id",
}
_ROTULOS_PAPEL = {"lider": "Líder", "supervisor": "Supervisor", "coordenador": "Coordenador"}
_COLUNAS = {
    "matricula": ("REGISTRO", "MATRÍCULA", "MATRICULA"),
    "nome": ("NOME",),
    "situacao": ("SITUACAO", "SITUAÇÃO"),
    "turno": ("TURNO",),
    "funcao": ("FUNÇÃO", "FUNCAO", "CARGO"),
    "area": ("TIME_NATURAL(LOCAÇÃO)", "TIME NATURAL", "LOCAÇÃO", "ÁREA"),
    "tipo_mao_obra": ("HI_TIPO", "TIPO M.O", "TIPO"),
    "lider": ("LÍDER", "LIDER"),
    "supervisor": ("SUPERVISOR", "GERENTE"),
    "coordenador": ("COORDENADOR",),
}
_OBRIGATORIAS = ("matricula", "nome")
_VAZIOS = {"", "-", "--", "---", "NA", "N/A", "#N/A", "NAN", "NONE", "NAT", "<NA>"}
ROTULO = CADASTROS["colaboradores"].rotulo


@dataclass
class PlanoColaboradores:
    arquivo: str
    linhas: list[dict[str, Any]] = field(default_factory=list)
    novos: int = 0
    alterados: int = 0
    reativados: int = 0
    desativados: int = 0
    hierarquias_alteradas: int = 0
    sem_mudanca: int = 0
    pendencias: list[Pendencia] = field(default_factory=list)

    def resumo(self) -> pd.DataFrame:
        return pd.DataFrame([
            {"Situação": "Novos", "Colaboradores": self.novos},
            {"Situação": "Com dados alterados", "Colaboradores": self.alterados},
            {"Situação": "Com hierarquia alterada", "Colaboradores": self.hierarquias_alteradas},
            {"Situação": "Reativados (voltaram à lista)", "Colaboradores": self.reativados},
            {"Situação": "Desativados (saíram da lista)", "Colaboradores": self.desativados},
            {"Situação": "Sem mudança", "Colaboradores": self.sem_mudanca},
        ])

    def tabela_pendencias(self) -> pd.DataFrame:
        return pd.DataFrame(
            [{"Tipo": p.tipo, "Matrícula": p.codigo, "Mensagem": p.mensagem}
             for p in self.pendencias],
            columns=["Tipo", "Matrícula", "Mensagem"],
        )

    @property
    def tem_mudancas(self) -> bool:
        return any((self.novos, self.alterados, self.reativados,
                    self.desativados, self.hierarquias_alteradas))


def _texto(valor: Any) -> str:
    if valor is None:
        return ""
    try:
        if pd.isna(valor):
            return ""
    except (TypeError, ValueError):
        pass
    texto = " ".join(str(valor).split())
    if texto.endswith(".0") and texto[:-2].isdigit():
        texto = texto[:-2]  # matrícula lida como número
    return "" if texto.upper() in _VAZIOS else texto


def chave_nome(nome: Any) -> str:
    """Nome comparável: sem acento, maiúsculo, espaços simples."""
    return " ".join(limpar_texto(_texto(nome)).split())


def ler_exportacao_rh(arquivo: str | bytes | BinaryIO) -> pd.DataFrame:
    """Lê a aba MO (ou a primeira aba com REGISTRO e NOME) como texto."""
    origem = BytesIO(arquivo) if isinstance(arquivo, (bytes, bytearray)) else arquivo
    try:
        planilha = pd.ExcelFile(origem)
    except Exception as erro:
        raise ValueError("Não foi possível ler o arquivo como planilha Excel.") from erro
    candidatas = sorted(
        planilha.sheet_names, key=lambda nome: chave_coluna(nome) != chave_coluna(ABA_RH)
    )
    for aba in candidatas:
        dados = planilha.parse(aba, header=0, dtype=str)
        cabecalhos = {chave_coluna(c) for c in dados.columns}
        if {"REGISTRO", "NOME"} <= cabecalhos or {"MATRICULA", "NOME"} <= cabecalhos:
            return dados
    raise ValueError(
        f"Não encontrei a aba '{ABA_RH}' (ou outra) com as colunas REGISTRO e NOME."
    )


def _mapear_colunas(dados: pd.DataFrame) -> dict[str, str | None]:
    por_chave = {chave_coluna(coluna): coluna for coluna in dados.columns}
    mapa = {}
    for campo, nomes in _COLUNAS.items():
        mapa[campo] = next(
            (por_chave[chave_coluna(n)] for n in nomes if chave_coluna(n) in por_chave),
            None,
        )
        if mapa[campo] is None and campo in _OBRIGATORIAS:
            raise ValueError(f"A exportação do RH não tem a coluna {nomes[0]}.")
    return mapa


def _linhas_validas(dados: pd.DataFrame, pend: list[Pendencia]) -> list[dict[str, Any]]:
    mapa = _mapear_colunas(dados)
    linhas: dict[str, dict[str, Any]] = {}
    for _, bruto in dados.iterrows():
        valores = {
            campo: _texto(bruto[coluna]) if coluna is not None else ""
            for campo, coluna in mapa.items()
        }
        if not valores["matricula"] and not valores["nome"]:
            continue
        try:
            codigo = normalizar_codigo_cadastro(valores["matricula"])
        except ValueError as erro:
            pend.append(Pendencia(ERRO, ROTULO, valores["matricula"] or "(vazia)",
                                  f"{erro} ({valores['nome'] or 'sem nome'}); ignorado."))
            continue
        if not valores["nome"]:
            pend.append(Pendencia(ERRO, ROTULO, codigo, "Sem nome; ignorado."))
            continue
        chave = normalizar_codigo(codigo)
        if chave in linhas:
            pend.append(Pendencia(AVISO, ROTULO, codigo,
                                  "Matrícula repetida na exportação; usada a primeira linha."))
            continue
        valores["codigo"] = codigo
        valores["nome"] = valores["nome"][:TAMANHO_DESCRICAO]
        linhas[chave] = valores
    return list(linhas.values())


def _carregar_existentes(conexao: Any) -> dict[str, dict[str, Any]]:
    tabela = CADASTROS["colaboradores"].tabela
    registros = [dict(r) for r in conexao.execute(select(tabela)).mappings()]
    codigo_por_id = {r["id"]: r["codigo"] for r in registros}
    for registro in registros:
        for coluna in CAMPOS_HIERARQUIA.values():
            registro[f"{coluna}__codigo"] = codigo_por_id.get(registro[coluna])
    return {r["codigo_chave"]: r for r in registros}


def _resolver_hierarquia(
    linhas: list[dict[str, Any]], pend: list[Pendencia]
) -> None:
    """Troca os nomes de líder/supervisor/coordenador pela matrícula."""
    contagem = Counter(chave_nome(l["nome"]) for l in linhas)
    por_nome = {chave_nome(l["nome"]): l["codigo"] for l in linhas}
    nao_encontrados: dict[tuple[str, str], int] = Counter()
    for linha in linhas:
        for papel in CAMPOS_HIERARQUIA:
            nome = linha[papel]
            linha[f"{papel}_codigo"] = None
            if not nome:
                continue
            chave = chave_nome(nome)
            if contagem.get(chave, 0) > 1:
                pend.append(Pendencia(
                    AVISO, ROTULO, linha["codigo"],
                    f"{_ROTULOS_PAPEL[papel]} '{nome}' é ambíguo (nome repetido); ficou vazio.",
                ))
            elif chave in por_nome:
                linha[f"{papel}_codigo"] = por_nome[chave]
            else:
                nao_encontrados[(papel, nome)] += 1
    for (papel, nome), quantidade in sorted(nao_encontrados.items()):
        pend.append(Pendencia(
            AVISO, ROTULO, "—",
            f"{_ROTULOS_PAPEL[papel]} '{nome}' não está na exportação "
            f"({quantidade} colaborador(es)); o vínculo ficou vazio.",
        ))


def montar_plano(
    dados: pd.DataFrame, existentes: dict[str, dict[str, Any]], arquivo: str
) -> PlanoColaboradores:
    plano = PlanoColaboradores(arquivo=arquivo)
    plano.linhas = _linhas_validas(dados, plano.pendencias)
    _resolver_hierarquia(plano.linhas, plano.pendencias)
    presentes = set()
    for linha in plano.linhas:
        chave = normalizar_codigo(linha["codigo"])
        presentes.add(chave)
        atual = existentes.get(chave)
        if atual is None:
            plano.novos += 1
            continue
        mudou = atual["descricao"] != linha["nome"] or any(
            (atual[campo] or "") != linha[campo] for campo in CAMPOS_SIMPLES
        )
        hierarquia = any(
            atual[f"{coluna}__codigo"] != linha[f"{papel}_codigo"]
            for papel, coluna in CAMPOS_HIERARQUIA.items()
        )
        plano.alterados += mudou
        plano.hierarquias_alteradas += hierarquia
        plano.reativados += not atual["ativo"]
        if not (mudou or hierarquia or not atual["ativo"]):
            plano.sem_mudanca += 1
    plano.desativados = sum(
        1 for chave, atual in existentes.items()
        if atual["ativo"] and chave not in presentes
    )
    return plano


def planejar_sincronizacao(
    arquivo: str | bytes | BinaryIO,
    nome_arquivo: str,
    usuario: str,
    database_url: str | None = None,
) -> PlanoColaboradores:
    """Analisa a exportação e compara com o cadastro. Não grava nada."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_SINCRONIZAR)
        existentes = _carregar_existentes(conexao)
    return montar_plano(ler_exportacao_rh(arquivo), existentes, nome_arquivo)


def executar_sincronizacao(
    plano: PlanoColaboradores,
    usuario: str,
    database_url: str | None = None,
) -> dict[str, int]:
    """Aplica o plano numa única transação. Recalcula tudo contra o banco do
    momento (alguém pode ter mudado algo depois da pré-visualização)."""
    inicializar_esquema(database_url)
    cadastro = CADASTROS["colaboradores"]
    tabela = cadastro.tabela
    motivo = f"Sincronização com a exportação do RH ({plano.arquivo})."
    resultado = Counter()
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_SINCRONIZAR)
        email = ator["email"]
        agora = agora_utc()
        existentes = _carregar_existentes(conexao)
        auditoria: list[dict[str, Any]] = []

        def auditar(codigo, campo, antigo, novo, tipo="EDIÇÃO"):
            auditoria.append(montar_alteracao(
                usuario=email, modulo=MODULO_CADASTROS, entidade_tipo=cadastro.entidade,
                entidade_id=codigo, campo=campo, valor_antigo=antigo, valor_novo=novo,
                tipo_alteracao=tipo, motivo=motivo,
            ))

        # 1) Novos (em lote) e dados simples dos existentes.
        novos = []
        for linha in plano.linhas:
            chave = normalizar_codigo(linha["codigo"])
            atual = existentes.get(chave)
            simples = {campo: (linha[campo] or None) for campo in CAMPOS_SIMPLES}
            if atual is None:
                novos.append({
                    "codigo": linha["codigo"], "codigo_chave": chave,
                    "descricao": linha["nome"], "ativo": True,
                    "criado_em": agora, "criado_por": email,
                    "atualizado_em": agora, "atualizado_por": email,
                    "desativado_em": None, "desativado_por": None,
                    "motivo_desativacao": None,
                    "lider_id": None, "supervisor_id": None, "coordenador_id": None,
                    **simples,
                })
                auditar(linha["codigo"], "Registro", "", linha["nome"], TIPO_SINCRONIZACAO)
                continue
            mudancas = {
                campo: valor for campo, valor in {"descricao": linha["nome"], **simples}.items()
                if (atual[campo] or None) != (valor or None)
            }
            if mudancas:
                conexao.execute(
                    update(tabela).where(tabela.c.id == atual["id"])
                    .values(**mudancas, atualizado_em=agora, atualizado_por=email)
                )
                for campo, valor in mudancas.items():
                    rotulo = cadastro.rotulo_descricao if campo == "descricao" \
                        else cadastro.campo(campo).rotulo
                    auditar(linha["codigo"], rotulo, atual[campo], valor)
                resultado["alterados"] += 1
            if not atual["ativo"]:
                alterar_situacao_conexao(conexao, "colaboradores", atual["id"], True,
                                         email, motivo=motivo)
                resultado["reativados"] += 1
        if novos:
            conexao.execute(insert(tabela), novos)
            resultado["novos"] = len(novos)

        # 2) Hierarquia (agora que todos têm id).
        id_por_codigo = {
            linha.codigo_chave: linha.id
            for linha in conexao.execute(select(tabela.c.id, tabela.c.codigo_chave))
        }
        existentes = _carregar_existentes(conexao)
        lote_hierarquia = []
        for linha in plano.linhas:
            atual = existentes[normalizar_codigo(linha["codigo"])]
            desejado = {}
            for papel, coluna in CAMPOS_HIERARQUIA.items():
                codigo = linha[f"{papel}_codigo"]
                desejado[coluna] = (
                    id_por_codigo.get(normalizar_codigo(codigo)) if codigo else None
                )
                if atual[coluna] != desejado[coluna]:
                    auditar(linha["codigo"], cadastro.campo(coluna).rotulo,
                            atual[f"{coluna}__codigo"], codigo)
            if any(atual[coluna] != valor for coluna, valor in desejado.items()):
                lote_hierarquia.append({"alvo": atual["id"], **desejado})
        if lote_hierarquia:
            # Uma única instrução em lote (milhares de linhas na 1ª carga).
            conexao.execute(
                update(tabela)
                .where(tabela.c.id == bindparam("alvo"))
                .values(
                    lider_id=bindparam("lider_id"),
                    supervisor_id=bindparam("supervisor_id"),
                    coordenador_id=bindparam("coordenador_id"),
                    atualizado_em=agora,
                    atualizado_por=email,
                ),
                lote_hierarquia,
            )
            resultado["hierarquias_alteradas"] = len(lote_hierarquia)

        # 3) Quem saiu da exportação é desativado (nunca apagado).
        presentes = {normalizar_codigo(linha["codigo"]) for linha in plano.linhas}
        for chave, atual in existentes.items():
            if atual["ativo"] and chave not in presentes:
                alterar_situacao_conexao(
                    conexao, "colaboradores", atual["id"], False, email,
                    motivo=f"Ausente na exportação do RH ({plano.arquivo}).",
                )
                resultado["desativados"] += 1
        registrar_alteracoes_em_lote(conexao, auditoria)
    return {
        chave: int(resultado.get(chave, 0))
        for chave in ("novos", "alterados", "hierarquias_alteradas", "reativados",
                      "desativados")
    }


__all__ = [
    "ABA_RH",
    "PERMISSAO_SINCRONIZAR",
    "PlanoColaboradores",
    "chave_nome",
    "executar_sincronizacao",
    "ler_exportacao_rh",
    "montar_plano",
    "planejar_sincronizacao",
]
