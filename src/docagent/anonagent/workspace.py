"""Foldery AnonAgenta: 1_wejscie (oryginały) -> 2_bezpieczne (na znacznikach) -> 3_wyjscie (przywrócone).

Mapa znacznik -> prawdziwa wartość leży tylko na dysku (.mapa.json) i nigdy nie trafia do modelu.
"""

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path, PureWindowsPath

import docx
import openpyxl
from docx.oxml.ns import qn
from docx.oxml.parser import parse_xml
from lxml import etree
from pypdf import PdfReader

from docagent.anonymizer import AnonymizationSettings, Anonymizer, DictionaryDetector, Kind, LeakDetected, PatternDetector, Span, restore
from docagent.anonymizer.core import MAX_PASSES
from docagent.anonymizer.tokens import TOKEN_RE, make_token

W_P, W_T, W_DEL_T, W_INSTR = qn("w:p"), qn("w:t"), qn("w:delText"), qn("w:instrText")
TEXT_TAGS = (W_T, W_DEL_T, W_INSTR)  # zwykły tekst, tekst usunięty w śledzeniu zmian, kody pól (np. mailto:)
# Atrybuty XML z danymi osób: autorzy komentarzy i śledzonych zmian, inicjały, identyfikatory kont (people.xml).
PERSON_ATTRS = {"author", "initials", "userId"}
# Wszystko, co przypomina znacznik, ale nie ma go w mapie (np. wymyślony przez model [PERSON_7]).
TOKEN_LIKE_RE = re.compile(r"\[[A-Z]{3,}(?:_[A-Za-z0-9]+)*\]")


class UserError(ValueError):
    """Błąd, którego treść można bezpiecznie pokazać modelowi (nie zawiera danych z dokumentów)."""


class DocumentNotFound(UserError, FileNotFoundError):
    pass
TEXT_SUFFIXES = {".txt", ".md"}
SUPPORTED = {".docx", ".xlsx", ".pdf", *TEXT_SUFFIXES}
_SAVE_AS_DOCX = "starszy format Worda; otwórz plik w Wordzie i wybierz Plik → Zapisz jako → Dokument programu Word (*.docx)"
UNSUPPORTED_HINTS = {
    ".doc": _SAVE_AS_DOCX,
    ".rtf": _SAVE_AS_DOCX,
    ".odt": _SAVE_AS_DOCX,
    ".xls": "starszy format Excela; zapisz go jako Skoroszyt programu Excel (*.xlsx)",
    ".ods": "zapisz arkusz jako Skoroszyt programu Excel (*.xlsx)",
    ".jpg": "zdjęcie lub skan; potrzebny dokument z tekstem (.docx albo PDF z tekstem)",
    ".jpeg": "zdjęcie lub skan; potrzebny dokument z tekstem (.docx albo PDF z tekstem)",
    ".png": "zdjęcie lub skan; potrzebny dokument z tekstem (.docx albo PDF z tekstem)",
}
# Umowy: wartość kontraktu to tajemnica handlowa, więc kwoty też ukrywamy (domyślnie anonimizator ich nie ukrywa).
SETTINGS = AnonymizationSettings(enabled_kinds=frozenset(Kind))


def _build_detectors() -> list:
    detectors: list = [PatternDetector()]
    try:
        from docagent.anonymizer.detectors.ner import SpacyNerDetector

        detectors.append(SpacyNerDetector(model="pl_core_news_md"))
    except Exception:  # bez spaCy działają wzorce i słownik
        pass
    return detectors


def _env_path(name: str) -> Path | None:
    """Folder z ustawień rozszerzenia; pusta wartość albo nierozwinięta zmienna (${...}) = domyślny."""
    value = os.environ.get(name, "").strip()
    return Path(value).expanduser() if value and "${" not in value else None


class Workspace:
    def __init__(self, root: Path | None = None, inbox: Path | None = None, safe: Path | None = None,
                 out: Path | None = None):
        self.root = Path(root or _env_path("ANONAGENT_HOME") or Path.home() / "AnonAgent")
        self.inbox = Path(inbox or _env_path("ANONAGENT_INBOX") or self.root / "1_wejscie")
        self.safe = Path(safe or _env_path("ANONAGENT_SAFE") or self.root / "2_bezpieczne")
        self.out = Path(out or _env_path("ANONAGENT_OUT") or self.root / "3_wyjscie")
        self._state_file = self.root / ".mapa.json"
        self._secret_file = self.root / ".sekret"
        self.dictionary_file = self.root / "slownik.txt"
        self._detectors: list | None = None

    # --- przygotowanie ---

    def init(self) -> None:
        for folder in (self.root, self.inbox, self.safe, self.out):
            folder.mkdir(parents=True, exist_ok=True)
        if not self._secret_file.exists():
            self._secret_file.write_text(secrets.token_hex(32))
            self._secret_file.chmod(0o600)
        if not self.dictionary_file.exists():
            self.dictionary_file.write_text(
                "# Znane nazwy, które zawsze ukrywać. Jedna na linię: RODZAJ<TAB>tekst, np.\n"
                "# PERSON\tJan Kowalski\n# ORG\tHurtownia Paliw Sp. z o.o.\n"
            )

    def _secret(self) -> bytes:
        if not self._secret_file.exists():
            self.init()
        return self._secret_file.read_text().strip().encode()

    def _dictionary(self) -> list[tuple[str, Kind]]:
        if not self.dictionary_file.exists():
            return []
        entries = []
        for line in self.dictionary_file.read_text().splitlines():
            kind, sep, text = line.partition("\t")
            if sep and not line.startswith("#") and kind.strip() in Kind.__members__.values():
                entries.append((text.strip(), Kind(kind.strip())))
        return entries

    def add_to_dictionary(self, text: str, kind: Kind) -> None:
        self.init()
        with self.dictionary_file.open("a") as f:
            f.write(f"{kind}\t{text.strip()}\n")

    def anonymizer(self) -> Anonymizer:
        if self._detectors is None:
            self._detectors = _build_detectors()
        return Anonymizer([*self._detectors, DictionaryDetector(self._dictionary())], self._secret(), SETTINGS)

    def _load_state(self) -> dict:
        if self._state_file.exists():
            return json.loads(self._state_file.read_text())
        return {"docs": {}, "mapping": {}}

    def _save_state(self, state: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._state_file.write_text(json.dumps(state, ensure_ascii=False, indent=1))
        self._state_file.chmod(0o600)

    # --- pseudonimizacja ---

    def anonymize_inbox(self) -> list[dict]:
        """Nowe pliki z 1_wejscie -> 2_bezpieczne/DOK_nnn. Nazwy oryginałów nie wychodzą poza dysk."""
        if self.inbox.resolve() in (self.safe.resolve(), self.out.resolve()):
            # Inaczej kolejne uruchomienia brałyby własne wyniki za nowe umowy.
            raise UserError("Folder z umowami musi być inny niż folder zanonimizowanych plików i folder wyników.")
        self.init()
        state = self._load_state()
        done = set(state["docs"].values())
        anonymizer = self.anonymizer()
        report = []
        already_done = 0
        # Nazw plików modelowi nie podajemy (bywają danymi osobowymi), tylko rozszerzenie.
        for source in sorted(self.inbox.iterdir()):
            suffix = source.suffix.lower()
            if source.is_dir() or source.name.startswith((".", "~$")):
                continue
            if source.name in done:
                already_done += 1
                continue
            if suffix not in SUPPORTED:
                report.append({
                    "pominiety_plik": suffix or "(bez rozszerzenia)",
                    "powod": UNSUPPORTED_HINTS.get(suffix, "nieobsługiwany format; obsługiwane: .docx, .xlsx, .pdf, .txt, .md"),
                })
                continue
            target_suffix = suffix if suffix in {".docx", ".xlsx"} else ".txt"
            name = f"DOK_{len(state['docs']) + 1:03d}{target_suffix}"
            mapping: dict[str, str] = {}
            sheet_names: dict[str, str] = {}
            notes: dict = {}
            try:
                if suffix == ".docx":
                    _anonymize_docx(source, self.safe / name, anonymizer, self._secret(), mapping)
                elif suffix == ".xlsx":
                    _anonymize_xlsx(source, self.safe / name, anonymizer, mapping, self._secret(), sheet_names)
                else:
                    if suffix == ".pdf":
                        pages = _pdf_pages(source)
                        empty = [i for i, page in enumerate(pages, start=1) if len(page.strip()) < 20]
                        if len(empty) == len(pages):
                            report.append({"pominiety_plik": ".pdf", "powod": "PDF bez warstwy tekstowej (skan). "
                                           "Zapisz go jako .docx albo przepuść przez OCR (np. ocrmypdf -l pol)."})
                            continue
                        if empty:
                            notes["uwaga"] = (f"Strony bez tekstu (prawdopodobnie skany): {', '.join(map(str, empty))}. "
                                              "Ich treści nie ma w dokumencie — przepuść PDF przez OCR, jeśli są ważne.")
                        text = "\n".join(pages)
                    else:
                        text = _read_plain(source)
                    result = anonymizer.anonymize(text)
                    mapping.update(result.mapping)
                    (self.safe / name).write_text(result.text)
            except LeakDetected as e:
                report.append({"dokument": name, "blad": str(e)})
                continue
            except Exception as e:  # uszkodzony plik nie może zatrzymać reszty folderu
                report.append({"pominiety_plik": suffix, "powod": f"nie da się odczytać pliku ({type(e).__name__})"})
                continue
            state["docs"][name] = source.name
            if sheet_names:
                state.setdefault("sheets", {})[name] = sheet_names
            for token, value in mapping.items():
                state["mapping"].setdefault(token, value)
            self._save_state(state)
            counts = Counter(TOKEN_RE.fullmatch(t)["kind"] for t in mapping)
            report.append({"dokument": name, "ukryte": dict(sorted(counts.items())), **notes})
        if not report:
            report.append({"info": f"Brak nowych plików w folderze z umowami: {self.inbox}. "
                                   f"Wcześniej przetworzone: {already_done}. Użyj list_documents albo open_folder, "
                                   "żeby otworzyć ten folder użytkownikowi."})
        return report

    def check(self, path: Path) -> list[Span]:
        """Co wykrywacz znalazłby w pliku — bez zapisywania czegokolwiek."""
        if path.suffix.lower() == ".docx":
            text = "\n".join(_segment_text(seg) for seg in _docx_segments(docx.Document(str(path))))
        elif path.suffix.lower() == ".xlsx":
            text = "\n".join(_xlsx_text(openpyxl.load_workbook(path)))
        else:
            text = _read_plain(path)
        return self.anonymizer().detect(text)

    def review(self) -> dict[str, str]:
        return dict(self._load_state()["mapping"])

    def import_file(self, path: str) -> list[dict]:
        """Kopiuje wskazany plik (z dowolnego miejsca) do folderu z umowami i od razu go pseudonimizuje."""
        source = Path(path.strip().strip('"').strip("'")).expanduser()
        if not source.is_file():
            raise DocumentNotFound(
                "Nie ma takiego pliku. W Eksploratorze kliknij plik prawym przyciskiem → Kopiuj jako ścieżkę "
                "i wklej całą ścieżkę."
            )
        if source.suffix.lower() not in SUPPORTED:
            hint = UNSUPPORTED_HINTS.get(source.suffix.lower(), "obsługiwane: .docx, .xlsx, .pdf, .txt, .md")
            raise UserError(f"Nie obsługuję plików {source.suffix or 'bez rozszerzenia'}: {hint}.")
        # Ochrona przed wstrzyknięciem poleceń: model nie może kazać skopiować np. ~/.ssh/... albo plików systemowych.
        home = Path.home().resolve()
        real = source.resolve()
        if home not in real.parents or any(part.startswith(".") for part in real.relative_to(home).parts):
            raise UserError("Mogę wziąć tylko plik z folderu użytkownika (np. Pulpit, Dokumenty, Pobrane), "
                            "nie z folderów systemowych ani ukrytych. Możesz też wrzucić plik do folderu „umowy”.")
        self.init()
        target = self.inbox / source.name
        if source.resolve() != target.resolve():
            n = 2
            while target.exists() and target.read_bytes() != source.read_bytes():
                target = self.inbox / f"{source.stem} ({n}){source.suffix}"
                n += 1
            shutil.copy2(source, target)
        return self.anonymize_inbox()

    def folders(self) -> dict[str, str]:
        self.init()
        return {"umowy": str(self.inbox), "zanonimizowane": str(self.safe), "wyniki": str(self.out)}

    def open_folder(self, which: str = "umowy") -> str:
        """Otwiera folder w Eksploratorze / Finderze, żeby nie trzeba było go szukać."""
        folders = self.folders()
        if which not in folders:
            raise UserError(f"Nieznany folder. Do wyboru: {', '.join(folders)}.")
        path = folders[which]
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
        return f"Otworzyłem folder „{which}”: {path}"

    # --- dokumenty po stronie bezpiecznej (to widzi model) ---

    def _safe_target(self, name: str) -> Path:
        """Ścieżka WYŁĄCZNIE wewnątrz folderu zanonimizowanych: bez folderów, '..', plików ukrytych i dowiązań."""
        name = (name or "").strip()
        bad = (not name or name in {".", ".."} or name.startswith(".") or "\x00" in name
               or Path(name).name != name or PureWindowsPath(name).name != name)
        if bad:
            raise DocumentNotFound("Podaj samą nazwę dokumentu z list_documents, np. DOK_001.docx — bez folderów i ścieżek.")
        safe_root = self.safe.resolve()
        path = self.safe / name
        if path.is_symlink() or path.resolve().parent != safe_root:
            raise DocumentNotFound("Dostęp tylko do dokumentów w folderze zanonimizowanych.")
        return path

    def _safe_path(self, name: str) -> Path:
        path = self._safe_target(name)
        if not path.is_file():
            raise DocumentNotFound(f"Nie ma dokumentu {name!r} w folderze zanonimizowanych. Użyj list_documents.")
        return path

    def list_documents(self) -> list[str]:
        self.init()
        return sorted(p.name for p in self.safe.iterdir() if p.suffix.lower() in SUPPORTED and not p.name.startswith("."))

    def read_document(self, name: str) -> str:
        return self._guard(self._read_document(name))

    def _guard(self, text: str) -> str:
        """Ostatnie sito przed modelem: jeśli coś przeszło (np. dopisane później do pliku), zakrywamy to teraz."""
        anonymizer = self.anonymizer()
        if not anonymizer.find_leaks(text):
            return text
        try:
            result = anonymizer.anonymize(text)
        except LeakDetected as e:
            raise UserError(f"Nie mogę pokazać tego dokumentu: {e}. Uruchom pseudonimizację ponownie.") from None
        state = self._load_state()
        for token, value in result.mapping.items():
            state["mapping"].setdefault(token, value)
        self._save_state(state)
        return result.text

    def _read_document(self, name: str) -> str:
        path = self._safe_path(name)
        if path.suffix.lower() == ".docx":
            document = docx.Document(str(path))
            lines = [_segment_text(seg) for seg in _docx_segments(document, body_only=True)]
            comments = [
                f"- [{c.comment_id}] {c.author}: {c.text}" for c in document.comments
            ]
            if comments:
                lines += ["", "KOMENTARZE:", *comments]
            return "\n".join(lines)
        if path.suffix.lower() == ".xlsx":
            return "\n".join(_xlsx_text(openpyxl.load_workbook(path)))
        return path.read_text()

    def add_comment(self, name: str, quote: str, comment: str, author: str = "AnonAgent") -> str:
        path = self._safe_path(name)
        if path.suffix.lower() != ".docx":
            raise UserError("Komentarze można dodawać tylko do plików .docx.")
        document = docx.Document(str(path))
        for paragraph in _all_paragraphs(document):
            if quote.strip() and quote.strip() in paragraph.text and paragraph.runs:
                document.add_comment(paragraph.runs, text=comment, author=author, initials="AA")
                document.save(str(path))
                return f"Dodano komentarz w {name} przy akapicie: {paragraph.text[:80]!r}"
        raise UserError(f"Nie znaleziono w {name} akapitu zawierającego: {quote!r}")

    def create_document(self, name: str, text: str) -> str:
        """Nowy .docx z treści modelu (na znacznikach). Linie '# ' i '## ' to nagłówki."""
        name = (name or "").strip()
        if not name.lower().endswith(".docx"):
            name += ".docx"
        self.init()
        target = self._safe_target(name)
        if name in self._load_state()["docs"]:
            raise UserError(f"{name} to spseudonimizowana umowa — nie nadpisuję jej. Wybierz inną nazwę, np. analiza_{name}.")
        document = docx.Document()
        for line in text.splitlines():
            if line.startswith("## "):
                document.add_heading(line[3:], level=2)
            elif line.startswith("# "):
                document.add_heading(line[2:], level=1)
            elif line.startswith(("- ", "* ")):
                document.add_paragraph(line[2:], style="List Bullet")
            else:
                document.add_paragraph(line)
        document.save(str(target))
        return f"Zapisano {name} w folderze zanonimizowanych."

    def restore_document(self, name: str) -> str:
        """Podstawia prawdziwe dane i zapisuje do 3_wyjscie. Zwraca tylko nazwę pliku, bez treści."""
        path = self._safe_path(name)
        state = self._load_state()
        mapping = state["mapping"]
        source = state["docs"].get(name)
        target_name = f"{Path(source).stem} (wynik){path.suffix}" if source else name
        target = self.out / target_name
        self.out.mkdir(parents=True, exist_ok=True)
        unknown: set[str] = set()

        def restore_text(value: str) -> str:
            for m in TOKEN_LIKE_RE.finditer(value or ""):
                if m.group() not in mapping:
                    unknown.add(m.group())
            return restore(value, mapping) if value else value

        if path.suffix.lower() == ".docx":
            _restore_docx(path, target, restore_text, mapping)
        elif path.suffix.lower() == ".xlsx":
            workbook = openpyxl.load_workbook(path)
            _map_xlsx_strings(workbook, restore_text)
            for sheet in workbook.worksheets:
                original = state.get("sheets", {}).get(name, {}).get(sheet.title)
                if original:
                    sheet.title = original
            workbook.save(target)
        else:
            target.write_text(restore_text(path.read_text()))
        warning = ""
        if unknown:
            shown = ", ".join(sorted(unknown)[:20])
            warning = (f" Uwaga: {len(unknown)} znacznik(ów) nie ma w mapie, więc zostały w wyniku bez zmian: {shown}. "
                       "Używaj tylko znaczników z read_document, a nowych nie wymyślaj.")
        # Nazwa oryginału bywa danymi osobowymi ("umowa Kowalski.docx"), więc modelowi jej nie podajemy.
        return f"Przywrócono dane w {name}. Wynik jest w folderze wyników.{warning}"


# --- DOCX: podmiana na poziomie w:t, żeby pogrubienia, tabele i style zostały na miejscu ---

_EXT_PROPS, _CUSTOM_PROPS = "extended-properties+xml", "custom-properties+xml"
_THUMBNAIL_REL = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"


def _all_paragraphs(document) -> Iterator:
    yield from document.paragraphs
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                yield from cell.paragraphs


class _DocxXml:
    """Wszystkie części XML pakietu .docx jako drzewa lxml.

    python-docx parsuje tylko część z nich (treść, nagłówki, stopki, komentarze). Przypisy, przypisy końcowe,
    people.xml (autorzy), app.xml (firma) i custom.xml zostają jako surowe bajty, więc parsujemy je sami
    i zapisujemy z powrotem w commit(), przed document.save().
    """

    def __init__(self, document):
        self.document = document
        self.parts: list[tuple[object, object, bool]] = []
        for part in document.part.package.iter_parts():
            ct = part.content_type
            if not ct.endswith("+xml"):
                continue
            if hasattr(part, "element"):
                self.parts.append((part, part.element, False))
            else:
                self.parts.append((part, parse_xml(part.blob), True))

    def word_elements(self) -> Iterator:
        for part, element, _ in self.parts:
            if "wordprocessingml" in part.content_type:
                yield element

    def element(self, ct_suffix: str):
        return next((el for part, el, _ in self.parts if part.content_type.endswith(ct_suffix)), None)

    def all_elements(self) -> Iterator:
        for _, element, _ in self.parts:
            yield element

    def commit(self) -> None:
        for part, element, raw in self.parts:
            if raw:
                part._blob = etree.tostring(element, encoding="UTF-8", xml_declaration=True, standalone=True)


def _docx_segments(document, body_only: bool = False, xml: "_DocxXml | None" = None,
                   tags: tuple = TEXT_TAGS) -> Iterator[list]:
    """Akapity jako listy elementów tekstowych — ze wszystkich części (treść, nagłówki, stopki, komentarze,
    przypisy) — razem z tekstem usuniętym w śledzeniu zmian i kodami pól."""
    if body_only:
        roots, tags = [document.part.element], (W_T,)
    else:
        roots = list((xml or _DocxXml(document)).word_elements())
    for root in roots:
        for p in root.iter(W_P):
            texts = [t for t in p.iter(*tags) if next(t.iterancestors(W_P)) is p]
            if texts:
                yield texts


def _segment_text(segment: list) -> str:
    return "".join(t.text or "" for t in segment)


def _replace_spans(segment: list, spans: list[tuple[int, int, str]]) -> None:
    """Zamienia zakresy tekstu akapitu; zakres rozcięty między runy trafia do pierwszego z nich."""
    starts, pos = [], 0
    for t in segment:
        starts.append(pos)
        pos += len(t.text or "")
    for start, end, new in sorted(spans, reverse=True):
        first = True
        for t, s in zip(segment, starts):
            text = t.text or ""
            e = s + len(text)
            if e <= start or s >= end:
                continue
            a, b = max(start, s) - s, min(end, e) - s
            t.text = text[:a] + (new if first else "") + text[b:]
            t.set(qn("xml:space"), "preserve")
            first = False


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1]


def _map_docx_metadata(document, xml: _DocxXml, text_fn: Callable[[str], str], person_fn: Callable[[str], str]) -> None:
    """Metadane, które nie są tekstem akapitów: właściwości pliku, autorzy komentarzy i zmian, firma,
    właściwości niestandardowe i adresy hiperłączy (np. mailto:jan.kowalski@...)."""
    props = document.core_properties
    for field in ("author", "last_modified_by"):
        if getattr(props, field):
            setattr(props, field, person_fn(getattr(props, field)))
    for field in ("title", "subject", "keywords", "comments", "category", "content_status", "identifier"):
        if getattr(props, field):
            setattr(props, field, text_fn(getattr(props, field)))
    for element in xml.all_elements():
        for el in element.iter():
            for key, value in list(el.attrib.items()):
                if _local(key) in PERSON_ATTRS and value.strip():
                    el.set(key, person_fn(value))
    app = xml.element(_EXT_PROPS)
    if app is not None:
        for el in app.iter():
            if _local(el.tag) in {"Company", "Manager", "HyperlinkBase"} and el.text and el.text.strip():
                el.text = person_fn(el.text) if _local(el.tag) == "Manager" else text_fn(el.text)
    custom = xml.element(_CUSTOM_PROPS)
    if custom is not None:
        for el in custom.iter():
            if len(el) == 0 and isinstance(el.text, str) and el.text.strip():
                el.text = text_fn(el.text)
    for part in document.part.package.iter_parts():
        for rel in part.rels.values():
            if rel.is_external and isinstance(rel._target, str):
                rel._target = text_fn(rel._target)


def _drop_thumbnail(document) -> None:
    """Miniatura pierwszej strony (docProps/thumbnail.*) to obrazek z prawdziwymi danymi."""
    rels = document.part.package.rels
    for rId, rel in list(rels.items()):
        if rel.reltype == _THUMBNAIL_REL:
            del rels[rId]


def _anonymize_docx(source: Path, target: Path, anonymizer: Anonymizer, secret: bytes, mapping: dict[str, str]) -> None:
    document = docx.Document(str(source))
    xml = _DocxXml(document)

    def mask(value: str) -> str:
        result = anonymizer.anonymize(value)
        for k, v in result.mapping.items():
            mapping.setdefault(k, v)
        return result.text

    def person(value: str) -> str:
        if TOKEN_RE.fullmatch(value.strip()):
            return value
        token = make_token(secret, Kind.PERSON, value)
        mapping.setdefault(token, value)
        return token

    for _ in range(MAX_PASSES):
        changed = False
        for segment in _docx_segments(document, xml=xml):
            leaks = anonymizer.find_leaks(_segment_text(segment))
            if not leaks:
                continue
            spans = []
            for span in leaks:
                token = make_token(secret, span.kind, span.text)
                mapping.setdefault(token, span.text)
                spans.append((span.start, span.end, token))
            _replace_spans(segment, spans)
            changed = True
        if not changed:
            break
    leaks = [span for segment in _docx_segments(document, xml=xml) for span in anonymizer.find_leaks(_segment_text(segment))]
    if leaks:
        raise LeakDetected(leaks)
    _map_docx_metadata(document, xml, mask, person)
    _drop_thumbnail(document)
    xml.commit()
    document.save(str(target))


def _restore_docx(path: Path, target: Path, restore_fn: Callable[[str], str], mapping: dict[str, str]) -> None:
    document = docx.Document(str(path))
    xml = _DocxXml(document)
    for segment in _docx_segments(document, xml=xml):
        text = _segment_text(segment)
        spans = [(m.start(), m.end(), mapping[m.group()]) for m in TOKEN_RE.finditer(text) if m.group() in mapping]
        _replace_spans(segment, spans)
        restore_fn(text)  # tylko po to, żeby zebrać nieznane znaczniki
    _map_docx_metadata(document, xml, restore_fn, restore_fn)
    xml.commit()
    document.save(str(target))


# --- XLSX i tekst ---

_HF_FIELDS = ("oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter")
_INVALID_SHEET_CHARS = re.compile(r"[\[\]:*?/\\]")


def _map_xlsx_strings(workbook, fn: Callable[[str], str], person_fn: Callable[[str], str] | None = None,
                      numbers: bool = False) -> None:
    """Każde miejsce w skoroszycie, gdzie może być tekst: komórki, komentarze (i ich autorzy),
    nagłówki/stopki wydruku, hiperłącza i właściwości pliku."""
    person_fn = person_fn or fn
    for sheet in workbook.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and not cell.value.startswith("="):
                    cell.value = fn(cell.value)
                elif numbers and isinstance(cell.value, int) and not isinstance(cell.value, bool) and len(str(abs(cell.value))) >= 9:
                    # PESEL / NIP / konto wpisane jako liczba
                    masked = fn(str(cell.value))
                    if masked != str(cell.value):
                        cell.value = masked
                if cell.comment is not None:
                    comment = cell.comment
                    comment.text = fn(comment.text or "")
                    if comment.author:
                        comment.author = person_fn(comment.author)
                if cell.hyperlink is not None and cell.hyperlink.target:
                    cell.hyperlink.target = fn(cell.hyperlink.target)
        for field in _HF_FIELDS:
            hf = getattr(sheet, field, None)
            for side in (hf.left, hf.center, hf.right) if hf is not None else ():
                if side.text:
                    side.text = fn(side.text)
    props = workbook.properties
    for field in ("creator", "lastModifiedBy"):
        if getattr(props, field):
            setattr(props, field, person_fn(getattr(props, field)))
    for field in ("title", "subject", "keywords", "description", "category"):
        if getattr(props, field):
            setattr(props, field, fn(getattr(props, field)))


def _anonymize_xlsx(source: Path, target: Path, anonymizer: Anonymizer, mapping: dict[str, str],
                    secret: bytes | None = None, sheet_names: dict[str, str] | None = None) -> None:
    workbook = openpyxl.load_workbook(source)

    def mask(value: str) -> str:
        result = anonymizer.anonymize(value)
        mapping.update({k: v for k, v in result.mapping.items() if k not in mapping})
        return result.text

    def person(value: str) -> str:
        if secret is None or TOKEN_RE.fullmatch(value.strip()):
            return mask(value)
        token = make_token(secret, Kind.PERSON, value)
        mapping.setdefault(token, value)
        return token

    _map_xlsx_strings(workbook, mask, person, numbers=True)
    # Nazwa arkusza („Kowalski 2026”) też bywa daną osobową, a nawiasów [] Excel w nazwie nie dopuszcza,
    # więc zamiast znacznika dajemy neutralną nazwę i zapamiętujemy oryginał.
    for i, sheet in enumerate(workbook.worksheets, start=1):
        if anonymizer.find_leaks(sheet.title):
            original, sheet.title = sheet.title, f"Arkusz_{i}"
            if sheet_names is not None:
                sheet_names[sheet.title] = original
    workbook.save(target)


def _xlsx_text(workbook) -> list[str]:
    lines = []
    for sheet in workbook.worksheets:
        lines.append(f"## Arkusz: {sheet.title}")
        for row in sheet.iter_rows():
            values = [c.value for c in row]
            if any(v is not None for v in values):
                lines.append("\t".join("" if v is None else str(v) for v in values))
            for c in row:
                if c.comment is not None:
                    lines.append(f"  (komentarz {c.coordinate}, {c.comment.author or '?'}: {c.comment.text})")
    return lines


def _pdf_pages(path: Path) -> list[str]:
    return [page.extract_text() or "" for page in PdfReader(str(path)).pages]


def _read_plain(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        return "\n".join(_pdf_pages(path))
    return path.read_text(errors="replace")
