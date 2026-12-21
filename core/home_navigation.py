PAINEIS = [
    (
        "Custos da não Qualidade",
        "💰",
        "Custos da não Qualidade",
        "Explore lançamentos históricos, despesas por projeto e indicadores de custo.",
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
    # A análise de PDF virou a aba Certificados da Gestão de Calibração.
    "Certificados de Calibração": "Gestão de Calibração",
    "grupo_calibracao": "Gestão de Calibração",
    # O Organograma virou uma aba da Gestão de CN's.
    "Organograma Semanal": "Gestão de CN's",
    "grupo_confiabilidade": "Gestão de CN's",
}

DESTINOS_VALIDOS = {painel[0] for painel in PAINEIS}
