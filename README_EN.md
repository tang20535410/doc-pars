# doc-pars — Document Parsing and RAG Preprocessing

A Python/FastAPI MVP for extracting and reviewing content from PDF, images, Word and Excel documents before downstream RAG ingestion.

## Features
- Multi-file upload and background parsing with SQLite job records.
- MinerU-based PDF and image extraction, local DOCX/XLSX parsing.
- Unified Document Model (UDM), table structure checks and manual review.
- Optional AI-assisted correction using configurable DeepSeek and Qwen endpoints.
- Markdown and JSON export.

## Local setup
Requires Python 3.12.
```sh
python -m venv .venv
python -m pip install -r requirements.txt
python -m uvicorn app:app --app-dir backend --host 127.0.0.1 --port 8020
```
Activate the virtual environment before installing dependencies and launching the server. Open http://127.0.0.1:8020.

Set MINERU_API_TOKEN for cloud parsing; DEEPSEEK_API_KEY and DASHSCOPE_API_KEY for optional AI repair. Set DOCPARS_API_TOKEN to enable API authentication. Never commit credentials or runtime storage.

## Data handling
Cloud OCR and AI repair can transmit document content to external providers. Use only documents you are authorized to process. Keep the service on loopback unless appropriate network controls are in place. Review generated corrections against the original document before relying on them.

## Tests
```sh
python -m pytest -q
```
This is an MVP; production suitability and extraction accuracy require independent validation.

Chinese documentation: [README.md](README.md).
