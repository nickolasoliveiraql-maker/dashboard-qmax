"""Importação única do histórico de cartões Q-MAX (aba FORMS do MS Forms).

Exceção ao "sem Excel" no mesmo molde da carga de PNs: só ADMIN, com
pré-visualização, repetível (cartões cujo número já existe são ignorados).

Correções aplicadas ao histórico:
- mês e semana passam a vir da data da observação (a coluna MÊS digitada
  divergia da data em parte das linhas e é descartada);
- setores, não conformidades e turnos com grafias diferentes (maiúsculas,
  acentos) são unificados; setores e NCs que não existem são criados nos
  Cadastros Mestres;
- observador ligado ao cadastro de colaboradores pela matrícula; líder pelo
  nome (mantido como texto quando não encontrado);
- "E-MAIL ENVIADO" vira uma cobrança registrada, com a data do envio;
- a coluna PORCENTAGEM (atingimento) é calculada pelo sistema e descartada.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timezone
from io import BytesIO
from typing import Any, BinaryIO

import pandas as pd
from sqlalchemy import insert, select

from core.auth import exigir_permissao
from core.text_utils import chave_coluna, normalizar_codigo
from core.time_utils import agora_utc
from database.audit_store import (
    MODULO_QUALIDADE,
    montar_alteracao,
    registrar_alteracoes_em_lote,
)
from database.cartoes_store import (
    ENTIDADE,
    ORIGEM_FORMS,
    STATUS_ABERTO,
    STATUS_CONCLUIDO,
    cartoes,
)
from database.colaboradores_sync import chave_nome
from database.engine import inicializar_esquema, obter_engine
from database.master_data import (
    CADASTROS,
    codigo_a_partir_do_nome,
    codigo_livre_conexao,
    inserir_registro_conexao,
)
from database.master_data_import import AJUSTE, AVISO, ERRO, Pendencia


PERMISSAO_IMPORTAR = "cartoes.importar"
ABA_FORMS = "FORMS"
NAO_INFORMADO = "(não informado no Forms)"
# Grafias que significam o mesmo setor.
SINONIMOS_SETOR = {"MANUTENCAO": "MANUTENCAO INDUSTRIAL"}
NC_COM_DESCRICAO = {"OUTRO"}

_COLUNAS = {
    "observador": ("NOME",),
    "registro": ("REGISTRO",),
    "lider": ("QUEM E O LIDER",),
    "turno": ("TURNO",),
    "data": ("DATA DA REALIZACAO",),
    "mes": ("MES",),
    "numero": ("ID",),
    "area": ("AREA OBSERVADA",),
    "nc": ("SELECIONE A NAO CONFORMIDADE",),
    "acao": ("DESCREVA A ACAO",),
    "setor": ("SETOR RESPONSAVEL",),
    "responsavel": ("PESSOA RESPONSAVEL",),
    "prazo": ("PRAZO DA ACAO",),
    "status": ("STATUS",),
    "email": ("E MAIL",),
    "obs": ("OBS DOS DEPARTAMENTO",),
    "envio": ("DATA DO ENVIO",),
}
_MESES = ["JANEIRO", "FEVEREIRO", "MARCO", "ABRIL", "MAIO", "JUNHO", "JULHO",
          "AGOSTO", "SETEMBRO", "OUTUBRO", "NOVEMBRO", "DEZEMBRO"]


@dataclass
class PlanoHistorico:
    arquivo: str
    itens: list[dict[str, Any]] = field(default_factory=list)
    setores_novos: list[str] = field(default_factory=list)
    ncs_novas: list[str] = field(default_factory=list)
    # {chave sem acento/maiúscula: grafia adotada}
    nomes_setor: dict[str, str] = field(default_factory=dict)
    nomes_nc: dict[str, str] = field(default_factory=dict)
    existentes: int = 0
    pendencias: list[Pendencia] = field(default_factory=list)

    def resumo(self) -> pd.DataFrame:
        status = Counter(item["status"] for item in self.itens)
        return pd.DataFrame([
            {"Item": "Cartões a importar", "Quantidade": len(self.itens)},
            {"Item": "  · abertos", "Quantidade": status.get(STATUS_ABERTO, 0)},
            {"Item": "  · concluídos", "Quantidade": status.get(STATUS_CONCLUIDO, 0)},
            {"Item": "Já importados (ignorados)", "Quantidade": self.existentes},
            {"Item": "Setores novos no cadastro", "Quantidade": len(self.setores_novos)},
            {"Item": "Não conformidades novas no cadastro", "Quantidade": len(self.ncs_novas)},
            {"Item": "Observador ligado ao cadastro",
             "Quantidade": sum(1 for i in self.itens if i["observador_id"])},
        ])

    def tabela_pendencias(self) -> pd.DataFrame:
        return pd.DataFrame(
            [{"Tipo": p.tipo, "Cartão": p.codigo, "Mensagem": p.mensagem}
             for p in self.pendencias],
            columns=["Tipo", "Cartão", "Mensagem"],
        )


def _texto(valor: Any) -> str:
    if valor is None:
        return ""
    try:
        if pd.isna(valor):
            return ""
    except (TypeError, ValueError):
        pass
    return " ".join(str(valor).split())


def _data(valor: Any) -> date | None:
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    convertido = pd.to_datetime(valor, errors="coerce", dayfirst=True)
    return None if pd.isna(convertido) else convertido.date()


def _turno(valor: Any) -> str:
    """'1º turno', '1° TURNO' → '1º TURNO'; 'Administrativo' → 'ADMINISTRATIVO'.
    O Forms mistura o ordinal "º" com o sinal de grau "°"; sem acento o "º"
    vira "O" e é restaurado aqui."""
    texto = chave_nome(_texto(valor).replace("°", "º"))
    if texto.endswith("O TURNO") and texto[:1].isdigit():
        return texto[:-len("O TURNO")] + "º TURNO"
    return texto


def ler_forms(arquivo: str | bytes | BinaryIO) -> pd.DataFrame:
    origem = BytesIO(arquivo) if isinstance(arquivo, (bytes, bytearray)) else arquivo
    try:
        planilha = pd.ExcelFile(origem)
    except Exception as erro:
        raise ValueError("Não foi possível ler o arquivo como planilha Excel.") from erro
    aba = next((n for n in planilha.sheet_names if chave_coluna(n) == ABA_FORMS), None)
    if aba is None:
        raise ValueError(f"A planilha não tem a aba '{ABA_FORMS}'.")
    return planilha.parse(aba, header=0)


def _mapear(dados: pd.DataFrame) -> dict[str, str | None]:
    chaves = {chave_coluna(c): c for c in dados.columns}
    mapa = {}
    for campo, prefixos in _COLUNAS.items():
        mapa[campo] = next(
            (orig for chave, orig in chaves.items()
             if any(chave == p or chave.startswith(p + " ") for p in prefixos)),
            None,
        )
    faltando = [c for c in ("observador", "data", "numero", "nc", "setor", "status")
                if mapa[c] is None]
    if faltando:
        raise ValueError(f"A aba FORMS não tem as colunas: {', '.join(faltando)}.")
    return mapa


def _canonicos(valores: list[str], sinonimos: dict[str, str] | None = None):
    """{chave: grafia mais usada}, com sinônimos unificados."""
    sinonimos = sinonimos or {}
    contagem: dict[str, Counter] = {}
    for valor in valores:
        if not valor:
            continue
        chave = chave_nome(valor)
        chave = sinonimos.get(chave, chave)
        contagem.setdefault(chave, Counter())[valor] += 1
    return {chave: c.most_common(1)[0][0] for chave, c in contagem.items()}, contagem


def montar_plano(
    dados: pd.DataFrame,
    *,
    setores: dict[str, int],
    ncs: dict[str, int],
    colaboradores_por_codigo: dict[str, dict[str, Any]],
    colaboradores_por_nome: dict[str, dict[str, Any]],
    numeros_existentes: set[int],
    arquivo: str,
) -> PlanoHistorico:
    plano = PlanoHistorico(arquivo=arquivo)
    pend = plano.pendencias
    mapa = _mapear(dados)

    def valor(linha, campo):
        coluna = mapa[campo]
        return linha[coluna] if coluna is not None else None

    linhas = [linha for _, linha in dados.iterrows() if _texto(valor(linha, "observador"))]
    nomes_setor, variantes_setor = _canonicos(
        [_texto(valor(l, "setor")) for l in linhas], SINONIMOS_SETOR
    )
    nomes_nc, _ = _canonicos([_texto(valor(l, "nc")) for l in linhas])
    for chave, contagem in variantes_setor.items():
        if len(contagem) > 1:
            pend.append(Pendencia(AJUSTE, "Setores", nomes_setor[chave],
                                  f"Grafias unificadas: {', '.join(sorted(contagem))}."))
    plano.setores_novos = [nomes_setor[c] for c in nomes_setor if c not in setores]
    plano.ncs_novas = [nomes_nc[c] for c in nomes_nc if c not in ncs]

    vistos: set[int] = set()
    sem_prazo = mes_divergente = sem_observador = 0
    for linha in linhas:
        try:
            numero = int(float(valor(linha, "numero")))
        except (TypeError, ValueError):
            pend.append(Pendencia(ERRO, "Cartões", "—",
                                  f"Linha sem ID válido ({_texto(valor(linha, 'observador'))}); ignorada."))
            continue
        if numero in vistos:
            pend.append(Pendencia(AVISO, "Cartões", str(numero), "ID repetido; usada a primeira linha."))
            continue
        vistos.add(numero)
        if numero in numeros_existentes:
            plano.existentes += 1
            continue
        data_obs = _data(valor(linha, "data"))
        if data_obs is None:
            pend.append(Pendencia(ERRO, "Cartões", str(numero), "Sem data da observação; ignorado."))
            continue
        mes_digitado = chave_nome(valor(linha, "mes"))
        if mes_digitado and mes_digitado != _MESES[data_obs.month - 1]:
            mes_divergente += 1
        registro = _texto(valor(linha, "registro")).removesuffix(".0")
        observador = colaboradores_por_codigo.get(normalizar_codigo(registro)) if registro else None
        sem_observador += observador is None
        nome_lider = _texto(valor(linha, "lider"))
        lider = colaboradores_por_nome.get(chave_nome(nome_lider)) if nome_lider else None
        if lider is None and observador is not None and observador.get("lider_id"):
            lider = {"id": observador["lider_id"], "descricao": observador.get("lider_nome", "")}
        prazo = _data(valor(linha, "prazo"))
        sem_prazo += prazo is None
        chave_setor = chave_nome(valor(linha, "setor"))
        chave_setor = SINONIMOS_SETOR.get(chave_setor, chave_setor)
        if not chave_setor or not chave_nome(valor(linha, "nc")):
            pend.append(Pendencia(ERRO, "Cartões", str(numero),
                                  "Sem setor responsável ou sem não conformidade; ignorado."))
            continue
        status_texto = chave_nome(valor(linha, "status"))
        status = STATUS_CONCLUIDO if status_texto.startswith("CONCLU") else STATUS_ABERTO
        if status_texto and status_texto not in {"ABERTO", "CONCLUIDO"}:
            pend.append(Pendencia(AVISO, "Cartões", str(numero),
                                  f"Status '{valor(linha, 'status')}' tratado como ABERTO."))
        envio = pd.to_datetime(valor(linha, "envio"), errors="coerce")
        cobrado = chave_nome(valor(linha, "email")) == "E MAIL ENVIADO" or not pd.isna(envio)
        plano.itens.append({
            "numero": numero,
            "data_observacao": data_obs,
            "observador_id": observador["id"] if observador else None,
            "observador_nome": (observador or {}).get("descricao") or _texto(valor(linha, "observador")),
            "observador_matricula": registro,
            "lider_id": lider["id"] if lider else None,
            "lider_nome": (lider or {}).get("descricao") or nome_lider,
            "turno": _turno(valor(linha, "turno")),
            "area_observada": _texto(valor(linha, "area")) or NAO_INFORMADO,
            "nc_chave": chave_nome(valor(linha, "nc")),
            "acao": _texto(valor(linha, "acao")) or NAO_INFORMADO,
            "setor_chave": chave_setor,
            "responsavel_acao": _texto(valor(linha, "responsavel")) or NAO_INFORMADO,
            "prazo": prazo,
            "status": status,
            "cobrancas": 1 if cobrado else 0,
            "ultima_cobranca_em": (
                envio.to_pydatetime().replace(tzinfo=timezone.utc) if not pd.isna(envio) else None
            ),
            "resposta_setor": _texto(valor(linha, "obs")),
        })
    if mes_divergente:
        pend.append(Pendencia(AJUSTE, "Cartões", "—",
                              f"{mes_divergente} cartão(ões) com a coluna MÊS diferente da data; "
                              "vale o mês da data."))
    if sem_prazo:
        pend.append(Pendencia(AVISO, "Cartões", "—",
                              f"{sem_prazo} cartão(ões) sem prazo: aparecem como SEM PRAZO."))
    if sem_observador:
        pend.append(Pendencia(AVISO, "Cartões", "—",
                              f"{sem_observador} cartão(ões) com observador fora do cadastro de "
                              "colaboradores (mantido o nome). Sincronize o RH antes para ligar."))
    plano.nomes_setor = nomes_setor
    plano.nomes_nc = nomes_nc
    return plano


def _mapa_por_chave(conexao: Any, chave_cadastro: str) -> dict[str, int]:
    tabela = CADASTROS[chave_cadastro].tabela
    return {
        chave_nome(linha.descricao): linha.id
        for linha in conexao.execute(select(tabela.c.id, tabela.c.descricao))
    }


def _contexto(conexao: Any) -> dict[str, Any]:
    colaboradores = CADASTROS["colaboradores"].tabela
    lider = colaboradores.alias("lider")
    registros = [
        dict(linha) for linha in conexao.execute(
            select(colaboradores.c.id, colaboradores.c.codigo_chave,
                   colaboradores.c.descricao, colaboradores.c.lider_id,
                   lider.c.descricao.label("lider_nome"))
            .select_from(colaboradores.outerjoin(lider, colaboradores.c.lider_id == lider.c.id))
        ).mappings()
    ]
    nomes = Counter(chave_nome(r["descricao"]) for r in registros)
    return {
        "setores": _mapa_por_chave(conexao, "setores"),
        "ncs": _mapa_por_chave(conexao, "nao_conformidades"),
        "colaboradores_por_codigo": {r["codigo_chave"]: r for r in registros},
        "colaboradores_por_nome": {
            chave_nome(r["descricao"]): r for r in registros
            if nomes[chave_nome(r["descricao"])] == 1
        },
        "numeros_existentes": set(conexao.execute(select(cartoes.c.numero)).scalars()),
    }


def planejar_importacao(
    arquivo: str | bytes | BinaryIO, nome_arquivo: str, usuario: str,
    database_url: str | None = None,
) -> PlanoHistorico:
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_IMPORTAR)
        contexto = _contexto(conexao)
    return montar_plano(ler_forms(arquivo), arquivo=nome_arquivo, **contexto)


def executar_importacao(
    plano: PlanoHistorico, usuario: str, database_url: str | None = None
) -> dict[str, int]:
    inicializar_esquema(database_url)
    motivo = f"Importação do histórico do MS Forms ({plano.arquivo})."
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_IMPORTAR)
        email = ator["email"]
        contexto = _contexto(conexao)
        criados = Counter()
        for chave_cadastro, nomes, mapa in (
            ("setores", plano.nomes_setor, contexto["setores"]),
            ("nao_conformidades", plano.nomes_nc, contexto["ncs"]),
        ):
            for chave, nome in nomes.items():
                if chave in mapa:
                    continue
                valores = (
                    {"exige_descricao": chave in NC_COM_DESCRICAO}
                    if chave_cadastro == "nao_conformidades" else {}
                )
                codigo = codigo_livre_conexao(conexao, chave_cadastro,
                                              codigo_a_partir_do_nome(nome))
                mapa[chave] = inserir_registro_conexao(
                    conexao, chave_cadastro, codigo, nome, valores, email,
                    motivo=motivo, tipo="IMPORTAÇÃO",
                )
                criados[chave_cadastro] += 1
        agora = agora_utc()
        lote, auditoria = [], []
        for item in plano.itens:
            if item["numero"] in contexto["numeros_existentes"]:
                continue
            registro = {k: v for k, v in item.items() if k not in {"nc_chave", "setor_chave"}}
            registro.update(
                nc_id=contexto["ncs"][item["nc_chave"]],
                setor_id=contexto["setores"][item["setor_chave"]],
                linha_id=None, detalhe_nc="", evidencia="", motivo_cancelamento="",
                concluido_em=None, origem=ORIGEM_FORMS, criado_em=agora,
                criado_por=email, atualizado_em=agora, atualizado_por=email,
            )
            lote.append(registro)
            auditoria.append(montar_alteracao(
                usuario=email, modulo=MODULO_QUALIDADE, entidade_tipo=ENTIDADE,
                entidade_id=f"CQ-{item['numero']}", campo="Cartão", valor_antigo="",
                valor_novo=f"{item['observador_nome']} — {item['area_observada']}",
                tipo_alteracao="IMPORTAÇÃO", motivo=motivo,
            ))
        if lote:
            conexao.execute(insert(cartoes), lote)
        registrar_alteracoes_em_lote(conexao, auditoria)
    return {"cartoes": len(lote), "setores": criados["setores"],
            "nao_conformidades": criados["nao_conformidades"]}


__all__ = [
    "PERMISSAO_IMPORTAR",
    "PlanoHistorico",
    "executar_importacao",
    "ler_forms",
    "montar_plano",
    "planejar_importacao",
]
