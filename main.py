import argparse
import base64
import os
import sys
import time
from dataclasses import dataclass
from typing import Iterable, Optional, Tuple

import requests

try:
	from dotenv import load_dotenv
except Exception:  # pragma: no cover
	load_dotenv = None

try:
	import pyodbc
except ImportError as exc:  # pragma: no cover
	print("pyodbc is required. Please install dependencies (see requirements.txt)")
	raise


API_VERSION = "2024-11-30"
MODEL_ID = "prebuilt-layout"


@dataclass
class Config:
	# SQL
	server: str
	database: str
	driver: str = os.environ.get("ODBC_DRIVER", "ODBC Driver 18 for SQL Server")
	encrypt: str = os.environ.get("SQL_ENCRYPT", "no")
	trust_server_cert: str = os.environ.get("SQL_TRUST_SERVER_CERTIFICATE", "no")
	schema: str = os.environ.get("SQL_SCHEMA", "dbo")
	use_windows_auth: bool = True
	username: Optional[str] = None
	password: Optional[str] = None

	# Tables
	filestore_table: str = os.environ.get("FILESTORE_TABLE", "FileStoreFS")
	output_table: str = os.environ.get("OUTPUT_TABLE", "OcrResults")

	# Azure Document Intelligence
	di_endpoint: str = os.environ.get("DI_ENDPOINT", "").rstrip("/")
	di_key: str = os.environ.get("DI_KEY", "")


def load_env() -> None:
	"""Load environment variables from .env if python-dotenv is available."""
	if load_dotenv:
		load_dotenv()  # loads from .env in project root if present


def get_config() -> Config:
	server = os.environ.get("SQL_SERVER")
	database = os.environ.get("SQL_DATABASE")
	if not server or not database:
		print("Missing SQL_SERVER or SQL_DATABASE in environment.")
		sys.exit(2)

	# Detect SQL auth fallback if username/password explicitly provided
	username = os.environ.get("SQL_USERNAME")
	password = os.environ.get("SQL_PASSWORD")
	use_windows_auth = not (username and password)

	di_endpoint = os.environ.get("DI_ENDPOINT", "").rstrip("/")
	di_key = os.environ.get("DI_KEY")
	if not di_endpoint or not di_key:
		print("Missing DI_ENDPOINT or DI_KEY in environment for Azure Document Intelligence.")
		sys.exit(2)

	return Config(
		server=server,
		database=database,
		use_windows_auth=use_windows_auth,
		username=username,
		password=password,
		di_endpoint=di_endpoint,
		di_key=di_key,
	)


def build_connection_string(cfg: Config) -> str:
	parts = [
		f"DRIVER={{{{}}}}".format(cfg.driver),
		f"SERVER={cfg.server}",
		f"DATABASE={cfg.database}",
		f"Encrypt={cfg.encrypt}",
		f"TrustServerCertificate={cfg.trust_server_cert}",
	"MARS_Connection=Yes",
	]

	if cfg.use_windows_auth:
		# Windows Integrated/Kerberos auth. Requires a valid Kerberos ticket on macOS/Linux.
		parts.append("Trusted_Connection=yes")
	else:
		parts.append(f"UID={cfg.username}")
		parts.append(f"PWD={cfg.password}")

	return ";".join(parts)


def get_sql_connection(cfg: Config, autocommit: bool = False):
	conn_str = build_connection_string(cfg)
	try:
		return pyodbc.connect(conn_str, autocommit=autocommit)
	except pyodbc.Error as e:
		print("Failed to connect to SQL Server.\n", e)
		print("Connection string used (sanitized):", conn_str.replace(cfg.password or "", "***"))
		raise


def ensure_output_table(conn, cfg: Config) -> None:
	# Check and create table if missing; print what happened for troubleshooting
	exists_sql = f"""
	SELECT CASE WHEN EXISTS (
		SELECT 1 FROM sys.objects o
		WHERE o.object_id = OBJECT_ID(N'[{cfg.schema}].[{cfg.output_table}]')
		  AND o.type = N'U') THEN 1 ELSE 0 END;
	"""
	create_sql = f"""
	CREATE TABLE [{cfg.schema}].[{cfg.output_table}] (
		Id UNIQUEIDENTIFIER NOT NULL DEFAULT NEWID() PRIMARY KEY,
		FileName NVARCHAR(255) NOT NULL,
		OcrMarkdown NVARCHAR(MAX) NOT NULL,
		CreatedAt DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
	);
	"""
	with conn.cursor() as cur:
		cur.execute(exists_sql)
		row = cur.fetchone()
		exists = bool(row[0]) if row else False
		if not exists:
			print(f"Creating table [{cfg.schema}].[{cfg.output_table}] ...")
			cur.execute(create_sql)
			conn.commit()
			print("Created.")
		else:
			print(f"Output table [{cfg.schema}].[{cfg.output_table}] exists.")


def fetch_files(conn, cfg: Config, only_id: Optional[int] = None, only_name: Optional[str] = None) -> Iterable[Tuple[int, str, Optional[str], bytes]]:
	base_sql = f"SELECT Id, FileName, FileType, FileData FROM [{cfg.schema}].[{cfg.filestore_table}]"
	params = []
	where = []
	if only_id is not None:
		where.append("Id = ?")
		params.append(only_id)
	if only_name is not None:
		where.append("FileName = ?")
		params.append(only_name)
	if where:
		base_sql += " WHERE " + " AND ".join(where)

	with conn.cursor() as cur:
		cur.execute(base_sql, params)
		for row in cur:
			# row: (Id, FileName, FileType, FileData)
			yield int(row[0]), str(row[1]), (str(row[2]) if row[2] is not None else None), row[3]


def count_files(conn, cfg: Config, only_id: Optional[int] = None, only_name: Optional[str] = None) -> int:
	base_sql = f"SELECT COUNT(1) FROM [{cfg.schema}].[{cfg.filestore_table}]"
	params = []
	where = []
	if only_id is not None:
		where.append("Id = ?")
		params.append(only_id)
	if only_name is not None:
		where.append("FileName = ?")
		params.append(only_name)
	if where:
		base_sql += " WHERE " + " AND ".join(where)
	with conn.cursor() as cur:
		cur.execute(base_sql, params)
		row = cur.fetchone()
		return int(row[0]) if row else 0


def analyze_with_layout_markdown(cfg: Config, content_bytes: bytes) -> str:
	url = f"{cfg.di_endpoint}/documentintelligence/documentModels/{MODEL_ID}:analyze"
	params = {
		"_overload": "analyzeDocument",
		"api-version": API_VERSION,
		"outputContentFormat": "markdown",
	}
	headers = {
		"Ocp-Apim-Subscription-Key": cfg.di_key,
		"Content-Type": "application/json",
	}
	payload = {
		"base64Source": base64.b64encode(content_bytes).decode("ascii"),
	}

	print("Posting analyze request to Azure DI (Layout, markdown)...")
	resp = requests.post(url, params=params, headers=headers, json=payload, timeout=60)
	if resp.status_code != 202:
		raise RuntimeError(f"Analyze POST failed: {resp.status_code} {resp.text}")

	op_loc = resp.headers.get("Operation-Location")
	if not op_loc:
		raise RuntimeError("Missing Operation-Location header in analyze response")
	print(f"Operation-Location: {op_loc}")

	# Poll for result
	retry_after = int(resp.headers.get("Retry-After", "1"))
	max_wait_s = 300
	waited = 0
	while True:
		time.sleep(max(1, retry_after))
		waited += max(1, retry_after)
		get_resp = requests.get(op_loc, headers={"Ocp-Apim-Subscription-Key": cfg.di_key}, timeout=60)
		if get_resp.status_code != 200:
			raise RuntimeError(f"Analyze GET failed: {get_resp.status_code} {get_resp.text}")
		data = get_resp.json()
		status = data.get("status") or data.get("statusCode")
		print(f"Polling status: {status} (waited {waited}s)")
		if status in ("succeeded", "failed", "partiallySucceeded"):
			if status != "succeeded":
				raise RuntimeError(f"Analysis did not succeed. Status={status}. Details={data}")
			analyze_result = data.get("analyzeResult") or {}
			content_format = analyze_result.get("contentFormat")
			content = analyze_result.get("content")
			if content_format != "markdown" or content is None:
				raise RuntimeError(f"Expected markdown content, got contentFormat={content_format}")
			print(f"Received markdown content ({len(content)} chars)")
			return content
		# continue polling
		retry_after = int(get_resp.headers.get("Retry-After", "1"))
		if waited > max_wait_s:
			raise TimeoutError("Timed out waiting for analysis result")


def save_ocr_output(conn, cfg: Config, file_name: str, markdown: str) -> Optional[str]:
	# Return the inserted GUID in a single statement to ensure a result set is produced
	sql = f"""
	INSERT INTO [{cfg.schema}].[{cfg.output_table}] (FileName, OcrMarkdown)
	OUTPUT INSERTED.Id
	VALUES (?, ?);
	"""
	with conn.cursor() as cur:
		cur.execute(sql, (file_name, markdown))
		row = cur.fetchone()
		conn.commit()
		return str(row[0]) if row else None


def process(conn_read, conn_write, cfg: Config, only_id: Optional[int], only_name: Optional[str], limit: Optional[int], save_dir: Optional[str]) -> None:
	# Ensure output table using write connection
	ensure_output_table(conn_write, cfg)

	total = count_files(conn_read, cfg, only_id, only_name)
	print(f"Found {total} file(s) to process.")
	if total == 0:
		print("No matching files. Check FileName or Id filters and the target database/schema.")
		return

	processed = 0
	successes = 0
	for row_id, file_name, file_type, file_bytes in fetch_files(conn_read, cfg, only_id, only_name):
		processed += 1
		if limit and processed > limit:
			break

		if not file_bytes:
			print(f"Skipping Id={row_id} File='{file_name}' because FileData is empty")
			continue

		print(f"Analyzing Id={row_id} File='{file_name}' ({len(file_bytes)} bytes)...")
		try:
			markdown = analyze_with_layout_markdown(cfg, file_bytes)
		except Exception as e:
			print(f"OCR failed for Id={row_id} File='{file_name}': {e}")
			continue

		guid = save_ocr_output(conn_write, cfg, file_name, markdown)
		successes += 1
		print(f"Saved OCR output for File='{file_name}' with Id={guid}")

		if save_dir:
			try:
				os.makedirs(save_dir, exist_ok=True)
				out_path = os.path.join(save_dir, f"{os.path.splitext(os.path.basename(file_name))[0]}.md")
				with open(out_path, "w", encoding="utf-8") as f:
					f.write(markdown)
				print(f"Wrote markdown to {out_path}")
			except Exception as e:
				print(f"Failed to write markdown to disk: {e}")

	print(f"Done. Processed {processed} file(s); saved {successes} OCR result(s).")


def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
	p = argparse.ArgumentParser(description="Extract files from SQL Server and run Azure DI Layout OCR (Markdown)")
	p.add_argument("--id", type=int, help="Process only a specific FileStore.Id")
	p.add_argument("--name", type=str, help="Process only a specific FileStore.FileName")
	p.add_argument("--limit", type=int, help="Limit number of files to process")
	p.add_argument("--save-markdown-dir", type=str, help="Optional directory to also save markdown files to disk")
	return p.parse_args(list(argv) if argv is not None else None)


def main(argv: Optional[Iterable[str]] = None) -> int:
	load_env()
	cfg = get_config()
	args = parse_args(argv)

	# Print basic config (sanitized) for troubleshooting
	print("Connecting to SQL Server with:")
	print(f"  Server={cfg.server}")
	print(f"  Database={cfg.database}")
	print(f"  Driver={cfg.driver}")
	print(f"  Encrypt={cfg.encrypt} TrustServerCertificate={cfg.trust_server_cert} MARS_Connection=Yes")
	print(f"  Schema={cfg.schema} FileStoreTable={cfg.filestore_table} OutputTable={cfg.output_table}")
	print(f"Azure DI endpoint={cfg.di_endpoint}")

	# Use separate connections to avoid interfering with active cursors (HY010 errors)
	conn_read = get_sql_connection(cfg, autocommit=False)
	conn_write = get_sql_connection(cfg, autocommit=True)
	try:
		process(conn_read, conn_write, cfg, args.id, args.name, args.limit, args.save_markdown_dir)
	finally:
		try:
			conn_read.close()
		finally:
			conn_write.close()
	return 0


if __name__ == "__main__":
	raise SystemExit(main())

