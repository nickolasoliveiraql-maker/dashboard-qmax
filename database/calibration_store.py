from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
import logging
import re
from typing import Any, Mapping

import pandas as pd
from sqlalchemy import (
    Column,
    case,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError

from core.time_utils import APPLICATION_TIMEZONE, agora_utc
from core.pagination import validar_paginacao
from core.text_utils import normalizar_codigo

from core.auth import exigir_permissao
from database.audit_store import (
    ENTIDADE_EQUIPAMENTO,
    MODULO_CALIBRACAO,
    TIPO_EVENTO,
    auditoria,
    consulta_auditoria,
    registrar_alteracao_conexao,
    registrar_evento_conexao,
)
from database.engine import inicializar_esquema, metadata, obter_engine

logger = logging.getLogger(__name__)

COLUNAS_EQUIPAMENTO = {
    "numero_equipamento": "Nº Equipamento",
    "descricao": "Descrição",
    "unidade": "Unidade",
    "capacidade": "Capacidade",
    "valor_divisao_resolucao": "Valor Divisão / Resolução",
    "faixa_uso": "Faixa de Uso",
    "local_uso": "Local de Uso",
    "proxima_calibracao": "Próxima Calibração",
    "status_calibracao": "Status Calibração",
    "data_calibracao": "Data Calibração",
    "setor": "Setor",
    "fabricante": "Fabricante",
    "status_equipamento": "Status Equipamento",
    "frequencia_calibracao": "FREQUENCIA_CALIBRACAO",
}

equipamentos = Table(
    "cal_equipamentos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("codigo_normalizado", String(200), nullable=False, unique=True),
    *[
        Column(nome, Text)
        for nome in COLUNAS_EQUIPAMENTO
    ],
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
)

certificados = Table(
    "cal_certificados",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chave_analise", String(64), nullable=False, unique=True),
    Column("hash_pdf", String(64), nullable=False),
    Column("nome_arquivo", Text, nullable=False),
    Column("conteudo_pdf", LargeBinary, nullable=False),
    Column("resultado_json", Text, nullable=False),
    Column("medicoes_json", Text, nullable=False),
    Column("usuario", String(320), nullable=False),
    Column("criado_em", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_cal_certificados_criado_id",
    certificados.c.criado_em,
    certificados.c.id,
)
Index(
    "ix_cal_equipamentos_proxima_calibracao",
    equipamentos.c.proxima_calibracao,
)
Index(
    "ix_cal_equipamentos_status_calibracao",
    equipamentos.c.status_calibracao,
)

def inicializar_banco(database_url: str | None = None) -> None:
    inicializar_esquema(database_url)


def _registrar_evento(
    conexao: Any,
    usuario: str,
    tipo_evento: str,
    descricao: str,
    equipamento: str = "",
) -> None:
    registrar_evento_conexao(
        conexao,
        usuario,
        tipo_evento,
        descricao,
        equipamento,
        modulo=MODULO_CALIBRACAO,
    )


def _registrar_alteracao(
    conexao: Any,
    usuario: str,
    equipamento: str,
    campo: str,
    valor_antigo: Any,
    valor_novo: Any,
    tipo_alteracao: str,
) -> None:
    registrar_alteracao_conexao(
        conexao,
        usuario=usuario,
        modulo=MODULO_CALIBRACAO,
        entidade_tipo=ENTIDADE_EQUIPAMENTO,
        entidade_id=equipamento,
        campo=campo,
        valor_antigo=valor_antigo,
        valor_novo=valor_novo,
        tipo_alteracao=tipo_alteracao,
    )


def registrar_evento(
    usuario: str,
    tipo_evento: str,
    descricao: str,
    equipamento: str = "",
    database_url: str | None = None,
) -> None:
    if not tipo_evento.strip() or not descricao.strip():
        raise ValueError("Tipo e descrição do evento são obrigatórios.")
    with obter_engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "eventos.registrar")
        _registrar_evento(
            conexao,
            actor["email"],
            tipo_evento.strip(),
            descricao.strip(),
            equipamento.strip(),
        )


def registrar_auditoria(
    usuario: str,
    equipamento: str,
    campo: str,
    valor_antigo: Any,
    valor_novo: Any,
    tipo_alteracao: str = "ALTERACAO",
    database_url: str | None = None,
) -> None:
    if not campo.strip() or not equipamento.strip():
        raise ValueError("Equipamento e campo são obrigatórios na auditoria.")
    with obter_engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "eventos.registrar")
        _registrar_alteracao(
            conexao,
            actor["email"],
            equipamento.strip(),
            campo.strip(),
            valor_antigo,
            valor_novo,
            tipo_alteracao,
        )
        _registrar_evento(
            conexao,
            actor["email"],
            tipo_alteracao.strip().upper(),
            f"{campo.strip()} alterado de "
            f"'{'' if valor_antigo is None else valor_antigo}' para "
            f"'{'' if valor_novo is None else valor_novo}'.",
            equipamento.strip(),
        )


def importar_equipamentos(dataframe: pd.DataFrame, usuario: str) -> dict[str, int]:
    if dataframe.empty:
        raise ValueError("A planilha não contém equipamentos para importar.")
    linhas: list[dict[str, Any]] = []
    codigos: set[str] = set()
    for _, linha in dataframe.iterrows():
        registro = {
            coluna: linha.get(rotulo)
            for coluna, rotulo in COLUNAS_EQUIPAMENTO.items()
        }
        codigo = normalizar_codigo(registro["numero_equipamento"])
        if not codigo:
            raise ValueError("Há equipamento sem número; corrija a planilha antes de importar.")
        if codigo in codigos:
            raise ValueError(
                f"A planilha contém mais de uma linha para o equipamento "
                f"{registro['numero_equipamento']}."
            )
        codigos.add(codigo)
        registro["codigo_normalizado"] = codigo
        for coluna in COLUNAS_EQUIPAMENTO:
            valor = registro[coluna]
            if valor is None or pd.isna(valor):
                registro[coluna] = ""
            elif isinstance(valor, (pd.Timestamp, datetime, date)):
                registro[coluna] = valor.isoformat()
            else:
                registro[coluna] = str(valor).strip()
        linhas.append(registro)

    novos = 0
    atualizados = 0
    inalterados = 0
    with obter_engine().begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "calibracao.importar")
        for registro in linhas:
            codigo = registro.pop("codigo_normalizado")
            existente = conexao.execute(
                select(equipamentos).where(
                    equipamentos.c.codigo_normalizado == codigo
                )
            ).mappings().first()
            if existente is None:
                valores = {
                    "codigo_normalizado": codigo,
                    **registro,
                    "atualizado_em": agora_utc(),
                }
                conexao.execute(insert(equipamentos).values(**valores))
                _registrar_alteracao(
                    conexao,
                    actor["email"],
                    registro["numero_equipamento"],
                    "Cadastro",
                    "",
                    "Equipamento cadastrado.",
                    "CADASTRO",
                )
                _registrar_evento(
                    conexao,
                    actor["email"],
                    "Equipamento cadastrado",
                    "Equipamento incluído pela importação da aba CAL.",
                    registro["numero_equipamento"],
                )
                novos += 1
                continue

            alteracoes = [
                (COLUNAS_EQUIPAMENTO[coluna], existente[coluna], valor)
                for coluna, valor in registro.items()
                if (existente[coluna] or "") != (valor or "")
            ]
            if not alteracoes:
                inalterados += 1
                continue
            conexao.execute(
                update(equipamentos)
                .where(equipamentos.c.codigo_normalizado == codigo)
                .values(**registro, atualizado_em=agora_utc())
            )
            for campo, antigo, novo in alteracoes:
                _registrar_alteracao(
                    conexao,
                    actor["email"],
                    registro["numero_equipamento"],
                    campo,
                    antigo or "",
                    novo or "",
                    "IMPORTACAO",
                )
            _registrar_evento(
                conexao,
                actor["email"],
                "Equipamento atualizado",
                f"{len(alteracoes)} campo(s) atualizado(s) pela importação da aba CAL.",
                registro["numero_equipamento"],
            )
            atualizados += 1
        _registrar_evento(
            conexao,
            actor["email"],
            "Importação realizada",
            f"Importação concluída: {novos} novo(s), {atualizados} atualizado(s), "
            f"{inalterados} sem alteração.",
        )
    return {
        "novos": novos,
        "atualizados": atualizados,
        "inalterados": inalterados,
    }


# ---------------------------------------------------------------------------
# Cadastro e edição nativos (um equipamento por vez)
# ---------------------------------------------------------------------------

PERMISSAO_EDITAR = "calibracao.editar"
STATUS_EQUIPAMENTO = ("ATIVO", "ENVIADO CALIBRAÇÃO EXTERNA", "RETIRADO DE USO", "EXTRAVIADO")
FREQUENCIA_MAXIMA_DIAS = 3650
_CAMPOS_LIVRES = ("unidade", "capacidade", "valor_divisao_resolucao", "faixa_uso",
                  "local_uso", "setor", "fabricante")


def proxima_calibracao(data_calibracao: date | None, dias: int) -> date | None:
    """Próxima calibração = data da calibração + validade em dias (como o Excel)."""
    return None if data_calibracao is None else data_calibracao + timedelta(days=dias)


def _texto_campo(valor: Any) -> str:
    return " ".join(str(valor if valor is not None else "").split())


def _valores_equipamento(dados: Mapping[str, Any]) -> dict[str, str]:
    """Valida o formulário e devolve as colunas gravadas (texto, como a importação).
    A próxima calibração e o status são sempre calculados, nunca digitados."""
    from core.calibration_management import classificar_vencimento

    numero = _texto_campo(dados.get("numero_equipamento"))
    if not normalizar_codigo(numero):
        raise ValueError("Informe o número do equipamento.")
    descricao = _texto_campo(dados.get("descricao")).upper()
    if not descricao:
        raise ValueError("Informe a descrição (tipo) do equipamento.")
    status = _texto_campo(dados.get("status_equipamento")).upper()
    if status not in STATUS_EQUIPAMENTO:
        raise ValueError("Status do equipamento inválido.")
    try:
        dias = int(dados.get("frequencia_calibracao"))
    except (TypeError, ValueError):
        raise ValueError("Informe a validade da calibração em dias.") from None
    if not 1 <= dias <= FREQUENCIA_MAXIMA_DIAS:
        raise ValueError(f"A validade deve ficar entre 1 e {FREQUENCIA_MAXIMA_DIAS} dias.")
    data = dados.get("data_calibracao")
    if isinstance(data, datetime):
        data = data.date()
    if data is not None and not isinstance(data, date):
        raise ValueError("Data da calibração inválida.")
    if data is not None and data > date.today():
        raise ValueError("A data da calibração não pode ser futura.")
    proxima = proxima_calibracao(data, dias)
    valores = {campo: _texto_campo(dados.get(campo)) for campo in _CAMPOS_LIVRES}
    if not valores["fabricante"] or valores["fabricante"] == "-":
        valores["fabricante"] = "Não Definido"
    return {
        "numero_equipamento": numero,
        "descricao": descricao,
        **valores,
        "status_equipamento": status,
        "frequencia_calibracao": str(dias),
        "data_calibracao": datetime.combine(data, datetime.min.time()).isoformat() if data else "",
        "proxima_calibracao": (datetime.combine(proxima, datetime.min.time()).isoformat()
                               if proxima else ""),
        "status_calibracao": classificar_vencimento(proxima),
    }


def criar_equipamento(dados: Mapping[str, Any], usuario: str,
                      database_url: str | None = None) -> str:
    """Cadastra um equipamento novo. Retorna o número gravado."""
    valores = _valores_equipamento(dados)
    codigo = normalizar_codigo(valores["numero_equipamento"])
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        existente = conexao.execute(select(equipamentos.c.numero_equipamento).where(
            equipamentos.c.codigo_normalizado == codigo)).scalar()
        if existente is not None:
            raise ValueError(f"O equipamento {existente} já está cadastrado.")
        conexao.execute(insert(equipamentos).values(
            codigo_normalizado=codigo, **valores, atualizado_em=agora_utc()))
        _registrar_alteracao(conexao, actor["email"], valores["numero_equipamento"],
                             "Cadastro", "", "Equipamento cadastrado.", "CADASTRO")
        _registrar_evento(conexao, actor["email"], "Equipamento cadastrado",
                          "Equipamento incluído pelo cadastro do sistema.",
                          valores["numero_equipamento"])
    return valores["numero_equipamento"]


def atualizar_equipamento(codigo_normalizado: str, dados: Mapping[str, Any], usuario: str,
                          database_url: str | None = None, *, motivo: str) -> int:
    """Corrige um equipamento (o número não muda). Retorna quantos campos mudaram."""
    from core.auth import validar_motivo

    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = conexao.execute(select(equipamentos).where(
            equipamentos.c.codigo_normalizado == codigo_normalizado)).mappings().first()
        if atual is None:
            raise ValueError("Equipamento não encontrado.")
        valores = _valores_equipamento({**dados,
                                        "numero_equipamento": atual["numero_equipamento"]})
        mudancas = {c: v for c, v in valores.items() if (atual[c] or "") != v}
        if not mudancas:
            return 0
        conexao.execute(update(equipamentos).where(equipamentos.c.id == atual["id"])
                        .values(**mudancas, atualizado_em=agora_utc()))
        for coluna, novo in mudancas.items():
            registrar_alteracao_conexao(
                conexao, usuario=actor["email"], modulo=MODULO_CALIBRACAO,
                entidade_tipo=ENTIDADE_EQUIPAMENTO, entidade_id=atual["numero_equipamento"],
                campo=COLUNAS_EQUIPAMENTO[coluna], valor_antigo=atual[coluna] or "",
                valor_novo=novo, tipo_alteracao="EDIÇÃO", motivo=motivo,
            )
        _registrar_evento(conexao, actor["email"], "Equipamento atualizado",
                          f"{len(mudancas)} campo(s) alterado(s) no cadastro: {motivo}",
                          atual["numero_equipamento"])
        return len(mudancas)


def validade_por_tipo(dataframe: pd.DataFrame) -> dict[str, int]:
    """Validade (dias) mais comum de cada tipo de equipamento, deduzida dos
    cadastros existentes (próxima − data da calibração). Sugestão do formulário."""
    if dataframe.empty or "Data Calibração" not in dataframe:
        return {}
    dias = (pd.to_datetime(dataframe["Próxima Calibração"], errors="coerce")
            - pd.to_datetime(dataframe["Data Calibração"], errors="coerce")).dt.days
    base = pd.DataFrame({"tipo": dataframe["Descrição"].astype(str).str.strip().str.upper(),
                         "dias": dias}).dropna()
    base = base[base["dias"] > 0]
    return {tipo: int(grupo["dias"].mode().iloc[0]) for tipo, grupo in base.groupby("tipo")}


def salvar_analise_certificado(
    nome_arquivo: str,
    conteudo_pdf: bytes,
    resultado: dict[str, Any],
    medicoes: pd.DataFrame,
    usuario: str,
) -> int:
    """Grava a análise de um certificado. Exige a permissão
    ``certificados.analisar`` (ADMIN/QUALIDADE); o autor é sempre o usuário
    autenticado validado no banco."""
    if not conteudo_pdf:
        raise ValueError("O certificado PDF está vazio.")
    hash_pdf = hashlib.sha256(conteudo_pdf).hexdigest()
    criterio = str(resultado.get("Critério aplicado", "") or "")
    chave_analise = hashlib.sha256(
        f"{hash_pdf}\0{criterio}".encode("utf-8")
    ).hexdigest()
    resultado_json = pd.DataFrame([resultado]).to_json(
        orient="records",
        force_ascii=False,
        date_format="iso",
    )
    medicoes_json = medicoes.to_json(
        orient="records",
        force_ascii=False,
        date_format="iso",
    )
    inicializar_banco()
    valores = {
        "hash_pdf": hash_pdf,
        "nome_arquivo": str(nome_arquivo),
        "conteudo_pdf": conteudo_pdf,
        "resultado_json": resultado_json,
        "medicoes_json": medicoes_json,
        "usuario": "",  # preenchido com o e-mail validado dentro da transação
        "criado_em": agora_utc(),
    }

    def registro_inalterado(registro) -> bool:
        return all(
            registro[campo] == valor
            for campo, valor in valores.items()
            if campo != "criado_em"
        )

    try:
        with obter_engine().begin() as conexao:
            actor = exigir_permissao(conexao, usuario, "certificados.analisar")
            valores["usuario"] = actor["email"]
            existente = conexao.execute(
                select(certificados).where(
                    certificados.c.chave_analise == chave_analise
                )
            ).mappings().first()
            if existente is not None:
                if registro_inalterado(existente):
                    return int(existente["id"])
                conexao.execute(
                    update(certificados)
                    .where(certificados.c.id == existente["id"])
                    .values(**valores)
                )
                return int(existente["id"])

            chave = conexao.execute(
                insert(certificados).values(
                    chave_analise=chave_analise,
                    **valores,
                )
            )
            return int(chave.inserted_primary_key[0])
    except IntegrityError:
        with obter_engine().begin() as conexao:
            existente = conexao.execute(
                select(certificados).where(
                    certificados.c.chave_analise == chave_analise
                )
            ).mappings().first()
            if existente is None:
                raise
            if registro_inalterado(existente):
                return int(existente["id"])
            conexao.execute(
                update(certificados)
                .where(certificados.c.id == existente["id"])
                .values(**valores)
            )
            return int(existente["id"])


def listar_analises_certificados(usuario: str, limite: int = 100) -> pd.DataFrame:
    if limite < 1:
        raise ValueError("O limite de análises deve ser maior que zero.")
    inicializar_banco()
    with obter_engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "certificados.ver")
        return pd.read_sql(
            select(
                certificados.c.id,
                certificados.c.nome_arquivo.label("Arquivo"),
                certificados.c.usuario.label("Analisado por"),
                certificados.c.criado_em.label("Data/Hora"),
                certificados.c.resultado_json,
            )
            .order_by(certificados.c.criado_em.desc())
            .limit(limite),
            conexao,
        )


def carregar_analise_certificado(analise_id: int, usuario: str) -> dict[str, Any]:
    inicializar_banco()
    with obter_engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "certificados.ver")
        registro = conexao.execute(
            select(
                certificados.c.nome_arquivo,
                certificados.c.conteudo_pdf,
                certificados.c.resultado_json,
                certificados.c.medicoes_json,
            ).where(certificados.c.id == analise_id)
        ).mappings().first()
    if registro is None:
        raise ValueError("A análise de certificado selecionada não existe.")
    return {
        "nome_arquivo": registro["nome_arquivo"],
        "conteudo_pdf": bytes(registro["conteudo_pdf"]),
        "resultado": json.loads(registro["resultado_json"])[0],
        "medicoes": pd.DataFrame(json.loads(registro["medicoes_json"])),
    }


def carregar_equipamentos(usuario: str) -> pd.DataFrame:
    inicializar_banco()
    with obter_engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "calibracao.ver")
        registros = pd.read_sql(
            select(
                equipamentos.c.codigo_normalizado,
                *[equipamentos.c[coluna] for coluna in COLUNAS_EQUIPAMENTO],
            ).order_by(equipamentos.c.numero_equipamento),
            conexao,
        )
    registros = registros.rename(
        columns={
            **{coluna: rotulo for coluna, rotulo in COLUNAS_EQUIPAMENTO.items()},
            "codigo_normalizado": "Código Normalizado",
        }
    )
    if "Próxima Calibração" in registros:
        registros["Próxima Calibração"] = pd.to_datetime(
            registros["Próxima Calibração"],
            errors="coerce",
        )
        registros["Dias Restantes"] = (
            registros["Próxima Calibração"].dt.normalize()
            - pd.Timestamp(date.today())
        ).dt.days.astype("Int64")
        from core.calibration_management import classificar_vencimento

        registros["Status Calibração"] = registros["Próxima Calibração"].apply(
            classificar_vencimento
        )
    return registros


def versao_dados_calibracao() -> tuple:
    """Assinatura barata dos dados de calibração para invalidar caches de
    tela: muda a cada importação/alteração de equipamento ou certificado."""
    inicializar_banco()
    with obter_engine().connect() as conexao:
        return tuple(
            conexao.execute(
                select(
                    select(func.count()).select_from(equipamentos).scalar_subquery(),
                    select(func.max(equipamentos.c.atualizado_em)).scalar_subquery(),
                    select(func.count()).select_from(certificados).scalar_subquery(),
                    select(func.max(certificados.c.id)).scalar_subquery(),
                    select(func.max(certificados.c.criado_em)).scalar_subquery(),
                )
            ).one()
        )


def resumir_equipamentos() -> tuple[int, int]:
    inicializar_banco()
    with obter_engine().connect() as conexao:
        registros = pd.read_sql(
            select(equipamentos.c.proxima_calibracao),
            conexao,
        )
    if registros.empty:
        return 0, 0

    from core.calibration_management import classificar_vencimento

    status = registros["proxima_calibracao"].apply(classificar_vencimento)
    return len(registros), int(status.eq("VENCIDO").sum())


def carregar_auditoria_alteracoes(
    usuario: str,
    limite: int = 51,
    deslocamento: int = 0,
) -> pd.DataFrame:
    validar_paginacao(limite, deslocamento)
    inicializar_banco()
    consulta = consulta_auditoria(modulo=MODULO_CALIBRACAO, somente_eventos=False)
    with obter_engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "auditoria.ver")
        return pd.read_sql(
            consulta.with_only_columns(
                auditoria.c.data_hora.label("Data/Hora"),
                auditoria.c.usuario.label("Usuário"),
                auditoria.c.entidade_id.label("Equipamento"),
                auditoria.c.campo.label("Campo Alterado"),
                auditoria.c.valor_antigo.label("Valor Antigo"),
                auditoria.c.valor_novo.label("Valor Novo"),
                auditoria.c.tipo_alteracao.label("Tipo de Alteração"),
            )
            .limit(limite)
            .offset(deslocamento),
            conexao,
        )


_EVENTOS_OMITIDOS_NO_HISTORICO = ("Equipamento cadastrado", "Equipamento atualizado")


def carregar_historico_equipamento(codigo: str, usuario: str) -> pd.DataFrame:
    """Alterações e eventos de um equipamento, mais recentes primeiro.

    Eventos aparecem com ``Valor Anterior`` vazio e a descrição em
    ``Valor Novo``; os eventos-resumo de cadastro/atualização são omitidos
    porque as alterações de campo já os detalham.
    """
    inicializar_banco()
    codigo = normalizar_codigo(codigo)
    eh_evento = auditoria.c.tipo_alteracao == TIPO_EVENTO
    consulta = (
        select(
            auditoria.c.data_hora.label("Data"),
            auditoria.c.usuario.label("Usuário"),
            auditoria.c.campo.label("Campo"),
            auditoria.c.valor_antigo.label("Valor Anterior"),
            auditoria.c.valor_novo.label("Valor Novo"),
            auditoria.c.detalhe,
            eh_evento.label("evento"),
        )
        .where(
            auditoria.c.modulo == MODULO_CALIBRACAO,
            auditoria.c.entidade_chave == codigo,
            ~(eh_evento & auditoria.c.campo.in_(_EVENTOS_OMITIDOS_NO_HISTORICO)),
        )
        .order_by(auditoria.c.data_hora.desc(), auditoria.c.id.desc())
    )
    with obter_engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "calibracao.ver")
        historico = pd.read_sql(consulta, conexao)
    eventos = historico["evento"].astype(bool)
    historico.loc[eventos, "Valor Anterior"] = ""
    historico.loc[eventos, "Valor Novo"] = historico.loc[eventos, "detalhe"]
    return historico.drop(columns=["detalhe", "evento"]).reset_index(drop=True)


def carregar_auditoria_eventos(
    usuario: str,
    limite: int = 51,
    deslocamento: int = 0,
) -> pd.DataFrame:
    """Eventos de calibração, acesso e sistema (exceto CN)."""
    validar_paginacao(limite, deslocamento)
    inicializar_banco()
    consulta = consulta_auditoria(somente_eventos=True)
    with obter_engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "auditoria.ver")
        return pd.read_sql(
            consulta.with_only_columns(
                auditoria.c.data_hora.label("Data/Hora"),
                auditoria.c.usuario.label("Usuário"),
                auditoria.c.campo.label("Tipo de Evento"),
                auditoria.c.detalhe.label("Descrição"),
                case(
                    (
                        auditoria.c.entidade_tipo == ENTIDADE_EQUIPAMENTO,
                        auditoria.c.entidade_id,
                    ),
                    else_="",
                ).label("Equipamento"),
            )
            .limit(limite)
            .offset(deslocamento),
            conexao,
        )


def _metadados_exportacao(
    dataframe: pd.DataFrame,
    contexto: Mapping[str, Any] | None = None,
) -> pd.DataFrame:
    linhas = [
        (
            "Gerado em",
            datetime.now(APPLICATION_TIMEZONE).isoformat(timespec="seconds"),
        ),
        ("Registros exportados", len(dataframe)),
    ]
    if contexto:
        linhas.extend(
            (str(chave), str(valor).replace("\r", " ").replace("\n", " "))
            for chave, valor in contexto.items()
        )
    return pd.DataFrame(linhas, columns=["Informação", "Valor"])


def exportar_dataframe_excel(
    dataframe: pd.DataFrame,
    nome_aba: str,
    contexto: Mapping[str, Any] | None = None,
    ajustar_largura: bool = False,
) -> bytes:
    from io import BytesIO

    dataframe_excel = dataframe.copy()
    fuso_local = APPLICATION_TIMEZONE
    caracteres_xml_invalidos = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]")
    for coluna in dataframe_excel.columns:
        valores = dataframe_excel[coluna]
        if isinstance(valores.dtype, pd.DatetimeTZDtype):
            dataframe_excel[coluna] = valores.dt.tz_convert(
                fuso_local
            ).dt.tz_localize(None)
        dataframe_excel[coluna] = dataframe_excel[coluna].map(
            lambda valor: (
                valor.astimezone(fuso_local).replace(tzinfo=None)
                if isinstance(valor, datetime) and valor.tzinfo is not None
                else caracteres_xml_invalidos.sub("", valor)
                if isinstance(valor, str)
                else valor
            )
        )

    buffer = BytesIO()
    nome_aba = nome_aba.strip()[:31] or "Dados"
    nome_contexto = "Metadados" if nome_aba.casefold() == "contexto" else "Contexto"
    with pd.ExcelWriter(buffer, engine="openpyxl") as escritor:
        dataframe_excel.to_excel(
            escritor,
            sheet_name=nome_aba,
            index=False,
        )
        planilha = escritor.sheets[nome_aba]
        planilha.freeze_panes = "A2"
        if dataframe_excel.shape[1]:
            planilha.auto_filter.ref = planilha.dimensions
        if ajustar_largura:
            for coluna in planilha.columns:
                letra = coluna[0].column_letter
                largura = max(
                    (len(str(celula.value or "")) for celula in coluna),
                    default=10,
                )
                planilha.column_dimensions[letra].width = min(
                    max(largura + 2, 12),
                    48,
                )
        metadados = _metadados_exportacao(dataframe_excel, contexto)
        metadados.to_excel(
            escritor,
            sheet_name=nome_contexto,
            index=False,
        )
        escritor.sheets[nome_contexto].freeze_panes = "A2"
        escritor.sheets[nome_contexto].column_dimensions["A"].width = 28
        escritor.sheets[nome_contexto].column_dimensions["B"].width = 60
    return buffer.getvalue()


def exportar_dataframe_csv(
    dataframe: pd.DataFrame,
    contexto: Mapping[str, Any] | None = None,
) -> bytes:
    metadados = _metadados_exportacao(dataframe, contexto)
    linhas_contexto = [
        "# Exportação QMAX",
        *(
            f"# {linha['Informação']}: {linha['Valor']}"
            for linha in metadados.to_dict(orient="records")
        ),
        "",
    ]
    conteudo = "\n".join(linhas_contexto) + dataframe.to_csv(index=False)
    return conteudo.encode("utf-8-sig")


__all__ = [
    "COLUNAS_EQUIPAMENTO",
    "carregar_analise_certificado",
    "carregar_auditoria_alteracoes",
    "carregar_auditoria_eventos",
    "carregar_equipamentos",
    "carregar_historico_equipamento",
    "certificados",
    "equipamentos",
    "exportar_dataframe_csv",
    "exportar_dataframe_excel",
    "importar_equipamentos",
    "inicializar_banco",
    "listar_analises_certificados",
    "registrar_auditoria",
    "registrar_evento",
    "resumir_equipamentos",
    "salvar_analise_certificado",
    "versao_dados_calibracao",
]
