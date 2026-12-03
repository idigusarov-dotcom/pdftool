"""Перестановка и удаление страниц в черновике со ссылками, формой и вложением."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf as pdf
from PySide6.QtCore import QModelIndex
from PySide6.QtWidgets import QApplication, QWidget

from app.core import textedit
from app.core.drafts import Draft
from app.ui.draft_editor import DraftEditor


def _source(path):
    with pdf.open() as doc:
        for i in range(4):
            doc.new_page(width=260, height=300).insert_text((30, 42), f"ID{i}")
        for number, name in [(1, "Obsolete"), (3, "Customer")]:
            field = pdf.Widget()
            field.field_name = name
            field.field_type = pdf.PDF_WIDGET_TYPE_TEXT
            field.field_value = "Value for " + name
            field.rect = pdf.Rect(20, 140, 215, 172)
            doc[number].add_widget(field)
        for n, target in enumerate((1, 3)):
            doc[0].insert_link({"kind": pdf.LINK_GOTO, "from": pdf.Rect(30, 72 + n*20, 130, 88 + n*20),
                                "page": target, "to": pdf.Point(20, 70)})
        doc[3].insert_link({"kind": pdf.LINK_URI, "from": pdf.Rect(25, 80, 120, 100),
                            "uri": "https://example.com/form"})
        doc.set_toc([[1, "Removed", 2], [2, "Customer form", 4, {
            "kind": pdf.LINK_GOTO, "page": 3, "to": pdf.Point(25, 115), "zoom": 1.5, "bold": True}],
            [1, "External", -1, {"kind": pdf.LINK_URI, "uri": "https://example.com/help"}]])
        doc.set_page_labels([{"startpage": 0, "prefix": "S-", "style": "D", "firstpagenum": 8}])
        doc.set_xml_metadata("<metadata>original</metadata>")
        catalog = doc.pdf_catalog()
        doc.xref_set_key(catalog, "AcroForm/CO", doc.xref_get_key(catalog, "AcroForm/Fields")[1])
        doc.embfile_add("appendix.txt", b"Original attachment")
        destinations = f"<</Names[(discard)[{doc.page_xref(1)} 0 R /Fit](form)[{doc.page_xref(3)} 0 R /Fit]]>>"
        doc.xref_set_key(catalog, "Names/Dests", destinations)
        doc.save(path)


def _assert_pdf(doc):
    assert [page.get_text().splitlines()[0] for page in doc] == ["ID3", "Edited", "ID2"]
    assert [page.get_label() for page in doc] == ["S-11", "S-8", "S-10"]
    assert doc[2].rotation == 90
    assert doc.is_form_pdf == 1
    assert doc.xref_get_key(doc.pdf_catalog(), "AcroForm/CO") == doc.xref_get_key(doc.pdf_catalog(), "AcroForm/Fields")
    assert all("Value for Obsolete" not in doc.xref_object(i) for i in range(1, doc.xref_length()))
    assert [(w.field_name, w.field_value) for w in doc[0].widgets()] == [("Customer", "Value for Customer")]
    assert [link["page"] for link in doc[1].get_links()] == [0]
    assert doc[0].get_links()[0]["uri"] == "https://example.com/form"
    toc = doc.get_toc(simple=False)
    assert [row[:3] for row in toc] == [[1, "Customer form", 1], [1, "External", -1]]
    assert toc[0][3]["to"] == pdf.Point(25, 115) and toc[0][3]["zoom"] == 1.5 and toc[0][3]["bold"]
    assert toc[1][3]["uri"] == "https://example.com/help"
    assert doc.get_xml_metadata() == "<metadata>original</metadata>"
    assert doc.embfile_get("appendix.txt") == b"Original attachment"
    assert {name: dest["page"] for name, dest in doc.resolve_names().items()} == {"form": 0}


def test_draft_page_edits_and_text_survive_reopen_and_export(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("PDFTOOL_SETTINGS", "PdfToolDraftIntegrity")
    parent = QWidget()
    source = tmp_path / "form.pdf"
    _source(source)
    original = source.read_bytes()
    draft = Draft.create(tmp_path / "drafts", str(source), str(source))
    dialog = DraftEditor(parent, draft)
    dialog.show()
    tab = dialog.tab
    tab.grid.setCurrentRow(1)
    tab.delete()
    assert tab.grid.model().moveRow(QModelIndex(), 2, QModelIndex(), 0)
    tab.grid.setCurrentRow(2)
    tab.rotate(90)
    dialog.tools.setCurrentIndex(1)
    target = textedit.spans(dialog.tab.doc[1])[0]
    dialog.tab.change([textedit.Edit(1, "line", target, "Edited")])
    dialog.reject()
    restored = Draft.load(draft.folder)
    out = tmp_path / "final.pdf"
    restored.export(str(out))
    with pdf.open(out) as doc:
        _assert_pdf(doc)
    assert source.read_bytes() == original
    parent.close()
    app.processEvents()


def test_text_handoff_with_a_changed_page_layout_preserves_forms(tmp_path):
    source, out = tmp_path / "form.pdf", tmp_path / "text.pdf"
    _source(source)
    with pdf.open(source) as doc:
        target = textedit.spans(doc[0])[0]
    edit = textedit.Edit(1, "line", target, "Edited")
    textedit.save(str(source), str(out), [edit], textedit.file_stamp(str(source)), [(3, 0), (0, 0), (2, 90)])
    with pdf.open(out) as doc:
        _assert_pdf(doc)
