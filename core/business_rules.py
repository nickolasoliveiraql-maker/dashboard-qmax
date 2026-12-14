from __future__ import annotations

from datetime import date
from typing import Any

STATUS_ETAPA = ("PENDENTE", "EM ANDAMENTO", "CONCLUÍDO", "ATRASADO")
STATUS_CN = ("PROGRAMADO", "IMPLEMENTADO", "ATRASADO")
PERFIS_SISTEMA = ("ADMIN", "QUALIDADE", "LEITOR")


def tem_valor(valor: Any) -> bool:
    if valor is None:
        return False
    try:
        import pandas as pd
        if pd.isna(valor):
            return False
    except (TypeError, ValueError):
        pass
    return str(valor).strip().upper() not in {"", "NA", "NAN", "NAT", "NONE"}


def status_etapa(data_planejada: Any, data_conclusao: Any, hoje: date, data_recebimento: Any = None) -> str:
    if tem_valor(data_conclusao) or tem_valor(data_recebimento):
        return "CONCLUÍDO"
    if not data_planejada or str(data_planejada).strip().upper() == "NA":
        return "PENDENTE"
    try:
        prazo = date.fromisoformat(str(data_planejada))
    except (TypeError, ValueError):
        return "PENDENTE"
    return "ATRASADO" if prazo < hoje else "EM ANDAMENTO"


def status_cn(etapas: list[dict[str, Any]], hoje: date) -> str:
    status = [
        status_etapa(
            etapa.get("data_planejada"),
            etapa.get("data_conclusao"),
            hoje,
            etapa.get("data_recebimento"),
        )
        for etapa in etapas
    ]
    if "ATRASADO" in status:
        return "ATRASADO"
    if etapas and all(item == "CONCLUÍDO" for item in status):
        return "IMPLEMENTADO"
    return "PROGRAMADO"


# Regras de alerta de prazo das etapas de CN (aprovadas em 2026-12-14).
DIAS_AVISO_PRAZO = 7  # "a vencer" — 1º aviso
DIAS_ALERTA_PRAZO = 2  # "a vencer" — 2º aviso
DIAS_ATRASO_CRITICO = 7
DIAS_ATRASO_CRITICO_ALTA = 3  # CN de criticidade Alta escala antes

SITUACAO_CONCLUIDA = "CONCLUÍDA"
SITUACAO_SEM_PRAZO = "SEM PRAZO"
SITUACAO_NO_PRAZO = "NO PRAZO"
SITUACAO_A_VENCER = "A VENCER"
SITUACAO_VENCIDA = "VENCIDA"
SITUACAO_CRITICA = "CRÍTICA"


def situacao_prazo_etapa(
    data_planejada: Any,
    data_conclusao: Any,
    data_recebimento: Any,
    criticidade: Any,
    hoje: date,
) -> tuple[str, int | None]:
    """Situação do prazo de uma etapa e dias até o prazo (negativo = atraso).

    A VENCER: faltam até ``DIAS_AVISO_PRAZO`` dias (inclui vencer hoje);
    VENCIDA: prazo passou; CRÍTICA: atraso de ``DIAS_ATRASO_CRITICO`` dias
    ou mais (``DIAS_ATRASO_CRITICO_ALTA`` se a criticidade da CN é Alta).
    """
    if tem_valor(data_conclusao) or tem_valor(data_recebimento):
        return SITUACAO_CONCLUIDA, None
    try:
        prazo = date.fromisoformat(str(data_planejada).strip())
    except (TypeError, ValueError):
        return SITUACAO_SEM_PRAZO, None
    dias = (prazo - hoje).days
    if dias > DIAS_AVISO_PRAZO:
        return SITUACAO_NO_PRAZO, dias
    if dias >= 0:
        return SITUACAO_A_VENCER, dias
    limite = (
        DIAS_ATRASO_CRITICO_ALTA
        if str(criticidade or "").strip().casefold() == "alta"
        else DIAS_ATRASO_CRITICO
    )
    return (SITUACAO_CRITICA if -dias >= limite else SITUACAO_VENCIDA), dias


def perfil_permitido(perfil: Any, perfis: set[str]) -> bool:
    if not isinstance(perfil, str):
        return False
    return perfil.strip().upper() in perfis
