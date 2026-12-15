"""Serwer MCP (stdio): model pracuje wyłącznie na 2_bezpieczne, prawdziwe dane zostają na dysku."""

import functools
import sys
import traceback
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from docagent.anonagent.workspace import UserError, Workspace
from docagent.anonymizer import LeakDetected

INSTRUCTIONS = """Dokumenty są spseudonimizowane: dane osobowe i firmowe zastąpiono znacznikami w nawiasach \
kwadratowych, np. [PERSON_1a2b3c4d]. Używaj znaczników dosłownie i nie próbuj zgadywać prawdziwych wartości. \
Typowa kolejność: anonymize_inbox -> list_documents -> read_document -> docx_add_comment / create_document \
-> restore_document (prawdziwe dane trafiają wtedy do folderu wyników, a Ty dostajesz tylko potwierdzenie). \
Najbezpieczniej: poproś użytkownika o wrzucenie plików do folderu „umowy” (open_folder) i użyj anonymize_inbox — \
wtedy nazwa pliku (często z nazwiskiem) nie trafia do rozmowy. anonymize_file używaj tylko, gdy użytkownik sam poda \
ścieżkę. Gdy nie wie, gdzie wrzucić umowę albo gdzie jest wynik, użyj open_folder. \
Nie wymyślaj nowych znaczników — używaj tylko tych, które są w dokumentach. Nigdy nie proś o wklejenie treści umowy do czatu ani o dołączenie jej spinaczem."""

server = MCPServer("anon-agent", instructions=INSTRUCTIONS)
workspace = Workspace()


def _tool(fn):
    """Do modelu trafiają tylko nasze komunikaty (UserError) i nazwy rodzajów danych (LeakDetected).

    Każdy inny wyjątek (parser DOCX/PDF/XLSX, system plików) może w treści cytować fragment umowy albo
    ścieżkę z nazwiskiem, więc model dostaje ogólny komunikat, a szczegóły idą tylko do lokalnego logu
    (stderr -> log Claude Desktop) — bez treści wyjątku, sam typ i miejsce w kodzie.
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except (UserError, LeakDetected) as e:
            raise ToolError(str(e)) from None
        except Exception as e:
            frames = "".join(traceback.format_tb(e.__traceback__))
            print(f"[anon-agent] {fn.__name__}: {type(e).__name__}\n{frames}", file=sys.stderr)
            raise ToolError(f"Wewnętrzny błąd narzędzia {fn.__name__} ({type(e).__name__}). "
                            "Szczegóły są w lokalnym logu; treść dokumentu nie została ujawniona.") from None

    return server.tool()(wrapper)


@_tool
def anonymize_inbox() -> list[dict]:
    """Pseudonimizuje nowe pliki z folderu z umowami i zapisuje je jako DOK_nnn w folderze zanonimizowanych.
    Zwraca nazwy dokumentów i liczbę ukrytych danych każdego rodzaju."""
    return workspace.anonymize_inbox()


@_tool
def anonymize_file(path: str) -> list[dict]:
    """Pseudonimizuje plik wskazany pełną ścieżką z folderu użytkownika, np. 'C:\\Users\\Anna\\Desktop\\umowa.pdf'.
    Kopiuje go do folderu z umowami; oryginał zostaje na miejscu. Używaj tylko, gdy użytkownik SAM podał ścieżkę —
    nazwa pliku jest wtedy już w rozmowie. W innych przypadkach użyj open_folder + anonymize_inbox.
    Wynik zawiera tylko DOK_nnn — nie powtarzaj ścieżki ani nazwy oryginalnego pliku w odpowiedziach."""
    return workspace.import_file(path)


@_tool
def open_folder(which: Literal["umowy", "zanonimizowane", "wyniki"] = "umowy") -> str:
    """Otwiera folder w Eksploratorze plików u użytkownika: 'umowy' (tu wrzuca dokumenty),
    'zanonimizowane' (wersje ze znacznikami) albo 'wyniki' (gotowe dokumenty z prawdziwymi danymi)."""
    return workspace.open_folder(which)


@_tool
def list_documents() -> list[str]:
    """Lista dokumentów w folderze zanonimizowanych (już na znacznikach)."""
    return workspace.list_documents()


@_tool
def read_document(name: str) -> str:
    """Treść dokumentu z folderu zanonimizowanych, np. name='DOK_002.docx'. Dla .docx dołącza istniejące komentarze."""
    return workspace.read_document(name)


@_tool
def docx_add_comment(name: str, quote: str, comment: str) -> str:
    """Dodaje komentarz Worda do akapitu, który zawiera dokładny fragment `quote` (skopiuj go z read_document)."""
    return workspace.add_comment(name, quote, comment)


@_tool
def create_document(name: str, text: str) -> str:
    """Tworzy nowy .docx w folderze zanonimizowanych, np. raport z analizy. Linie zaczynające się od '# ' / '## ' to nagłówki,
    od '- ' to punkty listy. Pisz na znacznikach — zostaną podmienione przy restore_document."""
    return workspace.create_document(name, text)


@_tool
def restore_document(name: str) -> str:
    """Przywraca prawdziwe dane w dokumencie i zapisuje wynik w folderze wyników. Treści z prawdziwymi danymi nie zwraca."""
    return workspace.restore_document(name)


def main() -> None:
    workspace.init()
    server.run("stdio")


if __name__ == "__main__":
    main()
