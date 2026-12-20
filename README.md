# Agent Trace Normalization SDK

Python SDK，將 Deep Agents、OpenCode、Codex Exec 和 Langfuse 的執行證據轉成版本化的 Canonical Trace，供 Agent Evaluation、Harness² 與 WikiSkill 共用。

目前提供 Canonical Trace v0.1、四個來源的正規化、Deep Agents 採集、Langfuse 按需選取，以及本機與 PostgreSQL 快照存取。各來源缺失欄位透過 Coverage 和 diagnostics 回傳。

## 開始使用 Deep Agents 與 Langfuse

需要 Python 3.11 以上。開發環境使用 `uv sync --locked --extra postgres --extra deepagents`。

沿用應用程式既有的 Langfuse 設定及 `CallbackHandler`。同步 `invoke` 和非同步 `ainvoke` 都使用原本的 `config["callbacks"]`。新應用程式需安裝官方 `langfuse` Python 套件並設定專案憑證。

```python
from langfuse.langchain import CallbackHandler

config = {"callbacks": [CallbackHandler()]}
result = agent.invoke({"messages": [{"role": "user", "content": "整理這次執行結果"}]}, config=config)
```

Trace 在 Langfuse 可查詢後，以與來源 project 綁定的 `LangfuseClient` 選取和正規化。已知 Trace ID 時也可直接建立 `TraceReference` 並呼叫 `read`。

```python
from agent_trace_normalization import LangfuseClient, SelectionQuery, normalize

client = LangfuseClient(
    base_url, project_id=project_id, producer="deepagents",
    public_key=public_key, secret_key=secret_key,
)
page = client.select(SelectionQuery(from_start_time=window_start, to_start_time=window_end))
traces = [trace for ref in page.references for trace in normalize(client.read(ref))]
```

`window_start` 與 `window_end` 使用含時區的時間。保留既有的其他 callbacks 與執行設定。若應用程式已掛載 Langfuse callback，可沿用該設定並直接從讀取步驟開始。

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

- **Langfuse**。建立與來源 project 綁定的 `LangfuseClient`，以 `select(SelectionQuery(...))` 取得 reference，逐筆呼叫 `read(ref)` 及 `normalize(raw)`。預設 Observations v2，舊部署可指定 `api_version="1"`。選取使用有界時間窗。完整擷取使用 trace ID，並可另傳能覆蓋整筆 Trace 的時間窗。篩選、排序和版本細節見[技術規格](docs/spec.md)。
- **PostgreSQL**。安裝 `postgres` extra，建立 `PostgresTraceStore(dsn)` 並執行 `initialize()`。用 `create_store_app(store, authorize)` 交由 WSGI server 提供服務。呼叫端以 `RemoteTraceStore` 透過專案授權保存、讀取、搜尋及匯出。正式寫入需先套用專案資料政策。

本機測試使用 `uv run --locked --extra postgres --extra deepagents pytest`。加入指向一次性資料庫的 `TRACE_TEST_POSTGRES_DSN` 可驗證 PostgreSQL 的實際讀寫與並行行為。

| 文件 | 內容 |
| --- | --- |
| [實作意圖](docs/intent.md) | 問題、範圍、下游責任與成功條件 |
| [技術規格](docs/spec.md) | Canonical v0.1、Python 介面、選取、儲存與證據版本 |
| [來源映射](docs/field-mapping.md) | 來源欄位、Run 邊界、型別、Provenance、Coverage 與待驗證規則 |
| [實作計畫](docs/plan.md) | 可驗收切片、樣本矩陣、效能量測與規格追溯 |

來源為 2026-12-20 更新的 Notion 設計。[Agent Trace Normalization SDK｜Trace Selection、標準化與共用儲存設計](https://app.notion.com/p/4393fec3cd378132beb6caecfcbe7a7f)
