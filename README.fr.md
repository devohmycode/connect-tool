# connect-tool

[English](README.md)

Branchez vos outils (Notion, Stripe, Firecrawl, Brevo…) à Claude et aux autres agents par leur **API REST** ou leur **CLI officielle**, sans serveur MCP.

- **Une commande par tâche.** `connect-tool notion search --query "Roadmap"` plutôt qu'un serveur qui charge le schéma de tous ses outils dans le contexte de chaque session.
- **Des réponses courtes.** `--pick 'results.*.{title,url}'` ne garde que les champs utiles, `--max-chars` coupe les textes longs, `--out` écrit sur disque.
- **Construit depuis la doc de l'éditeur.** La spec OpenAPI est indexée : tous les endpoints sont joignables, et les tâches courantes deviennent des commandes nommées.
- **Les outils MCP deviennent des commandes API.** connect-tool lit une fois la liste d'outils d'un serveur MCP, rapproche chaque outil d'un endpoint REST, et crée des commandes qui appellent l'API directement. Le serveur MCP n'est plus jamais appelé ensuite.
- **Les clés restent sur votre machine**, dans votre environnement ou dans `~/.config/connect-tool/.env`.

C'est un skill : l'agent branche un outil quand vous le demandez, puis s'en sert. Le moteur est un unique paquet Python sans dépendance (Python 3.9+ ; PyYAML seulement pour les specs écrites en YAML). Windows, macOS et Linux.

## Installation

Comme skill, pour Claude Code et les autres agents pris en charge par [skills](https://github.com/vercel-labs/skills) :

```bash
npx skills add devohmycode/connect-tool -g -y
```

Ou comme plugin Claude Code (le skill apparaît alors sous le nom `connect-tool:connect-tool` ; choisissez l'une ou l'autre voie, pas les deux) :

```text
/plugin marketplace add devohmycode/connect-tool
/plugin install connect-tool@connect-tool
```

La première fois qu'il en a besoin, le skill lance `connect-tool.py install`, qui écrit un lanceur `connect-tool` dans `~/.local/bin`. Vous pouvez aussi le lancer vous-même, depuis le dossier où le skill est installé :

```bash
python3 ~/.claude/skills/connect-tool/scripts/connect-tool.py install   # `python` sous Windows
```

## Utilisation

Dans Claude, tapez `/connect-tool` suivi du nom de l'outil, par exemple `/connect-tool notion`. L'agent cherche l'API, la CLI et le serveur MCP de l'éditeur, branche l'outil par la meilleure voie, vous demande la clé, la vérifie par un vrai appel, et écrit un petit skill `notion-api` pour que les sessions suivantes s'en servent dès que vous parlez de Notion.

Les mêmes étapes à la main :

```bash
# 1. Brancher l'API REST depuis sa spec OpenAPI
connect-tool add firecrawl --spec https://docs.firecrawl.dev/api-reference/v2-openapi.json \
  --title "Firecrawl — scraping, crawl, site map, search" --verify "GET team/credit-usage"

# 2. Enregistrer la clé (saisie masquée), puis la vérifier
connect-tool login firecrawl
connect-tool firecrawl verify

# 3a. Des commandes nommées tirées du serveur MCP de l'éditeur : lire ses outils, relire la table, appliquer
connect-tool mcp import firecrawl --url https://mcp.example.com/mcp --key-env FIRECRAWL_API_KEY
connect-tool mcp apply firecrawl

# 3b. Ou une commande tirée d'un endpoint
connect-tool firecrawl cmd add scrape --op "POST /scrape" --only formats,onlyMainContent

# 4. S'en servir
connect-tool firecrawl scrape --url https://example.com --formats markdown --pick data.markdown
connect-tool firecrawl ops crawl                       # chercher dans les endpoints
connect-tool firecrawl call GET team/credit-usage      # n'importe quel endpoint
```

## Convertir des outils MCP en commandes API

`connect-tool mcp import <service>` lit une seule fois la liste d'outils d'un serveur MCP : par HTTP (`--url`), depuis un serveur local (`--stdio <commande…>`) ou depuis un fichier (`--from-file`, pour les serveurs qui exigent une connexion OAuth). Chaque outil est comparé à tous les endpoints de la spec : les mots de son nom, ses arguments, sa description, le verbe HTTP et les paramètres de chemin qu'il peut remplir. Le résultat est une table à relire :

```text
39 MCP tools; table: ~/.config/connect-tool/mcp/firecrawl.map.json
  20 sure, 17 to review, 2 without a REST equivalent
  ✓ firecrawl_scrape → scrape: POST /scrape (score 0.93, ok)
  ✓ firecrawl_monitor_get → monitor-get: GET /monitor/{monitorId} (score 0.97, ok)
  ? firecrawl_check_crawl_status → check-crawl-status: GET /crawl/{id} (score 0.42, review)
  ✗ firecrawl_save_skill: no close endpoint (no REST equivalent found)
```

Vous (ou l'agent) corrigez les lignes marquées `?`, puis `connect-tool mcp apply` crée une commande par ligne `ok`. Ses options viennent du schéma de l'outil, chacune placée là où l'API l'attend (chemin, paramètre d'URL, en-tête ou corps). Un outil sans équivalent REST est abandonné, pas imité.

## Commandes

| Commande | Ce qu'elle fait |
|---|---|
| `connect-tool add <nom> --spec URL` | Branche une API REST (`--base-url`, `--auth bearer\|header:NOM[:MODÈLE]\|query:NOM\|basic\|none`, `--key-env`, `--header`, `--setting`, `--verify`) |
| `connect-tool add-cli <nom> --cli EXE` | Déclare une CLI officielle (`--install`, `--login`, `--verify`) |
| `connect-tool login <nom>` | Enregistre la clé dans `~/.config/connect-tool/.env` (saisie masquée, ou entrée standard) |
| `connect-tool <nom>` | Liste les commandes du service |
| `connect-tool <nom> <commande> [options]` | Lance une commande ; `--help` montre ses options |
| `connect-tool <nom> ops [mots]` / `op <endpoint>` | Cherche dans les endpoints de la spec / montre les paramètres d'un endpoint |
| `connect-tool <nom> call MÉTHODE chemin` | Appelle n'importe quel endpoint (`-d JSON`, `-q k=v`, `-H Nom:Valeur`, `--form`) |
| `connect-tool <nom> cmd add <commande> --op <endpoint>` | Crée une commande nommée depuis un endpoint (`cmd rm`, `cmd show`) |
| `connect-tool mcp import / map / show / apply <nom>` | Convertit les outils d'un serveur MCP en commandes API |
| `connect-tool <nom> verify`, `status [--verify]`, `keys`, `list` | Contrôle les clés et les services |
| `connect-tool run script.py` | Lance un script Python qui enchaîne des appels : `from connect_tool import service` |
| `connect-tool index`, `remove`, `skill`, `install` | Réindexe une spec, retire un service, réécrit les skills des services, installe le lanceur |

Chaque appel accepte `--pick CHEMIN`, `--max-chars N`, `--out FICHIER`, `--raw`, `--dry-run` (montre la requête, clé masquée) et `--timeout`. Une requête `DELETE` exige `--yes`.

## Fichiers

| Chemin | Contenu |
|---|---|
| `~/.config/connect-tool/services/<nom>.json` | Le service : URL de base, authentification, commandes ([format](skills/connect-tool/references/service-format.md)) |
| `~/.config/connect-tool/specs/<nom>.json` | Index compact de la spec OpenAPI |
| `~/.config/connect-tool/mcp/<nom>.tools.json`, `.map.json` | Les outils MCP lus, et la table de conversion |
| `~/.config/connect-tool/.env` | Les clés (`NOM=valeur`), lues après l'environnement |
| `~/.claude/skills/<nom>-api/` | Le skill du service, réécrit à chaque changement (aussi dans `~/.agents/skills` quand ce dossier existe) |

`CONNECT_TOOL_HOME` déplace le dossier de données, `CONNECT_TOOL_SKILLS_DIR` les dossiers de skills (`off` les désactive), et `<SERVICE>_BASE_URL` pointe un service vers une instance auto-hébergée ou locale.

## Comparé à un serveur MCP

Mesuré avec Firecrawl, la même recherche par son serveur MCP et par `connect-tool firecrawl search … --pick 'data.web.*.{url,title}'` : les cinq mêmes résultats dans le même ordre, environ 5 Ko de réponse par le serveur MCP (avec sept suggestions d'outils que personne n'a demandées) contre 0,6 Ko par connect-tool. Un serveur MCP place aussi le schéma de ses outils dans le contexte de chaque session ; un service connect-tool ne coûte que la description d'un skill tant qu'il ne sert pas.

## Développement

```bash
python -m unittest discover -s tests -v
```

Les tests n'ont pas besoin du réseau : ils démarrent un serveur HTTP local et un faux serveur MCP.

## Licence

[MIT](LICENSE)
