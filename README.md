# FileStore OCR (Azure Document Intelligence Layout)

Python app that reads documents from SQL Server, calls Azure Document Intelligence Layout (Markdown), and stores results.

## What it does

- Reads `Id, FileName, FileType, FileData` from a table (VARBINARY(MAX) or FILESTREAM)
- Calls DI REST `prebuilt-layout` with `outputContentFormat=markdown`
- Creates `dbo.OcrResults` if missing and inserts `(Id GUID, FileName, OcrMarkdown, CreatedAt)`

## Prereqs

- Python 3.10+
- SQL Server 2019+
- ODBC Driver 18 for SQL Server
- Azure Document Intelligence endpoint + key

## Setup

1. Install deps

```bash
pip install -r requirements.txt
```

1. Configure env (`.env`)

- SQL_SERVER=host,1433
- SQL_DATABASE=YourDb
- FILESTORE_TABLE=FileStoreFS   # or FileStore for plain VARBINARY(MAX)
- SQL_SCHEMA=dbo
- DI_ENDPOINT=<https://YOUR-DI-NAME.cognitiveservices.azure.com>
- DI_KEY=YOUR_KEY
- Optional (for IP/self-signed): SQL_ENCRYPT=yes, SQL_TRUST_SERVER_CERTIFICATE=yes

## FILESTREAM (optional)

- Use `sample-data/filestream-setup.sql` to add a FILESTREAM filegroup, container, and `dbo.FileStoreFS`.
- Set your DB name, and a NON-EXISTENT directory path (SQL creates it). Grant Modify to the SQL Server service account on the parent folder.

## Run

Process all files:

```bash
python3 main.py
```

Process one by id or name and save markdown to disk:

```bash
python3 main.py --id 1 --save-markdown-dir out
python3 main.py --name layout-pageobject.pdf --save-markdown-dir out
```

## Verify in SQL

Recent OCR results:

```sql
SELECT TOP (10) Id, FileName, LEN(OcrMarkdown) AS Len, CreatedAt
FROM dbo.OcrResults
ORDER BY CreatedAt DESC;
```

FILESTREAM container present (replace DB name if needed):

```sql
SELECT name, type_desc, physical_name
FROM sys.master_files
WHERE database_id = DB_ID(N'YourDb') AND type_desc = 'FILESTREAM';
```

Files in FILESTREAM table:

```sql
SELECT TOP (10) Id, FileName, DATALENGTH(FileData) AS Bytes
FROM dbo.FileStoreFS
ORDER BY Id DESC;
```

## Troubleshooting

- Connecting by IP with ODBC 18 may require: `SQL_ENCRYPT=yes` and `SQL_TRUST_SERVER_CERTIFICATE=yes`.
- HY010 Function sequence error: app uses separate read/write connections and MARS.
