"""Análise de certificados de calibração em PDF: critérios, leitura e tela.

As regras de leitura e decisão vieram de app.py sem alteração; a tela é a aba
Certificados › Analisar PDF da Gestão de Calibração.
"""

from __future__ import annotations

from difflib import get_close_matches
import hashlib
import io
import logging
import math
import re
from typing import Any
import zipfile

from openpyxl.utils.exceptions import InvalidFileException
import pandas as pd
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from sqlalchemy.exc import SQLAlchemyError
import streamlit as st

from config.settings import (
    MAX_CERTIFICATE_BATCH_MB,
    MAX_CERTIFICATE_FILES,
    MAX_CERTIFICATE_FILE_MB,
    MAX_CERTIFICATE_PAGES,
    MAX_CERTIFICATE_TEXT_CHARS,
)
from core.certificate_rules import avaliar_correcao_com_incerteza
from core.pdf_batch import analisar_lote_certificados
from core.text_utils import chave_coluna
from core.ui_feedback import mensagem_erro_operacao
from database.calibration_store import salvar_analise_certificado

logger = logging.getLogger(__name__)

CRITERIOS_CALIBRACAO = (
    ("Aquecedor", 10, 10, -10, "± 10% do ponto medido"),
    ("Aquecedor arapuca", 10, 10, -10, "± 10% do ponto medido"),
    ("Aquecedor Toaster Oven", 10, 10, -10, "± 10% do ponto medido"),
    ("Balança", 1, 1, -1, "± 1% do ponto medido"),
    ("Balança Ambulatorial", 5, 5, -5, "± 5% do ponto medido"),
    ("Bip", "Visual/sonoro", "Visual/sonoro", None, "Visual/sonoro"),
    ("Bloco Padrão", 0.002, 0.002, -0.002, "± 0,002mm"),
    ("Cabine Audiométrica", 2, 2, -2, "± 2mm"),
    ("Calibrador de Dosímetro", 3, 3, -3, "± 3db"),
    ("Cálibre", 0.2, 0.2, -0.2, "± 0,2mm"),
    ("Controlador de temperatura", 5, 5, -5, "± 5% do ponto medido ou 5ºC"),
    ("Cronômetro", 10, 10, -10, "± 10s"),
    ("Decibelímetro", 5, 5, -5, "± 5% Ponto medido"),
    ("Dip Solder", 2, 2, -2, "± 2mm"),
    ("Dispositivo Estanqueidade", 10, 10, -10, "± 10% Ponto medido"),
    ("Dispositivo Medição", 0.01, 0.01, -0.01, "± 0,01mm"),
    ("Dispositivo Padrão", 0.1, 0.1, -0.1, "± 0,1mm"),
    ("Dosímetro", 3, 3, -3, "± 3db"),
    ("Durometro HRC", 10, 10, -10, "± 10% do ponto medido"),
    ("Escala Metálica", 1.5, 1.5, -1.5, "± 1,5mm"),
    ("Esfigmomanômetro", 5, 5, -5, "+/- 5mmHg"),
    ("Estufa", 5, 5, -5, "± 5°C"),
    ("Extensiômetro", 1, 1, -1, "± 1 mm"),
    ("Fonte Alta Tensão (Hi pot)", 10, 10, -10, "± 10% do ponto medido"),
    ("HYPOT", 20, 20, -20, "± 20% do ponto medido"),
    ("HYPOT III", 20, 20, -20, "± 20% do ponto medido"),
    ("leak master", 0.33, 0.33, None, "0,33Sccm e KPA 5% do ponto medido"),
    ("Lump Neck (Detector de Falha)", 5, 5, -5, "± 5% Do ponto medido"),
    ("Lupa de medição", 0.1, 0.1, -0.1, "± 0.1mm"),
    ("Luximetro", 5, 5, -5, "± 5% do ponto medido"),
    ("Manômetro", 0.5, 0.5, -0.5, "± 0,5bar,  0,51Kgf, 5% do ponto medido"),
    ("Manômetro (Padrão)", 5, 5, -5, "± 5% do ponto medido"),
    ("Máquina de Tração", 5, 5, -5, "± 5% ponto medido / < 50mm/min."),
    ("Máquina de Tração", 5, 5, -5, "± 5% Final de escala / < 50mm/min."),
    ("Massa Padrão", 1, 1, -1, "± 1% da massa"),
    ("Medidor de Diametro", 5, 5, -5, "± 5% Do ponto medido"),
    ("Medidor de Diametro", 5, 5, -5, "± 5% final de escala"),
    ("Medidor de Gás", 1, 1, -1, "± 1% do ponto medido"),
    ("Medidor de Vazão", 0.33, 0.33, None, "0,33Sccm e KPA 5% do ponto medido"),
    ("Megohmetro", 10, 10, 10, "± 10% do ponto medido"),
    ("Metrador", 5, 5, -5, "± 5% do ponto medido"),
    ("Micrômetro", 0.01, 0.01, -0.01, "± 0,01mm"),
    ("Micrômetro de Face", 0.01, 0.01, -0.01, "± 0,01mm"),
    ("Micrômetro Digital", 0.01, 0.01, -0.01, "± 0,01mm"),
    ("Microscópio", 0.02, 0.02, -0.02, "± 0,02mm"),
    ("Mufla", 10, 10, -10, "± 10°C"),
    ("Multimetro", 10, 10, -10, "± 10%  do ponto medido"),
    ("Ohmimetro", 10, 10, -10, "± 10% do ponto medido"),
    ("Paquímetro", 0.03, 0.03, -0.03, "± 0,03mm"),
    ("Parafusadeira", 10, 10, -10, "± 10 % do Ponto medido."),
    ("Phmetro", 0.15, 0.15, -0.15, "± 0,15pH"),
    ("Pipeta Graduada", 2, 2, -2, "± 2% do ponto medido"),
    ("Ponte Kelvin", 3, 3, -3, "± 3mΩ e 0,3ohms "),
    ("Projetor de Perfil", 0.005, 0.005, -0.005, "± 0,005mm / 0°30' / 5% de X e de Y"),
    ("Relógio comparador (medidor de altura)", 0.015, 0.015, -0.015, "± 0.015mm"),
    ("Revolver p/ Presilha", "Visual", "Visual", None, "Visual"),
    ("Spark Tester", 5, 5, -5, "± 5% do ponto medido"),
    ("Suporte Dinamometro", 1, 1, "<1", "< 1 seg."),
    ("Tensiômetro", 3, 3, -3, "± 3% do ponto medido"),
    ("Termohigrometro Digital", 5, 5, -5, "± 5ºC Do Ponto Medido"),
    ("Termômetro", 5, 5, -5, "± 5ºC Do Ponto Medido"),
    ("Termômetro de Imersão", 5, 5, -5, "± 5ºC Do Ponto Medido"),
    ("Termômetro de Imersão (Padrão)", 5, 5, -5, "± 5ºC Do Ponto Medido"),
    ("Termopar J", 5, 5, -5, "± 5ºC Do Ponto Medido"),
    ("Torquímetro", 10, 10, -10, "± 10% do ponto medido"),
    ("Trena Digital (Padrão)", 1, 1, -1, "± 1mm"),
    ("Trena Metálica", 1.5, 1.5, -1.5, "± 1,5mm"),
    ("Válvula de Segurança", 0.5, 0.5, -0.5, "± 0,5bar ou 0,51Kgf"),
    ("Dinamometro Ambulatorial", 5, 5, -5, "± 5% do ponto medido"),
)


def parece_criterio_nao_numerico(*valores):
    for valor in valores:
        if valor is None:
            continue
        texto = chave_coluna(valor)
        if any(tipo in texto for tipo in ("VISUAL", "SONOR", "AUDIT", "ACUST")):
            return True
        if re.search(r"\b(?:BIP|SOM)\b", texto):
            return True
    return False


def limite_ausente(valor):
    return (
        valor is None
        or (isinstance(valor, str) and not valor.strip())
        or (not isinstance(valor, str) and pd.isna(valor))
    )


def ler_criterios_calibracao():
    criterios = []
    avisos = []

    def limite_numerico(valor):
        if isinstance(valor, bool) or valor is None:
            return None
        if isinstance(valor, (int, float)):
            return float(valor) if math.isfinite(float(valor)) else None
        texto = str(valor).strip().replace(",", ".")
        try:
            numero = float(texto)
            return numero if math.isfinite(numero) else None
        except ValueError:
            return None

    def limite_comparador_valido(valor):
        if not isinstance(valor, str):
            return False
        return re.fullmatch(
            r"(?:<=|>=|<|>|≤|≥)\s*-?\d+(?:[.,]\d+)?",
            valor.strip(),
        ) is not None

    for numero_linha, registro in enumerate(CRITERIOS_CALIBRACAO, start=3):
        equipamento, criterio, limite_maximo, limite_minimo, observacoes = registro
        avaliacao_visual = parece_criterio_nao_numerico(
            criterio,
            limite_maximo,
            limite_minimo,
            observacoes,
        )
        if avaliacao_visual:
            avisos.append(
                f"Linha {numero_linha} — {equipamento}: critério visual/sonoro; "
                "sugiro avaliação do responsável."
            )
        elif limite_ausente(limite_maximo):
            avisos.append(
                f"Linha {numero_linha} — {equipamento}: máximo (C) não informado; "
                "não será presumido."
            )
        else:
            limites_textuais = [
                nome_limite
                for nome_limite, valor in [
                    ("máximo (C)", limite_maximo),
                    ("mínimo (D)", limite_minimo),
                ]
                if not limite_ausente(valor)
                and limite_numerico(valor) is None
                and not limite_comparador_valido(valor)
            ]
            if limites_textuais:
                avisos.append(
                    f"Linha {numero_linha} — {equipamento}: conteúdo não numérico "
                    f"em {' e '.join(limites_textuais)}; requer revisão."
                )
            else:
                maximo = limite_numerico(limite_maximo)
                minimo = limite_numerico(limite_minimo)
                if maximo is not None and minimo is not None and minimo > maximo:
                    avisos.append(
                        f"Linha {numero_linha} — {equipamento}: o mínimo excede o "
                        "máximo; confirme os limites antes de avaliar."
                    )
                elif maximo is not None and limite_ausente(limite_minimo):
                    avisos.append(
                        f"Linha {numero_linha} — {equipamento}: mínimo (D) não "
                        "informado; será considerado somente o máximo (C)."
                    )

        criterios.append(
            {
                "Linha no Excel": numero_linha,
                "Equipamento": equipamento,
                "Critério": criterio,
                "Máximo (C)": limite_maximo,
                "Mínimo (D)": limite_minimo,
                "Observações": observacoes,
                "Tipo de avaliação": (
                    "Visual/sonoro / revisão humana"
                    if avaliacao_visual
                    else "Limites / confirmar no PDF"
                ),
            }
        )

    return pd.DataFrame(criterios), avisos


def converter_numero_certificado(texto):
    valor = str(texto).strip().replace(" ", "")
    if "," in valor:
        valor = valor.replace(".", "").replace(",", ".")
    return float(valor)


def limite_numerico_criterio(valor):
    if valor is None or isinstance(valor, bool) or pd.isna(valor):
        return None
    if isinstance(valor, (int, float)):
        return float(valor) if math.isfinite(float(valor)) else None
    try:
        return converter_numero_certificado(valor)
    except ValueError:
        return None


def criterios_para_selecao_manual(criterios):
    opcoes = {}
    for _, criterio in criterios.iterrows():
        if criterio["Tipo de avaliação"] != "Limites / confirmar no PDF":
            continue
        maximo = limite_numerico_criterio(criterio["Máximo (C)"])
        minimo = limite_numerico_criterio(criterio["Mínimo (D)"])
        if maximo is None or (
            not limite_ausente(criterio["Mínimo (D)"]) and minimo is None
        ):
            continue
        if minimo is not None and minimo > maximo:
            continue
        linha = int(criterio["Linha no Excel"])
        minimo_texto = f"{minimo:g}" if minimo is not None else "não definido"
        rotulo = (
            f"{criterio['Equipamento']} — mín. {minimo_texto}, máx. {maximo:g} "
            f"(linha {linha})"
        )
        opcoes[rotulo] = linha
    return opcoes


UNIDADES_FATOR_BASE = {
    "%": ("percentual", 1.0),
    "m": ("comprimento", 1.0),
    "km": ("comprimento", 1000.0),
    "cm": ("comprimento", 0.01),
    "mm": ("comprimento", 0.001),
    "um": ("comprimento", 0.000001),
    "µm": ("comprimento", 0.000001),
    "μm": ("comprimento", 0.000001),
    "in": ("comprimento", 0.0254),
    "inch": ("comprimento", 0.0254),
    "inches": ("comprimento", 0.0254),
    "kg": ("massa", 1.0),
    "g": ("massa", 0.001),
    "mg": ("massa", 0.000001),
    "n": ("força", 1.0),
    "kn": ("força", 1000.0),
    "kgf": ("força", 9.80665),
    "s": ("tempo", 1.0),
    "ms": ("tempo", 0.001),
    "min": ("tempo", 60.0),
    "h": ("tempo", 3600.0),
    "pa": ("pressão", 1.0),
    "kpa": ("pressão", 1000.0),
    "mpa": ("pressão", 1_000_000.0),
    "bar": ("pressão", 100_000.0),
    "mmhg": ("pressão", 133.322387415),
    "db": ("nível sonoro", 1.0),
    "hz": ("frequência", 1.0),
    "khz": ("frequência", 1000.0),
    "mhz": ("frequência", 1_000_000.0),
}

PADRAO_UNIDADE = re.compile(
    r"(?<![^\W\d_])(?<!_)"
    r"(%|inches|inch|mmhg|kgf|µm|μm|um|km|cm|mm|m|kg|mg|g|kn|n|"
    r"mpa|kpa|pa|bar|db|khz|mhz|hz|ms|min|h|s|°c|ºc|°f|ºf|rpm|"
    r"mω|ω|ohms?)"
    r"(?![^\W\d_])(?!_)",
    re.IGNORECASE,
)


def normalizar_unidade(unidade):
    valor = str(unidade or "").strip().casefold().replace("º", "°")
    if valor in {"μm"}:
        return "µm"
    if valor in {"ohm", "ohms", "ω"}:
        return "ω"
    if valor == "mω":
        return "mω"
    return valor


def converter_unidade_valor(valor, unidade_origem, unidade_destino):
    origem = normalizar_unidade(unidade_origem)
    destino = normalizar_unidade(unidade_destino)
    if not origem or not destino:
        return None
    if origem == destino:
        return valor
    fator_origem = UNIDADES_FATOR_BASE.get(origem)
    fator_destino = UNIDADES_FATOR_BASE.get(destino)
    if (
        fator_origem is None
        or fator_destino is None
        or fator_origem[0] != fator_destino[0]
    ):
        return None
    return valor * fator_origem[1] / fator_destino[1]


def extrair_unidade(texto):
    if texto is None:
        return ""
    correspondencia = PADRAO_UNIDADE.search(str(texto))
    return (
        normalizar_unidade(correspondencia.group(1))
        if correspondencia
        else ""
    )


def extrair_unidade_resultados(texto):
    inicio = re.search(
        r"(?im)^\s*(?:Resultados|Results)(?:\s*\([^)]*\))?\s*$",
        texto,
    )
    if inicio is None:
        return ""
    secao = texto[inicio.start() : inicio.start() + 5000]
    unidade_resultados = re.search(
        r"(?im)^\s*(?:Resultados|Results)\s*\(\s*([^()\r\n]+)\s*\)\s*$",
        texto,
    )
    if unidade_resultados:
        return extrair_unidade(unidade_resultados.group(1))
    return extrair_unidade(secao)


def extrair_valores_numericos_linha(linha):
    valores = []
    for token in linha.split():
        if token in {"-", "–", "—"}:
            continue
        try:
            valores.append(converter_numero_certificado(token))
        except ValueError:
            continue
    return valores


def parsear_linha_medicao_certificado(linha, contexto=""):
    valores = linha.split()
    valores_numericos = extrair_valores_numericos_linha(linha)
    cabecalho = chave_coluna(contexto)

    if (
        "VALOR MEDIDO NO CENTRO" in cabecalho
        and "DESVIO" in cabecalho
        and len(valores_numericos) == 6
    ):
        nominal, medido, _, fator_k, incerteza_um, veff = valores_numericos
        unidade_medicao = extrair_unidade(contexto)
        unidade_incerteza = extrair_unidade(
            re.search(r"(?is)\bU\s*\(([^)]+)\)", contexto).group(1)
            if re.search(r"(?is)\bU\s*\(([^)]+)\)", contexto)
            else unidade_medicao
        )
        correcao = medido - nominal
        incerteza = converter_unidade_valor(
            incerteza_um,
            unidade_incerteza,
            unidade_medicao,
        )
        if incerteza is None:
            return None
        return {
            "Valor indicado": medido,
            "Valor de referência": nominal,
            "Correção": correcao,
            "Fator k": fator_k,
            "Incerteza": incerteza,
            "Veff": veff,
            "Unidade da correção": unidade_medicao,
            "Unidade da incerteza": unidade_medicao,
        }

    if (
        "ERRO RELATIVO DE REPETITIVIDADE" in cabecalho
        and "VALOR DA REFERENCIA" in cabecalho
        and len(valores_numericos) in {10, 11}
    ):
        valor_indicado = valores_numericos[1]
        valor_referencia = valores_numericos[3]
        correcao = valor_referencia - valor_indicado
        fator_k = valores_numericos[-2]
        incerteza = valores_numericos[-3]
        unidade = extrair_unidade(contexto)
        return {
            "Valor indicado": valor_indicado,
            "Valor de referência": valor_referencia,
            "Correção": correcao,
            "Fator k": fator_k,
            "Incerteza": incerteza,
            "Veff": float("inf"),
            "Unidade da correção": unidade,
            "Unidade da incerteza": unidade,
        }

    if (
        "VALOR INDICADO APOS AJUSTE" in cabecalho
        and "CORRECAO" in cabecalho
        and len(valores_numericos) in {7, 8}
    ):
        deslocamento = 1 if len(valores_numericos) == 8 else 0
        unidade = extrair_unidade(contexto)
        return {
            "Valor indicado": valores_numericos[deslocamento + 2],
            "Valor de referência": valores_numericos[deslocamento],
            "Correção": valores_numericos[deslocamento + 3],
            "Fator k": valores_numericos[deslocamento + 4],
            "Incerteza": valores_numericos[deslocamento + 5],
            "Veff": valores_numericos[deslocamento + 6],
            "Unidade da correção": unidade,
            "Unidade da incerteza": unidade,
        }

    if (
        "ERRO RELATIVO DE INDICACAO" in cabecalho
        and "VALOR REFERENCIA" in cabecalho
        and "S I" in cabecalho
        and len(valores_numericos) in {6, 7}
    ):
        unidade = extrair_unidade(contexto)
        return {
            "Valor indicado": valores_numericos[2],
            "Valor de referência": valores_numericos[1],
            "Correção": valores_numericos[1] - valores_numericos[2],
            "Fator k": valores_numericos[5],
            "Incerteza": valores_numericos[4],
            "Veff": (
                valores_numericos[6]
                if len(valores_numericos) == 7
                else float("inf")
            ),
            "Unidade da correção": unidade,
            "Unidade da incerteza": unidade,
        }

    if (
        "INSTRUMENTO CORRECAO" in cabecalho
        and len(valores) == 6
        and valores[1].casefold() in {"s", "min", "h"}
        and len(valores_numericos) == 5
    ):
        unidade = extrair_unidade(contexto) or valores[1].casefold()
        escalas_tempo = {"s": 1.0, "min": 60.0, "h": 3600.0}
        referencia = valores_numericos[0] * escalas_tempo[valores[1].casefold()]
        if unidade != "s":
            referencia = valores_numericos[0]
        return {
            "Valor indicado": referencia,
            "Valor de referência": referencia,
            "Correção": valores_numericos[1],
            "Fator k": valores_numericos[2],
            "Incerteza": valores_numericos[3],
            "Veff": valores_numericos[4],
            "Unidade da correção": unidade,
            "Unidade da incerteza": unidade,
        }

    valores_sem_separadores = [
        token for token in valores if token not in {"-", "–", "—"}
    ]
    if len(valores_sem_separadores) != 6 or len(valores_numericos) != 5:
        return None
    try:
        numeros = [converter_numero_certificado(valor) for valor in valores_sem_separadores[:5]]
        veff_token = valores_sem_separadores[5]
        veff = (
            float("inf")
            if chave_coluna(veff_token) in {"INFINITO", "INF"} or veff_token == "∞"
            else converter_numero_certificado(veff_token)
        )
    except ValueError:
        return None
    unidade = extrair_unidade(contexto)
    return {
        "Valor indicado": numeros[0],
        "Valor de referência": numeros[1],
        "Correção": numeros[2],
        "Fator k": numeros[3],
        "Incerteza": numeros[4],
        "Veff": veff,
        "Unidade da correção": unidade,
        "Unidade da incerteza": unidade,
    }


def localizar_criterio_certificado(equipamento, tipo, criterios):
    equipamento_normalizado = chave_coluna(equipamento)
    nomes_criterios = criterios["Equipamento"].fillna("").astype(str)
    indices_exatos = [
        indice
        for indice, nome in nomes_criterios.items()
        if chave_coluna(nome) == equipamento_normalizado
    ]
    if len(indices_exatos) == 1:
        return criterios.loc[indices_exatos[0]], "nome exato"
    if len(indices_exatos) > 1:
        return None, "há mais de um critério com o mesmo nome"

    qualificadores_genericos = {
        "ANALOGICA",
        "ANALOGICO",
        "DIGITAL",
        "ELETRONICA",
        "ELETRONICO",
        "MECANICA",
        "MECANICO",
        "PADRAO",
    }
    indices_candidatos = [
        indice
        for indice, nome in nomes_criterios.items()
        if (
            equipamento_normalizado in chave_coluna(nome)
            or (
                chave_coluna(nome) in equipamento_normalizado
                and set(equipamento_normalizado.split())
                - set(chave_coluna(nome).split())
                <= qualificadores_genericos
            )
        )
    ]
    tipo_normalizado = chave_coluna(tipo)
    if "ANAL" in tipo_normalizado:
        indices_candidatos = [
            indice
            for indice in indices_candidatos
            if "DIGITAL" not in chave_coluna(nomes_criterios.loc[indice])
        ]
    elif "DIGITAL" in tipo_normalizado:
        indices_candidatos = [
            indice
            for indice in indices_candidatos
            if "DIGITAL" in chave_coluna(nomes_criterios.loc[indice])
        ]

    if len(indices_candidatos) == 1:
        return criterios.loc[indices_candidatos[0]], (
            f"objeto '{equipamento}' associado pelo tipo '{tipo}'"
        )
    if indices_candidatos:
        alternativas = ", ".join(
            str(nomes_criterios.loc[indice]) for indice in indices_candidatos
        )
        return None, f"associação ambígua entre: {alternativas}"

    alternativas = get_close_matches(
        equipamento_normalizado,
        [chave_coluna(nome) for nome in nomes_criterios if nome.strip()],
        n=3,
        cutoff=0.45,
    )
    if alternativas:
        nomes_sugeridos = [
            str(nome)
            for nome in nomes_criterios
            if chave_coluna(nome) in alternativas
        ]
        return None, "possíveis critérios: " + ", ".join(nomes_sugeridos)
    return None, "equipamento não encontrado na lista de critérios"


def analisar_certificado_pdf(arquivo, criterios, linha_criterio_manual=None):
    nome_arquivo = str(arquivo.name or "PDF sem nome")
    conteudo = arquivo.getvalue()
    if len(conteudo) > MAX_CERTIFICATE_FILE_MB * 1024 * 1024:
        return {
            "Arquivo": nome_arquivo,
            "Resultado": "Não analisado — arquivo excede o limite individual",
            "Equipamento": "",
            "Tipo": "",
            "Faixa nominal": "",
            "Unidade": "",
            "Critério aplicado": "",
            "Identificação": "",
            "Certificado": "",
            "Medições extraídas": 0,
            "Detalhe": f"Limite individual: {MAX_CERTIFICATE_FILE_MB} MB.",
        }, pd.DataFrame()

    try:
        pdf = PdfReader(io.BytesIO(conteudo), strict=True)
        if pdf.is_encrypted:
            return {
                "Arquivo": nome_arquivo,
                "Resultado": "Não analisado — PDF protegido por senha",
                "Equipamento": "",
                "Tipo": "",
                "Faixa nominal": "",
                "Unidade": "",
                "Critério aplicado": "",
                "Identificação": "",
                "Certificado": "",
                "Medições extraídas": 0,
                "Detalhe": "Remova a proteção ou envie uma cópia autorizada sem senha.",
            }, pd.DataFrame()
        if len(pdf.pages) > MAX_CERTIFICATE_PAGES:
            return {
                "Arquivo": nome_arquivo,
                "Resultado": "Não analisado — PDF excede o limite de páginas",
                "Equipamento": "",
                "Tipo": "",
                "Faixa nominal": "",
                "Unidade": "",
                "Critério aplicado": "",
                "Identificação": "",
                "Certificado": "",
                "Medições extraídas": 0,
                "Detalhe": f"Limite: {MAX_CERTIFICATE_PAGES} páginas por arquivo.",
            }, pd.DataFrame()

        paginas = []
        total_caracteres = 0
        for pagina in pdf.pages:
            texto_pagina = pagina.extract_text() or ""
            total_caracteres += len(texto_pagina)
            if total_caracteres > MAX_CERTIFICATE_TEXT_CHARS:
                return {
                    "Arquivo": nome_arquivo,
                    "Resultado": "Não analisado — extração excedeu o limite de texto",
                    "Equipamento": "",
                    "Tipo": "",
                    "Faixa nominal": "",
                    "Unidade": "",
                    "Critério aplicado": "",
                    "Identificação": "",
                    "Certificado": "",
                    "Medições extraídas": 0,
                    "Detalhe": (
                        f"Limite: {MAX_CERTIFICATE_TEXT_CHARS:,} caracteres extraídos."
                    ),
                }, pd.DataFrame()
            paginas.append(texto_pagina)
    except (PdfReadError, ValueError, OSError, NotImplementedError):
        return {
            "Arquivo": nome_arquivo,
            "Resultado": "Não analisado — falha na leitura do PDF",
            "Equipamento": "",
            "Tipo": "",
            "Faixa nominal": "",
            "Unidade": "",
            "Critério aplicado": "",
            "Identificação": "",
            "Certificado": "",
            "Medições extraídas": 0,
            "Detalhe": (
                "O PDF é inválido, está corrompido ou usa um formato que não "
                "pôde ser lido. Exporte uma nova cópia e tente novamente."
            ),
        }, pd.DataFrame()

    texto = "\n".join(paginas)
    if not texto.strip():
        return {
            "Arquivo": nome_arquivo,
            "Resultado": "Revisão necessária — não foi possível extrair texto",
            "Equipamento": "",
            "Tipo": "",
            "Faixa nominal": "",
            "Unidade": "",
            "Critério aplicado": "",
            "Identificação": "",
            "Certificado": "",
            "Medições extraídas": 0,
            "Detalhe": "O PDF pode ser digitalizado como imagem; OCR não está habilitado.",
        }, pd.DataFrame()

    padroes_campos = {
        "Equipamento": (
            r"(?im)^\s*Objeto\s+da\s+calibra[^\r\n:]{0,12}:\s*(.+?)"
            r"(?=\s+(?:Protocolo|Faixa\s+nominal|Valor\s+nominal)\s*:|$)"
        ),
        "Tipo": r"(?i)\bTipo\s*:\s*([^\s\r\n]+)",
        "Faixa nominal": (
            r"(?i)\bFaixa\s+nominal\s*:\s*([^\s\r\n]+"
            r"(?:\s+(?!Protocolo\b)[^\s\r\n]+)?)"
        ),
        "Identificação": r"(?im)^\s*Identifica[^\r\n:]{0,12}:\s*([A-Z]\s*\d[\d./_-]*|[A-Z0-9][A-Z0-9./_-]*)",
        "Certificado": r"(?im)^\s*N[^\d\r\n]{0,5}(\d{4,}-\d+)\s*$",
    }
    campos = {}
    for nome, padrao in padroes_campos.items():
        correspondencia = re.search(padrao, texto)
        campos[nome] = correspondencia.group(1).strip() if correspondencia else ""
    if not campos["Equipamento"]:
        correspondencia = re.search(
            r"(?im)^\s*:\s*(Cron[oô]metro(?:\s+Digital)?)\s*$",
            texto,
        )
        campos["Equipamento"] = (
            correspondencia.group(1).strip() if correspondencia else ""
        )
    campos["Identificação"] = re.sub(r"\s+", "", campos["Identificação"])
    campos["Unidade"] = extrair_unidade_resultados(texto)
    linhas_medicao = []
    inicio_resultados = re.search(
        r"(?im)^\s*(?:Resultados|Results)(?:\s*\([^)]*\))?\s*$",
        texto,
    )
    if inicio_resultados:
        fim_resultados = re.search(
            r"(?im)^\s*(?:"
            r"Resultados\s+finais|"
            r"Last\s+results|"
            r"Valores\s+m.{0,5}ximos\s+obtidos|"
            r"Corre[cç][aã]o\s+m.{0,5}xima\s+na\s+faixa\s+calibrada|"
            r"An.{0,4}lise\s+dos?\s+resultados?|"
            r"Erro\s+relativo\s+de\s+zero|"
            r"Classifica[cç][aã]o\s+conforme\s+norma|"
            r"Item\s+Corre[cç][aã]o\s*\+\s*U|"
            r"P.{0,3}gina\s+\d+\s+de\s+\d+"
            r")\b",
            texto[inicio_resultados.end() :],
        )
        fim_posicao = (
            inicio_resultados.end() + fim_resultados.start()
            if fim_resultados
            else len(texto)
        )
        secao_resultados = texto[inicio_resultados.end() : fim_posicao]
        contexto_medicao = (
            f"Resultados ({campos['Unidade']})\n"
            if campos["Unidade"]
            else ""
        ) + secao_resultados
        for linha in secao_resultados.splitlines():
            medicao = parsear_linha_medicao_certificado(
                linha,
                contexto_medicao,
            )
            if medicao is not None:
                linhas_medicao.append(medicao)
    if not campos["Unidade"] and linhas_medicao:
        campos["Unidade"] = linhas_medicao[0]["Unidade da correção"]

    detalhe = []
    resultado = "Revisão necessária — aprovação/reprovação ainda não determinada"
    criterio_aplicado = ""
    if not campos["Equipamento"]:
        detalhe.append("não foi possível identificar o equipamento no certificado")
    else:
        criterio, forma_associacao = localizar_criterio_certificado(
            campos["Equipamento"],
            campos["Tipo"],
            criterios,
        )
        if criterio is None and linha_criterio_manual is not None:
            selecoes_validas = criterios_para_selecao_manual(criterios)
            if linha_criterio_manual in selecoes_validas.values():
                criterio = criterios.loc[
                    criterios["Linha no Excel"] == linha_criterio_manual
                ].iloc[0]
                forma_associacao = (
                    f"selecionado manualmente pelo avaliador "
                    f"(associação automática: {forma_associacao})"
                )
        if criterio is not None:
            criterio_aplicado = str(criterio["Equipamento"])
            detalhe.append(
                f"critério '{criterio_aplicado}' associado por {forma_associacao}"
            )
            if criterio["Tipo de avaliação"] == "Visual/sonoro / revisão humana":
                resultado = "Revisão humana — critério visual/sonoro"
                detalhe.append(
                    "Critério visual/sonoro; sugiro avaliação do responsável."
                )
            elif criterio["Tipo de avaliação"] != "Limites / confirmar no PDF":
                detalhe.append(
                    "o critério contém fórmula sem valor calculado; requer revisão "
                    "antes da avaliação numérica"
                )
            elif not linhas_medicao:
                detalhe.append(
                    "não há medições numéricas suficientes para aplicar o critério"
                )
            elif not campos["Unidade"]:
                resultado = "Revisão necessária — unidade ausente"
                detalhe.append(
                    "unidade de medição não foi localizada nos resultados do PDF"
                )
            else:
                observacoes_criterio = str(criterio["Observações"] or "")
                observacoes_normalizadas = chave_coluna(observacoes_criterio)
                unidades_observacao = [
                    normalizar_unidade(unidade)
                    for unidade in PADRAO_UNIDADE.findall(observacoes_criterio)
                ]
                percentual = re.search(
                    r"(\d+(?:[.,]\d+)?)\s*%",
                    observacoes_criterio,
                )
                percentual_valor = (
                    float(percentual.group(1).replace(",", "."))
                    if percentual
                    else None
                )
                usar_percentual = (
                    percentual is not None
                    and (
                        "PONTO MEDIDO" in observacoes_normalizadas
                        or "DA MASSA" in observacoes_normalizadas
                        or "FINAL DE ESCALA" in observacoes_normalizadas
                    )
                )
                limite_maximo_criterio = limite_numerico_criterio(
                    criterio["Máximo (C)"]
                )
                limite_minimo_criterio = limite_numerico_criterio(
                    criterio["Mínimo (D)"]
                )
                limites_percentuais_coerentes = (
                    not usar_percentual
                    or (
                        percentual_valor is not None
                        and limite_maximo_criterio is not None
                        and math.isclose(
                            abs(limite_maximo_criterio),
                            percentual_valor,
                        )
                        and (
                            limite_ausente(criterio["Mínimo (D)"])
                            or (
                                limite_minimo_criterio is not None
                                and math.isclose(
                                    abs(limite_minimo_criterio),
                                    percentual_valor,
                                )
                            )
                        )
                    )
                )
                percentual_composto = (
                    percentual is not None
                    and " OU " in f" {observacoes_normalizadas} "
                    and any(unidade not in {"%"} for unidade in unidades_observacao)
                )
                if percentual_composto:
                    resultado = "Revisão necessária — critério percentual composto"
                    detalhe.append(
                        "a observação do critério combina percentual e outro limite; "
                        "a regra precisa ser confirmada pelo responsável"
                    )
                elif usar_percentual and not limites_percentuais_coerentes:
                    resultado = "Revisão necessária — percentuais divergentes"
                    detalhe.append(
                        "o percentual da observação não coincide com os limites "
                        "numéricos do critério"
                    )
                elif percentual is not None and not usar_percentual:
                    detalhe.append(
                        "base da tolerância percentual não está definida para cálculo "
                        "automático"
                    )
                elif not usar_percentual and not extrair_unidade(
                    observacoes_criterio
                ):
                    resultado = "Revisão necessária — unidade ausente no critério"
                    detalhe.append(
                        "a unidade do critério não foi identificada"
                    )
                elif (
                    not usar_percentual
                    and converter_unidade_valor(
                        1.0,
                        campos["Unidade"],
                        extrair_unidade(observacoes_criterio),
                    )
                    is None
                ):
                    resultado = "Revisão necessária — unidades incompatíveis"
                    detalhe.append(
                        f"unidade do PDF ({campos['Unidade']}) "
                        "não é compatível com a unidade do critério "
                        f"({extrair_unidade(observacoes_criterio)})"
                    )
                else:
                    limite_maximo = limite_numerico_criterio(criterio["Máximo (C)"])
                    limite_minimo = limite_numerico_criterio(criterio["Mínimo (D)"])
                    minimo_nao_definido = limite_ausente(criterio["Mínimo (D)"])
                    if limite_maximo is None or (
                        not minimo_nao_definido and limite_minimo is None
                    ):
                        detalhe.append(
                            "um limite obrigatório não está definido numericamente; "
                            "avaliação automática interrompida para revisão"
                        )
                    else:
                        usar_limite_minimo = not minimo_nao_definido
                        fora_dos_limites = []
                        valores_nao_finitos = []
                        unidade_incompativel = []
                        referencia_indisponivel = []
                        unidade_destino = (
                            campos["Unidade"]
                            if usar_percentual
                            else extrair_unidade(observacoes_criterio)
                        )
                        faixa_escala = None
                        unidade_faixa = extrair_unidade(campos["Faixa nominal"])
                        if usar_percentual and "FINAL DE ESCALA" in observacoes_normalizadas:
                            faixa_match = re.search(
                                r"[-+]?\d+(?:[.,]\d+)?",
                                campos["Faixa nominal"],
                            )
                            if faixa_match and unidade_faixa:
                                faixa_escala = converter_numero_certificado(
                                    faixa_match.group(0)
                                )
                                faixa_escala = converter_unidade_valor(
                                    faixa_escala,
                                    unidade_faixa,
                                    unidade_destino,
                                )
                        for medicao in linhas_medicao:
                            unidade_correcao = (
                                medicao["Unidade da correção"] or campos["Unidade"]
                            )
                            unidade_incerteza = (
                                medicao["Unidade da incerteza"] or campos["Unidade"]
                            )
                            correcao = converter_unidade_valor(
                                medicao["Correção"],
                                unidade_correcao,
                                unidade_destino,
                            )
                            incerteza = converter_unidade_valor(
                                medicao["Incerteza"],
                                unidade_incerteza,
                                unidade_destino,
                            )
                            if correcao is None or incerteza is None:
                                medicao["Avaliação"] = "Revisão necessária"
                                unidade_incompativel.append(medicao["Correção"])
                                continue
                            if (
                                not math.isfinite(correcao)
                                or not math.isfinite(incerteza)
                                or incerteza < 0
                            ):
                                medicao["Avaliação"] = "Revisão necessária"
                                valores_nao_finitos.append(correcao)
                                continue

                            if usar_percentual:
                                if "FINAL DE ESCALA" in observacoes_normalizadas:
                                    referencia = faixa_escala
                                else:
                                    referencia_bruta = medicao.get(
                                        "Valor de referência"
                                    )
                                    if referencia_bruta is None:
                                        referencia_bruta = medicao.get("Valor indicado")
                                    referencia = (
                                        converter_unidade_valor(
                                            abs(referencia_bruta),
                                            unidade_correcao,
                                            unidade_destino,
                                        )
                                        if referencia_bruta is not None
                                        else None
                                    )
                                if referencia is None or not math.isfinite(referencia):
                                    medicao["Avaliação"] = "Revisão necessária"
                                    referencia_indisponivel.append(correcao)
                                    continue
                                fator_percentual = percentual_valor / 100
                                maximo_medicao = fator_percentual * referencia
                                minimo_medicao = (
                                    limite_minimo / 100 * referencia
                                    if usar_limite_minimo
                                    else None
                                )
                            else:
                                maximo_medicao = converter_unidade_valor(
                                    limite_maximo,
                                    unidade_destino,
                                    campos["Unidade"],
                                )
                                minimo_medicao = (
                                    converter_unidade_valor(
                                        limite_minimo,
                                        unidade_destino,
                                        campos["Unidade"],
                                    )
                                    if usar_limite_minimo
                                    else None
                                )
                                if maximo_medicao is None or (
                                    usar_limite_minimo and minimo_medicao is None
                                ):
                                    medicao["Avaliação"] = "Revisão necessária"
                                    unidade_incompativel.append(correcao)
                                    continue

                            aprovada = avaliar_correcao_com_incerteza(
                                correcao,
                                incerteza,
                                minimo_medicao,
                                maximo_medicao,
                                usar_limite_minimo,
                            )
                            if aprovada is None:
                                medicao["Avaliação"] = "Revisão necessária"
                                valores_nao_finitos.append(correcao)
                                continue
                            limite_inferior_com_incerteza = correcao - incerteza
                            limite_superior_com_incerteza = correcao + incerteza
                            medicao["Correção"] = correcao
                            medicao["Incerteza"] = incerteza
                            medicao["Correção - U"] = limite_inferior_com_incerteza
                            medicao["Correção + U"] = limite_superior_com_incerteza
                            medicao["Limite mínimo"] = (
                                minimo_medicao if usar_limite_minimo else None
                            )
                            medicao["Limite máximo"] = maximo_medicao
                            medicao["Avaliação"] = (
                                "Aprovada" if aprovada else "Reprovada"
                            )
                            if not aprovada:
                                fora_dos_limites.append(
                                    (
                                        (
                                            usar_limite_minimo
                                            and correcao < minimo_medicao
                                        )
                                        or correcao > maximo_medicao,
                                        correcao,
                                    )
                                )
                        if fora_dos_limites:
                            correcoes_fora = sum(
                                correcao_fora for correcao_fora, _ in fora_dos_limites
                            )
                            resultado = "Reprovado — Correção ± U fora dos limites"
                            detalhe.append(
                                f"{len(fora_dos_limites)} medição(ões) não atendem "
                                "aos limites após considerar U"
                            )
                            if correcoes_fora:
                                detalhe.append(
                                    f"{correcoes_fora} correção(ões) centrais já estão "
                                    "fora dos limites"
                                )
                        elif unidade_incompativel:
                            resultado = "Revisão necessária — unidades incompatíveis"
                            detalhe.append(
                                f"não foi possível converter a unidade de "
                                f"{len(unidade_incompativel)} medição(ões)"
                            )
                        elif referencia_indisponivel:
                            resultado = "Revisão necessária — referência percentual ausente"
                            detalhe.append(
                                f"não foi possível determinar a base percentual de "
                                f"{len(referencia_indisponivel)} medição(ões)"
                            )
                        elif valores_nao_finitos:
                            resultado = "Revisão necessária — valores numéricos inválidos"
                            detalhe.append(
                                f"{len(valores_nao_finitos)} medição(ões) contêm "
                                "valores não finitos ou incerteza negativa"
                            )
                        elif usar_limite_minimo:
                            resultado = "Aprovado — Correção ± U dentro dos limites"
                            detalhe.append(
                                "todas as faixas Correção ± U estão dentro dos limites"
                            )
                        else:
                            resultado = "Aprovado — Correção + U abaixo do máximo"
                            detalhe.append(
                                "todas as faixas Correção + U estão até o máximo; "
                                "mínimo não definido"
                            )
                        if usar_percentual:
                            base_percentual = (
                                "final de escala"
                                if "FINAL DE ESCALA" in observacoes_normalizadas
                                else "valor de referência"
                            )
                            detalhe.append(
                                f"tolerância percentual calculada sobre {base_percentual}"
                            )
                        else:
                            detalhe.append(
                                "limites e medições convertidos para a unidade "
                                f"{unidade_destino}"
                            )
        else:
            detalhe.append(forma_associacao)

    if not campos["Identificação"]:
        detalhe.append("identificação do instrumento não foi localizada")
    if not campos["Certificado"]:
        detalhe.append("número do certificado não foi localizado")
    if not linhas_medicao:
        detalhe.append(
            "nenhuma linha de medição compatível foi extraída; conferir manualmente"
        )
    return {
        "Arquivo": nome_arquivo,
        "Resultado": resultado,
        "Equipamento": campos["Equipamento"],
        "Tipo": campos["Tipo"],
        "Faixa nominal": campos["Faixa nominal"],
        "Unidade": campos["Unidade"],
        "Critério aplicado": criterio_aplicado,
        "Identificação": campos["Identificação"],
        "Certificado": campos["Certificado"],
        "Medições extraídas": len(linhas_medicao),
        "Detalhe": "; ".join(detalhe),
    }, pd.DataFrame(linhas_medicao)


# ---------------------------------------------------------------------------
# Tela
# ---------------------------------------------------------------------------

_ERROS_CRITERIOS = (ValueError, KeyError, TypeError, OSError, InvalidFileException,
                    zipfile.BadZipFile)
TOTAL_CRITERIOS_REFERENCIA = 69


def _carregar_criterios() -> tuple[pd.DataFrame, list[str]] | None:
    try:
        return ler_criterios_calibracao()
    except _ERROS_CRITERIOS as erro:
        st.error(mensagem_erro_operacao(
            "Erro ao carregar os critérios internos de calibração", erro))
        return None


def render_criterios() -> None:
    carregados = _carregar_criterios()
    if carregados is None:
        return
    criterios, avisos = carregados
    st.caption(f"{len(criterios)} equipamento(s) com critério interno de aceitação.")
    if len(criterios) != TOTAL_CRITERIOS_REFERENCIA:
        st.warning(f"A lista contém {len(criterios)} equipamentos; o total de referência "
                   f"informado é {TOTAL_CRITERIOS_REFERENCIA}.", icon=":material/warning:")
    if avisos:
        st.warning(f"{len(avisos)} critério(s) precisam de atenção.", icon=":material/warning:")
        with st.expander("Ver critérios que exigem atenção"):
            for aviso in avisos:
                st.write(f"- {aviso}")
    # Há limites numéricos e textuais ("Visual/sonoro") na mesma coluna: exibe como texto.
    exibicao = criterios.astype(object).where(criterios.notna(), "").astype(str)
    st.dataframe(exibicao, hide_index=True, width="stretch")


def _assinatura_lote(arquivos, criterios: pd.DataFrame) -> str:
    assinatura = hashlib.sha256()
    for arquivo in arquivos:
        conteudo = arquivo.getvalue()
        assinatura.update(arquivo.name.encode("utf-8"))
        assinatura.update(len(conteudo).to_bytes(8, "big"))
        assinatura.update(conteudo)
    assinatura.update(pd.util.hash_pandas_object(criterios, index=True).values.tobytes())
    return assinatura.hexdigest()


def _analisar_com_progresso(texto: str, verbo: str, *args, **kwargs):
    progresso = st.progress(0.0, text=texto)

    def atualizar(concluidos, total, nome_arquivo):
        progresso.progress(concluidos / total,
                           text=f"PDF {concluidos} de {total} {verbo}: {nome_arquivo}")

    try:
        return analisar_lote_certificados(*args, ao_progresso=atualizar, **kwargs)
    finally:
        progresso.empty()


def _escolher_criterios_manuais(arquivos, resultados: pd.DataFrame,
                                criterios: pd.DataFrame) -> dict[int, Any]:
    opcoes = criterios_para_selecao_manual(criterios)
    escolhidos: dict[int, Any] = {}
    if not opcoes:
        return escolhidos
    for indice, arquivo in enumerate(arquivos):
        resultado = resultados.iloc[indice]
        if (
            not resultado["Equipamento"]
            or resultado["Critério aplicado"]
            or not resultado["Medições extraídas"]
            or not str(resultado["Resultado"]).startswith("Revisão necessária")
        ):
            continue
        st.warning(
            f"{arquivo.name}: não foi possível associar automaticamente "
            f"“{resultado['Equipamento']}”. Selecione o critério numérico correto após "
            "conferir o certificado."
        )
        assinatura = hashlib.sha256(arquivo.getvalue()).hexdigest()[:12]
        rotulos = ["— Selecione um critério —", *opcoes]
        escolha = st.selectbox(f"Critério para {arquivo.name}", rotulos,
                               key=f"criterio_manual_{indice}_{assinatura}")
        if escolha != rotulos[0]:
            escolhidos[indice] = opcoes[escolha]
    return escolhidos


def _salvar_analises(arquivos, resultados: pd.DataFrame, detalhes, email: str) -> bool:
    """Grava cada análise no histórico; True se nenhuma falhou."""
    completo = True
    for indice, arquivo in enumerate(arquivos):
        resultado = resultados.iloc[indice].to_dict()
        if str(resultado.get("Resultado", "")).startswith("Lote não analisado"):
            continue
        medicoes = detalhes.get(f"{indice + 1}. {arquivo.name}", pd.DataFrame())
        try:
            salvar_analise_certificado(arquivo.name, arquivo.getvalue(), resultado, medicoes,
                                       email)
        except SQLAlchemyError:
            completo = False
            logger.exception("Falha ao persistir análise de certificado PDF.")
            st.error("A análise não foi salva no histórico compartilhado. "
                     "Tente novamente ou contate o suporte.")
        except (ValueError, PermissionError) as erro:
            completo = False
            st.error(f"A análise de {arquivo.name} não pôde ser salva: {erro}")
    return completo


def render_analisador(usuario: dict[str, Any]) -> None:
    arquivos = st.file_uploader(
        f"Carregue até {MAX_CERTIFICATE_FILES} certificados de calibração em PDF",
        type=["pdf"],
        accept_multiple_files=True,
        max_upload_size=MAX_CERTIFICATE_FILE_MB,
        key="arquivo_certificado_calibracao",
        help=(
            f"Limites: {MAX_CERTIFICATE_FILES} PDFs por lote, {MAX_CERTIFICATE_FILE_MB} MB por "
            f"arquivo, {MAX_CERTIFICATE_BATCH_MB} MB no total e {MAX_CERTIFICATE_PAGES} páginas "
            "por PDF. Até 2 PDFs são processados em paralelo."
        ),
    )
    if not arquivos:
        st.caption("O sistema lê as medições do PDF, compara com os critérios internos e "
                   "guarda a análise no histórico.")
        return
    carregados = _carregar_criterios()
    if carregados is None:
        st.warning("Os PDFs não foram analisados porque os critérios não puderam ser "
                   "carregados.")
        return
    criterios = carregados[0]
    assinatura = _assinatura_lote(arquivos, criterios)

    inicial = st.session_state.get("_cache_analise_pdf_inicial")
    if not isinstance(inicial, dict) or inicial.get("assinatura") != assinatura:
        resultados, detalhes = _analisar_com_progresso(
            "Preparando análise dos certificados...", "concluído",
            arquivos, criterios, analisar_certificado_pdf,
        )
        inicial = {"assinatura": assinatura, "resultados": resultados, "detalhes": detalhes}
        st.session_state["_cache_analise_pdf_inicial"] = inicial

    manuais = _escolher_criterios_manuais(arquivos, inicial["resultados"], criterios)
    chave = (assinatura, tuple(sorted(manuais.items())))
    final = st.session_state.get("_cache_analise_pdf_final")
    if not isinstance(final, dict) or final.get("chave") != chave:
        if manuais:
            resultados, detalhes = _analisar_com_progresso(
                "Reavaliando certificados com os critérios selecionados...", "reavaliado",
                arquivos, criterios, analisar_certificado_pdf, manuais,
                resultados_precalculados=(inicial["resultados"], inicial["detalhes"]),
            )
        else:
            resultados, detalhes = inicial["resultados"], inicial["detalhes"]
        final = {"chave": chave, "resultados": resultados, "detalhes": detalhes}
        st.session_state["_cache_analise_pdf_final"] = final
    if not final.get("salvo"):  # se falhar, tenta de novo na próxima interação
        final["salvo"] = _salvar_analises(arquivos, final["resultados"], final["detalhes"],
                                          usuario["email"])
    if final["salvo"]:
        st.success("Análise concluída. Os certificados analisados estão em “Resultados”.")
    st.dataframe(final["resultados"], hide_index=True, width="stretch")
    for titulo, medicoes in final["detalhes"].items():
        with st.expander(f"Detalhes extraídos — {titulo}"):
            if medicoes.empty:
                st.warning("Não foi possível extrair uma tabela de medições confiável.")
            else:
                st.dataframe(medicoes, hide_index=True, width="stretch")
    st.info(
        "A decisão considera Correção ± U frente aos limites C/D. Quando o mínimo D não estiver "
        "definido, considera-se somente Correção + U frente ao máximo C. Critérios "
        "visuais/sonoros não recebem avaliação numérica; associação ambígua sem escolha do "
        "avaliador, dado ilegível ou limite não interpretável permanece em revisão."
    )


__all__ = [
    "CRITERIOS_CALIBRACAO", "analisar_certificado_pdf", "criterios_para_selecao_manual",
    "ler_criterios_calibracao", "render_analisador", "render_criterios",
]
