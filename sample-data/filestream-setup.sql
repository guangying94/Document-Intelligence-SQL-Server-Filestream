/*
FILESTREAM setup for SQL Server 2019

Steps:
1) Instance-level
   - Ensure FILESTREAM is enabled in SQL Server Configuration Manager (you said done).
   - Set Transact-SQL access level (2 = full):
       EXEC sp_configure 'show advanced options', 1; RECONFIGURE;
       EXEC sp_configure 'filestream access level', 2; RECONFIGURE;
     Restart SQL Server service if you changed settings.

2) OS folder on the VM
   - Create a folder on the server, e.g., C:\\SQL\\FSData
   - Grant Modify permissions to the SQL Server service account on that folder

3) Database-level: add FILESTREAM filegroup and directory container
   - Replace YourDbName and the folder path below, then run.
*/

-------------------------------------------------------------------------------
-- Database-level: add FILESTREAM filegroup and FILESTREAM container
-------------------------------------------------------------------------------
USE [master];
GO

IF DB_ID(N'DB_Files') IS NULL
    THROW 50000, 'Database DB_Files not found.', 1;

-- 1) Add FILESTREAM filegroup if missing
IF NOT EXISTS (
    SELECT 1 
    FROM sys.filegroups 
    WHERE name = N'FSGroup' 
      AND type = 'FD'  -- FILESTREAM
)
BEGIN
    PRINT 'Adding FILESTREAM filegroup [FSGroup]...';
    EXEC('ALTER DATABASE [DB_Files] ADD FILEGROUP [FSGroup] CONTAINS FILESTREAM;');
END
ELSE
    PRINT 'FILESTREAM filegroup [FSGroup] already exists.';

-- 2) Add FILESTREAM data container (directory) if missing
-- The path must be a directory on the SQL Server machine, empty, NTFS, with permissions.
DECLARE @containerExists bit = 0;
SELECT @containerExists = 1
FROM sys.master_files
WHERE database_id = DB_ID(N'DB_Files')
  AND type_desc = 'FILESTREAM'
  AND name = N'FSData';

IF @containerExists = 0
BEGIN
    PRINT 'Adding FILESTREAM data container [FSData] at C:\SQL-File\Files...';
    EXEC('ALTER DATABASE [DB_Files]
          ADD FILE ( NAME = N''FSData'', FILENAME = N''C:\SQL-File\Files'' )
          TO FILEGROUP [FSGroup];');
END
ELSE
    PRINT 'FILESTREAM data container [FSData] already exists.';
GO

-------------------------------------------------------------------------------
-- Verify the FILESTREAM container exists for DB_Files
-------------------------------------------------------------------------------
SELECT name, type_desc, physical_name
FROM sys.master_files
WHERE database_id = DB_ID(N'DB_Files')
ORDER BY type_desc;
GO

-------------------------------------------------------------------------------
-- Create FILESTREAM table
-------------------------------------------------------------------------------
USE [DB_Files];
GO

IF OBJECT_ID(N'dbo.FileStoreFS', N'U') IS NULL
BEGIN
    PRINT 'Creating table dbo.FileStoreFS...';
    CREATE TABLE dbo.FileStoreFS
    (
        Id INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_FileStoreFS PRIMARY KEY,
        FileName NVARCHAR(255) NOT NULL,
        FileType NVARCHAR(100) NULL,
        RowGuid UNIQUEIDENTIFIER NOT NULL ROWGUIDCOL UNIQUE DEFAULT NEWID(),
        FileData VARBINARY(MAX) FILESTREAM NULL
    );
END
ELSE
    PRINT 'Table dbo.FileStoreFS already exists.';
GO

-------------------------------------------------------------------------------
-- Test insert (adjust path to a file on the SERVER)
-------------------------------------------------------------------------------
INSERT INTO dbo.FileStoreFS (FileName, FileType, FileData)
SELECT 
    N'layout-pageobject.pdf',
    N'application/pdf',
    BulkColumn
FROM OPENROWSET(BULK N'C:\Users\user\Desktop\files\layout-pageobject.pdf', SINGLE_BLOB) AS src;
GO

SELECT TOP (10) Id, FileName, DATALENGTH(FileData) AS Bytes
FROM dbo.FileStoreFS
ORDER BY Id DESC;
GO