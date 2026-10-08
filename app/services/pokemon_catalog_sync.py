"""Importacao incremental do catalogo publico pokemon-tcg-data, preservando dados locais."""

import re
import time
from urllib.parse import urlparse

import requests

from app import db
from app.models import CartaPokemon, ColecaoPokemon
from app.services.pokemon_api import (
    PokemonAPIError,
    importar_cartas_da_colecao,
    importar_colecoes,
)
from app.services.pokemon_pack_builder import criar_ou_atualizar_pack_da_colecao


CATALOGO_BASE_URL = "https://raw.githubusercontent.com/PokemonTCG/pokemon-tcg-data/master"
# A fonte JSON classifica estas variantes como Common; o catalogo de referencia
# identifica as tres como RGB Rare: https://scrydex.com/pokemon/expansions/30th-celebration/me55
RARIDADES_CORRIGIDAS = {"me55-R": "RGB Rare", "me55-G": "RGB Rare", "me55-B": "RGB Rare"}


def _baixar_json(caminho):
    url = f"{CATALOGO_BASE_URL}/{caminho}"
    for tentativa in range(3):
        try:
            resposta = requests.get(url, timeout=35)
            resposta.raise_for_status()
            return resposta.json()
        except (requests.RequestException, ValueError) as exc:
            if tentativa == 2:
                raise PokemonAPIError(f"Falha ao baixar {caminho}: {exc}") from exc
            time.sleep(tentativa + 1)


def _validar_catalogo(colecoes):
    if not isinstance(colecoes, list) or not colecoes:
        raise PokemonAPIError("Catalogo de colecoes vazio ou invalido.")
    ids = set()
    for colecao in colecoes:
        api_id = colecao.get("id") if isinstance(colecao, dict) else None
        if not isinstance(api_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", api_id):
            raise PokemonAPIError("Catalogo contem colecao com ID invalido.")
        if api_id in ids:
            raise PokemonAPIError(f"ID de colecao duplicado no catalogo: {api_id}.")
        ids.add(api_id)


def _imagem_valida(url):
    if not isinstance(url, str):
        return False
    partes = urlparse(url)
    return partes.scheme == "https" and bool(partes.netloc)


def _validar_cartas(colecao, cartas):
    api_id = colecao["id"]
    total = colecao.get("total")
    if not isinstance(total, int) or isinstance(total, bool) or total <= 0:
        raise PokemonAPIError(f"Total de cartas invalido para {api_id}.")
    if not isinstance(cartas, list) or len(cartas) != total:
        recebido = len(cartas) if isinstance(cartas, list) else 0
        raise PokemonAPIError(f"{api_id}: esperadas {total} cartas, recebidas {recebido}.")

    ids = set()
    for carta in cartas:
        card_id = carta.get("id") if isinstance(carta, dict) else None
        if (
            not isinstance(card_id, str)
            or not card_id.startswith(f"{api_id}-")
            or not card_id[len(api_id) + 1:].strip()
        ):
            raise PokemonAPIError(f"Carta com ID invalido para {api_id}: {card_id}.")
        if card_id in ids:
            raise PokemonAPIError(f"ID de carta duplicado: {card_id}.")
        ids.add(card_id)
        nome = carta.get("name")
        numero = carta.get("number")
        if not isinstance(nome, str) or not nome.strip():
            raise PokemonAPIError(f"Carta {card_id} sem nome valido.")
        if (
            not isinstance(numero, (str, int))
            or isinstance(numero, bool)
            or not str(numero).strip()
        ):
            raise PokemonAPIError(f"Carta {card_id} sem numero valido.")
        set_dados = carta.get("set")
        if set_dados and (
            not isinstance(set_dados, dict) or set_dados.get("id") not in {None, api_id}
        ):
            raise PokemonAPIError(f"Carta {card_id} pertence a outra colecao.")
        imagens = carta.get("images")
        if not isinstance(imagens, dict):
            raise PokemonAPIError(f"Carta {card_id} sem imagens validas.")
        urls = [imagens.get("small"), imagens.get("large")]
        presentes = [url for url in urls if url]
        if not presentes or not all(_imagem_valida(url) for url in presentes):
            raise PokemonAPIError(f"Carta {card_id} sem imagens validas.")

    if db.session.execute(
        db.select(CartaPokemon.api_id).where(CartaPokemon.api_id.in_(ids)).limit(1)
    ).first():
        raise PokemonAPIError(f"{api_id}: uma carta ja pertence ao catalogo local.")


def importar_novas_colecoes(progresso=None):
    """Baixa cartas apenas para IDs ausentes; cada colecao e pack sao atomicos.

    Colecoes locais nunca sao alteradas, mesmo se tiverem menos cartas que a
    fonte remota. Falhas nao cadastram colecoes parciais, permitindo nova tentativa.
    """
    informar = progresso or (lambda mensagem: None)
    colecoes = _baixar_json("sets/en.json")
    _validar_catalogo(colecoes)
    ids_locais = set(db.session.execute(db.select(ColecaoPokemon.api_id)).scalars())
    novas = [colecao for colecao in colecoes if colecao["id"] not in ids_locais]
    resumo = {
        "total_catalogo": len(colecoes),
        "colecoes_existentes": len(colecoes) - len(novas),
        "colecoes_criadas": 0,
        "cartas_criadas": 0,
        "packs_criados": 0,
        "falhas": [],
    }
    informar(f"Catalogo: {len(colecoes)} colecoes; {len(novas)} novas para importar.")

    for item in novas:
        api_id = item["id"]
        try:
            cartas = _baixar_json(f"cards/en/{api_id}.json")
            _validar_cartas(item, cartas)
            cartas = [
                dict(carta, rarity=RARIDADES_CORRIGIDAS[carta["id"]])
                if carta["id"] in RARIDADES_CORRIGIDAS else carta
                for carta in cartas
            ]
            # Os importadores apenas fazem flush. O builder confirma a colecao,
            # suas cartas e o pack juntos; qualquer erro anterior permite rollback.
            importar_colecoes(colecoes_api=[item], commit=False)
            colecao = ColecaoPokemon.query.filter_by(api_id=api_id).one()
            resumo_cartas = importar_cartas_da_colecao(
                colecao, cartas_api=cartas, atualizar_precos_brasil=False, commit=False,
            )
            _, criado = criar_ou_atualizar_pack_da_colecao(
                colecao, consultar_precos_externos=False,
            )
        except Exception as exc:
            db.session.rollback()
            # Objetos recarregados apos flush podem permanecer expirados mesmo
            # quando seus INSERTs foram revertidos. Descarte esse estado local.
            db.session.expunge_all()
            resumo["falhas"].append({"api_id": api_id, "erro": str(exc)})
            informar(f"Falha em {api_id}: {exc}")
        else:
            resumo["colecoes_criadas"] += 1
            resumo["cartas_criadas"] += resumo_cartas["criadas"]
            resumo["packs_criados"] += int(criado)
            informar(f"Importada {api_id}: {resumo_cartas['criadas']} cartas e pack pronto.")

    return resumo
