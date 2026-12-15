"""Testy regresyjne dla poprawek bezpieczeństwa (path traversal, metadane, błędy, nieznane znaczniki, skany)."""
import zipfile

import docx
import openpyxl
import pytest

from docagent.anonagent import Workspace
from docagent.anonagent.workspace import UserError
from docagent.anonymizer import Kind, PatternDetector

PESEL = "44051401458"
EMAIL = "jan.kowalski@example.pl"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))  # import_file pozwala tylko na pliki z katalogu domowego
    workspace = Workspace(tmp_path / "AnonAgent")
    workspace.init()
    workspace._detectors = [PatternDetector()]
    workspace.add_to_dictionary("Jan Kowalski", Kind.PERSON)
    workspace.add_to_dictionary("Kowalski Budownictwo", Kind.ORG)
    return workspace


def _raw(path) -> str:
    """Cała zawartość pakietu (wszystkie części XML), żeby złapać dane poza akapitami."""
    with zipfile.ZipFile(path) as z:
        return "\n".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith((".xml", ".rels")))


# --- 1. path traversal ---

@pytest.mark.parametrize("name", ["../1_wejscie/umowa.docx", "..", "../.mapa.json", "/etc/passwd",
                                  "..\\1_wejscie\\umowa.docx", "C:\\Windows\\win.ini", ".mapa.json", "", "sub/DOK_001.docx"])
def test_names_outside_safe_folder_are_rejected(ws, name):
    (ws.inbox / "umowa.docx").write_bytes(b"x")
    for call in (lambda: ws.read_document(name), lambda: ws.restore_document(name),
                 lambda: ws.add_comment(name, "a", "b")):
        with pytest.raises(UserError):
            call()


def test_symlink_in_safe_folder_is_rejected(ws):
    (ws.safe / "DOK_999.txt").symlink_to(ws.root / ".mapa.json")
    with pytest.raises(UserError):
        ws.read_document("DOK_999.txt")


def test_create_document_cannot_escape_or_overwrite_contract(ws):
    for name in ("../3_wyjscie/x", "..\\x", ".ukryty"):
        with pytest.raises(UserError):
            ws.create_document(name, "tekst")
    ws.create_document("analiza", "# Raport")
    assert (ws.safe / "analiza.docx").exists()


def test_create_document_refuses_to_overwrite_pseudonymized_docx(ws):
    d = docx.Document(); d.add_paragraph("Jan Kowalski"); d.save(ws.inbox / "u.docx")
    ws.anonymize_inbox()
    with pytest.raises(UserError):
        ws.create_document("DOK_001.docx", "nadpisane")


# --- 2. anonymize_file ---

def test_import_file_rejects_hidden_and_outside_home(ws, tmp_path):
    secret_dir = tmp_path / ".ssh"; secret_dir.mkdir()
    (secret_dir / "notatki.txt").write_text("klucz")
    with pytest.raises(UserError):
        ws.import_file(str(secret_dir / "notatki.txt"))


def test_import_file_report_does_not_echo_filename(ws, tmp_path):
    src = tmp_path / "Umowa Jan Kowalski.txt"
    src.write_text(f"Jan Kowalski, PESEL {PESEL}")
    report = ws.import_file(str(src))
    assert "Kowalski" not in str(report)


# --- 3. komentarze, metadane, przypisy, śledzone zmiany, hiperłącza ---

def _docx_with_metadata(path):
    d = docx.Document()
    p = d.add_paragraph("Umowa z Jan Kowalski.")
    d.add_comment(p.runs, text=f"Sprawdzić PESEL {PESEL}", author="Jan Kowalski", initials="JK")
    d.core_properties.author = "Jan Kowalski"
    d.core_properties.last_modified_by = "Jan Kowalski"
    d.core_properties.title = "Umowa Jan Kowalski"
    d.core_properties.comments = f"kontakt {EMAIL}"
    d.sections[0].header.paragraphs[0].text = f"Kowalski Budownictwo, {EMAIL}"
    d.save(str(path))
    # Śledzona zmiana z autorem, usuniętym tekstem i hiperłącze mailto (dopisane w XML-u, python-docx tego nie tworzy).
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist()}
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    xml = files["word/document.xml"].decode()
    xml = xml.replace("</w:body>",
        '<w:p><w:del w:id="91" w:author="Jan Kowalski" w:date="2026-12-01T00:00:00Z"><w:r>'
        f'<w:delText>PESEL {PESEL}</w:delText></w:r></w:del></w:p>'
        '<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r>'
        f'<w:instrText xml:space="preserve"> HYPERLINK "mailto:{EMAIL}" </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p></w:body>', 1)
    files["word/document.xml"] = xml.encode()
    files["docProps/app.xml"] = files["docProps/app.xml"].decode().replace(
        "</Properties>", "<Company>Kowalski Budownictwo</Company><Manager>Jan Kowalski</Manager></Properties>").encode()
    with zipfile.ZipFile(path, "w") as z:
        for n, b in files.items():
            z.writestr(n, b)


def test_docx_metadata_comments_and_tracked_changes_are_hidden_and_restored(ws):
    _docx_with_metadata(ws.inbox / "u.docx")
    report = ws.anonymize_inbox()
    assert report[0]["dokument"] == "DOK_001.docx", report
    raw = _raw(ws.safe / "DOK_001.docx")
    for secret in ("Kowalski", PESEL, EMAIL, '"JK"'):
        assert secret not in raw, secret
    shown = ws.read_document("DOK_001.docx")
    assert "Kowalski" not in shown and PESEL not in shown

    ws.restore_document("DOK_001.docx")
    out = ws.out / "u (wynik).docx"
    restored = _raw(out)
    for value in ("Jan Kowalski", PESEL, EMAIL, "Kowalski Budownictwo"):
        assert value in restored, value
    d = docx.Document(str(out))
    assert d.core_properties.author == "Jan Kowalski"
    assert [c.author for c in d.comments] == ["Jan Kowalski"]


def test_footnotes_are_pseudonymized(ws, tmp_path):
    d = docx.Document(); d.add_paragraph("Treść."); d.save(tmp_path / "base.docx")
    with zipfile.ZipFile(tmp_path / "base.docx") as z:
        files = {n: z.read(n) for n in z.namelist()}
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    files["word/footnotes.xml"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:footnotes {ns}>'
        f'<w:footnote w:id="1"><w:p><w:r><w:t>PESEL {PESEL}</w:t></w:r></w:p></w:footnote></w:footnotes>').encode()
    files["[Content_Types].xml"] = files["[Content_Types].xml"].decode().replace("</Types>",
        '<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.'
        'wordprocessingml.footnotes+xml"/></Types>').encode()
    files["word/_rels/document.xml.rels"] = files["word/_rels/document.xml.rels"].decode().replace("</Relationships>",
        '<Relationship Id="rIdFn" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" '
        'Target="footnotes.xml"/></Relationships>').encode()
    with zipfile.ZipFile(ws.inbox / "u.docx", "w") as z:
        for n, b in files.items():
            z.writestr(n, b)
    ws.anonymize_inbox()
    assert PESEL not in _raw(ws.safe / "DOK_001.docx")


def test_xlsx_comments_sheet_names_and_numeric_ids(ws):
    wb = openpyxl.Workbook()
    sh = wb.active; sh.title = "Jan Kowalski"
    sh["A1"] = "Kontrahent"; sh["B1"] = int(PESEL)
    sh["A1"].comment = openpyxl.comments.Comment(f"mail {EMAIL}", "Jan Kowalski")
    sh.oddFooter.center.text = "Kowalski Budownictwo"
    wb.properties.creator = "Jan Kowalski"
    wb.save(ws.inbox / "r.xlsx")
    ws.anonymize_inbox()
    raw = _raw(ws.safe / "DOK_001.xlsx")
    for secret in ("Kowalski", PESEL, EMAIL):
        assert secret not in raw, secret
    assert "Kowalski" not in ws.read_document("DOK_001.xlsx")
    ws.restore_document("DOK_001.xlsx")
    out = openpyxl.load_workbook(ws.out / "r (wynik).xlsx")
    assert out.sheetnames == ["Jan Kowalski"]
    assert str(out["Jan Kowalski"]["B1"].value) == PESEL
    assert out["Jan Kowalski"]["A1"].comment.author == "Jan Kowalski"


# --- 6. nieznane znaczniki ---

def test_restore_reports_unknown_tokens(ws):
    (ws.inbox / "u.txt").write_text(f"PESEL {PESEL}")
    ws.anonymize_inbox()
    ws.create_document("analiza", "Ryzyko dla [PERSON_7] i [PERSON_deadbeef].")
    msg = ws.restore_document("analiza.docx")
    assert "[PERSON_7]" in msg and "[PERSON_deadbeef]" in msg
    clean = ws.restore_document("DOK_001.txt")
    assert "Uwaga" not in clean


# --- 8. PDF częściowo skanowany ---

def test_partially_scanned_pdf_is_flagged(ws, monkeypatch):
    from docagent.anonagent import workspace as wmod
    monkeypatch.setattr(wmod, "_pdf_pages", lambda p: [f"Umowa, PESEL {PESEL}, strona tekstowa z treścią", "", "   "])
    (ws.inbox / "skan.pdf").write_bytes(b"%PDF-1.4")
    report = ws.anonymize_inbox()
    assert "2, 3" in report[0]["uwaga"]
    assert PESEL not in ws.read_document(report[0]["dokument"])


# --- bezpiecznik przy odczycie ---

def test_read_document_masks_data_added_after_anonymization(ws):
    (ws.inbox / "u.txt").write_text("Treść umowy.")
    ws.anonymize_inbox()
    (ws.safe / "DOK_001.txt").write_text(f"Dopisane ręcznie: PESEL {PESEL}")
    assert PESEL not in ws.read_document("DOK_001.txt")
