"""Cálculo da Curva de Arranque da Qualidade (EAEW_0-3_CS_POR_00-51).

Módulo puro: sem tela e sem banco. As contas usam ``Decimal`` (nunca float),
de modo que o resultado é exato e só é arredondado na exibição, com o
arredondamento comercial do Excel (meio para cima).

Regras:
- valor inicial = FTQ do processo semelhante × A × B × C × D (fatores da nota 2);
- valor final = FTQ do processo semelhante × (1 − melhoria), com melhoria
  automática pela curva (35% curvas 1–3, 20% curvas 4–6, 10% curvas 7–8)
  ou informada manualmente;
- valor do dia n = inicial − k[curva][n] × (inicial − final), com os
  coeficientes k da folha EAEW_0-3_CS_POR_00-51-F01 (conferidos 180 de 180);
- FTQ (PPM) = defeitos (visual + elétrico + contenção) × 1 000 000 ÷ peças.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

UM = Decimal(1)
MILHAO = Decimal(1_000_000)

# Nota 2 do documento: (código, descrição, fator)
FATORES: dict[str, tuple[str, dict[str, tuple[str, Decimal]]]] = {
    "A": ("Trabalho incorporado no produto", {
        "A.1": ("Muito elevado (acima de 6,0 min/pc por lugar)", Decimal("2")),
        "A.2": ("Elevado (entre 2,5 e 6,0 min/pc por lugar)", Decimal("1.5")),
        "A.3": ("Médio (entre 1,2 e 2,5 min/pc por lugar)", Decimal("1.0")),
        "A.4": ("Baixo (abaixo de 1,2 min/pc por lugar)", Decimal("0.8")),
    }),
    "B": ("Experiência pessoal / equipe", {
        "B.1": ("Alta", Decimal("1")),
        "B.2": ("Média", Decimal("1.5")),
        "B.3": ("Baixa", Decimal("2")),
    }),
    "C": ("Alterações no processo / modificação do produto", {
        "C.1": ("Completa (diferença acima de 80%)", Decimal("2")),
        "C.2": ("Importante (entre 20% e 80%)", Decimal("1.5")),
        "C.3": ("Pouco significativa (velocidade até 20%)", Decimal("1.2")),
        "C.4": ("Mínima (menos tarefas, velocidade abaixo de 20%)", Decimal("1")),
    }),
    "D": ("Controle integrado do processo", {
        "D.1": ("Elevado (teste elétrico, solda ultrassônica, splice)", Decimal("0.8")),
        "D.2": ("Médio (anti-erro, ajudas visuais, quality gate)", Decimal("1")),
        "D.3": ("Baixo (sem controle integrado)", Decimal("1.2")),
    }),
}


def _k(*valores: str) -> tuple[Decimal, ...]:
    return tuple(Decimal(v) for v in valores)


# Folha F01, aba Dados, C13:J52 (um coeficiente por dia de produção).
COEFICIENTES: dict[int, tuple[Decimal, ...]] = {
    1: _k("0", "0.05", "0.1", "0.2", "0.3", "0.4", "0.45", "0.5", "0.55", "0.6",
          "0.64", "0.67", "0.7", "0.72", "0.74", "0.76", "0.77", "0.78", "0.79", "0.8",
          "0.81", "0.82", "0.83", "0.84", "0.85", "0.86", "0.87", "0.88", "0.89", "0.9",
          "0.91", "0.92", "0.93", "0.94", "0.95", "0.96", "0.97", "0.98", "0.99", "1"),
    2: _k("0", "0.1", "0.2", "0.3", "0.4", "0.45", "0.5", "0.55", "0.6", "0.64",
          "0.67", "0.7", "0.73", "0.75", "0.77", "0.79", "0.81", "0.83", "0.84", "0.85",
          "0.86", "0.87", "0.88", "0.89", "0.9", "0.91", "0.92", "0.93", "0.94", "0.95",
          "0.96", "0.97", "0.98", "0.99", "1"),
    3: _k("0", "0.1", "0.25", "0.35", "0.45", "0.5", "0.55", "0.6", "0.64", "0.67",
          "0.7", "0.73", "0.76", "0.78", "0.8", "0.82", "0.84", "0.86", "0.88", "0.9",
          "0.91", "0.92", "0.93", "0.94", "0.95", "0.96", "0.97", "0.98", "0.99", "1"),
    4: _k("0", "0.15", "0.3", "0.4", "0.5", "0.55", "0.6", "0.65", "0.7", "0.74",
          "0.77", "0.8", "0.83", "0.85", "0.87", "0.89", "0.91", "0.93", "0.94", "0.95",
          "0.96", "0.97", "0.98", "0.99", "1"),
    5: _k("0.05", "0.25", "0.4", "0.5", "0.6", "0.68", "0.75", "0.8", "0.83", "0.85",
          "0.87", "0.89", "0.91", "0.93", "0.95", "0.96", "0.97", "0.98", "0.99", "1"),
    6: _k("0.15", "0.4", "0.55", "0.65", "0.73", "0.79", "0.85", "0.89", "0.92", "0.94",
          "0.96", "0.97", "0.98", "0.99", "1"),
    7: _k("0.3", "0.5", "0.75", "0.85", "0.9", "0.94", "0.97", "0.98", "0.99", "1"),
    8: _k("0.5", "0.7", "0.85", "0.95", "1"),
}

DIAS_POR_CURVA = {curva: len(k) for curva, k in COEFICIENTES.items()}

# Nota 2, item F: melhoria esperada no fim da curva.
MELHORIA_PADRAO = {1: Decimal("0.35"), 2: Decimal("0.35"), 3: Decimal("0.35"),
                   4: Decimal("0.20"), 5: Decimal("0.20"), 6: Decimal("0.20"),
                   7: Decimal("0.10"), 8: Decimal("0.10")}


def decimal_exato(valor, nome: str = "valor") -> Decimal:
    """Converte para Decimal sem herdar o erro binário do float (0.1 → 0.1)."""
    if isinstance(valor, bool):
        raise ValueError(f"{nome} inválido.")
    if isinstance(valor, float):
        valor = repr(valor)
    if isinstance(valor, str):
        valor = valor.strip().replace(" ", "")
        if "," in valor and "." in valor:  # 50.000,5 ou 50,000.5: ambíguo, recusa
            raise ValueError(f"{nome}: use só a vírgula ou só o ponto como decimal.")
        valor = valor.replace(",", ".")
    try:
        numero = Decimal(valor)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{nome} inválido.") from None
    if not numero.is_finite():
        raise ValueError(f"{nome} inválido.")
    return numero


def arredondar(valor: Decimal, casas: int = 0) -> Decimal:
    """Arredondamento do Excel: meio para cima (2,5 → 3; −2,5 → −3)."""
    return valor.quantize(Decimal(1).scaleb(-casas), rounding=ROUND_HALF_UP)


def fator(codigo: str) -> Decimal:
    codigo = (codigo or "").strip().upper()
    grupo = FATORES.get(codigo[:1])
    if not grupo or codigo not in grupo[1]:
        raise ValueError(f"Condição de arranque desconhecida: {codigo or '—'}.")
    return grupo[1][codigo][1]


def validar_curva(curva) -> int:
    if isinstance(curva, bool) or not isinstance(curva, int) or curva not in COEFICIENTES:
        raise ValueError("Escolha uma curva de 1 a 8.")
    return curva


def curva_por_dias(dias: int) -> int:
    """Curva cujo número de dias de aprendizagem é o da curva da engenharia."""
    for curva, total in DIAS_POR_CURVA.items():
        if total == dias:
            return curva
    raise ValueError("Os dias de aprendizagem devem ser 40, 35, 30, 25, 20, 15, 10 ou 5.")


def valor_inicial(ftq_semelhante, a: str, b: str, c: str, d: str) -> Decimal:
    base = _ftq_semelhante(ftq_semelhante)
    for codigo, letra in ((a, "A"), (b, "B"), (c, "C"), (d, "D")):
        if not (codigo or "").strip().upper().startswith(letra):
            raise ValueError(f"Informe a condição {letra}.")
    return base * fator(a) * fator(b) * fator(c) * fator(d)


def melhoria(curva: int, manual=None) -> Decimal:
    """Fração de melhoria: automática pela curva ou manual (0 ≤ m < 1)."""
    curva = validar_curva(curva)
    if manual is None or manual == "":
        return MELHORIA_PADRAO[curva]
    valor = decimal_exato(manual, "Melhoria")
    if not Decimal(0) <= valor < UM:
        raise ValueError("A melhoria deve ficar entre 0% e 99,99%.")
    return valor


def valor_final(ftq_semelhante, curva: int, melhoria_manual=None) -> Decimal:
    return _ftq_semelhante(ftq_semelhante) * (UM - melhoria(curva, melhoria_manual))


def valores_da_curva(inicial, final, curva: int) -> list[Decimal]:
    """Valor teórico exato (PPM) de cada dia de produção da curva."""
    inicial = decimal_exato(inicial, "Valor inicial")
    final = decimal_exato(final, "Valor final")
    if inicial < 0 or final < 0:
        raise ValueError("Os valores da curva não podem ser negativos.")
    queda = inicial - final
    return [inicial - k * queda for k in COEFICIENTES[validar_curva(curva)]]


@dataclass(frozen=True)
class CurvaTeorica:
    curva: int
    ftq_semelhante: Decimal
    fator_total: Decimal
    melhoria: Decimal
    melhoria_manual: bool
    inicial: Decimal
    final: Decimal
    valores: tuple[Decimal, ...]

    @property
    def dias(self) -> int:
        return len(self.valores)

    def meta_do_dia(self, dia: int) -> Decimal:
        """Meta do n-ésimo dia de produção; depois do fim da curva, o valor final."""
        if isinstance(dia, bool) or not isinstance(dia, int) or dia < 1:
            raise ValueError("O dia de produção começa em 1.")
        return self.valores[dia - 1] if dia <= self.dias else self.final


def curva_teorica(ftq_semelhante, a: str, b: str, c: str, d: str, curva: int,
                  melhoria_manual=None) -> CurvaTeorica:
    curva = validar_curva(curva)
    base = _ftq_semelhante(ftq_semelhante)
    inicial = valor_inicial(base, a, b, c, d)
    taxa = melhoria(curva, melhoria_manual)
    final = base * (UM - taxa)
    return CurvaTeorica(
        curva=curva, ftq_semelhante=base, fator_total=inicial / base,
        melhoria=taxa, melhoria_manual=melhoria_manual not in (None, ""),
        inicial=inicial, final=final,
        valores=tuple(valores_da_curva(inicial, final, curva)))


def ftq_ppm(defeitos, pecas, casas: int = 2) -> Decimal | None:
    """FTQ em PPM, arredondado (meio para cima); ``None`` sem peças produzidas."""
    defeitos, pecas = decimal_exato(defeitos, "Defeitos"), decimal_exato(pecas, "Peças")
    if defeitos < 0 or pecas < 0 or defeitos != defeitos.to_integral_value() \
            or pecas != pecas.to_integral_value():
        raise ValueError("Defeitos e peças devem ser números inteiros, sem sinal.")
    if pecas == 0:
        return None
    with localcontext() as contexto:
        contexto.prec = 60  # bem além das casas exibidas: o arredondamento é o único corte
        return arredondar(defeitos * MILHAO / pecas, casas)


ATENDE = "ATENDE"
NAO_ATENDE = "NÃO ATENDE"
SEM_PRODUCAO = "SEM PRODUÇÃO"


def dia_produtivo(momento: datetime, virada: time) -> date:
    """Dia de produção de um horário: antes da virada (início do 1º turno)
    ainda é o dia anterior, porque o último turno cruza a meia-noite."""
    return (momento - timedelta(days=1)).date() if momento.time() < virada else momento.date()


@dataclass(frozen=True)
class DiaReal:
    data: date
    dia: int | None          # n-ésimo dia com produção; None quando não houve produção
    pecas: int
    defeitos: int
    ftq: Decimal | None      # PPM exato (sem arredondar); None sem produção
    meta: Decimal | None
    situacao: str


def curva_real(teorica: CurvaTeorica, inicio: date, pecas_por_dia: dict[date, int],
               defeitos_por_dia: dict[date, int]) -> list[DiaReal]:
    """FTQ real dia a dia contra a meta teórica.

    Só os dias com peças produzidas avançam a curva (dia 1, 2, …); um dia
    com defeitos e sem produção aparece como ``SEM PRODUÇÃO`` (alerta de
    lançamento faltando). Datas antes do início do projeto são ignoradas.
    A comparação é exata: defeitos × 10⁶ ≤ meta × peças."""
    datas = sorted(d for d in set(pecas_por_dia) | set(defeitos_por_dia) if d >= inicio)
    resultado, contador = [], 0
    for data in datas:
        pecas, defeitos = int(pecas_por_dia.get(data, 0)), int(defeitos_por_dia.get(data, 0))
        if pecas < 0 or defeitos < 0:
            raise ValueError("Peças e defeitos não podem ser negativos.")
        if pecas == 0:
            if defeitos:
                resultado.append(DiaReal(data, None, 0, defeitos, None, None, SEM_PRODUCAO))
            continue
        contador += 1
        meta = teorica.meta_do_dia(contador)
        with localcontext() as contexto:
            contexto.prec = 60
            ftq = Decimal(defeitos) * MILHAO / Decimal(pecas)
            atende = Decimal(defeitos) * MILHAO <= meta * Decimal(pecas)
        resultado.append(DiaReal(data, contador, pecas, defeitos, ftq, meta,
                                 ATENDE if atende else NAO_ATENDE))
    return resultado


@dataclass(frozen=True)
class LinhaPlano:
    data: date
    dia: int | None             # dia da curva; None quando o dia não produz
    planejado: Decimal | None   # produção planejada do turno (None = inválida no relatório)
    meta: Decimal | None        # PPM
    ftq_plan: Decimal | None    # defeitos permitidos no turno = meta × planejado ÷ 10⁶


def ftq_plan(teorica: CurvaTeorica, inicio: date, pecas_reais: dict[date, int],
             planejado: dict[date, Decimal | None],
             dias: dict[date, int | None] | None = None) -> list[LinhaPlano]:
    """FTQ Plan da curva da engenharia (coluna M): defeitos permitidos por dia
    e turno. Até a última data com produção real lançada, o dia da curva só
    avança nos dias que produziram (todos os turnos); depois, nos dias com
    produção planejada maior que zero. ``dias`` (de ``plano_diario``, com
    todos os turnos) fixa a numeração quando há mais de um turno."""
    if dias is not None:
        linhas = []
        for data in sorted(d for d in planejado if d >= inicio):
            plano, dia = planejado[data], dias.get(data)
            meta = teorica.meta_do_dia(dia) if dia else None
            with localcontext() as contexto:
                contexto.prec = 60
                valor = None if meta is None or plano is None else meta * plano / MILHAO
            linhas.append(LinhaPlano(data, dia, plano, meta, valor))
        return linhas
    reais = {d: p for d, p in pecas_reais.items() if d >= inicio}
    ultima_real = max(reais) if reais else None
    linhas, contador = [], 0
    for data in sorted(d for d in set(planejado) | set(reais) if d >= inicio):
        plano = planejado.get(data)
        if ultima_real is not None and data <= ultima_real:
            produz = reais.get(data, 0) > 0
        else:
            produz = plano is not None and plano > 0
        dia = None
        if produz:
            contador += 1
            dia = contador
        if data not in planejado:
            continue
        meta = teorica.meta_do_dia(dia) if dia else None
        valor = None
        if meta is not None and plano is not None:
            with localcontext() as contexto:
                contexto.prec = 60
                valor = meta * plano / MILHAO
        linhas.append(LinhaPlano(data, dia, plano, meta, valor))
    return linhas


PREVISTO = "PREVISTO"


@dataclass(frozen=True)
class DiaDefeitos:
    """Dia da curva em quantidade de defeitos (a visão da operação)."""
    data: date
    dia: int | None
    realizado: bool                       # já tem produção real lançada
    pecas_reais: int
    planejado: Decimal | None             # soma dos turnos (None se algum turno inválido)
    meta: Decimal | None                  # PPM do dia
    permitidos_turno: dict[str, Decimal | None]
    permitidos: Decimal | None            # soma dos turnos (exato)
    defeitos: int
    situacao: str                         # ATENDE, NÃO ATENDE, SEM PRODUÇÃO ou PREVISTO


def plano_diario(teorica: CurvaTeorica, inicio: date,
                 pecas_turno: dict[date, dict[str, int]],
                 planejado: dict[date, dict[str, Decimal | None]],
                 defeitos: dict[date, int]) -> list[DiaDefeitos]:
    """Defeitos permitidos por dia e turno = meta do dia (PPM) × peças ÷ 10⁶.

    Dias que já produziram usam as peças reais (mesmo critério do PPM:
    defeitos ≤ permitidos ⇔ FTQ ≤ meta); os demais usam a produção planejada.
    O dia da curva segue a mesma regra do FTQ Plan."""
    reais = {d: t for d, t in pecas_turno.items() if d >= inicio}
    ultima_real = max(reais) if reais else None
    datas = sorted(d for d in set(reais) | set(planejado) | set(defeitos) if d >= inicio)
    resultado, contador = [], 0
    for data in datas:
        turnos_reais = reais.get(data, {})
        total_real = sum(turnos_reais.values())
        plano = planejado.get(data, {})
        validos = sum((v for v in plano.values() if v is not None), Decimal(0))
        plano_total = (None if not plano or any(v is None for v in plano.values())
                       else validos)
        realizado = ultima_real is not None and data <= ultima_real
        # um turno com #REF! não impede o dia de contar se outro turno planeja produzir
        produz = total_real > 0 if realizado else validos > 0
        dia = None
        if produz:
            contador += 1
            dia = contador
        meta = teorica.meta_do_dia(dia) if dia else None
        base = ({t: Decimal(p) for t, p in turnos_reais.items()} if realizado
                else dict(plano))
        with localcontext() as contexto:
            contexto.prec = 60
            por_turno = {t: None if (meta is None or p is None) else meta * p / MILHAO
                         for t, p in sorted(base.items())}
            permitidos = (None if meta is None or not por_turno
                          or any(v is None for v in por_turno.values())
                          else sum(por_turno.values(), Decimal(0)))
        ocorridos = int(defeitos.get(data, 0))
        if realizado and dia is None:
            if not ocorridos:
                continue
            situacao = SEM_PRODUCAO
        elif not realizado:
            if dia is None and not ocorridos:
                continue
            # defeitos num dia ainda sem produção real lançada: falta o lançamento
            situacao = SEM_PRODUCAO if ocorridos else PREVISTO
        else:
            situacao = ATENDE if Decimal(ocorridos) <= permitidos else NAO_ATENDE
        resultado.append(DiaDefeitos(data, dia, realizado, total_real, plano_total, meta,
                                     por_turno, permitidos, ocorridos, situacao))
    return resultado


def _ftq_semelhante(valor) -> Decimal:
    numero = decimal_exato(valor, "FTQ do processo semelhante")
    if numero <= 0:
        raise ValueError("O FTQ do processo semelhante deve ser maior que zero.")
    return numero
