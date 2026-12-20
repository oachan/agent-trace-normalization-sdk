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

from agent_trace_normalization import LangfuseTraceNormalizer, TraceProducer

normalizer = LangfuseTraceNormalizer(
    client=get_client(),
    producer=TraceProducer.DEEP_AGENTS,
    namespace=f"{langfuse_base_url.rstrip('/')}#{project_id}",
)
traces = normalizer.normalize_trace(trace_id)
```

`normalize_trace()` 透過傳入的官方 client 讀完 Observations v2 的所有分頁，再進行正規化。若先以環境、類型或評分選 Trace，請使用官方查詢 API 決定 Trace ID。已經取得 observations 或裸 JSON 時，可以直接用 `normalize_langfuse_observations()`。該函式預設按部分資料處理，只有在取回整個 Trace 後才設定 `complete=True`。 [Langfuse 官方查詢 SDK](https://langfuse.com/docs/api-and-data-platform/features/query-via-sdk)

`namespace` 用於來源識別，Canonical Trace 仍將它記為 `source_namespace`。既有來源請沿用原本的值（舊版預設為 `<base-url>#<project-id>`），讓相同 Trace 維持原有識別。

## CLI JSONL 正規化

```python
from agent_trace_normalization import JsonlTraceNormalizer, SourceType, TraceProducer

normalizer = JsonlTraceNormalizer(
    source_type=SourceType.CODEX_EXEC_JSONL,
    producer=TraceProducer.CODEX,
    namespace="machine-a/project-a",
)
traces = normalizer.normalize_trace("trace.jsonl", trace_id="capture-001")
```

同一個 normalizer 可以重複處理同來源的檔案。OpenCode 使用 `SourceType.OPENCODE_JSONL`，單次 CLI 擷取可明示 `single_invocation=True`。自研 Canonical Event JSONL 使用 `SourceType.CANONICAL_JSONL`。如果呼叫端同時保存了 prompt 或 CLI 的最終輸出，可傳入 `known_input` 和 `known_output`。單一來源檔可能產出多筆 Trace。需要檢查 `RawTrace` 或指定原始格式版本時，可以使用 `read_jsonl()` 和 `normalize()`。

## 快照儲存（選用）

Langfuse 和 JSONL 正規化後產生的 `traces` 都可以直接使用。需要日後回讀時，可將選中的 Trace 存成不可變快照。

### 本機檔案

`LocalFileStore` 將每個快照寫成一個 JSON 檔案，並依 project 與 trace 分目錄保存。路徑由 `LocalFileStore("trace-store")` 指定。

```python
from agent_trace_normalization import LocalFileStore

store = LocalFileStore("trace-store")
for trace in traces:
    ref = store.save("project-a", trace)
    snapshot = store.get(ref)
```

### PostgreSQL 共用儲存

先安裝 `postgres` extra（`uv sync --locked --extra postgres`），並設定 `TRACE_POSTGRES_DSN` 為 PostgreSQL 連線字串。每個快照寫成一筆資料列，Trace 本體存於 `JSONB` 欄位。

```python
import os

from agent_trace_normalization import PostgresTraceStore, TraceQuery

store = PostgresTraceStore(os.environ["TRACE_POSTGRES_DSN"])
store.initialize()  # 部署時建立資料表與索引

project_id = "project-a"
for trace in traces:
    ref = store.save(project_id, trace)
    snapshot = store.get(ref)

recent = store.search(TraceQuery(project_id=project_id, limit=10))
```

範例由 Python 直接連 PostgreSQL。`traces` 可接前面的 Langfuse 或 JSONL 正規化結果。若要透過服務共用，後端可用 `create_store_app(store, authorize)` 交由 WSGI server 提供服務，呼叫端使用 `RemoteTraceStore`。正式寫入需先套用專案資料政策。

## 測試

本機測試使用 `uv run --locked --extra postgres --extra deepagents pytest`。加入指向一次性資料庫的 `TRACE_TEST_POSTGRES_DSN` 可驗證 PostgreSQL 的實際讀寫與並行行為。

| 文件 | 內容 |
| --- | --- |
| [實作意圖](docs/intent.md) | 問題、範圍、下游責任與成功條件 |
| [技術規格](docs/spec.md) | Canonical v0.1、Python 介面、選取、儲存與證據版本 |
| [來源映射](docs/field-mapping.md) | 來源欄位、Run 邊界、型別、Provenance、Coverage 與待驗證規則 |
| [實作計畫](docs/plan.md) | 可驗收切片、樣本矩陣、效能量測與規格追溯 |

來源為 2026-12-20 更新的 Notion 設計。[Agent Trace Normalization SDK｜Trace Selection、標準化與共用儲存設計](https://app.notion.com/p/4393fec3cd378132beb6caecfcbe7a7f)
