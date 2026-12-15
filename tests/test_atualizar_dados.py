import unittest

import atualizar_dados as ad


def produto(product_id, nome, numero, group_id=1):
    return {
        "productId": product_id,
        "name": nome,
        "groupId": group_id,
        "extendedData": [{"name": "Number", "displayName": "Card Number", "value": numero}],
    }


class NormalizacaoTest(unittest.TestCase):
    def test_numeros(self):
        self.assertEqual(ad.normalizar_numero("003/103"), "3")
        self.assertEqual(ad.normalizar_numero("3"), "3")
        self.assertEqual(ad.normalizar_numero("TG01/TG30"), "tg1")
        self.assertEqual(ad.normalizar_numero("TG01"), "tg1")
        self.assertEqual(ad.normalizar_numero("SWSH001"), "swsh1")
        self.assertEqual(ad.normalizar_numero("RC1"), "rc1")
        self.assertEqual(ad.normalizar_numero("SV-P 001"), "svp1")
        self.assertEqual(ad.normalizar_numero("0"), "0")
        self.assertEqual(ad.normalizar_numero("B"), "b")

    def test_nome_produto(self):
        self.assertEqual(ad.nome_base_produto("Aarune - 139/103"), ("aarune", []))
        self.assertEqual(
            ad.nome_base_produto("Legendary Pyroduct - 094/103 (Left)"),
            ("legendary pyroduct", ["left"]),
        )
        self.assertEqual(ad.nome_base_produto("N's Zekrom"), ("ns zekrom", []))

    def test_nome_grupo_sem_prefixo(self):
        self.assertEqual(ad.normalizar_nome_grupo("ME06: Delta Reign"), "delta reign")
        self.assertEqual(ad.normalizar_nome_grupo("SV: Black Bolt"), "black bolt")
        self.assertEqual(ad.normalizar_nome_grupo("SM - Guardians Rising"), "guardians rising")
        self.assertEqual(
            ad.normalizar_nome_grupo("EX Trainer Kit 1: Latias & Latios"),
            "ex trainer kit 1 latias and latios",
        )

    def test_compatibilidade(self):
        self.assertEqual(ad.compatibilidade_nomes("Raikou ex", "raikou ex"), 3)
        self.assertEqual(ad.compatibilidade_nomes("Nidoran ♀", "nidoran f"), 2)
        self.assertEqual(ad.compatibilidade_nomes("Pikachu", "charizard"), 0)


class GrupoTest(unittest.TestCase):
    def test_similaridade(self):
        self.assertEqual(ad.similaridade_nomes("Delta Reign", "ME06: Delta Reign"), 200)
        self.assertEqual(ad.similaridade_nomes("Base", "Base Set"), 200)
        mesmo_ano = ad.similaridade_nomes("McDonald's Collection 2019", "McDonald's Promos 2019")
        outro_ano = ad.similaridade_nomes("McDonald's Collection 2019", "McDonald's Promos 2018")
        self.assertGreater(mesmo_ano, outro_ano)
        self.assertLessEqual(outro_ano, 0)

    def test_candidatos_preferem_nome_exato(self):
        grupos = [
            {"groupId": 1, "name": "Base Set (Shadowless)", "publishedOn": "2026-12-14T20:00:00"},
            {"groupId": 2, "name": "Base Set", "publishedOn": "2026-12-14T20:00:00"},
            {"groupId": 3, "name": "Base Set 2", "publishedOn": "2026-12-14T20:00:00"},
        ]
        colecao = {"id": "base1", "nome": "Base", "lancamento": "1999/01/09"}
        self.assertEqual(ad.candidatos_grupo(colecao, grupos)[0]["groupId"], 2)


class ProdutoTest(unittest.TestCase):
    def setUp(self):
        self.indice = ad.indexar_produtos(
            [
                produto(10, "Pikachu ex - 057/191", "057/191"),
                produto(11, "Pikachu ex - 057/191 (Poke Ball Pattern)", "057/191"),
                produto(12, "Virizion", "009/103"),
                produto(13, "Booster Box", ""),
            ]
        )

    def test_produto_base_vence_variante(self):
        carta = {"id": "x-57", "nome": "Pikachu ex", "numero": "57"}
        self.assertEqual(ad.produto_para_carta(carta, self.indice)["productId"], 10)

    def test_nome_diferente_no_mesmo_numero_nao_casa(self):
        carta = {"id": "x-9", "nome": "Charizard", "numero": "9"}
        self.assertIsNone(ad.produto_para_carta(carta, self.indice))


class PrecoTest(unittest.TestCase):
    precos = [
        {"subTypeName": "Normal", "marketPrice": 0.12},
        {"subTypeName": "Reverse Holofoil", "marketPrice": 0.40},
        {"subTypeName": "Holofoil", "marketPrice": None, "midPrice": 9.0, "lowPrice": 2.0},
    ]

    def test_comum_usa_normal(self):
        self.assertEqual(ad.escolher_preco_usd(self.precos, "Common"), (0.12, "normal"))

    def test_rara_usa_holo(self):
        precos = self.precos + [{"subTypeName": "Holofoil", "marketPrice": 3.5}]
        self.assertEqual(ad.escolher_preco_usd(precos, "Rare Holo"), (3.5, "holofoil"))

    def test_preco_de_anuncio_sem_vendas_e_ignorado(self):
        # O holo só tem anúncios (sem marketPrice): usa a versão com vendas.
        self.assertEqual(ad.escolher_preco_usd(self.precos, "Rare Holo"), (0.12, "normal"))
        self.assertEqual(
            ad.escolher_preco_usd([{"subTypeName": "Holofoil", "lowPrice": 18500, "midPrice": 29250}], "Rare Holo Star"),
            (None, None),
        )

    def test_sem_precos(self):
        self.assertEqual(ad.escolher_preco_usd([{"subTypeName": "Normal"}], "Rare"), (None, None))


class ChancesTest(unittest.TestCase):
    def test_mega_hyper_rare_e_mais_rara_que_sir(self):
        cartas = (
            [{"id": f"c{i}", "raridade": "Common"} for i in range(50)]
            + [{"id": f"s{i}", "raridade": "Special Illustration Rare"} for i in range(6)]
            + [{"id": "m1", "raridade": "Mega Hyper Rare"}]
        )
        chances = ad.estimar_chances(cartas)
        self.assertLess(chances["m1"], chances["s0"])

    def test_mega_attack_rare_com_sublinhado(self):
        chances = ad.estimar_chances([{"id": "a", "raridade": "MEGA_ATTACK_RARE"}, {"id": "b", "raridade": "Common"}])
        self.assertEqual(chances["a"], 1.0)

    def test_valor_esperado(self):
        cartas = [{"valor": 1.0, "chance": 3}, {"valor": 10.0, "chance": 1}]
        self.assertEqual(ad.valor_esperado_por_pack(cartas), round(6 * (3 + 10) / 4, 2))


class EstimadorTest(unittest.TestCase):
    def test_mediana_da_colecao_e_do_catalogo(self):
        conjuntos = {
            "a": [{"raridade": "Rare", "valor": v, "valor_usd": 1} for v in (1.0, 2.0, 3.0)],
            "b": [{"raridade": "Ultra Rare", "valor": v, "valor_usd": 1} for v in (10.0, 20.0, 30.0, 40.0, 50.0)],
        }
        estimador = ad.Estimador(conjuntos)
        self.assertEqual(estimador.valor("a", "Rare"), 2.0)
        self.assertEqual(estimador.valor("a", "Ultra Rare"), 30.0)
        self.assertEqual(estimador.valor("a", "Rare Holo Star"), 300.0)

    def test_estimativa_legada(self):
        self.assertTrue(ad.eh_estimativa_legada({"raridade": "Mega Hyper Rare", "valor": 1.0}))
        self.assertFalse(ad.eh_estimativa_legada({"raridade": "Rare", "valor": 1.14}))


class RaridadeTest(unittest.TestCase):
    def test_correcoes(self):
        self.assertEqual(ad.raridade_corrigida({"id": "me55-R", "raridade": "Common"}), "RGB Rare")
        self.assertEqual(ad.raridade_corrigida({"id": "zsv10pt5-171", "raridade": "Rare"}), "Special Illustration Rare")
        self.assertEqual(ad.raridade_corrigida({"id": "pl4-SH11", "numero": "SH11", "raridade": "Rare"}), "Rare Secret")
        self.assertEqual(ad.raridade_corrigida({"id": "sv1-1", "numero": "1", "raridade": "Common"}), "Common")

    def test_pack_modelado(self):
        self.assertTrue(ad.pack_modelado([{"raridade": "Common"}, {"raridade": "Rare"}, {"raridade": "Promo"}]))
        self.assertFalse(ad.pack_modelado([{"raridade": "Promo"}, {"raridade": "Promo"}, {"raridade": "Rare"}]))

    def test_raridade_suspeita(self):
        cartas = [{"id": f"r{i}", "raridade": "Rare", "valor": 1.0, "valor_usd": 0.2} for i in range(10)]
        cartas.append({"id": "chase", "raridade": "Rare", "valor": 3000.0, "valor_usd": 520.0})
        self.assertEqual([item["carta"] for item in ad.raridades_suspeitas(cartas)], ["chase"])


class OrdemTest(unittest.TestCase):
    def test_recentes_primeiro_e_alfabetica_no_mesmo_dia(self):
        colecoes = [
            {"nome": "B", "lancamento": "2026/09/16"},
            {"nome": "Velha", "lancamento": "2020/01/01"},
            {"nome": "A", "lancamento": "2026/09/16"},
        ]
        ad.ordenar_colecoes(colecoes)
        self.assertEqual([c["nome"] for c in colecoes], ["A", "B", "Velha"])


if __name__ == "__main__":
    unittest.main()
