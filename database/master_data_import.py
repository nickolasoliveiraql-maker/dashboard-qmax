"""Carga inicial única dos cadastros mestres a partir da planilha de PNs.

Exceção aprovada ao "sem Excel" (2026-12-10): só ADMIN, com pré-visualização.

Fontes:
- aba ``CADASTROS PNs``  → clientes, projetos, famílias e part numbers;
- aba ``PPAP`` (opcional) → revisão vigente do desenho (último PPAP aprovado);
- tabela ``cn_referencias`` (já no banco) → linhas de produção.

Fluxo em duas etapas:
1. ``planejar_carga`` lê a planilha e devolve um ``PlanoCarga`` (nada é
   gravado) com o que será criado, o que já existe e as pendências;
2. ``executar_carga`` grava o plano numa única transação, com auditoria.

A carga pode ser repetida: registros cujo código já existe nunca são
alterados, só contados como "já existentes".

Decisões do usuário (2026-12-11) aplicadas como ajustes:
- projeto ``VW23X-GP`` pertence ao cliente VW;
- PNs com projeto ``CABO MASSA`` (não é projeto) vão para o projeto VW;
- PN repetido: prevalece a linha ATIVO; empate → a primeira.
"""

from __future__ import annotations

from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import Any, BinaryIO, Iterable

import pandas as pd
from sqlalchemy import insert, select

from core.auth import exigir_permissao
from core.text_utils import chave_coluna, normalizar_codigo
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
    TIPO_DESATIVACAO,
    normalizar_codigo_cadastro,
)


PERMISSAO_IMPORTAR = "cadastros.importar"
ABA_PNS = "CADASTROS PNs"
ABA_PPAP = "PPAP"
TIPO_IMPORTACAO = "IMPORTAÇÃO"

AJUSTES_CLIENTE_DO_PROJETO = {"VW23X-GP": "VW"}
AJUSTES_PROJETO = {"CABO MASSA": "VW"}
DESCRICAO_PROJETO_GENERICO = "Projeto VW não especificado na planilha"
CORRECOES_FAMILIA = {"INTRUMENT PAINEL (IP)": "INSTRUMENT PANEL (IP)"}
NOMES_CLIENTES = {"VW": "Volkswagen", "GM": "General Motors"}
STATUS_INATIVOS = {"OBSOLETO", "BLOQUEADO"}
_VAZIOS = {"", "-", "NA", "N/A", "#N/A", "NAN", "NONE", "NAT", "<NA>"}
# Linha "global" das referências de CN (não é linha física).
_LINHAS_IGNORADAS = {normalizar_codigo("afeta todas as familias"), ""}

ERRO = "ERRO"  # item não será importado
AVISO = "AVISO"  # importado, mas merece conferência
AJUSTE = "AJUSTE"  # importado com uma correção automática/decidida


@dataclass
class Pendencia:
    tipo: str
    cadastro: str
    codigo: str
    mensagem: str


@dataclass
class PlanoCarga:
    arquivo: str
    clientes: list[dict[str, Any]] = field(default_factory=list)
    projetos: list[dict[str, Any]] = field(default_factory=list)
    familias: list[dict[str, Any]] = field(default_factory=list)
    linhas: list[dict[str, Any]] = field(default_factory=list)
    part_numbers: list[dict[str, Any]] = field(default_factory=list)
    existentes: dict[str, int] = field(default_factory=dict)
    pendencias: list[Pendencia] = field(default_factory=list)

    def itens(self, chave: str) -> list[dict[str, Any]]:
        return getattr(self, chave)

    def resumo(self) -> pd.DataFrame:
        linhas = []
        for chave in ("clientes", "projetos", "familias", "linhas", "part_numbers"):
            itens = self.itens(chave)
            linhas.append(
                {
                    "Cadastro": CADASTROS[chave].rotulo,
                    "A criar": len(itens),
                    "Criados inativos": sum(1 for i in itens if not i.get("ativo", True)),
                    "Já existentes (ignorados)": self.existentes.get(chave, 0),
                    "Erros (não importados)": sum(
                        1
                        for p in self.pendencias
                        if p.tipo == ERRO and p.cadastro == CADASTROS[chave].rotulo
                    ),
                }
            )
        return pd.DataFrame(linhas)

    def tabela_pendencias(self) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "Tipo": p.tipo,
                    "Cadastro": p.cadastro,
                    "Código": p.codigo,
                    "Mensagem": p.mensagem,
                }
                for p in self.pendencias
            ],
            columns=["Tipo", "Cadastro", "Código", "Mensagem"],
        )


# ---------------------------------------------------------------------------
# Leitura da planilha
# ---------------------------------------------------------------------------


def _texto(valor: Any) -> str:
    if valor is None:
        return ""
    try:
        if pd.isna(valor):
            return ""
    except (TypeError, ValueError):
        pass
    texto = " ".join(str(valor).split())
    return "" if texto.upper() in _VAZIOS else texto


def _coluna(df: pd.DataFrame, *nomes: str, obrigatoria: bool = True) -> str | None:
    por_chave = {chave_coluna(coluna): coluna for coluna in df.columns}
    for nome in nomes:
        coluna = por_chave.get(chave_coluna(nome))
        if coluna is not None:
            return coluna
    if obrigatoria:
        raise ValueError(
            f"A planilha não tem a coluna {nomes[0]!r}. "
            f"Colunas encontradas: {', '.join(map(str, df.columns))}."
        )
    return None


def _abrir(arquivo: str | bytes | BinaryIO) -> Any:
    if isinstance(arquivo, (bytes, bytearray)):
        return BytesIO(arquivo)
    return arquivo


def ler_planilha(
    arquivo: str | bytes | BinaryIO,
) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    """Lê as abas de PNs e de PPAP (esta opcional) como texto."""
    try:
        abas = pd.ExcelFile(_abrir(arquivo))
    except Exception as erro:  # formato inválido, arquivo corrompido etc.
        raise ValueError("Não foi possível ler o arquivo como planilha Excel.") from erro
    nomes = {chave_coluna(nome): nome for nome in abas.sheet_names}
    aba_pns = nomes.get(chave_coluna(ABA_PNS))
    if aba_pns is None:
        raise ValueError(f"A planilha não tem a aba {ABA_PNS!r}.")
    pns = abas.parse(aba_pns, header=0, dtype=str)
    ppap = None
    aba_ppap = nomes.get(chave_coluna(ABA_PPAP))
    if aba_ppap is not None:
        topo = abas.parse(aba_ppap, header=None, nrows=15, dtype=str)
        for indice, linha in topo.iterrows():
            chaves = {chave_coluna(v) for v in linha if _texto(v)}
            if {"PN APTIV", "APROVACAO CLIENTE"} <= chaves:
                ppap = abas.parse(aba_ppap, header=indice, dtype=str)
                break
    return pns, ppap


# ---------------------------------------------------------------------------
# Plano (funções puras)
# ---------------------------------------------------------------------------


def _codigo_valido(
    texto: str, cadastro: str, pendencias: list[Pendencia], contexto: str = ""
) -> str | None:
    try:
        return normalizar_codigo_cadastro(texto)
    except ValueError as erro:
        pendencias.append(Pendencia(ERRO, cadastro, texto, f"{erro} {contexto}".strip()))
        return None


def _limitar(texto: str, tamanho: int, cadastro: str, codigo: str, campo: str,
             pendencias: list[Pendencia]) -> str:
    if len(texto) <= tamanho:
        return texto
    pendencias.append(
        Pendencia(AVISO, cadastro, codigo, f"{campo} cortado em {tamanho} caracteres.")
    )
    return texto[:tamanho]


def revisoes_por_pn(ppap: pd.DataFrame | None) -> dict[str, str]:
    """Revisão do desenho Aptiv do último PPAP APROVADO de cada PN."""
    if ppap is None or ppap.empty:
        return {}
    col_pn = _coluna(ppap, "PN APTIV")
    col_aprovacao = _coluna(ppap, "APROVAÇÃO CLIENTE")
    col_revisao = _coluna(ppap, "REVISÃO DESENHO APTIV")
    col_envio = _coluna(ppap, "DATA ENVIO", obrigatoria=False)
    col_programada = _coluna(ppap, "DATA PROGRAMADA", obrigatoria=False)
    melhores: dict[str, tuple[pd.Timestamp, str]] = {}
    for _, linha in ppap.iterrows():
        if _texto(linha[col_aprovacao]).upper() != "APROVADO":
            continue
        pn = _texto(linha[col_pn]).upper()
        revisao = _texto(linha[col_revisao])
        if not pn or not revisao:
            continue
        data = pd.NaT
        for coluna in (col_envio, col_programada):
            if coluna is not None and pd.isna(data):
                data = pd.to_datetime(linha[coluna], errors="coerce")
        data = pd.Timestamp.min if pd.isna(data) else data
        atual = melhores.get(pn)
        if atual is None or data >= atual[0]:
            melhores[pn] = (data, revisao)
    return {pn: revisao for pn, (_, revisao) in melhores.items()}


def _decimal(texto: str) -> Decimal | None:
    try:
        numero = Decimal(texto.replace(",", "."))
    except InvalidOperation:
        return None
    return numero.quantize(Decimal("0.0001")) if numero.is_finite() and numero >= 0 else None


def montar_plano(
    pns: pd.DataFrame,
    ppap: pd.DataFrame | None,
    referencias_linhas: Iterable[tuple[str, str, str]],
    arquivo: str,
) -> PlanoCarga:
    plano = PlanoCarga(arquivo=arquivo)
    pend = plano.pendencias
    rot = {chave: CADASTROS[chave].rotulo for chave in CADASTROS}

    col_pn = _coluna(pns, "PN APTIV")
    col_pn_cliente = _coluna(pns, "PN CLIENTE", obrigatoria=False) or pns.columns[1]
    col_familia = _coluna(pns, "FAMILIA")
    col_cliente = _coluna(pns, "CLIENTE")
    col_projeto = _coluna(pns, "PROJETO")
    col_status = _coluna(pns, "STATUS")
    col_desc = _coluna(pns, "LTGS.FRONTEND", "DESCRIÇÃO", obrigatoria=False)
    col_desc_imds = _coluna(pns, "DESCRIÇÃO VW IMDS", obrigatoria=False)
    col_des_aptiv = _coluna(pns, "DESENHO APTIV", obrigatoria=False)
    col_des_cliente = _coluna(pns, "DESENHO CLIENTE", obrigatoria=False)
    col_peso = _coluna(pns, "PESOS IMDS", "PESO IMDS", obrigatoria=False)
    col_doc_obs = _coluna(pns, "DOCUMENTO OBSOLECÊNCIA", "DOCUMENTO OBSOLESCÊNCIA",
                          obrigatoria=False)

    def valor(linha: pd.Series, coluna: str | None) -> str:
        return _texto(linha[coluna]) if coluna is not None else ""

    # -- famílias: unifica variações de espaço/hífen/parênteses e corrige
    # digitação ("BODY MY27.5", "BODY (MY27.5)" e "BODY(MY27.5)" são uma só).
    def chave_familia(nome: str) -> str:
        return normalizar_codigo(nome).replace("(", "").replace(")", "")

    variantes: dict[str, Counter] = {}
    familia_da_linha: list[str] = []
    for _, linha in pns.iterrows():
        nome = valor(linha, col_familia).upper()
        corrigido = CORRECOES_FAMILIA.get(nome, nome)
        if corrigido != nome:
            pend.append(Pendencia(AJUSTE, rot["familias"], nome,
                                  f"Grafia corrigida para {corrigido}."))
        familia_da_linha.append(corrigido)
        if corrigido:
            variantes.setdefault(chave_familia(corrigido), Counter())[corrigido] += 1
    familia_por_chave: dict[str, str] = {}
    for chave, contagem in variantes.items():
        escolhido = contagem.most_common(1)[0][0]
        if len(contagem) > 1:
            outras = sorted(set(contagem) - {escolhido})
            pend.append(Pendencia(AJUSTE, rot["familias"], escolhido,
                                  f"Variações unificadas: {', '.join(outras)}."))
        codigo = _codigo_valido(escolhido, rot["familias"], pend)
        if codigo:
            familia_por_chave[chave] = codigo
            plano.familias.append({"codigo": codigo, "descricao": escolhido})
    pend[:] = list(OrderedDict(((p.tipo, p.cadastro, p.codigo, p.mensagem), p)
                               for p in pend).values())

    # -- projetos e clientes ------------------------------------------------
    clientes_do_projeto: dict[str, OrderedDict] = {}
    projeto_da_linha: list[str] = []
    projetos_originais: set[str] = set()
    for _, linha in pns.iterrows():
        projeto = valor(linha, col_projeto).upper()
        projetos_originais.add(projeto)
        projeto = AJUSTES_PROJETO.get(projeto, projeto)
        projeto_da_linha.append(projeto)
        cliente = valor(linha, col_cliente).upper()
        if projeto and cliente:
            clientes_do_projeto.setdefault(projeto, OrderedDict())[cliente] = None
    for original, destino in AJUSTES_PROJETO.items():
        if original in projetos_originais:
            pend.append(Pendencia(AJUSTE, rot["projetos"], original,
                                  f"Não é um projeto; PNs movidos para o projeto {destino}."))
    projeto_valido: dict[str, str] = {}
    clientes: OrderedDict[str, None] = OrderedDict()
    for projeto, opcoes in clientes_do_projeto.items():
        candidatos = list(opcoes)
        if projeto in AJUSTES_CLIENTE_DO_PROJETO:
            cliente = AJUSTES_CLIENTE_DO_PROJETO[projeto]
            if candidatos != [cliente]:
                pend.append(Pendencia(
                    AJUSTE, rot["projetos"], projeto,
                    f"Planilha indica {', '.join(candidatos)}; cliente definido como {cliente}.",
                ))
        elif len(candidatos) > 1:
            pend.append(Pendencia(
                ERRO, rot["projetos"], projeto,
                f"Projeto com mais de um cliente ({', '.join(candidatos)}); "
                "seus PNs não serão importados.",
            ))
            continue
        else:
            cliente = candidatos[0]
        codigo_projeto = _codigo_valido(projeto, rot["projetos"], pend)
        codigo_cliente = _codigo_valido(cliente, rot["clientes"], pend)
        if not (codigo_projeto and codigo_cliente):
            continue
        projeto_valido[projeto] = codigo_projeto
        clientes[codigo_cliente] = None
        generico = projeto not in projetos_originais  # criado por AJUSTES_PROJETO
        plano.projetos.append({
            "codigo": codigo_projeto,
            "descricao": DESCRICAO_PROJETO_GENERICO if generico else projeto,
            "cliente_codigo": codigo_cliente,
        })
    plano.clientes = [
        {"codigo": codigo, "descricao": NOMES_CLIENTES.get(codigo, codigo)}
        for codigo in clientes
    ]

    # -- part numbers ---------------------------------------------------------
    revisoes = revisoes_por_pn(ppap)
    grupos: OrderedDict[str, list[int]] = OrderedDict()
    for posicao, (_, linha) in enumerate(pns.iterrows()):
        pn = valor(linha, col_pn).upper()
        if pn:
            grupos.setdefault(pn, []).append(posicao)
    for pn, posicoes in grupos.items():
        codigo = _codigo_valido(pn, rot["part_numbers"], pend)
        if not codigo:
            continue
        linhas = [pns.iloc[p] for p in posicoes]
        status = [valor(l, col_status).upper() for l in linhas]
        escolhida = status.index("ATIVO") if "ATIVO" in status else 0
        base, posicao = linhas[escolhida], posicoes[escolhida]
        if len(linhas) > 1:
            assinaturas = {
                (familia_da_linha[p], projeto_da_linha[p], s)
                for p, s in zip(posicoes, status)
            }
            if len(assinaturas) > 1:
                pend.append(Pendencia(
                    AVISO, rot["part_numbers"], codigo,
                    f"{len(linhas)} linhas com dados divergentes (família/projeto/status); "
                    f"usada a linha {'ATIVO' if 'ATIVO' in status else 'primeira'}.",
                ))
        familia = familia_por_chave.get(chave_familia(familia_da_linha[posicao]))
        projeto = projeto_valido.get(projeto_da_linha[posicao])
        if not familia or not projeto:
            pend.append(Pendencia(
                ERRO, rot["part_numbers"], codigo,
                "Família ou projeto ausente/inválido; PN não será importado.",
            ))
            continue
        pn_clientes = list(OrderedDict.fromkeys(
            valor(l, col_pn_cliente).upper() for l in linhas if valor(l, col_pn_cliente)
        ))
        descricao = (
            valor(base, col_desc) or valor(base, col_desc_imds) or familia_da_linha[posicao]
        )
        situacao = status[escolhida]
        ativo = situacao not in STATUS_INATIVOS
        motivo = None
        if not situacao:
            pend.append(Pendencia(AVISO, rot["part_numbers"], codigo,
                                  "Sem status na planilha; importado como ativo."))
        elif situacao not in STATUS_INATIVOS | {"ATIVO"}:
            pend.append(Pendencia(AVISO, rot["part_numbers"], codigo,
                                  f"Status desconhecido {situacao!r}; importado como ativo."))
        if not ativo:
            documento = valor(base, col_doc_obs)
            motivo = f"{situacao.capitalize()} na planilha de carga inicial"
            if documento:
                motivo += f": {documento}"
            motivo = motivo[:500]
        peso_texto = valor(base, col_peso)
        peso = _decimal(peso_texto) if peso_texto else None
        if peso_texto and peso is None:
            pend.append(Pendencia(AVISO, rot["part_numbers"], codigo,
                                  f"Peso IMDS inválido ({peso_texto}); campo ficou vazio."))
        plano.part_numbers.append({
            "codigo": codigo,
            "descricao": _limitar(descricao, TAMANHO_DESCRICAO, rot["part_numbers"],
                                  codigo, "Descrição", pend),
            "projeto_codigo": projeto,
            "familia_codigo": familia,
            "pn_cliente": _limitar(" / ".join(pn_clientes), 300, rot["part_numbers"],
                                   codigo, "PN cliente", pend) or None,
            "desenho_aptiv": _limitar(valor(base, col_des_aptiv), 60,
                                      rot["part_numbers"], codigo, "Desenho Aptiv",
                                      pend) or None,
            "desenho_cliente": _limitar(valor(base, col_des_cliente), 60,
                                        rot["part_numbers"], codigo, "Desenho cliente",
                                        pend) or None,
            "revisao": _limitar(revisoes.get(pn, ""), 20, rot["part_numbers"], codigo,
                                "Revisão", pend) or None,
            "peso_imds_g": peso,
            "ativo": ativo,
            "motivo_desativacao": motivo,
        })

    # -- linhas (referências de CN já existentes no banco) -------------------
    linhas_por_chave: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for _familia, descricao, codigo_linha in referencias_linhas:
        texto = _texto(codigo_linha)
        chave = normalizar_codigo(texto)
        if chave in _LINHAS_IGNORADAS or _texto(descricao).upper() == "GERAL":
            continue
        item = linhas_por_chave.setdefault(chave, {"texto": texto, "produtos": []})
        if _texto(descricao) and _texto(descricao) not in item["produtos"]:
            item["produtos"].append(_texto(descricao))
    for item in linhas_por_chave.values():
        codigo = _codigo_valido(item["texto"], rot["linhas"], pend)
        if codigo:
            plano.linhas.append({
                "codigo": codigo,
                "descricao": _limitar(" / ".join(sorted(item["produtos"])) or codigo,
                                      TAMANHO_DESCRICAO, rot["linhas"], codigo,
                                      "Descrição", pend),
            })
    return plano


# ---------------------------------------------------------------------------
# Banco
# ---------------------------------------------------------------------------


def _chaves_existentes(conexao: Any) -> dict[str, dict[str, int]]:
    return {
        chave: {
            linha.codigo_chave: linha.id
            for linha in conexao.execute(
                select(cadastro.tabela.c.id, cadastro.tabela.c.codigo_chave)
            )
        }
        for chave, cadastro in CADASTROS.items()
    }


def _referencias_linhas(conexao: Any) -> list[tuple[str, str, str]]:
    from database.cn_store import cn_referencias

    return [
        (linha.familia, linha.descricao, linha.codigo_linha)
        for linha in conexao.execute(
            select(
                cn_referencias.c.familia,
                cn_referencias.c.descricao,
                cn_referencias.c.codigo_linha,
            ).order_by(cn_referencias.c.id)
        )
    ]


def _separar_existentes(plano: PlanoCarga, existentes: dict[str, dict[str, int]]) -> None:
    for chave in ("clientes", "projetos", "familias", "linhas", "part_numbers"):
        novos = [
            item for item in plano.itens(chave)
            if normalizar_codigo(item["codigo"]) not in existentes[chave]
        ]
        plano.existentes[chave] = len(plano.itens(chave)) - len(novos)
        setattr(plano, chave, novos)


def planejar_carga(
    arquivo: str | bytes | BinaryIO,
    nome_arquivo: str,
    usuario: str,
    database_url: str | None = None,
) -> PlanoCarga:
    """Analisa a planilha e devolve o plano. Não grava nada."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_IMPORTAR)
        referencias = _referencias_linhas(conexao)
        existentes = _chaves_existentes(conexao)
    pns, ppap = ler_planilha(arquivo)
    plano = montar_plano(pns, ppap, referencias, nome_arquivo)
    _separar_existentes(plano, existentes)
    return plano


def executar_carga(
    plano: PlanoCarga,
    usuario: str,
    database_url: str | None = None,
) -> dict[str, int]:
    """Grava o plano numa única transação. Devolve quantos foram criados."""
    inicializar_esquema(database_url)
    motivo = f"Carga inicial da planilha {plano.arquivo}"
    criados: dict[str, int] = {}
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_IMPORTAR)
        email = ator["email"]
        agora = agora_utc()
        # Recalcula o que já existe (outro usuário pode ter cadastrado depois
        # da pré-visualização).
        existentes = _chaves_existentes(conexao)
        auditoria: list[dict[str, Any]] = []
        for chave in ("clientes", "projetos", "familias", "linhas", "part_numbers"):
            cadastro = CADASTROS[chave]
            registros = []
            for item in plano.itens(chave):
                chave_codigo = normalizar_codigo(item["codigo"])
                if chave_codigo in existentes[chave]:
                    continue
                valores = {
                    "codigo": item["codigo"],
                    "codigo_chave": chave_codigo,
                    "descricao": item["descricao"],
                    "ativo": item.get("ativo", True),
                    "criado_em": agora,
                    "criado_por": email,
                    "atualizado_em": agora,
                    "atualizado_por": email,
                    # Inserção em lote usa as chaves do 1º registro para todos:
                    # as colunas de desativação precisam estar sempre presentes.
                    "desativado_em": None,
                    "desativado_por": None,
                    "motivo_desativacao": None,
                }
                if not valores["ativo"]:
                    valores.update(
                        desativado_em=agora,
                        desativado_por=email,
                        motivo_desativacao=item["motivo_desativacao"],
                    )
                detalhe = ""
                if chave == "projetos":
                    valores["cliente_id"] = existentes["clientes"][
                        normalizar_codigo(item["cliente_codigo"])
                    ]
                    detalhe = f"Cliente {item['cliente_codigo']}"
                elif chave == "part_numbers":
                    valores.update(
                        projeto_id=existentes["projetos"][
                            normalizar_codigo(item["projeto_codigo"])
                        ],
                        familia_id=existentes["familias"][
                            normalizar_codigo(item["familia_codigo"])
                        ],
                        pn_cliente=item["pn_cliente"],
                        desenho_aptiv=item["desenho_aptiv"],
                        desenho_cliente=item["desenho_cliente"],
                        revisao=item["revisao"],
                        peso_imds_g=item["peso_imds_g"],
                    )
                    detalhe = (
                        f"Projeto {item['projeto_codigo']} · Família {item['familia_codigo']}"
                        f" · PN cliente {item['pn_cliente'] or '-'}"
                        f" · Revisão {item['revisao'] or '-'}"
                    )
                registros.append(valores)
                auditoria.append(montar_alteracao(
                    usuario=email, modulo=MODULO_CADASTROS,
                    entidade_tipo=cadastro.entidade, entidade_id=item["codigo"],
                    campo="Registro", valor_antigo="", valor_novo=item["descricao"],
                    tipo_alteracao=TIPO_IMPORTACAO, motivo=motivo, detalhe=detalhe,
                ))
                if not valores["ativo"]:
                    auditoria.append(montar_alteracao(
                        usuario=email, modulo=MODULO_CADASTROS,
                        entidade_tipo=cadastro.entidade, entidade_id=item["codigo"],
                        campo="Situação", valor_antigo="Ativo", valor_novo="Inativo",
                        tipo_alteracao=TIPO_DESATIVACAO,
                        motivo=item["motivo_desativacao"],
                    ))
            if registros:
                conexao.execute(insert(cadastro.tabela), registros)
                # Ids dos novos registros, para as referências dos próximos.
                existentes[chave] = {
                    linha.codigo_chave: linha.id
                    for linha in conexao.execute(
                        select(cadastro.tabela.c.id, cadastro.tabela.c.codigo_chave)
                    )
                }
            criados[chave] = len(registros)
        registrar_alteracoes_em_lote(conexao, auditoria)
    return criados


__all__ = [
    "ABA_PNS",
    "ABA_PPAP",
    "AJUSTE",
    "AVISO",
    "ERRO",
    "PERMISSAO_IMPORTAR",
    "Pendencia",
    "PlanoCarga",
    "executar_carga",
    "ler_planilha",
    "montar_plano",
    "planejar_carga",
    "revisoes_por_pn",
]
