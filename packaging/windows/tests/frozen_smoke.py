"""Run real frozen helper roles. A zero exit alone does not prove extraction."""

import json
from pathlib import Path
import subprocess
import sys

from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, StreamObject


def main(binary, work):
    binary, work = Path(binary), Path(work)
    work.mkdir(parents=True, exist_ok=True)
    help_result = subprocess.run([str(binary), "maintenance", "--help"], check=True,
                                 capture_output=True, timeout=30)
    for command in (b"upgrade", b"prepare", b"restore", b"recover", b"resume", b"confirm-rollback",
                    b"demo-import", b"demo-clean"):
        assert command in help_result.stdout
    material = binary.parent / "_internal/app/demo/手记.txt"
    assert len(material.read_text(encoding="utf-8").splitlines()) >= 300
    image, thumbnail = work / "input.png", work / "thumbnail.png"
    Image.new("RGB", (2048, 2048), "#265b42").save(image)
    subprocess.run([str(binary), "_run", "thumbnail", str(image), str(thumbnail)], check=True, timeout=30)
    with Image.open(thumbnail) as result:
        assert result.size == (1024, 1024)
    pdf = work / "sample.pdf"
    writer = PdfWriter()
    page = writer.add_blank_page(595, 842)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    stream = StreamObject()
    stream.set_data(b"BT /F1 12 Tf 40 780 Td (GuLuNote packaging test) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(pdf)
    result = subprocess.run([str(binary), "_run", "pdf-extract", str(pdf)], capture_output=True, check=True, timeout=40)
    value = json.loads(result.stdout)
    assert "error" not in value and "GuLuNote packaging test" in value["pages"][0]["text"]
    print("Frozen thumbnail and PDF extraction passed")


if __name__ == "__main__":
    main(*sys.argv[1:])
