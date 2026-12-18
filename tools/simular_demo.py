"""Popula o banco do DEMO com dados simulados para avaliação visual.

Uso (somente contra o SQLite local do demo):

    python tools/simular_demo.py "<caminho>/demo.db" [--refazer]

Segurança:
- recusa qualquer arquivo que não seja um ``demo*.db`` existente;
- força a URL do banco para esse arquivo antes de importar os módulos de dados
  (nunca lê secrets nem a variável de produção);
- grava um backup ``demo_backup_pre_simulacao_<data-hora>.db`` ao lado.

Tudo o que é criado fica identificável e removível:
- CNs com número ``SIM-…`` e observação ``[SIMULADO]``;
- responsáveis de CN com e-mail ``@simulado.local``;
- certificados com arquivo ``SIMULADO_…pdf``;
- metas/gestores só são criados se ainda não houver nenhum.

``--refazer`` apaga os dados simulados anteriores (CNs, certificados e
responsáveis) antes de gerar de novo.
"""

from __future__ import annotations

import argparse
import os
import random
import shutil
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
ATOR = "admin@demo.local"
MARCA = "[SIMULADO]"
DOMINIO = "@simulado.local"
PREFIXO_CN = "SIM-"
PREFIXO_CERT = "SIMULADO_"

RESPONSAVEIS = (
    ("Ana Lima (simulado)", "ana.lima", "Engenharia"),
    ("Bruno Costa (simulado)", "bruno.costa", "Qualidade"),
    ("Carla Mendes (simulado)", "carla.mendes", "Engenharia"),
    ("Diego Rocha (simulado)", "diego.rocha", "Produção"),
    ("Elisa Prado (simulado)", "elisa.prado", "Qualidade"),
    ("Fábio Nunes (simulado)", "fabio.nunes", "Manufatura"),
)
RESUMOS = (
    "Alteração de comprimento de circuito",
    "Inclusão de novo conector",
    "Troca de terminal por equivalente homologado",
    "Mudança de roteamento no painel",
    "Remoção de circuito obsoleto",
    "Atualização de fita e proteção",
    "Novo part number de cliente",
    "Revisão de ajuda visual após reclamação",
)


def _validar_arquivo(caminho: str) -> Path:
    arquivo = Path(caminho).resolve()
    if not arquivo.is_file():
        sys.exit(f"Arquivo não encontrado: {arquivo}")
    if not (arquivo.name.lower().startswith("demo") and arquivo.suffix.lower() == ".db"):
        sys.exit("Por segurança, só aceito o banco do demo (demo*.db).")
    return arquivo


def _configurar_ambiente(arquivo: Path) -> str:
    url = "sqlite:///" + arquivo.as_posix()
    os.environ["QMAX_CALIBRACAO_DATABASE_URL"] = url
    os.environ["QMAX_DATABASE_URL"] = url
    os.environ["QMAX_REQUIRE_SHARED_DATABASE"] = "false"
    sys.path.insert(0, str(RAIZ))
    from database.engine import REQUIRE_SHARED_DATABASE_SECRET, url_configurada

    os.environ[REQUIRE_SHARED_DATABASE_SECRET] = "false"
    if url_configurada() != url:
        sys.exit("A URL do banco não aponta para o demo; abortando.")
    return url


def _pdf_simulado(titulo: str, linhas: list[str]) -> bytes:
    """PDF mínimo e válido, com uma página de texto."""
    texto = [f"BT /F1 16 Tf 60 780 Td ({titulo}) Tj ET"]
    y = 750
    for linha in linhas:
        seguro = linha.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        texto.append(f"BT /F1 11 Tf 60 {y} Td ({seguro}) Tj ET")
        y -= 18
    fluxo = "\n".join(texto).encode("latin-1", "replace")
    objetos = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(fluxo)).encode() + b" >>\nstream\n" + fluxo + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    saida = bytearray(b"%PDF-1.4\n")
    posicoes = []
    for indice, objeto in enumerate(objetos, start=1):
        posicoes.append(len(saida))
        saida += f"{indice} 0 obj\n".encode() + objeto + b"\nendobj\n"
    inicio_xref = len(saida)
    saida += f"xref\n0 {len(objetos) + 1}\n0000000000 65535 f \n".encode()
    for posicao in posicoes:
        saida += f"{posicao:010d} 00000 n \n".encode()
    saida += (
        f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\n"
        f"startxref\n{inicio_xref}\n%%EOF\n"
    ).encode()
    return bytes(saida)


def _limpar(arquivo: Path) -> None:
    with sqlite3.connect(arquivo) as conexao:
        ids = [
            linha[0]
            for linha in conexao.execute(
                "SELECT id FROM cn_registros WHERE numero_cn LIKE ?", (PREFIXO_CN + "%",)
            )
        ]
        for tabela in ("cn_etapas", "cn_confirmacoes", "cn_notificacoes"):
            conexao.executemany(f"DELETE FROM {tabela} WHERE cn_id = ?", [(i,) for i in ids])
        conexao.execute("DELETE FROM cn_registros WHERE numero_cn LIKE ?", (PREFIXO_CN + "%",))
        conexao.execute("DELETE FROM cn_responsaveis WHERE email LIKE ?", ("%" + DOMINIO,))
        conexao.execute(
            "DELETE FROM cal_certificados WHERE nome_arquivo LIKE ?", (PREFIXO_CERT + "%",)
        )
    print(f"Removidos {len(ids)} CN(s) simuladas, responsáveis e certificados simulados.")


def _simular_cns(url: str, rng: random.Random, hoje: date) -> int:
    from database.cn_store import (
        ETAPAS_CN,
        criar_cn,
        salvar_responsavel,
        sincronizar_status_cns,
    )

    emails = []
    for nome, usuario, setor in RESPONSAVEIS:
        email = usuario + DOMINIO
        salvar_responsavel(nome, email, setor, ATOR, url)
        emails.append(email)
    import pandas as pd

    with sqlite3.connect(url.removeprefix("sqlite:///")) as conexao:
        referencias = pd.read_sql(
            "SELECT familia, descricao, codigo_linha FROM cn_referencias "
            "WHERE TRIM(familia) != '' AND TRIM(descricao) != ''",
            conexao,
        )
    if referencias.empty:
        sys.exit("Sem referências de CN (família/descrição) no demo.")

    total = 42
    criadas = []
    for indice in range(1, total + 1):
        ref = referencias.sample(1, random_state=rng.randint(0, 10**6)).iloc[0]
        idade = int(rng.triangular(4, 360, 60))
        criada_em = hoje - timedelta(days=idade)
        responsavel = rng.choice(emails)
        # perfil da CN: ~70% em dia (etapas vencidas concluídas) e ~30% com
        # alguma etapa vencida em aberto (atrasada)
        chance_conclusao = 1.0 if rng.random() < 0.7 else 0.75
        etapas = {}
        prazo = criada_em
        for nome_etapa in ETAPAS_CN:
            if rng.random() < 0.02:
                etapas[nome_etapa] = {"data_planejada": "NA"}
                continue
            prazo = prazo + timedelta(days=rng.randint(2, 9))
            valores = {
                "data_planejada": prazo.isoformat(),
                "responsavel_email": rng.choice(emails) if rng.random() < 0.3 else responsavel,
            }
            if prazo < hoje and rng.random() < chance_conclusao:
                atraso = rng.choice((-3, -1, 0, 0, 0, 1, 2, 5, 9))
                valores["data_conclusao"] = min(hoje, prazo + timedelta(days=atraso)).isoformat()
            etapas[nome_etapa] = valores
        dados = {
            "numero_cn": f"{PREFIXO_CN}{criada_em:%y}-{indice:03d}",
            "codigo_cn": f"{rng.randint(1, 40):02d}",
            "familia": str(ref["familia"]),
            "descricao": str(ref["descricao"]),
            "codigo_linha": str(ref["codigo_linha"]),
            "responsavel_email": responsavel,
            "criticidade": rng.choices(("Alta", "Média", "Baixa"), (2, 5, 3))[0],
            "resumo_modificacao": rng.choice(RESUMOS),
            "observacao": f"{MARCA} CN gerada para demonstração.",
        }
        cn_id = criar_cn(dados, etapas, ATOR, url)
        criadas.append((cn_id, criada_em, etapas))

    caminho = url.removeprefix("sqlite:///")
    with sqlite3.connect(caminho) as conexao:
        for cn_id, criada_em, etapas in criadas:
            momento = datetime.combine(criada_em, datetime.min.time()) + timedelta(
                hours=rng.randint(7, 17), minutes=rng.randint(0, 59)
            )
            conexao.execute(
                "UPDATE cn_registros SET data_criacao = ?, data_atualizacao = ? WHERE id = ?",
                (momento.isoformat(sep=" "), momento.isoformat(sep=" "), cn_id),
            )
            if rng.random() < 0.75:
                confirmada = momento + timedelta(hours=rng.randint(2, 72))
                conexao.execute(
                    "UPDATE cn_confirmacoes SET status='CONFIRMADO', solicitada_em=?, "
                    "data_hora=?, usuario=(SELECT responsavel_email FROM cn_registros "
                    "WHERE id=?) WHERE cn_id=?",
                    (momento.isoformat(sep=" "), confirmada.isoformat(sep=" "), cn_id, cn_id),
                )
            else:
                conexao.execute(
                    "UPDATE cn_confirmacoes SET solicitada_em=? WHERE cn_id=?",
                    (momento.isoformat(sep=" "), cn_id),
                )
            # Como no app: o recebimento só existe em etapa concluída e,
            # quando confirmado, usa a própria data de conclusão.
            for nome_etapa, valores in etapas.items():
                concluida = valores.get("data_conclusao")
                if not concluida or rng.random() < 0.25:
                    continue
                conexao.execute(
                    "UPDATE cn_etapas SET data_recebimento=?, recebido_por=responsavel_email "
                    "WHERE cn_id=? AND etapa=?",
                    (concluida, cn_id, nome_etapa),
                )
    sincronizar_status_cns(url)
    return len(criadas)


def _simular_certificados(rng: random.Random, hoje: date) -> int:
    import pandas as pd

    from database.calibration_store import carregar_equipamentos, salvar_analise_certificado

    equipamentos = carregar_equipamentos(ATOR)
    if equipamentos.empty:
        return [], hoje
    amostra = equipamentos.sample(min(96, len(equipamentos)), random_state=rng.randint(0, 10**6))
    colunas = {c.lower(): c for c in equipamentos.columns}

    def campo(linha, *nomes) -> str:
        for nome in nomes:
            coluna = colunas.get(nome.lower())
            if coluna is not None and pd.notna(linha[coluna]):
                return str(linha[coluna]).strip()
        return ""

    gravados = []
    for numero, (_, linha) in enumerate(amostra.iterrows(), start=1):
        identificacao = campo(linha, "Nº Equipamento", "Código Normalizado")
        descricao = campo(linha, "Descrição") or "INSTRUMENTO"
        unidade = campo(linha, "Unidade") or "mm"
        faixa = campo(linha, "Capacidade") or "0 a 100"
        sorteio = rng.random()
        if sorteio < 0.78:
            resultado = rng.choice((
                "Aprovado — Correção ± U dentro dos limites",
                "Aprovado — Correção + U abaixo do máximo",
            ))
            fator_erro = 0.4
        elif sorteio < 0.91:
            resultado = "Reprovado — Correção ± U fora dos limites"
            fator_erro = 1.6
        else:
            resultado = "Revisão necessária — critério não localizado"
            fator_erro = 0.6
        medicoes = []
        for ponto in range(1, 6):
            nominal = round(ponto * rng.choice((1, 2, 5, 10, 20)), 3)
            correcao = round(rng.uniform(-1, 1) * fator_erro * 0.05 * max(nominal, 1), 4)
            medicoes.append({
                "Valor indicado": round(nominal + correcao, 4),
                "Valor de referência": nominal,
                "Correção": correcao,
                "Fator k": 2.0,
                "Incerteza": round(abs(rng.gauss(0.01, 0.004)) * max(nominal, 1), 4),
                "Veff": "∞",
                "Unidade da correção": unidade,
                "Unidade da incerteza": unidade,
            })
        certificado = f"SIM-{numero:04d}/26"
        nome_arquivo = f"{PREFIXO_CERT}{identificacao or numero}_{numero:04d}.pdf"
        resumo = {
            "Arquivo": nome_arquivo,
            "Resultado": resultado,
            "Equipamento": descricao,
            "Tipo": descricao.title(),
            "Faixa nominal": faixa,
            "Unidade": unidade,
            "Critério aplicado": f"{MARCA} Correção ± U ≤ tolerância do instrumento",
            "Identificação": identificacao,
            "Certificado": certificado,
            "Medições extraídas": len(medicoes),
            "Detalhe": "Dados simulados para demonstração; não é um certificado real.",
        }
        pdf = _pdf_simulado(
            "CERTIFICADO SIMULADO - DEMONSTRACAO",
            [f"Certificado: {certificado}", f"Instrumento: {descricao}",
             f"Identificacao: {identificacao}", f"Resultado: {resultado}",
             "Documento ficticio, sem validade tecnica."],
        )
        cert_id = salvar_analise_certificado(
            nome_arquivo, pdf, resumo, pd.DataFrame(medicoes), ATOR
        )
        gravados.append(cert_id)
    return gravados, hoje


def _redatar_certificados(caminho: str, ids: list[int], rng: random.Random, hoje: date) -> None:
    with sqlite3.connect(caminho) as conexao:
        for cert_id in ids:
            dias = int(rng.triangular(0, 330, 30))
            momento = datetime.combine(hoje - timedelta(days=dias), datetime.min.time())
            momento += timedelta(hours=rng.randint(7, 17), minutes=rng.randint(0, 59))
            conexao.execute(
                "UPDATE cal_certificados SET criado_em=? WHERE id=?",
                (momento.isoformat(sep=" "), cert_id),
            )


def _simular_metas(url: str, hoje: date) -> str:
    caminho = url.removeprefix("sqlite:///")
    with sqlite3.connect(caminho) as conexao:
        if conexao.execute("SELECT COUNT(*) FROM qa_metas_gestores").fetchone()[0]:
            return "metas já existentes, mantidas"
        meses = conexao.execute(
            "SELECT strftime('%Y-%m', data_observacao) m, COUNT(*) FROM qa_cartoes "
            "WHERE status != 'CANCELADO' GROUP BY m ORDER BY m DESC LIMIT 6"
        ).fetchall()
        gerentes = [linha[0] for linha in conexao.execute(
            "SELECT supervisor_id, COUNT(*) n FROM md_colaboradores "
            "WHERE ativo = 1 AND supervisor_id IS NOT NULL "
            "AND supervisor_id IN (SELECT id FROM md_colaboradores WHERE ativo = 1) "
            "GROUP BY supervisor_id ORDER BY n DESC LIMIT 3"
        )]
        lideres = [linha[0] for linha in conexao.execute(
            "SELECT lider_id, COUNT(*) n FROM md_colaboradores "
            "WHERE ativo = 1 AND lider_id IS NOT NULL "
            "AND lider_id IN (SELECT id FROM md_colaboradores WHERE ativo = 1) "
            "GROUP BY lider_id ORDER BY n DESC LIMIT 6"
        )]
    from database.metas_store import adicionar_gestor, definir_meta_mensal

    media = sum(n for _, n in meses) / len(meses) if meses else 100
    meta = max(20, int(round(media * 1.1 / 10.0)) * 10)
    for ano in {hoje.year, (hoje + timedelta(days=20)).year}:
        definir_meta_mensal(ano, meta, ATOR, url, motivo=f"{MARCA} meta para demonstração")
    for gestor in gerentes:
        adicionar_gestor(gestor, "GERENTE", 1, ATOR, url)
    for gestor in lideres:
        if gestor not in gerentes:
            adicionar_gestor(gestor, "LÍDER", 1, ATOR, url)
    return f"meta mensal {meta}, {len(gerentes)} gerente(s), {len(lideres)} líder(es)"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("banco", help="caminho do demo.db")
    parser.add_argument("--refazer", action="store_true", help="apaga a simulação anterior")
    parser.add_argument("--semente", type=int, default=2026)
    argumentos = parser.parse_args()

    arquivo = _validar_arquivo(argumentos.banco)
    backup = arquivo.with_name(
        f"demo_backup_pre_simulacao_{datetime.now():%Y%m%d_%H%M%S}.db"
    )
    shutil.copyfile(arquivo, backup)
    print(f"Backup: {backup}")

    with sqlite3.connect(arquivo) as conexao:
        existentes = conexao.execute(
            "SELECT COUNT(*) FROM cn_registros WHERE numero_cn LIKE ?", (PREFIXO_CN + "%",)
        ).fetchone()[0]
    if existentes and not argumentos.refazer:
        sys.exit("Já há dados simulados; use --refazer para gerar de novo.")
    if argumentos.refazer:
        _limpar(arquivo)

    url = _configurar_ambiente(arquivo)
    rng = random.Random(argumentos.semente)
    hoje = date.today()
    print(f"CNs simuladas: {_simular_cns(url, rng, hoje)}")
    ids, _ = _simular_certificados(rng, hoje)
    _redatar_certificados(arquivo.as_posix(), ids, rng, hoje)
    print(f"Certificados simulados: {len(ids)}")
    print(f"Metas: {_simular_metas(url, hoje)}")


if __name__ == "__main__":
    main()
