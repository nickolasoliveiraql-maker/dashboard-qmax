PAINEIS = [
    (
        "Custos da não Qualidade",
        "💰",
        "Custos da não Qualidade",
        "Explore lançamentos históricos, despesas por projeto e indicadores de custo.",
    ),
    (
        "Organograma Semanal",
        "🗓️",
        "Organograma Semanal",
        "Visualize a capacidade semanal, atividades e distribuição das horas.",
    ),
    (
        "Certificados de Calibração",
        "🔬",
        "Certificados de Calibração",
        "Analise certificados PDF com os critérios internos de calibração.",
    ),
    (
        "Gestão de Calibração",
        "📏",
        "Gestão de Calibração",
        "Acompanhe vencimentos, status, equipamentos e relatórios de calibração.",
    ),
    (
        "Gestão de CN's",
        "📋",
        "Gestão de CN's",
        "Gerencie CNs, etapas, prazos, responsáveis e confirmações em um só lugar.",
    ),
    (
        "⚙ Administração",
        "⚙️",
        "Administração",
        "Mantenha os cadastros mestres compartilhados de CNs.",
    ),
    (
        "Cadastros Mestres",
        "🗂️",
        "Cadastros Mestres",
        "Clientes, projetos, part numbers, linhas, postos, turnos e defeitos.",
    ),
    (
        "Cartões Q-MAX",
        "📝",
        "Cartões Q-MAX",
        "Lance e acompanhe as observações de campo, ações, prazos e cobranças.",
    ),
    (
        "FTQ",
        "🔎",
        "FTQ — First Time Quality",
        "Defeitos do teste por produto, posto, conector e cavidade; surtos e saneamento.",
    ),
]

PAINEIS_POR_NOME = {painel[0]: painel for painel in PAINEIS}
GRUPOS_FERRAMENTAS = {
    "grupo_confiabilidade": {
        "titulo": "Confiabilidade",
        "icone": "🏭",
        "descricao": "Ferramentas independentes para capacidade e gestão de CNs.",
        "paineis": ("Organograma Semanal", "Gestão de CN's"),
    },
    "grupo_calibracao": {
        "titulo": "Calibração",
        "icone": "📏",
        "descricao": "Gestão dos equipamentos e análise de certificados.",
        "paineis": ("Gestão de Calibração", "Certificados de Calibração"),
    },
}
# Painéis de Excel substituídos pelos Cartões Q-MAX (Painel e Metas). Saíram do
# menu, mas o código segue em app.py; quem tiver um destino antigo na sessão cai
# na tela atual. Para reativar um deles: tirar daqui e recolocar em PAINEIS.
REDIRECIONAMENTOS = {
    "Ações da Qualidade": "Cartões Q-MAX",
    "Dashboard Operacional": "Cartões Q-MAX",
    "Visão Executiva Q-MAX": "Cartões Q-MAX",
    "Relatórios": "Cartões Q-MAX",
    "Target Gerência": "Cartões Q-MAX",
    "grupo_qualidade": "Cartões Q-MAX",
}

DESTINOS_VALIDOS = {
    *(painel[0] for painel in PAINEIS),
    *GRUPOS_FERRAMENTAS,
}
