@echo off
REM ============================================================
REM  reset.bat —— 清空整个服务的持久化数据（Windows 一键脚本）
REM  使用：先 Ctrl+C 停掉服务，然后双击此脚本（或 cmd 里运行）
REM ============================================================

echo.
echo  RAG Knowledge Base - 一键重置
echo  ----------------------------------
echo  将清除以下内容:
echo    - SQLite 数据库 (用户/agents/知识库元数据/漏问/查询日志/请求日志)
echo    - FAISS 向量索引
echo    - 各 user 的私有 knowledge_base/user_*\
echo    - 全部日志 logs\*.log*
echo.
echo  顶层示例文件 knowledge_base\Tractor.md 不会被删除。
echo.

set /p CONFIRM=确认重置吗? 输入 yes 继续: 
if /i not "%CONFIRM%"=="yes" (
    echo  已取消。
    exit /b 1
)

cd /d "%~dp0"

REM ── 1. SQLite ──
if exist "index\rag_kb.sqlite"      del /q "index\rag_kb.sqlite"
if exist "index\rag_kb.sqlite-wal"  del /q "index\rag_kb.sqlite-wal"
if exist "index\rag_kb.sqlite-shm"  del /q "index\rag_kb.sqlite-shm"

REM ── 2. FAISS ──
if exist "index\faiss.index"  del /q "index\faiss.index"
if exist "index\metadata.pkl" del /q "index\metadata.pkl"

REM ── 3. 各用户的私有目录 ──
for /d %%D in (knowledge_base\user_*) do (
    echo  removing %%D ...
    rmdir /s /q "%%D"
)

REM ── 4. 日志 ──
if exist "logs" (
    del /q "logs\*.log" 2>nul
    del /q "logs\*.log.*" 2>nul
)

echo.
echo  ✓ 重置完成。现在可以重新启动服务:
echo      python server.py
echo.
pause
