import os
import re
import json
import time
import sqlite3
import requests
from typing import List, Dict, Optional, Tuple
from urllib.parse import urljoin, urlparse, parse_qs, unquote
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, Page
from tenacity import retry, stop_after_attempt, wait_exponential, RetryError

load_dotenv()

DB_PATH = os.path.join(os.path.dirname(__file__), "results.db")


class CompanyWebsiteAnalyzer:
    def __init__(self):
        self.openrouter_api_key = os.getenv("OPENROUTER_API_KEY")
        self.airtable_token = os.getenv("AIRTABLE_TOKEN")
        self.airtable_base = os.getenv("AIRTABLE_BASE_ID")
        self.airtable_table = os.getenv("AIRTABLE_TABLE_NAME")
        self.serper_api_key = os.getenv("SERPER_API_KEY")
        if not self.openrouter_api_key:
            raise ValueError("OPENROUTER_API_KEY not set in .env")
        if not self.airtable_token:
            raise ValueError("AIRTABLE_TOKEN not set in .env")
        self._init_db()

    # ===== SQLite =====

    def _init_db(self):
        """Inizializza il database SQLite locale"""
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS results (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    record_id       TEXT UNIQUE NOT NULL,
                    azienda         TEXT,
                    cf              TEXT,
                    piva            TEXT,
                    web             TEXT,
                    lingue          TEXT,
                    confirmed       TEXT,
                    email1          TEXT,
                    email2          TEXT,
                    email3          TEXT,
                    processed_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.commit()
        print(f"[DB] SQLite ready: {DB_PATH}")

    def _is_processed(self, record_id: str) -> bool:
        """Restituisce True se il record è già stato processato"""
        with sqlite3.connect(DB_PATH) as conn:
            row = conn.execute(
                "SELECT web FROM results WHERE record_id = ?", (record_id,)
            ).fetchone()
        return row is not None

    def save_to_sqlite(self, record_id: str, azienda: str, cf: str, piva: str,
                       website_url: str, languages: List[str], confirmed: bool,
                       emails: Optional[List[str]] = None):
        """Salva i risultati nel database SQLite locale (invece di Airtable)"""
        emails = emails or []
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("""
                INSERT INTO results (record_id, azienda, cf, piva, web, lingue, confirmed,
                                     email1, email2, email3)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(record_id) DO UPDATE SET
                    web          = excluded.web,
                    lingue       = excluded.lingue,
                    confirmed    = excluded.confirmed,
                    email1       = excluded.email1,
                    email2       = excluded.email2,
                    email3       = excluded.email3,
                    processed_at = CURRENT_TIMESTAMP
            """, (
                record_id, azienda, cf, piva,
                website_url,
                ", ".join(languages),
                "YES" if confirmed else "NO",
                emails[0] if len(emails) > 0 else None,
                emails[1] if len(emails) > 1 else None,
                emails[2] if len(emails) > 2 else None,
            ))
            conn.commit()
        print(f"  + Saved to SQLite")

    # ===== FASE 1: IDENTIFICAZIONE SITO =====

    def fetch_airtable_records(self) -> List[Dict]:
        """Legge records da Airtable che non hanno ancora un sito ufficiale"""
        url = f"https://api.airtable.com/v0/{self.airtable_base}/{self.airtable_table}"
        headers = {"Authorization": f"Bearer {self.airtable_token}"}

        all_records = []
        offset = None

        while True:
            params = {
                "filterByFormula": "{Nome Azienda}!=''",
                "pageSize": 100,
            }
            if offset:
                params["offset"] = offset

            response = requests.get(url, headers=headers, params=params)
            response.raise_for_status()

            data = response.json()
            records = data.get("records", [])

            for r in records:
                all_records.append({
                    "record_id": r["id"],
                    "azienda": r["fields"].get("Nome Azienda"),
                    "CF": r["fields"].get("CF", ""),
                    "PIVA": r["fields"].get("P.IVA", ""),
                    "web": r["fields"].get("web", ""),
                })

            offset = data.get("offset")
            if not offset:
                break

        return all_records

    def search_company(self, company_name: str, piva: str) -> Optional[List[Dict]]:
        """Cerca info azienda via DuckDuckGo (primary) o Serper (fallback).
        Returns list of results, empty list if genuinely no results, or None if both fail."""
        query = f"{company_name} {piva} sito"

        # Try DuckDuckGo first (free, unlimited)
        try:
            results = self._search_duckduckgo(query)
            if results is not None:
                return results
            print(f"    DuckDuckGo rate limited, trying Serper...")
        except Exception as e:
            print(f"    DuckDuckGo error: {e}, trying Serper...")

        # Fallback to Serper (2500/month limit)
        if self.serper_api_key:
            try:
                return self._search_serper(query)
            except Exception as e:
                print(f"    Serper error: {e}")

        return None

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    def _search_serper(self, query: str) -> Optional[List[Dict]]:
        """Cerca via Serper.dev (Google results)"""
        response = requests.post(
            "https://google.serper.dev/search",
            headers={
                "X-API-KEY": self.serper_api_key,
                "Content-Type": "application/json",
            },
            json={"q": query, "gl": "it", "hl": "it", "num": 5},
            timeout=15,
        )
        response.raise_for_status()

        data = response.json()
        organic = data.get("organic", [])

        if not organic:
            return None

        results = []
        for r in organic[:5]:
            title = r.get("title", "")
            url = r.get("link", "")
            description = r.get("snippet", "")
            if title and url:
                results.append({
                    "title": title,
                    "url": url,
                    "description": description,
                })

        return results

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    def _search_duckduckgo(self, query: str) -> Optional[List[Dict]]:
        """Cerca via DuckDuckGo (fallback).
        Returns None if rate-limited."""
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        }
        data = {"q": query, "kl": "it-it", "b": ""}

        response = requests.post(
            "https://html.duckduckgo.com/html/",
            data=data,
            headers=headers,
            timeout=15,
        )
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")

        # Detect rate limiting: no results AND no search form means DDG blocked us
        result_divs = soup.select("div.result")
        has_form = soup.select_one("form#search_form") or soup.select_one("input[name=q]")
        if not result_divs and not has_form:
            return None

        results = []
        for r in result_divs[:5]:
            title_tag = r.select_one("a.result__a")
            snippet_tag = r.select_one("a.result__snippet")

            if not title_tag:
                continue

            raw_href = title_tag.get("href", "")
            parsed = urlparse(raw_href)
            uddg = parse_qs(parsed.query).get("uddg", [""])[0]
            url = unquote(uddg) if uddg else raw_href

            title = title_tag.get_text(strip=True)
            description = snippet_tag.get_text(strip=True) if snippet_tag else ""

            if title and url:
                results.append({
                    "title": title,
                    "url": url,
                    "description": description,
                })

        return results

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    def analyze_with_llm(self, company_name: str, cf: str,
                         search_results: List[Dict]) -> Optional[str]:
        """Usa Gemini Flash per identificare sito ufficiale"""
        formatted_results = "\n".join([
            f"{i+1}. {r['title']}\n   URL: {r['url']}\n   Descrizione: {r['description']}\n"
            for i, r in enumerate(search_results)
        ])

        prompt = f"""Analizza questi risultati per "{company_name}" (CF: {cf}).
Identifica il sito web ufficiale dell'azienda.

Risultati:
{formatted_results}

Rispondi SOLO con l'URL del sito ufficiale. Se nessuno è ufficiale, rispondi "NOT_FOUND"."""

        url = "https://openrouter.ai/api/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.openrouter_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": "google/gemma-3-27b-it",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            "max_tokens": 100,
        }

        response = requests.post(url, headers=headers, json=payload)
        response.raise_for_status()

        result = response.json()["choices"][0]["message"]["content"].strip()

        if result == "NOT_FOUND" or "not_found" in result.lower():
            return None

        # Clean up the URL if the LLM added extra text
        result = result.strip().strip('"').strip("'")
        if result.startswith("http"):
            return result
        return None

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
            "sitemap_urls": [],
            "sample_text": "",
        }

        try:
            # 1. HTML lang attribute
            html_element = page.locator("html").first
            indicators["html_lang"] = html_element.get_attribute("lang")

            # 2. Hreflang tags
            hreflang_links = page.locator('link[rel="alternate"][hreflang]').all()
            indicators["hreflang_tags"] = [
                {
                    "hreflang": link.get_attribute("hreflang"),
                    "href": link.get_attribute("href"),
                }
                for link in hreflang_links
            ]

            # 3. Open Graph locale
            try:
                og_locale = page.locator('meta[property="og:locale"]').first
                if og_locale.count() > 0:
                    indicators["og_locale"] = og_locale.get_attribute("content")
            except Exception:
                pass

            # 4. Navigation links (header, nav, footer)
            nav_selectors = ["nav a", "header a", "footer a"]
            all_nav_links = []

            for selector in nav_selectors:
                try:
                    links = page.locator(selector).all()
                    for link in links[:30]:
                        href = link.get_attribute("href") or ""
                        try:
                            text = link.inner_text(timeout=2000).strip()
                        except Exception:
                            text = ""

                        if href and text:
                            all_nav_links.append({"href": href, "text": text})
                except Exception:
                    continue

            indicators["navigation_links"] = all_nav_links

            # 5. Language switcher elements
            lang_selectors = [
                '[class*="lang"]',
                '[class*="language"]',
                ".language-selector",
                "[data-language]",
            ]

            lang_elements = []
            for selector in lang_selectors:
                try:
                    elements = page.locator(selector).all()
                    for elem in elements[:10]:
                        try:
                            text = elem.inner_text(timeout=2000).strip()
                        except Exception:
                            text = ""
                        html = elem.evaluate("el => el.outerHTML")

                        if text or "href" in html:
                            lang_elements.append({
                                "text": text,
                                "html_snippet": html[:300],
                            })
                except Exception:
                    continue

            indicators["language_switcher_elements"] = lang_elements

            # 6. URL patterns
            all_links = page.locator("a[href]").all()
            urls = []
            for link in all_links[:100]:
                href = link.get_attribute("href")
                if href:
                    full_url = urljoin(base_url, href)
                    urls.append(full_url)

            indicators["url_patterns"] = urls

            # 7. Sample body text (first 100 words)
            try:
                body_text = page.locator("body").first.inner_text(timeout=5000)
                words = body_text.split()[:100]
                indicators["sample_text"] = " ".join(words)
            except Exception:
                pass

            # 8. Sitemap URLs (check robots.txt first, fallback to /sitemap.xml)
            try:
                req_headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                }
                sitemap_urls_to_try = []

                # Parse robots.txt for Sitemap directives
                robots_url = urljoin(base_url, "/robots.txt")
                robots_resp = requests.get(robots_url, timeout=10, headers=req_headers)
                if robots_resp.status_code == 200:
                    for line in robots_resp.text.splitlines():
                        if line.strip().lower().startswith("sitemap:"):
                            sm_url = line.split(":", 1)[1].strip()
                            sitemap_urls_to_try.append(sm_url)

                # Fallback if robots.txt had no sitemaps
                if not sitemap_urls_to_try:
                    sitemap_urls_to_try.append(urljoin(base_url, "/sitemap.xml"))

                all_locs = []
                for sm_url in sitemap_urls_to_try:
                    try:
                        sm_resp = requests.get(sm_url, timeout=10, headers=req_headers)
                        if sm_resp.status_code == 200:
                            sm_soup = BeautifulSoup(sm_resp.content, "xml")
                            # Handle sitemap index (nested sitemaps)
                            nested = sm_soup.find_all("sitemap")
                            if nested:
                                for ns in nested[:10]:
                                    loc = ns.find("loc")
                                    if loc:
                                        try:
                                            ns_resp = requests.get(loc.text, timeout=10, headers=req_headers)
                                            if ns_resp.status_code == 200:
                                                ns_soup = BeautifulSoup(ns_resp.content, "xml")
                                                all_locs.extend(l.text for l in ns_soup.find_all("loc"))
                                        except Exception:
                                            pass
                            else:
                                all_locs.extend(l.text for l in sm_soup.find_all("loc"))
                    except Exception:
                        continue

                indicators["sitemap_urls"] = all_locs[:50]
            except Exception:
                pass

        except Exception as e:
            print(f"    Error extracting indicators: {e}")

        return indicators

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    def detect_languages_with_llm(self, indicators: Dict, company_name: str) -> List[str]:
        """Usa Gemini Flash per identificare lingue dal contenuto estratto"""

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

8. Sitemap URLs:
{json.dumps(indicators.get('sitemap_urls', [])[:30], indent=2)}

COMPITO:
Identifica TUTTI i codici lingua ISO 639-1 (2 lettere) disponibili su questo sito.
Analizza hreflang, URL patterns (/it/, /en/), menu, switchers, sitemap, contenuto.

CODICI: IT (Italiano), EN (Inglese), ES (Spagnolo), DE (Tedesco), FR (Francese), PT (Portoghese)

Rispondi SOLO con JSON array: ["IT", "EN"]
Se solo italiano o nessun indicatore, rispondi: ["IT"]
"""

        url = "https://openrouter.ai/api/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.openrouter_api_key}",
            "Content-Type": "application/json",
        }

        payload = {
            "model": "google/gemma-3-27b-it",
            "messages": [
                {
                    "role": "system",
                    "content": "Sei un esperto di analisi multilingue di siti web. Rispondi SOLO con JSON valido.",
                },
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.1,
            "max_tokens": 150,
        }

        try:
            response = requests.post(url, headers=headers, json=payload)
            response.raise_for_status()

            result = response.json()["choices"][0]["message"]["content"].strip()

            # Remove markdown code blocks if present
            if "```" in result:
                result = result.split("```")[1].replace("json", "").strip()

            languages = json.loads(result)

            # Handle dict response (e.g. {"languages": ["IT", "EN"]})
            if isinstance(languages, dict):
                for v in languages.values():
                    if isinstance(v, list):
                        languages = v
                        break
                else:
                    languages = ["IT"]

            if not isinstance(languages, list):
                languages = [languages]

            # Validate and normalize
            valid_languages = {"IT", "EN", "ES", "DE", "FR", "PT"}
            detected = [lang.upper() for lang in languages if isinstance(lang, str) and lang.upper() in valid_languages]

            if not detected:
                detected = ["IT"]

            return sorted(list(set(detected)))

        except Exception as e:
            print(f"    LLM detection error: {e}")
            return ["IT"]

    def extract_address_from_snippets(self, search_results: List[Dict]) -> Optional[str]:
        """Estrae indirizzo SEDE LEGALE dai snippet di siti directory (ufficiocamerale, fatturatoitalia, companyreports)"""
        DIRECTORY_DOMAINS = ["ufficiocamerale.it", "fatturatoitalia.it", "companyreports.it",
                             "informaimprese.it", "registroimprese.it", "atoka.io"]

        # Pattern per indirizzi italiani
        address_patterns = [
            # Via/Viale/Piazza + strada + numero + CAP + città
            r'((?:Via|Viale|Piazza|Corso|Largo|Strada|Vicolo|Località|Loc\.|P\.zza|V\.le)\s+[A-Za-zÀ-ÿ\s\'\.\-]+?\s*,?\s*\d+[\s,\-]+\d{5}\s+[A-Za-zÀ-ÿ\s\']+)',
            # Solo Via + strada + numero (senza CAP)
            r'((?:Via|Viale|Piazza|Corso|Largo|Strada|Vicolo|P\.zza|V\.le)\s+[A-Za-zÀ-ÿ\s\'\.\-]+?\s*,?\s*\d+)',
        ]

        for result in search_results:
            url = result.get("url", "").lower()
            if any(domain in url for domain in DIRECTORY_DOMAINS):
                description = result.get("description", "")
                if description:
                    # Prima cerca specificamente dopo "SEDE LEGALE"
                    sede_legale_match = re.search(
                        r'sede\s*legale[:\s]+(.{10,100})',
                        description,
                        re.IGNORECASE
                    )
                    if sede_legale_match:
                        sede_text = sede_legale_match.group(1)
                        for pattern in address_patterns:
                            match = re.search(pattern, sede_text, re.IGNORECASE)
                            if match:
                                address = match.group(1).strip()
                                address = re.sub(r'\s+', ' ', address)
                                address = address.strip(' ,.-')
                                if len(address) > 10:
                                    return address

                    # Fallback: cerca qualsiasi indirizzo nel testo
                    for pattern in address_patterns:
                        match = re.search(pattern, description, re.IGNORECASE)
                        if match:
                            address = match.group(1).strip()
                            address = re.sub(r'\s+', ' ', address)
                            address = address.strip(' ,.-')
                            if len(address) > 10:
                                return address
        return None

    def verify_website(self, page: Page, cf: str, piva: Optional[str],
                       reference_address: Optional[str] = None) -> bool:
        """Verifica se il sito contiene CF, P.IVA o indirizzo aziendale (ignora spazi)"""
        try:
            body_text = page.locator("body").first.inner_text(timeout=5000)
            # Remove ALL whitespace characters (spaces, non-breaking spaces, tabs, newlines)
            body_stripped = re.sub(r'\s+', '', body_text)
            body_lower = body_text.lower()

            # Also get HTML source for cases where P.IVA is in attributes or hidden elements
            html_content = page.content()
            html_stripped = re.sub(r'\s+', '', html_content)

            # Check CF
            if cf:
                cf_clean = cf.replace(" ", "").replace(".", "").replace("-", "")
                if cf_clean in body_stripped or cf_clean in html_stripped:
                    return True

            # Check P.IVA (also handle IT prefix: IT00566270989)
            if piva:
                piva_clean = piva.replace(" ", "").replace(".", "").replace("-", "")
                # Remove IT/it prefix if present in stored value
                if piva_clean.upper().startswith("IT"):
                    piva_clean = piva_clean[2:]
                # Search for both: raw number and with IT prefix
                if piva_clean in body_stripped or piva_clean in html_stripped:
                    return True
                # Also search with IT prefix (website might show "IT00566270989")
                piva_with_it = "IT" + piva_clean
                if piva_with_it in body_stripped.upper() or piva_with_it in html_stripped.upper():
                    return True

            # Check indirizzo di riferimento (dai siti directory)
            if reference_address:
                html_lower = html_content.lower()
                # Normalizza l'indirizzo per il confronto
                addr_normalized = reference_address.lower()
                # Estrai componenti chiave dell'indirizzo (via, nome strada, numero civico, CAP, città)
                # Es: "Via Roma 123" -> ["via", "roma", "123"]
                addr_parts = re.findall(r'[a-zà-ÿ]+|\d+', addr_normalized)

                # Filtra parti troppo comuni o corte
                significant_parts = [p for p in addr_parts if len(p) > 2 and p not in {'via', 'viale', 'piazza', 'corso', 'largo'}]

                if len(significant_parts) >= 2:
                    # Prima cerca nella sezione SEDE LEGALE del sito (più affidabile)
                    sede_legale_match = re.search(r'sede\s*legale[:\s]*(.{0,300})', body_lower, re.IGNORECASE)
                    if sede_legale_match:
                        sede_section = sede_legale_match.group(1)
                        matches_sede = sum(1 for part in significant_parts if part in sede_section)
                        if matches_sede >= 2:
                            return True

                    # Fallback: cerca in tutto il body/HTML
                    matches_body = sum(1 for part in significant_parts if part in body_lower)
                    matches_html = sum(1 for part in significant_parts if part in html_lower)
                    # Se almeno 2 componenti significativi matchano
                    if matches_body >= 2 or matches_html >= 2:
                        return True

                    # Alternativa: cerca la stringa intera (normalizzata)
                    addr_search = re.sub(r'\s+', ' ', addr_normalized).strip()
                    if addr_search in body_lower or addr_search in html_lower:
                        return True

            return False
        except Exception as e:
            print(f"    Verify error: {e}")
            return False

    def find_contact_urls(self, page: Page, base_url: str) -> List[str]:
        """Trova URL delle pagine contatti/chi siamo/privacy dal menu di navigazione"""
        CONTACT_SLUGS = {"contatti", "contacts", "contattaci", "contact-us", "contact",
                         "chi-siamo", "about", "about-us", "azienda", "company",
                         "privacy", "privacy-policy", "legal", "note-legali"}

        contact_urls: list = []
        try:
            all_links = page.locator("a[href]").all()
            for link in all_links:
                href = link.get_attribute("href") or ""
                full_url = urljoin(base_url, href)
                parsed = urlparse(full_url)
                # Only same-domain links
                if urlparse(base_url).netloc != parsed.netloc:
                    continue
                path_parts = [p.lower().strip("/") for p in parsed.path.split("/") if p]
                if any(slug in path_parts for slug in CONTACT_SLUGS):
                    if full_url not in contact_urls:
                        contact_urls.append(full_url)
        except Exception:
            pass

        return contact_urls[:5]

    def extract_emails(self, page: Page, base_url: str, contact_urls: List[str]) -> List[str]:
        """Estrae email da mailto link, testo pagina e pagine contatti"""
        EMAIL_RE = re.compile(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}')
        BLOCKED_PREFIXES = ("noreply@", "no-reply@", "wordpress@", "example@",
                            "info@example", "email@example", "test@")

        found_emails: set = set()

        def _collect_from_page(p: Page):
            # 1. mailto: links
            try:
                mailto_links = p.locator('a[href^="mailto:"]').all()
                for link in mailto_links:
                    href = link.get_attribute("href") or ""
                    email = href.replace("mailto:", "").split("?")[0].strip().lower()
                    if email:
                        found_emails.add(email)
            except Exception:
                pass

            # 2. Regex on body text
            try:
                body_text = p.locator("body").first.inner_text(timeout=5000)
                for match in EMAIL_RE.findall(body_text):
                    found_emails.add(match.lower())
            except Exception:
                pass

        # Collect from homepage
        _collect_from_page(page)

        # Navigate to contact pages (max 3) and extract emails
        for contact_url in contact_urls[:3]:
            try:
                page.goto(contact_url, timeout=15000, wait_until="domcontentloaded")
                page.wait_for_timeout(2000)
                _collect_from_page(page)
            except Exception:
                continue

        # Filter out blocked prefixes and invalid emails
        filtered = []
        for email in found_emails:
            if any(email.startswith(prefix) for prefix in BLOCKED_PREFIXES):
                continue
            if not EMAIL_RE.fullmatch(email):
                continue
            filtered.append(email)

        # Deduplicate (already a set, but sorted for determinism) and return first 3
        return sorted(set(filtered))[:3]

    def verify_on_contact_pages(self, page: Page, contact_urls: List[str],
                                 cf: str, piva: Optional[str]) -> bool:
        """Verifica P.IVA/CF anche sulle pagine contatti/chi siamo/privacy"""
        for contact_url in contact_urls[:3]:
            try:
                page.goto(contact_url, timeout=15000, wait_until="domcontentloaded")
                page.wait_for_timeout(2000)

                body_text = page.locator("body").first.inner_text(timeout=5000)
                body_stripped = re.sub(r'\s+', '', body_text)
                html_content = page.content()
                html_stripped = re.sub(r'\s+', '', html_content)

                if cf:
                    cf_clean = cf.replace(" ", "").replace(".", "").replace("-", "")
                    if cf_clean in body_stripped or cf_clean in html_stripped:
                        return True

                if piva:
                    piva_clean = piva.replace(" ", "").replace(".", "").replace("-", "")
                    # Remove IT/it prefix if present in stored value
                    if piva_clean.upper().startswith("IT"):
                        piva_clean = piva_clean[2:]
                    # Search for raw number
                    if piva_clean in body_stripped or piva_clean in html_stripped:
                        return True
                    # Also search with IT prefix (website might show "IT00566270989")
                    piva_with_it = "IT" + piva_clean
                    if piva_with_it in body_stripped.upper() or piva_with_it in html_stripped.upper():
                        return True
            except Exception:
                continue

        return False

    def analyze_website(self, url: str, company_name: str,
                        cf: str, piva: Optional[str],
                        reference_address: Optional[str] = None) -> Tuple[List[str], bool, List[str]]:
        """Pipeline: Playwright -> language indicators + verify CF/P.IVA/address + extract emails -> Return (languages, confirmed, emails)"""

        print(f"  -> Extracting indicators with Playwright...")
        if reference_address:
            print(f"  -> Reference address from directory: {reference_address}")

        try:
            with sync_playwright() as p:
                # Use separate Chromium instance (doesn't interfere with Chrome service)
                browser = p.chromium.launch(
                    headless=True,
                    args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                )
                context = browser.new_context(
                    locale="it-IT",
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                    viewport={"width": 1920, "height": 1080},
                )
                context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
                page = context.new_page()

                try:
                    page.goto(url, timeout=15000, wait_until="networkidle")
                except Exception:
                    # Fallback: some sites never reach networkidle (analytics, ads)
                    page.goto(url, timeout=30000, wait_until="domcontentloaded")
                page.wait_for_timeout(3000)

                # Extract language indicators from homepage
                indicators = self.extract_language_indicators(page, url)

                # Find contact/about/privacy page URLs
                contact_urls = self.find_contact_urls(page, url)

                # PRIORITY 1: Check P.IVA/CF on homepage (no address check)
                confirmed = self.verify_website(page, cf, piva, reference_address=None)

                # PRIORITY 2: Check P.IVA/CF on contact pages
                if not confirmed and contact_urls:
                    confirmed = self.verify_on_contact_pages(page, contact_urls, cf, piva)

                # PRIORITY 3 (fallback): Check address matching only if P.IVA/CF not found
                if not confirmed and reference_address:
                    # Go back to homepage for address check
                    try:
                        page.goto(url, timeout=15000, wait_until="domcontentloaded")
                        page.wait_for_timeout(2000)
                    except Exception:
                        pass
                    confirmed = self.verify_website(page, cf=None, piva=None, reference_address=reference_address)

                # Go back to homepage before extracting emails
                try:
                    page.goto(url, timeout=15000, wait_until="domcontentloaded")
                    page.wait_for_timeout(2000)
                except Exception:
                    pass

                # Extract emails from homepage and contact pages
                emails = self.extract_emails(page, url, contact_urls)

                browser.close()

            print(f"  -> Analyzing with Gemini Flash...")
            languages = self.detect_languages_with_llm(indicators, company_name)

            return languages, confirmed, emails

        except Exception as e:
            print(f"  x Analysis error: {e}")
            return ["IT"], False, []

    # ===== UPDATE AIRTABLE (disabilitato — si salva su SQLite) =====

    def update_airtable(self, *args, **kwargs):
        """Deprecato: i risultati vengono salvati localmente su SQLite, non su Airtable."""
        raise RuntimeError("update_airtable() è disabilitato. Usa save_to_sqlite().")

    # ===== MAIN PIPELINE =====

    def process_companies(self, max_companies: int = None):
        """Pipeline: Airtable (input) -> DDG -> LLM -> Playwright -> SQLite (output)"""
        print("Starting company website analyzer...\n")

        companies = self.fetch_airtable_records()
        if max_companies:
            companies = companies[:max_companies]
            print(f"Processing {len(companies)} companies (limited for testing)\n")
        else:
            print(f"Found {len(companies)} companies to process\n")

        if not companies:
            print("No companies to process. Exiting.")
            return

        processed = 0
        skipped = 0
        errors = 0

        for i, company in enumerate(companies, 1):
            print(f"[{i}/{len(companies)}] {company['azienda']}")

            # Skip se già processata in SQLite (niente chiamate Airtable!)
            if self._is_processed(company["record_id"]):
                print(f"  - Skipped (già in SQLite)\n")
                skipped += 1
                continue

            try:
                # FASE 1: Identify website via DuckDuckGo Search + LLM
                try:
                    search_results = self.search_company(company["azienda"], company.get("PIVA", ""))
                except RetryError:
                    print(f"  x DuckDuckGo search non disponibile (rate limit), skipping\n")
                    errors += 1
                    continue

                if search_results is None:
                    print(f"  x DuckDuckGo rate limited (risposta vuota), skipping\n")
                    errors += 1
                    continue

                if not search_results:
                    print(f"  x Nessun risultato trovato")
                    self.save_to_sqlite(
                        company["record_id"], company["azienda"],
                        company.get("CF", ""), company.get("PIVA", ""),
                        "NOT_FOUND", [], False, []
                    )
                    print()
                    errors += 1
                    continue

                official_url = self.analyze_with_llm(
                    company["azienda"],
                    company["CF"],
                    search_results,
                )

                if not official_url:
                    print(f"  x Sito non trovato dall'LLM")
                    self.save_to_sqlite(
                        company["record_id"], company["azienda"],
                        company.get("CF", ""), company.get("PIVA", ""),
                        "NOT_FOUND", [], False, []
                    )
                    print()
                    errors += 1
                    continue

                print(f"  + Website: {official_url}")

                # Estrai indirizzo di riferimento dai siti directory (double-check)
                reference_address = self.extract_address_from_snippets(search_results)

                # FASE 2: Language detection + website verification + email extraction
                piva = company.get("PIVA", "")
                languages, confirmed, emails = self.analyze_website(
                    official_url,
                    company["azienda"],
                    company["CF"],
                    piva or None,
                    reference_address,
                )
                print(f"  + Languages: {', '.join(languages)}")
                print(f"  + Confirmed: {'YES' if confirmed else 'NO'}")
                if emails:
                    print(f"  + Emails: {', '.join(emails)}")
                else:
                    print(f"  - No emails found")

                # Salva su SQLite (non più su Airtable)
                self.save_to_sqlite(
                    company["record_id"], company["azienda"],
                    company.get("CF", ""), piva,
                    official_url, languages, confirmed, emails,
                )
                print()
                processed += 1

            except Exception as e:
                print(f"  x ERROR: {e}\n")
                errors += 1

            # Rate limiting — runs for every company (success, error, not-found)
            time.sleep(1)

        print(f"\nDone! Processed: {processed}, Skipped: {skipped}, Errors: {errors}, Total: {len(companies)}")

    # ===== UTILITY =====

    def export_csv(self, output_path: str = None):
        """Esporta tutti i risultati dal DB SQLite in un file CSV"""
        import csv
        output_path = output_path or os.path.join(os.path.dirname(__file__), "results.csv")
        with sqlite3.connect(DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("""
                SELECT record_id, azienda, cf, piva, web, lingue, confirmed,
                       email1, email2, email3, processed_at
                FROM results
                ORDER BY processed_at DESC
            """).fetchall()
        if not rows:
            print("[CSV] Nessun dato nel DB.")
            return
        fieldnames = ["record_id", "azienda", "cf", "piva", "web", "lingue",
                      "confirmed", "email1", "email2", "email3", "processed_at"]
        with open(output_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows([dict(r) for r in rows])
        print(f"[CSV] {len(rows)} righe esportate → {output_path}")

    def reset_db(self):
        """Svuota completamente la tabella results nel DB SQLite"""
        confirm = input("Sei sicuro di voler azzerare il DB? (scrivi 'SI' per confermare): ")
        if confirm.strip().upper() != "SI":
            print("[RESET] Annullato.")
            return
        with sqlite3.connect(DB_PATH) as conn:
            deleted = conn.execute("DELETE FROM results").rowcount
            conn.commit()
        print(f"[RESET] Eliminati {deleted} record. DB azzerato.")


if __name__ == "__main__":
    import sys

    def usage():
        print("""
Uso:
  python main.py                    # processa tutte le aziende
  python main.py run [N]            # processa (opzionale: max N aziende)
  python main.py export [file.csv]  # esporta CSV (opzionale: percorso output)
  python main.py reset              # azzera il DB (chiede conferma)
""")

    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"

    if cmd == "export":
        out = sys.argv[2] if len(sys.argv) > 2 else None
        analyzer = CompanyWebsiteAnalyzer()
        analyzer.export_csv(out)

    elif cmd == "reset":
        analyzer = CompanyWebsiteAnalyzer()
        analyzer.reset_db()

    elif cmd in ("run", "help", "--help", "-h"):
        if cmd in ("help", "--help", "-h"):
            usage()
        else:
            max_companies = int(sys.argv[2]) if len(sys.argv) > 2 else None
            analyzer = CompanyWebsiteAnalyzer()
            analyzer.process_companies(max_companies=max_companies)

    elif cmd.isdigit():
        # Retrocompatibilità: python main.py 3
        analyzer = CompanyWebsiteAnalyzer()
        analyzer.process_companies(max_companies=int(cmd))

    else:
        print(f"Comando sconosciuto: '{cmd}'")
        usage()
