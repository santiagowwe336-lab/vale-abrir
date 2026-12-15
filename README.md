# Vale Abrir?

Simulador web local de abertura de coleções Pokémon.

O fluxo principal é direto:

1. O usuário escolhe uma coleção no hall inicial.
2. Seleciona quantos packs quer abrir; cada pack contém 6 cartas.
3. Abre o pack e revela as seis cartas, uma por vez.
4. Vê o resumo das cartas sorteadas e o valor estimado de cada uma.

O resultado não compara gasto, lucro ou prejuízo. Ele mostra o valor das cartas da simulação, a média por pack, a carta mais valiosa e quanto a abertura ficou acima ou abaixo do valor esperado.

Na abertura interativa, as cartas de maior raridade e valor ficam para o final de cada pack. É possível avançar por clique, toque, gesto lateral ou teclado. Simulações acima de dez packs mostram seis destaques antes do resumo completo.

## Tecnologias

- Python 3
- Flask
- SQLite
- SQLAlchemy
- Bootstrap 5
- Jinja2
- JavaScript simples

## Como instalar

No Windows, dentro da pasta do projeto:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## Como executar

```powershell
python run.py
```

Depois, acesse `http://127.0.0.1:5000`.

O banco SQLite fica em `instance/database.db` e é criado automaticamente na primeira execução.

## Coleções e cartas

A tela inicial lista todas as coleções salvas, com busca por nome. Ao escolher uma coleção, o sistema reutiliza o pack de simulação existente. Se ele ainda não existir, é preparado automaticamente com as cartas locais.

Para importar ou atualizar os dados Pokémon pelo terminal:

```powershell
python importar_pokemon.py
python importar_pokemon.py --novas-colecoes
python importar_pokemon.py --colecao-api-id sv1
python importar_pokemon.py --todos-os-packs
```

Para buscar apenas coleções novas, use `--novas-colecoes`. A varredura consulta o
catálogo `pokemon-tcg-data`, valida todas as cartas de cada coleção ausente e
importa a coleção junto com seu pack. Coleções, cartas e valores já cadastrados
são preservados. Se uma coleção falhar, o comando informa a pendência e retorna
um código de erro; execute novamente para tentar as coleções ainda ausentes.

A chave da Pokémon TCG API é opcional, mas melhora os limites de uso:

```powershell
$env:POKEMON_TCG_API_KEY="sua-chave-aqui"
python run.py
```

## Valores das cartas

No site publicado, o valor de cada carta é o **preço de mercado do TCGplayer**
(média das vendas recentes, em dólar, obtida pelo [TCGCSV](https://tcgcsv.com))
convertido para real pela cotação do dia (AwesomeAPI, Frankfurter/BCE ou PTAX do
Banco Central, nessa ordem). Preços só de anúncio, sem vendas, não são usados.

Cartas sem preço de mercado recebem uma estimativa: a mediana de mercado das
cartas da mesma raridade na coleção, ou no catálogo todo, ou um valor fixo por
raridade. No site, elas aparecem marcadas como **estimado**.

Cada coleção também mostra o **valor esperado por pack** (média ponderada pelas
chances estimadas) e a carta mais valiosa. Coleções de promos, sem estrutura de
pack, não têm valor esperado.

### Atualização automática

O workflow `.github/workflows/atualizar-dados.yml` roda toda segunda-feira e
também pode ser disparado em **Actions › Atualizar coleções e preços › Run workflow**.
Ele executa `atualizar_dados.py`, que:

1. importa coleções novas do catálogo `pokemon-tcg-data`;
2. atualiza o câmbio e os preços de mercado de todas as cartas;
3. recalcula chances, valor esperado e destaques;
4. grava `docs/data` e o relatório `dados/relatorio-atualizacao.json`, faz o commit e publica o site.

Para rodar localmente:

```powershell
python atualizar_dados.py               # tudo
python atualizar_dados.py --sem-precos  # só coleções novas e câmbio
python -m unittest tests.test_atualizar_dados
```

O relatório lista a associação entre coleções e grupos do TCGplayer, as coleções
sem preço e `possiveis_raridades_erradas`: cartas que valem muito mais que as
colegas da mesma raridade, o que costuma indicar raridade errada na fonte.
Correções conhecidas ficam em `RARIDADES_CORRIGIDAS`, e associações manuais de
grupos em `GRUPOS_MANUAIS`, ambas em `atualizar_dados.py`.

### App Flask local

A simulação local usa o valor salvo em cada carta do pack. Os preços podem vir do cache local, de fontes internacionais convertidas para real ou da estimativa por raridade quando não existe um preço disponível.

Para atualizar o cache de preços em lote:

```powershell
python update_card_prices.py --limit 500 --delay 1
```

Os valores exibidos são estimativas e podem variar.

As raridades Pikachu Rare, Futuristic Rare e RGB Rare usam estimativas locais por
raridade. Essas estimativas não representam preços individuais de mercado nem
taxas oficiais de abertura.

## Publicar no GitHub Pages

O diretório `docs/` contém uma versão totalmente estática do simulador. Ela executa a simulação e a abertura das cartas diretamente no navegador, sem Flask ou SQLite no servidor.

O snapshot atual já contém as 177 coleções e pode ser testado localmente com:

```powershell
python -m http.server 8000 -d docs
```

Depois acesse `http://127.0.0.1:8000`.

Normalmente não é preciso gerar nada à mão: o workflow semanal mantém `docs/data` atualizado.
Para regenerar os arquivos estáticos a partir do banco local:

```powershell
python importar_pokemon.py --novas-colecoes
python build_github_pages.py
```

Ao final, `build_github_pages.py` chama o atualizador para recompor câmbio e preços de mercado
(use `--sem-precos` para pular essa etapa).

Para também baixar cartas de coleções que ainda não têm dados locais nem snapshot:

```powershell
python build_github_pages.py --fetch-missing
```

Para publicar:

1. Crie um repositório no GitHub e envie este projeto para o branch `main`.
2. No repositório, abra `Settings > Pages`.
3. Em `Build and deployment`, escolha `GitHub Actions` como fonte.
4. O workflow `.github/workflows/pages.yml` publicará automaticamente a pasta `docs/`.

Novos pushes no branch `main` atualizam o site automaticamente, assim como a atualização semanal de preços. O banco `instance/database.db` continua ignorado pelo Git e não é publicado.
