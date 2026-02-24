# Documentazione Tecnica: Automazione Identificazione Siti e Lingue Aziendali (v2.1)

## Overview

Sistema automatizzato per l'identificazione dei siti web ufficiali di aziende italiane e rilevamento delle lingue disponibili tramite web search, analisi LLM e web scraping con **language detection basata su LLM** [^1][^2].

**Versione**: 2.1
**Data**: Febbraio 2026
**Linguaggio**: Python 3.10+

## Architettura del Sistema

```
Airtable (Input) → Brave Search API → OpenRouter (Gemini Flash) 
→ Playwright (Extract Content) → OpenRouter (Language Detection) → Airtable (Update Tags)
```


### Componenti

1. **Data Source \& Sink**: Airtable
2. **Search Engine**: Brave Search API
3. **Decision Engine**: Google Gemini Flash via OpenRouter
4. **Web Scraping**: Playwright
5. **Language Detection**: **Gemini Flash (LLM-based)** [^1][^2]

## Flusso di Elaborazione

### Fase 1: Identificazione Sito Ufficiale

*(Invariata - vedi documentazione precedente)*

### Fase 2: Rilevamento Lingue con LLM

#### 2.1 Content Extraction (Playwright)

**Obiettivo**: Estrarre tutti gli elementi HTML rilevanti per language detection [^3][^4].

**Elementi da estrarre**:

1. **Meta tags HTML**:
    - `<html lang="it">` attribute
    - `<link rel="alternate" hreflang="en" href="..." />`
    - `<meta property="og:locale" content="it_IT" />`
2. **Navigation links**:

```
- Tutti i link nel `<nav>`, `<header>`, `<footer>`
```

    - Attributi: `href`, `text`, `aria-label`, `title`
3. **Language switcher elements**:
    - Elementi con class/id contenenti: `lang`, `language`, `translate`, `locale`
    - Flag icons, dropdown menu lingue
4. **URL patterns**:
    - Tutti gli `href` per identificare pattern tipo `/it/`, `/en/`, `/es-es/`
5. **Sample text content**:
    - Prime 500 parole del body per fallback detection

**Playwright Script per Extraction** [^3]:

```python
def extract_language_indicators(page: Page, base_url: str) -> Dict[str, any]:
    """Estrae tutti gli indicatori di lingua dalla pagina"""
    
    indicators = {
        "html_lang": None,
        "hreflang_tags": [],
        "og_locale": None,
        "navigation_links": [],
        "language_switcher_elements": [],
        "url_patterns": [],
        "sample_text": ""
    }
    
    try:
        # 1. HTML lang attribute
        html_element = page.locator('html').first
        indicators["html_lang"] = html_element.get_attribute('lang')
        
        # 2. Hreflang tags
        hreflang_links = page.locator('link[rel="alternate"][hreflang]').all()
        indicators["hreflang_tags"] = [
            {
                "hreflang": link.get_attribute('hreflang'),
                "href": link.get_attribute('href')
            }
            for link in hreflang_links
        ]
        
        # 3. Open Graph locale
        og_locale = page.locator('meta[property="og:locale"]').first
        if og_locale:
            indicators["og_locale"] = og_locale.get_attribute('content')
        
        # 4. Navigation links (header, nav, footer)
        nav_selectors = ['nav a', 'header a', 'footer a', '.navbar a']
        all_nav_links = []
        
        for selector in nav_selectors:
            try:
                links = page.locator(selector).all()
                for link in links[:30]:  # Limit per performance
                    href = link.get_attribute('href') or ''
                    text = link.inner_text().strip()
                    aria_label = link.get_attribute('aria-label') or ''
                    title = link.get_attribute('title') or ''
                    
                    # Skip empty or irrelevant links
                    if href and text:
                        all_nav_links.append({
                            "href": href,
                            "text": text,
                            "aria_label": aria_label,
                            "title": title
                        })
            except:
                continue
        
        indicators["navigation_links"] = all_nav_links
        
        # 5. Language switcher specific elements
        lang_selectors = [
            '[class*="lang"]',
            '[id*="lang"]',
            '[class*="language"]',
            '[id*="language"]',
            '.language-selector',
            '.lang-switcher',
            '[data-language]'
        ]
        
        lang_elements = []
        for selector in lang_selectors:
            try:
                elements = page.locator(selector).all()
                for elem in elements[:10]:
                    text = elem.inner_text().strip()
                    html = elem.evaluate('el => el.outerHTML')
                    
                    if text or 'href' in html:
                        lang_elements.append({
                            "text": text,
                            "html_snippet": html[:300]  # Truncate
                        })
            except:
                continue
        
        indicators["language_switcher_elements"] = lang_elements
        
        # 6. Extract all URLs for pattern analysis
        all_links = page.locator('a[href]').all()
        urls = []
        for link in all_links[:100]:  # Limit
            href = link.get_attribute('href')
            if href:
                full_url = urljoin(base_url, href)
                urls.append(full_url)
        
        indicators["url_patterns"] = urls
        
        # 7. Sample body text (first 500 words)
        body_text = page.locator('body').first.inner_text()
        words = body_text.split()[:500]
        indicators["sample_text"] = ' '.join(words)
        
    except Exception as e:
        print(f"Error extracting indicators: {e}")
    
    return indicators
```


#### 2.2 LLM-Based Language Detection

**Prompt Engineering per Gemini Flash** [^5][^1]:

```python
def build_language_detection_prompt(indicators: Dict, company_name: str) -> str:
    """Costruisce prompt per LLM language detection"""
    
    prompt = f"""Analizza gli indicatori estratti dal sito web di "{company_name}" e identifica TUTTE le lingue disponibili sul sito.

INDICATORI ESTRATTI:

1. HTML lang attribute: {indicators['html_lang']}

2. Hreflang tags:
{json.dumps(indicators['hreflang_tags'], indent=2)}

3. Open Graph locale: {indicators['og_locale']}

4. Link di navigazione (primi 20):
{json.dumps(indicators['navigation_links'][:20], indent=2)}

5. Elementi language switcher:
{json.dumps(indicators['language_switcher_elements'], indent=2)}

6. Sample URL patterns (primi 20):
{json.dumps(indicators['url_patterns'][:20], indent=2)}

7. Sample testo della pagina (prime 100 parole):
{indicators['sample_text'][:500]}

COMPITO:
Identifica TUTTI i codici lingua ISO 639-1 disponibili su questo sito web.
Analizza: hreflang tags, URL patterns (es. /it/, /en/), menu links, language switchers, contenuto testo.

CODICI SUPPORTATI: IT (Italiano), EN (Inglese), ES (Spagnolo), DE (Tedesco), FR (Francese), PT (Portoghese)

RISPONDI SOLO con una lista JSON di codici lingua, esempio: ["IT", "EN", "DE"]
Se trovi solo italiano o nessun indicatore chiaro, rispondi: ["IT"]
"""
    
    return prompt
```

**API Call con Structured Output**:

```python
def detect_languages_with_llm(indicators: Dict, company_name: str) -> List[str]:
    """Usa Gemini Flash per identificare lingue dal contenuto estratto"""
    
    prompt = build_language_detection_prompt(indicators, company_name)
    
    url = "https://openrouter.ai/api/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {self.openrouter_api_key}",
        "HTTP-Referer": "https://your-domain.com",
        "Content-Type": "application/json"
    }
    
    payload = {
        "model": "google/gemini-flash-1.5",
        "messages": [
            {
                "role": "system",
                "content": "Sei un esperto di analisi multilingue di siti web. Rispondi SOLO con JSON valido."
            },
            {
                "role": "user",
                "content": prompt
            }
        ],
        "temperature": 0.1,  # Low for deterministic output
        "max_tokens": 150,
        "response_format": {"type": "json_object"}  # Force JSON output
    }
    
    try:
        response = requests.post(url, headers=headers, json=payload)
        response.raise_for_status()
        
        result = response.json()["choices"][^0]["message"]["content"]
        
        # Parse JSON response
        languages = json.loads(result)
        
        # Validate and normalize
        valid_languages = {'IT', 'EN', 'ES', 'DE', 'FR', 'PT'}
        detected = [lang.upper() for lang in languages if lang.upper() in valid_languages]
        
        # Fallback
        if not detected:
            detected = ['IT']
        
        return sorted(detected)
        
    except Exception as e:
        print(f"LLM language detection error: {e}")
        return ['IT']  # Safe fallback
```


#### 2.3 Pipeline Completo Fase 2

```python
def analyze_website_languages(self, url: str, company_name: str) -> List[str]:
    """Pipeline completo: Extract → LLM Analyze → Return languages"""
    
    print(f"  → Extracting language indicators with Playwright...")
    
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            locale='it-IT',
            user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            viewport={'width': 1920, 'height': 1080}
        )
        page = context.new_page()
        
        try:
            # Navigate to website
            page.goto(url, timeout=30000, wait_until="domcontentloaded")
            
            # Extract all language indicators
            indicators = extract_language_indicators(page, url)
            
        except Exception as e:
            print(f"  ✗ Playwright error: {e}")
            return ['IT']
        finally:
            browser.close()
    
    print(f"  → Analyzing languages with Gemini Flash...")
    
    # LLM-based language detection
    languages = self.detect_languages_with_llm(indicators, company_name)
    
    return languages
```


## Implementazione Python Completa (Aggiornata)

### Dipendenze

```bash
pip install requests python-dotenv playwright
playwright install chromium
```


### Script Completo con LLM Language Detection

```python
import os
import json
import requests
from typing import List, Dict, Optional
from urllib.parse import urljoin
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, Page

load_dotenv()

class CompanyWebsiteAnalyzer:
    def __init__(self):
        self.brave_api_key = os.getenv("BRAVE_API_KEY")
        self.openrouter_api_key = os.getenv("OPENROUTER_API_KEY")
        self.airtable_token = os.getenv("AIRTABLE_TOKEN")
        self.airtable_base = os.getenv("AIRTABLE_BASE_ID")
        self.airtable_table = os.getenv("AIRTABLE_TABLE_NAME")
    
    # ===== FASE 1: IDENTIFICAZIONE SITO =====
    
    def fetch_airtable_records(self) -> List[Dict]:
        """Legge records da Airtable"""
        url = f"https://api.airtable.com/v0/{self.airtable_base}/{self.airtable_table}"
        headers = {"Authorization": f"Bearer {self.airtable_token}"}
        
        params = {
            "filterByFormula": "AND({sito_ufficiale}='', {azienda}!='')",
            "maxRecords": 100
        }
        
        response = requests.get(url, headers=headers, params=params)
        response.raise_for_status()
        
        records = response.json().get("records", [])
        return [
            {
                "record_id": r["id"],
                "azienda": r["fields"].get("azienda"),
                "CF": r["fields"].get("CF", "")
            }
            for r in records
        ]
    
    def search_brave(self, company_name: str) -> List[Dict]:
        """Cerca info azienda su Brave Search"""
        url = "https://api.search.brave.com/res/v1/web/search"
        headers = {"X-Subscription-Token": self.brave_api_key}
        params = {
            "q": f"{company_name} sito ufficiale",
            "count": 5,
            "country": "it",
            "search_lang": "it"
        }
        
        response = requests.get(url, headers=headers, params=params)
        response.raise_for_status()
        
        results = response.json().get("web", {}).get("results", [])
        return [
            {
                "title": r.get("title"),
                "url": r.get("url"),
                "description": r.get("description")
            }
            for r in results
        ]
    
    def analyze_with_llm(self, company_name: str, cf: str, 
                        search_results: List[Dict]) -> Optional[str]:
        """Usa Gemini Flash per identificare sito ufficiale"""
        formatted_results = "\n".join([
            f"{i+1}. {r['title']}\n   URL: {r['url']}\n   Descrizione: {r['description']}\n"
            for i, r in enumerate(search_results)
        ])
        
        prompt = f"""Analizza questi 5 risultati per "{company_name}" (CF: {cf}).
Identifica il sito web ufficiale dell'azienda.

Risultati:
{formatted_results}

Rispondi SOLO con l'URL del sito ufficiale. Se nessuno è ufficiale, rispondi "NOT_FOUND"."""
        
        url = "https://openrouter.ai/api/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.openrouter_api_key}",
            "HTTP-Referer": "https://your-domain.com",
            "Content-Type": "application/json"
        }
        payload = {
            "model": "google/gemini-flash-1.5",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            "max_tokens": 100
        }
        
        response = requests.post(url, headers=headers, json=payload)
        response.raise_for_status()
        
        result = response.json()["choices"][^0]["message"]["content"].strip()
        return None if result == "NOT_FOUND" else result
    
    # ===== FASE 2: LANGUAGE DETECTION CON LLM =====
    
    def extract_language_indicators(self, page: Page, base_url: str) -> Dict:
        """Estrae tutti gli indicatori di lingua dalla pagina"""
        
        indicators = {
            "html_lang": None,
            "hreflang_tags": [],
            "og_locale": None,
            "navigation_links": [],
            "language_switcher_elements": [],
            "url_patterns": [],
            "sample_text": ""
        }
        
        try:
            # 1. HTML lang attribute
            html_element = page.locator('html').first
            indicators["html_lang"] = html_element.get_attribute('lang')
            
            # 2. Hreflang tags
            hreflang_links = page.locator('link[rel="alternate"][hreflang]').all()
            indicators["hreflang_tags"] = [
                {
                    "hreflang": link.get_attribute('hreflang'),
                    "href": link.get_attribute('href')
                }
                for link in hreflang_links
            ]
            
            # 3. Open Graph locale
            try:
                og_locale = page.locator('meta[property="og:locale"]').first
                if og_locale:
                    indicators["og_locale"] = og_locale.get_attribute('content')
            except:
                pass
            
            # 4. Navigation links
            nav_selectors = ['nav a', 'header a', 'footer a']
            all_nav_links = []
            
            for selector in nav_selectors:
                try:
                    links = page.locator(selector).all()
                    for link in links[:30]:
                        href = link.get_attribute('href') or ''
                        text = link.inner_text().strip()
                        
                        if href and text:
                            all_nav_links.append({
                                "href": href,
                                "text": text
                            })
                except:
                    continue
            
            indicators["navigation_links"] = all_nav_links
            
            # 5. Language switcher elements
            lang_selectors = [
                '[class*="lang"]',
                '[class*="language"]',
                '.language-selector',
                '[data-language]'
            ]
            
            lang_elements = []
            for selector in lang_selectors:
                try:
                    elements = page.locator(selector).all()
                    for elem in elements[:10]:
                        text = elem.inner_text().strip()
                        html = elem.evaluate('el => el.outerHTML')
                        
                        if text or 'href' in html:
                            lang_elements.append({
                                "text": text,
                                "html_snippet": html[:300]
                            })
                except:
                    continue
            
            indicators["language_switcher_elements"] = lang_elements
            
            # 6. URL patterns
            all_links = page.locator('a[href]').all()
            urls = []
            for link in all_links[:100]:
                href = link.get_attribute('href')
                if href:
                    full_url = urljoin(base_url, href)
                    urls.append(full_url)
            
            indicators["url_patterns"] = urls
            
            # 7. Sample text
            try:
                body_text = page.locator('body').first.inner_text()
                words = body_text.split()[:100]
                indicators["sample_text"] = ' '.join(words)
            except:
                pass
                
        except Exception as e:
            print(f"    Error extracting indicators: {e}")
        
        return indicators
    
    def detect_languages_with_llm(self, indicators: Dict, company_name: str) -> List[str]:
        """Usa Gemini Flash per identificare lingue dal contenuto estratto"""
        
        # Build comprehensive prompt
        prompt = f"""Analizza gli indicatori estratti dal sito web di "{company_name}" e identifica TUTTE le lingue disponibili.

INDICATORI:

1. HTML lang: {indicators['html_lang']}

2. Hreflang tags:
{json.dumps(indicators['hreflang_tags'][:10], indent=2)}

3. OG locale: {indicators['og_locale']}

4. Link navigazione (sample):
{json.dumps(indicators['navigation_links'][:15], indent=2)}

5. Language switcher:
{json.dumps(indicators['language_switcher_elements'][:5], indent=2)}

6. URL patterns (sample):
{json.dumps(indicators['url_patterns'][:20], indent=2)}

7. Sample testo:
{indicators['sample_text'][:400]}

COMPITO:
Identifica TUTTI i codici lingua ISO 639-1 (2 lettere) disponibili su questo sito.
Analizza hreflang, URL patterns (/it/, /en/), menu, switchers, contenuto.

CODICI: IT (Italiano), EN (Inglese), ES (Spagnolo), DE (Tedesco), FR (Francese), PT (Portoghese)

Rispondi SOLO con JSON array: ["IT", "EN"]
Se solo italiano o nessun indicatore, rispondi: ["IT"]
"""
        
        url = "https://openrouter.ai/api/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.openrouter_api_key}",
            "HTTP-Referer": "https://your-domain.com",
            "Content-Type": "application/json"
        }
        
        payload = {
            "model": "google/gemini-flash-1.5",
            "messages": [
                {
                    "role": "system",
                    "content": "Sei un esperto di analisi multilingue di siti web. Rispondi SOLO con JSON valido."
                },
                {
                    "role": "user",
                    "content": prompt
                }
            ],
            "temperature": 0.1,
            "max_tokens": 150
        }
        
        try:
            response = requests.post(url, headers=headers, json=payload)
            response.raise_for_status()
            
            result = response.json()["choices"][^0]["message"]["content"].strip()
            
            # Parse JSON response
            # Remove markdown code blocks if present
            if "```" in result:
                result = result.split("```")[^1].replace("json", "").strip()
            
            languages = json.loads(result)
            
            # Ensure it's a list
            if not isinstance(languages, list):
                languages = [languages]
            
            # Validate and normalize
            valid_languages = {'IT', 'EN', 'ES', 'DE', 'FR', 'PT'}
            detected = [lang.upper() for lang in languages if lang.upper() in valid_languages]
            
            if not detected:
                detected = ['IT']
            
            return sorted(list(set(detected)))
            
        except Exception as e:
            print(f"    LLM detection error: {e}")
            return ['IT']
    
    def analyze_website_languages(self, url: str, company_name: str) -> List[str]:
        """Pipeline: Extract content → LLM analyze → Return languages"""
        
        print(f"  → Extracting indicators with Playwright...")
        
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    locale='it-IT',
                    user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                    viewport={'width': 1920, 'height': 1080}
                )
                page = context.new_page()
                
                page.goto(url, timeout=30000, wait_until="domcontentloaded")
                
                indicators = self.extract_language_indicators(page, url)
                
                browser.close()
            
            print(f"  → Analyzing with Gemini Flash...")
            languages = self.detect_languages_with_llm(indicators, company_name)
            
            return languages
            
        except Exception as e:
            print(f"  ✗ Analysis error: {e}")
            return ['IT']
    
    # ===== UPDATE AIRTABLE =====
    
    def update_airtable(self, record_id: str, website_url: str, languages: List[str]):
        """Aggiorna Airtable con URL e lingue"""
        url = f"https://api.airtable.com/v0/{self.airtable_base}/{self.airtable_table}"
        headers = {
            "Authorization": f"Bearer {self.airtable_token}",
            "Content-Type": "application/json"
        }
        data = {
            "records": [{
                "id": record_id,
                "fields": {
                    "sito_ufficiale": website_url,
                    "lingue": languages
                }
            }]
        }
        
        response = requests.patch(url, headers=headers, json=data)
        response.raise_for_status()
        return response.json()
    
    # ===== MAIN PIPELINE =====
    
    def process_companies(self):
        """Pipeline completo con LLM language detection"""
        print("🚀 Starting company website analyzer (LLM-based language detection)...\n")
        
        companies = self.fetch_airtable_records()
        print(f"📥 Found {len(companies)} companies\n")
        
        for i, company in enumerate(companies, 1):
            print(f"[{i}/{len(companies)}] {company['azienda']}")
            
            try:
                # FASE 1: Identify website
                search_results = self.search_brave(company["azienda"])
                
                if not search_results:
                    print(f"  ✗ No search results\n")
                    continue
                
                official_url = self.analyze_with_llm(
                    company["azienda"], 
                    company["CF"], 
                    search_results
                )
                
                if not official_url:
                    print(f"  ✗ Website not found\n")
                    continue
                
                print(f"  ✓ Website: {official_url}")
                
                # FASE 2: LLM-based language detection
                languages = self.analyze_website_languages(
                    official_url, 
                    company["azienda"]
                )
                print(f"  ✓ Languages: {', '.join(languages)}")
                
                # Update Airtable
                self.update_airtable(
                    company["record_id"], 
                    official_url, 
                    languages
                )
                print(f"  ✓ Updated Airtable\n")
                
            except Exception as e:
                print(f"  ✗ ERROR: {e}\n")

if __name__ == "__main__":
    analyzer = CompanyWebsiteAnalyzer()
    analyzer.process_companies()
```


## Vantaggi LLM-based Language Detection

### Rispetto a Pattern Matching [^1][^2]

| Aspetto | Pattern Matching | LLM-based |
| :-- | :-- | :-- |
| Accuratezza | ~75% | >90% [^2] |
| Edge cases | Fragile (switcher custom) | Robusto (contesto semantico) |
| Manutenzione | Richiede aggiornamenti regex | Auto-adattivo |
| Multilingue | Solo pattern noti | Riconosce 100+ lingue [^1] |
| Costo | \$0 | ~\$0.001 per azienda |

### Casi Gestiti dall'LLM

1. **Language switcher non standard**: Dropdown custom, flag images, abbreviazioni
2. **URL patterns ambigui**: `/italia/` vs `/it/`, `/inglese/` vs `/en/`
3. **Menu misti**: Links in più lingue contemporaneamente
4. **Contenuto dinamico**: JavaScript-rendered language selectors
5. **Fallback intelligente**: Analisi testo se nessun indicatore esplicito

## Considerazioni Tecniche

### Performance

**Tempi per azienda**:

- Fase 1 (Search + LLM): ~3-5s
- Fase 2 (Playwright extract): ~5-8s
- Fase 2 (LLM language detect): ~2-3s
- **Totale**: ~10-16s per azienda


### Costi

**Per 100 aziende**:

- Brave Search: Gratis (< 15k/mese) [^6]
- OpenRouter Gemini Flash:
    - Website identification: ~500 tokens × 100 = \$0.001
    - Language detection: ~2000 tokens × 100 = \$0.004
- **Totale**: ~\$0.50 per 1000 aziende


### Rate Limits

- **OpenRouter**: ~100 req/min (Gemini Flash) [^5]
- Implementare retry con exponential backoff


### Error Handling

```python
from tenacity import retry, stop_after_attempt, wait_exponential

@retry(
    stop=stop_after_attempt(3), 
    wait=wait_exponential(multiplier=1, min=2, max=10)
)
def robust_llm_call(prompt):
    return requests.post(url, headers=headers, json=payload)
```


## Output Example

```
[1/3] Ferrari S.p.A.
  ✓ Website: https://www.ferrari.com
  → Extracting indicators with Playwright...
  → Analyzing with Gemini Flash...
  ✓ Languages: EN, ES, FR, IT, PT
  ✓ Updated Airtable

[2/3] Gucci
  ✓ Website: https://www.gucci.com
  → Extracting indicators with Playwright...
  → Analyzing with Gemini Flash...
  ✓ Languages: DE, EN, ES, FR, IT
  ✓ Updated Airtable
```


## Estensioni Future

1. **Confidence scoring**: LLM fornisce confidence % per ogni lingua
2. **Market detection**: Identifica geo-targeting (IT-IT vs IT-CH)
3. **Content coverage**: % pagine tradotte per lingua
4. **Quality assessment**: Traduzioni automatiche vs native
<span style="display:none">[^10][^11][^7][^8][^9]</span>

<div align="center">⁂</div>

[^1]: https://milvus.io/ai-quick-reference/how-do-llms-handle-multiple-languages

[^2]: https://quidget.ai/blog/ai-automation/multilingual-intent-detection-llm-techniques/

[^3]: https://runebook.dev/en/articles/playwright/api/class-locator/locator-text-content

[^4]: https://ray.run/questions/what-is-the-method-to-locate-and-extract-text-from-a-specific-html-element-using-playwright

[^5]: https://www.typingmind.com/guide/openrouter/gemini-2.5-flash

[^6]: https://brave.com/search/api/

[^7]: https://developer.ibm.com/articles/awb-build-multilingual-language-detection-translation-system/

[^8]: https://arxiv.org/html/2410.15623v1

[^9]: https://www.nota.ai/community/where-do-llms-encode-the-knowledge-to-assess-the-ambiguity-6zjbl

[^10]: https://www.typingmind.com/guide/openrouter/gemini-2.0-flash-001

[^11]: https://pike.psu.edu/publications/emnlp23-multitude.pdf

