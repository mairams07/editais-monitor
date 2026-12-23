"""Deduplicação: o certame da banca já está na planilha (FGV recebeu a demanda) ou é EXTERNO?

Compara com TODAS as linhas das abas de deduplicação (2025 e 2026), de qualquer banca e qualquer situação.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

import normalizacao as N
from modelos import Certame
from planilha import Aba


@dataclass
class Candidato:
    aba: str
    linha: int
    cod_interno: str | None
    cliente: str
    banca: str | None
    situacao: str | None
    score: float


@dataclass
class Resultado:
    decisao: str                 # EXTERNO | JA_NA_PLANILHA | AMBIGUO
    candidatos: list[Candidato]


# Palavras que aparecem em nomes de muitos órgãos e não identificam nenhum ("Prefeitura Municipal de …").
_GENERICOS = {"PREFEITURA", "MUNICIPAL", "MUNICIPIO", "CAMARA", "SECRETARIA", "ESTADO", "ESTADUAL", "GOVERNO",
              "INSTITUTO", "FUNDACAO", "CONCURSO", "PUBLICO", "PUBLICA", "SERVICO", "AUTONOMO", "ORGAO", "NACIONAL",
              "GERAL", "REGIONAL", "SUPERIOR", "EDUCACAO", "CIENCIA", "TECNOLOGIA"}


# Palavras que definem o TIPO do órgão: se os dois lados têm tipo e os tipos não se cruzam, são órgãos diferentes
# (ex.: Polícia Civil × Polícia Federal; Tribunal de Contas × Tribunal de Justiça).
_TIPOS = {"CIVIL", "MILITAR", "FEDERAL", "PENAL", "CIENTIFICA", "RODOVIARIA", "CONTAS", "JUSTICA", "TRABALHO",
          "ELEITORAL", "FAZENDA", "SAUDE", "EDUCACAO", "ADMINISTRACAO", "PLANEJAMENTO", "SEGURANCA", "LEGISLATIVA",
          "DEFENSORIA", "PROCURADORIA", "CONTROLADORIA", "PREVIDENCIA", "BOMBEIROS", "TRANSITO", "AGRICULTURA",
          "MEIO", "AMBIENTE", "CULTURA", "ECONOMIA", "FINANCAS", "UNIVERSIDADE", "ASSEMBLEIA", "CAMARA", "SENADO"}


# Qualificador presente só de um lado separa órgãos do mesmo tipo: Tribunal de Justiça × Tribunal de Justiça MILITAR
# (rodada de 08/10/2026: a Residência Jurídica do TJ-SP casou com a demanda do TJM-SP).
_QUALIFICADORES = {"MILITAR", "TRABALHO", "ELEITORAL", "CONTAS"}


def _esfera(s) -> int:
    """1 = estadual explícito, -1 = municipal explícito, 0 = indefinido/ambos."""
    t = N.texto(s)
    est = bool(re.search(r"\bESTADO\b|\bESTADUAL\b|\bGOVERNO DO\b", t))
    mun = bool(re.search(r"\bPREFEITURA\b|\bMUNICIPIO\b|\bMUNICIPAL\b", t))
    return 0 if est == mun else (1 if est else -1)


def _regiao(s) -> str | None:
    m = re.search(r"\b(\d{1,2})\s*[.-]?\s*[AO]?\s*[.-]?\s*REGIAO\b|\bTR[TFE]\s*-?\s*(\d{1,2})\b", N.texto(s))
    return (m.group(1) or m.group(2)) if m else None


def _tokens(s) -> set[str]:
    t = N.texto(s).replace("DISTRITO FEDERAL", "DF")
    return N.orgao_tokens(t)


def _score(certame: Certame, linha: dict) -> float:
    cli = linha.get("CLIENTE") or ""
    to_full, tc_full = _tokens(certame.orgao), _tokens(cli)
    to = to_full - _GENERICOS
    tc = tc_full - _GENERICOS
    if not to:
        return 0.0
    tipo_o, tipo_c = to_full & _TIPOS, tc_full & _TIPOS
    tipos_conflitam = bool(tipo_o and tipo_c and not (tipo_o & tipo_c))
    tipos_conflitam |= bool(tipo_o and tipo_c and (tipo_o ^ tipo_c) & _QUALIFICADORES)
    # esfera: órgão estadual × Prefeitura/Município (rodada de 12/10/2026: a Defensoria Pública do ESTADO de São Paulo
    # casou com a Prefeitura do Município de São Paulo só pelo nome da cidade)
    tipos_conflitam |= _esfera(certame.orgao) * _esfera(cli) == -1
    # região numerada diferente: TRT da 4ª Região × TRT da 8ª Região (rodada de 22/10/2026)
    r_o, r_c = _regiao(certame.orgao), _regiao(cli)
    tipos_conflitam |= bool(r_o and r_c and r_o != r_c)
    # 1) órgão do edital × CLIENTE
    s_cli = 0.0
    if tc and to & tc and not tipos_conflitam:
        jacc = 100 * len(to & tc) / len(to | tc)
        fz = fuzz.token_set_ratio(" ".join(sorted(to)), " ".join(sorted(tc)))
        s_cli = 0.5 * jacc + 0.5 * fz
    # 2) órgão do edital citado no OBJETO — cobre demanda registrada no órgão contratante
    #    (ex.: PC-PE dentro da demanda da Secretaria de Administração de PE)
    s_obj = 0.0
    tobj = _tokens(linha.get("OBJETO"))
    if len(to) >= 2 and to & tobj and not (tipo_o and not (tipo_o & tobj)):
        s_obj = 90 * len(to & tobj) / len(to)
    s = max(s_cli, s_obj)
    if s == 0:
        return 0.0
    # órgão "guarda-chuva" (Governo do Estado, Município) × órgão com tipo próprio (Defensoria, Secretaria de Educação):
    # pelo nome não dá para saber se é o mesmo certame; vai para conferência em vez de sumir como já existente
    # (rodada de 22/12/2026: o concurso unificado do Governo do Maranhão casou com a DPE-MA)
    teto_guarda_chuva = s_cli >= s_obj and bool(tipo_o) != bool(tipo_c)
    # UF da linha só vale se for sigla válida: linhas coladas com colunas deslocadas trazem a cidade na coluna UF
    # (rodada de 08/10/2026: "Macapá" na coluna UF fez a PC-AP não casar consigo mesma)
    uf_col = N.texto(linha.get("UF"))
    uf = (uf_col if uf_col in N.UFS else "") or N.uf_no_texto(cli) or N.uf_no_texto(linha.get("OBJETO"))
    uf_cert = (certame.uf or N.uf_no_texto(certame.orgao) or "").upper()
    if uf_cert and uf:
        s += 5 if uf == uf_cert else -40
    elif not uf_cert:
        s = min(s, 80)   # órgão genérico sem estado identificado ("Secretaria da Fazenda do Estado"): nunca casa sozinho
    b = N.banca(linha.get("BANCA"))
    if b and b == certame.banca:
        s += 5
    mesma_banca = bool(b and b == certame.banca)
    if certame.cargos and linha.get("CARGO"):
        cargos = {w for c in certame.cargos for w in N.orgao_tokens(c.nome)} - _GENERICOS
        if cargos & N.orgao_tokens(linha.get("CARGO")):
            s += 10
            # mesma banca + mesmo cargo confirma o certame mesmo com órgão guarda-chuva na planilha
            # (rodada de 23/12/2026: CGM e SEMEC de Porto Velho, Cebraspe, = demanda 512/2025 "Prefeitura de Porto Velho")
            if mesma_banca:
                teto_guarda_chuva = False
    # sem UF no certame, só casa sozinho com ao menos 2 termos distintivos em comum; o teto vale também depois dos
    # bônus (rodada de 05/11/2026: "SECRETARIA DE ADMINISTRAÇÃO" de Camboriú-SC chegou a 85 contra a SAD-PE só com o
    # bônus de cargo)
    if not uf_cert and len((to & tc) - _TIPOS) < 2:
        s = min(s, 80)
    if teto_guarda_chuva:
        s = min(s, 80)
    return max(0.0, min(s, 100.0))


def classificar(certame: Certame, abas: list[Aba], limiar_existente: float = 85, limiar_ambiguo: float = 65) -> Resultado:
    por_certame: dict[tuple, Candidato] = {}
    for aba in abas:
        for n, linha in aba.linhas:
            sc = _score(certame, linha)
            if sc < limiar_ambiguo:
                continue
            chave = (aba.nome, linha.get("COD_INTERNO") or f"linha{n}", N.texto(linha.get("CLIENTE")))
            atual = por_certame.get(chave)
            if atual is None or sc > atual.score:
                por_certame[chave] = Candidato(aba.nome, n, linha.get("COD_INTERNO"), linha.get("CLIENTE") or "",
                                               linha.get("BANCA"), linha.get("SITUACAO"), round(sc, 1))
    cands = sorted(por_certame.values(), key=lambda c: -c.score)[:3]
    if not cands:
        return Resultado("EXTERNO", [])
    if cands[0].score >= limiar_existente:
        # Mesmo órgão pode ter mais de uma demanda no ano (ex.: dois concursos). Se houver mais de um
        # candidato forte com CÓD diferente, não decide sozinho.
        # Mesmo órgão com mais de um código (ex.: Câmara dos Deputados 569/2025 e 575/2025): a FGV recebeu demanda
        # desse cliente → não entra como EXTERNO. Os candidatos vão para a aba JA_NA_PLANILHA para conferência.
        return Resultado("JA_NA_PLANILHA", cands)
    return Resultado("AMBIGUO", cands)
