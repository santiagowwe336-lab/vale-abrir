import unittest
from decimal import Decimal
from unittest.mock import patch

from flask import Flask

from app import db
from app.models import Carta, CartaPokemon, ColecaoPokemon, Pack
from app.services import pokemon_catalog_sync as sync
from app.services.pokemon_api import PokemonAPIError


def colecao(api_id="new1", total=2):
    return {
        "id": api_id, "name": f"Colecao {api_id}", "series": "Nova serie",
        "total": total, "printedTotal": total, "releaseDate": "2026/10/01",
    }


def cartas(api_id="new1", total=2):
    return [
        {
            "id": f"{api_id}-{numero}", "name": f"Carta {numero}",
            "number": str(numero), "rarity": "Common",
            "images": {
                "small": f"https://images.pokemontcg.io/{api_id}/{numero}.png",
                "large": f"https://images.pokemontcg.io/{api_id}/{numero}_hires.png",
            },
            "set": {"id": api_id, "printedTotal": total},
        }
        for numero in range(1, total + 1)
    ]


class CatalogSyncTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
        )
        db.init_app(self.app)
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        self.currency = patch(
            "app.services.pokemon_pack_builder._cotacao_usd_para_brl", return_value=None,
        )
        self.currency.start()
        self.no_network = patch("requests.get", side_effect=AssertionError("Teste offline"))
        self.no_network.start()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.context.pop()
        self.currency.stop()
        self.no_network.stop()

    def baixar(self, catalogo, por_id):
        dados = {"sets/en.json": catalogo}
        dados.update({f"cards/en/{api_id}.json": lote for api_id, lote in por_id.items()})
        return patch.object(sync, "_baixar_json", side_effect=lambda path: dados[path])

    def test_importa_apenas_ausentes_e_reexecucao_preserva_existentes(self):
        antiga = ColecaoPokemon(api_id="old", nome="Nome local", total_cartas=99)
        pack_antigo = Pack(
            nome="Pack personalizado", descricao="[pokemon_api_id=old]", jogo="Pokemon",
            preco_pack=Decimal("23.50"),
            cartas=[Carta(nome="Carta manual", valor_estimado=Decimal("42.00"))],
        )
        db.session.add_all([antiga, pack_antigo])
        db.session.commit()
        carta_manual_id = pack_antigo.cartas[0].id
        catalogo = [colecao("old", 1), colecao()]
        with self.baixar(catalogo, {"new1": cartas()}) as baixar:
            resumo = sync.importar_novas_colecoes()
            self.assertEqual(resumo["colecoes_criadas"], 1)
            self.assertEqual(resumo["cartas_criadas"], 2)
            self.assertEqual(resumo["packs_criados"], 1)
            self.assertEqual(resumo["falhas"], [])
            self.assertEqual([call.args[0] for call in baixar.call_args_list], [
                "sets/en.json", "cards/en/new1.json",
            ])
            pack_novo = Pack.query.filter(Pack.descricao.contains("[pokemon_api_id=new1]")).one()
            self.assertEqual({c.external_card_id for c in pack_novo.cartas}, {"new1-1", "new1-2"})
            self.assertTrue(all(c.imagem_url for c in pack_novo.cartas))
            self.assertTrue(all(c.chance_aparicao > 0 for c in pack_novo.cartas))
            ids_cartas_pack = [c.id for c in pack_novo.cartas]

            baixar.reset_mock()
            segunda = sync.importar_novas_colecoes()
            self.assertEqual(segunda["colecoes_criadas"], 0)
            self.assertEqual(segunda["packs_criados"], 0)
            baixar.assert_called_once_with("sets/en.json")
            self.assertEqual([c.id for c in pack_novo.cartas], ids_cartas_pack)

        self.assertEqual(antiga.nome, "Nome local")
        self.assertEqual(antiga.total_cartas, 99)
        self.assertEqual(len(antiga.cartas), 0)
        self.assertEqual(pack_antigo.preco_pack, Decimal("23.50"))
        self.assertEqual(pack_antigo.cartas[0].id, carta_manual_id)
        self.assertEqual(pack_antigo.cartas[0].valor_estimado, Decimal("42.00"))

    def test_dados_incompletos_duplicados_e_imagens_invalidas_nao_cadastram(self):
        duplicadas = cartas()
        duplicadas[1]["id"] = duplicadas[0]["id"]
        sem_imagem = cartas()
        sem_imagem[1]["images"] = {}
        imagem_invalida = cartas()
        imagem_invalida[1]["images"]["small"] = "javascript:alert(1)"
        imagem_http = cartas()
        imagem_http[1]["images"]["small"] = "http://images.pokemontcg.io/new1/2.png"
        outro_set = cartas()
        outro_set[0]["set"]["id"] = "old"
        sem_nome = cartas()
        sem_nome[0]["name"] = " "
        sem_numero = cartas()
        sem_numero[0]["number"] = ""
        sem_sufixo = cartas()
        sem_sufixo[0]["id"] = "new1-"
        for nome, lote in (
            ("incompleta", cartas()[:1]), ("duplicadas", duplicadas),
            ("sem imagem", sem_imagem), ("imagem invalida", imagem_invalida),
            ("imagem http", imagem_http), ("outra colecao", outro_set),
            ("sem nome", sem_nome), ("sem numero", sem_numero),
            ("sem sufixo", sem_sufixo),
        ):
            with self.subTest(nome=nome), self.baixar([colecao()], {"new1": lote}):
                resumo = sync.importar_novas_colecoes()
                self.assertEqual(len(resumo["falhas"]), 1)
                self.assertEqual(ColecaoPokemon.query.count(), 0)
                self.assertEqual(CartaPokemon.query.count(), 0)
                self.assertEqual(Pack.query.count(), 0)

    def test_erro_ao_construir_pack_reverte_colecao_e_cartas_e_permite_reexecucao(self):
        with self.baixar([colecao()], {"new1": cartas()}), patch(
            "app.services.pokemon_pack_builder._valor_estimado_brl",
            side_effect=[(Decimal("1"), "Estimativa"), ValueError("Falha simulada")],
        ):
            resumo = sync.importar_novas_colecoes()
        self.assertEqual(resumo["colecoes_criadas"], 0)
        self.assertEqual(resumo["falhas"][0]["api_id"], "new1")
        self.assertEqual(ColecaoPokemon.query.count(), 0)
        self.assertEqual(CartaPokemon.query.count(), 0)
        self.assertEqual(Pack.query.count(), 0)
        self.assertEqual(Carta.query.count(), 0)

        with self.baixar([colecao()], {"new1": cartas()}):
            resumo = sync.importar_novas_colecoes()
        self.assertEqual(resumo["colecoes_criadas"], 1)
        self.assertEqual(resumo["falhas"], [])

    def test_falha_de_uma_colecao_nao_impede_a_proxima(self):
        catalogo = [colecao("new1"), colecao("new2")]
        with self.baixar(catalogo, {"new1": [], "new2": cartas("new2")}):
            resumo = sync.importar_novas_colecoes()
        self.assertEqual(resumo["colecoes_criadas"], 1)
        self.assertEqual(resumo["cartas_criadas"], 2)
        self.assertEqual(resumo["falhas"][0]["api_id"], "new1")
        self.assertIsNone(ColecaoPokemon.query.filter_by(api_id="new1").first())
        self.assertIsNotNone(ColecaoPokemon.query.filter_by(api_id="new2").first())

    def test_catalogo_duplicado_falha_antes_de_importar(self):
        with self.baixar([colecao(), colecao()], {}):
            with self.assertRaises(PokemonAPIError):
                sync.importar_novas_colecoes()
        self.assertEqual(ColecaoPokemon.query.count(), 0)

    def test_corrige_raridade_das_tres_variantes_rgb_sem_alterar_json(self):
        lote = cartas("me55", total=3)
        for carta, numero in zip(lote, ("R", "G", "B")):
            carta["id"] = f"me55-{numero}"
            carta["number"] = numero
        with self.baixar([colecao("me55", total=3)], {"me55": lote}):
            resumo = sync.importar_novas_colecoes()
        self.assertEqual(resumo["falhas"], [])
        self.assertEqual({c.raridade for c in CartaPokemon.query.all()}, {"RGB Rare"})
        self.assertEqual({c.raridade for c in Carta.query.all()}, {"RGB Rare"})
        self.assertTrue(all(carta["rarity"] == "Common" for carta in lote))

    def test_cli_retorna_erro_quando_ha_pendencias(self):
        import importar_pokemon

        resumo = {"colecoes_criadas": 0, "cartas_criadas": 0, "packs_criados": 0,
                  "falhas": [{"api_id": "new1", "erro": "Falha simulada"}]}
        with patch("sys.argv", ["importar_pokemon.py", "--novas-colecoes"]), patch.object(
            importar_pokemon, "create_app", return_value=self.app,
        ), patch.object(importar_pokemon, "importar_novas_colecoes", return_value=resumo), patch("builtins.print"):
            with self.assertRaises(SystemExit) as erro:
                importar_pokemon.main()
        self.assertIn("new1", str(erro.exception))
        self.assertNotEqual(erro.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
