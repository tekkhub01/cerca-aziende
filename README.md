# Cerca Aziende

Pipeline automatizzata per identificare i siti ufficiali di aziende italiane, rilevare le lingue disponibili ed estrarre email di contatto.

Input da Airtable, output su SQLite locale (niente scritture su Airtable — zero consumo API).

## Architettura

```
Airtable (input — lettura singola)
  -> DuckDuckGo / Serper (ricerca sito candidato)
  -> OpenRouter / Gemma 3 27B (identifica sito ufficiale)
  -> Playwright (verifica CF/P.IVA, estrae lingue ed email)
  -> OpenRouter / Gemma 3 27B (rileva lingue disponibili)
  -> SQLite locale (salva risultati)
```

## Pipeline

### Fase 1 — Identificazione sito

1. **Fetch** record aziende da Airtable (filtro: `Nome Azienda` non vuoto)
2. **Skip** automatico se il record è già presente nel DB SQLite locale
3. **Ricerca** via DuckDuckGo (free, illimitato) con fallback su Serper
4. **Analisi** dei risultati con Gemma 3 27B per identificare l'URL ufficiale
5. **Estrazione indirizzo** di sede legale da snippet di siti directory (ufficiocamerale, atoka, ecc.)

### Fase 2 — Verifica e analisi sito

6. **Navigazione** Playwright (Chromium headless)
7. **Verifica** sito: cerca CF o P.IVA nella homepage e nelle pagine contatti/privacy. Fallback su match indirizzo sede legale
8. **Estrazione indicatori lingua**: `html lang`, `hreflang`, `og:locale`, nav links, language switcher, URL pattern, sitemap, testo body
9. **Rilevamento lingue** via Gemma 3 27B
10. **Estrazione email** da `mailto:`, testo pagina e pagine contatti

### Lingue supportate

`IT` (Italiano), `EN` (Inglese), `ES` (Spagnolo), `DE` (Tedesco), `FR` (Francese), `PT` (Portoghese)

## Schema Airtable (input)

| Campo | Tipo | Descrizione |
|---|---|---|
| `Nome Azienda` | Text | Nome azienda |
| `CF` | Text | Codice Fiscale |
| `P.IVA` | Text | Partita IVA |

## Schema SQLite (output — `results.db`)

| Colonna | Descrizione |
|---|---|
| `record_id` | ID record Airtable |
| `azienda` | Nome azienda |
| `cf` | Codice Fiscale |
| `piva` | Partita IVA |
| `web` | URL sito ufficiale (o `NOT_FOUND`) |
| `lingue` | Lingue rilevate (es. `IT, EN`) |
| `confirmed` | `YES` se CF/P.IVA trovato sul sito |
| `email1/2/3` | Email estratte dal sito |
| `processed_at` | Timestamp elaborazione |

## Setup

### Requisiti

- Python 3.10+
- Chromium (installato via Playwright)

### Installazione

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

### Configurazione

Crea un file `.env` nella root del progetto:

```env
OPENROUTER_API_KEY=your_openrouter_key
AIRTABLE_TOKEN=your_airtable_pat
AIRTABLE_BASE_ID=your_base_id
AIRTABLE_TABLE_NAME=your_table_id
SERPER_API_KEY=your_serper_key   # opzionale, fallback a DuckDuckGo
```

## Utilizzo

```bash
source venv/bin/activate

python main.py                      # processa tutte le aziende
python main.py run 10               # processa max 10 aziende
python main.py export               # esporta results.csv
python main.py export /tmp/out.csv  # esporta in percorso custom
python main.py reset                # azzera il DB (chiede conferma)
```

### Output di esempio

```
[DB] SQLite ready: /path/to/results.db

Found 3 companies to process

[1/3] KERASAN - S.R.L.
  + Website: https://www.kerasan.it
  -> Extracting indicators with Playwright...
  -> Analyzing with Gemini Flash...
  + Languages: DE, EN, FR, IT
  + Confirmed: YES
  + Emails: info@kerasan.it
  + Saved to SQLite

[2/3] ACME SRL
  - Skipped (già in SQLite)

Done! Processed: 1, Skipped: 1, Errors: 0, Total: 3
```

## Costi API

| Servizio | Costo |
|---|---|
| DuckDuckGo | Gratuito, illimitato |
| Serper (fallback) | 2500 ricerche/mese gratis |
| OpenRouter (Gemma 3 27B) | ~$0.10 per 1M token input |
| Airtable | Solo lettura — nessun consumo write |

Per azienda: 2 chiamate LLM (~2500 token totali). Nessuna scrittura Airtable.

## Gestione errori

- Tutte le chiamate API usano retry con backoff esponenziale (3 tentativi)
- DuckDuckGo rate limit → fallback automatico su Serper
- Playwright errors → lingua default `["IT"]`
- Sito non trovato → salva `NOT_FOUND` nel DB e continua
- 1 secondo di pausa tra un'azienda e l'altra

## Struttura progetto

```
cerca-aziende/
  main.py           # Script principale
  requirements.txt  # Dipendenze Python
  results.db        # DB SQLite (output, non committato)
  results.csv       # Export CSV (generato da `python main.py export`)
  .env              # API keys (non committato)
  docs/
    project.md      # Documentazione tecnica
```
