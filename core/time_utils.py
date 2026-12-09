from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


try:
    APPLICATION_TIMEZONE = ZoneInfo("America/Sao_Paulo")
except ZoneInfoNotFoundError:
    APPLICATION_TIMEZONE = timezone(timedelta(hours=-3))


def agora_utc() -> datetime:
    """Instante atual em UTC, sem microssegundos (padrão de gravação do SGQ)."""
    return datetime.now(timezone.utc).replace(microsecond=0)


def converter_para_horario_local(valor: datetime) -> datetime:
    if valor.tzinfo is None:
        valor = valor.replace(tzinfo=timezone.utc)
    return valor.astimezone(APPLICATION_TIMEZONE)


def intervalo_data_utc(
    inicio: date | None,
    fim: date | None,
) -> tuple[datetime | None, datetime | None]:
    inicio_utc = (
        datetime.combine(inicio, time.min, APPLICATION_TIMEZONE).astimezone(
            timezone.utc
        )
        if inicio is not None
        else None
    )
    fim_utc_exclusivo = (
        datetime.combine(fim + timedelta(days=1), time.min, APPLICATION_TIMEZONE)
        .astimezone(timezone.utc)
        if fim is not None
        else None
    )
    return inicio_utc, fim_utc_exclusivo
