from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

TIPOS_ALTERACAO = ("CRIAÇÃO", "EDIÇÃO", "EXCLUSÃO", "IMPORTAÇÃO", "AUTORIZAÇÃO", "SISTEMA")


def agora_auditoria() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def valor_auditoria(valor: Any) -> str:
    if valor is None:
        return ""
    texto = str(valor).strip()
    return "" if texto.casefold() in {"none", "nan", "nat", "<na>"} else texto


def registro_auditoria(
    usuario: str,
    entidade: str,
    campo: str,
    valor_antigo: Any,
    valor_novo: Any,
    tipo: str = "EDIÇÃO",
    detalhe: str = "",
) -> dict[str, Any]:
    tipo_normalizado = tipo.strip().upper()
    if not tipo_normalizado:
        tipo_normalizado = "EDIÇÃO"
    return {
        "data_hora": agora_auditoria(),
        "usuario": str(usuario).strip(),
        "entidade": str(entidade).strip(),
        "campo": str(campo).strip(),
        "valor_antigo": valor_auditoria(valor_antigo),
        "valor_novo": valor_auditoria(valor_novo),
        "tipo_alteracao": tipo_normalizado,
        "detalhe": str(detalhe).strip(),
    }
