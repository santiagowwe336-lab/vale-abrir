#!/usr/bin/env python3
"""Atualiza os dados do site estático (docs/data) sem depender do Flask ou do SQLite.

O que o script faz, nesta ordem:

1. Coleções novas: compara o catálogo público ``pokemon-tcg-data`` com
   ``docs/data/collections.json`` e importa as coleções que ainda não existem.
2. Câmbio: busca a cotação USD/BRL do dia (AwesomeAPI, Frankfurter ou PTAX do
   Banco Central). Se todas falharem, mantém a cotação anterior.
3. Preços: consulta o TCGCSV, espelho diário dos preços do TCGplayer (US$),
   associa cada coleção ao grupo correspondente e cada carta ao produto pelo
   número e pelo nome. O valor em reais é o preço de mercado vezes o câmbio.
4. Cartas sem preço de mercado recebem uma estimativa pela mediana de mercado
   das cartas da mesma raridade (na coleção ou no catálogo todo).
5. Recalcula chances, valor esperado por pack e grava um relatório em
   ``dados/relatorio-atualizacao.json``.

Uso:
    python atualizar_dados.py                # atualiza tudo
    python atualizar_dados.py --sem-precos   # só coleções novas e câmbio
    python atualizar_dados.py --resumo arquivo.md
"""

import argparse
import json
import re
import statistics
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests


RAIZ = Path(__file__).resolve().parent
DATA_DIR = RAIZ / "docs" / "data"
SETS_DIR = DATA_DIR / "sets"
RELATORIO_PATH = RAIZ / "dados" / "relatorio-atualizacao.json"

CATALOGO_URL = "https://raw.githubusercontent.com/PokemonTCG/pokemon-tcg-data/master"
TCGCSV_URL = "https://tcgcsv.com/tcgplayer/3"
USER_AGENT = "ValeAbrir/2.0 (+https://github.com/santiagowwe336-lab/vale-abrir)"
CARTAS_POR_PACK = 6

# Raridades erradas na fonte pokemon-tcg-data.
RARIDADES_CORRIGIDAS = {
    # A fonte classifica as variantes como Common; o catálogo de referência
    # identifica as três como RGB Rare: https://scrydex.com/pokemon/expansions/30th-celebration/me55
    "me55-R": "RGB Rare", "me55-G": "RGB Rare", "me55-B": "RGB Rare",
    # Victini 171/172 é a última Special Illustration Rare de Black Bolt e White
    # Flare, mas aparece como Rare na fonte e ganhava a chance de uma Rare comum.
    "zsv10pt5-171": "Special Illustration Rare",
    "rsv10pt5-172": "Special Illustration Rare",
}
# Os Pokémon brilhantes "SH" de Diamond & Pearl e Platinum são raras secretas,
# mas a fonte os classifica como Rare.
RARIDADES_SH = {"rare", "rare holo"}

# Associações fixas coleção -> grupos do TCGCSV, usadas quando a busca automática
# não acerta. Preencha com os groupId do TCGCSV.
GRUPOS_MANUAIS = {}

# Tabela antiga de estimativas, usada só para reconhecer valores que eram
# estimativas por raridade nos snapshots anteriores.
ESTIMATIVA_LEGADA_BRL = {
    "common": 0.50, "uncommon": 1.00, "rare": 2.50, "rare holo": 6.00,
    "rare holo ex": 12.00, "double rare": 12.00, "rare ultra": 25.00,
    "ultra rare": 25.00, "illustration rare": 35.00,
    "special illustration rare": 90.00, "hyper rare": 120.00,
    "rare secret": 120.00, "pikachu rare": 2.50, "futuristic rare": 120.00,
    "rgb rare": 120.00,
}

# Estimativa final, usada só quando nem a coleção nem o catálogo têm preços de
# mercado suficientes para a raridade.
ESTIMATIVA_RARIDADE_BRL = {
    "common": 0.50, "uncommon": 0.75, "rare": 1.50, "rare holo": 3.00,
    "promo": 8.00, "sem raridade": 1.00, "rare holo ex": 15.00,
    "double rare": 5.00, "rare ultra": 30.00, "ultra rare": 15.00,
    "illustration rare": 40.00, "special illustration rare": 150.00,
    "hyper rare": 60.00, "rare secret": 40.00, "rare rainbow": 50.00,
    "rare holo v": 5.00, "holo rare v": 5.00, "rare holo vmax": 15.00,
    "holo rare vmax": 15.00, "rare holo vstar": 10.00, "holo rare vstar": 10.00,
    "rare holo gx": 15.00, "rare holo lv x": 30.00, "rare shiny gx": 60.00,
    "rare shiny": 15.00, "shiny rare": 15.00, "shiny ultra rare": 30.00,
    "trainer gallery rare holo": 25.00, "radiant rare": 8.00,
    "amazing rare": 25.00, "ace spec rare": 5.00, "rare break": 6.00,
    "rare prism star": 15.00, "rare prime": 15.00, "rare holo star": 300.00,
    "legend": 20.00, "rare shining": 100.00, "rare ace": 10.00,
    "classic collection": 30.00, "pikachu rare": 2.50,
    "futuristic rare": 120.00, "rgb rare": 120.00, "mega attack rare": 40.00,
    "mega hyper rare": 600.00, "black white rare": 800.00,
}
ESTIMATIVA_PADRAO_BRL = 1.00

# Chance (em %) de cada raridade aparecer por pack, dividida entre as cartas da
# raridade. São estimativas locais, não taxas oficiais de abertura.
RARIDADES_COM_SLOTS_FIXOS = {"common": 4, "uncommon": 3}
CHANCE_RARIDADE_POR_PACK = {
    "rare": 45.0, "rare holo": 28.0, "rare holo ex": 12.5, "double rare": 12.5,
    "rare ultra": 6.5, "ultra rare": 6.5, "illustration rare": 7.5,
    "special illustration rare": 1.2, "hyper rare": 0.75, "rare secret": 1.0,
    "rare rainbow": 1.0, "rare shiny": 4.0, "shiny rare": 4.0,
    "shiny ultra rare": 1.5, "amazing rare": 4.0, "ace spec rare": 5.0,
    "trainer gallery rare holo": 8.0, "pikachu rare": 45.0,
    "futuristic rare": 0.75, "rgb rare": 1.0,
    # Raridades que antes caíam na chance uniforme.
    "rare holo v": 14.0, "holo rare v": 14.0, "rare holo vmax": 4.5,
    "holo rare vmax": 4.5, "rare holo vstar": 3.5, "holo rare vstar": 3.5,
    "rare holo gx": 12.5, "rare holo lv x": 8.0, "rare shiny gx": 1.5,
    "rare break": 8.0, "rare prism star": 6.0, "rare prime": 8.0,
    "rare holo star": 1.5, "legend": 4.0, "rare shining": 3.0,
    "radiant rare": 6.0, "rare ace": 5.0, "mega attack rare": 1.0,
    "mega hyper rare": 0.15, "black white rare": 0.3,
}

VARIANTE_RE = re.compile(
    r"\b(poke ?ball|master ball|pattern|cosmos|cracked ice|staff|prerelease|"
    r"jumbo|oversized|stamp|stamped|league|error|exclusive|alternate|shadowless|"
    r"1st edition|first edition|deck exclusive|theme deck|winner|championship)\b"
)
SUFIXO_NUMERO_RE = re.compile(
    r"\s+-\s+[a-z]*\d+[a-z]*\s*/\s*[a-z]*\d+[a-z]*", re.IGNORECASE
)
PREFIXO_GRUPO_RE = re.compile(
    r"^(?:sv|swsh|sm|xy|me|mee|sve|bw|dp|pl|hgss)\d{0,3}(?:pt\d)?[a-z]?\s*[:\-]\s+",
    re.IGNORECASE,
)
ANO_RE = re.compile(r"\b(19|20)\d{2}\b")

# Nomes do pokemon-tcg-data (normalizados) que diferem dos nomes do TCGCSV.
ALIASES_GRUPO = {
    "base": ["base set"],
    "sun and moon": ["sm base set"],
    "xy": ["xy base set"],
    "sword and shield": ["sword and shield base set"],
    "scarlet and violet": ["scarlet and violet base set"],
    "heartgold and soulsilver": ["heartgold soulsilver"],
    "ruby and sapphire": ["ruby and sapphire"],
    "wizards black star promos": ["wotc promo"],
    "nintendo black star promos": ["nintendo promos"],
    "dp black star promos": ["diamond and pearl promos"],
    "hgss black star promos": ["hgss promos"],
    "bw black star promos": ["black and white promos"],
    "xy black star promos": ["xy promos"],
    "sm black star promos": ["sm promos"],
    "swsh black star promos": ["sword and shield promo cards"],
    "scarlet and violet black star promos": ["scarlet and violet promo cards"],
    "mega evolution black star promos": ["mega evolution promo"],
    "shiny vault": ["hidden fates shiny vault"],
    "best of game": ["best of promos"],
}


class AtualizacaoError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Normalização
# ---------------------------------------------------------------------------

def normalizar_texto(texto):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = texto.lower().replace("&", " and ")
    texto = re.sub(r"['’`´]", "", texto)
    texto = re.sub(r"[^a-z0-9]+", " ", texto)
    return " ".join(texto.split())


def normalizar_raridade(raridade):
    return normalizar_texto(raridade or "Sem raridade").replace("_", " ")


def raridade_corrigida(carta):
    """Raridade da carta com as correções conhecidas da fonte."""
    raridade = carta.get("raridade") or carta.get("rarity") or "Sem raridade"
    if carta.get("id") in RARIDADES_CORRIGIDAS:
        return RARIDADES_CORRIGIDAS[carta["id"]]
    numero = str(carta.get("numero") or carta.get("number") or "").upper()
    if re.fullmatch(r"SH\d+", numero) and normalizar_raridade(raridade) in RARIDADES_SH:
        return "Rare Secret"
    return raridade


def pack_modelado(cartas):
    """Indica se a maioria das cartas tem raridade com chance estimada.

    Coleções de promos (Promo, Sem raridade, Classic Collection) não têm uma
    estrutura de pack conhecida; o valor esperado por pack não faz sentido nelas.
    """
    if not cartas:
        return False
    modeladas = sum(
        1 for carta in cartas
        if normalizar_raridade(carta.get("raridade")) in CHANCE_RARIDADE_POR_PACK
        or normalizar_raridade(carta.get("raridade")) in RARIDADES_COM_SLOTS_FIXOS
    )
    return modeladas / len(cartas) >= 0.5


def normalizar_numero(numero):
    texto = str(numero or "").strip().lower()
    if "/" in texto:
        texto = texto.split("/", 1)[0]
    texto = re.sub(r"[\s#._-]", "", texto)
    encontrado = re.fullmatch(r"([a-z]*)0*(\d+)([a-z]*)", texto)
    if not encontrado:
        return texto
    prefixo, digitos, sufixo = encontrado.groups()
    return f"{prefixo}{int(digitos)}{sufixo}"


def normalizar_nome_grupo(nome):
    return normalizar_texto(PREFIXO_GRUPO_RE.sub("", str(nome or "").strip()))


def nome_base_produto(nome):
    """Separa "Aarune - 139/103 (Left)" em ("aarune", ["left"])."""
    nome = SUFIXO_NUMERO_RE.sub("", str(nome or ""))
    variantes = [normalizar_texto(item) for item in re.findall(r"\(([^)]*)\)", nome)]
    base = normalizar_texto(re.sub(r"\([^)]*\)", " ", nome))
    return base, variantes


def numero_do_produto(produto):
    for item in produto.get("extendedData") or []:
        nome = normalizar_texto(item.get("name") or item.get("displayName"))
        if nome in {"number", "card number", "cardnumber", "collector number"}:
            return normalizar_numero(item.get("value"))
    return ""


def compatibilidade_nomes(nome_carta, base_produto, variantes=()):
    """0 = incompatível, 1 = parecido, 2 = um contém o outro, 3 = igual."""
    carta = normalizar_texto(nome_carta)
    if not carta or not base_produto:
        return 0
    if carta == base_produto:
        return 3
    tokens_carta = set(carta.split())
    tokens_base = set(base_produto.split())
    tokens_produto = tokens_base | set(" ".join(variantes).split())
    if tokens_carta <= tokens_produto or tokens_base <= tokens_carta:
        return 2
    comuns = tokens_carta & tokens_produto
    if comuns and len(comuns) / len(tokens_carta | tokens_base) >= 0.5:
        return 1
    return 0


def penalidade_variante(variantes):
    return sum(1 for item in variantes if VARIANTE_RE.search(item))


# ---------------------------------------------------------------------------
# Chances, estimativas e valor esperado
# ---------------------------------------------------------------------------

def estimar_chances(cartas):
    """Recebe cartas com "id" e "raridade" e devolve {id: chance em %}."""
    contagem = Counter(normalizar_raridade(carta.get("raridade")) for carta in cartas)
    total = len(cartas)
    chances = {}
    for carta in cartas:
        raridade = normalizar_raridade(carta.get("raridade"))
        quantidade = contagem[raridade]
        slots = RARIDADES_COM_SLOTS_FIXOS.get(raridade)
        if slots:
            chance = (1 - ((quantidade - 1) / quantidade) ** slots) * 100
        elif raridade in CHANCE_RARIDADE_POR_PACK:
            chance = CHANCE_RARIDADE_POR_PACK[raridade] / quantidade
        else:
            chance = 100 / max(total, 1)
        chances[carta["id"]] = round(chance, 4)
    return chances


def valor_esperado_por_pack(cartas):
    pesos = [max(float(carta.get("chance") or 0), 0.0) for carta in cartas]
    if sum(pesos) <= 0:
        pesos = [1.0] * len(cartas)
    total = sum(pesos)
    if not total:
        return 0.0
    media = sum(peso * float(carta.get("valor") or 0) for peso, carta in zip(pesos, cartas)) / total
    return round(media * CARTAS_POR_PACK, 2)


def raridades_suspeitas(cartas, fator=25, minimo_brl=200):
    """Cartas de raridade baixa que valem muito mais que as colegas de raridade.

    Costumam ser cartas especiais classificadas com a raridade errada na fonte,
    o que lhes dá uma chance alta demais. Vão para o relatório, para revisão.
    """
    por_raridade = defaultdict(list)
    for carta in cartas:
        if carta.get("valor_usd") is not None:
            por_raridade[normalizar_raridade(carta.get("raridade"))].append(float(carta["valor"]))
    suspeitas = []
    for carta in cartas:
        raridade = normalizar_raridade(carta.get("raridade"))
        valores = por_raridade.get(raridade, [])
        if raridade not in {"common", "uncommon", "rare", "rare holo", "double rare"} or len(valores) < 4:
            continue
        mediana = statistics.median(valores)
        if carta.get("valor_usd") is not None and carta["valor"] >= minimo_brl and carta["valor"] > fator * mediana:
            suspeitas.append(
                {"carta": carta["id"], "nome": carta.get("nome"), "raridade": carta.get("raridade"),
                 "valor_brl": carta["valor"], "mediana_raridade_brl": round(mediana, 2)}
            )
    return suspeitas


def eh_estimativa_legada(carta):
    raridade = normalizar_raridade(carta.get("raridade"))
    esperado = ESTIMATIVA_LEGADA_BRL.get(raridade, 1.00)
    return abs(float(carta.get("valor") or 0) - esperado) < 0.005


class Estimador:
    """Estimativa por raridade a partir das medianas de mercado."""

    def __init__(self, conjuntos):
        self.global_ = defaultdict(list)
        self.por_colecao = defaultdict(lambda: defaultdict(list))
        for api_id, cartas in conjuntos.items():
            for carta in cartas:
                if carta.get("valor_usd") is None:
                    continue
                raridade = normalizar_raridade(carta.get("raridade"))
                self.global_[raridade].append(float(carta["valor"]))
                self.por_colecao[api_id][raridade].append(float(carta["valor"]))

    def valor(self, api_id, raridade):
        raridade = normalizar_raridade(raridade)
        locais = self.por_colecao.get(api_id, {}).get(raridade, [])
        if len(locais) >= 3:
            return round(statistics.median(locais), 2)
        globais = self.global_.get(raridade, [])
        if len(globais) >= 5:
            return round(statistics.median(globais), 2)
        return float(ESTIMATIVA_RARIDADE_BRL.get(raridade, ESTIMATIVA_PADRAO_BRL))


# ---------------------------------------------------------------------------
# Rede
# ---------------------------------------------------------------------------

def criar_sessao():
    sessao = requests.Session()
    sessao.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
    return sessao


def baixar_json(sessao, url, tentativas=3, timeout=40, params=None):
    ultimo_erro = None
    for tentativa in range(tentativas):
        try:
            resposta = sessao.get(url, timeout=timeout, params=params)
            resposta.raise_for_status()
            return resposta.json()
        except (requests.RequestException, ValueError) as exc:
            ultimo_erro = exc
            time.sleep(1.5 * (tentativa + 1))
    raise AtualizacaoError(f"Falha ao baixar {url}: {ultimo_erro}")


# ---------------------------------------------------------------------------
# Câmbio
# ---------------------------------------------------------------------------

def _taxa_valida(taxa):
    return taxa is not None and 2.0 <= float(taxa) <= 15.0


def _cotacao_awesomeapi(sessao):
    dados = baixar_json(sessao, "https://economia.awesomeapi.com.br/json/last/USD-BRL", tentativas=2)
    item = dados.get("USDBRL") or {}
    return float(item.get("bid")), (item.get("create_date") or "")[:10], "AwesomeAPI"


def _cotacao_frankfurter(sessao):
    dados = baixar_json(
        sessao, "https://api.frankfurter.dev/v1/latest",
        params={"base": "USD", "symbols": "BRL"}, tentativas=2,
    )
    return float(dados["rates"]["BRL"]), dados.get("date") or "", "Frankfurter (BCE)"


def _cotacao_ptax(sessao):
    hoje = date.today()
    inicio = hoje - timedelta(days=10)
    url = (
        "https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata/"
        "CotacaoDolarPeriodo(dataInicial=@dataInicial,dataFinalCotacao=@dataFinalCotacao)"
    )
    params = {
        "@dataInicial": f"'{inicio:%m-%d-%Y}'",
        "@dataFinalCotacao": f"'{hoje:%m-%d-%Y}'",
        "$format": "json",
        "$orderby": "dataHoraCotacao desc",
        "$top": "1",
    }
    dados = baixar_json(sessao, url, params=params, tentativas=2)
    item = (dados.get("value") or [{}])[0]
    return float(item["cotacaoVenda"]), (item.get("dataHoraCotacao") or "")[:10], "PTAX/Banco Central"


def buscar_cotacao(sessao, anterior=None):
    erros = []
    for provedor in (_cotacao_awesomeapi, _cotacao_frankfurter, _cotacao_ptax):
        try:
            taxa, data_cotacao, fonte = provedor(sessao)
            if _taxa_valida(taxa):
                return {"taxa": round(taxa, 4), "data": data_cotacao, "fonte": fonte, "erros": erros}
            erros.append(f"{fonte}: cotação fora do intervalo ({taxa})")
        except (AtualizacaoError, KeyError, TypeError, ValueError, IndexError) as exc:
            erros.append(f"{provedor.__name__}: {exc}")
    anterior = anterior or {}
    taxa = anterior.get("taxa_usd_brl") or 5.0
    return {
        "taxa": float(taxa),
        "data": anterior.get("taxa_data") or "",
        "fonte": f"{anterior.get('taxa_fonte') or 'valor fixo'} (anterior)",
        "erros": erros,
    }


# ---------------------------------------------------------------------------
# Coleções novas
# ---------------------------------------------------------------------------

def _url_https(url):
    if not isinstance(url, str):
        return False
    partes = urlparse(url)
    return partes.scheme == "https" and bool(partes.netloc)


def validar_cartas_remotas(colecao, cartas):
    api_id = colecao["id"]
    if not isinstance(cartas, list) or not cartas:
        raise AtualizacaoError(f"{api_id}: lista de cartas vazia.")
    total = colecao.get("total")
    if isinstance(total, int) and total > 0 and len(cartas) < total:
        raise AtualizacaoError(f"{api_id}: esperadas {total} cartas, recebidas {len(cartas)}.")
    ids = set()
    for carta in cartas:
        card_id = carta.get("id") if isinstance(carta, dict) else None
        if not isinstance(card_id, str) or not card_id.startswith(f"{api_id}-"):
            raise AtualizacaoError(f"{api_id}: carta com ID inválido ({card_id}).")
        if card_id in ids:
            raise AtualizacaoError(f"{api_id}: ID de carta duplicado ({card_id}).")
        ids.add(card_id)
        if not str(carta.get("name") or "").strip():
            raise AtualizacaoError(f"{card_id}: carta sem nome.")
        imagens = carta.get("images") or {}
        if not any(_url_https(imagens.get(chave)) for chave in ("small", "large")):
            raise AtualizacaoError(f"{card_id}: carta sem imagem válida.")


def _ordem_numero(carta):
    numero = str(carta.get("numero") or "")
    partes = re.split(r"(\d+)", numero)
    return tuple((0, int(p)) if p.isdigit() else (1, p.lower()) for p in partes), carta["id"]


def normalizar_cartas_remotas(cartas_api):
    cartas = []
    for carta in cartas_api:
        imagens = carta.get("images") or {}
        raridade = raridade_corrigida(carta)
        imagem = imagens.get("small") if _url_https(imagens.get("small")) else imagens.get("large")
        cartas.append(
            {
                "id": carta["id"],
                "nome": str(carta.get("name")).strip(),
                "numero": str(carta.get("number") or ""),
                "raridade": raridade,
                "imagem": imagem,
                "valor": float(ESTIMATIVA_RARIDADE_BRL.get(normalizar_raridade(raridade), ESTIMATIVA_PADRAO_BRL)),
                "estimado": True,
            }
        )
    cartas.sort(key=_ordem_numero)
    return cartas


def metadados_colecao(colecao):
    imagens = colecao.get("images") or {}
    return {
        "id": colecao["id"],
        "nome": colecao.get("name") or colecao["id"],
        "serie": colecao.get("series"),
        "lancamento": colecao.get("releaseDate"),
        "logo": imagens.get("logo") if _url_https(imagens.get("logo")) else None,
        "simbolo": imagens.get("symbol") if _url_https(imagens.get("symbol")) else None,
    }


def nome_arquivo(api_id):
    return re.sub(r"[^a-zA-Z0-9._-]", "_", api_id) + ".json"


def importar_colecoes_novas(sessao, colecoes, conjuntos, relatorio, log):
    catalogo = baixar_json(sessao, f"{CATALOGO_URL}/sets/en.json")
    if not isinstance(catalogo, list) or not catalogo:
        raise AtualizacaoError("Catálogo de coleções vazio ou inválido.")
    existentes = {item["id"] for item in colecoes}
    novas = [item for item in catalogo if item.get("id") and item["id"] not in existentes]
    relatorio["catalogo_total"] = len(catalogo)
    log(f"Catálogo: {len(catalogo)} coleções, {len(novas)} novas.")

    for item in novas:
        api_id = item["id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", api_id):
            relatorio["falhas"].append({"api_id": api_id, "erro": "ID inválido"})
            continue
        try:
            cartas_api = baixar_json(sessao, f"{CATALOGO_URL}/cards/en/{api_id}.json")
            validar_cartas_remotas(item, cartas_api)
        except AtualizacaoError as exc:
            relatorio["falhas"].append({"api_id": api_id, "erro": str(exc)})
            log(f"  Falha em {api_id}: {exc}")
            continue
        cartas = normalizar_cartas_remotas(cartas_api)
        colecao = metadados_colecao(item)
        colecao["arquivo"] = f"sets/{nome_arquivo(api_id)}"
        colecoes.append(colecao)
        conjuntos[api_id] = {"api_id": api_id, "nome": colecao["nome"], "fonte": "pokemon-tcg-data", "cartas": cartas}
        relatorio["colecoes_novas"].append({"id": api_id, "nome": colecao["nome"], "cartas": len(cartas)})
        log(f"  Nova coleção: {colecao['nome']} ({api_id}), {len(cartas)} cartas.")


# ---------------------------------------------------------------------------
# Preços (TCGCSV / TCGplayer)
# ---------------------------------------------------------------------------

def similaridade_nomes(nome_colecao, nome_grupo):
    alvo = normalizar_texto(nome_colecao)
    grupo = normalizar_nome_grupo(nome_grupo)
    if not alvo or not grupo:
        return 0.0
    if grupo == alvo or grupo in ALIASES_GRUPO.get(alvo, []):
        return 200.0
    tokens_alvo = set(alvo.split())
    tokens_grupo = set(grupo.split())
    comuns = tokens_alvo & tokens_grupo
    if not comuns:
        return 0.0
    pontos = 100.0 * len(comuns) / len(tokens_alvo | tokens_grupo)
    if tokens_alvo <= tokens_grupo or tokens_grupo <= tokens_alvo:
        pontos += 30
    anos_grupo = {m.group(0) for m in ANO_RE.finditer(grupo)}
    anos_alvo = {m.group(0) for m in ANO_RE.finditer(alvo)}
    if anos_alvo and anos_grupo and not (anos_alvo & anos_grupo):
        pontos -= 100
    return pontos


def _data(valor):
    try:
        return datetime.strptime(str(valor)[:10].replace("/", "-"), "%Y-%m-%d").date()
    except ValueError:
        return None


def candidatos_grupo(colecao, grupos, limite=4):
    pontuados = []
    lancamento = _data(colecao.get("lancamento"))
    for grupo in grupos:
        pontos = similaridade_nomes(colecao.get("nome"), grupo.get("name"))
        publicado = _data(grupo.get("publishedOn"))
        if lancamento and publicado and abs((publicado - lancamento).days) <= 10:
            pontos += 20
        if pontos > 0:
            pontuados.append((pontos, grupo))
    pontuados.sort(key=lambda item: (-item[0], item[1].get("groupId") or 0))
    return [grupo for _, grupo in pontuados[:limite]]


def indexar_produtos(produtos):
    indice = defaultdict(list)
    for produto in produtos:
        numero = numero_do_produto(produto)
        if not numero:
            continue
        base, variantes = nome_base_produto(produto.get("name") or produto.get("cleanName"))
        indice[numero].append((produto, base, variantes))
    return indice


def produto_para_carta(carta, indice):
    melhores = []
    for produto, base, variantes in indice.get(normalizar_numero(carta.get("numero")), []):
        nota = compatibilidade_nomes(carta.get("nome"), base, variantes)
        if nota <= 0:
            continue
        melhores.append((-nota, penalidade_variante(variantes), len(base), int(produto.get("productId") or 0), produto))
    if not melhores:
        return None
    melhores.sort(key=lambda item: item[:4])
    return melhores[0][-1]


def contar_correspondencias(cartas, indice):
    return sum(1 for carta in cartas if produto_para_carta(carta, indice) is not None)


PREFERENCIA_COMUM = ("normal", "unlimited", "holofoil", "unlimited holofoil", "reverse holofoil", "1st edition", "1st edition holofoil")
PREFERENCIA_RARA = ("holofoil", "unlimited holofoil", "normal", "unlimited", "reverse holofoil", "1st edition holofoil", "1st edition")


def escolher_preco_usd(precos, raridade):
    """Preço de mercado (média das vendas recentes) da versão mais comum da carta.

    Preços de anúncio (lowPrice/midPrice) sem vendas registradas não são usados:
    em cartas pouco negociadas eles chegam a dezenas de vezes o valor real.
    """
    validos = {}
    for preco in precos:
        try:
            valor = float(preco.get("marketPrice") or 0)
        except (TypeError, ValueError):
            continue
        if valor > 0:
            validos.setdefault(normalizar_texto(preco.get("subTypeName")), valor)
    if not validos:
        return None, None
    raridade = normalizar_raridade(raridade)
    comum = raridade in {"common", "uncommon", "sem raridade"}
    for subtipo in PREFERENCIA_COMUM if comum else PREFERENCIA_RARA:
        if subtipo in validos:
            return round(validos[subtipo], 2), subtipo
    subtipo = min(validos, key=validos.get)
    return round(validos[subtipo], 2), subtipo


class FonteTcgcsv:
    def __init__(self, sessao, log):
        self.sessao = sessao
        self.log = log
        self._produtos = {}
        self._precos = {}
        self.grupos = baixar_json(sessao, f"{TCGCSV_URL}/groups").get("results") or []
        self.grupos_por_id = {int(g["groupId"]): g for g in self.grupos if g.get("groupId")}
        if not self.grupos:
            raise AtualizacaoError("TCGCSV não retornou grupos.")

    def produtos(self, group_id):
        if group_id not in self._produtos:
            dados = baixar_json(self.sessao, f"{TCGCSV_URL}/{group_id}/products")
            self._produtos[group_id] = indexar_produtos(dados.get("results") or [])
        return self._produtos[group_id]

    def precos(self, group_id):
        if group_id not in self._precos:
            dados = baixar_json(self.sessao, f"{TCGCSV_URL}/{group_id}/prices")
            indice = defaultdict(list)
            for preco in dados.get("results") or []:
                indice[int(preco.get("productId") or 0)].append(preco)
            self._precos[group_id] = indice
        return self._precos[group_id]

    def _avaliar(self, colecao, cartas, grupos):
        avaliados = []
        for grupo in grupos:
            group_id = int(grupo["groupId"])
            try:
                acertos = contar_correspondencias(cartas, self.produtos(group_id))
            except AtualizacaoError as exc:
                self.log(f"  {colecao['id']}: falha ao ler grupo {group_id}: {exc}")
                continue
            avaliados.append((acertos, similaridade_nomes(colecao.get("nome"), grupo.get("name")), group_id, grupo))
        return avaliados

    def escolher_grupos(self, colecao, cartas, grupos_anteriores=None):
        """Devolve [(group_id, correspondências)], principal primeiro."""
        api_id = colecao["id"]
        fixos = [
            self.grupos_por_id[int(group_id)]
            for group_id in (GRUPOS_MANUAIS.get(api_id) or grupos_anteriores or [])
            if int(group_id) in self.grupos_por_id
        ]
        if fixos:
            escolhidos = [
                (group_id, acertos)
                for acertos, _, group_id, _ in self._avaliar(colecao, cartas, fixos)
                if acertos > 0
            ]
            if escolhidos or GRUPOS_MANUAIS.get(api_id):
                return escolhidos
            # A associação anterior deixou de funcionar: procura de novo.

        avaliados = self._avaliar(colecao, cartas, candidatos_grupo(colecao, self.grupos))
        if not avaliados:
            return []
        avaliados.sort(key=lambda item: (-item[0], -item[1], item[2]))
        acertos, _, principal, grupo_principal = avaliados[0]
        minimo = max(1, int(len(cartas) * 0.3))
        if acertos < minimo:
            return []
        escolhidos = [(principal, acertos)]

        # Subconjuntos publicados em grupo separado no TCGplayer (ex.: Radiant
        # Collection de Generations) completam as cartas que ficaram sem preço.
        nome_principal = normalizar_nome_grupo(grupo_principal.get("name"))
        indice_principal = self.produtos(principal)
        restantes = [c for c in cartas if produto_para_carta(c, indice_principal) is None]
        if restantes:
            for grupo in self.grupos:
                nome = normalizar_nome_grupo(grupo.get("name"))
                group_id = int(grupo["groupId"])
                if group_id == principal or not nome.startswith(nome_principal + " "):
                    continue
                if not re.search(r"radiant collection|shiny vault|trainer gallery|galarian gallery", nome):
                    continue
                extra = contar_correspondencias(restantes, self.produtos(group_id))
                if extra and extra >= len(restantes) * 0.5:
                    escolhidos.append((group_id, extra))
        return escolhidos

    def precificar(self, cartas, grupos):
        resultado = {}
        for group_id, _ in grupos:
            indice = self.produtos(group_id)
            precos = self.precos(group_id)
            for carta in cartas:
                if carta["id"] in resultado:
                    continue
                produto = produto_para_carta(carta, indice)
                if produto is None:
                    continue
                usd, subtipo = escolher_preco_usd(precos.get(int(produto["productId"]), []), carta.get("raridade"))
                if usd is not None:
                    resultado[carta["id"]] = {"usd": usd, "subtipo": subtipo, "produto": produto.get("productId")}
        return resultado


# ---------------------------------------------------------------------------
# Leitura e escrita
# ---------------------------------------------------------------------------

def ler_json(caminho, padrao=None):
    try:
        with caminho.open("r", encoding="utf-8") as arquivo:
            return json.load(arquivo)
    except (OSError, ValueError):
        return padrao


def gravar_json(caminho, dados, compacto=True):
    caminho.parent.mkdir(parents=True, exist_ok=True)
    temporario = caminho.with_suffix(caminho.suffix + ".tmp")
    with temporario.open("w", encoding="utf-8", newline="\n") as arquivo:
        if compacto:
            json.dump(dados, arquivo, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(dados, arquivo, ensure_ascii=False, indent=2)
            arquivo.write("\n")
    temporario.replace(caminho)


def ordenar_colecoes(colecoes):
    """Mais recentes primeiro; no mesmo dia, ordem alfabética."""
    colecoes.sort(key=lambda colecao: colecao.get("nome") or "")
    colecoes.sort(key=lambda colecao: str(colecao.get("lancamento") or ""), reverse=True)


# ---------------------------------------------------------------------------
# Execução
# ---------------------------------------------------------------------------

def atualizar(usar_precos=True, buscar_colecoes=True, log=print):
    indice_path = DATA_DIR / "collections.json"
    indice = ler_json(indice_path)
    if not indice or not isinstance(indice.get("colecoes"), list):
        raise AtualizacaoError(f"Arquivo inválido: {indice_path}")

    colecoes = indice["colecoes"]
    conjuntos = {}
    for colecao in colecoes:
        dados = ler_json(DATA_DIR / colecao["arquivo"]) if colecao.get("arquivo") else None
        if dados and dados.get("cartas"):
            conjuntos[colecao["id"]] = dados

    agora = datetime.now(timezone.utc)
    relatorio = {
        "gerado_em": agora.isoformat(timespec="seconds"),
        "colecoes_novas": [],
        "falhas": [],
        "sem_preco_de_mercado": [],
        "grupos_tcgplayer": {},
        "maiores_valores": [],
        "possiveis_raridades_erradas": [],
    }
    sessao = criar_sessao()

    if buscar_colecoes:
        try:
            importar_colecoes_novas(sessao, colecoes, conjuntos, relatorio, log)
        except AtualizacaoError as exc:
            relatorio["falhas"].append({"etapa": "colecoes", "erro": str(exc)})
            log(f"Não foi possível verificar coleções novas: {exc}")

    cotacao = buscar_cotacao(sessao, indice)
    taxa = cotacao["taxa"]
    relatorio["cambio"] = cotacao
    log(f"Câmbio: US$ 1 = R$ {taxa:.4f} ({cotacao['fonte']} {cotacao['data']}).")

    fonte = None
    if usar_precos:
        try:
            fonte = FonteTcgcsv(sessao, log)
            log(f"TCGCSV: {len(fonte.grupos)} grupos Pokémon.")
        except AtualizacaoError as exc:
            relatorio["falhas"].append({"etapa": "precos", "erro": str(exc)})
            log(f"Preços de mercado indisponíveis; mantendo os anteriores: {exc}")

    precos_por_colecao = {}
    if fonte is not None:
        for posicao, colecao in enumerate(colecoes, start=1):
            dados = conjuntos.get(colecao["id"])
            if not dados:
                continue
            cartas = dados["cartas"]
            try:
                grupos = fonte.escolher_grupos(colecao, cartas, dados.get("tcgplayer_grupos"))
                precos = fonte.precificar(cartas, grupos) if grupos else {}
            except AtualizacaoError as exc:
                relatorio["falhas"].append({"api_id": colecao["id"], "erro": str(exc)})
                log(f"[{posicao}/{len(colecoes)}] {colecao['nome']}: falha ({exc}).")
                continue
            precos_por_colecao[colecao["id"]] = precos
            dados["tcgplayer_grupos"] = [gid for gid, _ in grupos]
            relatorio["grupos_tcgplayer"][colecao["id"]] = [
                {"groupId": gid, "nome": fonte.grupos_por_id[gid].get("name"), "cartas": acertos}
                for gid, acertos in grupos
            ]
            log(f"[{posicao}/{len(colecoes)}] {colecao['nome']}: {len(precos)}/{len(cartas)} cartas com preço.")

    # Corrige raridades, aplica os preços de mercado e o câmbio.
    for api_id, dados in conjuntos.items():
        precos = precos_por_colecao.get(api_id)
        for carta in dados["cartas"]:
            carta["raridade"] = raridade_corrigida(carta)
            legado_estimado = "valor_usd" not in carta and "estimado" not in carta and eh_estimativa_legada(carta)
            if precos is not None:
                # A coleção foi consultada agora: o preço de mercado é o atual ou nenhum.
                if carta["id"] in precos:
                    carta["valor_usd"] = precos[carta["id"]]["usd"]
                else:
                    carta.pop("valor_usd", None)
                    carta["estimado"] = True
            if carta.get("valor_usd") is not None:
                carta["valor"] = round(float(carta["valor_usd"]) * taxa, 2)
                carta.pop("estimado", None)
            elif legado_estimado:
                carta["estimado"] = True

    # Estimativas para as cartas sem preço de mercado.
    estimador = Estimador({api_id: dados["cartas"] for api_id, dados in conjuntos.items()})
    for api_id, dados in conjuntos.items():
        for carta in dados["cartas"]:
            if carta.get("estimado"):
                carta["valor"] = estimador.valor(api_id, carta.get("raridade"))

    # Chances, estatísticas e arquivos.
    total_cartas = 0
    total_mercado = 0
    destaques = []
    for colecao in colecoes:
        dados = conjuntos.get(colecao["id"])
        if not dados:
            colecao["arquivo"] = None
            continue
        cartas = dados["cartas"]
        chances = estimar_chances(cartas)
        for carta in cartas:
            carta["chance"] = chances[carta["id"]]
        com_mercado = sum(1 for carta in cartas if carta.get("valor_usd") is not None)
        total_cartas += len(cartas)
        total_mercado += com_mercado
        topo = max(cartas, key=lambda carta: float(carta.get("valor") or 0))
        colecao["total"] = len(cartas)
        colecao["cobertura_precos"] = round(100 * com_mercado / len(cartas))
        colecao["valor_esperado_pack"] = valor_esperado_por_pack(cartas) if pack_modelado(cartas) else None
        relatorio["possiveis_raridades_erradas"].extend(
            {"colecao": colecao["id"], **item} for item in raridades_suspeitas(cartas)
        )
        colecao["destaque"] = {"nome": topo["nome"], "valor": topo["valor"], "estimado": bool(topo.get("estimado"))}
        colecao["arquivo"] = f"sets/{nome_arquivo(colecao['id'])}"
        if fonte is not None and not precos_por_colecao.get(colecao["id"]):
            relatorio["sem_preco_de_mercado"].append(colecao["id"])
        destaques.append((topo["valor"], colecao["nome"], topo["nome"]))
        dados["nome"] = colecao["nome"]
        if usar_precos and fonte is not None:
            dados["precos_atualizados_em"] = agora.date().isoformat()
        gravar_json(DATA_DIR / colecao["arquivo"], dados)

    ordenar_colecoes(colecoes)
    indice.update(
        {
            "gerado_em": agora.isoformat(),
            "taxa_usd_brl": taxa,
            "taxa_fonte": cotacao["fonte"],
            "taxa_data": cotacao["data"],
            "fonte_precos": "TCGplayer (via TCGCSV), convertido para real",
            "total": len(colecoes),
            "colecoes": colecoes,
        }
    )
    if fonte is not None:
        indice["precos_atualizados_em"] = agora.date().isoformat()
    gravar_json(indice_path, indice)

    destaques.sort(reverse=True)
    relatorio.update(
        {
            "colecoes": len(colecoes),
            "cartas": total_cartas,
            "cartas_com_preco_de_mercado": total_mercado,
            "cobertura_percentual": round(100 * total_mercado / max(total_cartas, 1), 1),
            "maiores_valores": [
                {"colecao": colecao, "carta": carta, "valor_brl": valor}
                for valor, colecao, carta in destaques[:10]
            ],
        }
    )
    gravar_json(RELATORIO_PATH, relatorio, compacto=False)
    log(
        f"Concluído: {len(colecoes)} coleções, {total_cartas} cartas, "
        f"{total_mercado} com preço de mercado ({relatorio['cobertura_percentual']}%)."
    )
    return relatorio


def resumo_markdown(relatorio):
    linhas = [
        "## Atualização do Vale Abrir?",
        "",
        f"- Coleções: **{relatorio.get('colecoes')}** ({len(relatorio['colecoes_novas'])} novas)",
        f"- Cartas com preço de mercado: **{relatorio.get('cartas_com_preco_de_mercado')}** de "
        f"{relatorio.get('cartas')} ({relatorio.get('cobertura_percentual')}%)",
        f"- Câmbio: US$ 1 = R$ {relatorio['cambio']['taxa']:.4f} ({relatorio['cambio']['fonte']})",
    ]
    for item in relatorio["colecoes_novas"]:
        linhas.append(f"- Nova: {item['nome']} ({item['id']}), {item['cartas']} cartas")
    if relatorio["sem_preco_de_mercado"]:
        linhas.append(f"- Sem preço de mercado: {', '.join(relatorio['sem_preco_de_mercado'])}")
    for falha in relatorio["falhas"]:
        linhas.append(f"- Falha: {falha}")
    return "\n".join(linhas) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Atualiza coleções, câmbio e preços do site estático.")
    parser.add_argument("--sem-precos", action="store_true", help="Não consulta preços de mercado.")
    parser.add_argument("--sem-colecoes", action="store_true", help="Não procura coleções novas.")
    parser.add_argument("--resumo", help="Arquivo Markdown que recebe um resumo da execução.")
    args = parser.parse_args()

    relatorio = atualizar(
        usar_precos=not args.sem_precos,
        buscar_colecoes=not args.sem_colecoes,
        log=lambda mensagem: print(mensagem, flush=True),
    )
    if args.resumo:
        with open(args.resumo, "a", encoding="utf-8") as arquivo:
            arquivo.write(resumo_markdown(relatorio))
    return 0


if __name__ == "__main__":
    sys.exit(main())
