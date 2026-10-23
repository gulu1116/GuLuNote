import json
from pathlib import Path
from app.main import create_app

app = create_app(management=True)
Path("contracts/openapi.json").write_text(
    json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n"
)
print("OpenAPI generated")
