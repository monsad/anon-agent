<div align="center">

# 🕶️ AnonAgent

### Claude czyta Twoje umowy, ale nie widzi w nich żadnych danych osobowych.

**Pseudonimizacja dokumentów na Twoim komputerze, zanim cokolwiek trafi do AI.**<br>
PESEL, NIP, nazwiska, firmy, adresy i kwoty zamieniają się w znaczniki. Claude analizuje, komentuje i pisze raporty, a prawdziwe dane wracają do gotowego dokumentu dopiero u Ciebie.

![Claude Desktop](https://img.shields.io/badge/Claude%20Desktop-rozszerzenie%20MCP-D97757?style=for-the-badge)
![RODO](https://img.shields.io/badge/RODO-dane%20zostaj%C4%85%20lokalnie-2E7D32?style=for-the-badge)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Testy](https://img.shields.io/badge/testy-89%20%E2%9C%93-success?style=for-the-badge)
![Licencja](https://img.shields.io/badge/licencja-MIT-lightgrey?style=for-the-badge)

</div>

---

## 💡 Problem, który rozwiązuje

AI świetnie analizuje umowy, ale kancelarie, działy prawne, księgowość i HR zwykle nie mogą wysyłać danych klientów do chmury. Ręczne zaczernianie dokumentów zabiera godziny, a po nim AI nie ma już kontekstu: nie wie, kto jest kim.

**AnonAgent łączy jedno z drugim.** Każda osoba i firma dostaje stały znacznik, więc Claude dalej rozumie strukturę umowy („`[PERSON_bd1079f1]` reprezentuje `[ORG_51c0e2aa]`”), ale nigdy nie widzi, kim są.

```
📄 Oryginał      Wykonawca: Jan Kowalski, PESEL 44051401458, wynagrodzenie 125 000,00 zł
🛡️ Widzi Claude   Wykonawca: [PERSON_bd1079f1], PESEL [PESEL_7e6fd4d5], wynagrodzenie [AMOUNT_c3277461]
✅ Wynik         Wykonawca: Jan Kowalski, PESEL 44051401458, wynagrodzenie 125 000,00 zł  + komentarze Claude
```

## ⚙️ Jak to działa

```mermaid
flowchart LR
    A["📁 1_wejscie<br/>oryginały"] -->|pseudonimizacja<br/>na Twoim dysku| B["🛡️ 2_bezpieczne<br/>tylko znaczniki"]
    B <-->|czyta, komentuje,<br/>pisze raporty| C(("🤖 Claude"))
    B -->|przywrócenie danych<br/>na Twoim dysku| D["✅ 3_wyjscie<br/>gotowe dokumenty"]
    K[("🔑 .mapa.json<br/>nie opuszcza komputera")] -.-> B
    K -.-> D
```

1. **Wrzucasz** umowę, fakturę albo arkusz do folderu `1_wejscie`.
2. **AnonAgent** lokalnie wykrywa dane i zapisuje kopię ze znacznikami w `2_bezpieczne`.
3. **Claude** pracuje wyłącznie na tej kopii: analizuje ryzyka, dodaje komentarze Worda, pisze raport.
4. **Przywracanie** podstawia prawdziwe dane i zapisuje gotowy plik w `3_wyjscie`. Claude dostaje tylko potwierdzenie, nigdy treść.

## ✨ Co potrafi

| | |
|---|---|
| 🇵🇱 **Zrobiony dla polskich dokumentów** | PESEL, NIP, REGON i IBAN sprawdzane sumą kontrolną, KRS, dowód osobisty, kody pocztowe, telefony +48, kwoty także „słownie” |
| 🧠 **Rozpoznaje ludzi i firmy** | model spaCy `pl_core_news_md` z obsługą odmiany, firmy po formie prawnej (sp. z o.o., S.A.), adresy |
| 🔗 **Spójne znaczniki** | ta sama osoba to zawsze ten sam znacznik (HMAC z lokalnym sekretem), więc Claude widzi, kto jest kim |
| 📝 **Word zostaje Wordem** | podmiana na poziomie XML: pogrubienia, tabele, style i numeracja bez zmian |
| 💬 **Komentarze Claude w Wordzie** | uwagi trafiają jako natywne komentarze przy właściwych akapitach |
| 📊 **DOCX, XLSX, PDF, TXT, MD** | w Excelu ukrywany jest tekst, liczby w komórkach zostają do obliczeń |
| 📖 **Własny słownik** | `anonagent dodaj PERSON "Jan Kowalski"`: nazwy, których wykrywacz nie złapał, będą ukrywane zawsze |
| 🖱️ **Dla osób nietechnicznych** | instalacja jednym plikiem `.mcpb`, foldery wybierane przyciskiem w ustawieniach |

## 🔒 Bezpieczeństwo w szczegółach

Do modelu trafia tylko to, co przeszło przez pseudonimizację. Kilka rzeczy, o które łatwo się potknąć, jest obsłużonych wprost:

- **Ostatnie sito.** Przed każdym `read_document` tekst jest skanowany jeszcze raz. Jeśli coś przeciekło (np. dopisane później), zostaje zakryte albo dokument jest blokowany.
- **Zamknięty folder.** Nazwy dokumentów są walidowane: `../`, ścieżki bezwzględne, ukryte pliki i dowiązania symboliczne są odrzucane. Model nie dostanie się do oryginałów ani do mapy.
- **Metadane.** Autor, „ostatnio zmodyfikowane przez”, właściwości niestandardowe i autorzy komentarzy są pseudonimizowane, a miniatura pierwszej strony (obrazek z prawdziwymi danymi) jest usuwana.
- **Bez wycieków w błędach.** Wyjątki parserów mogą cytować treść umowy, więc model dostaje tylko ogólny komunikat, a szczegóły idą do lokalnego logu.
- **Nazwy plików.** Dokumenty dostają neutralne nazwy `DOK_001`, `DOK_002`…, bo „umowa_Kowalski.docx” to też dane osobowe.
- **Nieznane znaczniki.** Jeśli Claude wymyśli znacznik, którego nie ma w mapie, przywracanie wyraźnie to zgłasza.
- **Skany.** PDF bez warstwy tekstowej jest pomijany z komunikatem, a nie przepuszczany „na pusto”.

Wszystko to jest pokryte testami regresyjnymi (`tests/anonagent/test_security.py`).

> [!IMPORTANT]
> To **pseudonimizacja**, nie anonimizacja w rozumieniu RODO: z mapą da się odtworzyć dane, więc kopia wciąż jest daną osobową. Wykrywanie jest automatyczne i może coś przeoczyć. Przy ważnych dokumentach przejrzyj wersję z `2_bezpieczne`, zanim poprosisz Claude o analizę.

## 🚀 Instalacja (2 minuty)

**[⬇ Pobierz anon-agent.zip](https://github.com/monsad/anon-agent/releases/latest/download/anon-agent.zip)** i rozpakuj go (prawy przycisk → Wyodrębnij wszystko).

**Sposób A, rozszerzenie (polecany):** w Claude Desktop otwórz **Settings → Extensions → Advanced settings → Install Extension…** i wybierz `anon-agent.mcpb` z rozpakowanego folderu (okno wyboru nie widzi plików wewnątrz .zip). Możesz też pobrać [sam plik anon-agent.mcpb](https://github.com/monsad/anon-agent/releases/latest/download/anon-agent.mcpb). Pierwsze uruchomienie trwa kilka minut, bo pobiera polski model językowy.

**Sposób B, Windows:** kliknij dwukrotnie `zainstaluj-anonagent.bat`. Jeśli Windows pokaże „System Windows ochronił komputer”, wybierz Więcej informacji → Uruchom mimo to. Potem zamknij Claude Desktop całkowicie (także ikonę przy zegarze) i uruchom go ponownie.

### Własne foldery

Domyślnie wszystko leży w `AnonAgent` w katalogu domowym. Inne miejsca wybierzesz w **Settings → Extensions → anon-agent → Configure**:

- **Folder z umowami**: skąd brać oryginały,
- **Folder plików zanonimizowanych**: jedyne miejsce, które czyta Claude,
- **Folder wyników**: gotowe dokumenty z prawdziwymi danymi.

Folder z umowami musi być inny niż dwa pozostałe. Klucz do danych (`.mapa.json`, `.sekret`) zostaje zawsze w `AnonAgent` w katalogu domowym. Przy instalacji przez `.bat` te same miejsca ustawisz zmiennymi `ANONAGENT_INBOX`, `ANONAGENT_SAFE` i `ANONAGENT_OUT`.

## 💬 Użycie

Napisz w Claude Desktop:

> *„Otwórz folder na umowy”*  → przeciągasz tam pliki<br>
> *„Zpseudonimizuj nowe dokumenty, przeanalizuj ryzyka dla Zamawiającego, dodaj komentarze i przywróć dane”*<br>
> *„Otwórz folder z wynikami”*

Ta droga jest najbezpieczniejsza, bo nazwa pliku nie trafia do rozmowy. Możesz też wkleić ścieżkę do pliku leżącego gdziekolwiek (prawy przycisk → **Kopiuj jako ścieżkę**) i napisać *„Zanonimizuj plik …”*.

> [!WARNING]
> **Nie dołączaj dokumentu spinaczem do czatu.** Wtedy trafia do Claude bez pseudonimizacji.

## 🧰 Narzędzia MCP

| Narzędzie | Co robi |
|---|---|
| `anonymize_inbox` | pseudonimizuje nowe pliki z `1_wejscie` do `2_bezpieczne/DOK_nnn` |
| `anonymize_file` | to samo dla pliku wskazanego ścieżką |
| `open_folder` | otwiera folder z umowami, zanonimizowanymi albo wynikami |
| `list_documents` | lista dokumentów na znacznikach |
| `read_document` | treść dokumentu (z komentarzami Worda), po ostatnim sicie |
| `docx_add_comment` | komentarz Worda przy akapicie z podanym fragmentem |
| `create_document` | nowy .docx, np. raport z analizy |
| `restore_document` | przywraca dane do `3_wyjscie`; modelowi zwraca tylko potwierdzenie |

## 🛠️ Dla programistów

```bash
uv sync --extra ner --extra mcp
uv pip install https://github.com/explosion/spacy-models/releases/download/pl_core_news_md-3.8.0/pl_core_news_md-3.8.0-py3-none-any.whl
uv run pytest
uv run anonagent check umowa.docx        # co zostanie wykryte, nic nie zapisuje
sh scripts/build.sh                       # buduje dist/anon-agent.zip, .mcpb i .bat
```

Bez modelu: `anonagent init | run | review | check PLIK | dodaj RODZAJ "tekst" | claude-desktop`.

---

<div align="center">

**Autorka: Monika Sadlok** · [AI Business Solutions](https://aibusinesssolution.info)<br>
Wdrożenie w firmie, własne reguły wykrywania albo integracja z innym modelem? Napisz.

Licencja MIT

</div>
