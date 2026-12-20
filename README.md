# Agent Trace Normalization SDK

Python SDK，將 Deep Agents、OpenCode、Codex Exec 和 Langfuse 的執行證據轉成版本化的 Canonical Trace，供 Agent Evaluation、Harness² 與 WikiSkill 共用。

目前提供 Canonical Trace v0.1、四個來源的正規化，以及本機與 PostgreSQL 快照存取。Langfuse 的採集與查詢由官方 Python SDK 處理。各來源缺失欄位透過 Coverage 和 diagnostics 回傳。

## 開始使用 Deep Agents 與 Langfuse

需要 Python 3.11 以上。開發環境使用 `uv sync --locked --extra postgres --extra deepagents`。

沿用應用程式既有的 Langfuse 設定及 `CallbackHandler`。同步 `invoke` 和非同步 `ainvoke` 都使用原本的 `config["callbacks"]`。新應用程式需安裝官方 `langfuse` Python 套件並設定專案憑證。

```python
from langfuse.langchain import CallbackHandler

config = {"callbacks": [CallbackHandler()]}
result = agent.invoke({"messages": [{"role": "user", "content": "整理這次執行結果"}]}, config=config)
```

Trace 在 Langfuse 可查詢後，以官方 SDK 依 Trace ID 讀取 observations，再交給本 SDK 正規化。

```python
from langfuse import get_client

from agent_trace_normalization import normalize_langfuse_observations

langfuse = get_client()
observations = []
cursor = None
while True:
    page = langfuse.api.observations.get_many(
        trace_id=trace_id,
        fields="core,basic,time,io,metadata,model,usage,trace_context",
        limit=100,
        cursor=cursor,
    )
    observations.extend(page.data)
    cursor = page.meta.cursor
    if cursor is None:
        break

traces = normalize_langfuse_observations(
    observations,
    trace_id=trace_id,
    producer="deepagents",
    source_namespace=f"{langfuse_base_url.rstrip('/')}#{project_id}",
    complete=True,
)
```

每次傳入一個 Trace 的資料。若先以環境、類型或評分選 Trace，請在應用程式使用官方查詢 API 決定 Trace ID，再依 ID 回讀。只有在取回整個 Trace 的 observations 後才設定 `complete=True`。預設按部分資料處理。裸 JSON observations 也可傳入相同函式。 [Langfuse 官方查詢 SDK](https://langfuse.com/docs/api-and-data-platform/features/query-via-sdk)

從 SDK 0.1 升級時，原本透過 `LangfuseClient`、`SelectionQuery` 或 `TraceReference` 讀取資料的呼叫端，可改用上面的官方查詢方式。保留相同的 source namespace（原格式為 `<base-url>#<project-id>`）與來源 Trace ID，讓既有來源維持相同識別。

## CLI JSONL 與本機快照

```python
from agent_trace_normalization import LocalFileStore, SourceType, normalize, read_jsonl

raw = read_jsonl(
    "trace.jsonl",
    source_type=SourceType.CODEX_EXEC_JSONL,
    producer="codex",
    format_version="exec-v1",
    source_namespace="machine-a/project-a",
    source_trace_id="capture-001",
)
traces = normalize(raw)

store = LocalFileStore("trace-store")
for trace in traces:
    ref = store.save("project-a", trace)
    snapshot = store.get(ref)
```

OpenCode 單次 CLI 擷取可明示 `single_invocation=True`。如果呼叫端同時保存了 prompt 或 CLI 的最終輸出，可將其傳入 `known_input` 和 `known_output`。單一來源檔可能產出多筆 Trace，應先按 scope、provenance 和 Coverage 選擇證據。Local File Store 每次 `save` 保存一個不可變快照。

## 來源與共用儲存

- **PostgreSQL**。安裝 `postgres` extra，建立 `PostgresTraceStore(dsn)` 並執行 `initialize()`。用 `create_store_app(store, authorize)` 交由 WSGI server 提供服務。呼叫端以 `RemoteTraceStore` 透過專案授權保存、讀取、搜尋及匯出。正式寫入需先套用專案資料政策。

本機測試使用 `uv run --locked --extra postgres --extra deepagents pytest`。加入指向一次性資料庫的 `TRACE_TEST_POSTGRES_DSN` 可驗證 PostgreSQL 的實際讀寫與並行行為。

| 文件 | 內容 |
| --- | --- |
| [實作意圖](docs/intent.md) | 問題、範圍、下游責任與成功條件 |
| [技術規格](docs/spec.md) | Canonical v0.1、Python 介面、選取、儲存與證據版本 |
| [來源映射](docs/field-mapping.md) | 來源欄位、Run 邊界、型別、Provenance、Coverage 與待驗證規則 |
| [實作計畫](docs/plan.md) | 可驗收切片、樣本矩陣、效能量測與規格追溯 |

來源為 2026-12-20 更新的 Notion 設計。[Agent Trace Normalization SDK｜Trace Selection、標準化與共用儲存設計](https://app.notion.com/p/4393fec3cd378132beb6caecfcbe7a7f)
