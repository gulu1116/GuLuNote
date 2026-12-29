"""PDF originals with explicit page text for extraction and citation checks."""

from io import BytesIO
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
from api_client import post
from asset_commands import upload
from library_state import drain


def pdf_bytes(texts, encrypted=False):
    writer = PdfWriter()
    for text in texts:
        page = writer.add_blank_page(width=612, height=792)
        if text:
            font = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
            page[NameObject("/Resources")] = DictionaryObject(
                {
                    NameObject("/Font"): DictionaryObject(
                        {NameObject("/F1"): writer._add_object(font)}
                    )
                }
            )
            stream = DecodedStreamObject()
            escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream.set_data(f"BT /F1 12 Tf 50 700 Td ({escaped}) Tj ET".encode("ascii"))
            page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("synthetic-only")
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def upload_pdf(client, note_id, body, name="manual.pdf"):
    return upload(client, note_id, body, name, declared_mime="application/pdf")


def setup_pdf(client, db):
    note = post(
        client, "/notes", title="PDF database notes", markdown="MySQL note body remains separate."
    ).json()["data"]
    aid = upload_pdf(
        client,
        note["id"],
        pdf_bytes(
            ["First page: connection pool limits.", "Second page: timeout requires checking logs."]
        ),
    )
    queued = post(client, f"/assets/{aid}/ai-text").json()["data"]
    duplicate = post(client, f"/assets/{aid}/ai-text").json()["data"]
    assert queued["job_id"] == duplicate["job_id"]
    drain(db)
    state = client.get("/api/v1/ai/documents?asset_ids=" + aid).json()["data"]["items"][0]
    assert state["state"] == "ready" and state["coverage"]["processed_pages"] == 2
    p = post(client, "/providers", display_name="模拟", kind="mock").json()["data"]
    note = client.get("/api/v1/notes/" + note["id"]).json()["data"]
    return note, aid, p
