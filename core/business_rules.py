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


def perfil_permitido(perfil: Any, perfis: set[str]) -> bool:
    if not isinstance(perfil, str):
        return False
    return perfil.strip().upper() in perfis
